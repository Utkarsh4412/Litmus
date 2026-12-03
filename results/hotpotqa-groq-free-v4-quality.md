# HotpotQA answer quality with 95% confidence intervals

Run commit `9ceed04b4d14181ef48de59bc5e88a472805eec4`. Dataset `hotpotqa-v1-distractor-validation@1908d6afbbead072334abe2965f91bd2709910ab`. Seed 1729. Completed `2026-11-27T13:43:46.831803+00:00` UTC. [Raw observations](hotpotqa-groq-free-v4.json) · [Verification JSON](hotpotqa-groq-free-v4-quality.json)

Rates are percentages. Brackets show 95% confidence intervals. The fixed cohort contains 320 answerable questions and eight refusal controls for each lane. EM, token F1 and citation precision use the HotpotQA reference answers and supporting facts. Token means include prompt and completion tokens per scored generation row and include the recorded usage of shared responses in each relevant lane.

| Lane | Generator | EM | Token F1 | Citation precision | Refusal accuracy | Hallucination proxy (n) | Generation tokens | Answer failures / 328 (rate 95% CI, %) | Judge failures |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Dense only | GPT-OSS 120B | 48.1 [42.8, 53.8] | 57.2 [52.1, 62.6] | 34.5 [31.0, 38.2] | 100.0 [67.6, 100.0] | 12.5 [2.2, 47.1] (n=8) | 683.1 [671.8, 694.6] | 0 [0.0, 1.2] | 0 |
| BM25 only | Qwen3 0.6B small-model baseline | 16.7 [12.9, 20.8] | 25.1 [21.0, 29.3] | 24.0 [20.9, 26.9] | 12.5 [2.2, 47.1] | 30.0 [10.8, 60.3] (n=10) | 525.9 [514.1, 537.6] | 3 [0.3, 2.7] | 0 |
| Hybrid round robin | Qwen3 0.6B small-model baseline | 19.6 [15.2, 24.1] | 26.1 [21.6, 30.7] | 22.7 [19.9, 25.7] | 12.5 [2.2, 47.1] | 20.0 [5.7, 51.0] (n=10) | 535.0 [522.5, 547.0] | 4 [0.5, 3.1] | 0 |
| Hybrid RRF | Qwen3 0.6B small-model baseline | 18.6 [14.5, 22.6] | 25.1 [20.7, 29.3] | 22.6 [19.8, 25.5] | 25.0 [7.1, 59.1] | 75.0 [40.9, 92.9] (n=8) | 537.3 [525.3, 549.2] | 2 [0.2, 2.2] | 1 |
| Hybrid + reranker | GPT-OSS 120B | 54.7 [49.4, 60.0] | 65.1 [60.3, 70.0] | 37.6 [34.4, 41.0] | 100.0 [67.6, 100.0] | 0.0 [0.0, 35.4] (n=7) | 689.2 [678.4, 700.7] | 0 [0.0, 1.2] | 0 |
| Graph + reranker | GPT-OSS 120B | 55.0 [49.7, 60.6] | 65.6 [60.9, 70.6] | 37.9 [34.7, 41.3] | 100.0 [67.6, 100.0] | 12.5 [2.2, 47.1] (n=8) | 689.2 [678.2, 700.8] | 0 [0.0, 1.2] | 0 |
| Agentic (rule-based) | Qwen3 0.6B small-model baseline | 18.5 [14.4, 22.6] | 24.9 [20.7, 29.3] | 22.5 [19.6, 25.6] | 12.5 [2.2, 47.1] | 66.7 [35.4, 87.9] (n=9) | 539.3 [528.0, 550.7] | 1 [0.1, 1.7] | 2 |
| Agentic (rule-based) + reranker | GPT-OSS 120B | 54.7 [49.4, 60.0] | 65.1 [60.3, 70.0] | 37.6 [34.4, 41.0] | 100.0 [67.6, 100.0] | 28.6 [8.2, 64.1] (n=7) | 688.9 [678.0, 700.5] | 0 [0.0, 1.2] | 0 |

The hallucination proxy is the share of successfully judged, non-refusing answerable answers that lacked a valid citation or whose cited excerpts the judge marked unsupported. The stratified judge sample excludes exact matches and empty outputs, so this rate describes only the displayed sample. EM, F1, citation precision and token intervals use a seeded 2,000-draw question bootstrap. Refusal, failure and sampled hallucination-proxy intervals use Wilson score intervals. The small refusal cohort gives wide intervals. Successful answers contribute to metric denominators. Failure intervals use all attempted lane rows. The checkpoint contains 0 excluded answer rows.

## Paired comparisons

Deltas are in percentage points with paired question-bootstrap 95% intervals. Positive deltas favor the named lane or hosted generator. An interval touching zero leaves the direction inconclusive.

| Hosted lane | EM vs hosted hybrid + reranker | F1 vs hosted hybrid + reranker | EM vs same-lane Qwen | F1 vs same-lane Qwen |
| --- | ---: | ---: | ---: | ---: |
| Dense only | -6.6 [-10.9, -2.2] (n=320) | -7.9 [-12.3, -3.6] (n=320) | +31.8 [+25.8, +37.7] (n=318) | +35.7 [+29.6, +41.6] (n=318) |
| Hybrid + reranker | Reference | Reference | +34.1 [+28.4, +40.1] (n=317) | +37.2 [+31.5, +42.9] (n=317) |
| Graph + reranker | +0.3 [+0.0, +0.9] (n=320) | +0.5 [+0.0, +1.4] (n=320) | +34.1 [+28.4, +40.1] (n=317) | +37.3 [+31.6, +43.0] (n=317) |
| Agentic (rule-based) + reranker | +0.0 [+0.0, +0.0] (n=320) | +0.0 [+0.0, +0.0] (n=320) | +34.4 [+28.4, +40.4] (n=317) | +37.5 [+31.7, +43.2] (n=317) |

Graph shared the same ordered excerpts as reranked hybrid on 316 of 320 answerable questions. Reranked scripted agentic returned the same answer as reranked hybrid on all 320 answerable questions.

## Judge coverage and limits

GPT-OSS 20B returned 161 raw verdicts across 164 sampled rows. There were 3 HTTP 400 schema failures. The deterministic exact-match guard screened out 913 rows before sample selection. Raw verdicts and skipped exact matches are recorded separately in the raw results.

Hosted GPT-OSS 120B generation and GPT-OSS 20B secondary judging used one repeat. The comparison uses Qwen3 0.6B as the small-model baseline. Intervals capture question sampling within this cohort. [Methodology and limitations](../README.md#methodology-and-limitations)
