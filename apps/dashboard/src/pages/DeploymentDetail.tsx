import { useMemo, useState } from "react"
import { useQuery } from "@tanstack/react-query"
import { useNavigate, useParams, useSearchParams } from "react-router-dom"
import { computeApi } from "@/lib/api"
import { Trash2, Play, Square, RefreshCcw, AlertTriangle } from "lucide-react"
import { cn } from "@/lib/utils"
import InferenceLogs from "@/components/InferenceLogs"
import TrainingLogs from "@/components/deployment/TrainingLogs"
import DeploymentOverview from "@/components/deployment/DeploymentOverview"
import DeploymentRateLimit from "@/components/deployment/DeploymentRateLimit"
import TerminalLogs from "@/components/deployment/TerminalLogs"
import DeploymentConfig, { type DeploymentConfiguration } from "@/components/deployment/DeploymentConfig"
import DeploymentMetrics from "@/components/deployment/DeploymentMetrics"
import { toast } from "sonner"
import { providerForPool, useComputeProviders } from "@/hooks/useComputeProviders"
import { LoadingScreen } from "@/components/ui/LoadingScreen"
import { useAuth } from "@/context/AuthContext"

type TabType = "overview" | "logs" | "terminal" | "rate_limit" | "config" | "metrics"
type ActionModalType = "start" | "stop" | "delete" | null
const endpointActions = {
  start: { label: "Enable", message: "InferiaLLM will forward requests to the external server again." },
  stop: { label: "Disable", message: "InferiaLLM will stop forwarding requests. The external server keeps running and charges may continue." },
  delete: { label: "Delete", message: "This removes the connection from InferiaLLM. The external server and its billing are unchanged." },
}

type DeploymentData = {
  id?: string;
  deployment_id?: string;
  model_name?: string;
  provider?: string;
  pool_id?: string;
  target_node_id?: string;
  endpoint_url?: string;
  workload_type?: string;
  git_repo?: string;
  training_script?: string;
  dataset_url?: string;
  engine?: string;
  state?: string;
  status?: string;
  model_type?: string;
  replicas?: number;
  inference_model?: string;
  configuration?: DeploymentConfiguration;
  error_message?: string | null;
  auto_replica_enabled?: boolean;
  tokens_per_second_threshold?: number | null;
}

export default function DeploymentDetail() {
  const { id } = useParams<{ id: string }>()
  if (!id) return <p role="alert">Deployment not found</p>
  return <DeploymentPage key={id} id={id} />
}

