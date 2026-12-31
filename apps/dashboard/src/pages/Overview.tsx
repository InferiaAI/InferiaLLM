import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { ArrowRight, ArrowUpRight, ChevronRight, Layers3, Plus, RefreshCw } from "lucide-react";
import { Link } from "react-router-dom";
import { Button } from "@/components/ui/button";
import { Select } from "@/components/ui/select";
import { useAuth } from "@/context/AuthContext";
import { computeApi } from "@/lib/api";
import { cn } from "@/lib/utils";
import { insightsService, type InsightsSummaryResponse } from "@/services/insightsService";

interface Deployment {
  deployment_id: string;
  model_name: string;
  inference_model: string;
  state: string;
  replicas: number;
}

const number = new Intl.NumberFormat("en-US");
const decimal = new Intl.NumberFormat("en-US", { maximumFractionDigits: 2 });
const ranges = [
  { label: "Last 15 minutes", minutes: 15 },
  { label: "Last hour", minutes: 60 },
  { label: "Last 24 hours", minutes: 1440 },
];

function Retry({ message, retry }: { message: string; retry: () => void }) {
  return <div role="alert" className="flex flex-wrap items-center gap-3 border p-5 text-sm">
    {message}<button className="console-button" onClick={retry}>Try again</button>
  </div>;
}

function ResponseTimes({ samples }: { samples: number[] }) {
  const [hovered, setHovered] = useState<number>();
  const peak = Math.max(1, ...samples);
  const round = peak >= 1000 ? 100 : peak >= 100 ? 50 : 10;
  const limit = Math.ceil(peak / round) * round;
  return (
    <div className="min-w-0 p-5 sm:p-6">
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <h2 className="font-semibold">Response time</h2>
        <span className="text-xs tabular-nums text-muted-foreground">
          {hovered !== undefined && samples[hovered] != null
            ? 'Request ' + (hovered + 1) + ' · ' + number.format(samples[hovered]) + ' ms'
            : samples.length ? 'Last ' + samples.length + (samples.length === 1 ? ' response' : ' responses') : ''}
        </span>
      </div>
      {!samples.length ? <p className="grid h-44 place-items-center text-sm text-muted-foreground">No response times recorded</p> :
        <figure className="mt-7" aria-label="Response time in milliseconds, oldest to newest">
          <div className="relative ml-12 h-32">
            {[0, 0.5, 1].map(fraction => (
              <div key={fraction} style={{ bottom: (fraction * 100) + '%' }}
                className="absolute inset-x-0 border-t border-dashed">
                <span className="absolute -left-12 -translate-y-1/2 text-[11px] tabular-nums text-muted-foreground">
                  {number.format(limit * fraction)}
                </span>
              </div>
            ))}
            <div className="absolute inset-0 flex items-end justify-end gap-[2px] sm:gap-[3px]" onMouseLeave={() => setHovered(undefined)}>
              {samples.map((ms, i) => (
                <div key={i} className="flex h-full max-w-5 flex-1 items-end"
                  onMouseEnter={() => setHovered(i)} title={number.format(ms) + " ms"}>
                  <div className={cn("w-full bg-foreground transition-opacity", hovered !== undefined && hovered !== i && "opacity-35")}
                    style={{ height: (ms / limit * 100) + '%' }} />
                </div>
              ))}
            </div>
          </div>
          <figcaption className="mt-2.5 flex justify-between text-[11px] text-muted-foreground">
            <span>ms</span><span>Most recent</span>
          </figcaption>
          <p className="sr-only">{samples.join(", ")} milliseconds</p>
        </figure>}
    </div>
  );
}

