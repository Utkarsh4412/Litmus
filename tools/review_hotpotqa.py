"""Export blind HotpotQA review CSVs, score agreement, or quote paid inference offline."""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import random
import sqlite3
import sys
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CACHE = ROOT / ".benchmark-cache"
sys.path[:0] = [str(ROOT / "tools"), str(ROOT / "backend" / "src")]

LABEL_COLUMNS = ("id", "question", "gold_answer", "retrieved_context", "model_answer", "human_label")
VERDICT_COLUMNS = ("id", "judge_verdict", "raw_model_verdict", "verdict_source", "lane", "stratum")
SAMPLE_COUNTS = {"answerable_exact": 16, "answerable_non_exact": 18, "synthetic": 16}
PRICE_SOURCE = "https://platform.claude.com/docs/en/about-claude/pricing"
PRICE_CHECKED = "2026-11-26"
PRICE_PER_MILLION = {"claude-haiku-4-5-20251001": (1, 5), "claude-sonnet-4-6": (3, 15)}
REFERENCE_KIND = "LLM reference labels (not human)"


def write_json(path: Path, data: dict) -> None:
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False, allow_nan=False) + "\n", encoding="utf8")


def write_csv(path: Path, columns: tuple[str, ...], rows: list[dict]) -> None:
    with path.open("x", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=columns)
        writer.writeheader()
        writer.writerows(rows)


def spreadsheet_text(value: str) -> str:
    stripped = value.lstrip()
    if value and (value[0] in "\t\r\n" or (stripped and stripped[0] in "=+-@＝＋－＠")):
        return "'" + value
    return value


def result_dataset(path: Path):
    from benchmarking.dataset import DATASET_VERSION, SCALE_PER_KIND, load_dataset

    result = json.loads(path.read_text(encoding="utf-8-sig"))
    if result["configuration"]["profile"] != "scale-answers":
        raise ValueError("Select a completed scale answer benchmark.")
    dataset = load_dataset(CACHE, per_kind=SCALE_PER_KIND)
    if result["dataset_version"] != DATASET_VERSION or result["configuration"]["dataset_sha256"] != dataset.digest:
        raise ValueError("The saved result does not match the pinned source.")
    queries = {query.id: query for query in (*dataset.queries, *dataset.answer_queries)}
    ranks = {(row["repeat"], row["query_id"], row["lane"]): row for row in result["retrieval_queries"]}
    return result, dataset, queries, ranks


def identity(result: dict) -> dict:
    return {key: result[key] for key in ("git_commit", "dataset_version", "seed", "models", "configuration")}


def choose_cases(rows: list[dict], seed: int) -> list[tuple[str, dict]]:
    rng = random.Random(seed)
    candidates = sorted(rows, key=lambda row: (row["query_id"], row["lane"], row["repeat"]))
    rng.shuffle(candidates)
    chosen = []
    lane_counts: Counter = Counter()
    question_counts: Counter = Counter()
    groups: set = set()

    def group(row: dict) -> tuple:
        return row["repeat"], row["query_id"], row["shared_prompt_source_lane"]

    def outcome(row: dict, stratum: str) -> bool:
        return bool(row["refused"]) if stratum == "synthetic" else row["token_f1"] == 0

    for stratum, count in SAMPLE_COUNTS.items():
        pool = [row for row in candidates if row["stratum"] == stratum]
        if len(pool) < count:
            raise ValueError(f"Only {len(pool)} scored rows are available for {stratum}.")
        outcome_counts: Counter = Counter()
        for _ in range(count):
            selected = min(pool, key=lambda row: (
                group(row) in groups,
                outcome_counts[outcome(row, stratum)],
                lane_counts[row["lane"]],
                question_counts[row["query_id"]],
            ))
            pool.remove(selected)
            chosen.append((stratum, selected))
            groups.add(group(selected))
            lane_counts[selected["lane"]] += 1
            question_counts[selected["query_id"]] += 1
            outcome_counts[outcome(selected, stratum)] += 1
    rng.shuffle(chosen)
    return chosen


