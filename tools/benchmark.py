# ruff: noqa: E402
"""Run the local HotpotQA benchmark or print an approval-bound paid estimate."""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import importlib.metadata
import json
import os
import random
import re
import subprocess
import sys
import time
from collections import defaultdict
from decimal import Decimal, InvalidOperation
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CACHE = ROOT / ".benchmark-cache"
sys.path.insert(0, str(ROOT / "backend" / "src"))
os.environ.setdefault("HF_HOME", str(CACHE / "hf"))
os.environ.setdefault("HF_HUB_DISABLE_IMPLICIT_TOKEN", "1")
os.environ.setdefault("HF_HUB_DISABLE_XET", "1")
os.environ.setdefault("MPLCONFIGDIR", str(CACHE / "mpl"))
os.environ.setdefault("OMP_NUM_THREADS", "2")
os.environ.setdefault("MKL_NUM_THREADS", "2")

import httpx
import portalocker
from benchmarking.answers import (
    PASSAGES,
    AnswerModel,
    CallFailed,
    Model,
)
from benchmarking.answers import evaluate_answer as score_answer
from benchmarking.dataset import (
    CACHE_NAME,
    DATASET_VERSION,
    PER_KIND,
    SCALE_PER_KIND,
    SEED,
    WIDE_PER_KIND,
    Dataset,
    Query,
    load_dataset,
    subset_metadata,
)
from benchmarking.journal import BudgetLimit, Journal, fingerprint
from benchmarking.retrieval import ANSWER_LANES, DEPTH, LANES, RRF_K, Retriever

from litmus.config import settings
from litmus.evaluation.retrieval import ranked_retrieval_metrics
from litmus.retrieval import store

EMBEDDER = "sentence-transformers/all-MiniLM-L6-v2"
RERANKER = "cross-encoder/ms-marco-MiniLM-L6-v2"
MODEL_REVISIONS = {
    EMBEDDER: "1110a243fdf4706b3f48f1d95db1a4f5529b4d41",
    RERANKER: "233902d25c440f23af6f7d6e94d2946bac0bee0a",
}
SOURCE_PATHS = (
    "tools", "backend/src/litmus/config.py", "backend/src/litmus/schemas",
    "backend/src/litmus/retrieval", "backend/src/litmus/evaluation/retrieval.py",
)


def git_revision() -> str:
    dirty = subprocess.check_output([
        "git", "status", "--porcelain", "--untracked-files=all", "--", *SOURCE_PATHS,
    ], cwd=ROOT, text=True).strip()
    if dirty:
        raise ValueError("Commit benchmark and retrieval source changes before measuring.")
    return subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()


def source_revision() -> str:
    return subprocess.check_output(
        ["git", "log", "-1", "--format=%H", "--", *SOURCE_PATHS], cwd=ROOT, text=True
    ).strip()


def model_snapshot(model: str) -> str:
    from huggingface_hub import snapshot_download

    return snapshot_download(
        model, revision=MODEL_REVISIONS[model],
        allow_patterns=["*.json", "model.safetensors", "vocab.txt", "1_Pooling/*"],
    )


async def local_provenance(url: str, model: str) -> dict:
    from benchmarking.answers import local_endpoint

    base = local_endpoint(url).removesuffix("/api/generate")
    async with httpx.AsyncClient(timeout=10, trust_env=False, follow_redirects=False) as client:
        version = await client.get(base + "/api/version")
        tags = await client.get(base + "/api/tags")
        version.raise_for_status()
        tags.raise_for_status()
    entry = next((x for x in tags.json()["models"] if x["name"] == model), None)
    if entry is None:
        raise ValueError(f"Pull {model} into the loopback Ollama server before benchmarking.")
    return {"url": base, "version": version.json()["version"], "model_digest": entry["digest"]}


def amount(value: str) -> int:
    try:
        usd = Decimal(value)
        if not usd.is_finite() or usd < 0 or usd > 100:
            raise ValueError
        return int(usd * 1_000_000)
    except (ValueError, InvalidOperation) as error:
        raise argparse.ArgumentTypeError("Enter a USD cap in the range 0 to 100.") from error


def rank_targets(dataset: Dataset, quick: bool) -> tuple[Query, ...]:
    if quick:
        return dataset.answer_queries
    return (*dataset.queries, *(query for query in dataset.answer_queries if query.answer is None))


