# HotpotQA full-retrieval benchmark

Source commit `a8424ed050440107aac5cb4ef557da40035deb3f`. Dataset `hotpotqa-v1-distractor-validation@1908d6afbbead072334abe2965f91bd2709910ab`. Seed 1729. UTC date 2026-11-26T07:00:08.496518+00:00.

The common corpus contains 479 paragraphs. The run attempted 48 labelled retrieval questions and 0 answer questions per repeat. It ran 1 retrieval pass(es) and 0 answer repeat(s). The first index build took 54.67 seconds.

## Retrieval

Metrics are document-level at a maximum retrieved depth of 20. MRR is limited to that depth. Score cells report mean, sample standard deviation when repeated, and query-bootstrap 95% intervals in brackets. All labelled retrieval questions are included in the denominator when successfully ranked. Synthetic refusal controls have no relevance labels and are counted as excluded.

| Lane | Recall@5 | Recall@10 | MRR | nDCG@10 | p50 ms | p95 ms | Failed | Excluded |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| dense-only | 0.885 [0.823, 0.938] | 0.948 [0.906, 0.990] | 0.936 [0.875, 0.986] | 0.869 [0.818, 0.915] | 32.970 | 86.366 | 0 | 0 |
| bm25-only | 0.844 [0.760, 0.917] | 0.979 [0.948, 1.000] | 0.853 [0.772, 0.921] | 0.828 [0.775, 0.875] | 4.258 | 6.869 | 0 | 0 |
| hybrid-round-robin | 0.938 [0.885, 0.979] | 0.990 [0.969, 1.000] | 0.944 [0.892, 0.990] | 0.891 [0.857, 0.921] | 37.042 | 54.625 | 0 | 0 |
| hybrid-rrf | 0.875 [0.802, 0.938] | 0.990 [0.969, 1.000] | 0.927 [0.861, 0.979] | 0.880 [0.837, 0.918] | 35.665 | 59.556 | 0 | 0 |
| hybrid-reranker | 0.948 [0.906, 0.990] | 0.990 [0.969, 1.000] | 0.962 [0.913, 1.000] | 0.923 [0.887, 0.953] | 2416.154 | 4508.733 | 0 | 0 |
| graph-title-reranker | 0.948 [0.906, 0.990] | 0.990 [0.969, 1.000] | 0.962 [0.913, 1.000] | 0.923 [0.887, 0.953] | 2445.074 | 4505.577 | 0 | 0 |
| scripted agentic | 0.865 [0.792, 0.927] | 0.979 [0.948, 1.000] | 0.884 [0.811, 0.948] | 0.851 [0.802, 0.896] | 78.475 | 108.592 | 0 | 0 |
| scripted agentic + reranker | 0.948 [0.906, 0.990] | 0.990 [0.969, 1.000] | 0.962 [0.913, 1.000] | 0.923 [0.887, 0.953] | 2403.988 | 4474.132 | 0 | 0 |

![Retrieval metrics and confidence intervals](hotpotqa-full-retrieval-local-retrieval-d-retrieval.png)

### Paired nDCG@10 differences

- hybrid-rrf minus hybrid-round-robin: -0.011 [-0.037, 0.012] over 48 paired questions.
- hybrid-reranker minus hybrid-rrf: 0.043 [0.017, 0.072] over 48 paired questions.
- graph-title-reranker minus hybrid-reranker: 0.000 [0.000, 0.000] over 48 paired questions.
- scripted agentic + reranker minus scripted agentic: 0.072 [0.038, 0.109] over 48 paired questions.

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
