# Litmus

Litmus is a RAG evaluation workbench for deciding whether extra retrieval stages justify their latency. It compares Classic hybrid retrieval, Graph RAG and Agentic RAG through one FastAPI contract, with the same corpus and questions. The React UI supports ingestion, asking with citations, side-by-side comparison and published benchmark results.

![Litmus demo showing Ask, Compare, and benchmark results](docs/images/demo.gif)

## Quickstart

Start Docker Desktop with its Linux engine. In PowerShell at the root of a fresh clone, run:

```powershell
Copy-Item .env.example .env
.\tools\demo.ps1
```

The command generates missing local Postgres and admin credentials in the ignored `.env`, starts the Docker services, pulls the Ollama model, ingests the [bundled public demo corpus](data/demo), and builds its knowledge graph. The first run downloads container images and model files. The demo uses a separate Compose project and local Qdrant collection.

Open <http://127.0.0.1:5173>. Ask **How does BM25 rank passages?**, inspect the citation, then try the same question in Compare. Add `-Verify` to the PowerShell command to exercise Ask and Compare over HTTP and print the observed diagnostics. API documentation is at <http://127.0.0.1:8011/docs>.

After startup, seed the bundled sample again or stop the demo with:

```powershell
$demo = @('compose', '--env-file', '.env', '-p', 'litmus-demo', '-f', 'infra/docker-compose.yml', '-f', 'infra/docker-compose.demo.yml')
docker @demo exec -T backend python /tools/seed_demo.py --graph
docker @demo stop
```

## Architecture

```mermaid
flowchart LR
    UI[React workbench] --> API[FastAPI]
    API --> Ingest[Parse and chunk documents]
    Ingest --> Q[(Qdrant)]
    API --> Router[Unified strategy interface]
    Router --> Classic[Classic hybrid]
    Router --> Graph[Graph]
    Router --> Agentic[Agentic]
    Q --> Router
    BM25[BM25 index] --> Router
    GraphStore[(Graph data)] --> Graph
    Classic --> Generator[Generator]
    Graph --> Generator
    Agentic --> Generator
    Generator --> Grounding[Citation and refusal checks]
    Grounding --> API
    Benchmark[Benchmark runner] --> Results[Versioned results JSON]
    Results --> API
```

## UI captures

Ask and Compare replay the recorded public local demo. The leaderboard displays the verified HotpotQA results. [Capture data](results/litmus-local-demo-capture.json)

![Ask view with an answer and a BM25 source citation](docs/images/ask.jpg)
![Compare view with three strategy results](docs/images/compare.jpg)
![Evaluation leaderboard showing eight measured retrieval lanes](docs/images/leaderboard.jpg)

## Models and configuration

- `GENERATOR_PROVIDER=local` is the development default in `.env.example`. It uses `OLLAMA_MODEL` (default `qwen3:1.7b`). The demo supplies `OLLAMA_HOST` internally. For a separately managed Ollama instance, set `OLLAMA_HOST` to its URL. Use a model with tool calling for Agentic.
- `GENERATOR_PROVIDER=anthropic` uses `ANTHROPIC_API_KEY`, `GENERATOR_MODEL`, `GRAPH_EXTRACTION_MODEL` and `AGENTIC_MODEL`. `GENERATOR_PROVIDER=openai` uses `OPENAI_API_KEY`, `OPENAI_GENERATOR_MODEL` and optional `OPENAI_BASE_URL` for Classic. Graph and Agentic use Anthropic in that configuration.
- `JUDGE_MODEL` selects the Anthropic judge. Judged evaluation requires `ANTHROPIC_API_KEY`. `--no-judge` skips the judge and still generates answers.
- Standard Compose uses `EMBEDDING_MODEL` (default `intfloat/multilingual-e5-small`) and `RERANKER_MODEL` (default `cross-encoder/mmarco-mMiniLMv2-L12-H384-v1`). The English demo uses `DEMO_EMBEDDING_MODEL=sentence-transformers/all-MiniLM-L6-v2` and `DEMO_RERANKER_MODEL=cross-encoder/ms-marco-MiniLM-L6-v2`. Hugging Face weights are cached in ignored `.hf_cache`. Keep the same embedding model for an existing Qdrant collection.
- `POSTGRES_PASSWORD`, `ADMIN_KEY` and `QDRANT_API_KEY` are separate from model credentials. The local demo generates the first two when missing. The default Qdrant service uses no API key. See [the template](.env.example) for the full settings list.

## Strategies

- **Classic** combines dense Qdrant retrieval and sparse BM25 with reciprocal rank fusion, then reranks candidate passages before generating. [Retrieval](backend/src/litmus/retrieval/retrieve.py) · [Classic](backend/src/litmus/strategies/classic.py)
- **Graph** extracts entities, adds graph-linked passages to hybrid candidates, and reranks the joint list. Building the graph is a separate extraction step. [Graph](backend/src/litmus/strategies/graph.py)
- **Agentic** uses a bounded loop of search, fetch and finish tools. The search tool uses fused retrieval with reranking disabled. [Agentic](backend/src/litmus/strategies/agentic.py)