def peak_process_rss_bytes() -> int | None:
    if sys.platform == "win32":
        return None
    import resource

    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return peak if sys.platform == "darwin" else peak * 1024


async def measure_retrieval(
    dataset: Dataset, targets: tuple[Query, ...], journal: Journal, repeats: int
) -> None:
    if len(journal.rows("retrieval")) == len(targets) * len(LANES) * repeats:
        print("Retrieval checkpoints complete. Reusing the recorded ranks.", flush=True)
        return
    settings.embedding_model = model_snapshot(EMBEDDER)
    settings.reranker_model = model_snapshot(RERANKER)
    settings.qdrant_collection = "hotpotqa_benchmark"
    # Avoid unrelated machine auth and cloud settings. All index requests are in process.
    retriever, qdrant, metrics = await Retriever.index(dataset)
    metrics["index_process_peak_rss_bytes"] = peak_process_rss_bytes()
    journal.record_index(metrics)
    print(f"Index ready: {metrics['documents']} documents in {metrics['total_seconds']:.2f}s.", flush=True)
    try:
        for replica in range(repeats):
            rng = random.Random(SEED + replica)
            queries = list(targets)
            rng.shuffle(queries)
            for index, query in enumerate(queries, 1):
                lanes = list(LANES)
                rng.shuffle(lanes)
                for lane in lanes:
                    if journal.get("retrieval", replica, query.id, lane) is not None:
                        continue
                    started = time.perf_counter()
                    row: dict
                    try:
                        ranked, trace = await retriever.rank(query, lane)
                    except (RuntimeError, ValueError) as error:
                        row = {"status": "failed", "error": str(error)[:240], "kind": query.kind}
                    else:
                        elapsed = (time.perf_counter() - started) * 1000
                        scores = ranked_retrieval_metrics(query.relevant, ranked, (5, 10))
                        row = {
                            "status": "ok" if scores is not None else "excluded",
                            "reason": None if scores is not None else "has_no_relevance_labels",
                            "kind": query.kind, "ranked_documents": ranked,
                            "latency_ms": elapsed, "trace": trace,
                        }
                        if scores is not None:
                            row.update(
                                recall_at_5=scores["recall@5"], recall_at_10=scores["recall@10"],
                                mrr=scores["mrr"], ndcg_at_10=scores["ndcg@10"], scored_latency_ms=elapsed,
                            )
                    journal.put("retrieval", replica, query.id, lane, row)
                if index % 12 == 0 or index == len(queries):
                    print(f"Retrieval repeat {replica+1}/{repeats}: {index}/{len(queries)}.", flush=True)
    finally:
        await qdrant.close()
        store._client = None


async def measure_answers(
    dataset: Dataset, targets: tuple[Query, ...], journal: Journal, model: AnswerModel, repeats: int,
    retrieval_repeats: int, answer_lanes: tuple[str, ...], *, reuse_prompts: bool, workers: int,
) -> None:
    limit = asyncio.Semaphore(workers)
    for replica in range(repeats):
        for index, query in enumerate(targets, 1):
            lanes = list(answer_lanes)
            random.Random(f"{SEED}:{replica}:{query.id}").shuffle(lanes)
            groups: dict[tuple[str, ...], list[str]] = defaultdict(list)
            for lane in lanes:
                retrieved = journal.get("retrieval", replica % retrieval_repeats, query.id, lane)
                assert retrieved is not None
                if retrieved["status"] == "failed":
                    journal.put("answers", replica, query.id, lane, {
                        "status": "excluded", "reason": "retrieval_failed", "kind": query.kind,
                    })
                    continue
                key = tuple(retrieved["ranked_documents"][:PASSAGES]) if reuse_prompts else (lane,)
                groups[key].append(lane)

            async def score_group(lanes: list[str], query: Query, replica: int) -> None:
                cached = {lane: journal.get("answers", replica, query.id, lane) for lane in lanes}
                pending = [lane for lane, row in cached.items() if row is None]
                if not pending:
                    return
                source = next((lane for lane, row in cached.items() if row is not None), pending[0])
                row = cached[source]
                if row is None:
                    retrieved = journal.get("retrieval", replica % retrieval_repeats, query.id, source)
                    assert retrieved is not None
                    async with limit:
                        try:
                            row = await score_answer(
                                model, dataset, query, retrieved["ranked_documents"],
                                label=f"{replica}:{query.id}:{source}", seed=SEED + replica,
                            )
                            row["cost_usd_per_query"] = row["charge_microusd"] / 1_000_000
                        except CallFailed as error:
                            row = {"status": "failed", "error": str(error)}
                for lane in pending:
                    journal.put("answers", replica, query.id, lane, {
                        **row, "kind": query.kind, "shared_prompt_source_lane": source,
                    })

            if workers == 1:
                for group in groups.values():
                    await score_group(group, query, replica)
            else:
                await asyncio.gather(*(score_group(group, query, replica) for group in groups.values()))
            if index % 4 == 0 or index == len(targets):
                print(f"Answers repeat {replica+1}/{repeats}: {index}/{len(targets)}.",
                      flush=True)


