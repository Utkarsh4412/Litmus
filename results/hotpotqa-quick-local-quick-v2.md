# HotpotQA quick benchmark

Source commit `7472b93b5e21f165370cc86aef5173deeea960a8`. Dataset `hotpotqa-v1-distractor-validation@1908d6afbbead072334abe2965f91bd2709910ab`. Seed 1729. UTC date 2026-11-26T06:50:42.861607+00:00.

The common corpus contains 479 paragraphs. The run attempted 12 labelled retrieval questions and 20 answer questions per repeat. It ran 1 retrieval pass(es) and 1 answer repeat(s). The first index build took 70.47 seconds.

## Retrieval

Metrics are document-level at a maximum retrieved depth of 20. MRR is limited to that depth. Score cells report mean, sample standard deviation when repeated, and query-bootstrap 95% intervals in brackets. All labelled retrieval questions are included in the denominator when successfully ranked. Synthetic refusal controls have no relevance labels and are counted as excluded.

| Lane | Recall@5 | Recall@10 | MRR | nDCG@10 | p50 ms | p95 ms | Failed | Excluded |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| dense-only | 0.875 [0.750, 1.000] | 0.917 [0.792, 1.000] | 0.958 [0.875, 1.000] | 0.872 [0.786, 0.948] | 37.864 | 123.239 | 0 | 8 |
| bm25-only | 0.875 [0.750, 1.000] | 0.958 [0.875, 1.000] | 0.875 [0.750, 1.000] | 0.830 [0.751, 0.908] | 5.169 | 7.677 | 0 | 8 |
| hybrid-round-robin | 0.958 [0.875, 1.000] | 0.958 [0.875, 1.000] | 0.958 [0.875, 1.000] | 0.888 [0.815, 0.946] | 44.069 | 62.411 | 0 | 8 |
| hybrid-rrf | 0.875 [0.750, 1.000] | 0.958 [0.875, 1.000] | 0.958 [0.875, 1.000] | 0.898 [0.817, 0.963] | 42.892 | 52.836 | 0 | 8 |
| hybrid-reranker | 0.875 [0.750, 1.000] | 0.958 [0.875, 1.000] | 1.000 [1.000, 1.000] | 0.920 [0.847, 0.976] | 2907.484 | 5430.583 | 0 | 8 |
| graph-title-reranker | 0.875 [0.750, 1.000] | 0.958 [0.875, 1.000] | 1.000 [1.000, 1.000] | 0.920 [0.847, 0.976] | 2864.722 | 6680.880 | 0 | 8 |
| scripted agentic | 0.917 [0.792, 1.000] | 0.958 [0.875, 1.000] | 0.958 [0.875, 1.000] | 0.898 [0.820, 0.963] | 89.559 | 154.617 | 0 | 8 |
| scripted agentic + reranker | 0.875 [0.750, 1.000] | 0.958 [0.875, 1.000] | 1.000 [1.000, 1.000] | 0.920 [0.847, 0.976] | 2827.484 | 6484.195 | 0 | 8 |

![Retrieval metrics and confidence intervals](hotpotqa-quick-local-quick-v2-retrieval.png)

### Paired nDCG@10 differences

- hybrid-rrf minus hybrid-round-robin: 0.010 [-0.024, 0.041] over 12 paired questions.
- hybrid-reranker minus hybrid-rrf: 0.022 [0.000, 0.059] over 12 paired questions.
- graph-title-reranker minus hybrid-reranker: 0.000 [0.000, 0.000] over 12 paired questions.
- scripted agentic + reranker minus scripted agentic: 0.022 [-0.008, 0.061] over 12 paired questions.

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

All compared lanes use the same answer prompt, generator and judge. Each repeat reuses the recorded rankings if retrieval was measured once. Cells give mean and sample standard deviation across repeats. Exact match checks the HotpotQA reference. The judge scores answer correctness on answerable questions and whether cited excerpts support non-refusals. Citation precision checks marked HotpotQA supporting sentences within cited excerpts. It is conditional on emitted citations. Refusal accuracy is measured on the synthetic refusal controls. Hallucination rate is conditional on evaluated non-refusals. An answer given to a synthetic refusal control is counted as unsupported. Local dollar costs represent provider API charges only.

| Lane | Judge correct | Exact match | Citation precision | Refusal accuracy | Hallucination | Gen. tokens | Judge tokens | USD/query | Failed | Excluded | Judge failures |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| hybrid-reranker | 0.167 | 0.083 | 0.400 | 0.125 | 0.867 | 594.000 | 116.900 | 0.000 | 0 | 0 | 0 |
| graph-title-reranker | 0.167 | 0.083 | 0.429 | 0.250 | 0.857 | 593.250 | 116.950 | 0.000 | 0 | 0 | 0 |
| scripted agentic | 0.167 | 0.167 | 0.474 | 0.375 | 0.846 | 560.550 | 119.250 | 0.000 | 0 | 0 | 0 |

![Answer smoke metrics](hotpotqa-quick-local-quick-v2-answers.png)

Generation failures and scoring exclusions are retained in the JSON. Prompt text, references, and generated answers stay in the ignored local checkpoint rather than redistributing benchmark text in the report. The local judge is uncalibrated, uses the generator's model, and sees at most two cited excerpts.

Comparisons describe this fixed distractor-corpus subset and these local models. Bootstrap intervals reflect question sampling within the subset. The dry-run estimate and actual API call ledger use separate fields.
