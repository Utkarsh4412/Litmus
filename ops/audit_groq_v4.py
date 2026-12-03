"""Verify the completed Groq v4 artifacts and publish answer intervals offline."""

from __future__ import annotations

import hashlib
import json
import math
import statistics
from collections import Counter
from contextlib import closing
from pathlib import Path

import groq_v2 as run
import numpy as np

BOOTSTRAP_DRAWS = 2_000
NAME = {
    "dense-only": "Dense only",
    "bm25-only": "BM25 only",
    "hybrid-round-robin": "Hybrid round robin",
    "hybrid-rrf": "Hybrid RRF",
    "hybrid-reranker": "Hybrid + reranker",
    "graph-title-reranker": "Graph + reranker",
    "agentic-scripted": "Agentic (rule-based)",
    "agentic-scripted-reranker": "Agentic (rule-based) + reranker",
}
FIELDS = ("exact_match", "token_f1", "citation_precision", "refusal_accuracy", "generation_tokens")


def interval(values: list[float], seed: int, *, binary: bool = False) -> dict:
    count = len(values)
    if not count:
        return {"n": 0, "mean": None, "ci95": None}
    mean = statistics.fmean(values)
    if binary:
        z = statistics.NormalDist().inv_cdf(0.975)
        denominator = 1 + z*z/count
        center = (mean + z*z/(2*count))/denominator
        radius = z*math.sqrt(mean*(1-mean)/count + z*z/(4*count**2))/denominator
        bounds = [max(0.0, center-radius), min(1.0, center+radius)]
    else:
        draw = np.random.default_rng(seed).integers(0, count, (BOOTSTRAP_DRAWS, count))
        bounds = np.quantile(np.asarray(values)[draw].mean(axis=1), [0.025, 0.975]).tolist()
    return {"n": count, "mean": mean, "ci95": bounds}


def checkpoint(path: Path, plan_sha: str) -> tuple[list[dict], list[dict]]:
    with closing(run.readonly(path)) as db:
        assert db.execute("PRAGMA integrity_check").fetchone() == ("ok",)
        assert db.execute("SELECT plan FROM meta WHERE id=1").fetchone() == (plan_sha,)
        rows = {track: [
            {"repeat": repeat, "query_id": qid, "lane": lane, **json.loads(payload)}
            for repeat, qid, lane, payload in db.execute(
                "SELECT replica,query_id,lane,payload FROM rows WHERE track=? ORDER BY replica,query_id,lane", (track,)
            )
        ] for track in ("answers", "judge")}
        return rows["answers"], rows["judge"]


def row_key(row: dict) -> tuple[str, str]:
    return row["query_id"], row["lane"]


def verify_reference_scores(data: run.Inputs, rows: list[dict]) -> int:
    queries = {query.id: query for query in data.questions}
    verified = 0
    for row in rows:
        if row["status"] != "ok":
            continue
        qid, lane = row_key(row)
        query = queries[qid]
        payload = json.dumps({"answer": row["answer"], "citations": row["citation_handles"]})
        reply = run.Reply(payload, row["generation_tokens"], 0, 0, row["latency_ms"])
        actual = run.score(data.dataset, query, data.ranks[qid, lane], run.Dispatch(reply=reply))
        assert actual["status"] == "ok"
        for field in (*FIELDS, "citation_recall", "cited_docs", "refused", "answerable"):
            assert row[field] == actual[field], (qid, lane, field)
        verified += 1
    return verified


def verify_ledger(published: dict) -> dict:
    prior_hash = published["configuration"]["previous_plan_sha256"]
    current_hash = published["plan_sha256"]
    scopes = {key: f"{run.PREVIOUS_RUN_ID}:{prior_hash}:{key}" for key in ("A", "B")}
    scopes["C"] = f"{run.RUN_ID}:{current_hash}:C"
    verified = {}
    with closing(run.readonly(run.USAGE)) as db:
        assert db.execute("PRAGMA integrity_check").fetchone() == ("ok",)
        for slot, scope in scopes.items():
            calls = db.execute("""
                SELECT id,label,model,state,tokens,error FROM attempts JOIN attempt_key USING(id)
                WHERE run=? ORDER BY id
            """, (scope,)).fetchall()
            assert calls == [tuple(row[field] for field in (
                "id", "label", "model", "state", "usage_or_reservation_tokens", "error",
            )) for row in published["calls_by_key_alias"][slot]]
            assert len({label for _, label, *_ in calls}) == len(calls)
            verified[slot] = {"attempts": len(calls), "usage_or_reserved_tokens": sum(row[4] for row in calls),
                              "failures": sum(row[3] == "failed" for row in calls)}
    return verified


