# HotpotQA Qwen3 0.6B small-model answer baseline

Source commit `ed1877524eb38dbc5865318c8776270bd97ef58c`. Dataset `hotpotqa-v1-distractor-validation@1908d6afbbead072334abe2965f91bd2709910ab`. Seed 1729. UTC date 2026-11-26T16:43:11.950194+00:00.

The common corpus contains 3126 paragraphs. The run attempted 320 labelled retrieval questions and 328 answer questions per repeat. It ran 1 retrieval pass(es) and 1 answer repeat(s). The first index build took 228.21 seconds.

## Retrieval

Metrics are document-level at a maximum retrieved depth of 20. MRR is limited to that depth. Score cells report mean, sample standard deviation when repeated, and query-bootstrap 95% intervals in brackets. All labelled retrieval questions are included in the denominator when successfully ranked. Synthetic refusal controls have no relevance labels and are counted as excluded.

| Lane | Recall@5 | Recall@10 | MRR | nDCG@10 | p50 ms | p95 ms | Scored questions | Failed | Excluded |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| dense-only | 0.812 [0.784, 0.842] | 0.897 [0.873, 0.920] | 0.904 [0.877, 0.929] | 0.813 [0.790, 0.835] | 19.4 [19.0, 19.9] | 30.4 [27.0, 32.3] | 320 | 0 | 8 |
| bm25-only | 0.769 [0.738, 0.800] | 0.922 [0.902, 0.942] | 0.857 [0.827, 0.886] | 0.791 [0.768, 0.814] | 9.8 [9.6, 10.0] | 17.5 [15.3, 18.7] | 320 | 0 | 8 |
| hybrid-round-robin | 0.833 [0.808, 0.859] | 0.911 [0.889, 0.933] | 0.907 [0.882, 0.931] | 0.825 [0.804, 0.846] | 32.3 [31.4, 33.2] | 49.9 [47.3, 52.4] | 320 | 0 | 8 |
| hybrid-rrf | 0.852 [0.827, 0.877] | 0.931 [0.912, 0.952] | 0.910 [0.885, 0.933] | 0.843 [0.822, 0.865] | 32.8 [31.6, 33.2] | 48.8 [46.2, 52.2] | 320 | 0 | 8 |
| hybrid-reranker | 0.897 [0.875, 0.920] | 0.961 [0.947, 0.975] | 0.955 [0.937, 0.972] | 0.896 [0.880, 0.913] | 1230.5 [1187.9, 1288.4] | 2182.6 [2001.1, 2385.4] | 320 | 0 | 8 |
| graph-title-reranker | 0.900 [0.878, 0.922] | 0.969 [0.956, 0.981] | 0.955 [0.937, 0.972] | 0.900 [0.884, 0.916] | 1222.9 [1187.3, 1292.0] | 2233.1 [2038.5, 2324.8] | 320 | 0 | 8 |
| scripted agentic | 0.841 [0.816, 0.867] | 0.927 [0.906, 0.947] | 0.865 [0.837, 0.891] | 0.815 [0.792, 0.839] | 69.5 [67.7, 71.5] | 117.6 [106.7, 125.0] | 320 | 0 | 8 |
| scripted agentic + reranker | 0.895 [0.873, 0.919] | 0.959 [0.945, 0.973] | 0.955 [0.937, 0.972] | 0.895 [0.880, 0.912] | 1294.8 [1246.5, 1356.8] | 2223.9 [2080.7, 2290.9] | 320 | 0 | 8 |

![Retrieval metrics and confidence intervals](hotpotqa-scale-answers-local-p3-local-retrieval.png)

### Paired nDCG@10 differences

- hybrid-rrf minus hybrid-round-robin: 0.018 [0.005, 0.032] over 320 paired questions.
- hybrid-reranker minus hybrid-rrf: 0.053 [0.035, 0.070] over 320 paired questions.
- graph-title-reranker minus hybrid-reranker: 0.004 [0.001, 0.008] over 320 paired questions.
- scripted agentic + reranker minus scripted agentic: 0.080 [0.061, 0.100] over 320 paired questions.

### Stage disclosure

- dense-only. Dense similarity search.
- bm25-only. Scoped BM25.
- hybrid-round-robin. Dense and BM25 with rank interleaving.
- hybrid-rrf. Dense and BM25 with RRF.
- hybrid-reranker. Dense, BM25, RRF and cross-encoder.
- graph-title-reranker. Hybrid RRF, title-link expansion, RRF merge and cross-encoder.
- scripted agentic. Hybrid RRF, one result-informed follow-up search and RRF merge.
- scripted agentic + reranker. Scripted agentic retrieval followed by the same cross-encoder.

