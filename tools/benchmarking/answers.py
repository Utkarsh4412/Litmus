"""Controlled answer prompts, local inference and a guarded Anthropic adapter."""

from __future__ import annotations

import asyncio
import json
import os
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol
from urllib.parse import urlsplit

import httpx

from benchmarking.answer_metrics import answer_scores, citation_scores, normalize_answer
from benchmarking.dataset import Dataset, Query
from benchmarking.journal import Journal, fingerprint
from benchmarking.retrieval import ANSWER_LANES

PASSAGES = 4
PASSAGE_CHARS = 700
ANSWER_CHARS = 280
JUDGE_PASSAGES = 2
GEN_TOKENS = 64
JUDGE_TOKENS = 48
JUDGE_VERSION = "hotpotqa-judge-v2"
MAX_ATTEMPTS = 3
RETRY_STATUS = {408, 429, 500, 502, 503, 504}
PAID_MODEL = "claude-haiku-4-5-20251001"
PRICE_INPUT = 1  # USD per million tokens, also micro-USD per token
PRICE_OUTPUT = 5
CONTEXT_RESERVATION = 200_000
PRICING_SOURCE = "https://platform.claude.com/docs/en/about-claude/pricing"

ANSWER_SHAPE = {
    "type": "object", "properties": {
        "answer": {"type": "string"},
        "citations": {"type": "array", "items": {"type": "integer"}, "maxItems": PASSAGES},
    }, "required": ["answer", "citations"], "additionalProperties": False,
}
JUDGE_SHAPE = {
    "type": "object",
    "properties": {"correct": {"type": "boolean"}, "supported": {"type": "boolean"}},
    "required": ["correct", "supported"],
    "additionalProperties": False,
}


@dataclass(frozen=True)
class Reply:
    text: str
    tokens_in: int
    tokens_out: int
    charge: int
    latency_ms: float


class AnswerModel(Protocol):
    async def call(self, label: str, prompt: str, shape: dict, max_tokens: int, seed: int) -> Reply: ...


class CallFailed(RuntimeError):
    """A model call did not return usable provider output."""


def paid_plan(dataset: Dataset, repeats: int, cap: int, identity: dict) -> dict:
    answerable = [query for query in dataset.answer_queries if query.answer is not None]
    answers = len(dataset.answer_queries) * len(ANSWER_LANES) * repeats
    judges = len(answerable) * len(ANSWER_LANES) * repeats
    longest_q = max(len(query.question.encode()) for query in dataset.answer_queries)
    # Budget forecast uses the actual corpus byte bounds, including truncation,
    # and assumes every eligible answer is passed to a judge.
    longest_excerpt = max(
        len(format_excerpt(1, title, body).encode()) for title, body in dataset.passages.values()
    )
    answer_prompt_bytes = len(answer_prompt_text("Q", []).encode()) + longest_q
    answer_prompt_bytes += len(json.dumps(ANSWER_SHAPE).encode())
    reference_bytes = max(len((query.answer or "")[:ANSWER_CHARS].encode()) for query in answerable)
    judge_prompt_bytes = (
        len(judge_prompt_text("Q", "R", "A", []).encode()) + longest_q + reference_bytes
        + 4 * ANSWER_CHARS + len(json.dumps(JUDGE_SHAPE).encode())
    )
    input_bytes = answers * (answer_prompt_bytes + PASSAGES * longest_excerpt)
    input_bytes += judges * (judge_prompt_bytes + JUDGE_PASSAGES * longest_excerpt)
    forecast_input = (input_bytes + 2) // 3 + (answers + judges) * 30
    output_ceiling = answers * GEN_TOKENS + judges * JUDGE_TOKENS
    estimate = forecast_input * PRICE_INPUT + output_ceiling * PRICE_OUTPUT
    plan = {
        "identity": identity, "model": PAID_MODEL, "judge_model": PAID_MODEL,
        "generation_calls": answers, "maximum_judge_calls": judges,
        "estimate_input_tokens": forecast_input, "maximum_output_tokens": output_ceiling,
        "estimate_microusd": estimate, "spend_cap_microusd": cap,
        "input_price_usd_per_million": PRICE_INPUT, "output_price_usd_per_million": PRICE_OUTPUT,
        "pricing_source": PRICING_SOURCE, "pricing_checked_date": "2026-11-25",
        "method": "Estimate uses 3 UTF-8 bytes per token and 30 overhead tokens per request. "
                  "Each attempted paid call reserves the model's full context window plus its output cap.",
    }
    return {**plan, "approval_fingerprint": fingerprint(plan)}


def require_approval(path: Path | None, plan: dict) -> None:
    if path is None or not path.is_file():
        raise ValueError("Paid execution requires the owner's explicit approval file for this plan.")
    supplied = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(supplied, dict) or supplied.get("approved") is not True or supplied != {
        "approved": True, "approval_fingerprint": plan["approval_fingerprint"],
        "spend_cap_microusd": plan["spend_cap_microusd"],
    }:
        raise ValueError("Approval must match the dry-run fingerprint and spend cap exactly.")
    if plan["estimate_microusd"] > plan["spend_cap_microusd"]:
        raise ValueError("The spend cap is below the forecast. Request a revised approval.")
    if plan["spend_cap_microusd"] < CONTEXT_RESERVATION + GEN_TOKENS * PRICE_OUTPUT:
        raise ValueError("The cap is below the maximum reservation for one request.")


