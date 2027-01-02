import { useState, useEffect, useCallback, type ReactNode } from "react";
import { useQuery } from "@tanstack/react-query";
import { Button } from "@/components/ui/button";
import { InfoHint } from "@/components/ui/info-hint";
import {
  useParams,
  Link,
  useNavigate,
  Routes,
  Route,
  useLocation,
} from "react-router-dom";
import { RefreshCw, ChevronRight, ScrollText, Terminal, Activity, Trash2 } from "lucide-react";
import { cn } from "@/lib/utils";
import { toast } from "sonner";
import { providerForPool, useComputeProviders, usesWorkerRegistration } from "@/hooks/useComputeProviders";
import { useAuth } from "@/context/AuthContext";
import { getPool, deletePool, type PoolView } from "@/services/poolService";
import { listNodes, deleteNode, type NodeView } from "@/services/nodeService";
import {
  listWorkers,
  revokeWorker,
  type WorkerView,
} from "@/services/workerService";
import AddWorkerModal from "@/components/workers/AddWorkerModal";
import { computeApi } from "@/lib/api";
import NodeDetail from "./NodeDetail";

// ---------------------------------------------------------------------------
// Types
// ---------------------------------------------------------------------------
type Tab = "overview" | "nodes" | "workers" | "deployments" | "settings";

interface DeploymentRow {
  deployment_id: string;
  pool_id?: string;
  model_name?: string;
  state?: string;
  status?: string;
}

const deploymentPageSize = 25;

function usePoolDeployments(org: string | undefined, id: string | undefined, offset: number) {
  return useQuery({
    queryKey: ["deployments", org, "pool", id, offset],
    enabled: !!id,
    retry: false,
    staleTime: 0,
    gcTime: 0,
    queryFn: async ({ signal }) => {
      const { data } = await computeApi.get<{ deployments: DeploymentRow[]; total: number }>(
        "/deployment/deployments",
        { params: { pool_id: id, limit: deploymentPageSize, offset }, signal },
      );
      if (!Array.isArray(data?.deployments) || !Number.isSafeInteger(data.total) || data.total < 0 ||
          data.deployments.length > deploymentPageSize || data.deployments.length > data.total ||
          data.deployments.some(row => typeof row?.deployment_id !== "string" || !row.deployment_id ||
            (row.pool_id !== undefined && row.pool_id !== id) ||
            [row.state, row.status, row.model_name].some(value => value != null && typeof value !== "string"))) {
        throw new Error("Invalid deployment page");
      }
      return data;
    },
  });
}

// ---------------------------------------------------------------------------
// Main component
// ---------------------------------------------------------------------------
export default function PoolDetail() {
  const location = useLocation();
  const { id } = useParams<{ id: string }>();

  // If the current URL is inside a node sub-route, render NodeDetail as full
  // content-area takeover so deep-links and refreshes work regardless of
  // activeTab. Pattern: /compute/pools/:id/nodes/:nid/...
  // This branch is handled in a thin wrapper so the data-driven body below can
  // call its hooks unconditionally (Rules of Hooks).
  const isNodeSubRoute = /\/nodes\/[^/]+/.test(location.pathname);
  if (isNodeSubRoute) {
    return (
      <Routes>
        <Route path="nodes/:nid/*" element={<NodeDetail />} />
      </Routes>
    );
  }
  return <PoolDetailContent key={id} />;
}

// Registration reports device count and whole GiB of system RAM. A zero
// can also be a missing measurement in the inventory, including placeholders.
function capacity(worker: WorkerView, key: "gpu" | "memory_gb") {
  const raw = worker.allocatable?.[key];
  if (typeof raw !== "string" || !/^[0-9]+$/.test(raw)) return null;
  const value = Number(raw);
  return Number.isSafeInteger(value) && value > 0 ? value : null;
}

function connected(worker: WorkerView) {
  return worker.connected && worker.state !== "terminated";
}

function poolRestriction(pool: PoolView) {
  switch (pool.lifecycle_state?.toLowerCase()) {
    case "error":
    case "failed": return "Failed";
    case "stopping": return "Stopping";
    case "stopped": return "Stopped";
    case "terminating": return "Terminating";
    case "terminated": return "Terminated";
    default: return pool.is_active ? null : "Inactive";
  }
}

