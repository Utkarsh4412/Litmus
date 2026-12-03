"""Seed only the bundled public demo files through the running Litmus API."""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend" / "src"))
from litmus.config import settings  # noqa: E402

DEMO_FILES = ("bm25.md", "hybrid.md")
QUESTION = "How does BM25 rank passages?"


def request(client: httpx.Client, method: str, path: str, **kwargs) -> dict:
    response = client.request(method, path, **kwargs)
    if response.is_error:
        detail = response.json().get("detail") if response.headers.get(
            "content-type", ""
        ).startswith("application/json") else None
        raise RuntimeError(f"{method} {path} returned HTTP {response.status_code}: {detail}")
    return response.json()


def build_graph(client: httpx.Client) -> None:
    if not settings.admin_key:
        raise RuntimeError("Set ADMIN_KEY or run tools/demo.ps1 to build the demo graph.")
    job = request(
        client, "POST", "/graph/build", params={"concurrency": 1},
        headers={"X-Admin-Key": settings.admin_key},
    )
    deadline = time.monotonic() + 300
    while time.monotonic() < deadline:
        state = request(client, "GET", job["poll"])
        if state["status"] == "failed":
            raise RuntimeError(f"Demo graph build failed: {state.get('error')}")
        if state["status"] == "completed":
            if state.get("failures"):
                raise RuntimeError(
                    f"Demo graph build had failed chunks: {state['failures']}. "
                    "Check backend logs and rerun the seed to retry those chunks."
                )
            if not state.get("triples"):
                raise RuntimeError("Demo graph build returned no triples. Check the local model.")
            print(f"Graph ready: {state['triples']} triples.", flush=True)
            return
        time.sleep(2)
    raise RuntimeError("Timed out building the demo graph. Check the backend logs.")


def describe(row: dict) -> dict:
    metrics = row.get("metrics") or {}
    retrieval = row.get("retrieval") or {}
    return {
        "strategy": row.get("strategy") or metrics.get("strategy"),
        "provider": row.get("provider") or metrics.get("provider"),
        "model": row.get("model") or metrics.get("model"),
        "answer": row.get("answer"),
        "refusal": row.get("refusal"),
        "grounded": row.get("grounded"),
        "citation_count": row.get("citation_count"),
        "sources": [
            {key: source.get(key) for key in ("document", "chunk_id", "handle", "quote")}
            for source in row.get("sources", [])
        ],
        "retrieval": {"mode": retrieval.get("mode"), "reranker": retrieval.get("reranker"),
                      "counts": retrieval.get("counts"), "degraded": retrieval.get("degraded")},
        "trace": row.get("trace"),
        "latency_ms": row.get("latency_ms"),
        "estimated_cost_usd": metrics.get("estimated_cost_usd"),
    }


def verify(client: httpx.Client, indexed: int) -> None:
    ask = describe(request(
        client, "POST", "/ask", json={"question": QUESTION, "strategy": "classic"}
    ))
    ask["strategy"] = "classic"
    comparison = request(
        client, "POST", "/compare/strategies",
        json={"question": QUESTION, "strategies": ["classic", "graph", "agentic"], "evaluate": False},
    )
    rows = [describe(row) for row in comparison["results"]]
    print("DEMO_SMOKE_JSON=" + json.dumps({
        "question": QUESTION, "indexed_chunks": indexed, "ask": ask, "compare": rows,
    }), flush=True)
    if len(rows) != 3 or any(row["refusal"] or not row["citation_count"] for row in [ask, *rows]):
        raise RuntimeError("The demo smoke needs an answer with citations from each strategy.")
    for row in [ask, *rows]:
        if row["strategy"] in ("classic", "graph") and row["retrieval"]["reranker"] != "cross-encoder":
            raise RuntimeError(f"{row['strategy']} fell back from the cross-encoder.")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--graph", action="store_true", help="Build a graph in the local demo stack")
    parser.add_argument("--verify", action="store_true", help="Run the local Ask and Compare smoke")
    args = parser.parse_args()
    if (args.graph or args.verify) and (
        settings.generator_provider != "local" or settings.ollama_host != "http://ollama:11434"
        or settings.qdrant_collection != "litmus_demo_chunks"
    ):
        parser.error("Graph build and verification use only the isolated local Compose demo.")
    try:
        with httpx.Client(base_url="http://127.0.0.1:8000", timeout=600, trust_env=False) as client:
            for name in DEMO_FILES:
                path = settings.data_path / "demo" / name
                result = request(
                    client, "POST", "/ingest", files={"file": (name, path.read_bytes(), "text/markdown")}
                )
                print(f"Ingested {name}: {result['chunks']} chunk(s).", flush=True)
            indexed = request(client, "GET", "/ingest/stats")["indexed_chunks"]
            if indexed < len(DEMO_FILES):
                raise RuntimeError(f"Expected a populated Qdrant index, found {indexed} chunks.")
            print(f"Qdrant index: {indexed} readable chunks.", flush=True)
            if args.graph:
                build_graph(client)
            if args.verify:
                verify(client, indexed)
    except (OSError, httpx.HTTPError, RuntimeError) as error:
        print(f"Demo seed failed: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
