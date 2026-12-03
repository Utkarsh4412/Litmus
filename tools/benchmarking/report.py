"""Aggregate raw checkpoints into versioned JSON, Markdown, and charts."""

from __future__ import annotations

import json
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path

import matplotlib
import numpy as np

from benchmarking.dataset import SEED
from benchmarking.retrieval import ANSWER_LANES, LANES

matplotlib.use("Agg")
from matplotlib import pyplot as plt

RETRIEVAL_FIELDS = ("recall_at_5", "recall_at_10", "mrr", "ndcg_at_10")
ANSWER_FIELDS = (
    "exact_match", "token_f1", "citation_precision", "citation_recall", "refusal_accuracy",
    "correctness", "judge_raw_correctness",
    "judge_guard_override",
    "false_refusal", "hallucination", "generation_tokens", "judge_tokens", "cost_usd_per_query",
)
BOOTSTRAP_DRAWS = 2000
COMPARISONS = (
    ("hybrid-rrf", "hybrid-round-robin"),
    ("hybrid-reranker", "hybrid-rrf"),
    ("graph-title-reranker", "hybrid-reranker"),
    ("agentic-scripted-reranker", "agentic-scripted"),
)


def _ci(values: list[list[float]], quantile: float | None = None) -> list[float] | None:
    if not values:
        return None
    scores = np.asarray(values)
    rng = np.random.default_rng(SEED)
    samples = scores[rng.integers(0, len(scores), (BOOTSTRAP_DRAWS, len(scores)))]
    statistics = samples.mean(axis=1) if quantile is None else np.quantile(samples, quantile, axis=1)
    return np.quantile(statistics.mean(axis=1), [0.025, 0.975]).tolist()


def _values(rows: list[dict], field: str, expected_repeats: int, quantile: float | None) -> dict:
    by_repeat: dict[int, list[float]] = defaultdict(list)
    by_query: dict[str, dict[int, float]] = defaultdict(dict)
    for row in rows:
        value = row.get(field)
        if value is not None:
            by_repeat[row["repeat"]].append(value)
            by_query[row["query_id"]][row["repeat"]] = value

    repeat_values = {
        str(k): float(np.mean(values) if quantile is None else np.quantile(values, quantile))
        for k, values in by_repeat.items()
    }
    means = list(repeat_values.values())
    result: dict = {
        "mean": float(np.mean(means)) if means else None,
        "std": float(np.std(means, ddof=1)) if len(means) > 1 else None,
        "repeat_values": repeat_values,
        "scored_rows": sum(map(len, by_repeat.values())),
        "excluded_rows": len(rows) - sum(map(len, by_repeat.values())),
    }
    if field in RETRIEVAL_FIELDS or quantile is not None:
        complete = [[v[i] for i in range(expected_repeats)] for v in by_query.values()
                    if len(v) == expected_repeats]
        result["bootstrap_95"] = _ci(complete, quantile)
        result["bootstrap_queries"] = len(complete)
    return result


def summarize(rows: list[dict], repeats: int, track: str, answer_lanes: tuple[str, ...] = ANSWER_LANES) -> dict:
    lanes = LANES if track == "retrieval" else answer_lanes
    summary = {}
    for lane in lanes:
        items = [row for row in rows if row["lane"] == lane]
        metrics = {
            field: _values(items, field, repeats, None)
            for field in (RETRIEVAL_FIELDS if track == "retrieval" else ANSWER_FIELDS)
        }
        if track == "retrieval":
            metrics["p50_latency_ms"] = _values(items, "scored_latency_ms", repeats, 0.50)
            metrics["p95_latency_ms"] = _values(items, "scored_latency_ms", repeats, 0.95)
        else:
            metrics["p50_generation_ms"] = _values(items, "latency_ms", repeats, 0.50)
            metrics["p95_generation_ms"] = _values(items, "latency_ms", repeats, 0.95)
        failed = [row for row in items if row["status"] == "failed"]
        excluded = [row for row in items if row["status"] == "excluded"]
        summary[lane] = {
            "attempted_rows": len(items),
            "scored_queries": len({row["query_id"] for row in items if row["status"] == "ok"}),
            "failed_rows": len(failed),
            "excluded_rows": len(excluded),
            "scored_rows": len(items) - len(failed) - len(excluded),
            "failed_query_ids": sorted({row["query_id"] for row in failed}),
            "excluded_query_ids": sorted({row["query_id"] for row in excluded}),
            "judge_failed_rows": sum(bool(row.get("judge_failure")) for row in items),
            "metrics": metrics,
        }
    return summary


