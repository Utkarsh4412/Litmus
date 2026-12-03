# HotpotQA scale-retrieval benchmark

Source commit `e4cf31e6c53f264c48d128c906c59660928de25c`. Dataset `hotpotqa-v1-distractor-validation@1908d6afbbead072334abe2965f91bd2709910ab`. Seed 1729. UTC date 2026-11-26T15:24:00.001027+00:00.

The common corpus contains 3126 paragraphs. The run attempted 320 labelled retrieval questions and 0 answer questions per repeat. It ran 1 retrieval pass(es) and 0 answer repeat(s). The first index build took 123.25 seconds.

## Retrieval

Metrics are document-level at a maximum retrieved depth of 20. MRR is limited to that depth. Score cells report mean, sample standard deviation when repeated, and query-bootstrap 95% intervals in brackets. All labelled retrieval questions are included in the denominator when successfully ranked. Synthetic refusal controls have no relevance labels and are counted as excluded.

| Lane | Recall@5 | Recall@10 | MRR | nDCG@10 | p50 ms | p95 ms | Scored questions | Failed | Excluded |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| dense-only | 0.812 [0.784, 0.842] | 0.897 [0.873, 0.920] | 0.904 [0.877, 0.929] | 0.813 [0.790, 0.835] | 19.4 [19.0, 19.9] | 30.4 [27.0, 32.3] | 320 | 0 | 0 |
| bm25-only | 0.769 [0.738, 0.800] | 0.922 [0.902, 0.942] | 0.857 [0.827, 0.886] | 0.791 [0.768, 0.814] | 9.8 [9.6, 10.0] | 17.5 [15.3, 18.7] | 320 | 0 | 0 |
| hybrid-round-robin | 0.833 [0.808, 0.859] | 0.911 [0.889, 0.933] | 0.907 [0.882, 0.931] | 0.825 [0.804, 0.846] | 32.3 [31.4, 33.2] | 49.9 [47.3, 52.4] | 320 | 0 | 0 |
| hybrid-rrf | 0.852 [0.827, 0.877] | 0.931 [0.912, 0.952] | 0.910 [0.885, 0.933] | 0.843 [0.822, 0.865] | 32.8 [31.6, 33.2] | 48.8 [46.2, 52.2] | 320 | 0 | 0 |
| hybrid-reranker | 0.897 [0.875, 0.920] | 0.961 [0.947, 0.975] | 0.955 [0.937, 0.972] | 0.896 [0.880, 0.913] | 1230.5 [1187.9, 1288.4] | 2182.6 [2001.1, 2385.4] | 320 | 0 | 0 |
| graph-title-reranker | 0.900 [0.878, 0.922] | 0.969 [0.956, 0.981] | 0.955 [0.937, 0.972] | 0.900 [0.884, 0.916] | 1222.9 [1187.3, 1292.0] | 2233.1 [2038.5, 2324.8] | 320 | 0 | 0 |
| scripted agentic | 0.841 [0.816, 0.867] | 0.927 [0.906, 0.947] | 0.865 [0.837, 0.891] | 0.815 [0.792, 0.839] | 69.5 [67.7, 71.5] | 117.6 [106.7, 125.0] | 320 | 0 | 0 |
| scripted agentic + reranker | 0.895 [0.873, 0.919] | 0.959 [0.945, 0.973] | 0.955 [0.937, 0.972] | 0.895 [0.880, 0.912] | 1294.8 [1246.5, 1356.8] | 2223.9 [2080.7, 2290.9] | 320 | 0 | 0 |

![Retrieval metrics and confidence intervals](hotpotqa-scale-retrieval-local-scale-320-retrieval.png)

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

This run measured retrieval only. No answer generator or judge was called.
