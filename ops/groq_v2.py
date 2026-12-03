# ruff: noqa: E402
"""Frozen four-lane generation and sampled judging under Groq Free quotas."""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import hmac
import json
import math
import os
import random
import re
import secrets
import sqlite3
import subprocess
import sys
import time
from collections import Counter, defaultdict
from contextlib import closing, suppress
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import httpx
import portalocker
from dotenv import dotenv_values

ROOT = Path(__file__).resolve().parents[1]
CACHE = ROOT / ".benchmark-cache"
RESULTS = ROOT / "results"
sys.path.insert(0, str(ROOT / "tools"))

from benchmarking.answer_metrics import answer_scores, citation_scores, normalize_answer
from benchmarking.answers import (
    ANSWER_CHARS,
    ANSWER_SHAPE,
    JUDGE_PASSAGES,
    JUDGE_SHAPE,
    PASSAGES,
    Reply,
    answer_prompt_text,
    format_excerpt,
    judge_prompt_text,
)
from benchmarking.dataset import CACHE_NAME, SCALE_PER_KIND, SEED, Dataset, Query, load_dataset
from benchmarking.groq import (
    FREE_REQUESTS_PER_MINUTE,
    FREE_TOKENS_PER_MINUTE,
    GEN_COMPLETION,
    JUDGE_COMPLETION,
    WINDOW,
    FreeLedger,
    GroqConfig,
    MinuteWait,
    QuotaPause,
    _limit,
    payload,
    require_free_approval,
    retry_seconds,
    token_bounds,
)
from benchmarking.groq_run import comparison_plan, disk_guard
from benchmarking.journal import Journal, fingerprint
from benchmarking.report import LANES, _chart, _paired_cell, paired_answer_intervals, summarize

SELECTED = ("dense-only", "hybrid-reranker", "graph-title-reranker", "agentic-scripted-reranker")
JUDGE_SAMPLE = 100
RUN_ID = "groq-free-v4"
PREVIOUS_RUN_ID = "groq-free-v3"
ACTIVE_KEY = "C"
APPROVAL = CACHE / "groq-v4-approval.json"
OLD = CACHE / "runs/hotpotqa-scale-groq-answers-groq-free-v1.sqlite3"
QWEN = CACHE / "runs/hotpotqa-scale-answers-local-p3-local.sqlite3"
USAGE = CACHE / "groq-free-usage.sqlite3"
NEW = CACHE / "runs" / f"hotpotqa-scale-answers-{RUN_ID}.sqlite3"
PREVIOUS = CACHE / "runs" / f"hotpotqa-scale-answers-{PREVIOUS_RUN_ID}.sqlite3"
PREVIOUS_DRY_RUN = RESULTS / f"hotpotqa-{PREVIOUS_RUN_ID}-dry-run.json"
BASELINE = RESULTS / "hotpotqa-scale-answers-local-p3-local.json"
OLD_AUDIT = RESULTS / "hotpotqa-groq-free-day1-audit.json"
DRY_RUN = RESULTS / f"hotpotqa-{RUN_ID}-dry-run.json"
REFUSAL = {"unknown", "unanswerable", "insufficient context"}
STOP_ERRORS = {401, 403, 404, 429, 413, 422}
LEGACY_B_RUN = "groq-free-v2:%:B"


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8-sig"))


def write_json(path: Path, data: dict) -> None:
    temporary = path.with_suffix(path.suffix + ".part")
    temporary.write_text(json.dumps(data, indent=2, allow_nan=False) + "\n", encoding="utf-8", newline="\n")
    temporary.replace(path)


def readonly(path: Path) -> sqlite3.Connection:
    return sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)


def checked_rows(path: Path, plan_hash: str) -> dict[tuple[str, str], dict]:
    with closing(readonly(path)) as db:
        if (db.execute("PRAGMA integrity_check").fetchone()[0] != "ok"
                or db.execute("SELECT plan FROM meta WHERE id=1").fetchone()[0] != plan_hash):
            raise ValueError(f"Checkpoint integrity or plan verification failed for {path.name}.")
        return {(query, lane): json.loads(row) for query, lane, row in db.execute(
            "SELECT query_id,lane,payload FROM rows WHERE track='answers' AND replica=0"
        )}


@dataclass
class Inputs:
    plan: dict
    baseline: dict
    dataset: Dataset
    questions: tuple[Query, ...]
    ranks: dict[tuple[str, str], tuple[str, ...]]
    groups: dict[tuple[str, tuple[str, ...]], list[str]]
    reusable: dict[tuple[str, tuple[str, ...]], dict]
    limited: dict[tuple[str, str], dict]
    qwen: dict[tuple[str, str], dict]
    previous: dict[tuple[str, str], dict]


