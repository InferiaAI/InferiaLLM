import { useState, type ReactNode } from "react";
import { useQueries } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { Select } from "@/components/ui/select";
import type {
  InsightsDeploymentFilterOption as Deployment, InsightsQueryParams, InsightsSummaryResponse as Report,
} from "@/services/insightsService";
import { failureBreakdown, formatNumber, measure, meetsTarget, share } from "./measurements";
import { summaryOptions } from "./reportQueries";

type Props = {
  scope: string;
  policyVersion: number | null;
  initialDeployment: string;
  deployments: Deployment[];
  period: Pick<InsightsQueryParams, "start_time" | "end_time" | "deployment_type">;
  loading: boolean;
  available: boolean;
  refresh?: () => void;
};

export function DeploymentComparison({ scope, policyVersion, initialDeployment, deployments, period, loading, available, refresh }: Props) {
  const [baseline, setBaseline] = useState(initialDeployment);
  const [candidate, setCandidate] = useState("");
  const first = deployments.find(d => d.id === baseline);
  const alternatives = first ? deployments.filter(d => d.id !== first.id && d.model_type === first.model_type) : [];
  const second = alternatives.find(d => d.id === candidate);
  const pair = first && second ? [first, second] : [];
  // Use the same cache entries as Usage, with all responses included. A model
  // alias or a successful-only filter from a deep link could hide failures.
  const reports = useQueries({
    queries: pair.map(d => summaryOptions(scope, { ...period, deployment_id: d.id, status: "all" }, policyVersion)),
  });
  const busy = loading || reports.some(report => report.isFetching);
  const failed = reports.filter(report => report.isError);
  const options = (items: Deployment[]) => items.map(d =>
    <option key={d.id} value={d.id}>{d.model_name} ({d.id.slice(0, 8)})</option>);
  return <>
    <div className="min-w-0 space-y-1">
      <label htmlFor="baseline" className="text-xs font-medium text-muted-foreground">Baseline</label>
      <Select id="baseline" value={first?.id ?? ""} disabled={!available} onChange={event => {
        setBaseline(event.target.value);
        setCandidate("");
      }}>
        <option value="">Choose a deployment</option>
        {options(deployments)}
      </Select>
    </div>
    <div className="min-w-0 space-y-1">
      <label htmlFor="candidate" className="text-xs font-medium text-muted-foreground">Candidate</label>
      <Select id="candidate" value={second?.id ?? ""} disabled={!alternatives.length}
        onChange={event => setCandidate(event.target.value)}>
        <option value="">Choose another deployment</option>
        {options(alternatives)}
      </Select>
    </div>
    {period.start_time && <section aria-label="Deployment comparison" className="col-span-full min-w-0 space-y-4 text-sm">
      <div className="flex flex-wrap items-center justify-between gap-2 text-xs text-muted-foreground">
        <span>All recorded traffic · {new Date(period.start_time).toLocaleString()} – {new Date(period.end_time).toLocaleString()}</span>
        {refresh && <button type="button" className="underline" disabled={busy} onClick={refresh}>Refresh window</button>}
      </div>
      {busy ? <p role="status">Loading comparison…</p> : !available ? null
        : failed.length ? <p role="alert">Comparison unavailable.{" "}
          <button type="button" className="underline" onClick={() => failed.forEach(report => void report.refetch())}>Retry comparison</button>
        </p>
        : !first || !second ? <p>{deployments.length < 2 || (first && !alternatives.length)
          ? "You need two deployments for the same task. Select another task or add a deployment."
          : "Compare two deployments for the same task before moving traffic."}</p>
        : reports[0]?.data && reports[1]?.data && <Evidence deployments={pair} reports={[reports[0].data, reports[1].data]} />}
    </section>}
  </>;
}

function Result({ good, count, goal }: { good: number; count: number; goal?: number }) {
  if (!count) return "—";
  return <>
    {share(good, count)}
    <small className="block text-xs text-muted-foreground">{formatNumber(good)} of {formatNumber(count)}</small>
    {goal != null && <strong className="block font-medium">{meetsTarget(good, count, goal) ? "Met" : "Below target"} · {goal}%</strong>}
  </>;
}