[Grounding](backend/src/litmus/generation/grounding.py) checks that cited handles exist in the provided context and records invalid handles and refusals. Citation validity and claim support are separate checks. The versioned [judge](backend/src/litmus/evaluation/judge.py) scores supported evaluation dimensions.

## Results

### Retrieval on wide HotpotQA

All eight lanes scored the same **1,024 questions** over **9,815 paragraphs**. Brackets show 95% CIs. [Raw retrieval rows](results/hotpotqa-wide-retrieval-local-wide-1024.json)

| Lane | Recall@5 | Recall@10 | MRR | nDCG@10 | p50 (ms) | p95 (ms) | Questions |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Dense only | 0.767 [0.749, 0.784] | 0.838 [0.822, 0.854] | 0.877 [0.861, 0.893] | 0.772 [0.758, 0.786] | 40.2 [39.5, 40.7] | 55.4 [53.2, 57.9] | 1,024 |
| BM25 only | 0.741 [0.723, 0.759] | 0.891 [0.878, 0.903] | 0.855 [0.838, 0.872] | 0.771 [0.758, 0.784] | 51.4 [50.0, 52.7] | 96.1 [90.4, 102.0] | 1,024 |
| Hybrid round robin | 0.816 [0.800, 0.833] | 0.893 [0.880, 0.906] | 0.886 [0.870, 0.900] | 0.805 [0.792, 0.818] | 102.7 [99.7, 104.6] | 155.4 [150.0, 162.0] | 1,024 |
| Hybrid RRF | 0.822 [0.807, 0.837] | 0.908 [0.895, 0.920] | 0.893 [0.878, 0.907] | 0.817 [0.805, 0.829] | 103.0 [100.8, 105.4] | 158.4 [152.7, 166.2] | 1,024 |
| Hybrid + reranker | 0.895 [0.882, 0.907] | 0.941 [0.932, 0.952] | 0.958 [0.948, 0.967] | 0.891 [0.881, 0.900] | 1940.4 [1902.4, 1979.9] | 4113.4 [3783.5, 4224.9] | 1,024 |
| Graph + reranker | 0.898 [0.886, 0.911] | 0.954 [0.945, 0.963] | 0.958 [0.948, 0.967] | 0.897 [0.888, 0.905] | 1938.5 [1892.2, 1982.3] | 4052.0 [3807.3, 4243.8] | 1,024 |
| Agentic (rule-based) | 0.796 [0.780, 0.812] | 0.896 [0.883, 0.908] | 0.837 [0.821, 0.854] | 0.781 [0.767, 0.794] | 230.5 [224.3, 235.3] | 361.6 [346.6, 371.0] | 1,024 |
| Agentic (rule-based) + reranker | 0.894 [0.881, 0.906] | 0.941 [0.931, 0.951] | 0.956 [0.946, 0.965] | 0.890 [0.880, 0.899] | 2077.0 [2026.3, 2122.6] | 4232.3 [4060.2, 4344.9] | 1,024 |

![Wide HotpotQA retrieval nDCG@10 and Recall@10 with 95% confidence intervals](docs/images/retrieval-quality.png)

### Answer quality

Scores are percentages, with 95% CIs in brackets. Generation tokens include prompt and completion tokens. [Full report and paired comparisons](results/hotpotqa-groq-free-v4-quality.md) · [Verification JSON](results/hotpotqa-groq-free-v4-quality.json)

| Lane | Generator | EM | Token F1 | Citation precision | Refusal accuracy | Hallucination proxy (n) | Tokens | Answer / judge failures |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Dense only | GPT-OSS 120B | 48.1 [42.8, 53.8] | 57.2 [52.1, 62.6] | 34.5 [31.0, 38.2] | 100.0 [67.6, 100.0] | 12.5 [2.2, 47.1] (8) | 683.1 [671.8, 694.6] | 0 / 0 |
| BM25 only | Qwen3 0.6B small-model baseline | 16.7 [12.9, 20.8] | 25.1 [21.0, 29.3] | 24.0 [20.9, 26.9] | 12.5 [2.2, 47.1] | 30.0 [10.8, 60.3] (10) | 525.9 [514.1, 537.6] | 3 / 0 |
| Hybrid round robin | Qwen3 0.6B small-model baseline | 19.6 [15.2, 24.1] | 26.1 [21.6, 30.7] | 22.7 [19.9, 25.7] | 12.5 [2.2, 47.1] | 20.0 [5.7, 51.0] (10) | 535.0 [522.5, 547.0] | 4 / 0 |
| Hybrid RRF | Qwen3 0.6B small-model baseline | 18.6 [14.5, 22.6] | 25.1 [20.7, 29.3] | 22.6 [19.8, 25.5] | 25.0 [7.1, 59.1] | 75.0 [40.9, 92.9] (8) | 537.3 [525.3, 549.2] | 2 / 1 |
| Hybrid + reranker | GPT-OSS 120B | 54.7 [49.4, 60.0] | 65.1 [60.3, 70.0] | 37.6 [34.4, 41.0] | 100.0 [67.6, 100.0] | 0.0 [0.0, 35.4] (7) | 689.2 [678.4, 700.7] | 0 / 0 |
| Graph + reranker | GPT-OSS 120B | 55.0 [49.7, 60.6] | 65.6 [60.9, 70.6] | 37.9 [34.7, 41.3] | 100.0 [67.6, 100.0] | 12.5 [2.2, 47.1] (8) | 689.2 [678.2, 700.8] | 0 / 0 |
| Agentic (rule-based) | Qwen3 0.6B small-model baseline | 18.5 [14.4, 22.6] | 24.9 [20.7, 29.3] | 22.5 [19.6, 25.6] | 12.5 [2.2, 47.1] | 66.7 [35.4, 87.9] (9) | 539.3 [528.0, 550.7] | 1 / 2 |
| Agentic (rule-based) + reranker | GPT-OSS 120B | 54.7 [49.4, 60.0] | 65.1 [60.3, 70.0] | 37.6 [34.4, 41.0] | 100.0 [67.6, 100.0] | 28.6 [8.2, 64.1] (7) | 688.9 [678.0, 700.5] | 0 / 0 |