def local_endpoint(url: str) -> str:
    items = urlsplit(url)
    if (
        items.scheme != "http" or items.hostname not in ("127.0.0.1", "localhost", "::1")
        or items.username or items.password or items.path not in ("", "/")
        or items.query or items.fragment
    ):
        raise ValueError("Local benchmark inference requires a plain loopback Ollama URL.")
    return url.rstrip("/") + "/api/generate"


class Model:
    def __init__(
        self, journal: Journal, *, provider: str, model: str, ollama_url: str,
        approved_plan: dict | None = None, temperature: float = 0.2,
    ):
        self.journal = journal
        self.provider = provider
        self.model = model
        self.temperature = temperature
        self.cap = 0
        self.headers: dict[str, str] = {}
        if provider == "anthropic":
            if approved_plan is None or model != PAID_MODEL:
                raise ValueError("Approved paid plan required.")
            self.cap = approved_plan["spend_cap_microusd"]
            key = os.environ.get("ANTHROPIC_API_KEY")
            if not key:
                raise ValueError("Set ANTHROPIC_API_KEY in the process environment after approval.")
            self.headers = {"x-api-key": key, "anthropic-version": "2023-06-01"}
            self.url = "https://api.anthropic.com/v1/messages"
        else:
            if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:/-]*", model) or "cloud" in model.lower():
                raise ValueError("Use a pulled local Ollama model tag.")
            self.url = local_endpoint(ollama_url)
        self.client = httpx.AsyncClient(
            timeout=httpx.Timeout(120, connect=5), trust_env=False, follow_redirects=False
        )

    async def close(self) -> None:
        await self.client.aclose()

    async def call(self, label: str, prompt: str, shape: dict, max_tokens: int, seed: int) -> Reply:
        paid = self.provider == "anthropic"
        started = time.perf_counter()
        reserve = CONTEXT_RESERVATION * PRICE_INPUT + max_tokens * PRICE_OUTPUT if paid else 0
        for attempt in range(MAX_ATTEMPTS):
            call_id = self.journal.reserve(label, reserve, self.cap)
            payload = self._payload(prompt, shape, max_tokens, seed)
            try:
                response = await self.client.post(self.url, json=payload, headers=self.headers)
            except httpx.TransportError as error:
                reason = type(error).__name__
                retry = True
            else:
                if response.is_success:
                    return self._reply(call_id, response, started, reserve)
                reason = f"http_{response.status_code}"
                retry = response.status_code in RETRY_STATUS
            self.journal.finish_call(call_id, state="failed", error=reason)
            if not retry or attempt + 1 == MAX_ATTEMPTS:
                raise CallFailed(reason)
            await asyncio.sleep(2**attempt)
        raise AssertionError("The retry loop exhausted without an outcome.")

    def _payload(self, prompt: str, shape: dict, max_tokens: int, seed: int) -> dict:
        if self.provider == "anthropic":
            return {
                "model": self.model, "max_tokens": max_tokens, "temperature": 0.2,
                "messages": [{"role": "user", "content": prompt + "\nSchema: " + json.dumps(shape)}],
            }
        return {
            "model": self.model, "prompt": prompt, "format": shape,
            "stream": False, "think": False,
            "options": {"num_predict": max_tokens, "temperature": self.temperature,
                        "seed": seed, "num_ctx": 2048},
        }

    def _reply(self, id_: int, response: httpx.Response, start: float, reserve: int) -> Reply:
        try:
            body = response.json()
            paid = self.provider == "anthropic"
            if paid:
                inp = body["usage"]["input_tokens"]
                out = body["usage"]["output_tokens"]
                charge = inp * PRICE_INPUT + out * PRICE_OUTPUT
                text = "".join(block["text"] for block in body["content"] if block["type"] == "text")
            else:
                inp = body["prompt_eval_count"]
                out = body["eval_count"]
                text = body["response"]
                charge = 0
            if any(type(n) is not int or n < 0 for n in (inp, out)) or not isinstance(text, str):
                raise ValueError("invalid provider usage")
        except (KeyError, TypeError, ValueError):
            self.journal.finish_call(id_, state="failed", error="invalid_provider_response")
            raise CallFailed("invalid_provider_response") from None
        self.journal.finish_call(id_, state="succeeded", usage=(inp, out, charge))
        if charge > reserve:
            raise CallFailed("provider_usage_exceeded_reserved_bound")
        return Reply(text, inp, out, charge, (time.perf_counter() - start) * 1000)


def format_excerpt(index: int, title: str, body: str) -> str:
    prefix = f"[{index}] "
    return prefix + (title + "\n" + body)[:PASSAGE_CHARS]