function DeploymentPage({ id }: { id: string }) {
  const navigate = useNavigate()
  const [searchParams, setSearchParams] = useSearchParams()
  const { user, hasPermission } = useAuth()
  const canUpdateDeployment = hasPermission("deployment:update")
  const canDeleteDeployment = hasPermission("deployment:delete")

  const [actionModal, setActionModal] = useState<ActionModalType>(null)
  const [pending, setPending] = useState<ActionModalType>(null)
  const status = useQuery<DeploymentData>({
    queryKey: ["deployment-status", user?.org_id, id],
    gcTime: 0,
    retry: false,
    refetchOnWindowFocus: false,
    refetchInterval: query => query.state.data?.state === "PENDING_NODE" && !pending ? 5000 : false,
    queryFn: async ({ signal }) => {
      const { data } = await computeApi.get(`/deployment/status/${encodeURIComponent(id)}`, { signal })
      if (data?.deployment_id !== id || typeof data.state !== "string" || !data.state.trim()) {
        throw new Error("Invalid deployment status")
      }
      const config = data.configuration
      return {
        ...data,
        id,
        provider: data.pool_provider || data.provider,
        model_type: data.model_type || config?.model_type || config?.config?.model_type,
        endpoint_url: data.endpoint,
        workload_type: config?.workload_type || (config?.git_repo ? "training" : "inference"),
        git_repo: config?.git_repo,
        training_script: config?.training_script,
        dataset_url: config?.dataset_url,
        target_node_id: data.target_node_id ?? undefined,
      }
    },
  })
  const deployment = status.data
  const isExternal = deployment?.workload_type === "external"
  const providerId = deployment?.provider?.toLowerCase()
  const { data: providers } = useComputeProviders(!!providerId)
  const provider = providerForPool(providers, providerId)
  // The stream route joins the deployment to its pool. A direct provider
  // needs a log adapter. Other pool types stream through a worker channel.
  const supportsTerminal = !!deployment?.pool_id && !!provider &&
    (provider.pool_mode !== "direct" || provider.capabilities.supports_log_streaming === true)
  const refresh = () => void status.refetch()

  const deploymentState = (deployment?.state || deployment?.status || "").toUpperCase()
  const isRunning = !["STOPPED", "TERMINATED", "FAILED", "UNKNOWN"].includes(deploymentState)
  const isTraining = deployment?.workload_type === "training"
  const isEmbedding = deployment?.model_type === "embedding" || deployment?.engine === "infinity" || deployment?.engine === "tei"
  const isVideoGen = deployment?.model_type === "video_generation" || deployment?.workload_type === "video"
  const isImageGen = deployment?.model_type === "image_generation" || (deployment?.engine === "inferia-diffusion" && !isVideoGen)

  const tabs = useMemo(() => {
    const logLabel = isTraining ? "Training Logs" : isEmbedding ? "Embedding Logs" : isImageGen ? "Image Gen Logs" : isVideoGen ? "Video Gen Logs" : "Inference Logs"
    const list: { id: TabType; label: string }[] = [{ id: "overview", label: "Overview" }, { id: "logs", label: logLabel }, { id: "metrics", label: "Metrics" }, { id: "terminal", label: "Terminal Logs" }, { id: "rate_limit", label: "Rate Limits" }, { id: "config", label: "Configuration" }];
    return list.filter(({ id }) => {
      if (isExternal) return id === "overview" || id === "logs" || id === "rate_limit"
      return id !== "terminal" || supportsTerminal
    })
  }, [isEmbedding, isTraining, isImageGen, isVideoGen, supportsTerminal, isExternal])

  const activeTab: TabType = (tabs.find(t => t.id === searchParams.get("tab"))?.id || "overview") as TabType;

  const handleAction = async (action: ActionModalType) => {
    if (!id) return
    if ((action === "start" || action === "stop") && !canUpdateDeployment) {
      toast.error("You don't have permission to update deployments")
      return
    }
    if (action === "delete" && !canDeleteDeployment) {
      toast.error("You don't have permission to delete deployments")
      return
    }
    setPending(action)
    try {
      if (action === "start") await computeApi.post("/deployment/start", { deployment_id: id })
      else if (action === "stop") await computeApi.post("/deployment/terminate", { deployment_id: id })
      else if (action === "delete") {
        await computeApi.delete(`/deployment/delete/${encodeURIComponent(id)}`)
        navigate("/dashboard/deployments")
        return
      }
      toast.success(isExternal
        ? (action === "start" ? "Endpoint enabled" : "Endpoint disabled")
        : (action === "start" ? "Deployment start requested" : "Deployment stop requested"))
      await status.refetch()
    } catch (error) {
      const detail = (error as { response?: { data?: { detail?: unknown } } })?.response?.data?.detail
      toast.error(typeof detail === "string" ? detail : `Failed to ${action} deployment`)
    } finally {
      setPending(null)
    }
  }

  if (status.isPending) return <LoadingScreen message="Loading deployment details..." />
  if (status.isError || !deployment) {
    const missing = (status.error as { response?: { status?: number } } | null)?.response?.status === 404
    return (
      <div role="alert" className="space-y-3 p-8 text-center text-sm">
        <p>{missing ? "Deployment not found" : "Could not load deployment status."}</p>
        {!missing && <button className="console-button" disabled={status.isFetching} onClick={refresh}>Retry</button>}
      </div>
    )
  }

  return (
    <div className="min-w-0 space-y-6">
      <DeploymentHeader
        deployment={deployment}
        providerName={provider?.display_name ?? deployment?.provider}
        isRunning={isRunning}
        canUpdateDeployment={canUpdateDeployment}
        canDeleteDeployment={canDeleteDeployment}
        processing={status.isFetching || !!pending}
        deleting={pending === "delete"}
        onRefresh={refresh}
        onAction={setActionModal}
      />

      {deploymentState === "PENDING_NODE" && (
        <div className="space-y-3">
          <div className="inline-block px-2 py-0.5 rounded text-xs bg-amber-100 text-amber-800">
            Provisioning compute…
          </div>
          <p className="text-sm text-muted-foreground">
            Waiting for compute capacity. This page refreshes automatically.
          </p>
          {deployment?.target_node_id && (
            <p className="text-xs text-muted-foreground font-mono">
              Target node: {deployment.target_node_id}
            </p>
          )}
        </div>
      )}

      {deploymentState === "FAILED" && deployment?.error_message && (
        <div className="flex items-start gap-3 p-4 rounded-xl border border-red-200 dark:border-red-900/50 bg-red-50 dark:bg-red-950/30 text-red-800 dark:text-red-300">
          <AlertTriangle className="w-5 h-5 mt-0.5 shrink-0 text-red-500" />
          <div>
            <h3 className="font-semibold text-sm">Deployment Failed</h3>
            <p className="text-sm mt-0.5 text-red-700 dark:text-red-400">{deployment.error_message}</p>
          </div>
        </div>
      )}

      <div className="flex flex-wrap gap-1 border-b pb-0">
        {tabs.map((tab) => (
          <button key={tab.id} onClick={() => setSearchParams({ tab: tab.id })} className={cn("px-4 py-2 text-sm font-medium border-b-2 transition-colors", activeTab === tab.id ? "border-primary text-primary bg-muted/20 rounded-t-lg" : "border-transparent text-muted-foreground hover:text-foreground hover:bg-muted/10 rounded-t-lg")}>
            {tab.label}
          </button>
        ))}
      </div>

      <TabContent activeTab={activeTab} deployment={deployment} fetchDeployment={refresh} />

      {actionModal && <ActionModal type={actionModal} isExternal={isExternal} onCancel={() => setActionModal(null)} onConfirm={() => { handleAction(actionModal); setActionModal(null); }} />}
    </div>
  )
}

