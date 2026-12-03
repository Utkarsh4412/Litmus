"""Offline checks for selective judging and one-dispatch recovery."""

from __future__ import annotations

import time
from types import SimpleNamespace

import httpx
import pytest
from ops import groq_v2
from ops.groq_v2 import (
    RUN_ID,
    DispatchLedger,
    GroqConfig,
    fingerprint,
    judge_selection,
    send_once,
    token_window,
)

from litmus.evaluation.benchmark_results import read_benchmarks

CONFIG = GroqConfig("https://api.groq.com/openai/v1", "openai/gpt-oss-120b", "openai/gpt-oss-20b", 180_000, 900)
KEYS = {"A": "fixture-a", "B": "fixture-b"}
PLAN = {"daily_token_caps": {"A": 180_000, "B": 180_000, "C": 180_000},
        "daily_request_caps": {"A": 900, "B": 900, "C": 900},
        "groq": {"daily_tokens": 180_000, "daily_requests": 900}}


def test_sample_keeps_refusals_and_excludes_exact_empty_and_failed():
    rows = [{"query_id": f"q{i}", "lane": "dense-only", "status": "ok", "answerable": True,
             "kind": "bridge", "answer": "answer", "exact_match": 0, "token_f1": i % 2}
            for i in range(120)]
    special = [
        {**rows[0], "query_id": "exact", "exact_match": 1},
        {**rows[0], "query_id": "empty", "answer": " "},
        {**rows[0], "query_id": "failed", "status": "failed"},
        {**rows[0], "query_id": "refusal", "answerable": False, "exact_match": None, "answer": "UNKNOWN"},
    ]
    selected = judge_selection(rows + special)
    assert len(selected) == 101
    assert selected[0]["query_id"] == "refusal"
    assert not {"exact", "empty", "failed"} & {row["query_id"] for row in selected}
    assert selected == judge_selection(rows + special)


def test_key_c_shares_its_ceiling_across_both_roles():
    assert token_window(100_000, 100_000, 100, 100, PLAN) == 2
    assert token_window(20_000, 20_000, 500, 500, PLAN) == 2
    assert token_window(57_444, 74_832, 83, 164, PLAN) == 1


def test_independent_key_daily_and_minute_limits(tmp_path):
    now = 100_000.0
    ledger = DispatchLedger(tmp_path / "quota.sqlite3", KEYS)
    try:
        run_a, run_b = f"{RUN_ID}:fixture:A", f"{RUN_ID}:fixture:B"
        for i in range(29):
            ledger.reserve_slot("A", run_a, str(i), CONFIG.generator, str(i), 6_000, PLAN, now - (29-i)*61)
        first = ledger.reserve_slot("A", run_a, "first", CONFIG.generator, "first", 6_000, PLAN, now)
        with pytest.raises(groq_v2.MinuteWait) as daily:
            ledger.reserve_slot("A", run_a, "daily", CONFIG.generator, "daily", 500, PLAN, now)
        assert daily.value.seconds > 80_000
        ledger.reserve_slot("B", run_b, "other", CONFIG.judge, "other", 8_000, PLAN, now)
        with pytest.raises(groq_v2.MinuteWait) as minute:
            ledger.reserve_slot("B", run_b, "minute", CONFIG.judge, "minute", 1, PLAN, now)
        assert minute.value.seconds == 60
        ledger.finish_slot("A", first, now+100, error="http_429")
        ledger.reserve_slot("B", run_b, "after", CONFIG.judge, "after", 1, PLAN, now+61)
        assert ledger.used("A", now) == (180_000, 30)
        assert ledger.used("B", now+61) == (8_001, 2)
    finally:
        ledger.db.close()


