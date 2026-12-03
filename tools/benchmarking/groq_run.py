"""Plan and resume the hosted comparison on the frozen local answer contexts."""

from __future__ import annotations

import hashlib
import json
import math
import shutil
from collections import defaultdict
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path

import httpx
import portalocker

from benchmarking.answers import (
    ANSWER_CHARS,
    ANSWER_SHAPE,
    JUDGE_PASSAGES,
    JUDGE_SHAPE,
    JUDGE_VERSION,
    PASSAGE_CHARS,
    PASSAGES,
    answer_prompt_text,
    format_excerpt,
    judge_prompt_text,
)
from benchmarking.dataset import DATASET_VERSION, SEED, Dataset, Query
from benchmarking.groq import (
    FREE_TOKENS_PER_MINUTE,
    GEN_COMPLETION,
    JUDGE_COMPLETION,
    RATE_LIMIT_SOURCE,
    FreeLedger,
    GroqConfig,
    GroqModel,
    credential,
    payload,
    require_free_approval,
    token_bounds,
)
from benchmarking.journal import Journal, fingerprint
from benchmarking.report import publish
from benchmarking.retrieval import LANES


def comparison_plan(path: Path, dataset: Dataset, config: GroqConfig, commit: str) -> tuple[dict, dict, tuple[Query, ...]]:
    raw = path.read_bytes()
    baseline = json.loads(raw)
    tested = baseline["configuration"]
    questions = (*dataset.queries, *(query for query in dataset.answer_queries if query.answer is None))
    ids = [query.id for query in questions]
    expected = {(query.id, lane) for query in questions for lane in LANES}
    ranks = baseline["retrieval_queries"]
    if (tested["profile"] != "scale-answers" or baseline["models"]["generator"] != "qwen3:0.6b"
            or baseline["dataset_version"] != DATASET_VERSION or tested["dataset_sha256"] != dataset.digest
            or tested["seed"] != SEED or tested["answer_query_ids"] != ids or not tested["shared_identical_prompts"]
            or tested["answer_passages"] != PASSAGES or tested["passage_characters"] != PASSAGE_CHARS
            or len(ranks) != len(expected)
            or {(row["query_id"], row["lane"]) for row in ranks} != expected
            or any(row["repeat"] != 0 or row["status"] not in {"ok", "excluded"}
                   or any(doc not in dataset.passages for doc in row["ranked_documents"]) for row in ranks)):
        raise ValueError("Groq requires the complete Qwen3 0.6B scale context artifact.")
    plan = {
        **tested, "git_commit": commit, "profile": "scale-groq-answers", "provider": "groq",
        "repeats": 1, "retrieval_repeats": 1, "answer_concurrency": 1, "spend_cap_microusd": 0,
        "models": {**baseline["models"], "generator": config.generator, "judge": config.judge},
        "judge_version": JUDGE_VERSION, "baseline": {
            "file": path.name, "sha256": hashlib.sha256(raw).hexdigest(), "git_commit": baseline["git_commit"],
            "generator": baseline["models"]["generator"],
        },
        "groq": {**asdict(config), "service_tier": "free_only_by_owner_attestation", "reasoning_effort": "low",
                 "temperature": 0, "rate_limit_source": RATE_LIMIT_SOURCE,
                 "generation_completion_cap": GEN_COMPLETION, "judge_completion_cap": JUDGE_COMPLETION},
    }
    # All retrieval rows and source indexing data are preserved from the small-model run.
    for key in ("ollama", "ollama_temperature", "generation_max_tokens", "judge_max_tokens"):
        plan.pop(key, None)
    return plan, baseline, questions