def saved_retrieval(path: Path, dataset: Dataset) -> tuple[str, list[dict]]:
    raw = path.read_bytes()
    result = json.loads(raw)
    config = result["configuration"]
    ids = [query.id for query in dataset.queries]
    rows = result["retrieval_queries"]
    expected = {(id_, lane) for id_ in ids for lane in LANES}
    if (
        config["profile"] != "scale-retrieval" or result["seed"] != SEED
        or result["dataset_version"] != DATASET_VERSION or config["dataset_sha256"] != dataset.digest
        or config["query_ids"] != ids or config["retrieval_model_revisions"] != MODEL_REVISIONS
        or config["retrieval_depth"] != DEPTH or config["rrf_k"] != RRF_K
        or result["dataset"]["documents"] != len(dataset.passages) or len(rows) != len(expected)
        or {(row["query_id"], row["lane"]) for row in rows} != expected
        or any(row["status"] != "ok" or row["repeat"] != 0
               or any(doc not in dataset.passages for doc in row["ranked_documents"]) for row in rows)
    ):
        raise ValueError("The saved retrieval file does not match the scale corpus and rankings.")
    return hashlib.sha256(raw).hexdigest(), rows


async def run(args: argparse.Namespace) -> Path | None:
    from benchmarking.answers import GEN_TOKENS, JUDGE_TOKENS, JUDGE_VERSION, PASSAGE_CHARS
    from benchmarking.retrieval import GRAPH_ANCHORS, GRAPH_NEIGHBORS

    per_kind = WIDE_PER_KIND if args.wide else SCALE_PER_KIND if args.scale else PER_KIND
    dataset = load_dataset(CACHE, per_kind=per_kind)
    repeats = 0 if args.retrieval_only else 1 if args.quick else args.repeats
    retrieval_repeats = 1 if args.quick else args.retrieval_repeats
    model_name = args.local_model
    targets = dataset.queries if args.retrieval_only else rank_targets(dataset, args.quick)
    models = {"embedding": EMBEDDER, "reranker": RERANKER}
    if not args.retrieval_only:
        models.update(generator=model_name, judge=model_name)
    profile = ("scale-retrieval" if args.retrieval_only else "scale-answers") if args.scale else (
        "full-retrieval" if args.retrieval_only else "quick" if args.quick else "full"
    )
    if args.wide:
        profile = "wide-retrieval"
    answers = () if args.retrieval_only else targets if args.scale else dataset.answer_queries
    answer_lanes = tuple(LANES) if args.scale else ANSWER_LANES
    temperature = 0.0 if args.scale else 0.2
    plan = {
        "git_commit": git_revision(), "profile": profile,
        "dataset_version": DATASET_VERSION, "dataset_sha256": dataset.digest,
        "seed": SEED, "repeats": repeats, "retrieval_repeats": retrieval_repeats,
        "provider": args.provider,
        "cpu_thread_environment": {
            key: os.environ.get(key)
            for key in ("OMP_NUM_THREADS", "MKL_NUM_THREADS", "OPENBLAS_NUM_THREADS")
        },
        "models": models,
        "retrieval_depth": DEPTH, "rrf_k": RRF_K, "graph_anchors": GRAPH_ANCHORS,
        "graph_neighbors": GRAPH_NEIGHBORS, "answer_passages": PASSAGES,
        "passage_characters": PASSAGE_CHARS, "generation_max_tokens": GEN_TOKENS,
        "judge_max_tokens": JUDGE_TOKENS, "ollama_temperature": temperature, "checkpoint_schema": 1,
        "query_ids": [query.id for query in targets],
        "answer_query_ids": [query.id for query in answers],
        "spend_cap_microusd": 0,
    }
    imported: list[dict] = []
    if args.reuse_retrieval:
        digest, imported = saved_retrieval(args.reuse_retrieval, dataset)
        plan["reused_retrieval"] = {"file": args.reuse_retrieval.name, "sha256": digest}
    if answers:
        plan.update(answer_lanes=answer_lanes, judge_version=JUDGE_VERSION,
                    shared_identical_prompts=args.scale, answer_concurrency=args.answer_concurrency)
    if not args.retrieval_only:
        plan["ollama"] = await local_provenance(args.ollama_url, model_name)
    plan["retrieval_model_revisions"] = MODEL_REVISIONS
    plan["library_versions"] = {
        name: importlib.metadata.version(name) for name in (
            "numpy", "pyarrow", "qdrant-client", "sentence-transformers", "torch", "transformers"
        )
    }
    from benchmarking.report import publish

    subset = subset_metadata(dataset)
    meta = {
        **{key: value for key, value in subset.items() if key != "question_ids"},
        "labelled_questions_in_subset": len(dataset.queries),
        "retrieval_labelled_queries": sum(query.answer is not None for query in targets),
        "retrieval_unlabelled_queries": sum(query.answer is None for query in targets),
        "answer_queries": len(answers),
        "answerable_queries": sum(query.answer is not None for query in answers),
        "unanswerable_queries": sum(query.answer is None for query in answers),
    }
    suffix = args.run_id or fingerprint(plan)[:12]
    stem = f"hotpotqa-{plan['profile']}-{args.provider}-{suffix}"
    checkpoint = CACHE / "runs" / f"{stem}.sqlite3"
    checkpoint.parent.mkdir(parents=True, exist_ok=True)
    with portalocker.Lock(str(checkpoint.with_suffix(".lock")), timeout=0):
        journal = Journal(checkpoint, plan)
        try:
            if imported and not journal.rows("retrieval"):
                journal.import_retrieval(imported)
                print(f"Reused {len(imported)} Phase 2 retrieval rows.", flush=True)
            await measure_retrieval(dataset, targets, journal, retrieval_repeats)
            if not args.retrieval_only:
                model = Model(
                    journal, provider=args.provider, model=model_name, ollama_url=args.ollama_url,
                    temperature=temperature,
                )
                try:
                    await measure_answers(dataset, answers, journal, model, repeats, retrieval_repeats,
                                          answer_lanes, reuse_prompts=args.scale, workers=args.answer_concurrency)
                finally:
                    await model.close()
            meta["process_peak_rss_bytes"] = peak_process_rss_bytes()
            return publish(ROOT / "results", stem, plan, meta, journal.indexes(),
                           journal.rows("retrieval"), journal.rows("answers"), journal.calls())
        finally:
            journal.close()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--quick", action="store_true", help="20-query smoke with one repeat")
    parser.add_argument("--retrieval-only", action="store_true",
                        help="Score the full labelled query set without an LLM or judge")
    parser.add_argument("--scale", action="store_true",
                        help=f"Use {2 * SCALE_PER_KIND} labelled questions plus synthetic answer controls")
    parser.add_argument("--wide", action="store_true", help=f"Use the {2 * WIDE_PER_KIND}-question retrieval subset")
    parser.add_argument("--repeats", type=int, help="Answer repeats (default three, or one for greedy scale inference)")
    parser.add_argument("--reuse-retrieval", type=Path, help="Reuse validated Phase 2 scale ranks")
    parser.add_argument("--answer-concurrency", type=int, choices=(1, 2), default=1)
    parser.add_argument("--retrieval-repeats", type=int, default=1,
                        help="Repeat the deterministic retrieval measurement for timing comparisons")
    parser.add_argument("--provider", choices=("local", "groq"),
                        default=os.environ.get("LITMUS_BENCHMARK_PROVIDER", "local"))
    parser.add_argument("--local-model", default="qwen3:0.6b")
    parser.add_argument("--ollama-url", default="http://127.0.0.1:11434")
    parser.add_argument("--spend-cap", type=amount, default="0", help="Free benchmark spend cap (must be zero)")
    parser.add_argument("--dry-run", action="store_true", help="Print the provider plan without API calls")
    parser.add_argument("--approval-file", type=Path, help="Owner approval matching paid plan")
    parser.add_argument("--run-id", help="Optional stable ID for a separately resumable run")
    parser.add_argument("--plan-out", type=Path, help="Optional output path for the offline Groq plan")
    args = parser.parse_args()
    if args.wide and (not args.retrieval_only or args.scale or args.provider != "local"):
        parser.error("Use --wide only with the local --retrieval-only profile.")
    if args.spend_cap:
        parser.error("The free benchmark spend cap must be zero.")
    if args.provider == "groq":
        if (not args.scale or args.quick or args.retrieval_only or args.repeats not in (None, 1)
                or args.retrieval_repeats != 1 or args.answer_concurrency != 1):
            parser.error("Groq uses the saved scale answer contexts, one pass and one in-flight call.")
        if not args.dry_run and not (args.run_id and re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,39}", args.run_id)):
            parser.error("Groq execution requires a simple --run-id for checkpoint resume.")
        return run_groq(args)
    if args.provider != "local" or args.plan_out or args.dry_run or args.approval_file:
        parser.error("Use --provider groq for dry runs and approval. Local inference requires no approval file.")
    if args.scale and (args.quick or args.provider != "local" or args.dry_run or args.approval_file):
        parser.error("Scale execution accepts local retrieval and answer runs only.")
    if args.reuse_retrieval and (not args.scale or args.retrieval_only or args.retrieval_repeats != 1):
        parser.error("Reuse is available for scale answer runs with one retrieval pass.")
    if args.repeats is None:
        args.repeats = 1 if args.scale and not args.retrieval_only else 3
    if args.retrieval_only and (args.quick or args.provider != "local" or args.dry_run
                                or args.approval_file):
        parser.error("Retrieval-only runs use the full query set and no provider or approval options.")
    if not 1 <= args.retrieval_repeats <= args.repeats:
        parser.error("Retrieval repeats must be between one and the number of answer repeats.")
    if (not args.scale and args.repeats < 3) or (args.run_id and not re.fullmatch(
        r"[a-z0-9][a-z0-9_-]{0,39}", args.run_id
    )):
        parser.error("Non-scale full runs require at least three repeats. Use a simple run ID.")
    try:
        result = asyncio.run(run(args))
    except (ValueError, RuntimeError, httpx.HTTPError, BudgetLimit, portalocker.LockException) as error:
        print(f"Benchmark stopped: {error}", file=sys.stderr)
        return 1
    if result is not None:
        print(f"Published {result}")
    return 0


