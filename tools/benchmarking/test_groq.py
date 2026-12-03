"""Offline tests for the hosted runner's safety and paired comparisons."""

from __future__ import annotations

import json
from dataclasses import replace

import httpx
import pytest

from benchmarking.answers import ANSWER_SHAPE, Reply
from benchmarking.groq import (
    FreeLedger,
    GroqConfig,
    GroqModel,
    MinuteWait,
    QuotaPause,
    require_free_approval,
    retry_seconds,
)
from benchmarking.report import paired_answer_intervals

CONFIG = GroqConfig("https://api.groq.com/openai/v1", "openai/gpt-oss-120b", "openai/gpt-oss-20b", 180_000, 900)


def test_budget_is_shared_and_releases_after_24_hours(tmp_path):
    config = CONFIG
    limits = replace(config, daily_tokens=100, daily_requests=2)
    ledger = FreeLedger(tmp_path / "quota.sqlite3")
    try:
        first = ledger.reserve("a", "x", config.generator, "a", 70, limits, 100_000)
        assert isinstance(first, int)
        with pytest.raises(QuotaPause, match="budget"):
            ledger.reserve("b", "x", config.judge, "b", 40, limits, 100_001)
        ledger.finish(first, reply=Reply("abc", 20, 5, 0, 1.0))
        assert ledger.reserve("a", "x", config.generator, "a", 70, limits, 100_002) == Reply("abc", 20, 5, 0, 1.0)
        assert isinstance(ledger.reserve("b", "x", config.judge, "b", 40, limits, 100_003), int)
        with pytest.raises(QuotaPause):
            ledger.reserve("c", "x", config.generator, "c", 1, limits, 100_004)
        assert isinstance(ledger.reserve("c", "x", config.generator, "c", 1, limits, 186_404), int)
    finally:
        ledger.db.close()


@pytest.mark.asyncio
async def test_429_persists_retry_after_and_never_marks_answer_terminal(tmp_path):
    config = CONFIG
    path = tmp_path / "quota.sqlite3"
    called = []

    def reply(request):
        called.append(request)
        return httpx.Response(429, headers={"retry-after": "3600"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(reply)) as client:
        ledger = FreeLedger(path)
        with pytest.raises(QuotaPause, match="3600"):
            await GroqModel(config, ledger, "run", client, check_disk=lambda: None).call(
                "0:query:lane:generation", "test", ANSWER_SHAPE, 64, 1729,
            )
        ledger.db.close()
        reopened = FreeLedger(path)
        try:
            with pytest.raises(QuotaPause, match="cooldown"):
                await GroqModel(config, reopened, "run", client, check_disk=lambda: None).call(
                    "0:query:lane:generation", "test", ANSWER_SHAPE, 64, 1729,
                )
            assert len(called) == 1
            assert reopened.calls("run")[0]["error"] == "http_429"
        finally:
            reopened.db.close()


@pytest.mark.asyncio
async def test_checkpointed_generation_is_replayed_before_a_new_judge_call(tmp_path):
    config = CONFIG
    path = tmp_path / "quota.sqlite3"
    model_ids = []

    def reply(request):
        model = json.loads(request.content)["model"]
        model_ids.append(model)
        return httpx.Response(200, json={
            "model": model, "choices": [{"message": {"content": "{}"}}],
            "usage": {"prompt_tokens": 3, "completion_tokens": 2},
        })

    async with httpx.AsyncClient(transport=httpx.MockTransport(reply)) as client:
        before = FreeLedger(path)
        model = GroqModel(config, before, "run", client, check_disk=lambda: None)
        first = await model.call("0:q:lane:generation", "p", ANSWER_SHAPE, 64, 1729)
        before.db.close()
        after = FreeLedger(path)
        try:
            model = GroqModel(config, after, "run", client, check_disk=lambda: None)
            assert await model.call("0:q:lane:generation", "p", ANSWER_SHAPE, 64, 1729) == first
            await model.call("0:q:lane:judge", "p", ANSWER_SHAPE, 48, 1729)
            assert model_ids == [config.generator, config.judge]
        finally:
            after.db.close()


def test_minute_reservations_throttle_per_model(tmp_path):
    ledger = FreeLedger(tmp_path / "quota.sqlite3")
    try:
        assert isinstance(ledger.reserve("a", "x", CONFIG.generator, "a", 7_000, CONFIG, 10_000), int)
        with pytest.raises(MinuteWait) as limit:
            ledger.reserve("b", "y", CONFIG.generator, "b", 2_000, CONFIG, 10_001)
        assert limit.value.seconds == 59
        assert isinstance(ledger.reserve("b", "y", CONFIG.judge, "b", 2_000, CONFIG, 10_001), int)
    finally:
        ledger.db.close()


def test_free_approval_needs_boolean_attestation_and_matching_plan(tmp_path):
    path = tmp_path / "approval.json"
    path.write_text('{"approved":true,"groq_free_plan_confirmed":1,"plan_sha256":"a"}', encoding="utf8")
    with pytest.raises(ValueError, match="free-only"):
        require_free_approval(path, "a")
    path.write_text('{"approved":true,"groq_free_plan_confirmed":true,"plan_sha256":"a"}', encoding="utf8")
    require_free_approval(path, "a")
    with pytest.raises(ValueError):
        require_free_approval(path, "b")


def test_approval_gate_url_and_retry_values(monkeypatch):
    assert retry_seconds("Thu, 01 Jan 1970 00:02:00 GMT", 100, 2) == 20
    assert retry_seconds("NaN", 100, 2) == 2
    with pytest.raises(ValueError):
        require_free_approval(None, "a")
    monkeypatch.setenv("GROQ_BASE_URL", "https://example.org/openai/v1")
    with pytest.raises(ValueError, match="official HTTPS"):
        GroqConfig.from_env()


def test_paired_results_require_interval_to_exclude_zero():
    rows = [
        {"lane": lane, "query_id": f"q{i}", "status": "ok", "repeat": 0,
         "exact_match": float(value), "token_f1": float(value)}
        for i in range(10) for lane, value in (("hybrid-reranker", 0), ("equal", 0), ("positive", 1))
    ]
    effects = {(x["lane"], x["metric"]): x for x in paired_answer_intervals(rows)}
    assert effects["equal", "exact_match"]["conclusion"] == "inconclusive"
    assert effects["positive", "token_f1"]["bootstrap_95"] == [1.0, 1.0]