def load_inputs(config: GroqConfig) -> Inputs:
    if not (CACHE / CACHE_NAME).is_file():
        raise ValueError("Build the pinned scale dataset cache before using the offline planner.")
    if (config.generator, config.judge) != ("openai/gpt-oss-120b", "openai/gpt-oss-20b"):
        raise ValueError("The frozen comparison requires GPT-OSS 120B generation and GPT-OSS 20B judging.")
    dataset = load_dataset(CACHE, per_kind=SCALE_PER_KIND)
    old_audit = read_json(OLD_AUDIT)
    comm = subprocess.check_output(["git", "log", "-1", "--format=%H", "--", "ops/groq_v2.py"],
                                   cwd=ROOT, text=True).strip()
    if not comm:
        comm = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    plan, baseline, questions = comparison_plan(BASELINE, dataset, config, comm)
    if len(questions) != 328 or len(LANES) != 8:
        raise ValueError("The revision requires 320 answerable questions and 64 refusal lane rows.")
    old = checked_rows(OLD, old_audit["plan_sha256"])
    previous_hash = read_json(PREVIOUS_DRY_RUN)["plan_sha256"]
    previous_checkpoint_rows = checked_rows(PREVIOUS, previous_hash)
    qwen = checked_rows(QWEN, fingerprint(baseline["configuration"]))
    if baseline["git_commit"] != old_audit["configuration"]["baseline"]["git_commit"]:
        raise ValueError("The day-one checkpoint used a different frozen baseline.")
    if sha(BASELINE) != old_audit["configuration"]["baseline"]["sha256"]:
        raise ValueError("The frozen baseline artifact changed after day one.")
    ranks = {(row["query_id"], row["lane"]): tuple(row["ranked_documents"][:PASSAGES])
             for row in baseline["retrieval_queries"]}
    if set(qwen) != set(ranks):
        raise ValueError("The local baseline journal is missing lane rows.")
    groups: dict[tuple[str, tuple[str, ...]], list[str]] = defaultdict(list)
    for query in questions:
        for lane in SELECTED:
            groups[query.id, ranks[query.id, lane]].append(lane)
    complete = {query.id for query in questions if all(old.get((query.id, lane), {}).get("status") == "ok"
                                                       for lane in LANES)}
    expected_complete = old_audit["fully_checkpointed_questions"]
    if len(complete) != expected_complete:
        raise ValueError("The day-one checkpoint no longer matches its audited completed questions.")
    reusable: dict[tuple[str, tuple[str, ...]], dict] = {}
    limited: dict[tuple[str, str], dict] = {}
    for (qid, lane), row in old.items():
        if row["status"] != "ok" or not row.get("answer"):
            continue
        key = (qid, ranks[qid, lane])
        if key in groups:
            previous = reusable.setdefault(key, row)
            if previous["answer"] != row["answer"] or previous["citation_handles"] != row["citation_handles"]:
                raise ValueError("Identical frozen contexts have inconsistent saved generations.")
        if qid in complete and lane not in SELECTED:
            limited[qid, lane] = row
    cap = _limit("GROQ_DAILY_TOKEN_BUDGET_C", 180_000, 180_000)
    requests = _limit("GROQ_DAILY_REQUEST_BUDGET_C", config.daily_requests, config.daily_requests)
    plan.update({
        "profile": "groq-four-lane-sampled-judge", "baseline_role": "Qwen3 0.6B full-lane baseline",
        "execution_source_sha256": sha(Path(__file__)), "plan_reference_sha256": sha(BASELINE),
        "dependency_source_sha256": {name: sha(ROOT / "tools" / "benchmarking" / name)
                                     for name in ("answers.py", "answer_metrics.py", "dataset.py", "groq.py",
                                                  "groq_run.py", "journal.py", "report.py")},
        "checkpoint_input_sha256": {"day_one": sha(OLD), "local_baseline": sha(QWEN)},
        "generation_lanes": list(SELECTED), "judge_sample": JUDGE_SAMPLE, "judge_stratification_seed": SEED,
        "previous_plan_sha256": previous_hash,
        "generation_key_aliases": [ACTIVE_KEY], "judge_key_alias": ACTIVE_KEY, "quota_ledger_identity": "salted-hmac-sha256",
        "judge_stratification": ["lane", "question_type", "token_overlap"],
        "judge_excerpts": "Up to two cited excerpts only", "judge_cap": JUDGE_COMPLETION,
        "generation_cap": GEN_COMPLETION, "hosted_repeats": 1, "daily_token_caps": {ACTIVE_KEY: cap},
        "daily_request_caps": {ACTIVE_KEY: requests}, "shared_organization_quota": False,
        "quota_scope": "Separate organizations attested by owner. C handles all pending dispatches while A and B remain idle.",
        "attempt_policy": "One dispatch per prompt. Schema HTTP 400 counts as a failure. HTTP 429 records the rejected row, waits for that key's cooldown, then advances the queue.",
        "label_kind": "LLM reference labels (not human)", "day_one_completed_questions": sorted(complete),
        "day_one_run_identity": f"groq-free-v1:{old_audit['plan_sha256']}",
    })
    plan["models"]["local_baseline"] = "qwen3:0.6b"
    return Inputs(plan, baseline, dataset, questions, ranks, dict(groups), reusable, limited, qwen,
                  previous_checkpoint_rows)


def controls(questions: tuple[Query, ...]) -> set[str]:
    return {query.id for query in questions if query.answer is None}


def token_window(generation: float, judge: float, generation_requests: int, judge_requests: int, plan: dict) -> int:
    return max(math.ceil((generation + judge) / plan["daily_token_caps"][ACTIVE_KEY]),
               math.ceil((generation_requests + judge_requests) / plan["daily_request_caps"][ACTIVE_KEY]))


