# Litmus interview notes

## Resume

- Built a RAG evaluation workbench that compared eight retrieval configurations over 1,024 HotpotQA questions and 9,815 passages, with paired confidence intervals for ranking quality. [Retrieval results](../results/hotpotqa-wide-retrieval-local-wide-1024.json)
- Quantified a cross-encoder trade-off on the shared corpus. Hybrid nDCG@10 rose from 0.817 to 0.891 while median retrieval latency moved from 103 ms to 1.94 s. [Retrieval report](../results/hotpotqa-wide-retrieval-local-wide-1024.md)

**One-line version.** Built Litmus to benchmark eight RAG retrieval configurations across 1,024 HotpotQA questions and measured ranking and latency trade-offs with paired confidence intervals. [Retrieval results](../results/hotpotqa-wide-retrieval-local-wide-1024.json)

## Five questions to practice

1. **How did you make the retrieval comparisons fair?** Each lane received the same seeded cohort, corpus and retrieval depth. The gate matches rows by question ID and lane and rejects incomplete or mismatched input. I report both a dense and a BM25 baseline so each hybrid stage has a measurable comparator. [Retrieval methodology](RESULTS.md#retrieval-and-the-paired-gate)
2. **When would you choose the simplest lane?** Hybrid RRF had a 103 ms median with 0.817 nDCG@10. Adding the cross-encoder increased median latency to 1.94 s and improved nDCG@10 by 0.074, with a paired 95% CI of 0.065–0.083. The right choice depends on the latency budget and the value of ranking supporting evidence higher. [Retrieval results](../results/hotpotqa-wide-retrieval-local-wide-1024.json)
3. **Did Graph or Agentic improve answers?** Graph added about 0.006 nDCG@10 over reranked hybrid, but its paired answer F1 interval included zero. Reranked Agentic and reranked hybrid produced identical answers on all 320 questions. The shared top-four contexts explain much of that overlap. [Answer results](../results/hotpotqa-groq-free-v4-quality.json) · [Retrieval results](../results/hotpotqa-wide-retrieval-local-wide-1024.json)
4. **How did you distinguish retrieval improvement from a stronger generator?** For the generator comparison I kept the lane, question and ordered context fixed. GPT-OSS 120B improved paired token F1 by 37.2 percentage points over Qwen3 0.6B on reranked hybrid. The comparison changed the generator. [Paired answer comparisons](../results/hotpotqa-groq-free-v4-quality.md#paired-comparisons)
5. **How did you prove the regression gate catches a real loss?** I replayed the measured hybrid RRF rows in place of the reranked hybrid rows. The paired nDCG@10 delta was −0.0740 and Recall@10 was −0.0337. Both exceeded the allowed drop and the CLI exited `1`. Restoring the original rows exited `0`. [Failure evidence](../results/hotpotqa-wide-regression-reranker-disabled.json) · [Restoration evidence](../results/hotpotqa-wide-regression-restored.json)
