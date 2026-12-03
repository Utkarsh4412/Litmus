# HotpotQA wide-retrieval benchmark

Source commit `3bea8c94fb52da64d7f68909ff798fe384b7b318`. Dataset `hotpotqa-v1-distractor-validation@1908d6afbbead072334abe2965f91bd2709910ab`. Seed 1729. UTC date 2026-11-27T09:37:08.179592+00:00.

The common corpus contains 9815 paragraphs. The run attempted 1024 labelled retrieval questions and 0 answer questions per repeat. It ran 1 retrieval pass(es) and 0 answer repeat(s). The first index build took 715.43 seconds.

Peak resident memory for the Linux benchmark process was 1373.7 MiB through index construction and 1552.2 MiB by the end of retrieval.

## Retrieval

Metrics are document-level at a maximum retrieved depth of 20. MRR is limited to that depth. Score cells report mean, sample standard deviation when repeated, and query-bootstrap 95% intervals in brackets. All labelled retrieval questions are included in the denominator when successfully ranked. Synthetic refusal controls have no relevance labels and are counted as excluded.

| Lane | Recall@5 | Recall@10 | MRR | nDCG@10 | p50 ms | p95 ms | Scored questions | Failed | Excluded |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| dense-only | 0.767 [0.749, 0.784] | 0.838 [0.822, 0.854] | 0.877 [0.861, 0.893] | 0.772 [0.758, 0.786] | 40.2 [39.5, 40.7] | 55.4 [53.2, 57.9] | 1024 | 0 | 0 |
| bm25-only | 0.741 [0.723, 0.759] | 0.891 [0.878, 0.903] | 0.855 [0.838, 0.872] | 0.771 [0.758, 0.784] | 51.4 [50.0, 52.7] | 96.1 [90.4, 102.0] | 1024 | 0 | 0 |
| hybrid-round-robin | 0.816 [0.800, 0.833] | 0.893 [0.880, 0.906] | 0.886 [0.870, 0.900] | 0.805 [0.792, 0.818] | 102.7 [99.7, 104.6] | 155.4 [150.0, 162.0] | 1024 | 0 | 0 |
| hybrid-rrf | 0.822 [0.807, 0.837] | 0.908 [0.895, 0.920] | 0.893 [0.878, 0.907] | 0.817 [0.805, 0.829] | 103.0 [100.8, 105.4] | 158.4 [152.7, 166.2] | 1024 | 0 | 0 |
| hybrid-reranker | 0.895 [0.882, 0.907] | 0.941 [0.932, 0.952] | 0.958 [0.948, 0.967] | 0.891 [0.881, 0.900] | 1940.4 [1902.4, 1979.9] | 4113.4 [3783.5, 4224.9] | 1024 | 0 | 0 |
| graph-title-reranker | 0.898 [0.886, 0.911] | 0.954 [0.945, 0.963] | 0.958 [0.948, 0.967] | 0.897 [0.888, 0.905] | 1938.5 [1892.2, 1982.3] | 4052.0 [3807.3, 4243.8] | 1024 | 0 | 0 |
| Agentic (rule-based) | 0.796 [0.780, 0.812] | 0.896 [0.883, 0.908] | 0.837 [0.821, 0.854] | 0.781 [0.767, 0.794] | 230.5 [224.3, 235.3] | 361.6 [346.6, 371.0] | 1024 | 0 | 0 |
| Agentic (rule-based) + reranker | 0.894 [0.881, 0.906] | 0.941 [0.931, 0.951] | 0.956 [0.946, 0.965] | 0.890 [0.880, 0.899] | 2077.0 [2026.3, 2122.6] | 4232.3 [4060.2, 4344.9] | 1024 | 0 | 0 |

![Retrieval metrics and confidence intervals](hotpotqa-wide-retrieval-local-wide-1024-retrieval.png)

### Paired nDCG@10 differences

- hybrid-rrf minus hybrid-round-robin: 0.012 [0.004, 0.019] over 1024 paired questions.
- hybrid-reranker minus hybrid-rrf: 0.074 [0.065, 0.083] over 1024 paired questions.
- graph-title-reranker minus hybrid-reranker: 0.006 [0.004, 0.008] over 1024 paired questions.
- scripted agentic + reranker minus scripted agentic: 0.109 [0.099, 0.119] over 1024 paired questions.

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