def dry_run(data: Inputs, ledger: DispatchLedger) -> dict:
    plan = data.plan
    synthetic = controls(data.questions)
    complete = set(plan["day_one_completed_questions"])
    measured = [row["generation_tokens"] for (qid, _), row in data.reusable.items() if qid in complete]
    if not measured:
        raise ValueError("No measured day-one tokens are available for the selected context groups.")
    old_scope = plan["day_one_run_identity"]
    with closing(readonly(USAGE)) as db:
        j_count, j_tokens = db.execute("""
            SELECT COUNT(*),SUM(tokens) FROM attempts WHERE run=? AND model=? AND state='succeeded'
        """, (old_scope, plan["models"]["judge"])).fetchone()
        now = time.time()
        reserved = {ACTIVE_KEY: ledger.used(ACTIVE_KEY, now)}
    if not j_count:
        raise ValueError("No measured day-one judge calls are available.")
    mean_gen, mean_judge = sum(measured) / len(measured), j_tokens / j_count
    remaining_groups = {key for key, lanes in data.groups.items() if key not in data.reusable
                        and any((key[0], lane) not in data.previous for lane in lanes)}
    refusal_rows = len(synthetic) * len(LANES)
    judge_max = JUDGE_SAMPLE + refusal_rows
    estimate = token_window(len(remaining_groups) * mean_gen, judge_max * mean_judge,
                            len(remaining_groups), judge_max, plan)
    qmap = {query.id: query for query in data.questions}
    max_a = max((sum(token_bounds(payload(plan["models"]["generator"], answer_prompt_text(
        qmap[qid].question, excerpts(data.dataset, ids)
    ), ANSWER_SHAPE, judge=False))) for qid, ids in remaining_groups), default=0)
    max_b = max(sum(token_bounds(payload(plan["models"]["judge"], judge_prompt_text(
        qmap[qid].question, qmap[qid].answer or "UNKNOWN", "\U00010000" * ANSWER_CHARS,
        sorted(excerpts(data.dataset, ids), key=lambda text: -len(text.encode()))[:JUDGE_PASSAGES]
    ), JUDGE_SHAPE, judge=True))) for (qid, _), ids in data.ranks.items())
    if max(max_a, max_b) > min(FREE_TOKENS_PER_MINUTE, plan["daily_token_caps"][ACTIVE_KEY]):
        raise ValueError("At least one quota cap cannot accommodate a single request reservation.")
    return {
        "date": datetime.now(UTC).isoformat(), "git_commit": plan["git_commit"],
        "models": plan["models"], "dataset_version": plan["dataset_version"], "seed": SEED,
        "configuration": plan, "plan_sha256": fingerprint(plan), "network_requests_sent": 0,
        "answerable_questions": len(data.questions) - len(synthetic), "synthetic_refusal_lane_rows": refusal_rows,
        "hosted_refusal_lane_rows": len(synthetic) * len(SELECTED), "retained_qwen_refusal_lane_rows": len(synthetic) * 4,
        "hosted_lanes": list(SELECTED), "day_one_fully_checkpointed_questions": len(complete),
        "day_one_selected_lane_rows_reusable": sum(len(data.groups[key]) for key in data.reusable),
        "groq_limited_subset_rows": len(data.limited), "remaining_generation_requests_max": len(remaining_groups),
        "sampled_judge_requests_max": judge_max, "measured_day_one_selected_generation_groups": len(measured),
        "measured_day_one_selected_generation_tokens": sum(measured),
        "measured_generator_tokens_per_complete_question": sum(measured) / len(complete),
        "measured_generator_tokens_per_shared_context": mean_gen,
        "measured_old_judge_calls": j_count, "measured_old_judge_tokens_per_call": mean_judge,
        "estimated_generation_tokens_remaining": math.ceil(len(remaining_groups) * mean_gen),
        "estimated_judge_tokens_remaining": math.ceil(judge_max * mean_judge),
        "maximum_per_request_reservation": {"generation": max_a, "judge": max_b},
        "estimated_rolling_windows_lower": estimate,
        "current_key_windows": {slot: {"tokens": usage[0], "requests": usage[1]}
                                for slot, usage in reserved.items()},
        "previous_checkpoint_answer_rows": len(data.previous),
        "method": "Measured selected Day 1 generation groups and old cited-only judge calls. Day 1 used the same "
                  "generation contexts and cap. Judging is projected from the old judge mean because no new calls "
                  "were sent. The estimate assumes 100 answerable judge calls and every nonempty refusal row. "
                  "Key C handles both jobs within one rolling quota. "
                  "Actual usage and provider cooldowns can shift the finish date."
    }


def credentials() -> dict[str, str]:
    path = ROOT / ".env"
    ignored = subprocess.run(["git", "check-ignore", "--quiet", "--", ".env"], cwd=ROOT, check=False)
    if ignored.returncode or not path.is_file() or path.is_symlink():
        raise ValueError("Use the ignored repository .env file for credentials.")
    entries = dotenv_values(path, interpolate=False)
    key = entries.get("GROQ_API_KEY_C") or ""
    if not re.fullmatch(r"gsk_[A-Za-z0-9_-]+", key):
        raise ValueError("The approved run requires GROQ_API_KEY_C in the ignored .env.")
    return {ACTIVE_KEY: key}


def window_wait(rows: list[tuple[float, int]], now: float, window: float, cost: int,
                token_cap: int, request_cap: int) -> float:
    tokens = sum(used for _, used in rows)
    requests = len(rows)
    for oldest, used in rows:
        if tokens + cost <= token_cap and requests < request_cap:
            return 0.0
        tokens -= used
        requests -= 1
        if tokens + cost <= token_cap and requests < request_cap:
            return max(0.05, oldest + window - now)
    return 0.0