def paired_intervals(rows: list[dict], repeats: int) -> list[dict]:
    supported: dict[tuple[str, str], list[float]] = defaultdict(list)
    for row in rows:
        if row.get("ndcg_at_10") is not None:
            supported[row["lane"], row["query_id"]].append(row["ndcg_at_10"])
    out = []
    for target, base in COMPARISONS:
        differences = []
        for lane, query in supported:
            if lane != target:
                continue
            a, b = supported[lane, query], supported.get((base, query), [])
            if len(a) == len(b) == repeats:
                differences.append(float(np.mean(a) - np.mean(b)))
        out.append({
            "target": target, "baseline": base, "paired_queries": len(differences),
            "mean_delta_ndcg_at_10": float(np.mean(differences)) if differences else None,
            "bootstrap_95": _ci([[difference] for difference in differences]),
        })
    return out


def paired_answer_intervals(rows: list[dict], baseline: list[dict] | None = None) -> list[dict]:
    """Pair identical questions and repeats. The lane comparator is reranked hybrid."""
    other = rows if baseline is None else baseline
    reference = {(row["lane"], row["query_id"], row["repeat"]): row for row in other if row["status"] == "ok"}
    deltas: dict[tuple[str, str], dict[str, list[float]]] = defaultdict(lambda: defaultdict(list))
    for row in rows:
        lane = row["lane"]
        reference_lane = "hybrid-reranker" if baseline is None else lane
        match = reference.get((reference_lane, row["query_id"], row["repeat"]))
        if row["status"] != "ok" or match is None:
            continue
        for metric in ("exact_match", "token_f1"):
            a, b = row.get(metric), match.get(metric)
            if a is not None and b is not None:
                deltas[lane, metric][row["query_id"]].append(a - b)
    output = []
    for (lane, metric), values in sorted(deltas.items()):
        question_means = [float(np.mean(score)) for _, score in sorted(values.items())]
        bounds = _ci([[score] for score in question_means])
        assert bounds is not None
        conclusion = "higher" if bounds[0] > 0 else "lower" if bounds[1] < 0 else "inconclusive"
        output.append({
            "lane": lane, "metric": metric, "paired_questions": len(question_means),
            "mean_delta": float(np.mean(question_means)), "bootstrap_95": bounds, "conclusion": conclusion,
        })
    return output


def _paired_cell(comparison: dict | None, name: str) -> str:
    if comparison is None:
        return "—"
    low, high = comparison["bootstrap_95"]
    significant = "yes" if comparison["conclusion"] != "inconclusive" else "no"
    return (f"{name} {_fmt(comparison['mean_delta'])} [{_fmt(low)}, {_fmt(high)}], "
            f"{significant}, n={comparison['paired_questions']}")


def _fmt(value: float | None, digits: int = 3) -> str:
    return "—" if value is None else f"{value:.{digits}f}"


def _stat(metric: dict, *, interval: bool = False, digits: int = 3) -> str:
    result = _fmt(metric["mean"], digits)
    if metric["std"] is not None:
        result += f" ± {_fmt(metric['std'], digits)}"
    if interval and metric.get("bootstrap_95"):
        low, high = metric["bootstrap_95"]
        result += f" [{_fmt(low, digits)}, {_fmt(high, digits)}]"
    return result


