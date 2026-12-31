import { Select } from "@/components/ui/select";
import { useMemo } from "react";
import { useInfiniteQuery, useMutation, useQueryClient } from "@tanstack/react-query";
import type { AxiosError } from "axios";
import { Plus, RefreshCw, Search } from "lucide-react";
import { Link, useSearchParams } from "react-router-dom";
import { toast } from "sonner";
import { useAuth } from "@/context/AuthContext";
import { computeApi } from "@/lib/api";
import { cn } from "@/lib/utils";

interface Deployment {
  deployment_id: string;
  model_name?: string;
  inference_model?: string;
  engine?: string;
  created_at?: string | null;
  state?: string;
  error_message?: string | null;
}

interface DeploymentResponse {
  deployments: Deployment[];
  total?: number;
}

const pageSizes = [20, 50, 100];
const createdDate = new Intl.DateTimeFormat("en-US", {
  month: "short", day: "numeric", year: "numeric",
});

function displayDate(value: Deployment["created_at"]) {
  const timestamp = value ? Date.parse(value) : NaN;
  return Number.isFinite(timestamp) ? createdDate.format(timestamp) : "—";
}

function statusDot(state: string) {
  if (state === "READY" || state === "RUNNING") return "bg-emerald-500";
  if (state === "STOPPED" || state === "TERMINATED") return "bg-muted-foreground";
  if (state === "FAILED" || state === "ERROR") return "bg-red-500";
  return "bg-amber-500";
}

function statusText(state: string) {
  return state.charAt(0) + state.slice(1).toLowerCase().replaceAll("_", " ");
}

function nameOf(deployment: Deployment) {
  return deployment.model_name || `Deployment ${deployment.deployment_id.slice(0, 8)}`;
}

type Action = "start" | "stop" | "delete";
const success = {
  start: "Deployment queued for start",
  stop: "Deployment stopped",
  delete: "Deployment deleted",
};

