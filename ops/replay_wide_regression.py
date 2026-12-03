"""Demonstrate the paired gate using the measured wide reranker ablation."""

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BASELINE = ROOT / "results/hotpotqa-wide-retrieval-local-wide-1024.json"
TARGET = "hybrid-reranker"
ABLATION = "hybrid-rrf"


def main() -> None:
    source = json.loads(BASELINE.read_bytes())
    measured = {row["query_id"]: row for row in source["retrieval_queries"] if row["lane"] == ABLATION}
    source["retrieval_queries"] = [
        {**measured[row["query_id"]], "lane": TARGET} if row["lane"] == TARGET else row
        for row in source["retrieval_queries"]
    ]
    source["regression_replay"] = {
        "mode": "recorded_ablation", "disabled_stage": "cross-encoder reranker",
        "target_lane": TARGET, "measured_source_lane": ABLATION, "original_file": BASELINE.name,
    }
    candidate = ROOT / ".benchmark-cache/wide-reranker-disabled-replay.json"
    candidate.parent.mkdir(parents=True, exist_ok=True)
    candidate.write_text(json.dumps(source, separators=(",", ":")), encoding="utf-8")

    for name, path, expected in (("reranker-disabled", candidate, 1), ("restored", BASELINE, 0)):
        result = subprocess.run([
            sys.executable, str(ROOT / "tools/benchmark_regression.py"), "--candidate", str(path), "--out",
            str(ROOT / f"results/hotpotqa-wide-regression-{name}.json"),
        ], cwd=ROOT, check=False)
        if result.returncode != expected:
            raise SystemExit(f"Unexpected gate exit {result.returncode} for {name}; expected {expected}.")
        print(f"Verified exit {result.returncode} for {name}.")


if __name__ == "__main__":
    main()
