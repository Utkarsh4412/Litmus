"""Guardrails for resumable local runs and the paid request boundary."""

from __future__ import annotations

import json

import httpx
import pytest

from benchmarking import answers
from benchmarking.dataset import Dataset, Query
from benchmarking.journal import BudgetLimit, Journal
from benchmarking.report import paired_intervals


def test_checkpoints_resume_without_overwriting_observations(tmp_path):
    path = tmp_path / "runs" / "checkpoints.sqlite3"
    live = Journal(path, {"seed": 1})
    live.put("retrieval", 0, "example", "dense-only", {"status": "ok", "ndcg_at_10": 0.5})
    live.close()
    resumed = Journal(path, {"seed": 1})
    resumed.put("retrieval", 0, "example", "dense-only", {"status": "failed"})
    saved = resumed.get("retrieval", 0, "example", "dense-only")
    assert saved is not None and saved["ndcg_at_10"] == 0.5
    resumed.close()
    with pytest.raises(ValueError, match="different run plan"):
        Journal(path, {"seed": 2})


def test_uncertain_charge_survives_resume_and_counts_against_cap(tmp_path):
    path = tmp_path / "run.sqlite3"
    first = Journal(path, {"provider": "mock"})
    first.reserve("uncertain attempt", 200, 300)
    first.close()
    resumed = Journal(path, {"provider": "mock"})
    with pytest.raises(BudgetLimit):
        resumed.reserve("cannot fit", 101, 300)
    resumed_id = resumed.reserve("possible", 100, 300)
    resumed.finish_call(resumed_id, state="succeeded", usage=(5, 2, 15))
    assert resumed.committed_spend() == 215
    assert [row["state"] for row in resumed.calls()] == ["reserved", "succeeded"]
    resumed.close()


def test_paid_plan_requires_exact_boolean_owner_approval(tmp_path):
    q = Query("test", "What is the capital?", "Paris", ("a",), (), "bridge")
    data = Dataset("pin", {"a": ("Title", "Text")}, (q,), (q,))
    plan = answers.paid_plan(data, 3, 1_000_000, {"commit": "test"})
    approval = tmp_path / "approval.json"
    with pytest.raises(ValueError, match="explicit approval"):
        answers.require_approval(None, plan)
    entry = {
        "approved": 1, "approval_fingerprint": plan["approval_fingerprint"],
        "spend_cap_microusd": 1_000_000,
    }
    approval.write_text(json.dumps(entry), encoding="utf-8")
    with pytest.raises(ValueError, match="must match"):
        answers.require_approval(approval, plan)
    approval.write_text(json.dumps({**entry, "approved": True}), encoding="utf-8")
    answers.require_approval(approval, plan)


@pytest.mark.asyncio
async def test_ollama_retries_transient_failures_and_logs_attempts(tmp_path, monkeypatch):
    journal = Journal(tmp_path / "test.sqlite3", {"provider": "local"})
    model = answers.Model(
        journal, provider="local", model="qwen3:0.6b", ollama_url="http://127.0.0.1:11434"
    )
    await model.close()
    sleeps = []
    attempts = []

    async def sleep(seconds):
        sleeps.append(seconds)

    def handle(request):
        attempts.append(request)
        if len(attempts) == 1:
            return httpx.Response(500)
        return httpx.Response(200, json={
            "response": '{"answer":"Paris","citations":[1]}', "prompt_eval_count": 21, "eval_count": 6,
        })

    monkeypatch.setattr(answers.asyncio, "sleep", sleep)
    model.client = httpx.AsyncClient(transport=httpx.MockTransport(handle))
    try:
        reply = await model.call("example", "Question", answers.ANSWER_SHAPE, 20, seed=1)
        assert (reply.tokens_in, reply.tokens_out) == (21, 6)
        assert sleeps == [1]
        assert [row["state"] for row in journal.calls()] == ["failed", "succeeded"]
    finally:
        await model.close()
        journal.close()


def test_paired_interval_excludes_incomplete_questions():
    rows = [
        {"query_id": "shared", "lane": lane, "repeat": repeat, "ndcg_at_10": score}
        for lane, score in (("hybrid-rrf", 0.75), ("hybrid-round-robin", 0.5))
        for repeat in range(3)
    ]
    rows.append({"query_id": "incomplete", "lane": "hybrid-rrf", "repeat": 0, "ndcg_at_10": 1})
    paired = paired_intervals(rows, 3)[0]
    assert paired["paired_queries"] == 1
    assert paired["bootstrap_95"] == [0.25, 0.25]