class DispatchLedger(FreeLedger):
    """Associate dispatched attempts with a private installation-salted key identity."""

    def __init__(self, path: Path, keys: dict[str, str]) -> None:
        super().__init__(path)
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            self.db.execute("CREATE TABLE IF NOT EXISTS key_salt (id INTEGER PRIMARY KEY CHECK(id=1), value BLOB)")
            self.db.execute("CREATE TABLE IF NOT EXISTS attempt_key (id INTEGER PRIMARY KEY, fingerprint TEXT NOT NULL)")
            self.db.execute("CREATE INDEX IF NOT EXISTS attempt_key_fingerprint ON attempt_key(fingerprint)")
            self.db.execute("CREATE TABLE IF NOT EXISTS identity_cooldowns (fingerprint TEXT PRIMARY KEY, until REAL)")
            saved = self.db.execute("SELECT value FROM key_salt WHERE id=1").fetchone()
            salt = saved[0] if saved else secrets.token_bytes(32)
            self.identities = {slot: hmac.new(salt, key.encode(), hashlib.sha256).hexdigest() for slot, key in keys.items()}
            self.legacy_a = hmac.new(salt, b"legacy-unfingerprinted-key-a", hashlib.sha256).hexdigest()
            if not saved:
                if "B" not in self.identities:
                    raise ValueError("Key C requires the existing fingerprint ledger from v3.")
                self.db.execute("INSERT INTO key_salt VALUES(1,?)", (salt,))
                self.db.execute("INSERT INTO attempt_key SELECT id, CASE WHEN run LIKE ? THEN ? ELSE ? END FROM attempts",
                                (LEGACY_B_RUN, self.identities["B"], self.legacy_a))
                if self.db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='key_cooldowns'").fetchone():
                    self.db.execute("INSERT INTO identity_cooldowns SELECT CASE WHEN slot='B' THEN ? ELSE ? END, until "
                                    "FROM key_cooldowns", (self.identities["B"], self.legacy_a))

    def key_ref(self, slot: str) -> str:
        return f"{slot}:{self.identities[slot][:12]}"

    def used(self, slot: str, now: float) -> tuple[int, int]:
        tokens, requests = self.db.execute("""
            SELECT COALESCE(SUM(tokens),0),COUNT(*) FROM attempts JOIN attempt_key USING(id)
            WHERE at>? AND fingerprint=?
        """, (now - WINDOW, self.identities[slot])).fetchone()
        return int(tokens), int(requests)

    def reserve_slot(self, slot: str, run: str, label: str, model: str, signature: str, tokens: int,
                     plan: dict, now: float) -> int:
        token_cap = plan["daily_token_caps"][slot]
        if tokens > min(token_cap, FREE_TOKENS_PER_MINUTE):
            raise ValueError("Request reservation exceeds the configured token ceiling.")
        identity = self.identities[slot]
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            cooldown = self.db.execute("SELECT until FROM identity_cooldowns WHERE fingerprint=?", (identity,)).fetchone()
            if cooldown and cooldown[0] > now:
                raise MinuteWait(cooldown[0] - now)
            rows = self.db.execute("""
                SELECT at,tokens FROM attempts JOIN attempt_key USING(id)
                WHERE at>? AND fingerprint=? ORDER BY at
            """, (now - WINDOW, identity)).fetchall()
            daily_wait = window_wait(rows, now, WINDOW, tokens, token_cap, plan["daily_request_caps"][slot])
            minute_wait = window_wait([row for row in rows if row[0] > now - 60], now, 60, tokens,
                                      FREE_TOKENS_PER_MINUTE, FREE_REQUESTS_PER_MINUTE)
            if delay := max(daily_wait, minute_wait):
                raise MinuteWait(delay)
            cursor = self.db.execute("""
                INSERT INTO attempts(run,label,model,request,at,tokens,state) VALUES(?,?,?,?,?,?,'reserved')
            """, (run, label, model, signature, now, tokens))
            assert cursor.lastrowid is not None
            self.db.execute("INSERT INTO attempt_key VALUES(?,?)", (cursor.lastrowid, identity))
            return cursor.lastrowid

    def finish_slot(self, slot: str, attempt: int, cooldown: float, *, reply: Reply | None = None,
                    error: str | None = None) -> None:
        with self.db:
            if cooldown:
                self.db.execute("""
                    INSERT INTO identity_cooldowns VALUES(?,?) ON CONFLICT(fingerprint) DO UPDATE SET until=MAX(until,excluded.until)
                """, (self.identities[slot], cooldown))
            self.finish(attempt, reply=reply, error=error)


@dataclass(frozen=True)
class Dispatch:
    reply: Reply | None = None
    error: str | None = None
    pause: str | None = None
    key_ref: str | None = None


async def send_once(ledger: DispatchLedger, clients: dict[str, httpx.AsyncClient], config: GroqConfig, plan: dict,
                    slots: tuple[str, ...], label: str, request: dict, *, reservation: int | None = None) -> Dispatch:
    disk_guard()
    run = f"{RUN_ID}:{fingerprint(plan)}"
    signature = fingerprint(request)
    previous = ledger.db.execute("""
        SELECT run,state,reply,error,fingerprint FROM attempts JOIN attempt_key USING(id)
        WHERE (run LIKE ? OR run LIKE ?) AND label=? AND request=? ORDER BY id DESC LIMIT 1
    """, (run + ":%", f"{PREVIOUS_RUN_ID}:{plan.get('previous_plan_sha256', '-')}:%", label, signature)).fetchone()
    if previous:
        previous_run, state, saved, error, identity = previous
        key_ref = f"{previous_run[-1]}:{identity[:12]}"
        if state == "succeeded":
            return Dispatch(reply=Reply(**json.loads(saved)), key_ref=key_ref)
        pause = "Resolve the saved provider configuration error before continuing." if error in {
            f"http_{code}" for code in STOP_ERRORS if code != 429
        } else None
        return Dispatch(error=error or "interrupted_unknown", pause=pause, key_ref=key_ref)

    reserved = reservation if reservation is not None else sum(token_bounds(request))
    while True:
        disk_guard()
        waits = []
        for slot in slots:
            try:
                acquired = ledger.reserve_slot(slot, f"{run}:{slot}", label, request["model"], signature, reserved,
                                               plan, time.time())
                break
            except MinuteWait as wait:
                waits.append(wait.seconds)
        else:
            await asyncio.sleep(min(20, *waits))
            continue
        break
    key_ref = ledger.key_ref(slot)
    start = time.perf_counter()
    try:
        response = await clients[slot].post(config.base_url + "/chat/completions", json=request)
    except httpx.TransportError as error:
        reason = type(error).__name__
        ledger.finish(acquired, error=reason)
        return Dispatch(error=reason, key_ref=key_ref)
    latency = (time.perf_counter() - start) * 1000
    if response.is_success:
        try:
            body = response.json()
            spent_in = body["usage"]["prompt_tokens"]
            spent_out = body["usage"]["completion_tokens"]
            content = body["choices"][0]["message"]["content"]
            if (body["model"] != request["model"] or not isinstance(content, str)
                    or any(type(n) is not int or n < 0 for n in (spent_in, spent_out))):
                raise ValueError("Invalid provider output.")
            reply = Reply(content, spent_in, spent_out, 0, latency)
        except (TypeError, ValueError, KeyError, IndexError):
            ledger.finish(acquired, error="invalid_provider_response")
            return Dispatch(error="invalid_provider_response", key_ref=key_ref)
        over = spent_in + spent_out > reserved
        ledger.finish_slot(slot, acquired, time.time() + WINDOW if over else 0, reply=reply)
        return Dispatch(reply=reply, key_ref=key_ref)
    reason = f"http_{response.status_code}"
    if response.status_code == 400:
        try:
            if response.json()["error"]["code"] == "json_validate_failed":
                reason = "groq_json_validate_failed"
        except (TypeError, ValueError, KeyError):
            pass
    if response.status_code == 429:
        now = time.time()
        header = response.headers.get("retry-after")
        delay = retry_seconds(header, now, 1) if header else 60
        ledger.finish_slot(slot, acquired, now + delay, error=reason)
        return Dispatch(error=reason, key_ref=key_ref)
    ledger.finish(acquired, error=reason)
    stop = f"Groq configuration or request failed ({reason})." if response.status_code in STOP_ERRORS or reason == "http_400" else None
    return Dispatch(error=reason, pause=stop, key_ref=key_ref)


