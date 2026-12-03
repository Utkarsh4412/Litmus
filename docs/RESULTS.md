# Reproduce the Litmus benchmark

The benchmark compares retrieval and answer quality on a fixed HotpotQA v1 distractor-validation corpus. The published provenance includes the source commit, dataset revision, corpus hash, model IDs and revisions, seed and configuration. The [README](../README.md#methodology-and-limitations) describes the scope of the results.

## Environment and dataset

Use Python 3.11 and install CPU PyTorch before the benchmark dependencies. The first run downloads the pinned public dataset and model weights. The checkpoint and public-download caches live inside the checkout under `.benchmark-cache`.

```text
python -m pip install --index-url https://download.pytorch.org/whl/cpu torch
python -m pip install -e "backend[dev]" -r tools/benchmark-requirements.txt
make dataset SUBSET=wide
```

For PowerShell without Make, use `python -m tools.benchmarking.dataset --subset wide`. The sampler sorts source IDs within each question type, samples 512 bridge and 512 comparison questions without replacement at seed 1729, and pools their passages by normalized title. All lanes use those same 9,815 paragraphs. The dataset snapshot and checksum are pinned in the sampler. [Dataset and sampling code](../tools/benchmarking/dataset.py) · [Published provenance](../results/hotpotqa-wide-retrieval-local-wide-1024.json)

## Retrieval and the paired gate

```text
python tools/benchmark.py --provider local --retrieval-only --wide --run-id ci-wide
make benchmark-regression CANDIDATE=results/hotpotqa-wide-retrieval-local-ci-wide.json
```

Without Make, invoke the same gate directly.

```text
python tools/benchmark_regression.py --candidate results/hotpotqa-wide-retrieval-local-ci-wide.json --ndcg-drop 0.02 --recall-drop 0.02 --out results/hotpotqa-wide-regression.json
```

Retrieval uses document-level relevance derived from HotpotQA supporting facts. Recall@5 and Recall@10 count relevant documents found relative to all relevant documents for the question. MRR measures the reciprocal first relevant rank, with a maximum search depth of 20. nDCG@10 discounts lower positions and normalizes against the ideal ranking. Each lane takes a seeded question-bootstrap 95% CI over scores or latency quantiles. [Retrieval methodology and results](../results/hotpotqa-wide-retrieval-local-wide-1024.md)

The gate pairs candidate and baseline rows by question ID within each lane. It requires all eight lanes and identical question IDs, dataset hash, seed and retrieval model revisions. It rejects failures or exclusions rather than silently changing the denominator. With 2,000 paired bootstrap draws, a metric fails when the interval’s upper bound is below the negative allowed drop. The default tolerance is 0.02 absolute for each metric. `NDCG_DROP` and `RECALL_DROP` override it through Make. Exit `1` means a regression and `2` means invalid or incomparable input.

```text
python ops/replay_wide_regression.py
```

The demonstration swaps the reranked hybrid lane for the same run’s measured hybrid RRF observations. The CLI exits `1` with two failed checks. Restoring the measured reranked observations exits `0`. This is an offline replay of the recorded reranker ablation. The [CI job](../.github/workflows/retrieval-regression.yml) builds a fresh candidate from the retrieval code. [Fail evidence](../results/hotpotqa-wide-regression-reranker-disabled.json) · [Restored evidence](../results/hotpotqa-wide-regression-restored.json)

## Answers

The scale corpus is separate from the wide retrieval corpus. The answers compare the same ordered top-four contexts on 320 answerable questions. The full local small-model baseline uses Qwen3 0.6B, and GPT-OSS 120B replaces its generation on four matched lanes. Identical contexts for a question can share a physical request. The secondary GPT-OSS 20B judge checks a stratified sample and sees at most two cited excerpts. The primary EM and F1 scores use HotpotQA token normalization. Citation precision projects each cited excerpt onto its source sentences and matches the supporting facts. The paired generator comparison uses questions scored successfully on both sides.

These commands build the scale data and reproduce the free local answer baseline. The local Ollama service must have `qwen3:0.6b` available on loopback.

```text
make dataset SUBSET=scale
python tools/benchmark.py --provider local --retrieval-only --scale --run-id scale-320
python tools/benchmark.py --provider local --scale --reuse-retrieval results/hotpotqa-scale-retrieval-local-scale-320.json --run-id local-reproduction
```

The completed hosted artifacts can be inspected directly. With the original SQLite checkpoints, frozen baseline and local quota ledger available, run the audit below. It makes no hosted calls. The report describes the uncertainty methods and eligible denominators per metric.

```text
python ops/audit_groq_v4.py
```

[Verified answer table](../results/hotpotqa-groq-free-v4-quality.md) · [Answer rows and paired scores](../results/hotpotqa-groq-free-v4.json)

## Judge agreement

An LLM drafted the 50 reference labels against HotpotQA gold answers and refusal criteria. The project author reviewed them and kept all 50 unchanged. This audit evaluated the earlier local Qwen3 0.6B judge. The answer table used GPT-OSS 20B on Groq. Accuracy and Cohen’s κ were **72.4% and −0.064** for raw answerable verdicts (29 rows), **79.4% and 0.480** for guarded answerable verdicts (34 rows), **100% and 1.000** for refusal controls (16 rows), and **86.0% and 0.699** overall (50 rows). The overall score includes 16 rule-decided refusals, so the answerable rows provide the meaningful judge comparison. [Agreement report](../results/hotpotqa-edited-csv-judge-agreement.json)

## UI captures

Build the frontend and replay the recorded local demo through the browser. The leaderboard response comes from the same Python reader used by the API. On Windows the capture uses installed Edge. Other platforms use Playwright Chromium.

```text
npm --prefix frontend ci
npm --prefix frontend run build
node ops/capture_release_ui.mjs
```

[Recorded demo responses](../results/litmus-local-demo-capture.json)
