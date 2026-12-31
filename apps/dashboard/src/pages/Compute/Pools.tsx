import { useEffect, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowUpRight, Plus, RefreshCw, Search } from "lucide-react";
import { Link } from "react-router-dom";
import { InfoHint } from "@/components/ui/info-hint";
import { useAuth } from "@/context/AuthContext";
import { cn } from "@/lib/utils";
import { listPoolsPage, type PoolView } from "@/services/poolService";
import { deploymentName, deploymentStatus, isExternal, listDeploymentPage } from "@/services/deploymentList";

const pageSize = 25;

function isCount(value: number | null | undefined): value is number {
  return value != null && Number.isSafeInteger(value) && value >= 0;
}

function poolStatus(pool: PoolView): { label: string; dot?: string; awaiting?: boolean } {
  const state = pool.lifecycle_state?.toLowerCase();
  if (state === "failed" || state === "error") return { label: "Failed", dot: "bg-red-500" };
  if (state === "stopped" || state === "terminated") return { label: "Stopped" };
  if (state === "terminating" || state === "stopping") return { label: "Stopping" };
  if (pool.is_active === false) return { label: "Inactive" };
  if (pool.provider_enabled === false) return { label: "Provider unavailable" };
  if (state === "provisioning" || state === "pending") return { label: "Pending" };
  if (!pool.is_active || !["active", "running", "ready"].includes(state)) return { label: "Unknown" };

  const { worker_count: total, connected_workers: online } = pool;
  const usesWorkers = pool.uses_worker_registration ??
    (total != null || online != null || pool.provider === "on_prem" || pool.provider === "worker");
  if (!usesWorkers) return { label: "Configured" };
  if (total === 0 && (online === 0 || online == null)) return { label: "Awaiting worker", awaiting: true };
  if (!isCount(total) || !isCount(online) || online > total) return { label: "Connection unknown" };
  if (online === 0) return { label: "Disconnected", dot: "bg-red-500" };
  return {
    label: `${online} of ${total} connected`,
    dot: online === total ? "bg-emerald-500" : "bg-amber-500",
  };
}

export default function Pools() {
  const { hasPermission, user, organizations } = useAuth();
  const canCreate = hasPermission("deployment:create");
  const orgId = user?.org_id || organizations?.[0]?.id || "";
  return <PoolList key={orgId} orgId={orgId} canCreate={canCreate} />;
}

