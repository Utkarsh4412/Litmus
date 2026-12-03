"""Build a small common corpus from a pinned HotpotQA distractor snapshot."""

from __future__ import annotations

import argparse
import hashlib
import json
import random
from dataclasses import asdict, dataclass, field
from itertools import chain
from pathlib import Path

import httpx
import pyarrow.parquet as pq

REPOSITORY = "hotpotqa/hotpot_qa"
REVISION = "1908d6afbbead072334abe2965f91bd2709910ab"
SOURCE = (
    f"https://huggingface.co/datasets/{REPOSITORY}/resolve/{REVISION}/"
    "distractor/validation-00000-of-00001.parquet"
)
CACHE_NAME = "hotpotqa-1908d6af.parquet"
PARQUET_SHA256 = "c20b638ca82b21d04fe12e14ff417ad05153d4d215a65de54497fca4e972f7c6"
DATASET_VERSION = f"hotpotqa-v1-distractor-validation@{REVISION}"
SEED = 1729
PER_KIND = 24
SCALE_PER_KIND = 160
WIDE_PER_KIND = 512
SUBSET_PER_KIND = {"original": PER_KIND, "scale": SCALE_PER_KIND, "wide": WIDE_PER_KIND}
ANSWERABLE = 12
UNANSWERABLE = 8


@dataclass(frozen=True)
class Query:
    id: str
    question: str
    answer: str | None
    relevant: tuple[str, ...]
    supporting: tuple[tuple[str, str], ...]
    kind: str


@dataclass(frozen=True)
class Dataset:
    digest: str
    passages: dict[str, tuple[str, str]]
    queries: tuple[Query, ...]
    answer_queries: tuple[Query, ...]
    sentences: dict[str, tuple[str, ...]] = field(default_factory=dict)


def _download(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".part")
    with httpx.stream("GET", SOURCE, follow_redirects=True, timeout=90) as response:
        response.raise_for_status()
        with temporary.open("wb") as handle:
            for chunk in response.iter_bytes():
                handle.write(chunk)
    temporary.replace(path)


def _doc_id(title: str) -> str:
    return hashlib.sha256(title.strip().casefold().encode("utf-8")).hexdigest()[:20]


def load_dataset(cache: Path, *, per_kind: int = PER_KIND) -> Dataset:
    if per_kind < ANSWERABLE // 2:
        raise ValueError(f"Select at least {ANSWERABLE // 2} questions per kind.")
    path = cache / CACHE_NAME
    if not path.is_file():
        _download(path)
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    if digest != PARQUET_SHA256:
        raise ValueError("The cached HotpotQA snapshot failed its pinned SHA-256 check.")
    rows = pq.read_table(
        path, columns=["id", "question", "answer", "type", "context", "supporting_facts"]
    ).to_pylist()

    rng = random.Random(SEED)
    samples = []
    for topic in ("bridge", "comparison"):
        ordered = sorted((row for row in rows if row["type"] == topic), key=lambda row: row["id"])
        samples.append(rng.sample(ordered, per_kind))
    selected = [row for pair in zip(*samples, strict=True) for row in pair]

    documents: dict[str, tuple[str, dict[str, None]]] = {}
    queries = []
    for row in selected:
        context = row["context"]
        by_title = dict(zip(context["title"], context["sentences"], strict=True))
        for title, sentences in by_title.items():
            _, all_sentences = documents.setdefault(_doc_id(title), (title, {}))
            all_sentences.update(dict.fromkeys(s.strip() for s in sentences if s.strip()))
        supporting = tuple(
            (_doc_id(title), by_title[title][index].strip())
            for title, index in zip(
                row["supporting_facts"]["title"], row["supporting_facts"]["sent_id"], strict=True
            )
        )
        if not supporting:
            raise ValueError(f"Missing relevance labels for selected question {row['id']}.")
        relevant = tuple(sorted({doc for doc, _ in supporting}))
        queries.append(
            Query(row["id"], row["question"], row["answer"], relevant, supporting, row["type"])
        )

    passages = {k: (title, " ".join(parts)) for k, (title, parts) in sorted(documents.items())}
    sample = queries[:ANSWERABLE]
    negatives = []
    for query in sample[:UNANSWERABLE]:
        marker = hashlib.sha256(f"{SEED}:{query.id}".encode()).hexdigest()[:12].upper()
        if any(marker in content for _, content in passages.values()):
            raise ValueError(f"Negative control marker unexpectedly appears in corpus: {marker}")
        title = passages[query.relevant[0]][0]
        negatives.append(Query(
            f"negative-{query.id}",
            f"What accession code was assigned to {title} in index HQA-{marker}?",
            None, (), (), "constructed_unanswerable",
        ))
    return Dataset(digest, passages, tuple(queries), (*sample, *negatives), {
        key: tuple(parts) for key, (_, parts) in documents.items()
    })


def subset_metadata(dataset: Dataset) -> dict:
    supporting_ids = {document for query in dataset.queries for document in query.relevant}
    return {
        "dataset_version": DATASET_VERSION,
        "split": "distractor/validation",
        "source_url": SOURCE,
        "source_sha256": dataset.digest,
        "seed": SEED,
        "question_ids": [query.id for query in dataset.queries],
        "documents": len(dataset.passages),
        "supporting_documents": len(supporting_ids),
        "distractor_only_documents": len(dataset.passages) - len(supporting_ids),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--subset", choices=tuple(SUBSET_PER_KIND), default="original")
    args = parser.parse_args()
    cache = Path(__file__).resolve().parents[2] / ".benchmark-cache"
    dataset = load_dataset(cache, per_kind=SUBSET_PER_KIND[args.subset])
    meta = subset_metadata(dataset)
    destination = cache / f"hotpotqa-subset-{args.subset}-{SEED}.json"
    temporary = destination.with_suffix(".part")
    data = {
        "metadata": meta,
        "passages": dataset.passages,
        "questions": [asdict(query) for query in chain(
            dataset.queries, (query for query in dataset.answer_queries if query.answer is None)
        )],
    }
    temporary.write_text(json.dumps(data, ensure_ascii=False) + "\n", encoding="utf-8")
    temporary.replace(destination)
    print(f"{len(dataset.queries)} labelled questions, {len(dataset.passages)} paragraphs "
          f"({meta['distractor_only_documents']} distractor-only) at {destination}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
