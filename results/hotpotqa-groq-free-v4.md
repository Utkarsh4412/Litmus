# HotpotQA Groq four-lane comparison

[Verified eight-lane answer table with 95% confidence intervals](hotpotqa-groq-free-v4-quality.md)

The controlled Groq comparison uses a single hosted repeat with GPT-OSS 120B generation and GPT-OSS 20B sampled judging. The Qwen3 0.6B baseline supplies the four other full lanes.

EM, F1 and citation precision use deterministic reference scoring. The mixed-model table reports point estimates. Paired comparisons use only the four Groq generation lanes.

| Lane | Generator | EM | F1 | Citation precision | Refusal accuracy | Paired EM / F1 vs. reranked hybrid, CI excludes zero | Failed or excluded |
| --- | --- | ---: | ---: | ---: | ---: | --- | ---: |
| dense-only | openai/gpt-oss-120b | 0.481 | 0.572 | 0.345 | 1.000 | EM -0.066 [-0.109, -0.022], yes, n=320<br>F1 -0.079 [-0.123, -0.036], yes, n=320 | 0 |
| bm25-only | qwen3:0.6b | 0.167 | 0.251 | 0.240 | 0.125 | — | 3 |
| hybrid-round-robin | qwen3:0.6b | 0.196 | 0.261 | 0.227 | 0.125 | — | 4 |
| hybrid-rrf | qwen3:0.6b | 0.186 | 0.251 | 0.226 | 0.250 | — | 2 |
| hybrid-reranker | openai/gpt-oss-120b | 0.547 | 0.651 | 0.376 | 1.000 | Reference | 0 |
| graph-title-reranker | openai/gpt-oss-120b | 0.550 | 0.656 | 0.379 | 1.000 | EM 0.003 [0.000, 0.009], no, n=320<br>F1 0.005 [0.000, 0.014], no, n=320 | 0 |
| Agentic (rule-based) | qwen3:0.6b | 0.185 | 0.249 | 0.225 | 0.125 | — | 1 |
| Agentic (rule-based) + reranker | openai/gpt-oss-120b | 0.547 | 0.651 | 0.376 | 1.000 | EM 0.000 [0.000, 0.000], no, n=320<br>F1 0.000 [0.000, 0.000], no, n=320 | 0 |

## Groq, limited subset

The earlier full-lane run covers 128 extra lane answers on 32 questions. Those rows are included as a separately labeled subset in the JSON. They retain the original Groq model and reference scores.

## Sampled judge

Raw verdicts are available for 161 sampled rows. The judge has 3 recorded failures, including 3 schema rejections. The exact-match guard skipped 913 rows before dispatch. Empty outputs were also ineligible. Each sampled prompt carries at most two cited excerpts.

## Same-lane paired differences versus the Qwen3 0.6B small-model baseline

- scripted agentic + reranker. exact_match 0.344 [0.284, 0.404], yes, n=317
- scripted agentic + reranker. token_f1 0.375 [0.317, 0.432], yes, n=317
- dense-only. exact_match 0.318 [0.258, 0.377], yes, n=318
- dense-only. token_f1 0.357 [0.296, 0.416], yes, n=318
- graph-title-reranker. exact_match 0.341 [0.284, 0.401], yes, n=317
- graph-title-reranker. token_f1 0.373 [0.316, 0.430], yes, n=317
- hybrid-reranker. exact_match 0.341 [0.284, 0.401], yes, n=317
- hybrid-reranker. token_f1 0.372 [0.315, 0.429], yes, n=317

![Deterministic answer metrics](hotpotqa-groq-free-v4-answers.png)
