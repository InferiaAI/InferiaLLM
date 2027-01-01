import { failureBreakdown, share } from "./measurements";
import { useState } from "react";
import { InfoHint } from "@/components/ui/info-hint";
import { Select } from "@/components/ui/select";
import { cn } from "@/lib/utils";
import type { PerformanceReport } from "@/services/insightsService";

const number = new Intl.NumberFormat("en-US");
const decimal = new Intl.NumberFormat("en-US", { maximumFractionDigits: 2 });
const compact = new Intl.NumberFormat("en-US", { notation: "compact", maximumFractionDigits: 1 });
const clock = new Intl.DateTimeFormat(undefined, { hour: "2-digit", minute: "2-digit", hourCycle: "h23" });

const preciseClock = new Intl.DateTimeFormat(undefined, { hour: "2-digit", minute: "2-digit", second: "2-digit", hourCycle: "h23" });

function rate(value: number) {
  return value > 0 && value < 0.01 ? "<0.01" : decimal.format(value);
}

function duration(ms: number) {
  return ms < 1000 ? rate(ms) + " ms" : decimal.format(ms / 1000) + " s";
}

function objective(good: number, count: number, target: number) {
  const met = good * 100 >= target * count;
  return {
    value: share(good, count),
    detail: count ? (met ? "Met" : "Below") + " · Target " + target + "%" : "No measurements",
    missed: !!count && !met,
  };
}

type ReportView = { report: PerformanceReport; requestsOnly: boolean };

function Summary({ report, requestsOnly }: ReportView) {
  const { targets, buckets, p50_decode_tokens_per_second: median } = report;
  const sum = (key: "requests" | "failed_requests" | "ttft_samples" | "prompt_tokens" | "completion_tokens") =>
    buckets.reduce((total, item) => total + item[key], 0);
  const requests = sum("requests");
  const failures = sum("failed_requests");
  const metrics: { label: string; value: string; detail: string; help?: string; missed?: boolean }[] = [
    { label: "Requests", value: number.format(requests), detail: number.format(failures) + " failed",
      help: "Recorded requests only. Rejections before the gateway logs a deployment are excluded." },
    { label: "Success rate", ...objective(requests - failures, requests, targets.success_pct),
      help: "The share of logged requests with a status below 400. For customer agreements, also check timeouts and rejections at the client." },
  ];
  if (!requestsOnly) metrics.push(
    { label: "First token within " + duration(targets.first_token_ms),
      ...objective(targets.on_time_streams, sum("ttft_samples"), targets.first_token_pct),
      help: "Only successful streams with a measured first token count toward this target. Each stream counts once, even during busy intervals." },
    { label: "Output tokens", value: number.format(sum("completion_tokens")),
      detail: median == null ? number.format(sum("prompt_tokens")) + " input tokens" : "Median " + rate(median) + " tokens/s",
      help: "Total tokens generated across requests. Counts may be estimated if the provider omits them. Median speed measures a typical successful stream after its first token, including time to finish. It requires at least two output tokens." },
  );
  return (
    <dl className={cn("grid grid-cols-2 border-b", !requestsOnly && "lg:grid-cols-4")}>
      {metrics.map(({ label, value, detail, help, missed }, index) => (
        <div key={label} className={cn("min-w-0 px-4 py-4 sm:px-5", index > 0 && "lg:border-l", index % 2 && "border-l", index > 1 && "border-t lg:border-t-0")}>
          <dt className="flex min-h-6 items-center gap-1 text-xs sm:text-[13px] text-muted-foreground">
            {label}{help && <InfoHint label={label}>{help}</InfoHint>}
          </dt>
          <dd className="mt-1 break-words text-2xl font-semibold tracking-[-.045em] tabular-nums xl:text-[28px]">
            {value}
            <span className={cn("mt-1 block text-xs font-normal tracking-normal text-muted-foreground", missed && "font-semibold text-foreground underline underline-offset-2")}>{detail}</span>
          </dd>
        </div>
      ))}
    </dl>
  );
}