function PoolDetailContent() {
  const { id } = useParams<{ id: string }>();
  const navigate = useNavigate();
  const location = useLocation();
  const { user, hasPermission } = useAuth();
  const canDelete = hasPermission("deployment:delete");
  const canAdd = hasPermission("deployment:create");
  const canShell = hasPermission("node:shell");

  // A pool is created and then linked straight to /pools/:id/workers, so the
  // tab has to survive a deep link rather than always opening on Overview.
  const tabFromUrl = location.pathname.split("/").pop() as Tab;
  const [activeTab, setActiveTab] = useState<Tab>(
    ["overview", "nodes", "workers", "deployments", "settings"].includes(tabFromUrl)
      ? tabFromUrl
      : "overview",
  );
  const [revoking, setRevoking] = useState<string>();
  const [showAddWorker, setShowAddWorker] = useState(false);
  const [pool, setPool] = useState<PoolView | null>(null);

  const catalog = useComputeProviders(!!pool);
  const adapter = providerForPool(catalog.data, pool?.provider);
  const isWorkerPool = usesWorkerRegistration(adapter);
  const existingService = adapter?.capabilities?.features?.existing_endpoint === true;
  const showHardware = !!adapter && !existingService;
  const [offset, setOffset] = useState(0);
  const page = usePoolDeployments(user?.org_id, id, offset);
  const deployments = page.isSuccess ? page.data.deployments : [];
  const deploymentNames = new Map(deployments.map(d => [d.deployment_id, d.model_name]));
  const total = page.isSuccess ? page.data.total : undefined;
  const [loading, setLoading] = useState(true);
  const [deleting, setDeleting] = useState(false);

  const inventory = useQuery({
    queryKey: ["pool-nodes", user?.org_id, id],
    enabled: !!id,
    queryFn: ({ signal }) => listNodes(id!, signal),
    retry: false,
    gcTime: 0,
    refetchInterval: 15_000,
  });
  const nodesLoaded = inventory.isSuccess;
  const nodes = inventory.data ?? [];
  useEffect(() => {
    if (inventory.isError) toast.error("Failed to load nodes");
  }, [inventory.isError]);

  const workerList = useQuery({
    queryKey: ["pool-workers", user?.org_id, id],
    enabled: !!id && isWorkerPool,
    queryFn: () => listWorkers(id!),
    retry: false,
    gcTime: 0,
    refetchInterval: 15_000,
  });
  const workers = workerList.isSuccess ? workerList.data : [];
  const online = workers.filter(connected);
  const gpuCounts = online.map(worker => capacity(worker, "gpu")).filter(n => n !== null);
  const reported = gpuCounts.reduce((sum, value) => sum + value, 0);
  const gpuCapacity = !gpuCounts.length ? "—"
    : gpuCounts.length < online.length ? `≥ ${reported}` : String(reported);

  async function revoke(worker: WorkerView) {
    if (revoking || !window.confirm(`Revoke ${worker.node_name || worker.node_id}? This disconnects the host and can interrupt active deployments.`)) return;
    setRevoking(worker.node_id);
    try {
      await revokeWorker(worker.node_id);
      toast.success("Worker revoked");
      await workerList.refetch();
    } catch {
      toast.error("Could not revoke the worker. Refresh the pool and try again.");
    } finally {
      setRevoking(undefined);
    }
  }

  // ---------------------------------------------------------------------------
  // Fetch
  // ---------------------------------------------------------------------------
  const fetchPool = useCallback(
    (silent = false) => {
      if (!id) return;
      return getPool(id).then(setPool).catch((e: unknown) => {
        const status = (e as { response?: { status?: number } })?.response
          ?.status;
        if (status === 404) {
          toast.error("Pool not found");
          navigate("/dashboard/compute/pools", { replace: true });
          return;
        }
        if (!silent) toast.error("Failed to load pool");
      }).finally(() => {
        if (!silent) setLoading(false);
      });
    },
    [id, navigate],
  );

  useEffect(() => {
    void fetchPool();
    const interval = window.setInterval(() => void fetchPool(true), 15_000);
    return () => window.clearInterval(interval);
  }, [fetchPool]);

  // ---------------------------------------------------------------------------
  // Delete
  // ---------------------------------------------------------------------------
  const handleDelete = async () => {
    if (!id || !pool) return;
    if (
      !window.confirm(
        `Delete pool '${pool.pool_name}'? This destroys every node currently in the pool. Active deployments must be stopped first.`,
      )
    )
      return;
    setDeleting(true);
    try {
      await deletePool(id);
      toast.success("Pool deleted");
      navigate("/dashboard/compute/pools", { replace: true });
    } catch (e: unknown) {
      const status = (e as { response?: { status?: number } })?.response
        ?.status;
      const detail = (
        e as { response?: { data?: { detail?: string } } }
      )?.response?.data?.detail;
      if (status === 409) {
        alert(detail || "Cannot delete pool: active deployments must be stopped first.");
      } else {
        toast.error(detail || "Failed to delete pool");
      }
    } finally {
      setDeleting(false);
    }
  };

  // ---------------------------------------------------------------------------
  // Render guards
  // ---------------------------------------------------------------------------
  if (loading) {
    return (
      <div className="p-10 text-center text-muted-foreground">
        Loading pool…
      </div>
    );
  }
  if (!pool) return (
    <p role="alert">Could not load the pool. <button className="underline" onClick={() => void fetchPool()}>Retry</button></p>
  );
  const restriction = poolRestriction(pool);
  const canRegister = canAdd && !restriction;
  const registered = workers.filter(worker => worker.state !== "terminated").length;
  const hasReadyGpu = online.some(worker => worker.state === "ready" && capacity(worker, "gpu"));

  function connectionStatus() {
    if (catalog.isLoading) return "Checking pool…";
    if (catalog.isError || !adapter) return "Provider unavailable";
    if (!isWorkerPool) return "Configured";
    if (workerList.isError) return "Worker status unavailable";
    if (!workerList.isSuccess) return "Checking workers…";
    if (!registered) return "Awaiting worker";
    if (!online.length) return "Disconnected";
    return registered === 1 ? "1 worker connected" : `${online.length} of ${registered} workers connected`;
  }

  function workerGuidance() {
    if (!isWorkerPool || restriction || !workerList.isSuccess) return null;
    let hint: string;
    if (!registered) {
      hint = canRegister
        ? "Connect a GPU host before deploying a model."
        : "Ask a deployment administrator to connect a GPU host.";
    } else if (!online.length) {
      hint = "Check the worker logs and control plane address on the host.";
    } else if (!gpuCounts.length) {
      hint = "No connected worker has reported GPUs yet.";
    } else if (!hasReadyGpu) {
      hint = "Waiting for a worker with GPUs to become ready.";
    } else if (canRegister && total === 0) {
      return <>Choose an approved recipe for this pool. <Link to="/dashboard/deployments/new" className="font-medium underline underline-offset-4">Deploy a recipe</Link></>;
    } else {
      return <>Check which models are serving. <button className="font-medium underline underline-offset-4" onClick={() => setActiveTab("deployments")}>View deployments</button></>;
    }
    return <>{hint} <button className="font-medium underline underline-offset-4" onClick={() => setActiveTab("workers")}>
      {!registered && canRegister ? "Set up a worker" : "View workers"}
    </button></>;
  }
  const guidance = workerGuidance();

  const workerStatus = workerList.isError ? (
    <span role="alert" className="flex flex-wrap items-center gap-3 text-sm">
      Could not load workers.
      <Button size="sm" variant="outline" disabled={workerList.isFetching}
        onClick={() => void workerList.refetch()}>Retry</Button>
    </span>
  ) : <span role="status" className="text-sm">Checking workers…</span>;
  const nodeCount = nodesLoaded ? nodes.length : "—";
  const knownTotals = nodesLoaded && nodes.length > 0 && nodes.every(n => n.gpu_total != null && n.gpu_total >= 0);
  const knownFree = knownTotals && nodes.every(n => n.gpu_allocated != null && n.gpu_allocated >= 0 &&
    n.gpu_allocated <= n.gpu_total! && n.state === "ready" && !n.terminating);
  const gpuFree = nodes.reduce(
    (s, n) => s + ((n.gpu_total ?? 0) - (n.gpu_allocated ?? 0)),
    0,
  );
  const gpuTotal = nodes.reduce((s, n) => s + (n.gpu_total ?? 0), 0);
  const deploymentStatus = page.isError ? (
    <span role="alert" className="flex flex-wrap items-center gap-3 text-sm">
      Unavailable
      <Button size="sm" variant="outline" disabled={page.isFetching} onClick={() => void page.refetch()}>Retry</Button>
    </span>
  ) : <span role="status">Loading…</span>;

  const tabs: { label: string; value: Tab }[] = [
    { label: "Overview", value: "overview" },
    { label: "Nodes", value: "nodes" },
    ...(isWorkerPool ? [{ label: "Workers", value: "workers" as Tab }] : []),
    { label: "Deployments", value: "deployments" },
    { label: "Settings", value: "settings" },
  ];

  return (
    <div className="min-h-screen bg-background text-foreground font-sans">
      {/* Breadcrumb */}
      <div className="flex items-center text-sm text-muted-foreground mb-6 pt-2">
        <Link
          to="/dashboard/compute/pools"
          className="hover:text-foreground transition-colors"
        >
          Compute Pools
        </Link>
        <ChevronRight className="w-4 h-4 mx-2 opacity-50" />
        <span className="text-foreground font-medium">
          {pool.pool_name || pool.pool_id.slice(0, 8)}
        </span>
      </div>

      {/* Header */}
      <div className="flex flex-col md:flex-row md:items-end justify-between gap-6 mb-8 border-b pb-6">
        <div>
          <h1 className="text-3xl font-bold tracking-tight mb-2">
            {pool.pool_name || "Unnamed Pool"}
          </h1>
          <div className="flex flex-wrap items-center gap-2 text-sm">
            <span role="status" className="font-medium">{restriction ?? connectionStatus()}</span>
            <InfoHint label="Pool status">
              {isWorkerPool
                ? "Connected workers have an open connection to the control plane. Check Deployments to see which models are serving."
                : "A configured pool stores the compute settings. Check Deployments to see which models are serving."}
            </InfoHint>
            <span className="break-all font-mono text-xs text-muted-foreground">ID {pool.pool_id}</span>
          </div>
        </div>
        <div className="flex items-center gap-2">
          <button
            onClick={() => {
              void fetchPool();
              void inventory.refetch();
              void page.refetch();
              if (isWorkerPool) void workerList.refetch();
              if (catalog.isError) void catalog.refetch();
            }}
            className="h-9 px-4 flex items-center gap-2 border rounded-md bg-background hover:bg-muted/50 transition-colors text-sm font-medium"
          >
            <RefreshCw className="w-4 h-4" /> Refresh
          </button>
        </div>
      </div>

      {/* Tabs */}
      <div className="flex flex-wrap items-center gap-1 mb-6">
        {tabs.map((t) => (
          <button
            key={t.value}
            onClick={() => setActiveTab(t.value)}
            className={cn(
              "px-4 py-1.5 rounded-md text-sm font-medium transition-colors",
              activeTab === t.value
                ? "bg-muted text-foreground shadow-sm"
                : "text-muted-foreground hover:text-foreground hover:bg-muted/50",
            )}
          >
            {t.label}
          </button>
        ))}
      </div>

      {/* Tab content */}
      <div className="space-y-6">
        {/* ----------------------------------------------------------------- */}
        {/* Overview tab                                                       */}
        {/* ----------------------------------------------------------------- */}
        {activeTab === "overview" && (
          <div className="grid grid-cols-1 sm:grid-cols-3 gap-4">
            {guidance && <p className="sm:col-span-3 text-sm">{guidance}</p>}
            {isWorkerPool
              ? <StatCard label="Connected workers" value={workerList.isSuccess ? online.length : workerStatus} />
              : <StatCard label="Nodes" value={String(nodeCount)} />}
            {isWorkerPool
              ? <StatCard label="Reported GPUs on connected workers" value={gpuCapacity} />
              : showHardware
              ? <StatCard label="GPU Free / Total" value={`${knownFree ? gpuFree : "—"} / ${knownTotals ? gpuTotal : "—"}`} />
              : <StatCard label="Capacity" value={existingService ? "Existing service" : "—"} />}
            <StatCard label="Deployments" value={total ?? deploymentStatus} />
            <div className="sm:col-span-3 rounded-xl border bg-card text-card-foreground shadow-sm p-6">
              <h3 className="font-mono text-sm font-semibold mb-4">
                Pool Information
              </h3>
              <div className="grid grid-cols-2 lg:grid-cols-4 gap-6 text-sm">
                <InfoField label="Provider" value={adapter?.display_name || pool.provider || "—"} />
                {existingService && <InfoField label="Resource ID" value={pool.provider_pool_id || "—"} />}
                {showHardware && <InfoField label="Type" value={pool.pool_type || "—"} />}
                <InfoField label="Region" value={pool.region_constraint?.join(", ") || "Any"} />
                <InfoField label="Max nodes" value={pool.max_nodes?.toString() ?? "No pool limit"} />
                {isWorkerPool && <InfoField label="GPU limit per model copy" value={String(pool.gpu_count ?? "—")} />}
                {showHardware && !isWorkerPool && (
                  <>
                    <InfoField label="GPU Count" value={String(pool.gpu_count ?? "—")} />
                    <InfoField label="Max Cost/hr" value={pool.max_cost_per_hour ? `$${pool.max_cost_per_hour.toFixed(2)}` : "—"} />
                    <InfoField label="GPU Types" value={(pool.allowed_gpu_types || []).join(", ") || "—"} />
                    <InfoField label="Dedicated" value={pool.is_dedicated ? "Yes" : "No"} />
                  </>
                )}
                <InfoField
                  label="Created"
                  value={
                    pool.created_at
                      ? new Date(pool.created_at).toLocaleString()
                      : "—"
                  }
                />
                <InfoField
                  label="Updated"
                  value={
                    pool.updated_at
                      ? new Date(pool.updated_at).toLocaleString()
                      : "—"
                  }
                />
              </div>
            </div>
          </div>
        )}

        {/* ----------------------------------------------------------------- */}
        {/* Nodes tab                                                          */}
        {/* ----------------------------------------------------------------- */}
        {activeTab === "nodes" && (
          <div className="space-y-4">
            <NodeList
              nodes={nodes}
              poolId={id ?? ""}
              canDelete={canDelete}
              canShell={canShell}
              onRefetch={() => void inventory.refetch()}
            />
          </div>
        )}

        {/* ----------------------------------------------------------------- */}
        {/* Workers tab                                                        */}
        {/* ----------------------------------------------------------------- */}
        {activeTab === "workers" && !isWorkerPool && (
          catalog.isError ? <p role="alert">Could not check worker registration. <button className="underline"
            onClick={() => void catalog.refetch()}>Retry</button></p>
            : <p className="text-sm text-muted-foreground">{catalog.isLoading ? "Checking pool…" : "Worker registration is unavailable for this pool."}</p>
        )}
        {activeTab === "workers" && isWorkerPool && (
          <div className="space-y-4 text-sm">
            <div className="flex flex-wrap items-center justify-between gap-3">
              {workerList.isSuccess ? (
                <p className="tabular-nums">
                  <strong>{online.length}</strong> connected
                  {online.length > 0 && <> · {gpuCounts.length ? <strong>{gpuCapacity} reported GPU{reported === 1 ? "" : "s"}</strong> : "GPU count unavailable"}</>}
                </p>
              ) : workerStatus}
              {canRegister && (
                <Button onClick={() => setShowAddWorker(true)}>Add worker</Button>
              )}
            </div>
            {workerList.isSuccess && !workers.length && (
              <div className="space-y-2 border-t py-10 text-center">
                <p className="font-semibold">No workers yet</p>
                <p className="text-muted-foreground">{canRegister
                  ? "Use Add worker to get the two setup files for your first GPU host."
                  : restriction ? "This pool cannot accept new workers." : "Ask a deployment administrator to connect a GPU host."}</p>
              </div>
            )}
            {workers.length > 0 && (
              <>
                <ul aria-label="Workers" className="divide-y border-y">
                  {workers.map(worker => {
                    const live = connected(worker);
                    const gpu = live && capacity(worker, "gpu");
                    const ram = live && capacity(worker, "memory_gb");
                    return (
                      <li key={worker.node_id} className="grid items-center gap-3 py-4 sm:grid-cols-[1.5fr_1fr_1.5fr_1fr_auto]">
                        <div className="min-w-0 break-all">
                          <p className="font-semibold">{worker.node_name || worker.node_id.slice(0, 8)}</p>
                          <span className="text-xs text-muted-foreground">{worker.state}</span>
                        </div>
                        <span className="flex items-center gap-2">
                          <span aria-hidden className={cn("size-2", live ? "bg-foreground" : "border border-muted-foreground")} />
                          {live ? "online" : "offline"}
                        </span>
                        <div className="space-y-1 tabular-nums">
                          {live ? (
                            <>
                              <p>{gpu ? `${gpu} GPU${gpu === 1 ? "" : "s"}` : "No GPUs reported"}</p>
                              {ram && <p className="text-xs text-muted-foreground">{ram} GiB host RAM</p>}
                            </>
                          ) : "—"}
                        </div>
                        <div className="min-w-0 break-words text-xs">
                          {live && worker.loaded_models.length ? (
                            <>
                              <span className="block text-muted-foreground">Loaded models</span>
                              {worker.loaded_models.map(model => {
                                const name = deploymentNames.get(model);
                                // Older workers can report a model name instead of a deployment ID.
                                if (!name && !/^[a-f0-9]{8}-(?:[a-f0-9]{4}-){3}[a-f0-9]{12}$/i.test(model)) {
                                  return <span className="block" key={model}>{model}</span>;
                                }
                                return (
                                  <Link key={model} to={`/dashboard/deployments/${encodeURIComponent(model)}`}
                                    className="block underline underline-offset-4">
                                    {name || `Deployment ${model.slice(0, 8)}`}
                                  </Link>
                                );
                              })}
                            </>
                          ) : "—"}
                        </div>
                        <div className="flex gap-3">
                          {live && <Link className="underline underline-offset-4"
                            to={`/dashboard/compute/pools/${id}/nodes/${worker.node_id}/metrics`}>Metrics</Link>}
                          {canDelete && worker.state !== "terminated" && (
                            <button onClick={() => void revoke(worker)} disabled={!!revoking} className="text-muted-foreground hover:underline">
                              {revoking === worker.node_id ? "Revoking…" : "Revoke"}
                            </button>
                          )}
                        </div>
                      </li>
                    );
                  })}
                </ul>
                {online.length > 0 && (
                  <p className="text-xs text-muted-foreground">
                    Counts show registered capacity. Check Metrics for GPU memory use when available.
                    {gpuCounts.length < online.length && " For missing GPUs, check the NVIDIA driver and container toolkit on that host."}
                  </p>
                )}
                {hasReadyGpu && canRegister && (
                  <Link to="/dashboard/deployments/new" className="console-button">Deploy a recipe</Link>
                )}
                {registered > 0 && !online.length && !restriction && <p className="text-muted-foreground">On the host, check <code>docker compose logs --tail=60 worker</code> and confirm the control plane address.</p>}
              </>
            )}
          </div>
        )}

        {/* ----------------------------------------------------------------- */}
        {/* Deployments tab                                                    */}
        {/* ----------------------------------------------------------------- */}
        {activeTab === "deployments" && (
          <div className="rounded-xl border bg-card overflow-hidden shadow-sm">
            <div className="overflow-x-auto">
              <table className="w-full text-sm">
                <thead className="bg-muted/40 text-xs text-muted-foreground uppercase tracking-wider">
                  <tr>
                    <th className="px-6 py-3 text-left font-mono">
                      Deployment
                    </th>
                    <th className="px-6 py-3 text-left font-mono">Model</th>
                    <th className="px-6 py-3 text-left font-mono">State</th>
                  </tr>
                </thead>
                <tbody className="divide-y">
                  {deployments.length === 0 ? (
                    <tr>
                      <td
                        colSpan={3}
                        className="px-6 py-8 text-center text-muted-foreground"
                      >
                        {total === undefined ? deploymentStatus : total === 0
                          ? "No deployments on this pool." : "No deployments on this page."}
                      </td>
                    </tr>
                  ) : (
                    deployments.map((d) => {
                      const dState = (d.state || d.status || "").toUpperCase();
                      return (
                        <tr
                          key={d.deployment_id}
                          className="bg-background hover:bg-muted/50 transition-colors"
                        >
                          <td className="px-6 py-4">
                            <Link
                              to={`/dashboard/deployments/${d.deployment_id}`}
                              className="font-mono text-ember-600 hover:text-ember-700 text-xs"
                            >
                              {d.deployment_id.slice(0, 8)}
                            </Link>
                          </td>
                          <td className="px-6 py-4 text-xs font-mono">
                            {d.model_name || "—"}
                          </td>
                          <td className="px-6 py-4">
                            <span
                              className={cn(
                                "inline-flex items-center px-2 py-0.5 rounded border text-xs font-medium",
                                dState === "RUNNING" || dState === "ACTIVE" || dState === "READY"
                                  ? "border-green-500/20 text-green-700 dark:text-green-400 bg-green-500/10"
                                  : dState === "FAILED" ||
                                      dState === "TERMINATED"
                                    ? "border-red-500/20 text-red-600 bg-red-500/10"
                                    : "border-muted-foreground/20 text-muted-foreground bg-muted-foreground/10",
                              )}
                            >
                              {dState || "—"}
                            </span>
                          </td>
                        </tr>
                      );
                    })
                  )}
                </tbody>
              </table>
            </div>
            {(offset > 0 || total !== undefined && total > 0) && (
              <nav aria-label="Deployment pages" className="flex flex-wrap items-center gap-2 border-t px-5 py-3 text-sm">
                <span className="mr-auto text-muted-foreground">
                  {total !== undefined && (deployments.length
                    ? `${offset + 1}–${offset + deployments.length} of ${total}` : `${total} total`)}
                </span>
                <Button size="sm" variant="outline" disabled={!offset}
                  onClick={() => setOffset(offset - deploymentPageSize)}>Previous</Button>
                <Button size="sm" variant="outline" disabled={total === undefined || offset + deploymentPageSize >= total}
                  onClick={() => setOffset(offset + deploymentPageSize)}>Next</Button>
              </nav>
            )}
          </div>
        )}

        {/* ----------------------------------------------------------------- */}
        {/* Settings tab                                                       */}
        {/* ----------------------------------------------------------------- */}
        {activeTab === "settings" && (
          <div className="space-y-6">
            <div className="rounded-xl border bg-card text-card-foreground shadow-sm p-6 space-y-4">
              <h3 className="font-mono text-sm font-semibold">Pool Settings</h3>
              <div className="grid grid-cols-2 gap-4 text-sm">
                <InfoField label="Region" value={pool.region_constraint?.join(", ") || "Any"} />
                <InfoField label="Max nodes" value={pool.max_nodes?.toString() ?? "No pool limit"} />
                {showHardware && <InfoField
                  label="$/hr cap"
                  value={
                    pool.max_cost_per_hour
                      ? `$${pool.max_cost_per_hour.toFixed(2)}`
                      : "—"
                  }
                />}
              </div>
            </div>

            {canDelete && (
              <div className="rounded-xl border border-red-200 dark:border-red-900/50 bg-red-50 dark:bg-red-950/20 p-6">
                <h3 className="font-semibold text-sm text-red-800 dark:text-red-300 mb-2">
                  Danger Zone
                </h3>
                <p className="text-sm text-red-700 dark:text-red-400 mb-4">
                  Deleting this pool destroys every node currently in it.
                  Active deployments must be stopped first.
                </p>
                <button
                  onClick={handleDelete}
                  disabled={deleting}
                  className={cn(
                    "px-4 py-2 rounded-md text-sm font-medium transition-colors",
                    deleting
                      ? "bg-muted text-muted-foreground cursor-not-allowed"
                      : "bg-red-600 text-white hover:bg-red-700",
                  )}
                >
                  {deleting ? "Deleting…" : "Delete Pool"}
                </button>
              </div>
            )}
          </div>
        )}
      </div>

      {showAddWorker && isWorkerPool && canRegister && (
        <AddWorkerModal
          poolId={id ?? ""}
          poolName={pool?.pool_name}
          onClose={() => {
            setShowAddWorker(false);
            void workerList.refetch();
          }}
        />
      )}
    </div>
  );
}