function DeploymentHeader({
  deployment,
  providerName,
  isRunning,
  canUpdateDeployment,
  canDeleteDeployment,
  processing,
  deleting,
  onRefresh,
  onAction,
}: {
  deployment: DeploymentData;
  providerName?: string;
  isRunning: boolean;
  canUpdateDeployment: boolean;
  canDeleteDeployment: boolean;
  processing: boolean;
  deleting: boolean;
  onRefresh: () => void;
  onAction: (a: ActionModalType) => void;
}) {
  const state = (deployment.state || deployment.status || "").toUpperCase()
  const ready = state === "RUNNING" || state === "READY"
  const isExternal = deployment.workload_type === "external"
  return (
    <div className="flex flex-wrap items-center justify-between gap-3">
      <div className="min-w-0">
        <h1 className="text-3xl font-bold tracking-tight mb-2 [overflow-wrap:anywhere]">{deployment.model_name || "Deployment"}</h1>
        <div className="flex flex-wrap items-center gap-2">
          {!isExternal && providerName && (
            <>
              <span className="text-muted-foreground text-sm">Provider</span>
              <span className="px-2 py-0.5 rounded-md bg-muted text-xs font-medium tracking-wide">{providerName}</span>
            </>
          )}
          {isExternal ? (
            <span className="border px-2 py-0.5 text-xs font-medium">
              {ready ? "Enabled" : state === "STOPPED" || state === "TERMINATED" ? "Disabled" : state}
            </span>
          ) : (
            <div className={cn("flex items-center gap-1.5 px-2 py-0.5 rounded-md text-xs font-medium uppercase tracking-wider border", !ready && isRunning ? "bg-amber-500/10 text-amber-500 border-amber-500/20" : ready ? "bg-green-500/10 text-green-500 border-green-500/20" : "bg-red-500/10 text-red-500 border-red-500/20")}>
              <div className={cn("w-1.5 h-1.5 rounded-full", !ready && isRunning ? "bg-amber-500 animate-pulse" : ready ? "bg-green-500" : "bg-red-500")} />
              {state}
            </div>
          )}
        </div>
      </div>
      <div className="flex flex-wrap items-center gap-2">
        <button onClick={onRefresh} disabled={processing} className="px-4 py-1.5 bg-card border border-border text-foreground dark:text-cream/70 rounded-md text-sm font-medium hover:bg-muted dark:hover:bg-card flex items-center gap-2 disabled:opacity-50 transition-colors"><RefreshCcw className={cn("w-4 h-4", processing && "animate-spin")} /> {processing ? "..." : "Refresh"}</button>
        {isRunning ? (
          canUpdateDeployment && (
            <button onClick={() => onAction('stop')} disabled={processing} className="px-4 py-1.5 bg-card border border-amber-500/20 text-amber-600 dark:text-amber-500 rounded-md text-sm font-medium hover:bg-amber-50 dark:hover:bg-amber-500/10 flex items-center gap-2 disabled:opacity-50 transition-colors"><Square className="w-4 h-4" /> {isExternal ? endpointActions.stop.label : "Stop"}</button>
          )
        ) : (
          <div className="flex gap-2">
            {canUpdateDeployment && (
              <button onClick={() => onAction('start')} disabled={processing} className="px-5 py-1.5 bg-ember-600 text-white rounded-md text-sm font-semibold hover:bg-ember-500 flex items-center gap-2 disabled:opacity-50"><Play className="w-4 h-4 fill-current" /> {isExternal ? endpointActions.start.label : "Start"}</button>
            )}
            {canDeleteDeployment && (
              <button onClick={() => onAction('delete')} disabled={deleting} className="px-4 py-1.5 bg-card border border-red-500/20 text-red-600 dark:text-red-400 rounded-md text-sm font-medium hover:bg-red-50 dark:hover:bg-red-500/10 flex items-center gap-2 disabled:opacity-50 transition-colors"><Trash2 className="w-4 h-4" /> Delete</button>
            )}
          </div>
        )}
      </div>
    </div>
  );
}