def _lane_name(lane: str) -> str:
    return {"agentic-scripted": "scripted agentic",
            "agentic-scripted-reranker": "scripted agentic + reranker"}.get(lane, lane)


def _chart(path: Path, track: dict, fields: tuple[str, ...], title: str) -> None:
    lanes = list(track)
    fig, axes = plt.subplots(len(fields), 1, figsize=(10, 2.7 * len(fields)), layout="constrained")
    for ax, field in zip(np.atleast_1d(axes), fields, strict=True):
        values = [track[lane]["metrics"][field]["mean"] for lane in lanes]
        valid = [i for i, value in enumerate(values) if value is not None]
        ax.barh(valid, [values[i] for i in valid], color="#36638c", height=0.54)
        for index, lane in enumerate(lanes):
            stat = track[lane]["metrics"][field]
            if values[index] is None:
                ax.text(0.01, index, "unmeasured", va="center", color="#596674")
            elif stat.get("bootstrap_95"):
                low, high = stat["bootstrap_95"]
                ax.hlines(index, low, high, color="#e69225", lw=3, zorder=4)
        ax.set_yticks(range(len(lanes)), [_lane_name(lane) for lane in lanes])
        ax.grid(axis="x", color="#dedfea", linewidth=0.7)
        ax.set_axisbelow(True)
        ax.invert_yaxis()
        ax.set_title(field.replace("_", " "), loc="left")
        ax.spines[["top", "right"]].set_visible(False)
    fig.suptitle(title, fontsize=14)
    fig.savefig(path, dpi=155)
    plt.close(fig)