function PoolList({ orgId, canCreate }: { orgId: string; canCreate: boolean }) {
  const client = useQueryClient();
  const [search, setSearch] = useState("");
  const [{ q, offset }, setPage] = useState({ q: "", offset: 0 });
  const filtering = q !== search.trim();
  useEffect(() => {
    if (!filtering) return;
    const timer = window.setTimeout(() => setPage({ q: search.trim(), offset: 0 }), 250);
    return () => window.clearTimeout(timer);
  }, [filtering, search]);

  const list = useQuery({
    queryKey: ["pools", orgId, "list", q, offset],
    queryFn: ({ signal }) => listPoolsPage(orgId, { limit: pageSize, offset, q }, signal),
    enabled: !!orgId,
    refetchInterval: 15_000,
    refetchOnMount: "always",
    retry: false,
  });
  const { pools: matches = [], total = 0 } = list.data ?? {};
  const showSearch = total > 0 || offset > 0 || !!search || !!q;

  return (
    <div className="min-w-0 space-y-6 text-foreground">
      <header className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex items-center gap-2">
          <h1 className="text-[27px] font-semibold tracking-[-.04em]">Compute pools</h1>
          <InfoHint label="Pool status">
            Worker pools show how many registered hosts are connected. Configured means the pool is set up.
            Check each deployment for readiness. The deployment count includes stopped deployments.
          </InfoHint>
        </div>
        <div className="flex items-center gap-2">
          <button type="button" className="console-button w-9 px-0"
            aria-label="Refresh pools" title="Refresh pools"
            disabled={!orgId || list.isFetching}
            onClick={() => {
              void list.refetch();
              void client.invalidateQueries({ queryKey: ["deployments", orgId, "external"] });
            }}>
            <RefreshCw aria-hidden size={15} className={cn(list.isFetching && "motion-safe:animate-spin")} />
          </button>
          {canCreate && orgId && (showSearch || list.isError) && (
            <Link to="/dashboard/compute/pools/new" className="console-primary" aria-label="New pool">
              <Plus aria-hidden size={16} /> <span>New<span className="hidden sm:inline"> pool</span></span>
            </Link>
          )}
        </div>
      </header>

      {showSearch && (
        <div className="flex items-center justify-between gap-3">
          <div className="relative w-full max-w-sm">
            <Search aria-hidden className="pointer-events-none absolute left-3 top-2.5 h-4 w-4 text-muted-foreground" />
            <input
              type="search"
              maxLength={128}
              aria-label="Search pools"
              placeholder="Search pools"
              className="h-9 w-full border bg-background pl-9 pr-3 text-sm"
              value={search}
              onChange={e => setSearch(e.target.value)}
            />
          </div>
          <span role="status" className="shrink-0 text-sm tabular-nums text-muted-foreground">
            {filtering || list.isLoading ? "Searching…" : list.data && `${total} ${total === 1 ? "pool" : "pools"}`}
          </span>
        </div>
      )}

      {list.isError && (
        <p role="alert" className="text-sm">
          {list.data ? "Could not update pools. Showing saved results." : "Could not load pools."}{" "}
          <button type="button" className="font-medium underline underline-offset-4" onClick={() => void list.refetch()}>Retry</button>
        </p>
      )}
      {!orgId || list.isLoading ? (
        <p role="status" className="border-t py-12 text-center text-sm text-muted-foreground">
          {orgId ? "Loading pools…" : "Select an organization to view pools."}
        </p>
      ) : matches.length === 0 && offset > 0 && !list.isError ? (
        <p className="border-t py-12 text-center text-sm">This page is empty.{" "}
          <button type="button" className="underline underline-offset-4" onClick={() => setPage({ q, offset: 0 })}>
            Return to first page
          </button>
        </p>
      ) : matches.length === 0 && !list.isError ? (
        <div className="space-y-3 border-y py-10 text-center text-sm">
          <p role="status" className="font-semibold">{q ? "No matching pools" : "No pools yet"}</p>
          {!q && (
            <p className="mx-auto max-w-md text-muted-foreground">
              A pool groups servers for model deployments.
              {canCreate && " Create a pool, then add a worker on each GPU server."}
            </p>
          )}
          {q ? (
            <button type="button" className="underline underline-offset-4" onClick={() => {
              setSearch("");
              setPage({ q: "", offset: 0 });
            }}>Clear search</button>
          ) : canCreate && (
            <Link to="/dashboard/compute/pools/new" className="console-primary">Create your first pool</Link>
          )}
        </div>
      ) : matches.length > 0 && (
        <table aria-label="Compute pools" className="block w-full border-y text-left text-sm lg:table lg:table-fixed">
          <thead className="sr-only border-b text-xs text-muted-foreground lg:not-sr-only">
            <tr className="[&>th]:py-3 [&>th]:pr-3 [&>th]:font-medium">
              <th scope="col" className="w-[30%]">Pool</th>
              <th scope="col">Provider</th>
              <th scope="col" className="w-[28%]">Status</th>
              <th scope="col" className="w-[18%] text-right">Deployments</th>
            </tr>
          </thead>
          <tbody className="block divide-y lg:table-row-group">
            {matches.map(pool => {
              const status = poolStatus(pool);
              const tab = canCreate && status.awaiting ? "/workers" : "";
              return (
                <tr key={pool.pool_id} className="group relative grid grid-cols-2 gap-x-4 gap-y-2 py-4 hover:bg-muted/30 lg:table-row lg:[&>td]:py-4 lg:[&>td]:pr-3 [&>td]:min-w-0 [&>td]:[overflow-wrap:anywhere]">
                  <td>
                    <Link
                      title={pool.pool_id}
                      to={`/dashboard/compute/pools/${pool.pool_id}${tab}`}
                      className="font-semibold after:absolute after:inset-0 group-hover:underline group-hover:underline-offset-4"
                    >
                      {pool.pool_name || pool.pool_id.slice(0, 8)}
                    </Link>
                  </td>
                  <td className="text-muted-foreground">{pool.provider_name || pool.provider || "Unknown"}</td>
                  <td className="col-start-2 row-start-1 text-right lg:text-left">
                    <span className="inline-flex items-center gap-2 tabular-nums">
                      <span aria-hidden className={cn("h-1.5 w-1.5 shrink-0 rounded-full", status.dot ?? "bg-muted-foreground")} />
                      {status.label}
                    </span>
                  </td>
                  <td className="text-right tabular-nums">
                    <span className="text-muted-foreground lg:hidden">Deployments </span>
                    {isCount(pool.deployment_count) ? pool.deployment_count : "Unavailable"}
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      )}
      {(total > pageSize || offset > 0) && (
        <nav aria-label="Pool pages" className="flex flex-wrap items-center justify-between gap-3 text-sm">
          <span className="tabular-nums text-muted-foreground">
            {matches.length > 0 && `${offset + 1}–${offset + matches.length} of ${total}`}
          </span>
          <div className="flex gap-2">
            <button type="button" className="console-button" disabled={!offset || filtering || list.isLoading}
              onClick={() => setPage({ q, offset: Math.max(0, offset - pageSize) })}>Previous</button>
            <button type="button" className="console-button" disabled={offset + pageSize >= total || filtering || list.isLoading}
              onClick={() => setPage({ q, offset: offset + pageSize })}>Next</button>
          </div>
        </nav>
      )}
      {orgId && !q && !filtering && <ExternalEndpoints orgId={orgId} />}
    </div>
  );
}

const endpointPageSize = 5;

function ExternalEndpoints({ orgId }: { orgId: string }) {
  const [offset, setOffset] = useState(0);
  const list = useQuery({
    queryKey: ["deployments", orgId, "external", offset],
    queryFn: async ({ signal }) => {
      const page = await listDeploymentPage({
        org_id: orgId, external_only: true, limit: endpointPageSize, offset,
      }, signal);
      // During a rolling upgrade an older server can return pooled rows too.
      const rows = page.deployments.filter(isExternal).map(d => ({
        id: d.deployment_id, name: deploymentName(d), status: deploymentStatus(d),
      }));
      return { rows, more: offset + page.deployments.length < (page.total ?? 0) };
    },
    refetchInterval: 30_000,
    retry: false,
  });
  if (list.isPending) return null;
  const { rows = [], more = false } = list.data ?? {};
  if (!list.isError && !rows.length && !more && !offset) return null;

  return (
    <section aria-label="External endpoints" className="space-y-3 pt-2 text-sm">
      <h2 className="text-base font-semibold">External endpoints</h2>
      <p className="text-muted-foreground">
        InferiaLLM sends requests to these model servers. Their owners manage the GPUs and scaling outside your pools.
      </p>
      {list.isError && (
        <p role="alert">Could not {list.data ? "refresh" : "load"} external endpoints.{" "}
          <button type="button" className="font-medium underline" onClick={() => void list.refetch()}>Retry</button>
        </p>
      )}
      {rows.length > 0 && (
        <ul className="divide-y border-y">
          {rows.map(row => (
            <li key={row.id}>
              <Link to={`/dashboard/deployments/${encodeURIComponent(row.id)}`}
                aria-label={`${row.name} ${row.status}`} className="flex items-center gap-3 py-4 hover:bg-muted/30">
                <span className="min-w-0 flex-1 font-semibold [overflow-wrap:anywhere]">{row.name}</span>
                <span className="text-muted-foreground">{row.status}</span>
                <ArrowUpRight aria-hidden size={15} />
              </Link>
            </li>
          ))}
        </ul>
      )}
      {!list.isError && !rows.length && <p>No external endpoints on this page.</p>}
      {(offset > 0 || more) && (
        <nav aria-label="Endpoint pages" className="flex justify-end gap-2">
          <button type="button" className="console-button" disabled={!offset}
            onClick={() => setOffset(offset - endpointPageSize)}>Previous</button>
          <button type="button" className="console-button" disabled={!more}
            onClick={() => setOffset(offset + endpointPageSize)}>Next</button>
        </nav>
      )}
    </section>
  );
}