function TabContent({ activeTab, deployment, fetchDeployment }: { activeTab: TabType; deployment: DeploymentData; fetchDeployment: () => void }) {
  const id = deployment.id || deployment.deployment_id;
  if (!id) return null;
  const isTraining = deployment.workload_type === "training"
  const isEmbedding = deployment.model_type === "embedding" || deployment.engine === "infinity" || deployment.engine === "tei"
  const isVideoGen = deployment.model_type === "video_generation" || deployment.workload_type === "video"
  const isImageGen = deployment.model_type === "image_generation" || (deployment.engine === "inferia-diffusion" && !isVideoGen)

  switch (activeTab) {
    case "overview": return <DeploymentOverview deployment={deployment} />;
    case "logs": return (
      <div className="bg-card rounded-xl border shadow-sm p-6">
        <h3 className="text-lg font-medium mb-6">{isTraining ? "Training Logs" : isEmbedding ? "Embedding Logs" : isImageGen ? "Image Gen Logs" : isVideoGen ? "Video Gen Logs" : "Inference Logs"}</h3>
        {isTraining ? <TrainingLogs deploymentId={id} /> : <InferenceLogs deploymentId={id} />}
      </div>
    );
    case "metrics": return <DeploymentMetrics deploymentId={id} deployment={deployment} />;
    case "terminal": return <TerminalLogs deploymentId={id} />;
    case "config": return <DeploymentConfig deployment={deployment} onUpdate={fetchDeployment} />;
    case "rate_limit": return <DeploymentRateLimit deploymentId={id} />;
    default: return null;
  }
}

function ActionModal({ type, isExternal, onCancel, onConfirm }: { type: NonNullable<ActionModalType>; isExternal: boolean; onCancel: () => void; onConfirm: () => void }) {
  const action = isExternal ? endpointActions[type] : {
    label: type === "delete" ? "Delete" : type === "stop" ? "Stop" : "Start",
    message: type === "delete" ? "This permanently removes the deployment and cannot be undone." : type === "stop" ? "Traffic will stop until you start the deployment again." : "The deployment will be scheduled to start.",
  }
  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/50 backdrop-blur-sm p-4">
      <div role="dialog" aria-modal="true" aria-labelledby="deployment-action" className="w-full max-w-md rounded-xl border bg-background shadow-xl p-5">
        <div className="flex items-start gap-3">
          <div className="mt-0.5 rounded-full bg-amber-500/10 p-2"><AlertTriangle className="h-5 w-5 text-amber-500" /></div>
          <div>
            <h3 id="deployment-action" className="text-base font-semibold">{action.label} {isExternal ? "endpoint" : "deployment"}?</h3>
            <p className="mt-1 text-sm text-muted-foreground">{action.message}</p>
          </div>
        </div>
        <div className="mt-5 flex items-center justify-end gap-2">
          <button type="button" onClick={onCancel} className="px-3 py-1.5 text-sm rounded-md border hover:bg-muted">Cancel</button>
          <button type="button" onClick={onConfirm} className={cn("px-3 py-1.5 text-sm rounded-md text-white", type === "delete" ? "bg-red-600 hover:bg-red-700" : "bg-ember-600 hover:bg-ember-700")}>{action.label}</button>
        </div>
      </div>
    </div>
  );
}