def sample(result_path: Path, journal_path: Path, output: Path) -> None:
    from benchmarking.answers import PASSAGES, format_excerpt
    from benchmarking.journal import fingerprint

    result, dataset, queries, ranks = result_dataset(result_path)
    completed = {(row["repeat"], row["query_id"], row["lane"]): row for row in result["answer_queries"]}
    candidates = []
    failed_or_excluded = 0
    with sqlite3.connect(journal_path.resolve().as_uri() + "?mode=ro", uri=True) as db:
        if db.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise ValueError("The answer checkpoint failed SQLite integrity checking.")
        if db.execute("SELECT plan FROM meta").fetchone()[0] != fingerprint(result["configuration"]):
            raise ValueError("The checkpoint belongs to another run plan.")
        recorded = db.execute("SELECT replica, query_id, lane, payload FROM rows WHERE track='answers'").fetchall()
        if len(recorded) != len(completed):
            raise ValueError("The result and checkpoint row counts differ.")
    for repeat, query_id, lane, payload in recorded:
        row = json.loads(payload)
        published = completed[repeat, query_id, lane]
        if any(value != published.get(key) for key, value in row.items() if key != "answer"):
            raise ValueError("The checkpoint differs from the published answer audit.")
        if row["status"] != "ok":
            failed_or_excluded += 1
            continue
        if row["answerable"] and row["correctness"] is None:
            continue
        stratum = ("answerable_exact" if row["exact_match"] else "answerable_non_exact") \
            if row["answerable"] else "synthetic"
        candidates.append({**row, "repeat": repeat, "query_id": query_id, "lane": lane, "stratum": stratum})

    chosen = choose_cases(candidates, result["seed"])
    blind = []
    verdicts = []
    selection_counts: Counter = Counter()
    for stratum, row in chosen:
        key = (row["repeat"], row["query_id"], row["lane"])
        query = queries[row["query_id"]]
        id_ = "hqa-" + hashlib.sha256(json.dumps([result["git_commit"], *key]).encode()).hexdigest()[:20]
        retrieved = ranks[row["repeat"] % result["configuration"]["retrieval_repeats"], *key[1:]]
        excerpts = [format_excerpt(index, *dataset.passages[doc]) for index, doc in enumerate(
            retrieved["ranked_documents"][:PASSAGES], start=1
        )]
        policy = row["correctness"] if row["answerable"] else row["refusal_accuracy"]
        blind.append({
            "id": id_, "question": spreadsheet_text(query.question),
            "gold_answer": spreadsheet_text(query.answer if query.answer is not None else "[synthetic] UNKNOWN"),
            "retrieved_context": spreadsheet_text("\n\n".join(excerpts)),
            "model_answer": spreadsheet_text(row["answer"]), "human_label": "",
        })
        verdicts.append({
            "id": id_, "judge_verdict": "" if policy is None else int(policy),
            "raw_model_verdict": "" if row["judge_raw_correctness"] is None else int(row["judge_raw_correctness"]),
            "verdict_source": row["judge_verdict_source"], "lane": row["lane"], "stratum": stratum,
        })
        selection_counts[stratum] += 1
    output.mkdir(parents=True, exist_ok=True)
    targets = [output / name for name in ("hotpotqa-blind-labels.csv", "hotpotqa-sealed-verdicts.csv", "manifest.json")]
    if any(path.exists() for path in targets):
        raise ValueError("Choose a new output directory to preserve existing human labels.")
    write_csv(targets[0], LABEL_COLUMNS, blind)
    write_csv(targets[1], VERDICT_COLUMNS, verdicts)
    groups = {(row["repeat"], row["query_id"], row["shared_prompt_source_lane"]) for _, row in chosen}
    write_json(targets[2], {
        **identity(result), "date": datetime.now(UTC).isoformat(),
        "strata": dict(selection_counts), "lane_counts": dict(Counter(row["lane"] for row in verdicts)),
        "synthetic_correct_refusals": sum(row["refused"] for stratum, row in chosen if stratum == "synthetic"),
        "independent_prompt_groups": len(groups), "label_rows": len(blind),
        "benchmark_failed_or_excluded": failed_or_excluded,
        "benchmark_scored_without_judge_policy": len(completed) - failed_or_excluded - len(candidates),
        "blind_csv_sha256": hashlib.sha256(targets[0].read_bytes()).hexdigest(),
        "sealed_csv_sha256": hashlib.sha256(targets[1].read_bytes()).hexdigest(),
    })
    print(f"Exported {len(blind)} blind rows into {output}.")


def read_csv(path: Path, required: set[str]) -> dict[str, dict[str, str]]:
    with path.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        if not reader.fieldnames or not required <= set(reader.fieldnames):
            raise ValueError(f"Missing required columns in {path.name}.")
        result = {}
        for row in reader:
            if not row.get("id") or row["id"] in result or None in row or None in row.values():
                raise ValueError(f"Missing/duplicate ID or malformed cells in {path.name}.")
            result[row["id"]] = row
        return result


