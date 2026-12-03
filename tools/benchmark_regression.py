"""Gate a complete HotpotQA wide retrieval run against the stored paired baseline."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
from datetime import UTC, datetime
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
BASELINE = ROOT / "results/hotpotqa-wide-retrieval-local-wide-1024.json"
METRICS = ("ndcg_at_10", "recall_at_10")
LANES = frozenset({"dense-only", "bm25-only", "hybrid-round-robin", "hybrid-rrf", "hybrid-reranker",
                   "graph-title-reranker", "agentic-scripted", "agentic-scripted-reranker"})
DRAWS = 2_000


def load(path: Path) -> tuple[dict, str]:
    raw = path.read_bytes()
    result = json.loads(raw)
    config = result["configuration"]
    if (result["record_type"] != "benchmark" or config["profile"] != "wide-retrieval"
            or config["retrieval_repeats"] != 1 or config["provider"] != "local"):
        raise ValueError(f"{path.name} must be one complete local wide retrieval run")
    return result, hashlib.sha256(raw).hexdigest()


def observations(result: dict) -> dict[tuple[str, str], tuple[float, ...]]:
    rows = {}
    for row in result["retrieval_queries"]:
        key = (row["lane"], row["query_id"])
        if key in rows or row["status"] != "ok" or row["repeat"] != 0:
            raise ValueError(f"Repeated, failed or excluded observation for {key}")
        values = tuple(float(row[metric]) for metric in METRICS)
        if any(not math.isfinite(val) or not 0 <= val <= 1 for val in values):
            raise ValueError(f"Invalid metric for {key}")
        rows[key] = values
    ids = {qid for _, qid in rows}
    if len(ids) != 1_024 or set(rows) != {(lane, qid) for lane in LANES for qid in ids}:
        raise ValueError("Every one of the eight lanes must score the full 1,024-question cohort")
    return rows


def compare(baseline: dict, candidate: dict, tolerances: dict[str, float]) -> list[dict]:
    for field in ("dataset_version", "seed", "models"):
        if baseline[field] != candidate[field]:
            raise ValueError(f"Candidate differs in {field}")
    for field in ("dataset_sha256", "retrieval_model_revisions", "retrieval_depth"):
        if baseline["configuration"][field] != candidate["configuration"][field]:
            raise ValueError(f"Candidate differs in configuration.{field}")
    old, new = observations(baseline), observations(candidate)
    if old.keys() != new.keys():
        raise ValueError("Candidate question and lane IDs must match the baseline exactly")
    rng = np.random.default_rng(baseline["seed"])
    query_count = len(old) // len(LANES)
    draws = rng.integers(0, query_count, (DRAWS, query_count))
    checks = []
    for lane in sorted(LANES):
        keys = sorted(key for key in old if key[0] == lane)
        previous = np.asarray([old[key] for key in keys])
        current = np.asarray([new[key] for key in keys])
        differences = current - previous
        for index, metric in enumerate(METRICS):
            deltas = differences[:, index]
            low, high = np.quantile(deltas[draws].mean(axis=1), [0.025, 0.975]).tolist()
            checks.append({
                "lane": lane, "metric": metric, "paired_questions": query_count,
                "baseline_mean": float(previous[:, index].mean()), "candidate_mean": float(current[:, index].mean()),
                "delta": float(deltas.mean()), "ci95": [low, high], "max_drop": tolerances[metric],
                "status": "FAIL" if high < -tolerances[metric] else "PASS",
            })
    return checks


def tolerance(text: str) -> float:
    value = float(text)
    if not math.isfinite(value) or not 0 <= value <= 1:
        raise argparse.ArgumentTypeError("expected a finite absolute drop between 0 and 1")
    return value


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", type=Path, default=BASELINE)
    parser.add_argument("--candidate", type=Path, required=True)
    parser.add_argument("--ndcg-drop", type=tolerance, default=0.02)
    parser.add_argument("--recall-drop", type=tolerance, default=0.02)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    try:
        baseline, baseline_hash = load(args.baseline)
        candidate, candidate_hash = load(args.candidate)
        thresholds = dict(zip(METRICS, (args.ndcg_drop, args.recall_drop), strict=True))
        checks = compare(baseline, candidate, thresholds)
        failed = [row for row in checks if row["status"] == "FAIL"]
        report = {
            "date": datetime.now(UTC).isoformat(), "git_commit": candidate["git_commit"],
            "dataset_version": baseline["dataset_version"], "seed": baseline["seed"], "models": baseline["models"],
            "configuration": {"thresholds": thresholds, "bootstrap_draws": DRAWS,
                              "rule": "upper bound of paired 95% CI < negative allowed drop"},
            "baseline": {"file": args.baseline.name, "sha256": baseline_hash, "commit": baseline["git_commit"]},
            "candidate": {"file": args.candidate.name, "sha256": candidate_hash, "commit": candidate["git_commit"],
                          "replay": candidate.get("regression_replay")},
            "status": "FAIL" if failed else "PASS", "checks": checks,
        }
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(report, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    except (OSError, ValueError, KeyError, TypeError) as error:
        parser.exit(2, f"Invalid regression input: {error}\n")
    print(f"{report['status']}: {len(failed)}/{len(checks)} checks failed. {args.out}")
    for row in failed:
        lo, hi = row["ci95"]
        print(f"{row['lane']} {row['metric']} delta={row['delta']:.4f} CI=[{lo:.4f}, {hi:.4f}]")
    return int(bool(failed))


if __name__ == "__main__":
    raise SystemExit(main())
