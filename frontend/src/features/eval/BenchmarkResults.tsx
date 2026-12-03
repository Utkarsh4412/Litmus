import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import LoadingSpinner from "../../design-system/LoadingSpinner";
import { get, getBlob, errorMessage } from "../../lib/api/client";
import { useI18n } from "../../lib/i18n";

interface BenchmarkRow {
  strategy: string;
  ndcg_at_10: number | null;
  recall_at_5: number | null;
  recall_at_10: number | null;
  mrr: number | null;
  p50_latency_ms: number | null;
  p95_latency_ms: number | null;
  answer_correctness: number | null;
  answer_exact_match: number | null;
  answer_token_f1: number | null;
  judge_correctness: number | null;
  citation_precision: number | null;
  citation_recall: number | null;
  refusal_accuracy: number | null;
  hallucination_rate: number | null;
  tokens_per_query: number | null;
  cost_usd_per_query: number | null;
}

interface Benchmark {
  git_commit: string;
  dataset_version: string;
  seed: number;
  models: Record<string, string>;
  rows: BenchmarkRow[];
}

interface BenchmarkResponse {
  results: { file: string; benchmark: Benchmark; artifacts: string[] }[];
  invalid_files: number;
}

function BenchmarkArtifacts({ artifacts }: { artifacts: string[] }) {
  const { t } = useI18n();
  const [error, setError] = useState<string | null>(null);

  async function download(artifact: string) {
    setError(null);
    try {
      const blob = await getBlob(`/eval/benchmark-results/artifacts/${encodeURIComponent(artifact)}`);
      const url = URL.createObjectURL(blob);
      const link = document.createElement("a");
      link.href = url;
      link.download = artifact;
      link.click();
      window.setTimeout(() => URL.revokeObjectURL(url), 0);
    } catch (failure) {
      setError(errorMessage(failure));
    }
  }

  return <>
    <ul className="flex flex-wrap gap-3 mt-3">
      {artifacts.map((artifact) => <li key={artifact}>
        <button type="button" className="underline" onClick={() => void download(artifact)}>
          {artifact}
        </button>
      </li>)}
    </ul>
    {error && <p role="alert" className="visual-note">{t("eval.benchmarkError", { error })}</p>}
  </>;
}

export default function BenchmarkResults() {
  const { t } = useI18n();
  const query = useQuery({
    queryKey: ["published-benchmarks"],
    queryFn: () => get<BenchmarkResponse>("/eval/benchmark-results"),
  });

  if (query.isPending) return <LoadingSpinner />;
  if (query.isError) {
    return <div className="card !p-5" role="alert">
      <p>{t("eval.benchmarkError", { error: errorMessage(query.error) })}</p>
      <button type="button" className="btn-ghost mt-2" onClick={() => void query.refetch()}>
        {t("common.retry")}
      </button>
    </div>;
  }

  const format = (value: number | null) =>
    value == null ? t("visual.unreported") : new Intl.NumberFormat(undefined, {
      maximumSignificantDigits: 6,
    }).format(value);

  const metrics: readonly (readonly [Exclude<keyof BenchmarkRow, "strategy">, string])[] = [
    ["ndcg_at_10", "nDCG@10"],
    ["recall_at_5", "Recall@5"],
    ["recall_at_10", "Recall@10"],
    ["mrr", "MRR"],
    ["p50_latency_ms", t("eval.benchmarkLatency")],
    ["p95_latency_ms", t("eval.benchmarkP95")],
    ["answer_exact_match", t("eval.benchmarkExactMatch")],
    ["answer_token_f1", t("eval.benchmarkTokenF1")],
    ["citation_precision", t("eval.benchmarkCitationPrecision")],
    ["citation_recall", t("eval.benchmarkCitationRecall")],
    ["refusal_accuracy", t("eval.benchmarkRefusalAccuracy")],
    ["judge_correctness", t("eval.benchmarkJudgePolicy")],
    ["answer_correctness", t("eval.benchmarkCorrectness")],
    ["hallucination_rate", t("eval.benchmarkHallucination")],
    ["tokens_per_query", t("eval.benchmarkTokens")],
    ["cost_usd_per_query", t("eval.benchmarkCost")],
  ];

  return <div className="flex flex-col gap-4">
    {query.data.invalid_files > 0 && <p role="status" className="visual-note">
      {t("eval.benchmarkInvalid", { count: query.data.invalid_files })}
    </p>}
    {query.data.results.length === 0 && <p className="card !p-5">{t("eval.benchmarkEmpty")}</p>}
    {query.data.results.map(({ file, benchmark, artifacts }) => {
      const columns = metrics.filter(([key]) => benchmark.rows.some((row) => row[key] != null));
      return <section className="card !p-5" key={file}>
      <h2 className="text-lg font-semibold">{benchmark.dataset_version}</h2>
      <p className="visual-note mt-1">
        {t("eval.benchmarkSource", { file, commit: benchmark.git_commit.slice(0, 12), seed: benchmark.seed })}
      </p>
      <p className="visual-note">{Object.values(benchmark.models).join(" · ")}</p>
      <div className="visual-scroll mt-3" role="region" aria-label={benchmark.dataset_version} tabIndex={0} data-scroll>
        <table>
          <caption className="sr-only">{t("eval.benchmarkCaption")}</caption>
          <thead><tr>
            <th scope="col">{t("eval.strategy")}</th>
            {columns.map(([key, label]) => <th key={key} scope="col">{label}</th>)}
          </tr></thead>
          <tbody>{benchmark.rows.map((row, index) => <tr key={`${row.strategy}-${index}`}>
            <th scope="row">{row.strategy === "agentic-scripted" ? t("eval.benchmarkScriptedAgentic") :
              row.strategy === "agentic-scripted-reranker" ? t("eval.benchmarkScriptedAgenticReranker") : row.strategy}</th>
            {columns.map(([key]) => <td key={key}>{format(row[key])}</td>)}
          </tr>)}</tbody>
        </table>
      </div>
      <BenchmarkArtifacts artifacts={artifacts} />
    </section>;
    })}
  </div>;
}