def excerpts(dataset: Dataset, ids: tuple[str, ...]) -> list[str]:
    return [format_excerpt(i, *dataset.passages[doc]) for i, doc in enumerate(ids, 1)]


def score(dataset: Dataset, query: Query, ids: tuple[str, ...], outcome: Dispatch) -> dict:
    if outcome.reply is None:
        return {"status": "failed", "error": outcome.error, "kind": query.kind}
    reply = outcome.reply
    try:
        body = json.loads(reply.text)
        answer, handles = body["answer"], body["citations"]
        if (not isinstance(answer, str) or not answer.strip() or len(answer) > ANSWER_CHARS
                or not isinstance(handles, list) or any(type(i) is not int for i in handles)):
            raise ValueError("Invalid answer format.")
    except (TypeError, ValueError, KeyError):
        return {"status": "failed", "error": "invalid_answer_contract", "kind": query.kind}
    handles = list(dict.fromkeys(handles))
    valid = {index: ids[index - 1] for index in handles if 1 <= index <= len(ids)}
    refused = normalize_answer(answer) in REFUSAL
    em = f1 = precision = recall = None
    snippets = excerpts(dataset, ids)
    if query.answer is not None:
        em, f1 = (0.0, 0.0) if refused else answer_scores(answer, query.answer)
        precision, recall = citation_scores(
            query.supporting, dataset.sentences,
            {doc: snippets[i - 1].partition("\n")[2] for i, doc in valid.items()} if not refused else {},
            len(handles) - len(valid),
        )
    return {"status": "ok", "kind": query.kind, "answer": answer, "answerable": query.answer is not None,
            "refused": refused, "exact_match": em, "token_f1": f1, "citation_precision": precision,
            "citation_recall": recall, "citation_handles": handles, "cited_docs": list(valid.values()),
            "refusal_accuracy": float(refused) if query.answer is None else None,
            "false_refusal": float(refused) if query.answer is not None else None,
            "generation_tokens": reply.tokens_in + reply.tokens_out, "latency_ms": reply.latency_ms}


def judge_selection(rows: list[dict]) -> list[dict]:
    valid = [row for row in rows if row["status"] == "ok" and row.get("answer", "").strip()
             and row.get("exact_match") != 1]
    refusals = [row for row in valid if not row["answerable"]]
    pools: dict[tuple, list[dict]] = defaultdict(list)
    rng = random.Random(SEED)
    for row in valid:
        if row["answerable"]:
            pools[row["lane"], row["kind"], bool(row.get("token_f1"))].append(row)
    for pool in pools.values():
        rng.shuffle(pool)
    strata = sorted(pools)
    rng.shuffle(strata)
    selected: list[dict] = []
    while len(selected) < JUDGE_SAMPLE and any(pools.values()):
        for key in strata:
            if pools[key]:
                selected.append(pools[key].pop())
                if len(selected) == JUDGE_SAMPLE:
                    break
    return refusals + selected


def without_old_judge(row: dict, model: str, source: str) -> dict:
    metrics = {key: value for key, value in row.items() if not key.startswith("judge_")
               and key not in {"correctness", "hallucination", "shared_prompt_source_lane"}}
    return {**metrics, "generator_model": model, "generation_source": source}


def seed_answers(data: Inputs, journal: Journal, ledger: DispatchLedger) -> None:
    old_a = f"A:{ledger.legacy_a[:12]}"
    for (qid, lane), row in data.previous.items():
        source = row.get("generation_source")
        if source in {"groq-free-v1", "groq-free-v2"} and not row.get("generation_key_ref"):
            row = {**row, "generation_key_ref": old_a}
        journal.put("answers", 0, qid, lane, row)
    with closing(readonly(PREVIOUS)) as previous:
        for replica, qid, lane, payload_json in previous.execute(
            "SELECT replica,query_id,lane,payload FROM rows WHERE track='judge'"
        ):
            journal.put("judge", replica, qid, lane, json.loads(payload_json))
    for (qid, lane), row in data.qwen.items():
        if lane not in SELECTED:
            journal.put("answers", 0, qid, lane, without_old_judge(row, "qwen3:0.6b", "local-baseline"))
    model = data.plan["models"]["generator"]
    for (qid, ids), row in data.reusable.items():
        for lane in data.groups[qid, ids]:
            journal.put("answers", 0, qid, lane, {**without_old_judge(row, model, "groq-free-v1"),
                                                  "generation_key_ref": old_a})


