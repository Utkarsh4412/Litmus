"""Benchmark the shared Litmus retrieval primitives and explicit offline variants."""

from __future__ import annotations

import re
import time
from typing import Literal

from qdrant_client import AsyncQdrantClient

from benchmarking.dataset import Dataset, Query
from litmus.retrieval.fusion import reciprocal_rank_fusion
from litmus.retrieval.rerank import rerank_scored_async
from litmus.retrieval.retrieve import hybrid_search
from litmus.schemas import Chunk

DEPTH = 20
RRF_K = 60
GRAPH_ANCHORS = 3
GRAPH_NEIGHBORS = 12
LANES = {
    "dense-only": "Dense similarity search",
    "bm25-only": "Scoped BM25",
    "hybrid-round-robin": "Dense and BM25 with rank interleaving",
    "hybrid-rrf": "Dense and BM25 with RRF",
    "hybrid-reranker": "Dense, BM25, RRF and cross-encoder",
    "graph-title-reranker": "Hybrid RRF, title-link expansion, RRF merge and cross-encoder",
    "agentic-scripted": "Hybrid RRF, one result-informed follow-up search and RRF merge",
    "agentic-scripted-reranker": "Scripted agentic retrieval followed by the same cross-encoder",
}
ANSWER_LANES = ("hybrid-reranker", "graph-title-reranker", "agentic-scripted")
RERANKED = {"hybrid-reranker", "graph-title-reranker", "agentic-scripted-reranker"}


def _title_graph(passages: dict[str, tuple[str, str]]) -> dict[str, tuple[str, ...]]:
    titles = {title.casefold(): id_ for id_, (title, _) in passages.items() if len(title) >= 4}
    if not titles:
        return dict.fromkeys(passages, ())
    pattern = re.compile(
        r"(?<!\w)(?:" + "|".join(re.escape(title) for title in sorted(titles, key=len, reverse=True))
        + r")(?!\w)"
    )
    return {
        id_: tuple(sorted({
            titles[match.group()] for match in pattern.finditer(text.casefold())
            if titles[match.group()] != id_
        }))
        for id_, (_, text) in passages.items()
    }


def _merge(rankings: dict[str, list[Chunk]]) -> list[Chunk]:
    return [hit.chunk for hit in reciprocal_rank_fusion(rankings, k=RRF_K)[:DEPTH]]


class Retriever:
    def __init__(self, dataset: Dataset):
        self.chunks = {
            id_: Chunk(
                id=f"{id_}:0", doc_id=id_, text=f"{title}\n{text}", tokens=len(text.split()),
                metadata={"filename": id_, "title": title},
            )
            for id_, (title, text) in dataset.passages.items()
        }
        self.links = _title_graph(dataset.passages)

    @classmethod
    async def index(cls, dataset: Dataset) -> tuple[Retriever, AsyncQdrantClient, dict]:
        from benchmark_retrieval import build_index

        started = time.perf_counter()
        retriever = cls(dataset)
        graph_time = time.perf_counter() - started
        vector_start = time.perf_counter()
        client = await build_index(list(retriever.chunks.values()), with_vectors=True)
        vector_time = time.perf_counter() - vector_start
        try:
            bm25_start = time.perf_counter()
            sample = dataset.queries[0].question
            await retriever.search(sample, "sparse")
            bm25_time = time.perf_counter() - bm25_start
            index_time = time.perf_counter() - started
            # Load the reranker and warm CPU inference before comparing warm query timings.
            await retriever.rank(dataset.queries[0], "hybrid-reranker")
        except Exception:
            await client.close()
            raise
        return retriever, client, {
            "total_seconds": index_time, "vector_index_seconds": vector_time,
            "bm25_build_and_warmup_seconds": bm25_time, "graph_build_seconds": graph_time,
            "documents": len(retriever.chunks), "chunks": len(retriever.chunks),
            "directed_title_edges": sum(map(len, retriever.links.values())),
            "persistent_index_bytes": 0,  # The local Qdrant client is in memory.
        }

    async def search(
        self, question: str, mode: str, *, fusion: Literal["rrf", "round-robin"] = "rrf"
    ) -> list[Chunk]:
        result = await hybrid_search(
            question, mode=mode, final_k=DEPTH, dense_k=DEPTH, sparse_k=DEPTH,
            rerank=False, rrf_k=RRF_K, fusion=fusion,
        )
        if result.diagnostics.degraded:
            raise RuntimeError(f"Retrieval degraded: {result.diagnostics.degraded}.")
        return result.chunks

    async def rank(self, query: Query, lane: str) -> tuple[list[str], dict]:
        question = query.question
        trace: dict = {}
        if lane in ("dense-only", "bm25-only"):
            raw = await self.search(question, "dense" if lane == "dense-only" else "sparse")
        elif lane == "hybrid-round-robin":
            raw = await self.search(question, "hybrid", fusion="round-robin")
        else:
            raw = await self.search(question, "hybrid")
            if lane == "graph-title-reranker":
                neighbors = dict.fromkeys(
                    target for chunk in raw[:GRAPH_ANCHORS] for target in self.links[chunk.doc_id]
                )
                linked = [self.chunks[doc] for doc in list(neighbors)[:GRAPH_NEIGHBORS]]
                initial = {chunk.doc_id for chunk in raw}
                trace["graph_expansion_count"] = len(linked)
                raw = _merge({"hybrid": raw, "linked": linked})
                trace["graph_new_link_ids"] = [chunk.doc_id for chunk in linked
                                               if chunk.doc_id not in initial]
                trace["graph_new_candidate_ids"] = [chunk.doc_id for chunk in raw
                                                    if chunk.doc_id not in initial]
            elif lane.startswith("agentic-scripted") and raw:
                titles = [str(chunk.metadata["title"]) for chunk in raw[:2]]
                follow_up = await self.search(f"{question} {' '.join(titles)}", "hybrid")
                raw = _merge({"initial": raw, "follow_up": follow_up})
                trace["search_count"] = 2
        if lane in RERANKED and raw:
            result = await rerank_scored_async(question, raw, top_k=DEPTH)
            if result.reranker != "cross-encoder":
                raise RuntimeError(f"Cross-encoder degraded to {result.reranker}.")
            raw = result.chunks
            trace["reranker"] = result.reranker
        return [chunk.doc_id for chunk in raw], trace