def answer_prompt_text(question: str, excerpts: list[str]) -> str:
    return (
        'Answer only from the passages. Give the shortest exact answer. If the passages cannot '
        'answer, use "UNKNOWN" and no citations. Cite passage numbers for evidence. Return a JSON '
        'object with answer (string) and citations (integer array).\nQuestion: '
        + question + "\nPassages:\n" + "\n".join(excerpts)
    )


def judge_prompt_text(question: str, reference: str, answer: str, excerpts: list[str]) -> str:
    return (
        "Return two independent JSON booleans: correct and supported. "
        "Correct compares the candidate with the reference for this question. Identical answers, "
        "equivalent short names and equivalent numbers are correct. Use correct=true even if citations "
        "are missing. Supported asks whether the cited passages establish the candidate. "
        "With no evidence, supported=false. For example, reference '2012', candidate '2012', "
        "no citations gives {\"correct\":true,\"supported\":false}.\nQuestion: " + question
        + "\nReference answer: " + reference[:ANSWER_CHARS] + "\nCandidate: " + answer
        + "\nCited passages:\n" + "\n".join(excerpts)
    )


def _object(reply: Reply) -> dict:
    try:
        value = json.loads(reply.text)
    except ValueError:
        raise CallFailed("invalid_model_json") from None
    if not isinstance(value, dict):
        raise CallFailed("invalid_model_json")
    return value


async def evaluate_answer(
    model: AnswerModel, dataset: Dataset, query: Query, documents: list[str], *, label: str, seed: int
) -> dict:
    ids = documents[:PASSAGES]
    snippets = [format_excerpt(i, *dataset.passages[doc]) for i, doc in enumerate(ids, 1)]
    generation = await model.call(
        label + ":generation", answer_prompt_text(query.question, snippets),
        ANSWER_SHAPE, GEN_TOKENS, seed,
    )
    data = _object(generation)
    answer = data.get("answer")
    citations = data.get("citations")
    if (
        not isinstance(answer, str) or not answer.strip() or len(answer) > ANSWER_CHARS
        or not isinstance(citations, list) or any(type(i) is not int for i in citations)
    ):
        raise CallFailed("invalid_answer_contract")
    refused = normalize_answer(answer) in {"unknown", "unanswerable", "insufficient context"}
    handles = list(dict.fromkeys(citations))
    valid = {i: ids[i - 1] for i in handles if 1 <= i <= len(ids)}
    em = f1 = precision = recall = None
    if query.answer is not None:
        em, f1 = (0.0, 0.0) if refused else answer_scores(answer, query.answer)
        precision, recall = citation_scores(
            query.supporting, dataset.sentences,
            {doc: snippets[i - 1].partition("\n")[2] for i, doc in valid.items()} if not refused else {},
            len(handles) - len(valid),
        )
    result: dict = {
        "status": "ok", "answerable": query.answer is not None, "refused": refused,
        "exact_match": em, "token_f1": f1, "citation_precision": precision,
        "citation_recall": recall, "cited_docs": list(valid.values()), "citation_handles": handles,
        "judge_raw_correctness": None, "judge_raw_supported": None, "judge_guard_override": None,
        "correctness": None if query.answer is None else 0.0 if refused else 1.0 if em else None,
        "judge_verdict_source": "synthetic_refusal" if query.answer is None else (
            "answerable_refusal" if refused else "exact_match" if em else "model"
        ),
        "hallucination": None if refused else 1.0 if query.answer is None or not valid else None,
        "refusal_accuracy": float(refused) if query.answer is None else None,
        "false_refusal": float(refused) if query.answer is not None else None,
        "generation_tokens": generation.tokens_in + generation.tokens_out,
        "generation_input_tokens": generation.tokens_in, "generation_output_tokens": generation.tokens_out,
        "judge_tokens": 0, "charge_microusd": generation.charge, "latency_ms": generation.latency_ms,
        "answer": answer, "judge_failure": None,
    }
    if query.answer is not None and not refused:
        excerpt = [snippets[i - 1] for i in list(valid)[:JUDGE_PASSAGES]]
        try:
            judge = await model.call(
                label + ":judge", judge_prompt_text(query.question, query.answer, answer, excerpt),
                JUDGE_SHAPE, JUDGE_TOKENS, seed,
            )
            result["judge_tokens"] = judge.tokens_in + judge.tokens_out
            result["charge_microusd"] += judge.charge
            verdict = _object(judge)
            if any(type(verdict.get(key)) is not bool for key in ("correct", "supported")):
                raise CallFailed("invalid_judge_contract")
            result["judge_raw_correctness"] = float(verdict["correct"])
            result["judge_raw_supported"] = float(verdict["supported"])
            result["judge_guard_override"] = float(bool(em) and not verdict["correct"])
            if not em:
                result["correctness"] = float(verdict["correct"])
            result["hallucination"] = float(not valid or not verdict["supported"])
        except CallFailed as error:
            result["judge_failure"] = str(error)
    return result