def remaining_generation(data: Inputs, journal: Journal) -> list[tuple[str, tuple[str, ...]]]:
    return [key for key, lanes in data.groups.items()
            if any(journal.get("answers", 0, key[0], lane) is None for lane in lanes)]


async def generate(data: Inputs, journal: Journal, ledger: DispatchLedger, clients: dict[str, httpx.AsyncClient],
                   config: GroqConfig) -> None:
    query_by_id = {query.id: query for query in data.questions}
    model = config.generator
    for qid, ids in remaining_generation(data, journal):
        lanes = data.groups[qid, ids]
        request = payload(model, answer_prompt_text(query_by_id[qid].question, excerpts(data.dataset, ids)),
                          ANSWER_SHAPE, judge=False)
        outcome = await send_once(ledger, clients, config, data.plan, (ACTIVE_KEY,),
                                  f"0:{qid}:{lanes[0]}:generation", request)
        row = {**score(data.dataset, query_by_id[qid], ids, outcome),
               "generator_model": model, "generation_source": RUN_ID, "generation_key_ref": outcome.key_ref}
        for lane in lanes:
            journal.put("answers", 0, qid, lane, row)
        if outcome.pause:
            raise QuotaPause(outcome.pause)


def judge_result(outcome: Dispatch) -> dict:
    if outcome.reply is None:
        return {"status": "failed", "judge_failure": outcome.error}
    try:
        parsed = json.loads(outcome.reply.text)
        correct, supported = parsed["correct"], parsed["supported"]
        if type(correct) is not bool or type(supported) is not bool:
            raise ValueError("Expected booleans.")
    except (TypeError, ValueError, KeyError):
        return {"status": "failed", "judge_failure": "invalid_judge_contract"}
    return {"status": "ok", "judge_raw_correctness": float(correct), "judge_raw_supported": float(supported),
            "judge_tokens": outcome.reply.tokens_in + outcome.reply.tokens_out}


async def judge_sample(data: Inputs, journal: Journal, ledger: DispatchLedger, clients: dict[str, httpx.AsyncClient],
                       config: GroqConfig) -> None:
    queries = {query.id: query for query in data.questions}
    for row in judge_selection(journal.rows("answers")):
        qid, lane = row["query_id"], row["lane"]
        if journal.get("judge", 0, qid, lane) is not None:
            continue
        query = queries[qid]
        ids = data.ranks[qid, lane]
        cited = [format_excerpt(ids.index(doc) + 1, *data.dataset.passages[doc])
                 for doc in row.get("cited_docs", []) if doc in ids][:JUDGE_PASSAGES]
        request = payload(config.judge, judge_prompt_text(query.question, query.answer or "UNKNOWN", row["answer"], cited),
                          JUDGE_SHAPE, judge=True)
        outcome = await send_once(ledger, clients, config, data.plan, (ACTIVE_KEY,), f"0:{qid}:{lane}:judge", request)
        journal.put("judge", 0, qid, lane, {**judge_result(outcome), "judge_model": config.judge,
                                            "judge_key_ref": outcome.key_ref})
        if outcome.pause:
            raise QuotaPause(outcome.pause)