function Usage({ summary }: { summary: InsightsSummaryResponse }) {
  const { totals, latency_ms, ttft_ms } = summary;
  const input = totals.prompt_tokens;
  const output = totals.completion_tokens;
  const stats = [
    ["Requests", number.format(totals.requests)],
    ["Success rate", totals.requests ? decimal.format(totals.success_rate) + "%" : "—"],
    ["Avg. response", latency_ms.samples ? number.format(Math.round(latency_ms.avg)) + " ms" : "—"],
    ["First token", ttft_ms?.samples ? number.format(Math.round(ttft_ms.avg)) + " ms" : "—"],
  ];
  return (
    <section aria-label="Request metrics" className="overflow-hidden border bg-card">
      <dl className="grid grid-cols-2 divide-border border-b sm:grid-cols-4">
        {stats.map(([label, value], i) => (
          <div key={label} className={cn("px-5 py-5 sm:px-6", i > 0 && "sm:border-l", i % 2 && "border-l", i > 1 && "border-t sm:border-t-0")}>
            <dt className="text-[13px] text-muted-foreground" title={label === 'First token' ? 'Average wait for streamed responses' : undefined}>{label}</dt>
            <dd className="mt-1.5 break-words text-2xl font-semibold tracking-[-.045em] tabular-nums xl:text-[30px]">{value}</dd>
          </div>
        ))}
      </dl>
      <div className="grid divide-y md:grid-cols-[1.85fr_1fr] md:divide-x md:divide-y-0">
        <ResponseTimes samples={summary.recent_latency_ms ?? []} />
        <div className="flex flex-col p-5 sm:p-6">
          <h2 className="font-semibold">Token usage</h2>
          <p className="mt-4 text-2xl font-semibold tracking-tight tabular-nums">{number.format(totals.total_tokens)}</p>
          <div className="my-4 flex h-2.5 overflow-hidden bg-muted" aria-hidden="true">
            {input + output > 0 && <>
              <span className="bg-foreground" style={{ width: (100 * input / (input + output)) + "%" }} />
              <span className="flex-1 bg-zinc-300 dark:bg-zinc-600" />
            </>}
          </div>
          <dl className="mt-auto space-y-3 text-[13px] tabular-nums">
            {[["Input", input], ["Output", output]].map(([label, val]) => (
              <div key={label} className="flex items-center justify-between">
                <dt className="flex items-center gap-2 text-muted-foreground">
                  <span className={cn("size-2", label === "Input" ? "bg-foreground" : "bg-zinc-300 dark:bg-zinc-600")}/>{label}
                </dt>
                <dd className="font-medium">{number.format(Number(val))}</dd>
              </div>
            ))}
          </dl>
        </div>
      </div>
    </section>
  );
}

function DeploymentRow({ deployment }: { deployment: Deployment }) {
  const { deployment_id, model_name, inference_model, state, replicas } = deployment;
  const running = ["RUNNING", "READY"].includes(state.toUpperCase());
  const failed = ["FAILED", "ERROR"].includes(state.toUpperCase());
  const href = "/dashboard/deployments/" + deployment_id;
  return (
    <li className="flex items-center gap-3 py-4 text-sm">
      <span className="hidden size-9 shrink-0 place-items-center border bg-sidebar sm:grid"><Layers3 size={17}/></span>
      <Link to={href} className="min-w-0 flex-1 hover:underline">
        <p className="truncate font-medium">{model_name || "Unnamed deployment"}</p>
        {inference_model && inference_model !== model_name && <p className="truncate text-xs text-muted-foreground">{inference_model}</p>}
      </Link>
      <span className="hidden text-[13px] text-muted-foreground sm:block sm:w-28">{replicas} {replicas === 1 ? 'replica' : 'replicas'}</span>
      <span className="flex items-center gap-2 text-[13px] capitalize sm:w-28">
        <span aria-hidden="true" className={cn("size-2", running ? "bg-foreground" : failed ? "border-2 border-foreground" : "bg-muted-foreground")}/>
        {state.toLowerCase().replace(/_/g, " ")}
      </span>
      {running && <Link className="console-button hidden h-8 sm:inline-flex" to={"/dashboard/sandbox?deployment=" + deployment_id}>Try model<ArrowUpRight size={14}/></Link>}
      <Link className="console-icon" aria-label={"View " + model_name} to={href}><ChevronRight size={17}/></Link>
    </li>
  );
}