def agreement_scores(pairs: list[tuple[int, int]], *, rows: str = "human", columns: str = "judge") -> dict:
    counts = Counter(pairs)
    size = len(pairs)
    observed: float | None = None
    expected: float | None = None
    if size:
        observed = (counts[0, 0] + counts[1, 1]) / size
        human_positives = counts[1, 0] + counts[1, 1]
        judge_positives = counts[0, 1] + counts[1, 1]
        expected = (human_positives * judge_positives
                    + (size - human_positives) * (size - judge_positives)) / size**2
    kappa = ((observed - expected) / (1 - expected)
             if observed is not None and expected is not None and expected < 1 else None)
    return {"n": size, "accuracy": observed, "cohens_kappa": kappa,
            f"confusion_matrix_{rows}_rows_{columns}_columns": [
                [counts[0, 0], counts[0, 1]], [counts[1, 0], counts[1, 1]],
            ]}


def agreement(labels_path: Path, verdicts_path: Path, output: Path | None) -> None:
    labels = read_csv(labels_path, {"id", "human_label"})
    verdicts = read_csv(verdicts_path, {"id", "judge_verdict", "raw_model_verdict"})
    if labels.keys() != verdicts.keys():
        raise ValueError("The blind CSV and separate verdict file must contain the same IDs.")
    scored: dict[str, list[tuple[int, int]]] = {"judge_policy": [], "raw_model": []}
    labelled = 0
    for id_, row in labels.items():
        label = row["human_label"].strip()
        if not label:
            continue
        if label not in {"0", "1"}:
            raise ValueError("Enter 1 for correct or appropriate refusal, 0 otherwise, or leave blank.")
        labelled += 1
        for key, column in (("judge_policy", "judge_verdict"), ("raw_model", "raw_model_verdict")):
            verdict = verdicts[id_][column].strip()
            if verdict in {"0", "1"}:
                scored[key].append((int(label), int(verdict)))
            elif verdict:
                raise ValueError("The verdict file contains an invalid verdict.")
    manifest_path = verdicts_path.with_name("manifest.json")
    provenance = {}
    if manifest_path.exists():
        manifest = json.loads(manifest_path.read_text(encoding="utf-8-sig"))
        if hashlib.sha256(verdicts_path.read_bytes()).hexdigest() != manifest["sealed_csv_sha256"]:
            raise ValueError("The separate verdict file was modified after sampling.")
        provenance = identity(manifest)
    data = {**provenance, "date": datetime.now(UTC).isoformat(), "records": len(labels), "human_labelled": labelled,
            "unlabelled": len(labels) - labelled, **{key: agreement_scores(pairs) for key, pairs in scored.items()}}
    for key in scored:
        data[key]["labelled_without_verdict"] = labelled - data[key]["n"]
    if output:
        write_json(output, data)
    print(json.dumps(data, indent=2))


def reference_agreement(folder: Path, output: Path) -> None:
    labels_path = folder / "hotpotqa-llm-reference-labels.csv"
    lock = json.loads((folder / "llm-reference-lock.json").read_text(encoding="utf-8-sig"))
    manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8-sig"))
    if (hashlib.sha256(labels_path.read_bytes()).hexdigest() != lock["labels_sha256"]
            or lock["blind_source_sha256"] != manifest["blind_csv_sha256"]):
        raise ValueError("The locked LLM reference labels do not match the blind sample.")
    labels = read_csv(labels_path, {"id", "gold_answer", "llm_reference_label", "reason"})
    verdicts_path = folder / "hotpotqa-sealed-verdicts.csv"
    if hashlib.sha256(verdicts_path.read_bytes()).hexdigest() != manifest["sealed_csv_sha256"]:
        raise ValueError("The sealed verdicts do not match the sample manifest.")
    verdicts = read_csv(verdicts_path, {"id", "judge_verdict", "raw_model_verdict", "stratum"})
    if labels.keys() != verdicts.keys():
        raise ValueError("The LLM reference labels and sealed verdicts contain different IDs.")
    groups: dict = {}
    for stratum in ("answerable", "synthetic_refusal"):
        selected = {id_: row for id_, row in labels.items()
                    if row["gold_answer"].startswith("[synthetic]") == (stratum == "synthetic_refusal")}
        available = {id_: row["llm_reference_label"] for id_, row in selected.items()
                     if row["llm_reference_label"]}
        if any(value not in {"0", "1"} for value in available.values()):
            raise ValueError("LLM reference labels must be 0, 1, or blank.")
        scores = {}
        for name, key in (("judge_policy", "judge_verdict"), ("raw_model", "raw_model_verdict")):
            pairs = [(int(value), int(verdicts[id_][key])) for id_, value in available.items()
                     if verdicts[id_][key] in {"0", "1"}]
            scores[name] = {**agreement_scores(pairs, rows="llm_reference"),
                            "reference_rows_without_verdict": len(available) - len(pairs)}
        groups[stratum] = {"rows": len(selected), "reference_blanks": len(selected) - len(available), **scores}
    data = {
        **identity(manifest), **lock, "source_judge_model": manifest["models"]["judge"],
        "agreement_date": datetime.now(UTC).isoformat(), "groups": groups,
        "note": "No human labeled these rows. Synthetic refusal scores are deterministic policy decisions. "
                "The raw model has no refusal-row verdicts. Agreement describes this stratified sample.",
    }
    write_json(output, data)
    print(json.dumps(groups, indent=2))