def lane_statistics(rows: list[dict], judgments: dict[tuple[str, str], dict], published: dict) -> dict:
    table = {}
    seed = published["seed"]
    for lane in NAME:
        attempted = [row for row in rows if row["lane"] == lane]
        scored = [row for row in attempted if row["status"] == "ok"]
        summary: dict = {
            field: interval([row[field] for row in scored if row.get(field) is not None], seed,
                            binary=field == "refusal_accuracy")
            for field in FIELDS
        }
        for field in FIELDS:
            expected = published["primary_metrics"][lane]["metrics"][field]["mean"]
            assert math.isclose(summary[field]["mean"], expected, abs_tol=1e-12)
        unsupported = []
        for row in scored:
            verdict = judgments.get(row_key(row))
            if row["answerable"] and not row["refused"] and verdict and verdict["status"] == "ok":
                unsupported.append(float(not row["cited_docs"] or not verdict["judge_raw_supported"]))
        failed = sum(row["status"] == "failed" for row in attempted)
        excluded = sum(row["status"] == "excluded" for row in attempted)
        assert failed == published["primary_metrics"][lane]["failed_rows"]
        assert excluded == published["primary_metrics"][lane]["excluded_rows"]
        summary["sampled_unsupported_rate"] = interval(unsupported, seed, binary=True)
        summary["answer_failure_rate"] = interval([float(row["status"] == "failed") for row in attempted], seed, binary=True)
        summary["answer_attempts"] = len(attempted)
        summary["answer_failures"] = failed
        summary["answer_excluded"] = excluded
        summary["judge_failures"] = sum(judge["status"] == "failed" and judge["lane"] == lane for judge in judgments.values())
        table[lane] = summary
    return table


def verify_pairs(published: dict, rows: list[dict], data: run.Inputs) -> dict:
    actual = {row_key(row): row for row in rows}
    seed = published["seed"]
    hosted_pairs = published["paired_groq_lanes"]
    local_pairs = published["paired_same_lanes_vs_qwen"]
    for pairs, local in ((hosted_pairs, False), (local_pairs, True)):
        for pair in pairs:
            lane, field = pair["lane"], pair["metric"]
            deltas = []
            for qid in sorted(query.id for query in data.questions if query.answer is not None):
                hosted = actual[qid, lane].get(field)
                comparator = (data.qwen[qid, lane] if local else actual[qid, "hybrid-reranker"]).get(field)
                if hosted is not None and comparator is not None:
                    deltas.append(hosted - comparator)
            recomputed = interval(deltas, seed)
            assert recomputed["n"] == pair["paired_questions"]
            assert math.isclose(recomputed["mean"], pair["mean_delta"], abs_tol=1e-12)
            assert np.allclose(recomputed["ci95"], pair["bootstrap_95"])
    ids = [query.id for query in data.questions if query.answer is not None]
    return {
        lane: {
            "answerable_questions": len(ids),
            "same_top_four_contexts": sum(data.ranks[qid, lane] == data.ranks[qid, "hybrid-reranker"] for qid in ids),
            "identical_answers": sum(actual[qid, lane].get("answer") == actual[qid, "hybrid-reranker"].get("answer")
                                     for qid in ids),
        }
        for lane in run.SELECTED if lane != "hybrid-reranker"
    }


def cell(summary: dict, *, tokens: bool = False) -> str:
    if summary["mean"] is None:
        return "—"
    factor = 1 if tokens else 100
    mean, low, high = [factor*value for value in (summary["mean"], *summary["ci95"])]
    return f"{mean:.1f} [{low:.1f}, {high:.1f}]"