// Both plots share a time scale. Empty intervals have no requests and no
// first-token observation. Never interpolate a latency across such a gap.
function Plot({ values, selected, line, empty }: {
  values: (number | null)[]; selected?: number; line?: boolean; empty: string;
}) {
  const max = Math.max(0, ...values.map(v => v ?? 0)) || 1;
  const unit = 10 ** Math.floor(Math.log10(max));
  const limit = Math.ceil(max / unit) * unit;
  const y = (v: number) => 100 - 100 * v / limit;
  const x = (i: number) => (i + 0.5) * 100 / values.length;
  const label = (n: number) => line ? duration(n) : n < 1 ? rate(n) : compact.format(n);
  const hasData = values.some(v => v !== null && (line || v > 0));
  return (
    <div className={cn("relative ml-14 mt-4", line ? "h-24" : "h-20")} aria-hidden="true">
      {!hasData ? <p className="absolute inset-y-0 -left-14 right-0 grid place-items-center border-y border-dashed text-center text-sm text-muted-foreground">{empty}</p> : <>
        {[0, 0.5, 1].map(f => (
          <div key={f} hidden={limit < 0.02 && f === 0.5} style={{ bottom: (f * 100) + "%" }} className={cn("absolute inset-x-0 border-t", f > 0 && "border-dashed")}>
            <span className="absolute right-full mr-2 -translate-y-1/2 whitespace-nowrap text-[11px] tabular-nums text-muted-foreground">{label(f * limit)}</span>
          </div>
        ))}
        {line && <svg className="absolute h-full w-full overflow-visible" viewBox="0 0 100 100" preserveAspectRatio="none">
          {values.map((v, i) => {
            const prev = values[i - 1];
            return prev != null && v != null && <line key={i} x1={x(i - 1)} y1={y(prev)} x2={x(i)} y2={y(v)}
              stroke="currentColor" strokeWidth="1.75" vectorEffect="non-scaling-stroke" />;
          })}
        </svg>}
        {values.map((v, i) => v !== null && (line ?
          <span key={i} className={cn("absolute size-1.5 -translate-x-1/2 -translate-y-1/2 bg-foreground", selected === i && "size-2 ring-2 ring-background")}
            style={{ left: x(i) + "%", top: y(v) + "%" }}/> :
          v > 0 && <span key={i} className={cn("absolute bottom-0 min-h-px -translate-x-1/2 bg-foreground", selected !== undefined && selected !== i && "opacity-40")}
            style={{ left: x(i) + "%", width: 78 / values.length + "%", height: (v / limit * 100) + "%" }} />
        ))}
        {selected !== undefined && <span className="absolute inset-y-0 border-l border-foreground/40" style={{ left: x(selected) + "%" }}/>}
      </>}
    </div>
  );
}

const loads = {
  requests: "Requests",
  completion_tokens: "Output tokens",
  on_time_streams: "On-time starts",
} as const;

