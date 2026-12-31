import { useEffect, useState } from "react";
import { Link, Navigate, useNavigate, useParams } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { ChevronRight, RefreshCw, RotateCcw, Trash2 } from "lucide-react";
import { toast } from "sonner";
import { cn } from "@/lib/utils";
import { useAuth } from "@/context/AuthContext";
import { providerForPool, useComputeProviders, usesWorkerRegistration } from "@/hooks/useComputeProviders";
import { getNode, deleteNode, type NodeView } from "@/services/nodeService";
import { getProvisioning, retryProvisioning } from "@/services/provisioningService";
import { AWSMetadataGrid } from "@/components/nodes/AWSMetadataGrid";
import ProvisioningStatus from "@/components/nodes/ProvisioningStatus";
import NodeShell from "@/components/nodes/NodeShell";
import NodeLogs from "@/components/nodes/NodeLogs";
import NodeMetrics from "@/components/nodes/NodeMetrics";

const buttonClass = "inline-flex h-9 items-center gap-2 rounded-md border border-border bg-card px-3 text-sm font-medium hover:bg-muted disabled:opacity-50";

export default function NodeDetail() {
  const { id: poolId, nid, "*": tab } = useParams();
  const backPath = `/dashboard/compute/pools/${poolId}`;
  const base = `${backPath}/nodes/${nid}`;
  const navigate = useNavigate();
  const { hasPermission } = useAuth();
  const catalog = useComputeProviders();
  const [retrying, setRetrying] = useState(false);
  const [deleting, setDeleting] = useState(false);

  // Refresh the inventory row as well as the job. A registered worker can
  // become ready without ever emitting a provisioning event.
  const details = useQuery({
    queryKey: ["node-detail", poolId, nid],
    queryFn: async () => {
      const [node, summary] = await Promise.all([getNode(nid!), getProvisioning(nid!)]);
      return { node, summary };
    },
    enabled: !!nid,
    retry: false,
    refetchInterval: ({ state: { data } }) => data && (
      !data.summary.terminal || (!data.summary.job_id && data.node.state === "provisioning") || data.node.terminating
    ) ? 3000 : false,
  });

  const missing = (details.error as { response?: { status?: number } } | null)?.response?.status === 404;
  useEffect(() => {
    if (missing) {
      toast.error("Node not found");
      navigate(backPath, { replace: true });
    }
  }, [missing, navigate, backPath]);

  if (details.isLoading) return <div className="p-10 text-center text-muted-foreground">Loading node…</div>;
  if (!details.data || missing) return (
    <div role="alert" className="p-10 text-center text-destructive">
      <p>Failed to load node details.</p>
      <button className="underline" onClick={() => void details.refetch()}>Retry</button>
    </div>
  );

  const { node, summary } = details.data;
  const provider = !catalog.isError ? providerForPool(catalog.data, node.provider ?? undefined) : undefined;
  const isAws = provider?.pool_mode === "aws";
  const hasWorker = isAws || usesWorkerRegistration(provider);
  // Worker logs use the control channel, independent of the provider API.
  const hasLogs = hasWorker || (provider?.pool_mode === "direct" && provider.capabilities.supports_log_streaming === true);
  const state = node.terminating ? "terminating" : node.state;

  async function handleRetry() {
    setRetrying(true);
    try {
      await retryProvisioning(node.id);
      toast.success("Provisioning restarted");
      await details.refetch();
    } catch (e: unknown) {
      const detail = (e as { response?: { data?: { detail?: string } } })?.response?.data?.detail;
      toast.error(detail || "Retry failed");
    } finally {
      setRetrying(false);
    }
  }

  async function handleDelete() {
    if (!window.confirm("Delete this node? This can also stop the underlying compute resource. This cannot be undone.")) return;
    setDeleting(true);
    try {
      const res = await deleteNode(node.id);
      toast.success(res.terminating ? "Node termination started" : "Node deleted");
      navigate(backPath);
    } catch (e: unknown) {
      const response = (e as { response?: { status?: number; data?: { detail?: string } } }).response;
      toast.error(response?.data?.detail || (response?.status === 409
        ? "Cannot delete: stop active deployments on this node first."
        : "Failed to delete node"));
    } finally {
      setDeleting(false);
    }
  }

  // Filtering the content and the link together also protects deep links.
  const tabs = [
    {
      id: "provisioning",
      label: "Provisioning Status",
      content: (
        <div className="space-y-4">
          <ProvisioningStatus summary={summary} attemptCount={summary.attempt_count} />
          {summary.error && summary.job_id && provider && hasPermission("deployment:create") && (
            <button data-testid="retry-provisioning-btn" onClick={handleRetry} disabled={retrying} className={buttonClass}>
              <RotateCcw className="h-4 w-4" />
              {retrying ? "Retrying…" : "Retry provisioning"}
            </button>
          )}
        </div>
      ),
    },
    {
      id: "instance-details", label: "Details",
      content: <NodeDetails node={node} />,
    },
    {
      id: "ec2", label: "EC2 Details", hidden: !isAws,
      content: summary.aws_metadata
        ? <AWSMetadataGrid metadata={summary.aws_metadata} />
        : <p className="text-sm text-muted-foreground">EC2 details not available yet.</p>,
    },
    {
      id: "metrics", label: "Metrics", hidden: !hasWorker,
      content: <NodeMetrics nodeId={node.id} nodeState={state} currentPhase={summary.current_phase} />,
    },
    {
      id: "shell", label: "Shell", hidden: !hasWorker || !hasPermission("node:shell"),
      content: <NodeShell key={node.id} nodeId={node.id} nodeState={state} currentPhase={summary.current_phase} />,
    },
    {
      id: "logs", label: "Logs", hidden: !hasLogs,
      content: <NodeLogs key={node.id} nodeId={node.id} poolMode={provider?.pool_mode} nodeState={state} />,
    },
  ].filter(item => !item.hidden);
  const current = tabs.find(item => item.id === tab);
  if (!current && catalog.isLoading) return <p>Loading node…</p>;
  if (!current) return <Navigate to={`${base}/${summary.phases.length || summary.error ? "provisioning" : "instance-details"}`} replace />;

  return (
    <div className="space-y-6 text-foreground">
      <div className="flex flex-wrap items-center gap-1 text-sm text-muted-foreground">
        <Link to="/dashboard/compute/pools" className="hover:text-foreground">Compute pools</Link>
        <ChevronRight className="h-4 w-4" />
        <Link to={backPath} className="hover:text-foreground">{poolId?.slice(0, 8)}</Link>
        <ChevronRight className="h-4 w-4" />
        <span className="font-medium text-foreground">{node.node_name || node.id.slice(0, 8)}</span>
      </div>
      <div className="flex flex-wrap items-end justify-between gap-4">
        <div>
          <h1 className="mb-2 break-all text-2xl font-semibold tracking-tight">{node.node_name || node.id}</h1>
          <div className="flex flex-wrap items-center gap-3 text-sm text-muted-foreground">
            <span className={cn("inline-flex items-center gap-1.5 capitalize",
              state === "ready" && "text-emerald-700 dark:text-emerald-400",
              state === "failed" && "text-destructive")}>
              <span className="h-1.5 w-1.5 rounded-full bg-current" />{state}
            </span>
            {node.provider && <span>{provider?.display_name ?? node.provider}</span>}
            {node.node_name && <span className="break-all font-mono text-xs">{node.id}</span>}
          </div>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <Link to={backPath} className={buttonClass}>← Back to pool</Link>
          <button onClick={() => void details.refetch()} className={buttonClass}>
            <RefreshCw className="h-4 w-4" /> Refresh
          </button>
          {hasPermission("deployment:delete") && (
            <button data-testid="delete-node-btn" onClick={handleDelete} disabled={deleting || state === "terminating"}
              className={cn(buttonClass, "text-destructive")}>
              <Trash2 className="h-4 w-4" />{deleting ? "Deleting…" : "Delete node"}
            </button>
          )}
        </div>
      </div>
      {catalog.isError && (
        <p role="alert" className="text-sm">Provider tools are unavailable. <button className="underline" onClick={() => void catalog.refetch()}>Retry</button></p>
      )}
      {details.isRefetchError && <p role="alert" className="text-sm text-destructive">Could not refresh node details. Showing the last update.</p>}
      <nav aria-label="Node" className="flex flex-wrap gap-x-5 border-b border-border">
        {tabs.map(item => (
          <Link key={item.id} to={`${base}/${item.id}`}
            aria-current={current.id === item.id ? "page" : undefined}
            className={cn("border-b-2 py-2 text-sm font-medium",
              current.id === item.id ? "border-foreground text-foreground" : "border-transparent text-muted-foreground hover:text-foreground")}>
            {item.label}
          </Link>
        ))}
      </nav>
      {current.content}
    </div>
  );
}

function NodeDetails({ node }: { node: NodeView }) {
  const instance = node.provider_instance_id;
  const rows = [
    ["Resource ID", instance?.startsWith("placeholder:") ? null : instance],
    ["GPUs", node.gpu_total],
    ["vCPUs", node.vcpu_total],
    ["Memory (GB)", node.ram_gb_total],
    ["Last heartbeat", node.last_heartbeat && new Date(node.last_heartbeat).toLocaleString()],
  ].filter(([, value]) => value != null && value !== "");
  if (!rows.length) return <p className="text-sm text-muted-foreground">No resource details reported yet.</p>;
  return (
    <dl className="divide-y rounded-md border border-border bg-card text-sm">
      {rows.map(([name, value]) => (
        <div key={name} className="flex flex-wrap justify-between gap-3 p-4">
          <dt className="text-muted-foreground">{name}</dt>
          <dd className="break-all font-mono">{value}</dd>
        </div>
      ))}
    </dl>
  );
}