def markdown(audit: dict, raw_name: str) -> str:
    lines = [
        "# HotpotQA answer quality with 95% confidence intervals", "",
        f"Run commit `{audit['git_commit']}`. Dataset `{audit['dataset_version']}`. Seed {audit['seed']}. "
        f"Completed `{audit['date']}` UTC. [Raw observations]({raw_name}) · [Verification JSON](hotpotqa-groq-free-v4-quality.json)", "",
        "Rates are percentages. Brackets show 95% confidence intervals. The fixed cohort contains 320 answerable "
        "questions and eight refusal controls for each lane. EM, token F1 and citation precision use the "
        "HotpotQA reference answers and supporting facts. Token means include prompt and completion tokens per "
        "scored generation row and include the recorded usage of shared responses in each relevant lane.", "",
        "| Lane | Generator | EM | Token F1 | Citation precision | Refusal accuracy | Hallucination proxy (n) | Generation tokens | Answer failures / 328 (rate 95% CI, %) | Judge failures |",
        "| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for lane, stats in audit["lanes"].items():
        model = "GPT-OSS 120B" if lane in run.SELECTED else "Qwen3 0.6B small-model baseline"
        values = [cell(stats[field]) for field in FIELDS[:-1]]
        hallucination = stats["sampled_unsupported_rate"]
        failure = stats["answer_failure_rate"]
        entries = [NAME[lane], model, *values, f"{cell(hallucination)} (n={hallucination['n']})",
                   cell(stats["generation_tokens"], tokens=True),
                   f"{stats['answer_failures']} [{100*failure['ci95'][0]:.1f}, {100*failure['ci95'][1]:.1f}]",
                   str(stats["judge_failures"])]
        lines.append("| " + " | ".join(entries) + " |")
    lines += [
        "", "The hallucination proxy is the share of successfully judged, non-refusing answerable answers "
        "that lacked a valid citation or whose cited excerpts the judge marked unsupported. The stratified "
        "judge sample excludes exact matches and empty outputs, so this rate describes only the displayed "
        "sample. EM, F1, citation precision and token intervals use a seeded 2,000-draw question bootstrap. "
        "Refusal, failure and sampled hallucination-proxy intervals use Wilson score intervals. "
        "The small refusal cohort gives wide intervals. Successful answers contribute to metric denominators. "
        f"Failure intervals use all attempted lane rows. The checkpoint contains "
        f"{audit['answer_status_counts'].get('excluded', 0)} excluded answer rows.", "",
        "## Paired comparisons", "",
        "Deltas are in percentage points with paired question-bootstrap 95% intervals. Positive deltas favor the named "
        "lane or hosted generator. An interval touching zero leaves the direction inconclusive.", "",
        "| Hosted lane | EM vs hosted hybrid + reranker | F1 vs hosted hybrid + reranker | EM vs same-lane Qwen | F1 vs same-lane Qwen |",
        "| --- | ---: | ---: | ---: | ---: |",
    ]
    paired = [{(row["lane"], row["metric"]): row for row in audit[field]}
              for field in ("paired_groq_lanes", "paired_same_lanes_vs_qwen")]
    for lane in run.SELECTED:
        entries = []
        for index, comparison in enumerate(paired):
            for field in ("exact_match", "token_f1"):
                row = comparison[lane, field]
                if index == 0 and lane == "hybrid-reranker":
                    entries.append("Reference")
                    continue
                low, high = row["bootstrap_95"]
                entries.append(f"{100*row['mean_delta']:+.1f} [{100*low:+.1f}, {100*high:+.1f}] (n={row['paired_questions']})")
        lines.append("| " + " | ".join([NAME[lane], *entries]) + " |")
    judge = audit["judge"]
    graph_overlap = audit["lane_overlap_with_reranked_hybrid"]["graph-title-reranker"]
    agentic_overlap = audit["lane_overlap_with_reranked_hybrid"]["agentic-scripted-reranker"]
    lines += [
        "", f"Graph shared the same ordered excerpts as reranked hybrid on {graph_overlap['same_top_four_contexts']} "
        f"of {graph_overlap['answerable_questions']} answerable questions. Reranked scripted agentic returned the "
        f"same answer as reranked hybrid on all {agentic_overlap['identical_answers']} answerable questions.",
        "", "## Judge coverage and limits", "",
        f"GPT-OSS 20B returned {judge['raw_verdicts']} raw verdicts across {judge['attempted']} sampled rows. "
        f"There were {judge['schema_failures']} HTTP 400 schema failures. The deterministic exact-match guard "
        f"screened out {judge['exact_match_skips']} rows before sample selection. Raw verdicts and skipped exact matches "
        "are recorded separately in the raw results.", "",
        "Hosted GPT-OSS 120B generation and GPT-OSS 20B secondary judging used one repeat. The comparison "
        "uses Qwen3 0.6B as the small-model baseline. Intervals capture question sampling within this cohort. "
        "[Methodology and limitations](../README.md#methodology-and-limitations)", "",
    ]
    return "\n".join(lines)


def main() -> None:
    run.disk_guard()
    raw = run.RESULTS / "hotpotqa-groq-free-v4.json"
    published = run.read_json(raw)
    plan = published["configuration"]
    plan_sha = published["plan_sha256"]
    data = run.load_inputs(run.GroqConfig.from_env())
    assert run.fingerprint(plan) == plan_sha == run.fingerprint(data.plan)
    answers, judges = checkpoint(run.NEW, plan_sha)
    previous, previous_judges = checkpoint(run.PREVIOUS, plan["previous_plan_sha256"])
    assert len({row_key(row) for row in answers}) == len(answers) == len(data.questions)*len(NAME)
    assert {row_key(row) for row in answers} == {(query.id, lane) for query in data.questions for lane in NAME}
    assert [{key: value for key, value in row.items() if key != "answer"} for row in answers] == published["answers"]
    assert judges == published["judge_rows"]
    actual = {row_key(row): row for row in answers}
    judge_rows = {row_key(row): row for row in judges}
    assert all(actual[row_key(row)] == row for row in previous)
    assert all(judge_rows[row_key(row)] == row for row in previous_judges)
    assert set(judge_rows) == {row_key(row) for row in run.judge_selection(answers)}
    assert all(row["judge_key_ref"].startswith("C:") for row in judges)
    assert all(row["generation_key_ref"].startswith("C:") for row in answers
               if row.get("generation_source") == run.RUN_ID)
    exact = [row for row in answers if row.get("exact_match") == 1]
    assert {row_key(row) for row in exact} == {row_key(row) for row in published["judge_exact_match_guards"]}
    assert not {row_key(row) for row in exact} & set(judge_rows)
    counts = Counter(row["status"] for row in answers)
    verdicts = Counter(row["status"] for row in judges)
    assert published["judge_coverage"] == dict(verdicts)
    schema_failures = sum(row.get("judge_failure") == "groq_json_validate_failed" for row in judges)
    assert schema_failures == published["judge_failures"].get("groq_json_validate_failed", 0)
    audit = {key: published[key] for key in (
        "git_commit", "configuration", "plan_sha256", "dataset_version", "seed", "models", "date",
        "paired_groq_lanes", "paired_same_lanes_vs_qwen",
    )}
    audit.update({
        "raw_sha256": hashlib.sha256(raw.read_bytes()).hexdigest(), "sqlite_integrity": "ok",
        "answer_rows": len(answers), "previous_rows_verified": len(previous), "answer_status_counts": dict(counts),
        "answerable_questions": sum(query.answer is not None for query in data.questions),
        "synthetic_refusal_questions": len(run.controls(data.questions)),
        "scored_rows_recomputed": verify_reference_scores(data, answers),
        "lane_overlap_with_reranked_hybrid": verify_pairs(published, answers, data),
        "lanes": lane_statistics(answers, judge_rows, published), "dispatch_ledger": verify_ledger(published),
        "judge": {"attempted": len(judges), "raw_verdicts": verdicts["ok"], "failures": verdicts["failed"],
                  "schema_failures": schema_failures, "exact_match_skips": len(exact)},
        "confidence_intervals": {"seed": published["seed"], "bootstrap_draws": BOOTSTRAP_DRAWS,
                                 "binary_method": "Wilson score", "level": 0.95},
    })
    run.write_json(run.RESULTS / "hotpotqa-groq-free-v4-quality.json", audit)
    (run.RESULTS / "hotpotqa-groq-free-v4-quality.md").write_text(markdown(audit, raw.name), encoding="utf-8")
    print(f"Verified {len(answers)} SQLite rows, {counts['failed']} failed answers, {len(judges)} judge rows, "
          f"{schema_failures} HTTP 400 schema failures, and {len(previous)} preserved rows.")


if __name__ == "__main__":
    main()
