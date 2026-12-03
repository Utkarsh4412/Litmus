# Reproduce the HotpotQA benchmark

The runner uses HotpotQA v1's distractor validation split. It has original reference answers and sentence-level supporting facts. The runner selects bridge and comparison questions at seed 1729, takes the union of their supplied paragraphs, and uses that corpus for every lane. This keeps the index local while retaining multiple relevant passages per question. The mirror revision and Parquet SHA-256 are pinned. Downloaded source text and checkpoints stay in `.benchmark-cache`. The source corpus is CC BY-SA 4.0. [HotpotQA and license](https://github.com/hotpotqa/hotpot) · [Pinned dataset](https://huggingface.co/datasets/hotpotqa/hotpot_qa/tree/1908d6afbbead072334abe2965f91bd2709910ab/distractor)

With the benchmark dependencies installed, `make dataset` builds the original subset, `make dataset SUBSET=scale` builds the answer comparison subset, and `make dataset SUBSET=wide` builds the wide retrieval subset. On Windows without Make, run `.\.venv\Scripts\python.exe -m tools.benchmarking.dataset --subset wide` or pass `original` or `scale` for the earlier subsets. The command downloads and verifies the pinned source if needed and writes the generated corpus, IDs, relevance labels and provenance under the repository's ignored `.benchmark-cache` directory. On the benchmark workstation this resolves to D:.

The [sampler](../../tools/benchmarking/dataset.py) sorts each question type by source ID, samples without replacement with one seeded RNG and alternates the two type lists. The original subset selects 24 bridge and 24 comparison questions. The scale subset selects 160 of each and the wide subset selects 512 of each. These are independently sampled experiments. Titles are normalized to derive one document ID per Wikipedia paragraph. For repeated titles the runner keeps distinct source sentences. Labelled questions, reference answers, supporting facts and paragraphs come from the Parquet snapshot. The eight refusal controls are deterministic templates and are excluded from retrieval quality scoring.

The [Litmus golden fixtures](../../data/golden/) are a separate project regression collection with 178 rows across five versions or domains, including French and French business. The app evaluation and legacy retrieval runners can use them. The HotpotQA sampler and runner do not read those files. [Evaluation loader](../../backend/src/litmus/evaluation/metrics.py) · [Archived golden runs](../../data/benchmarks/README.md)

Install the backend's dev dependencies and the benchmark add-ons. Start a local Ollama service on loopback with cloud processing disabled, and pull the benchmark model.

```powershell
python -m pip install -r tools/benchmark-requirements.txt
docker run -d --name litmus-benchmark-ollama -p 127.0.0.1:11434:11434 --env OLLAMA_NO_CLOUD=1 --env OLLAMA_NUM_PARALLEL=1 ollama/ollama:0.40.18
docker exec litmus-benchmark-ollama ollama pull qwen3:0.6b
```

Use an already running loopback Ollama instance instead when it has the same local model. The first benchmark uses public downloads for the pinned dataset and retrieval weights. The index is in-process Qdrant.

```text
make benchmark-quick
make benchmark
```

The Windows Make targets run the Linux Docker benchmark. On Windows without GNU Make, use those same recipes from the repository root:

```powershell
.\tools\benchmark.ps1 -Quick
.\tools\benchmark.ps1
```

The quick run exercises 20 questions in one repeat. The original full retrieval track scores all 48 labelled questions on the common corpus. The original answer track uses 12 labelled questions and eight synthetic refusal controls. Those controls ask for invented accession codes whose markers were checked against the corpus. The original full command takes one pass through deterministic retrieval and reuses the ranks across three independently seeded answer repeats. The Python runner accepts `--retrieval-repeats` for timing comparisons.

For the full labelled retrieval track by itself, run this from the repository root with the benchmark dependencies and retrieval weights available:

```text
python tools/benchmark.py --retrieval-only --run-id retrieval-d
python tools/benchmark.py --retrieval-only --scale --run-id scale-320
python tools/benchmark.py --retrieval-only --wide --run-id wide-1024
```

This mode scores every labelled question, sets a zero spend cap, and starts no generator or judge. It publishes the retrieval JSON, report, and chart. On the Windows workstation, the measured run reused the installed Linux backend image in a container with networking disabled. The source, pinned weights, package cache, SQLite working file, and outputs were bind-mounted from D:.

An interrupted run resumes when rerun at the same source checkout with the same arguments. A durable SQLite transaction saves each strategy's query result. On Windows the Docker runner stores the journals in the Linux volume `litmus-benchmark-checkpoints` so SQLite locking works across container restarts. The PowerShell wrapper takes `-RunId` and the Python runner takes `--run-id` for a separate ledger. The runner preserves terminal query failures and logs failed or interrupted network attempts separately. Transport failures and selected HTTP errors, including Ollama HTTP 500, retry up to two times with exponential backoff.