export default function Overview() {
  const { user, hasPermission } = useAuth();
  const org = user?.org_id;
  const enabled = Boolean(org) && hasPermission("deployment:list");
  const create = hasPermission("deployment:create");
  const [minutes, setMinutes] = useState(60);
  const directory = useQuery({
    queryKey: ["overview", "deployments", org],
    enabled,
    queryFn: async () => (await computeApi.get<{ deployments: Deployment[]; total: number }>(
      "/deployment/deployments", { params: { limit: 5, offset: 0 } })).data,
    staleTime: 15_000,
  });
  const usage = useQuery({
    queryKey: ["overview", "usage", org, minutes],
    enabled,
    queryFn: ({ signal }) => {
      const now = Date.now();
      return insightsService.getSummary({
        start_time: new Date(now - minutes * 60_000).toISOString(),
        end_time: new Date(now).toISOString(), include_samples: true,
      }, signal);
    },
    staleTime: 30_000,
    retry: false,
  });
  const busy = usage.isFetching || directory.isFetching;
  const empty = directory.isSuccess && directory.data.total === 0;

  return (
    <div className="space-y-7">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h1 className="text-[27px] font-semibold tracking-[-.04em]">Overview</h1>
        <div className="flex items-center gap-2">
          {enabled && <Button variant="outline" size="icon" aria-label="Refresh overview" title="Refresh overview" disabled={busy}
            onClick={() => { void directory.refetch(); void usage.refetch(); }}>
            <RefreshCw size={15} className={cn(busy && "animate-spin")} />
          </Button>}
          {create && <Button asChild><Link to="/dashboard/deployments/new"><Plus size={16}/>New deployment</Link></Button>}
        </div>
      </div>
      {!enabled ? <p className="text-sm text-muted-foreground">Ask your administrator for access to deployment activity.</p> :
        <>
          {empty && create &&
            <section className="border p-6">
              <h2 className="text-lg font-semibold">Deploy your first model</h2>
              <p className="mt-1 text-sm text-muted-foreground">Connect your servers or choose an existing compute pool.</p>
              <div className="mt-5 flex flex-wrap items-center gap-4 text-sm">
                <Link className="console-button" to="/dashboard/compute/pools">Compute pools<ArrowRight size={14}/></Link>
                <Link className="hover:underline" to="/dashboard/guide">Setup guide</Link>
              </div>
            </section>}
          <div className="space-y-3">
            <div className="flex flex-wrap items-center justify-between gap-3">
              <h2 className="text-lg font-semibold">Activity</h2>
              <Select className="w-44 font-medium sm:w-40 sm:text-[13px]" aria-label="Activity period" value={minutes} onChange={e => setMinutes(Number(e.target.value))}>
                {ranges.map(range => <option key={range.minutes} value={range.minutes}>{range.label}</option>)}
              </Select>
            </div>
            {usage.isError ? <Retry retry={usage.refetch} message="Usage is unavailable."/> :
              usage.data ? <Usage summary={usage.data}/> :
                <div role="status" className="grid h-72 place-items-center border text-sm text-muted-foreground">Loading activity…</div>}
          </div>
          {!empty && <section>
            <div className="flex items-center justify-between border-b pb-3">
              <h2 className="text-lg font-semibold">Deployments</h2>
              <Link to="/dashboard/deployments" className="flex items-center gap-2 text-[13px] font-medium text-muted-foreground hover:text-foreground">View all<ArrowRight size={14}/></Link>
            </div>
            {directory.isError ? <Retry retry={directory.refetch} message="Deployments are unavailable."/> :
              <ul className="divide-y">{directory.data?.deployments.map(item => <DeploymentRow key={item.deployment_id} deployment={item}/>)}</ul>}
          </section>}
        </>}
    </div>
  );
}
