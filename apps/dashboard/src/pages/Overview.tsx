import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { ArrowRight, ArrowUpRight, ChevronRight, Layers3, Plus, RefreshCw } from "lucide-react";
import { Link } from "react-router-dom";
import { Button } from "@/components/ui/button";
import { Select } from "@/components/ui/select";
import { useAuth } from "@/context/AuthContext";
import { computeApi } from "@/lib/api";
import { cn } from "@/lib/utils";
import { ModelPerformance } from "@/components/insights/ModelPerformance";
import { insightsService, type PerformanceQuery } from "@/services/insightsService";
import { deploymentCapacity, deploymentName, deploymentStatus, type Deployment } from "@/services/deploymentList";

const periods = { 15: "15m", 60: "1h", 1440: "24h" };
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

function DeploymentRow({ deployment }: { deployment: Deployment }) {
  const { deployment_id, inference_model } = deployment;
  const model_name = deploymentName(deployment);
  const status = deploymentStatus(deployment);
  const running = ["Running", "Ready", "Enabled"].includes(status);
  const failed = ["Failed", "Error"].includes(status);
  const href = "/dashboard/deployments/" + deployment_id;
  return (
    <li className="flex items-center gap-3 py-4 text-sm">
      <span className="hidden size-9 shrink-0 place-items-center border bg-sidebar sm:grid"><Layers3 size={17}/></span>
      <Link to={href} className="min-w-0 flex-1 hover:underline">
        <p className="truncate font-medium">{model_name}</p>
        {inference_model && inference_model !== model_name && <p className="truncate text-xs text-muted-foreground">{inference_model}</p>}
      </Link>
      <span className="hidden text-[13px] text-muted-foreground sm:block sm:w-32">
        {deploymentCapacity(deployment)}
      </span>
      <span className="flex items-center gap-2 text-[13px] capitalize sm:w-28">
        <span aria-hidden="true" className={cn("size-2", running ? "bg-foreground" : failed ? "border-2 border-foreground" : "bg-muted-foreground")}/>
        {status}
      </span>
      {running && <Link className="console-button hidden h-8 sm:inline-flex" to={"/dashboard/sandbox?deployment=" + deployment_id}>Try model<ArrowUpRight size={14}/></Link>}
      <Link className="console-icon" aria-label={"View " + model_name} to={href}><ChevronRight size={17}/></Link>
    </li>
  );
}

export default function Overview() {
  const { user } = useAuth();
  return <OrganizationOverview key={user?.org_id} org={user?.org_id} />;
}

function OrganizationOverview({ org }: { org?: string | null }) {
  const { hasPermission } = useAuth();
  const enabled = Boolean(org) && hasPermission("deployment:list");
  const create = hasPermission("deployment:create");
  const [minutes, setMinutes] = useState<PerformanceQuery["minutes"]>(60);
  const [model, setModel] = useState("");
  const directory = useQuery({
    queryKey: ["overview", "deployments", org],
    enabled,
    queryFn: async () => (await computeApi.get<{ deployments: Deployment[]; total: number }>(
      "/deployment/deployments", { params: { limit: 5, offset: 0 } })).data,
    staleTime: 15_000,
  });
  const usage = useQuery({
    queryKey: ["overview", "performance", org, minutes, model],
    enabled,
    queryFn: ({ signal }) => insightsService.getPerformance({ minutes, model: model || undefined }, signal),
    // Keep the model selector usable while the new report loads. Never draw
    // the previous model's measurements under the new label.
    placeholderData: previous => previous,
    staleTime: 15_000,
    refetchInterval: minutes === 1440 ? 300_000 : 30_000,
    retry: false,
  });
  const models = new Set(usage.data?.models);
  if (model) models.add(model);
  const usageFilters = new URLSearchParams({ deploymentType: "all", timePreset: periods[minutes] });
  if (model) usageFilters.set("model", model);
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
              <p className="mt-1 text-sm text-muted-foreground">Use a compute pool to launch a recipe or connect a model that’s already running.</p>
              <div className="mt-5 flex flex-wrap items-center gap-4 text-sm">
                <Link className="console-button" to="/dashboard/compute/pools">Compute pools<ArrowRight size={14}/></Link>
                <Link className="console-button" to="/dashboard/deployments/new?source=endpoint">Connect endpoint<ArrowRight size={14}/></Link>
                <Link className="hover:underline" to="/dashboard/guide">Setup guide</Link>
              </div>
            </section>}
          <div className="space-y-3">
            <div className="flex flex-wrap items-center justify-between gap-3">
              <div className="flex w-full items-center justify-between gap-4 sm:w-auto">
                <h2 className="text-lg font-semibold">Model performance</h2>
                <Link to={"/dashboard/insights?" + usageFilters} className="flex items-center gap-1 text-[13px] font-medium text-muted-foreground hover:underline">
                  View usage<ArrowRight size={14}/>
                </Link>
              </div>
              <div className="grid w-full min-w-0 grid-cols-2 gap-2 sm:w-auto sm:grid-cols-[minmax(0,14rem)_10rem]">
                <Select aria-label="Model" className="sm:text-[13px]" value={model} onChange={event => setModel(event.target.value)}>
                  <option value="">All models</option>
                  {[...models].map(name => <option key={name} value={name}>{name}</option>)}
                </Select>
                <Select className="sm:text-[13px]" aria-label="Activity period" value={minutes}
                  onChange={event => setMinutes(Number(event.target.value) as PerformanceQuery["minutes"])}>
                  {ranges.map(range => <option key={range.minutes} value={range.minutes}>{range.label}</option>)}
                </Select>
              </div>
            </div>
            {usage.isError ? <Retry retry={usage.refetch} message="Usage is unavailable."/> :
              usage.data && !usage.isPlaceholderData ? <ModelPerformance key={model + ":" + minutes} report={usage.data}/> :
                <div role="status" className="grid h-96 place-items-center border text-sm text-muted-foreground">Loading performance…</div>}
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