The JSON summaries, Markdown, and PNG charts appear under `results`. Retrieval uses document-level relevance and a common depth of 20. The report uses 2,000 seeded question-level bootstrap draws for score and latency intervals. For repeated runs each draw resamples the same questions across the complete repeats and averages the corresponding repeat statistics. Latency intervals describe this run's warm timing distribution and do not capture variation across machines or sessions. The report also includes paired nDCG differences. The Graph row traverses title mentions, and the scripted Agentic rows run a result-informed follow-up search. These model-free variants keep the retrieval track free of generation. The Agentic pair shows the effect of reranking on the same scripted policy.

The answer track passes the top four retrieved excerpts to the same generator. Primary correctness is case- and article-normalized exact match and multiset token F1 using the [official HotpotQA scorer rules](https://github.com/hotpotqa/hotpot/blob/master/hotpot_evaluate_v1.py). Citation precision and recall use the complete source sentences exposed by cited passage handles as predicted facts. Invalid handles add a false positive. Missing evidence receives zero fact recall. The model emits passage handles, so this projection includes non-gold sentences in those passages. Refusal accuracy covers the eight synthetic controls. The JSON preserves failures, exclusions and secondary judge verdicts with their denominators.

## What changed at 320 questions

The larger run independently sampled 320 questions and pooled 3,126 paragraphs, including 2,488 that were distractors for every sampled question. This is a closed-corpus retrieval experiment within the distractor-validation split. The in-memory index built in 123.25 seconds. [All eight lanes](../../results/hotpotqa-scale-retrieval-local-scale-320.md)

In the original run, Graph followed title links for 32 of 48 questions. In 31 of those 32, the links went to candidates that hybrid had already retrieved. The only new candidate finished at rank 14 after cross-encoding. Graph and reranked hybrid therefore had identical top 10s on all 48. On the larger subset, Graph added new candidates on 60 of 320 questions, put one in the top 10 on eight questions, and changed 19 top-10 lists. Its paired nDCG@10 gain was 0.004 [0.001, 0.008] on this subset. RRF led round robin on the larger sample by 0.018 [0.005, 0.032], while the original run had the reverse point ordering and an interval spanning zero. Scripted Agentic with the same reranker gained 0.080 [0.061, 0.100] over its unreranked variant. [Per-query Graph evidence](../../results/hotpotqa-graph-diagnosis.json) · [Paired intervals](../../results/hotpotqa-scale-retrieval-local-scale-320.md)

Review of ten saved smoke responses found missing supporting passages, incorrect comparisons despite both supporting passages, acceptable aliases rejected by the judge, and a reference sentence that answered a person-identification question indirectly. Across the saved judged responses the original judge also rejected four exact reference matches. The local review in `.benchmark-cache/quick-v2-answer-diagnosis.md` shows the questions, generator excerpts, answers and recorded verdicts. [Case IDs and scorer disagreements](../../results/hotpotqa-quick-v2-answer-audit.json)

## Scale answer track and blind review

Run the 320 answerable questions and eight synthetic refusal controls across all eight lanes with an isolated, loopback-only Qwen3 server. The scale profile defaults to one greedy pass and scores a shared response when lanes supply identical ordered context for the same question. Reusing the verified Phase 2 rankings avoids measuring the labelled retrieval twice. The ledger includes physical generation and judge calls, while each lane retains its observed output, token use and generation latency.

```powershell
python tools/benchmark.py --scale --reuse-retrieval results/hotpotqa-scale-retrieval-local-scale-320.json --run-id p3-local --answer-concurrency 2 --spend-cap 0
```

Use the recorded source commit and the same arguments to resume an existing checkpoint. Use a new `--run-id` to measure from a different commit.

The v2 judge prompt explicitly separates correctness from citation support. On the four historical exact matches, the v1 prompt reproduced all rejections and the v2 prompt accepted every answer on the same model. The parser accepted genuine booleans in both versions. Removing the excerpts changed three old verdicts, evidence that the old prompt let retrieval support influence correctness. The exact-match guard now protects the secondary judge-policy verdict independently of the model's raw boolean. A model-size effect was not measured. [Offline replay evidence](../../results/hotpotqa-phase3-judge-replay.json)

The Qwen3 0.6B small-model baseline reports paired 95% confidence intervals for EM and F1 against reranked hybrid. Each effect uses questions scored by both lanes. The seeded bootstrap intervals describe individual comparisons. An interval that includes zero leaves the comparison inconclusive. [Paired differences](../../results/hotpotqa-qwen-small-baseline-paired.json)

The reviewed reference-label audit and the completed hosted comparison are documented in the [results methodology](../RESULTS.md).
