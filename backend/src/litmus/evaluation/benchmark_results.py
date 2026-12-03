"""Read published benchmark summaries from the results directory."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, Field, model_validator

Score = Annotated[float, Field(strict=True, ge=0, le=1)]
Elapsed = Annotated[float, Field(strict=True, ge=0, allow_inf_nan=False)]
Identity = Annotated[str, Field(min_length=1)]


class BenchmarkRow(BaseModel):
    strategy: Identity
    ndcg_at_10: Score | None = None
    recall_at_5: Score | None = None
    recall_at_10: Score | None = None
    mrr: Score | None = None
    p50_latency_ms: Elapsed | None = None
    p95_latency_ms: Elapsed | None = None
    answer_correctness: Score | None = None
    answer_exact_match: Score | None = None
    answer_token_f1: Score | None = None
    judge_correctness: Score | None = None
    citation_precision: Score | None = None
    citation_recall: Score | None = None
    refusal_accuracy: Score | None = None
    hallucination_rate: Score | None = None
    tokens_per_query: Elapsed | None = None
    cost_usd_per_query: Elapsed | None = None

    @model_validator(mode="after")
    def _contains_measurement(self) -> BenchmarkRow:
        if all(value is None for value in self.model_dump(exclude={"strategy"}).values()):
            raise ValueError("A benchmark row must report at least one metric")
        return self


class BenchmarkResult(BaseModel):
    record_type: Literal["benchmark"]
    schema_version: Literal[1]
    git_commit: Annotated[str, Field(pattern=r"^[a-f0-9]{40}$")]
    dataset_version: Identity
    seed: Annotated[int, Field(strict=True)]
    models: Annotated[dict[Identity, Identity], Field(min_length=1)]
    configuration: Annotated[dict, Field(min_length=1, exclude=True)]
    rows: Annotated[list[BenchmarkRow], Field(min_length=1)]


class PublishedBenchmark(BaseModel):
    file: str
    benchmark: BenchmarkResult
    artifacts: list[str]


class BenchmarkResults(BaseModel):
    results: list[PublishedBenchmark]
    invalid_files: int


def benchmark_artifacts(path: Path) -> list[str]:
    companions = [
        path, path.with_suffix(".md"),
        path.with_name(f"{path.stem}-retrieval.png"),
        path.with_name(f"{path.stem}-answers.png"),
    ]
    return [item.name for item in companions if not item.is_symlink() and item.is_file()]


def read_benchmarks(directory: Path) -> BenchmarkResults:
    results: list[PublishedBenchmark] = []
    invalid_files = 0
    for path in sorted(directory.glob("*.json")):
        if path.is_symlink() or not path.is_file():
            continue
        try:
            raw = json.loads(path.read_text(encoding="utf-8-sig"))
            if not isinstance(raw, dict) or raw.get("record_type") != "benchmark":
                continue
            parsed = BenchmarkResult.model_validate(raw)
        except (OSError, ValueError):
            invalid_files += 1
            continue
        if parsed.configuration.get("profile") in {"scale-answers", "scale-groq-answers"}:
            parsed.rows.sort(key=lambda row: (
                -(row.answer_token_f1 if row.answer_token_f1 is not None else -1),
                -(row.answer_exact_match if row.answer_exact_match is not None else -1),
            ))
        else:
            parsed.rows.sort(key=lambda row: -row.ndcg_at_10 if row.ndcg_at_10 is not None else 1)
        results.append(PublishedBenchmark(file=path.name, benchmark=parsed,
                                          artifacts=benchmark_artifacts(path)))
    return BenchmarkResults(results=results, invalid_files=invalid_files)