// ---------------------------------------------------------------------------
// Helper sub-components
// ---------------------------------------------------------------------------

function StatCard({ label, value }: { label: string; value: ReactNode }) {
  return (
    <div className="rounded-xl border bg-card text-card-foreground shadow-sm p-5">
      <div className="text-xs text-muted-foreground uppercase tracking-wider mb-1">
        {label}
      </div>
      <div className="text-2xl font-bold">{value}</div>
    </div>
  );
}

function InfoField({ label, value }: { label: string; value: string }) {
  return (
    <div>
      <div className="text-xs text-muted-foreground uppercase tracking-wider mb-1">
        {label}
      </div>
      <div className="font-mono text-sm">{value}</div>
    </div>
  );
}

function NodeList({
  nodes,
  poolId,
  canDelete,
  canShell,
  onRefetch,
}: {
  nodes: NodeView[];
  poolId: string;
  canDelete: boolean;
  canShell: boolean;
  onRefetch: () => void | Promise<void>;
}) {
  const [deletingId, setDeletingId] = useState<string | null>(null);

  const handleDeleteNode = async (nodeId: string) => {
    if (
      !window.confirm(
        "Delete this node? For AWS this terminates the EC2 instance.",
      )
    )
      return;
    setDeletingId(nodeId);
    try {
      const res = await deleteNode(nodeId);
      toast.success(
        res.terminating
          ? "Termination started — destroying the EC2 instance…"
          : "Node deleted",
      );
      await onRefetch();
    } catch (e: unknown) {
      const status = (e as { response?: { status?: number } })?.response?.status;
      const detail = (e as { response?: { data?: { detail?: string } } })?.response
        ?.data?.detail;
      if (status === 409) {
        toast.error(
          detail || "Cannot delete: stop active deployments on this node first.",
        );
      } else {
        toast.error(detail || "Failed to delete node");
      }
    } finally {
      setDeletingId(null);
    }
  };

  if (nodes.length === 0) {
    return (
      <div className="text-center py-12 text-muted-foreground">
        No nodes in this pool yet.
      </div>
    );
  }
  return (
    <div className="rounded-xl border bg-card overflow-hidden shadow-sm">
      <table className="w-full text-sm">
        <thead className="bg-muted/40 text-xs text-muted-foreground uppercase tracking-wider">
          <tr>
            <th className="px-6 py-3 text-left font-mono">Node</th>
            <th className="px-6 py-3 text-left font-mono">State</th>
            <th className="px-6 py-3 text-left font-mono">GPU</th>
            <th className="px-6 py-3 text-left font-mono">Actions</th>
          </tr>
        </thead>
        <tbody className="divide-y">
          {nodes.map((n) => {
            const detailBase = `/dashboard/compute/pools/${poolId}/nodes/${n.id}`;
            return (
              <tr
                key={n.id}
                className="bg-background hover:bg-muted/50 transition-colors cursor-pointer"
                onClick={() => {
                  window.location.href = `${detailBase}/provisioning`;
                }}
              >
                <td className="px-6 py-4">
                  <Link
                    to={`${detailBase}/provisioning`}
                    onClick={(e) => e.stopPropagation()}
                    className="font-mono text-xs text-ember-600 hover:text-ember-700"
                  >
                    {n.node_name || n.id.slice(0, 8)}
                  </Link>
                  <div className="text-xs text-muted-foreground">{n.id}</div>
                </td>
                <td className="px-6 py-4">
                  <span
                    className={cn(
                      "inline-flex items-center gap-1.5 px-2 py-0.5 rounded border text-xs font-medium",
                      n.terminating || n.state === "terminating"
                        ? "border-amber-500/20 text-amber-600 bg-amber-500/10"
                        : n.state === "ready"
                          ? "border-ember-500/20 text-ember-600 bg-ember-500/10"
                          : n.state === "terminated"
                            ? "border-red-500/20 text-red-600 bg-red-500/10"
                            : "border-muted-foreground/20 text-muted-foreground bg-muted-foreground/10",
                    )}
                  >
                    {(n.terminating || n.state === "terminating") && (
                      <span className="h-1.5 w-1.5 rounded-full bg-amber-500 animate-pulse" />
                    )}
                    {n.terminating || n.state === "terminating" ? "terminating" : n.state}
                  </span>
                </td>
                <td className="px-6 py-4 font-mono text-xs">
                  {n.gpu_allocated ?? 0}/{n.gpu_total ?? 0}
                </td>
                <td className="px-6 py-4">
                  <div className="flex items-center gap-2">
                    <Link
                      to={`${detailBase}/provisioning`}
                      onClick={(e) => e.stopPropagation()}
                      className="inline-flex items-center gap-1 text-xs text-muted-foreground hover:text-foreground"
                    >
                      <Activity className="w-3.5 h-3.5" /> Status
                    </Link>
                    {canShell && (
                      <Link
                        to={`${detailBase}/shell`}
                        onClick={(e) => e.stopPropagation()}
                        className="inline-flex items-center gap-1 text-xs text-muted-foreground hover:text-foreground"
                      >
                        <Terminal className="w-3.5 h-3.5" /> Shell
                      </Link>
                    )}
                    <Link
                      to={`${detailBase}/logs`}
                      onClick={(e) => e.stopPropagation()}
                      className="inline-flex items-center gap-1 text-xs text-muted-foreground hover:text-foreground"
                    >
                      <ScrollText className="w-3.5 h-3.5" /> Logs
                    </Link>
                    {canDelete && (
                      <button
                        data-testid={`delete-node-${n.id}`}
                        disabled={deletingId === n.id}
                        onClick={(e) => {
                          e.stopPropagation();
                          void handleDeleteNode(n.id);
                        }}
                        className={cn(
                          "inline-flex items-center gap-1 text-xs",
                          deletingId === n.id
                            ? "text-muted-foreground cursor-not-allowed"
                            : "text-red-600 hover:text-red-700",
                        )}
                      >
                        <Trash2 className="w-3.5 h-3.5" />
                        {deletingId === n.id ? "Deleting…" : "Delete"}
                      </button>
                    )}
                  </div>
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