def _markdown(data: dict, stem: str) -> str:
    config = data["configuration"]
    meta = data["dataset"]
    index = data["indexing"][0]
    title = ("HotpotQA Qwen3 0.6B small-model answer baseline"
             if config["profile"] == "scale-answers" and data["models"].get("generator") == "qwen3:0.6b"
             else f"HotpotQA {config['profile']} benchmark")
    lines = [
        f"# {title}", "",
        f"Source commit `{data['git_commit']}`. Dataset `{data['dataset_version']}`. "
        f"Seed {data['seed']}. UTC date {data['date']}.",
        "",
        f"The common corpus contains {meta['documents']} paragraphs. The run attempted "
        f"{meta['retrieval_labelled_queries']} labelled retrieval questions and "
        f"{meta['answer_queries']} answer questions per repeat. It ran "
        f"{config['retrieval_repeats']} retrieval pass(es) and {config['repeats']} answer repeat(s). "
        f"The first index build took {index['total_seconds']:.2f} seconds.",
        "",
        "## Retrieval", "",
        "Metrics are document-level at a maximum retrieved depth of 20. MRR is limited to "
        "that depth. Score cells report mean, sample standard deviation when repeated, "
        "and query-bootstrap 95% intervals in brackets. All labelled retrieval questions are "
        "included in the denominator when successfully ranked. Synthetic refusal controls "
        "have no relevance labels and are counted as excluded.",
        "",
        "| Lane | Recall@5 | Recall@10 | MRR | nDCG@10 | p50 ms | p95 ms | Scored questions | Failed | Excluded |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    if index.get("index_process_peak_rss_bytes") is not None and meta.get("process_peak_rss_bytes") is not None:
        lines[6:6] = [
            f"Peak resident memory for the Linux benchmark process was {index['index_process_peak_rss_bytes'] / 2**20:.1f} MiB "
            f"through index construction and {meta['process_peak_rss_bytes'] / 2**20:.1f} MiB by the end of retrieval.", "",
        ]
    for lane, info in data["retrieval"].items():
        ms = info["metrics"]
        cells = [_stat(ms[field], interval=True) for field in RETRIEVAL_FIELDS]
        cells += [_stat(ms[field], interval=True, digits=1)
                  for field in ("p50_latency_ms", "p95_latency_ms")]
        lines.append("| " + " | ".join([
            _lane_name(lane), *cells, str(info["scored_queries"]), str(info["failed_rows"]),
            str(info["excluded_rows"]),
        ]) + " |")
    lines += ["", f"![Retrieval metrics and confidence intervals]({stem}-retrieval.png)", "",
              "### Paired nDCG@10 differences", ""]
    for row in data["paired_ndcg_at_10"]:
        bounds = row["bootstrap_95"] or [None, None]
        lines.append(
            f"- {_lane_name(row['target'])} minus {_lane_name(row['baseline'])}: {_fmt(row['mean_delta_ndcg_at_10'])} "
            f"[{_fmt(bounds[0])}, {_fmt(bounds[1])}] over {row['paired_queries']} paired questions."
        )
    lines += ["", "### Stage disclosure", ""]
    lines += [f"- {_lane_name(name)}. {detail}." for name, detail in LANES.items()]
    lines += [
        "",
        "The title-link graph and scripted agentic follow-up are model-free retrieval variants. "
        "Litmus's interactive Graph and Agentic strategies use an LLM for entity extraction "
        "and tool selection, respectively. The two scripted agentic rows isolate the rerank stage.",
        "",
    ]
    if not data["answers"]:
        lines += ["This run measured retrieval only. No answer generator or judge was called."]
        return "\n".join(lines) + "\n"
    lines += [
        "## Answers", "",
        "HotpotQA exact match and token F1 are the primary answer correctness metrics. "
        "Fact precision and recall compare all complete sentences visible in the cited excerpts "
        "with gold supporting facts. Invalid handles count as false positives. Refusal accuracy "
        "uses the eight synthetic controls. `Judge policy` recognizes exact matches independently "
        "of citation support. `Raw judge` covers responses with a parsed model verdict. "
        "Primary answer scores use successfully parsed generations. Generation latency covers "
        "the Ollama request and excludes retrieval and judging. Generation tokens include input and output.",
        "",
        "Scale runs share a single greedy model response and its timing when lanes supplied the "
        "same ordered excerpts for a question. Each lane is scored against the same gold labels. "
        "The physical call ledger counts each request once.",
        "",
        "Each paired cell compares this lane with reranked hybrid on jointly scored answerable questions. "
        "It shows the delta, 95% bootstrap interval, whether that interval excludes zero, and pair count. "
        "An interval containing zero leaves the ordering inconclusive.",
        "",
        "| Lane | Exact match | Token F1 | Paired 95% CI excludes zero? | Fact precision | Fact recall | "
        "Refusal accuracy | Gen. tokens | Gen. p50 ms | Gen. p95 ms | Judge policy | Raw judge | "
        "Guard corrections | Failed | Excluded | Judge failures |",
        "| --- | ---: | ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    pairs = {(row["lane"], row["metric"]): row for row in data.get("paired_answers_vs_hybrid", [])}
    for lane, info in data["answers"].items():
        ms = info["metrics"]
        cells = [_stat(ms[k]) for k in (
            "exact_match", "token_f1", "citation_precision", "citation_recall", "refusal_accuracy",
            "generation_tokens", "p50_generation_ms", "p95_generation_ms", "correctness", "judge_raw_correctness",
        )]
        comparison = "Reference" if lane == "hybrid-reranker" else "<br>".join(
            _paired_cell(pairs.get((lane, metric)), name) for metric, name in (("exact_match", "EM"), ("token_f1", "F1"))
        )
        cells.insert(2, comparison)
        lines.append("| " + " | ".join([
            _lane_name(lane), *cells, str(info.get("guard_corrections", 0)),
            str(info["failed_rows"]), str(info["excluded_rows"]),
            str(info["judge_failed_rows"]),
        ]) + " |")
    if data.get("paired_answers_vs_small_baseline"):
        lines += ["", "### Same-lane comparison with the Qwen3 0.6B small-model baseline", ""]
        for comparison in data["paired_answers_vs_small_baseline"]:
            lines.append(f"- {_lane_name(comparison['lane'])}. " + _paired_cell(comparison, comparison["metric"]))
    lines += [
        "", f"![Deterministic answer metrics]({stem}-answers.png)", "",
        "Generation failures and scoring exclusions are retained in the JSON. The ignored local checkpoint "
        "holds references and generated answers. The judge sees at most two cited excerpts.",
        f"Generator `{data['models']['generator']}`. Judge `{data['models']['judge']}`.",
        "",
        "Comparisons describe this fixed distractor-corpus subset and these local models. "
        "Bootstrap intervals reflect question sampling within the subset. The dry-run estimate "
        "and actual API call ledger use separate fields.",
    ]
    return "\n".join(lines) + "\n"


def publish(out: Path, stem: str, plan: dict, meta: dict, indexes: list[dict], ranks: list[dict],
            answers: list[dict], calls: list[dict], baseline_answers: list[dict] | None = None) -> Path:
    out.mkdir(parents=True, exist_ok=True)
    repeat = plan["repeats"]
    retrieval_repeats = plan["retrieval_repeats"]
    retrieval = summarize(ranks, retrieval_repeats, "retrieval")
    answer = summarize(answers, repeat, "answers", tuple(plan.get("answer_lanes", ANSWER_LANES))) if repeat else {}
    for lane, stats in answer.items():
        stats["guard_corrections"] = sum(row.get("judge_guard_override") == 1 for row in answers if row["lane"] == lane)
    rows = []
    for lane, stats in retrieval.items():
        scored = stats["metrics"]
        row = {"strategy": lane, **{
            field: scored[field]["mean"] for field in (*RETRIEVAL_FIELDS, "p50_latency_ms", "p95_latency_ms")
        }}
        if lane in answer:
            measured = answer[lane]["metrics"]
            row.update({
                "answer_exact_match": measured["exact_match"]["mean"],
                "answer_token_f1": measured["token_f1"]["mean"],
                "judge_correctness": measured["correctness"]["mean"],
                "citation_precision": measured["citation_precision"]["mean"],
                "citation_recall": measured["citation_recall"]["mean"],
                "refusal_accuracy": measured["refusal_accuracy"]["mean"],
                "hallucination_rate": measured["hallucination"]["mean"],
                "tokens_per_query": measured["generation_tokens"]["mean"],
                "cost_usd_per_query": measured["cost_usd_per_query"]["mean"],
            })
        if any(value is not None for key, value in row.items() if key != "strategy"):
            rows.append(row)
    data = {
        "record_type": "benchmark", "schema_version": 1, "git_commit": plan["git_commit"],
        "dataset_version": plan["dataset_version"], "seed": SEED,
        "date": datetime.now(UTC).isoformat(), "models": plan["models"],
        "configuration": plan, "dataset": meta, "indexing": indexes, "rows": rows,
        "retrieval": retrieval, "answers": answer,
        "paired_ndcg_at_10": paired_intervals(ranks, retrieval_repeats),
        "paired_answers_vs_hybrid": paired_answer_intervals(answers),
        "paired_answers_vs_small_baseline": paired_answer_intervals(answers, baseline_answers) if baseline_answers else [],
        "retrieval_queries": ranks,
        "answer_queries": [{key: value for key, value in row.items() if key != "answer"}
                           for row in answers],
        "calls": calls,
        "failed_calls": sum(call["state"] == "failed" for call in calls),
        "interrupted_calls": sum(call["state"] == "reserved" for call in calls),
        "reserved_or_charged_microusd": sum(call["reserved_or_charged_microusd"] for call in calls),
    }
    path = out / f"{stem}.json"
    temporary = path.with_suffix(".part")
    temporary.write_text(json.dumps(data, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    _chart(out / f"{stem}-retrieval.png", retrieval, ("ndcg_at_10", "recall_at_10"), "Retrieval quality")
    if answer:
        _chart(out / f"{stem}-answers.png", answer, ("exact_match", "token_f1"), "Answer track")
    (out / f"{stem}.md").write_text(_markdown(data, stem), encoding="utf-8")
    temporary.replace(path)
    return path