def run_groq(args: argparse.Namespace) -> int:
    from benchmarking.groq import GroqConfig, QuotaPause
    from benchmarking.groq_run import comparison_plan, disk_guard, estimate, execute

    try:
        disk_guard()
        config = GroqConfig.from_env()
        git_revision()  # Reject dirty benchmark source, even for a dry run.
        if not (CACHE / CACHE_NAME).is_file():
            raise ValueError("Build the pinned local dataset cache before using the offline Groq planner.")
        dataset = load_dataset(CACHE, per_kind=SCALE_PER_KIND)
        source = args.reuse_retrieval or ROOT / "results" / "hotpotqa-scale-answers-local-p3-local.json"
        plan, baseline, questions = comparison_plan(source, dataset, config, source_revision())
        if args.dry_run:
            draft = estimate(plan, baseline, dataset, questions)
            destination = args.plan_out or ROOT / "results" / "hotpotqa-groq-free-dry-run.json"
            destination.write_text(json.dumps(draft, indent=2) + "\n", encoding="utf-8")
            print(json.dumps({key: value for key, value in draft.items() if key != "configuration"}, indent=2))
            print(f"Saved offline plan at {destination}.")
        else:
            result = asyncio.run(execute(ROOT, CACHE, plan, baseline, dataset, questions, config,
                                         args.run_id, args.approval_file))
            print(f"Published {result}")
    except QuotaPause as error:
        print(f"Groq benchmark paused: {error}", file=sys.stderr)
        return 75
    except (ValueError, KeyError, OSError, RuntimeError, portalocker.LockException) as error:
        print(f"Groq benchmark stopped: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
