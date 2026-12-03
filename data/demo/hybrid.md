# Hybrid retrieval in the public Litmus demo

Hybrid retrieval combines dense semantic search with sparse BM25 search. Reciprocal rank fusion combines the two ranked lists using positions in the lists. A cross-encoder then scores each candidate passage together with the question to rerank the candidate passages.