def report(data: Inputs, journal: Journal, ledger: DispatchLedger) -> None:
    answer_rows = journal.rows("answers")
    if len(answer_rows) != len(data.questions) * len(LANES):
        raise ValueError("Cannot publish an incomplete set of answer rows.")
    judge_rows = journal.rows("judge")
    if len(judge_rows) != len(judge_selection(answer_rows)):
        raise ValueError("Cannot publish an incomplete judge sample.")
    plan = data.plan
    metrics = summarize(answer_rows, 1, "answers", tuple(LANES))
    hosted = [row for row in answer_rows if row["lane"] in SELECTED]
    paired = paired_answer_intervals(hosted)
    local = [{**row, "lane": lane, "query_id": qid, "repeat": 0} for (qid, lane), row in data.qwen.items()]
    paired_local = paired_answer_intervals(hosted, local)
    effects = {(row["lane"], row["metric"]): row for row in paired}
    limited = [{**without_old_judge(row, plan["models"]["generator"], "Groq, limited subset"),
                "generation_key_ref": f"A:{ledger.legacy_a[:12]}", "lane": lane, "query_id": qid, "repeat": 0}
               for (qid, lane), row in sorted(data.limited.items())]
    previous_hash = plan["previous_plan_sha256"]
    calls = {slot: ledger.calls(f"{PREVIOUS_RUN_ID}:{previous_hash}:{slot}") for slot in ("A", "B")}
    calls[ACTIVE_KEY] = ledger.calls(f"{RUN_ID}:{fingerprint(plan)}:{ACTIVE_KEY}")
    judge_failures = Counter(row["judge_failure"] for row in judge_rows if row["status"] == "failed")
    judge_coverage = Counter(row["status"] for row in judge_rows)
    exact_guards = [{"query_id": row["query_id"], "lane": row["lane"], "correctness": 1.0}
                    for row in answer_rows if row.get("exact_match") == 1]
    guarded = {(row["query_id"], row["lane"]) for row in exact_guards}
    assert all((row["query_id"], row["lane"]) not in guarded for row in judge_rows)
    leaderboard_fields = {
        "answer_exact_match": "exact_match", "answer_token_f1": "token_f1",
        "citation_precision": "citation_precision", "citation_recall": "citation_recall",
        "refusal_accuracy": "refusal_accuracy", "tokens_per_query": "generation_tokens",
    }
    leaderboard = [{"strategy": lane, **{
        key: entry["metrics"][field]["mean"] for key, field in leaderboard_fields.items()
    }} for lane, entry in metrics.items() if entry["scored_rows"]]
    out = {
        "record_type": "benchmark", "schema_version": 1, "rows": leaderboard,
        "date": datetime.now(UTC).isoformat(), "git_commit": plan["git_commit"],
        "dataset_version": plan["dataset_version"], "seed": SEED, "models": plan["models"],
        "configuration": plan, "plan_sha256": fingerprint(plan), "primary_metrics": metrics,
        "answers": [{key: value for key, value in row.items() if key != "answer"} for row in answer_rows],
        "groq_limited_subset": [{key: value for key, value in row.items() if key != "answer"} for row in limited],
        "paired_groq_lanes": paired, "paired_same_lanes_vs_qwen": paired_local,
        "judge_rows": judge_rows, "judge_failures": dict(judge_failures),
        "judge_exact_match_guards": exact_guards,
        "judge_coverage": dict(judge_coverage), "calls_by_key_alias": calls,
    }
    dst = RESULTS / f"hotpotqa-{RUN_ID}.json"
    lines = ["# HotpotQA Groq four-lane comparison", "",
             "The controlled Groq comparison uses a single hosted repeat with GPT-OSS 120B generation and "
             "GPT-OSS 20B sampled judging. The Qwen3 0.6B baseline supplies the four other full lanes. "
             "Related qualitative labels are LLM reference labels (not human).",
             "", "EM, F1 and citation precision use deterministic reference scoring. The mixed-model table "
             "reports point estimates. Paired comparisons use only the four Groq generation lanes.", "",
             "| Lane | Generator | EM | F1 | Citation precision | Refusal accuracy | Paired EM / F1 vs. reranked hybrid, CI excludes zero | Failed or excluded |",
             "| --- | --- | ---: | ---: | ---: | ---: | --- | ---: |"]
    for lane, entry in metrics.items():
        model = plan["models"]["generator"] if lane in SELECTED else "qwen3:0.6b"
        values = [entry["metrics"][name]["mean"] for name in (
            "exact_match", "token_f1", "citation_precision", "refusal_accuracy",
        )]
        formatted = [f"{value:.3f}" if value is not None else "—" for value in values]
        comparison = "—"
        if lane == "hybrid-reranker":
            comparison = "Reference"
        elif lane in SELECTED:
            comparison = "<br>".join(_paired_cell(effects.get((lane, metric)), label)
                                     for label, metric in (("EM", "exact_match"), ("F1", "token_f1")))
        lines.append("| " + " | ".join([lane, model, *formatted, comparison,
                                           str(entry["failed_rows"] + entry["excluded_rows"])]) + " |")
    lines.extend(["", "## Groq, limited subset", "",
                  f"The earlier full-lane run covers {len(limited)} extra lane answers on "
                  f"{len(plan['day_one_completed_questions'])} questions. Those rows are included as a separately "
                  "labeled subset in the JSON. They retain the original Groq model and reference scores.", "",
                  "## Sampled judge", "",
                  f"Raw verdicts are available for {judge_coverage['ok']} sampled rows. "
                  f"The judge has {judge_coverage['failed']} recorded failures, including "
                  f"{judge_failures['groq_json_validate_failed']} schema rejections. The exact-match guard "
                  f"skipped {len(exact_guards)} rows before dispatch. Empty outputs were also "
                  "ineligible. Each sampled prompt carries at most two cited excerpts.", "",
                  "## Same-lane paired differences versus the Qwen3 0.6B small-model baseline", ""])
    lines.extend(f"- {row['lane']}. {_paired_cell(row, row['metric'])}" for row in paired_local)
    lines.extend(["", f"![Deterministic answer metrics]({dst.stem}-answers.png)", ""])
    _chart(dst.with_name(dst.stem + "-answers.png"), metrics, ("exact_match", "token_f1"), "Deterministic answer metrics")
    dst.with_suffix(".md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    write_json(dst, out)


def progress_line(data: Inputs, journal: Journal, ledger: DispatchLedger, estimate: dict, status: str) -> None:
    remaining = len(remaining_generation(data, journal))
    scheduled = judge_selection(journal.rows("answers")) if remaining == 0 else None
    judges = len(scheduled) if scheduled is not None else estimate["sampled_judge_requests_max"]
    judges -= len(journal.rows("judge"))
    windows = token_window(remaining * estimate["measured_generator_tokens_per_shared_context"],
                           judges * estimate["measured_old_judge_tokens_per_call"], remaining, judges, data.plan)
    used, _ = ledger.used(ACTIVE_KEY, time.time())
    now = datetime.now(UTC).isoformat(timespec="seconds")
    print(f"{now} {RUN_ID} {status} | PID {os.getpid()} | {ACTIVE_KEY} {used:,} tokens | "
          f"{remaining} generation requests left | {judges} judge requests left | estimated windows remaining {windows}", flush=True)


async def heartbeat(data: Inputs, journal: Journal, ledger: DispatchLedger, estimate: dict) -> None:
    while True:
        await asyncio.sleep(600)
        progress_line(data, journal, ledger, estimate, "running")


async def execute(data: Inputs, config: GroqConfig) -> int:
    saved = read_json(DRY_RUN)
    if saved["plan_sha256"] != fingerprint(data.plan):
        raise ValueError("The current configuration differs from the recorded dry run.")
    require_free_approval(APPROVAL, saved["plan_sha256"])
    keys = credentials()
    with (portalocker.Lock(str(OLD.with_suffix(".lock")), timeout=0),
          portalocker.Lock(str(PREVIOUS.with_suffix(".lock")), timeout=0),
          portalocker.Lock(str(NEW.with_suffix(".lock")), timeout=0)):
        if sha(OLD) != data.plan["checkpoint_input_sha256"]["day_one"]:
            raise ValueError("The day-one checkpoint changed after the planning read.")
        journal = Journal(NEW, data.plan)
        ledger = DispatchLedger(USAGE, keys)
        try:
            seed_answers(data, journal, ledger)
            progress_line(data, journal, ledger, saved, "started")
            pulse = asyncio.create_task(heartbeat(data, journal, ledger, saved))
            try:
                async with httpx.AsyncClient(headers={"Authorization": "Bearer " + keys[ACTIVE_KEY]}, timeout=120,
                                             trust_env=False, follow_redirects=False) as client:
                    clients = {ACTIVE_KEY: client}
                    await generate(data, journal, ledger, clients, config)
                    await judge_sample(data, journal, ledger, clients, config)
            finally:
                pulse.cancel()
                with suppress(asyncio.CancelledError):
                    await pulse
            report(data, journal, ledger)
            progress_line(data, journal, ledger, saved, "completed")
        except QuotaPause as error:
            progress_line(data, journal, ledger, saved, f"paused ({error})")
            return 1
        finally:
            ledger.db.close()
            journal.close()
    return 0


async def probe_key_c(data: Inputs, config: GroqConfig, ledger: DispatchLedger, key: str) -> int:
    request = {"model": config.generator, "messages": [{"role": "user", "content": "Reply OK."}],
               "max_completion_tokens": 32, "temperature": 0, "reasoning_effort": "low", "include_reasoning": False}
    before = ledger.used(ACTIVE_KEY, time.time())
    async with httpx.AsyncClient(headers={"Authorization": "Bearer " + key}, timeout=20,
                                 trust_env=False, follow_redirects=False) as client:
        outcome = await send_once(ledger, {ACTIVE_KEY: client}, config, data.plan, (ACTIVE_KEY,),
                                  f"rotation-probe:{ledger.key_ref(ACTIVE_KEY)}", request, reservation=256)
    after = ledger.used(ACTIVE_KEY, time.time())
    state = "verified" if outcome.reply else outcome.error
    record = {key: data.plan[key] for key in ("git_commit", "models", "dataset_version")}
    record.update({"configuration": data.plan, "plan_sha256": fingerprint(data.plan), "seed": SEED,
                   "date": datetime.now(UTC).isoformat(), "status": state,
                   "before_rolling_tokens": before[0], "after_rolling_tokens": after[0],
                   "probe_requests_used": max(0, after[1] - before[1])})
    write_json(RESULTS / "hotpotqa-groq-key-c-probe.json", record)
    print(json.dumps({"status": state, "before_rolling_tokens": before[0], "after_rolling_tokens": after[0]}), flush=True)
    return 0 if outcome.reply or outcome.error == "http_429" else 1


def stage_approval(estimate: dict) -> None:
    start = (subprocess.run(["git", "check-ignore", "--quiet", "--", str(APPROVAL)], cwd=ROOT, check=False))
    if start.returncode:
        raise ValueError("The approval file must be ignored by Git.")
    if APPROVAL.is_file():
        old = read_json(APPROVAL)
        if old.get("plan_sha256") == estimate["plan_sha256"]:
            return
        if old.get("plan_sha256") != read_json(OLD_AUDIT)["plan_sha256"] and old.get("approved"):
            raise ValueError("A different approved plan is present. Keep that approval explicit.")
        archive = CACHE / "groq-v1-approval.json"
        if old.get("plan_sha256") == read_json(OLD_AUDIT)["plan_sha256"]:
            previous = APPROVAL.read_bytes()
            if not archive.exists():
                with archive.open("xb") as handle:
                    handle.write(previous)
            elif archive.read_bytes() != previous:
                raise ValueError("The existing v1 approval backup differs from the active v1 approval.")
    write_json(APPROVAL, {"approved": False, "groq_free_plan_confirmed": False,
                          "plan_sha256": estimate["plan_sha256"]})


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--dry-run", action="store_true")
    mode.add_argument("--resume", action="store_true")
    mode.add_argument("--verify-key-c", action="store_true")
    parser.add_argument("--stage-approval", action="store_true")
    args = parser.parse_args()
    if args.stage_approval and not args.dry_run:
        parser.error("--stage-approval requires --dry-run.")
    try:
        disk_guard()
        config = GroqConfig.from_env()
        data = load_inputs(config)
        if args.dry_run or args.verify_key_c:
            keys = credentials()
            with (portalocker.Lock(str(OLD.with_suffix(".lock")), timeout=0),
                  portalocker.Lock(str(PREVIOUS.with_suffix(".lock")), timeout=0),
                  portalocker.Lock(str(NEW.with_suffix(".lock")), timeout=0)):
                ledger = DispatchLedger(USAGE, keys)
                with closing(ledger.db):
                    if args.verify_key_c:
                        require_free_approval(APPROVAL, fingerprint(data.plan))
                        return asyncio.run(probe_key_c(data, config, ledger, keys[ACTIVE_KEY]))
                    draft = dry_run(data, ledger)
                    write_json(DRY_RUN, draft)
                    if args.stage_approval:
                        stage_approval(draft)
                    print(json.dumps({key: value for key, value in draft.items() if key != "configuration"}, indent=2))
                    return 0
        return asyncio.run(execute(data, config))
    except (ValueError, KeyError, OSError, RuntimeError, sqlite3.Error, portalocker.LockException) as error:
        print(f"{RUN_ID} stopped: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