function Timeline({ report, requestsOnly }: ReportView) {
  const { buckets, interval_seconds: seconds } = report;
  const [active, setActive] = useState<number>();
  const [perToken, setPerToken] = useState(false);
  const [selectedLoad, setLoad] = useState<keyof typeof loads>("requests");
  const load = requestsOnly ? "requests" : selectedLoad;
  const start = Date.parse(report.start_time);
  const interval = seconds * 1000;
  const count = Math.round((Date.parse(report.end_time) - start) / interval);
  const byIndex = new Map(buckets.map(b => [Math.round((Date.parse(b.bucket_start) - start) / interval), b]));
  const points = Array.from({ length: count }, (_, i) => byIndex.get(i));
  const time = (index: number) => (seconds < 60 ? preciseClock : clock).format(start + index * interval);
  const selected = active == null ? undefined : points[active];
  const latencyKey = perToken ? "p95_tpot_ms" : "p95_ttft_ms";
  const sampleKey = perToken ? "decode_samples" : "ttft_samples";
  const latency = selected?.[latencyKey];
  const speed = latency == null ? (perToken ? "No token speed measured" : "No first token measured")
    : duration(latency) + " · " + number.format(selected?.[sampleKey] ?? 0) + " measured";
  const samples = buckets.reduce((sum, item) => sum + (item[sampleKey] ?? 0), 0);
  const streams = buckets.every(b => b.streaming_requests != null)
    ? buckets.reduce((sum, item) => sum + (item.streaming_requests ?? 0), 0) : null;
  const coverage = number.format(samples) + (streams == null ? "" : " of " + number.format(streams))
    + ((streams ?? samples) === 1 ? " stream measured" : " streams measured");
  const percentile = report[latencyKey];
  const heading = (percentile == null ? "" : duration(percentile) + " · ") + coverage;
  const noTiming = load === "on_time_streams" && !buckets.some(item => item.ttft_samples > 0);
  const rates = points.map(p => (p?.[load] ?? 0) / seconds);
  // Include idle intervals. A rate based only on busy buckets inflates capacity.
  const average = buckets.reduce((sum, item) => sum + item[load], 0) / (seconds * count);
  const requests = number.format(selected?.requests ?? 0) + (selected?.requests === 1 ? " request · " : " requests · ") + number.format(selected?.failed_requests ?? 0) + " failed";
  const traffic = noTiming ? "No measured streams" : active == null ? rate(average) + "/s average · " + rate(Math.max(...rates)) + "/s peak"
    : requests + " · " + rate(rates[active]) + "/s";
  const outcomes = active == null ? buckets : selected ? [selected] : [];
  const failures = outcomes.reduce((sum, item) => sum + item.failed_requests, 0);
  const limited = outcomes.reduce((sum, item) => sum + (item.rate_limited_requests ?? 0), 0);
  const errors = outcomes.reduce((sum, item) => sum + (item.server_errors ?? 0), 0);
  const breakdown = outcomes.every(b => b.rate_limited_requests != null && b.server_errors != null)
    ? failureBreakdown(failures, limited, errors) : "";
  const index = active ?? count - 1;
  const stamp = preciseClock.format(start + index * interval) + "–" + preciseClock.format(start + (index + 1) * interval);
  function inspect(event: React.PointerEvent<HTMLDivElement>) {
    const box = event.currentTarget.getBoundingClientRect();
    setActive(Math.min(count - 1, Math.max(0, Math.floor((event.clientX - box.left) / box.width * count))));
  }
  return (
    <div className="p-4 pb-5 sm:p-5">
      <div className="relative">
        {!requestsOnly && <>
          <div className="flex flex-col gap-2 sm:flex-row sm:items-center sm:justify-between">
            <div className="flex items-center gap-1">
              <Select aria-label="Stream timing" className="sm:w-60 sm:text-[13px]" value={latencyKey}
                onChange={e => setPerToken(e.target.value === "p95_tpot_ms")}>
                <option value="p95_ttft_ms">Time to first token · p95</option>
                {report.p95_tpot_ms !== undefined && <option value="p95_tpot_ms">Time per token · p95</option>}
              </Select>
              <InfoHint label="Stream timing">
                {perToken ? "For each successful stream, we divide the time after the first token by the remaining output tokens, including time to finish."
                  : "We measure how long successful streams wait for their first token."}
                {" "}About 95% of measured streams were this fast or faster. The summary covers the selected period. Points show individual intervals. Gaps mean no measurements.
              </InfoHint>
            </div>
            <span className="text-xs tabular-nums text-muted-foreground">{active == null ? heading : speed}</span>
          </div>
          <Plot values={points.map(p => p?.[latencyKey] ?? null)} selected={active} line
            empty={perToken ? "No output token speeds measured" : "No first tokens measured in this period"}/>
        </>}
        <div className={cn("flex flex-col gap-2 sm:flex-row sm:items-center sm:justify-between", !requestsOnly && "mt-7")}>
          {requestsOnly ? <h3 className="text-sm font-medium">Requests per second</h3> :
            <div className="relative z-10 flex items-center gap-1">
              <Select aria-label="Traffic per second" className="sm:w-60 sm:text-[13px]" value={load}
                onChange={e => setLoad(e.target.value as keyof typeof loads)}>
                {Object.entries(loads).map(([key, label]) => <option key={key} value={key}>{label} per second</option>)}
              </Select>
              <InfoHint label="Traffic per second">
                Each bar shows a rate over {seconds} seconds. The average includes idle time.
                Output counts all recorded output tokens. On-time starts count successful streams that received a first token within {duration(report.targets.first_token_ms)}.
              </InfoHint>
            </div>}
          <span className="text-xs tabular-nums text-muted-foreground">{traffic}</span>
        </div>
        <Plot values={rates} selected={active} empty={noTiming ? "No first tokens measured" : "No " + loads[load].toLowerCase() + " in this period"}/>
        <div className="ml-14 mt-3 flex justify-between text-[11px] tabular-nums text-muted-foreground">
          <span hidden={active != null}>{time(0)}</span><span className="mx-auto text-foreground">{active == null ? time(count / 2) : stamp}</span><span hidden={active != null}>{time(count)}</span>
        </div>
        {buckets.length > 0 && <div role="slider" tabIndex={0} aria-label="Inspect performance by time" aria-valuemin={0} aria-valuemax={count - 1}
          aria-valuenow={index} aria-valuetext={active == null ? "Use arrow keys to inspect intervals" : [stamp, ...(requestsOnly ? [] : [speed]), traffic].join(", ")}
          className="absolute bottom-7 left-14 right-0 top-20 cursor-crosshair touch-pan-y sm:top-12"
          onPointerDown={inspect} onPointerMove={inspect}
          onPointerLeave={event => { if (event.pointerType === "mouse") setActive(undefined); }}
          onBlur={() => setActive(undefined)}
          onFocus={() => setActive(prev => prev ?? count - 1)}
          onKeyDown={event => {
            if (event.key === "Escape") { event.currentTarget.blur(); return; }
            const moves: Record<string, number> = { ArrowLeft: index - 1, ArrowDown: index - 1, ArrowRight: index + 1, ArrowUp: index + 1, Home: 0, End: count - 1 };
            if (!Object.hasOwn(moves, event.key)) return;
            event.preventDefault();
            setActive(Math.min(count - 1, Math.max(0, moves[event.key])));
          }}/>}
      </div>
      {breakdown && <p className="mt-4 border-t pt-3 text-xs tabular-nums text-muted-foreground">
        {active == null ? "Recorded failures" : "Interval failures"} · {breakdown}
      </p>}
    </div>
  );
}

export function ModelPerformance({ report }: { report: PerformanceReport }) {
  // A media job has no first token. Use observed traffic, including models
  // outside the short list of recent deployments on the overview page.
  const requestsOnly = report.buckets.length > 0 && report.buckets.every(bucket =>
    !bucket.streaming_requests && !bucket.ttft_samples && !bucket.prompt_tokens && !bucket.completion_tokens);
  return <section aria-label="Request metrics" className="border bg-card">
    <Summary report={report} requestsOnly={requestsOnly}/>
    <Timeline report={report} requestsOnly={requestsOnly}/>
  </section>;
}