The title-link graph and scripted agentic follow-up are model-free retrieval variants. Litmus's interactive Graph and Agentic strategies use an LLM for entity extraction and tool selection, respectively. The two scripted agentic rows isolate the rerank stage.

## Answers

HotpotQA exact match and token F1 are the primary answer correctness metrics. Fact precision and recall compare all complete sentences visible in the cited excerpts with gold supporting facts. Invalid handles count as false positives. Refusal accuracy uses the eight synthetic controls. `Judge policy` recognizes exact matches independently of citation support. `Raw judge` covers responses with a parsed model verdict. Primary answer scores use successfully parsed generations. Generation latency covers the Ollama request and excludes retrieval and judging. Generation tokens include input and output.

Scale runs share a single greedy model response and its timing when lanes supplied the same ordered excerpts for a question. Each lane is scored against the same gold labels. The physical call ledger counts each request once.

Each paired cell compares this lane with reranked hybrid on jointly scored answerable questions. It shows the delta, 95% bootstrap interval, whether that interval excludes zero, and pair count. An interval containing zero leaves the ordering inconclusive.

| Lane | Exact match | Token F1 | Paired 95% CI excludes zero? | Fact precision | Fact recall | Refusal accuracy | Gen. tokens | Gen. p50 ms | Gen. p95 ms | Judge policy | Raw judge | Guard corrections | Failed | Excluded | Judge failures |
| --- | ---: | ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| dense-only | 0.167 | 0.218 | EM -0.044 [-0.082, -0.009], yes, n=317<br>F1 -0.064 [-0.104, -0.027], yes, n=317 | 0.204 | 0.331 | 0.250 | 542.086 | 849.466 | 2296.087 | 0.568 | 0.927 | 2 | 2 | 0 | 1 |
| bm25-only | 0.167 | 0.251 | EM -0.044 [-0.082, -0.009], yes, n=316<br>F1 -0.032 [-0.071, 0.004], no, n=316 | 0.240 | 0.378 | 0.125 | 525.892 | 853.336 | 2198.403 | 0.617 | 0.883 | 6 | 3 | 0 | 1 |
| hybrid-round-robin | 0.196 | 0.261 | EM -0.016 [-0.051, 0.019], no, n=315<br>F1 -0.022 [-0.060, 0.016], no, n=315 | 0.227 | 0.390 | 0.125 | 534.994 | 864.054 | 2236.916 | 0.587 | 0.882 | 6 | 4 | 0 | 1 |
| hybrid-rrf | 0.186 | 0.251 | EM -0.025 [-0.063, 0.009], no, n=317<br>F1 -0.032 [-0.070, 0.002], no, n=317 | 0.226 | 0.396 | 0.250 | 537.285 | 843.991 | 2348.385 | 0.612 | 0.913 | 5 | 2 | 0 | 1 |
| hybrid-reranker | 0.211 | 0.283 | Reference | 0.243 | 0.425 | 0.125 | 550.797 | 859.287 | 2219.190 | 0.615 | 0.901 | 3 | 3 | 0 | 0 |
| graph-title-reranker | 0.215 | 0.287 | EM 0.003 [0.000, 0.009], no, n=317<br>F1 0.004 [0.000, 0.012], no, n=317 | 0.245 | 0.428 | 0.125 | 550.825 | 859.287 | 2239.154 | 0.618 | 0.902 | 3 | 3 | 0 | 0 |
| scripted agentic | 0.185 | 0.249 | EM -0.025 [-0.063, 0.009], no, n=317<br>F1 -0.032 [-0.074, 0.006], no, n=317 | 0.225 | 0.385 | 0.125 | 539.294 | 866.537 | 2277.931 | 0.625 | 0.925 | 2 | 1 | 0 | 2 |
| scripted agentic + reranker | 0.208 | 0.280 | EM -0.003 [-0.009, 0.000], no, n=317<br>F1 -0.003 [-0.009, 0.000], no, n=317 | 0.243 | 0.425 | 0.125 | 550.382 | 859.572 | 2219.190 | 0.618 | 0.906 | 3 | 3 | 0 | 0 |

![Deterministic answer metrics](hotpotqa-scale-answers-local-p3-local-answers.png)

Generation failures and scoring exclusions are retained in the JSON. The ignored local checkpoint holds references and generated answers. The judge sees at most two cited excerpts.
Generator `qwen3:0.6b`. Judge `qwen3:0.6b`.

Comparisons describe this fixed distractor-corpus subset and these local models. Bootstrap intervals reflect question sampling within the subset. The dry-run estimate and actual API call ledger use separate fields.