def spotcheck_agreement(filled: Path, folder: Path, output: Path) -> None:
    spotcheck = read_csv(filled, {"id", "spotcheck_label"})
    labels_path = folder / "hotpotqa-llm-reference-labels.csv"
    lock = json.loads((folder / "llm-reference-lock.json").read_text(encoding="utf-8-sig"))
    manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8-sig"))
    if (set(spotcheck) != set(lock["spotcheck_ids"])
            or hashlib.sha256(labels_path.read_bytes()).hexdigest() != lock["labels_sha256"]):
        raise ValueError("The filled spot-check must use the original ten IDs and locked LLM reference file.")
    reference = read_csv(labels_path, {"id", "llm_reference_label"})
    given = {id_: row["spotcheck_label"].strip() for id_, row in spotcheck.items()}
    if any(value not in {"0", "1", ""} for value in given.values()):
        raise ValueError("Spot-check labels must be 0, 1, or blank.")
    pairs = [(int(value), int(reference[id_]["llm_reference_label"])) for id_, value in given.items()
             if value and reference[id_]["llm_reference_label"]]
    scores = agreement_scores(pairs, columns="llm_reference")
    data = {**identity(manifest), "label_kind": REFERENCE_KIND, "labeler_model": lock["labeler_model"],
            "spotcheck_seed": lock["spotcheck_seed"], "sample_rows": len(given),
            "date": datetime.now(UTC).isoformat(), **scores}
    write_json(output, data)
    print(json.dumps(scores, indent=2))


def paired_baseline(result_path: Path, output: Path, report_path: Path | None) -> None:
    from benchmarking.report import BOOTSTRAP_DRAWS, _markdown, paired_answer_intervals

    result = json.loads(result_path.read_text(encoding="utf-8-sig"))
    if result["configuration"]["profile"] != "scale-answers" or result["models"]["generator"] != "qwen3:0.6b":
        raise ValueError("Select the Qwen3 0.6B scale answer baseline.")
    answers = result["answer_queries"]
    pairs = paired_answer_intervals(answers)
    corrections = Counter(row["lane"] for row in answers if row.get("exact_match") == 1
                          and row.get("judge_raw_correctness") == 0 and row.get("correctness") == 1)
    write_json(output, {**identity(result), "date": datetime.now(UTC).isoformat(),
                        "reference_lane": "hybrid-reranker", "bootstrap_draws": BOOTSTRAP_DRAWS,
                        "paired_answers_vs_hybrid": pairs, "guard_corrections": dict(corrections)})
    if report_path:
        result["paired_answers_vs_hybrid"] = pairs
        for lane, summary in result["answers"].items():
            summary["guard_corrections"] = corrections[lane]
        report_path.write_text(_markdown(result, result_path.stem), encoding="utf-8")
    print(json.dumps([row for row in pairs if row["lane"] == "graph-title-reranker"], indent=2))