export default function Deployments() {
  const queryClient = useQueryClient();
  const [params, setParams] = useSearchParams();
  const { user, organizations, hasPermission } = useAuth();
  const orgId = user?.org_id || organizations?.[0]?.id;
  const canCreate = hasPermission("deployment:create");
  const canUpdate = hasPermission("deployment:update");
  const canDelete = hasPermission("deployment:delete");

  const search = params.get("q") ?? "";
  const requestedSize = Number(params.get("pageSize"));
  const pageSize = pageSizes.includes(requestedSize) ? requestedSize : 20;
  const requestedPage = Number(params.get("page"));

  function updateParams(changes: Record<string, string>) {
    const next = new URLSearchParams(params);
    for (const [key, value] of Object.entries(changes)) {
      if (value) next.set(key, value);
      else next.delete(key);
    }
    setParams(next, { replace: true });
  }

  const list = useInfiniteQuery({
    queryKey: ["deployments", orgId, "list"],
    enabled: !!orgId,
    refetchOnMount: "always",
    initialPageParam: 0,
    queryFn: async ({ pageParam }) => {
      const { data } = await computeApi.get<DeploymentResponse>("/deployment/deployments", {
        params: { org_id: orgId, limit: 500, offset: pageParam },
      });
      if (!Array.isArray(data?.deployments) || data.deployments.some(d => !d?.deployment_id)) {
        throw new Error("Invalid deployment list");
      }
      return data;
    },
    getNextPageParam: (last, _pages, offset) => {
      const next = offset + last.deployments.length;
      return last.deployments.length && next < (last.total ?? 0) ? next : undefined;
    },
  });

  const action = useMutation({
    mutationFn: async ({ operation, id }: { operation: Action; id: string }) => {
      if (operation === "delete") {
        await computeApi.delete(`/deployment/delete/${id}`);
      } else {
        const path = operation === "start" ? "/deployment/start" : "/deployment/terminate";
        await computeApi.post(path, { deployment_id: id });
      }
    },
    onSuccess: (_, { operation }) => {
      toast.success(success[operation]);
      return Promise.all([
        queryClient.invalidateQueries({ queryKey: ["deployments", orgId] }),
        queryClient.invalidateQueries({ queryKey: ["overview", "deployments", orgId] }),
      ]);
    },
    onError: (error: AxiosError<{ detail?: string }>, { operation }) => {
      toast.error(error.response?.data?.detail || `Failed to ${operation} deployment`);
    },
  });

  const deployments = useMemo(() => {
    // Offset pages can overlap if a deployment was created between requests.
    const byId = new Map<string, Deployment>();
    for (const page of list.data?.pages ?? []) {
      for (const deployment of page.deployments) byId.set(deployment.deployment_id, deployment);
    }
    return [...byId.values()];
  }, [list.data]);

  const query = search.trim().toLowerCase();
  const matches = query ? deployments.filter(d =>
    [nameOf(d), d.inference_model, d.deployment_id, d.engine, d.state, statusText(d.state || "PENDING")]
      .some(field => field?.toLowerCase().includes(query))
  ) : deployments;
  const totalPages = Math.max(1, Math.ceil(matches.length / pageSize));
  const page = Number.isSafeInteger(requestedPage) && requestedPage > 0
    ? Math.min(requestedPage, totalPages) : 1;
  const start = (page - 1) * pageSize;

  return (
    <div className="min-w-0 space-y-6 text-foreground">
      <header className="flex flex-wrap items-center justify-between gap-3">
        <h1 className="text-[27px] font-semibold tracking-[-.04em]">Deployments</h1>
        <div className="flex items-center gap-2">
          <button type="button" className="console-button w-9 px-0"
            aria-label="Refresh deployments" title="Refresh deployments"
            disabled={!orgId || list.isFetching}
            onClick={() => void list.refetch()}>
            <RefreshCw aria-hidden size={15} className={cn(list.isFetching && "motion-safe:animate-spin")} />
          </button>
          {canCreate && orgId && (deployments.length > 0 || query || list.isError) && (
            <Link to="/dashboard/deployments/new" className="console-primary" aria-label="New deployment">
              <Plus aria-hidden size={16} /> <span>New<span className="hidden sm:inline"> deployment</span></span>
            </Link>
          )}
        </div>
      </header>

      {(deployments.length || search) ? (
        <div className="flex items-center justify-between gap-3">
          <div className="relative w-full max-w-sm">
            <Search aria-hidden className="pointer-events-none absolute left-3 top-2.5 h-4 w-4 text-muted-foreground" />
            <input
              type="search"
              name="deployment-search"
              autoComplete="off"
              aria-label="Search deployments"
              placeholder={list.hasNextPage ? "Search loaded deployments" : "Search deployments"}
              className="h-9 w-full rounded-md border bg-background pl-9 pr-3 text-sm"
              value={search}
              onChange={e => updateParams({ q: e.target.value, page: "1" })}
            />
          </div>
          <span className="shrink-0 text-sm tabular-nums text-muted-foreground">
            {matches.length} {matches.length === 1 ? "deployment" : "deployments"}
          </span>
        </div>
      ) : null}

      {list.isError && (
        <p role="alert" className="text-sm">
          {list.data ? "Could not update deployments. Showing saved results." : "Could not load deployments."}{" "}
          <button type="button" className="font-medium underline underline-offset-4" onClick={() => void (list.isFetchNextPageError ? list.fetchNextPage() : list.refetch())}>
            Retry
          </button>
        </p>
      )}
      {!orgId || list.isLoading ? (
        <p role="status" className="border-t py-12 text-center text-sm text-muted-foreground">
          {orgId ? "Loading deployments…" : "Select an organization to view deployments."}
        </p>
      ) : matches.length === 0 && !list.isError ? (
        <div className="space-y-2 border-t py-16 text-center text-sm">
          <p role="status" className="font-semibold">{query ? "No matching deployments" : "No deployments yet"}</p>
          {query ? (
            <button type="button" className="underline underline-offset-4" onClick={() => updateParams({ q: "", page: "1" })}>Clear search</button>
          ) : canCreate && (
            <Link to="/dashboard/deployments/new" className="console-primary">Create your first deployment</Link>
          )}
        </div>
      ) : matches.length > 0 && (
        <table aria-label="Deployments" className="block w-full border-y text-left text-sm lg:table lg:table-fixed">
          <thead className="sr-only border-b text-xs text-muted-foreground lg:not-sr-only">
            <tr className="[&>th]:py-3 [&>th]:pr-3 [&>th]:font-medium">
              <th scope="col" className="w-[25%]">Deployment</th>
              <th scope="col" className="w-[21%]">Model</th>
              <th scope="col" className="w-[12%]">Engine</th>
              <th scope="col" className="w-[15%]">Status</th>
              <th scope="col">Created</th>
              {(canUpdate || canDelete) && <th scope="col" className="w-32 text-right">Actions</th>}
            </tr>
          </thead>
          <tbody className="block divide-y lg:table-row-group">
            {matches.slice(start, start + pageSize).map(d => {
              const id = d.deployment_id;
              const name = nameOf(d);
              const status = (d.state || "PENDING").toUpperCase();
              const stopped = ["STOPPED", "TERMINATED", "FAILED"].includes(status);
              const active = ["READY", "RUNNING", "PENDING", "PENDING_NODE", "DEPLOYING", "RETRYING"].includes(status);
              return (
                <tr key={id} className="grid grid-cols-2 gap-x-4 gap-y-2 py-4 hover:bg-muted/30 lg:table-row lg:[&>td]:py-4 lg:[&>td]:pr-3 [&>td]:min-w-0 [&>td]:[overflow-wrap:anywhere]">
                  <td>
                    <Link to={`/dashboard/deployments/${id}`} className="font-semibold hover:underline hover:underline-offset-4">{name}</Link>
                    <div title={id} className="mt-1 font-mono text-xs text-muted-foreground">{id.length > 12 ? `${id.slice(0, 12)}…` : id}</div>
                  </td>
                  <td className="col-span-2 text-muted-foreground">
                    <span className="lg:hidden">Model </span>{d.inference_model || "—"}
                  </td>
                  <td className="text-muted-foreground"><span className="lg:hidden">Engine </span>{d.engine || "—"}</td>
                  <td className="col-start-2 row-start-1">
                    <span className="inline-flex items-center gap-2">
                      <span aria-hidden className={cn("h-1.5 w-1.5 shrink-0 rounded-full", statusDot(status))} />
                      {statusText(status)}
                    </span>
                    {status === "FAILED" && d.error_message && (
                      <p className="mt-1 line-clamp-2 text-xs text-red-700 dark:text-red-400" title={d.error_message}>{d.error_message}</p>
                    )}
                  </td>
                  <td className="text-muted-foreground"><span className="lg:hidden">Created </span>{displayDate(d.created_at)}</td>
                  {(canUpdate || canDelete) && (
                    <td className="col-span-2 empty:hidden">
                      <div className="flex flex-wrap items-center gap-1 lg:justify-end [&>button]:rounded-md [&>button]:px-2 [&>button]:py-2 [&>button]:text-xs [&>button]:font-medium [&>button]:hover:bg-muted [&>button]:disabled:opacity-50">
                        {canUpdate && stopped && (
                          <button type="button" disabled={action.isPending} onClick={() => action.mutate({ operation: "start", id })}>Start</button>
                        )}
                        {canUpdate && active && (
                          <button type="button" disabled={action.isPending} onClick={() => confirm(`Stop “${name}”?`) && action.mutate({ operation: "stop", id })}>Stop</button>
                        )}
                        {canDelete && stopped && (
                          <button type="button" className="text-red-700 dark:text-red-400" disabled={action.isPending} onClick={() => confirm(`Permanently delete “${name}”?`) && action.mutate({ operation: "delete", id })}>Delete</button>
                        )}
                      </div>
                    </td>
                  )}
                </tr>
              );
            })}
          </tbody>
        </table>
      )}

      {matches.length > pageSizes[0] && (
        <nav aria-label="Deployment pages" className="flex flex-wrap items-center justify-between gap-3 text-sm">
          <span className="text-muted-foreground">{start + 1}–{Math.min(start + pageSize, matches.length)} of {matches.length}</span>
          <div className="flex flex-wrap items-center gap-3">
            <label>Rows
              <Select className="w-24" value={pageSize}
                onChange={event => updateParams({ pageSize: event.target.value, page: "1" })}>
                {pageSizes.map(size => <option key={size} value={size}>{size}</option>)}
              </Select>
            </label>
            <button type="button" className="rounded-md border px-3 py-1.5 disabled:opacity-50" disabled={page <= 1} onClick={() => updateParams({ page: String(page - 1) })}>Previous</button>
            <button type="button" className="rounded-md border px-3 py-1.5 disabled:opacity-50" disabled={page >= totalPages} onClick={() => updateParams({ page: String(page + 1) })}>Next</button>
          </div>
        </nav>
      )}
      {list.hasNextPage && !list.isFetchNextPageError && (
        <button type="button" disabled={list.isFetching} className="text-sm font-medium underline underline-offset-4 disabled:opacity-50" onClick={() => void list.fetchNextPage()}>
          Load more deployments ({deployments.length} of {list.data?.pages[0].total})
        </button>
      )}
    </div>
  );
}