### Findings

- **Dense and BM25** were fast at 40.2 ms and 51.4 ms median. Dense had the lower Recall@10 point estimate (0.838 versus 0.891), while BM25 had the lower MRR (0.855 versus 0.877).
- **Hybrid RRF** reached 0.817 nDCG@10. The cross-encoder lifted it to 0.891, and median latency rose from 103 to 1,940 ms, about **19×**.
- **Graph** added **+0.006 nDCG@10** over reranked hybrid (paired 95% CI +0.0037 to +0.0083). Its answer F1 interval versus the same hosted comparator included zero.
- **Agentic** without reranking had a lower nDCG@10 point estimate than hybrid RRF (0.781 versus 0.817). With reranking it gave identical answers to reranked hybrid on all **320** answerable questions, with median retrieval latency of 2.08 s versus 1.94 s.
- **Generator comparison.** With the retrieval lane and ordered contexts held fixed, GPT-OSS 120B raised reranked hybrid F1 by **37.2 percentage points** over Qwen3 0.6B (paired 95% CI 31.5 to 42.9, 317 questions).

### Methodology and limitations

The benchmark uses a pinned HotpotQA distractor subset. The refusal controls are constructed unanswerable questions. The benchmark agent follows fixed rules. Latency came from one local run. The hosted models ran in one repeat. The hallucination proxy covers only the successfully judged, non-refusing answerable responses in the selected sample. GPT-OSS 20B returned schema failures on 3 of 164 judge attempts. [Exact commands, confidence intervals and regression rules](docs/RESULTS.md)

An LLM drafted the 50 reference labels against HotpotQA gold answers and refusal criteria. The project author reviewed them and kept all 50 unchanged. This audit evaluated the earlier local Qwen3 0.6B judge. The answer table used GPT-OSS 20B on Groq. Accuracy and Cohen’s κ were **72.4% and −0.064** for raw answerable verdicts (29 rows), **79.4% and 0.480** for guarded answerable verdicts (34 rows), **100% and 1.000** for refusal controls (16 rows), and **86.0% and 0.699** overall (50 rows). The overall score includes 16 rule-decided refusals, so the answerable rows provide the meaningful judge comparison. [Agreement report](results/hotpotqa-edited-csv-judge-agreement.json)

### Three-strategy results (historical, not reproduced)

These figures were reported for commit `2175ce8`, with an older dense-only retrieval pipeline, English models, word-window chunks and no citation validation. They describe different datasets, retrieval settings and scoring methods.

| Metric | Classic | Graph | Agentic |
|---|---|---|---|
| Retrieval recall / MRR | 0.765 / 0.554 | 0.765 / 0.554 | 0.544 / 0.356 |
| Faithfulness | 0.507 | 0.519 | 0.249 |
| Answer relevance | 0.862 | 0.854 | 0.521 |
| Tokens (total) | 389,251 | 397,431 | 727,101 |
| Refusals | 0 | 0 | 6 |

## Development checks

See [reproduction commands](docs/RESULTS.md) for the paired regression gate and [interview notes](docs/INTERVIEW.md) for evidence-backed resume bullets and practice answers.

The [CI workflow](.github/workflows/ci.yml) runs backend lint, type checks, package verification, dataset validation and pytest with a 90% line coverage floor. It also runs frontend lint, type checks, Vitest, build and dependency audit, validates the Compose configurations, and builds the application images.

To validate the bundled datasets without making a model call, run `python tools/run_eval.py --dry-run --all-datasets` with the backend dependencies installed, or run `docker @demo exec -T backend python /tools/run_eval.py --dry-run --all-datasets` in the demo stack.

## License

[MIT](LICENSE). The models and third-party dependencies have their own licenses.