def quote(result_path: Path, output: Path) -> None:
    from benchmarking.answers import (
        ANSWER_CHARS,
        ANSWER_SHAPE,
        GEN_TOKENS,
        JUDGE_PASSAGES,
        JUDGE_SHAPE,
        JUDGE_TOKENS,
        PASSAGES,
        answer_prompt_text,
        format_excerpt,
        judge_prompt_text,
    )

    result, dataset, queries, ranks = result_dataset(result_path)
    generation_prompts = []
    judge_prompts = []
    for row in result["answer_queries"]:
        if row["status"] == "excluded":
            continue
        query = queries[row["query_id"]]
        rank = ranks[row["repeat"] % result["configuration"]["retrieval_repeats"], query.id, row["lane"]]
        excerpts = [format_excerpt(i, *dataset.passages[doc])
                    for i, doc in enumerate(rank["ranked_documents"][:PASSAGES], 1)]
        generation_prompts.append(len(answer_prompt_text(query.question, excerpts).encode()))
        if query.answer is not None:
            most_bytes = sorted(excerpts, key=lambda passage: -len(passage.encode()))[:JUDGE_PASSAGES]
            judge_prompts.append(len(judge_prompt_text(
                query.question, query.answer, "x", most_bytes
            ).encode()) - 1 + 4 * ANSWER_CHARS)
    gen_overhead = len(("\nSchema: " + json.dumps(ANSWER_SHAPE)).encode())
    judge_overhead = len(("\nSchema: " + json.dumps(JUDGE_SHAPE)).encode())
    gen_in = sum((item + gen_overhead + 2) // 3 + 30 for item in generation_prompts)
    judge_in = sum((item + judge_overhead + 2) // 3 + 30 for item in judge_prompts)
    gen_out = len(generation_prompts) * GEN_TOKENS
    judge_out = len(judge_prompts) * JUDGE_TOKENS
    data = {
        **identity(result), "date": datetime.now(UTC).isoformat(), "price_checked": PRICE_CHECKED,
        "price_source": PRICE_SOURCE, "paid_requests_sent": 0,
        "generation_requests": len(generation_prompts), "max_judge_requests": len(judge_prompts),
        "generation_estimated_input_tokens": gen_in, "generation_output_token_cap": gen_out,
        "judge_estimated_input_tokens": judge_in, "judge_output_token_cap": judge_out,
        "method": "One standard-tier request per lane and question, without prompt sharing. "
                  "Estimate each request at three UTF-8 bytes per input token plus 30 overhead tokens. "
                  "Use configured output caps. The optional same-model judge estimate covers every "
                  "answerable output with a maximum-length candidate and the largest two available excerpts. "
                  "No retries, caching, batch discounts, or taxes are included.",
        "candidates": [{
            "model": model, "input_usd_per_million": input_price, "output_usd_per_million": output_price,
            "generation_only_usd": (gen_in * input_price + gen_out * output_price) / 1_000_000,
            "generation_and_judge_usd": (
                (gen_in + judge_in) * input_price + (gen_out + judge_out) * output_price
            ) / 1_000_000,
        } for model, (input_price, output_price) in PRICE_PER_MILLION.items()],
    }
    write_json(output, data)
    print(json.dumps({"candidates": data["candidates"]}, indent=2))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="action", required=True)
    export = actions.add_parser("sample")
    export.add_argument("--result", type=Path, required=True)
    export.add_argument("--journal", type=Path, required=True)
    export.add_argument("--out-dir", type=Path, required=True)
    score = actions.add_parser("agreement")
    score.add_argument("--labels", type=Path, required=True)
    score.add_argument("--verdicts", type=Path, required=True)
    score.add_argument("--out", type=Path)
    reference = actions.add_parser("reference-agreement", help=REFERENCE_KIND)
    reference.add_argument("--folder", type=Path, required=True)
    reference.add_argument("--out", type=Path, required=True)
    spotcheck = actions.add_parser("spotcheck-agreement")
    spotcheck.add_argument("--labels", type=Path, required=True)
    spotcheck.add_argument("--folder", type=Path, required=True)
    spotcheck.add_argument("--out", type=Path, required=True)
    paired = actions.add_parser("paired-baseline")
    paired.add_argument("--result", type=Path, required=True)
    paired.add_argument("--out", type=Path, required=True)
    paired.add_argument("--report", type=Path)
    estimate = actions.add_parser("estimate")
    estimate.add_argument("--result", type=Path, required=True)
    estimate.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    try:
        if args.action == "sample":
            sample(args.result, args.journal, args.out_dir)
        elif args.action == "agreement":
            agreement(args.labels, args.verdicts, args.out)
        elif args.action == "reference-agreement":
            reference_agreement(args.folder, args.out)
        elif args.action == "spotcheck-agreement":
            spotcheck_agreement(args.labels, args.folder, args.out)
        elif args.action == "paired-baseline":
            paired_baseline(args.result, args.out, args.report)
        else:
            quote(args.result, args.out)
    except (ValueError, KeyError, OSError, sqlite3.Error) as error:
        parser.exit(2, f"{error}\n")


if __name__ == "__main__":
    main()