function Evidence({ deployments, reports }: { deployments: Deployment[]; reports: Report[] }) {
  const task = deployments[0].model_type ?? "inference";
  const streaming = task === "inference" && reports.some(report => report.totals.streaming_requests || report.ttft_ms?.samples);
  function row(name: string, value: (report: Report) => ReactNode) {
    return <tr>
      <th scope="row" className="py-3 pr-2 text-left font-medium">{name}</th>
      {reports.map((report, i) => <td key={deployments[i].id} className="py-3 pl-2">{value(report)}</td>)}
    </tr>;
  }
  return <>
    <table aria-label="Recorded performance" className="w-full table-fixed text-right text-xs tabular-nums [overflow-wrap:anywhere] sm:text-sm">
      <thead className="border-b">
        <tr>
          <th scope="col" className="pb-3 text-left font-medium">Measurement</th>
          {deployments.map((deployment, i) => <th key={deployment.id} scope="col" className="pb-3 pl-2 align-top font-medium">
            <span className="block text-xs text-muted-foreground">{i === 0 ? "Baseline" : "Candidate"}</span>
            <Link className="underline underline-offset-2" to={"/dashboard/deployments/" + encodeURIComponent(deployment.id)}>{deployment.model_name}</Link>
            <span className="block font-mono text-xs text-muted-foreground">{deployment.id.slice(0, 8)}</span>
          </th>)}
        </tr>
      </thead>
      <tbody className="divide-y align-top">
        {row("Requests", ({ totals, throughput }) => <>
          {formatNumber(totals.requests)}
          <small className="block text-xs text-muted-foreground">{measure(throughput.requests_per_minute, "per min")}</small>
        </>)}
        {row("Successful requests", ({ totals, targets }) =>
          <Result good={totals.successful_requests} count={totals.requests} goal={targets?.success_pct} />)}
        {row("Failed requests", ({ totals }) => totals.requests ? <>
          {formatNumber(totals.failed_requests)}
          <small className="block text-xs text-muted-foreground">{failureBreakdown(totals.failed_requests, totals.rate_limited_requests, totals.server_errors)}</small>
        </> : "—")}
        {row("Average duration", ({ latency_ms }) => latency_ms.samples ? measure(latency_ms.avg, "ms") : "—")}
        {streaming && <>
          {row("First token · p95", ({ ttft_ms, totals }) => ttft_ms?.samples ? <>
            {measure(ttft_ms.p95, "ms")}
            <small className="block text-xs text-muted-foreground">{formatNumber(ttft_ms.samples)}{totals.streaming_requests != null && " of " + formatNumber(totals.streaming_requests)} streams</small>
          </> : "—")}
          {row("First token on time", ({ targets, ttft_ms }) => targets && ttft_ms?.samples ? <>
            <Result good={targets.on_time_streams} count={ttft_ms.samples} goal={targets.first_token_pct} />
            <small className="block text-xs text-muted-foreground">Within {formatNumber(targets.first_token_ms)} ms</small>
          </> : "—")}
          {row("Average output speed", ({ throughput }) => throughput.decode_samples ? <>
            {measure(throughput.avg_decode_tokens_per_second, "tokens/s")}
            <small className="block text-xs text-muted-foreground">{formatNumber(throughput.decode_samples)} measured</small>
          </> : "—")}
          {row("Time per output token · p95", ({ throughput }) => throughput.decode_samples ? measure(throughput.p95_tpot_ms, "ms") : "—")}
        </>}
      </tbody>
    </table>
    <div className="space-y-1 border-t pt-4 text-sm">
      <h2 className="font-semibold">Before moving traffic</h2>
      <p>{guidance(reports, streaming)}</p>
      {task === "video_generation" && <p>These times cover gateway requests. Queued jobs may finish later.</p>}
      {streaming && <p className="text-xs text-muted-foreground">Only successful streams with measurements count. Output speed excludes the first token wait. About 95% of measured streams fall at or below each p95 time.</p>}
    </div>
  </>;
}

function guidance(reports: Report[], streaming: boolean) {
  if (reports.some(r => !r.totals.requests)) return "Missing traffic. Send test requests to both deployments or widen the time range.";
  const candidate = reports[1];
  const { targets, totals, ttft_ms } = candidate;
  if (targets && !meetsTarget(totals.successful_requests, totals.requests, targets.success_pct))
    return "The candidate missed its success target. Review failed requests before moving traffic.";
  if (streaming && targets && ttft_ms?.samples && !meetsTarget(targets.on_time_streams, ttft_ms.samples, targets.first_token_pct))
    return "The candidate missed its first token target. Check queueing and available capacity before moving traffic.";
  if (streaming && reports.some(r => !r.ttft_ms?.samples || !r.throughput.decode_samples || r.throughput.avg_decode_tokens_per_second == null))
    return "Stream measurements are missing. Test both deployments with streaming responses of at least two tokens.";
  if (reports.some(r => !r.targets)) return "Service targets are unavailable. Verify the required success rate and response times separately.";
  // Relate sample size to this site's own tolerance for misses.
  if (reports.some(r => r.targets && r.targets.success_pct < 100 &&
    !meetsTarget(r.totals.requests - 1, r.totals.requests, r.targets.success_pct)))
    return "Too little traffic to judge reliability. A single failure would miss the success target in at least one sample. Test with more requests.";
  return "Retest both deployments with the same requests and load. Check output quality and keep the baseline available for rollback.";
}
