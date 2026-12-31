import { useState, type ReactNode } from "react";
import { InfoHint } from "@/components/ui/info-hint";
import { cn } from "@/lib/utils";
import type { PerformanceReport } from "@/services/insightsService";

const number = new Intl.NumberFormat("en-US");
const compact = new Intl.NumberFormat("en-US", { notation: "compact", maximumFractionDigits: 1 });
const clock = new Intl.DateTimeFormat(undefined, { hour: "2-digit", minute: "2-digit", hourCycle: "h23" });

const preciseClock = new Intl.DateTimeFormat(undefined, { hour: "2-digit", minute: "2-digit", second: "2-digit", hourCycle: "h23" });

function duration(ms: number) {
  return ms < 1000 ? Math.round(ms) + " ms" : Number((ms / 1000).toFixed(2)) + " s";
}

function objective(good: number, count: number, target: number) {
  const met = good * 100 >= target * count;
  return {
    value: count ? (good / count).toLocaleString("en-US", { style: "percent", maximumFractionDigits: 3 }) : "—",
    detail: count ? (met ? "Met" : "Below") + " · Target " + target + "%" : "No measurements",
    missed: !!count && !met,
  };
}

function Summary({ report }: { report: PerformanceReport }) {
  const { targets, buckets } = report;
  const sum = (key: "requests" | "failed_requests" | "ttft_samples" | "prompt_tokens" | "completion_tokens") =>
    buckets.reduce((total, item) => total + item[key], 0);
  const requests = sum("requests");
  const failures = sum("failed_requests");
  const metrics: { label: string; value: string; detail: string; help?: string; missed?: boolean }[] = [
    { label: "Requests", value: number.format(requests), detail: number.format(failures) + " failed" },
    { label: "Success rate", ...objective(requests - failures, requests, targets.success_pct),
      help: "The share of logged requests with a status below 400. For customer agreements, also check timeouts and rejections at the client." },
    { label: "First token within " + duration(targets.first_token_ms),
      ...objective(targets.on_time_streams, sum("ttft_samples"), targets.first_token_pct),
      help: "Only streams with a measured first token count toward this target. Each stream counts once, even during busy intervals." },
    { label: "Output tokens", value: number.format(sum("completion_tokens")), detail: number.format(sum("prompt_tokens")) + " input tokens" },
  ];
  return (
    <dl className="grid grid-cols-2 border-b lg:grid-cols-4">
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
  const max = Math.max(1, ...values.map(v => v ?? 0));
  const unit = 10 ** Math.floor(Math.log10(max));
  const limit = Math.ceil(max / unit) * unit;
  const y = (v: number) => 100 - 100 * v / limit;
  const x = (i: number) => (i + 0.5) * 100 / values.length;
  const label = (n: number) => line ? duration(n) : compact.format(n);
  const hasData = values.some(v => v !== null && (line || v > 0));
  return (
    <div className={cn("relative ml-14 mt-4", line ? "h-24" : "h-20")} aria-hidden="true">
      {!hasData ? <p className="absolute inset-y-0 -left-14 right-0 grid place-items-center border-y border-dashed text-center text-sm text-muted-foreground">{empty}</p> : <>
        {[0, 0.5, 1].map(f => (
          <div key={f} hidden={!line && !Number.isInteger(limit * f)} style={{ bottom: (f * 100) + "%" }} className={cn("absolute inset-x-0 border-t", f > 0 && "border-dashed")}>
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

function ChartHeading({ children, detail }: { children: ReactNode; detail: string }) {
  return <div className="flex flex-col gap-x-3 gap-y-1 sm:flex-row sm:items-center sm:justify-between">
    <h3 className="flex items-center gap-1 text-sm font-semibold">{children}</h3>
    <span className="text-xs tabular-nums text-muted-foreground">{detail}</span>
  </div>;
}

function Timeline({ report }: { report: PerformanceReport }) {
  const { buckets, interval_seconds: seconds } = report;
  const [active, setActive] = useState<number>();
  const start = Date.parse(report.start_time);
  const interval = seconds * 1000;
  const count = Math.round((Date.parse(report.end_time) - start) / interval);
  const byIndex = new Map(buckets.map(b => [Math.round((Date.parse(b.bucket_start) - start) / interval), b]));
  const points = Array.from({ length: count }, (_, i) => byIndex.get(i));
  const time = (index: number) => (seconds < 60 ? preciseClock : clock).format(start + index * interval);
  const selected = active == null ? undefined : points[active];
  const latency = selected?.p95_ttft_ms;
  const speed = latency == null ? "No first token measured" : duration(latency) + " · " + number.format(selected?.ttft_samples ?? 0) + " measured";
  const traffic = number.format(selected?.requests ?? 0) + (selected?.requests === 1 ? " request · " : " requests · ") + number.format(selected?.failed_requests ?? 0) + " failed";
  const period = seconds < 60 ? seconds + " seconds" : seconds === 60 ? "minute" : seconds / 60 + " minutes";
  const samples = buckets.reduce((sum, item) => sum + item.ttft_samples, 0);
  const last = [...buckets].reverse().find(item => item.p95_ttft_ms != null);
  const recent = last?.p95_ttft_ms == null ? "" : "Last measured " + duration(last.p95_ttft_ms) + " · ";
  const coverage = recent + number.format(samples) + (samples === 1 ? " stream measured" : " streams measured");
  const index = active ?? count - 1;
  const stamp = preciseClock.format(start + index * interval) + "–" + preciseClock.format(start + (index + 1) * interval);
  function inspect(event: React.PointerEvent<HTMLDivElement>) {
    const box = event.currentTarget.getBoundingClientRect();
    setActive(Math.min(count - 1, Math.max(0, Math.floor((event.clientX - box.left) / box.width * count))));
  }
  return (
    <div className="relative p-4 pb-5 sm:p-5">
      <ChartHeading detail={active == null ? coverage : speed}>
        Time to first token · p95
        <InfoHint label="Time to first token">Each point shows the wait for the first token in milliseconds or seconds. About 95% of measured streams started within that time. Gaps mean no first tokens were measured.</InfoHint>
      </ChartHeading>
      <Plot values={points.map(p => p?.p95_ttft_ms ?? null)} selected={active} line empty="No first tokens measured in this period"/>
      <div className="mt-7">
        <ChartHeading detail={active == null ? "Requests per " + period : traffic}>Request load</ChartHeading>
        <Plot values={points.map(p => p?.requests ?? 0)} selected={active} empty="No requests in this period"/>
      </div>
      <div className="ml-14 mt-3 flex justify-between text-[11px] tabular-nums text-muted-foreground">
        <span hidden={active != null}>{time(0)}</span><span className="mx-auto text-foreground">{active == null ? time(count / 2) : stamp}</span><span hidden={active != null}>{time(count)}</span>
      </div>
      {buckets.length > 0 && <div role="slider" tabIndex={0} aria-label="Inspect performance by time" aria-valuemin={0} aria-valuemax={count - 1}
        aria-valuenow={index} aria-valuetext={active == null ? "Use arrow keys to inspect intervals" : [stamp, speed, traffic].join(", ")}
        className="absolute bottom-14 left-[4.5rem] right-4 top-20 cursor-crosshair touch-pan-y sm:left-[4.75rem] sm:right-5 sm:top-14"
        onPointerDown={inspect} onPointerMove={inspect}
        onPointerLeave={event => { if (event.pointerType === "mouse") setActive(undefined); }}
        onBlur={() => setActive(undefined)}
        onFocus={() => setActive(prev => prev ?? count - 1)}
        onKeyDown={event => {
          const moves: Record<string, number> = { ArrowLeft: index - 1, ArrowDown: index - 1, ArrowRight: index + 1, ArrowUp: index + 1, Home: 0, End: count - 1 };
          if (!Object.hasOwn(moves, event.key)) return;
          event.preventDefault();
          setActive(Math.min(count - 1, Math.max(0, moves[event.key])));
        }}/>}
    </div>
  );
}

export function ModelPerformance({ report }: { report: PerformanceReport }) {
  return <section aria-label="Request metrics" className="border bg-card">
    <Summary report={report}/>
    <Timeline report={report}/>
  </section>;
}