def estimate(plan: dict, baseline: dict, dataset: Dataset, questions: tuple[Query, ...]) -> dict:
    totals: dict[str, dict[str, int]] = defaultdict(lambda: {
        "requests": 0, "estimated_input_tokens": 0, "completion_token_cap": 0, "reservation_tokens": 0,
    })
    groups: dict[str, set[tuple[str, ...]]] = defaultdict(set)
    for item in baseline["retrieval_queries"]:
        groups[item["query_id"]].add(tuple(item["ranked_documents"][:PASSAGES]))

    def add(role: str, request: dict) -> None:
        reserved_input, output = token_bounds(request)
        counts = totals[role]
        counts["requests"] += 1
        counts["estimated_input_tokens"] += math.ceil(reserved_input / 3)
        counts["completion_token_cap"] += output
        counts["reservation_tokens"] += reserved_input + output
        if reserved_input + output > min(plan["groq"]["daily_tokens"], FREE_TOKENS_PER_MINUTE):
            raise ValueError("A request reservation exceeds the configured daily or free per-minute token limit.")

    for query in questions:
        for ids in sorted(groups[query.id]):
            snippets = [format_excerpt(i, *dataset.passages[doc]) for i, doc in enumerate(ids, 1)]
            add("generator", payload(plan["models"]["generator"], answer_prompt_text(query.question, snippets),
                                     ANSWER_SHAPE, judge=False))
            if query.answer is not None:
                largest = sorted(snippets, key=lambda value: -len(value.encode()))[:JUDGE_PASSAGES]
                judge_prompt = judge_prompt_text(query.question, query.answer, "\U00010000" * ANSWER_CHARS, largest)
                add("judge_maximum", payload(plan["models"]["judge"], judge_prompt, JUDGE_SHAPE, judge=True))
    estimated = sum(value["estimated_input_tokens"] + value["completion_token_cap"] for value in totals.values())
    requests = sum(value["requests"] for value in totals.values())
    reserved = sum(value["reservation_tokens"] for value in totals.values())
    return {
        "git_commit": plan["git_commit"], "dataset_version": DATASET_VERSION, "seed": SEED,
        "date": datetime.now(UTC).isoformat(), "models": plan["models"], "configuration": plan,
        "plan_sha256": fingerprint(plan), "answerable_questions": len(dataset.queries),
        "synthetic_refusal_controls": len(questions) - len(dataset.queries), "lanes": len(LANES),
        "by_role": dict(totals), "planned_requests_max": requests, "estimated_tokens_at_output_caps": estimated,
        "total_reservation_if_no_usage_reconciled": reserved, "network_requests_sent": 0,
        "illustrative_24h_budgets_at_estimate": max(math.ceil(estimated / plan["groq"]["daily_tokens"]),
                                                    math.ceil(requests / plan["groq"]["daily_requests"])),
        "method": "Exact same contexts and question order as the local baseline. One generation per distinct "
                  "ordered context and question. The estimate allows one judge request per answerable group. "
                  "Input planning uses three UTF-8 bytes per token and maximum judge candidate length. "
                  "The live ledger reserves at one byte per token plus schema, overhead, and completion cap, "
                  "then reconciles successful usage. Retries consume additional reservations. The provider's "
                  "tokenization and account-wide traffic can change actual elapsed time.",
    }


def disk_guard() -> None:
    if Path("C:/").is_absolute():
        for drive, floor in (("C:/", 5_000_000_000), ("D:/", 10_000_000_000)):
            if shutil.disk_usage(drive).free < floor:
                raise RuntimeError(f"Disk guard stopped the benchmark on {drive}.")


async def execute(root: Path, cache: Path, plan: dict, baseline: dict, dataset: Dataset,
                  questions: tuple[Query, ...], config: GroqConfig, run_id: str,
                  approval: Path | None) -> Path:
    from benchmark import measure_answers

    disk_guard()
    signature = fingerprint(plan)
    require_free_approval(approval, signature)
    token = credential(root)
    stem = f"hotpotqa-scale-groq-answers-{run_id}"
    checkpoint = cache / "runs" / f"{stem}.sqlite3"
    checkpoint.parent.mkdir(parents=True, exist_ok=True)
    ledger_identity = f"{run_id}:{signature}"
    with portalocker.Lock(str(checkpoint.with_suffix(".lock")), timeout=0):
        journal = Journal(checkpoint, plan)
        ledger = FreeLedger(cache / "groq-free-usage.sqlite3")
        try:
            if not journal.rows("retrieval"):
                journal.import_retrieval(baseline["retrieval_queries"])
            async with httpx.AsyncClient(headers={"Authorization": "Bearer " + token}, timeout=120,
                                         trust_env=False, follow_redirects=False) as client:
                model = GroqModel(config, ledger, ledger_identity, client, check_disk=disk_guard)
                await measure_answers(dataset, questions, journal, model, 1, 1, tuple(LANES),
                                      reuse_prompts=True, workers=1)
            return publish(root / "results", stem, plan, baseline["dataset"], baseline["indexing"],
                           journal.rows("retrieval"), journal.rows("answers"), ledger.calls(ledger_identity),
                           baseline["answer_queries"])
        finally:
            ledger.db.close()
            journal.close()