def test_rotated_key_starts_empty_and_legacy_and_unchanged_key_usage_survive(tmp_path):
    path = tmp_path / "rotation.sqlite3"
    now = time.time()
    original = groq_v2.FreeLedger(path)
    original.reserve("groq-free-v1:fixture", "old", CONFIG.generator, "old", 3_000, CONFIG, now)
    original.reserve("groq-free-v2:fixture:B", "b", CONFIG.judge, "b", 100, CONFIG, now)
    original.db.close()
    ledger = DispatchLedger(path, KEYS)
    assert ledger.used("A", now) == (0, 0)
    assert ledger.used("B", now) == (100, 1)
    assert ledger.db.execute("SELECT COUNT(*) FROM attempt_key WHERE fingerprint=?", (ledger.legacy_a,)).fetchone() == (1,)
    ledger.reserve_slot("A", f"{RUN_ID}:fixture:A", "new", CONFIG.generator, "new", 200, PLAN, now)
    ledger.db.close()
    rotated = DispatchLedger(path, {**KEYS, "A": "fixture-another-a"})
    try:
        assert rotated.used("A", now) == (0, 0)
        assert rotated.used("B", now) == (100, 1)
        assert rotated.db.execute("SELECT COUNT(DISTINCT fingerprint) FROM attempt_key").fetchone() == (3,)
    finally:
        rotated.db.close()
    third = DispatchLedger(path, {"C": "fixture-c"})
    try:
        assert third.used("C", now) == (0, 0)
        third.reserve_slot("C", f"{RUN_ID}:fixture:C", "gen", CONFIG.generator, "gen", 6_000, PLAN, now)
        with pytest.raises(groq_v2.MinuteWait):
            third.reserve_slot("C", f"{RUN_ID}:fixture:C", "judge", CONFIG.judge, "judge", 2_001, PLAN, now)
        assert third.db.execute("SELECT COUNT(DISTINCT fingerprint) FROM attempt_key").fetchone() == (4,)
    finally:
        third.db.close()


@pytest.mark.asyncio
async def test_schema_failure_and_interruption_are_never_replayed(tmp_path):
    ledger = DispatchLedger(tmp_path / "quota.sqlite3", KEYS)
    request = {"model": CONFIG.judge, "messages": [{"content": "fixture"}],
               "response_format": {"json_schema": {"schema": {}}}, "max_completion_tokens": 32}
    calls = []

    def reject(req):
        calls.append(req)
        return httpx.Response(400, json={"error": {"code": "json_validate_failed"}})

    try:
        async with httpx.AsyncClient(transport=httpx.MockTransport(reject)) as client:
            for _ in range(2):
                result = await send_once(ledger, {"B": client}, CONFIG, PLAN, ("B",), "fixture", request)
                assert result.error == "groq_json_validate_failed" and result.pause is None
            ledger.reserve_slot("B", f"{RUN_ID}:{fingerprint(PLAN)}:B", "interrupted", CONFIG.judge,
                                fingerprint(request), 100, PLAN, time.time())
            result = await send_once(ledger, {"B": client}, CONFIG, PLAN, ("B",), "interrupted", request)
            assert result.error == "interrupted_unknown"
        assert len(calls) == 1
    finally:
        ledger.db.close()


def test_report_keeps_guards_out_of_raw_verdicts_and_is_visible_to_leaderboard(tmp_path, monkeypatch):
    monkeypatch.setattr(groq_v2, "RESULTS", tmp_path)
    plan = {"git_commit": "a" * 40, "dataset_version": "fixture", "models": {"generator": CONFIG.generator},
            "previous_plan_sha256": "fixture", "day_one_completed_questions": []}
    qwen = {}
    answers = []
    for lane in groq_v2.LANES:
        row = {"query_id": "fixture", "lane": lane, "repeat": 0, "status": "ok", "answer": "reference",
               "answerable": True, "exact_match": 1.0, "token_f1": 1.0, "citation_precision": 1.0}
        answers.append(row)
        qwen["fixture", lane] = row
    frozen = SimpleNamespace(plan=plan, questions=["fixture"], qwen=qwen, limited={})
    journal = SimpleNamespace(rows=lambda track: answers if track == "answers" else [])
    ledger = SimpleNamespace(calls=lambda _: [], legacy_a="fixture")
    groq_v2.report(frozen, journal, ledger)

    published = groq_v2.read_json(tmp_path / f"hotpotqa-{RUN_ID}.json")
    assert published["judge_rows"] == []
    assert len(published["judge_exact_match_guards"]) == len(answers)
    assert len(published["paired_same_lanes_vs_qwen"]) == 2 * len(groq_v2.SELECTED)
    parsed = read_benchmarks(tmp_path)
    assert parsed.invalid_files == 0
    assert len(parsed.results[0].benchmark.rows) == len(answers)
    assert len(parsed.results[0].artifacts) == 3
