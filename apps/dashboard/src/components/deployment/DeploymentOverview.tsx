import { CheckCircle2, Loader2, AlertCircle, StopCircle, RefreshCcw, Copy, Database, Cpu, Clock, Activity, Gauge } from "lucide-react"
import { supportsChatFiles } from "@/lib/sandboxMedia"
import { audioTasks } from "@/lib/audioTasks"
import { toast } from "sonner"
import { cn } from "@/lib/utils"
import { useState } from "react"
import { INFERENCE_URL, api } from "@/lib/api"
import { useQuery } from "@tanstack/react-query"
import { Link } from "react-router-dom"
import { getPool } from "@/services/poolService"

interface DeploymentData {
    id?: string
    deployment_id?: string
    model_type?: string
    engine?: string
    state?: string
    status?: string
    workload_type?: string
    endpoint_url?: string
    gpu_per_replica?: number
    replicas?: number
    auto_replica_enabled?: boolean
    inference_model?: string
    created_at?: string
    model_name?: string
    provider?: string
    git_repo?: string
    training_script?: string
    pool_id?: string
    node_ids?: string[]
    target_node_id?: string | null
}

interface DeploymentOverviewProps {
    deployment: DeploymentData
}

interface DeploymentLog {
    created_at: string
    latency_ms: number | null
    tokens_per_second: number | null
    status_code: number
}

function formatMetricNumber(value: number | null, suffix = "") {
    if (value === null || Number.isNaN(value)) return "-"
    return `${value.toLocaleString(undefined, { maximumFractionDigits: 1 })}${suffix}`
}

function calculateP95(values: number[]): number | null {
    if (values.length === 0) return null
    const sorted = [...values].sort((a, b) => a - b)
    const index = Math.ceil(0.95 * sorted.length) - 1
    return sorted[Math.max(0, index)]
}

export default function DeploymentOverview({ deployment }: DeploymentOverviewProps) {
    const [showRawEndpoint, setShowRawEndpoint] = useState(false)
    const inferenceBaseUrl = new URL(INFERENCE_URL, window.location.origin).toString().replace(/\/$/, "")

    const deploymentId = deployment?.id || deployment?.deployment_id

    const isExternal = deployment.workload_type === "external"
    const isAudio = deployment.model_type === "audio_generation" || deployment.engine === "speaches"
    const isRerank = deployment.model_type === "rerank"
    const isEmbedding = !isRerank && (deployment.model_type === "embedding" || deployment.engine === "infinity" || deployment.engine === "tei")
    const isVideoGen = deployment?.model_type === "video_generation" || deployment?.workload_type === "video"
    const isImageGen = deployment?.model_type === "image_generation" || (deployment?.engine === "inferia-diffusion" && !isVideoGen)
    const state = (deployment?.state || deployment?.status || "Unknown").toUpperCase()
    const ready = state === "READY" || state === "RUNNING"
    const routes = isRerank ? ["rerank"]
        : isEmbedding ? ["embeddings"]
        : isAudio ? audioTasks(deployment.engine).map(task => task === "speech" ? "audio/speech" : "audio/transcriptions")
        : isVideoGen ? ["videos/generations"]
        : isImageGen ? ["images/generations"]
        : ["chat/completions"]

    // Resolve the pool name for the (clickable) Pool row; pool_id is present for
    // every non-external deployment. Falls back to the id if the fetch fails.
    const { data: poolInfo } = useQuery({
        queryKey: ["pool", deployment?.pool_id],
        enabled: !!deployment?.pool_id,
        staleTime: 60_000,
        queryFn: () => getPool(deployment!.pool_id!),
    })
    const nodeIds = (deployment?.node_ids && deployment.node_ids.length > 0)
        ? deployment.node_ids
        : (deployment?.target_node_id ? [deployment.target_node_id] : [])

    const { data: embeddingMetrics, isLoading: loadingLogMetrics } = useQuery({
        queryKey: ["deployment-overview-metrics", deploymentId],
        enabled: !!deploymentId && isEmbedding,
        queryFn: async () => {
            const { data } = await api.get<DeploymentLog[]>(`/management/deployments/${deploymentId}/logs`)
            const logs = data || []

            if (logs.length === 0) {
                return {
                    requestCount: 0,
                    avgLatency: null as number | null,
                    p95Latency: null as number | null,
                    avgTokensPerSecond: null as number | null,
                }
            }

            const latencies = logs
                .map((log) => log.latency_ms)
                .filter((value): value is number => value !== null && value >= 0)

            const tokensPerSecond = logs
                .map((log) => log.tokens_per_second)
                .filter((value): value is number => value !== null && value >= 0)

            const avgLatency = latencies.length > 0 ? latencies.reduce((sum, value) => sum + value, 0) / latencies.length : null
            const p95Latency = calculateP95(latencies)
            const avgTokensPerSecond = tokensPerSecond.length > 0 ? tokensPerSecond.reduce((sum, value) => sum + value, 0) / tokensPerSecond.length : null

            return {
                requestCount: logs.length,
                avgLatency,
                p95Latency,
                avgTokensPerSecond,
            }
        },
        staleTime: 60 * 1000,
    })

    if (!deployment) return null

    const tryModel = ready && deploymentId && deployment.workload_type !== "training" && (
        <div className="flex flex-wrap gap-4 self-center text-sm font-medium text-primary">
            <Link className="hover:underline" to={`/dashboard/sandbox?deployment=${encodeURIComponent(deploymentId)}`}>
                Open in Sandbox
            </Link>
            {isAudio && <Link className="hover:underline" to="/dashboard/multi-model">Open Multi-model</Link>}
        </div>
    )

    return (
        <div className="space-y-6">
            {isExternal ? (
                <section className="flex flex-wrap items-center justify-between gap-4 border bg-card p-5">
                    <div className="max-w-xl">
                        <h3 className="font-semibold">External endpoint</h3>
                        <p className="mt-1 text-sm text-muted-foreground">
                            The server owner manages GPUs and scaling. Disabling access here leaves the server running and charges may continue.
                        </p>
                    </div>
                    {tryModel}
                </section>
            ) : (
                <div className="bg-card rounded-lg border shadow-sm p-6">
                    <div className="flex items-center justify-between mb-6">
                        <h3 className="font-mono text-sm font-bold uppercase tracking-wider">Status Overview</h3>
                        {isEmbedding && (
                            <span className="flex items-center gap-2 px-3 py-1 rounded-full bg-purple-100 text-purple-700 text-xs font-medium border border-purple-200">
                                <Database className="w-3 h-3" />
                                Embedding Model
                            </span>
                        )}
                        {isImageGen && (
                            <span className="flex items-center gap-2 px-3 py-1 rounded-full bg-pink-100 text-pink-700 text-xs font-medium border border-pink-200 dark:bg-pink-900/20 dark:text-pink-400 dark:border-pink-800">
                                🎨
                                Image Generation
                            </span>
                        )}
                        {isVideoGen && (
                            <span className="flex items-center gap-2 px-3 py-1 rounded-full bg-purple-100 text-purple-700 text-xs font-medium border border-purple-200 dark:bg-purple-900/20 dark:text-purple-400 dark:border-purple-800">
                                🎬
                                Video Generation
                            </span>
                        )}
                    </div>
                    <div className="grid grid-cols-2 md:grid-cols-4 gap-8">
                        <div>
                            <div className="text-xs text-muted-foreground font-mono mb-2 uppercase">Status</div>
                            <div className={cn(
                                "flex items-center gap-2 font-medium",
                                (state === "READY" || state === "RUNNING") ? "text-green-600 dark:text-green-500" :
                                    state === "STOPPED" ? "text-muted-foreground" :
                                        state === "FAILED" ? "text-red-600" :
                                            state === "RETRYING" ? "text-amber-600 dark:text-amber-500" :
                                                "text-yellow-600"
                            )}>
                                {(state === "READY" || state === "RUNNING") ? <CheckCircle2 className="w-5 h-5" /> :
                                    state === "STOPPED" || state === "TERMINATED" ? <StopCircle className="w-5 h-5" /> :
                                        state === "FAILED" ? <AlertCircle className="w-5 h-5" /> :
                                            state === "RETRYING" ? <RefreshCcw className="w-5 h-5 animate-spin" /> :
                                                <Loader2 className="w-5 h-5 animate-spin" />}
                                {state}
                            </div>
                        </div>
                        <div>
                            <div className="text-xs text-muted-foreground font-mono mb-2 uppercase">Replicas</div>
                            <div className="text-lg font-medium">{deployment.auto_replica_enabled ? "Autoscaled" : deployment.replicas ?? "—"}</div>
                        </div>
                        <div>
                            <div className="text-xs text-muted-foreground font-mono mb-2 uppercase">Engine</div>
                            <div className="text-lg font-medium">{deployment.engine || "—"}</div>
                        </div>
                        {tryModel}
                    </div>
                </div>
            )}

            {isEmbedding && (
                <div className="bg-card rounded-lg border shadow-sm p-6">
                    <div className="flex items-center justify-between mb-6">
                        <h3 className="font-mono text-sm font-bold uppercase tracking-wider">Embedding Metrics Snapshot</h3>
                    </div>

                    {loadingLogMetrics ? (
                        <div className="flex items-center gap-2 text-sm text-muted-foreground">
                            <Loader2 className="w-4 h-4 animate-spin" />
                            Loading metrics...
                        </div>
                    ) : (
                        <div className="grid grid-cols-2 md:grid-cols-4 gap-4">
                            <div className="rounded-lg border p-4 bg-muted/20">
                                <div className="text-xs uppercase tracking-wider text-muted-foreground mb-1 inline-flex items-center gap-1">
                                    <Activity className="w-3.5 h-3.5" /> Recent Requests
                                </div>
                                <div className="text-xl font-semibold">{embeddingMetrics?.requestCount ?? 0}</div>
                            </div>
                            <div className="rounded-lg border p-4 bg-muted/20">
                                <div className="text-xs uppercase tracking-wider text-muted-foreground mb-1 inline-flex items-center gap-1">
                                    <Clock className="w-3.5 h-3.5" /> Avg Latency
                                </div>
                                <div className="text-xl font-semibold">{formatMetricNumber(embeddingMetrics?.avgLatency ?? null, " ms")}</div>
                            </div>
                            <div className="rounded-lg border p-4 bg-muted/20">
                                <div className="text-xs uppercase tracking-wider text-muted-foreground mb-1 inline-flex items-center gap-1">
                                    <Gauge className="w-3.5 h-3.5" /> P95 Latency
                                </div>
                                <div className="text-xl font-semibold">{formatMetricNumber(embeddingMetrics?.p95Latency ?? null, " ms")}</div>
                            </div>
                            <div className="rounded-lg border p-4 bg-muted/20">
                                <div className="text-xs uppercase tracking-wider text-muted-foreground mb-1 inline-flex items-center gap-1">
                                    <Cpu className="w-3.5 h-3.5" /> Avg Throughput
                                </div>
                                <div className="text-xl font-semibold">{formatMetricNumber(embeddingMetrics?.avgTokensPerSecond ?? null, " tok/s")}</div>
                            </div>
                        </div>
                    )}
                </div>
            )}

            <div className="bg-card rounded-lg border shadow-sm p-6">
                <h3 className="font-mono text-sm font-bold uppercase tracking-wider mb-6">Deployment Information</h3>
                <div className="grid grid-cols-1 md:grid-cols-2 gap-8">
                    <div className="space-y-6">
                        {deployment.created_at && (
                            <div>
                                <div className="text-xs text-muted-foreground font-mono mb-1">Created</div>
                                <div className="font-mono text-sm">{new Date(deployment.created_at).toLocaleString()}</div>
                            </div>
                        )}
                        <div>
                            <div className="text-xs text-muted-foreground font-mono mb-1">Model</div>
                            <div className="font-mono text-sm break-all">{deployment.inference_model || deployment.model_name || "—"}</div>
                        </div>
                        {deployment?.pool_id && (
                            <div>
                                <div className="text-xs text-muted-foreground font-mono mb-1">Pool</div>
                                <Link
                                    to={`/dashboard/compute/pools/${deployment.pool_id}`}
                                    className="font-mono text-sm text-ember-600 hover:underline break-all"
                                >
                                    {poolInfo?.pool_name ?? deployment.pool_id}
                                </Link>
                            </div>
                        )}
                    </div>
                    <div className="space-y-6">
                        <div>
                            <div className="text-xs text-muted-foreground font-mono mb-1">Deployment ID</div>
                            <div className="font-mono text-sm break-all">{deploymentId || "—"}</div>
                        </div>
                        {deployment?.pool_id && nodeIds.length > 0 && (
                            <div>
                                <div className="text-xs text-muted-foreground font-mono mb-1">
                                    Node{nodeIds.length > 1 ? "s" : ""}
                                </div>
                                <div className="space-y-1">
                                    {nodeIds.map((nid) => (
                                        <Link
                                            key={nid}
                                            to={`/dashboard/compute/pools/${deployment.pool_id}/nodes/${nid}`}
                                            className="block font-mono text-sm text-ember-600 hover:underline break-all"
                                        >
                                            {nid}
                                        </Link>
                                    ))}
                                </div>
                            </div>
                        )}
                    </div>
                </div>

                <div className="mt-8 pt-8 border-t">
                    {deployment.workload_type === "training" ? (
                        <>
                            <div className="flex items-center justify-between mb-4">
                                <div>
                                    <div className="text-xs text-muted-foreground font-mono mb-1 uppercase tracking-wider">Training Monitor</div>
                                    <p className="text-sm text-muted-foreground">Access TensorBoard or training logs directly.</p>
                                </div>
                                {ready && deployment.endpoint_url && (
                                    <span className="px-2 py-1 rounded bg-green-100 text-green-700 text-xs font-mono border border-green-200">Active</span>
                                )}
                            </div>
                            <div className="bg-muted p-4 rounded-lg border font-mono text-sm flex justify-between items-center">
                                <div className="flex flex-col gap-1">
                                    <span className="text-muted-foreground text-xs uppercase">TensorBoard URL</span>
                                    {deployment.endpoint_url ? (
                                        <a href={deployment.endpoint_url} target="_blank" rel="noopener noreferrer" className="text-ember-600 hover:underline break-all">
                                            {deployment.endpoint_url}
                                        </a>
                                    ) : (
                                        <div className="flex items-center gap-2 text-muted-foreground">
                                            <Loader2 className="w-3 h-3 animate-spin" />
                                            <span className="text-xs italic">Waiting for TensorBoard...</span>
                                        </div>
                                    )}
                                </div>
                                {deployment.endpoint_url && (
                                    <a
                                        href={deployment.endpoint_url}
                                        target="_blank"
                                        rel="noopener noreferrer"
                                        className="ml-4 px-4 py-2 bg-ember-600 text-white rounded-md text-xs font-medium hover:bg-ember-700 transition-colors shrink-0"
                                    >
                                        Open Board
                                    </a>
                                )}
                            </div>

                            <div className="mt-6 grid md:grid-cols-2 gap-6">
                                <div>
                                    <div className="text-xs text-muted-foreground font-mono mb-1 uppercase">Git Repository</div>
                                    <div className="p-3 bg-muted rounded border text-sm font-mono break-all">{deployment.git_repo || "N/A"}</div>
                                </div>
                                <div>
                                    <div className="text-xs text-muted-foreground font-mono mb-1 uppercase">Training Command</div>
                                    <div className="p-3 bg-muted rounded border text-sm font-mono break-all overflow-x-auto whitespace-pre-wrap">{deployment.training_script || "N/A"}</div>
                                </div>
                            </div>
                        </>
                    ) : (
                        <>
                            <h3 className="text-base font-semibold">Application API</h3>
                            <p className="mt-1 mb-3 text-sm text-muted-foreground">
                                {isAudio && routes.length > 1 ? "Choose the audio route your model supports. " : ""}
                                Use a workspace API key{deployment.model_name && (
                                    <> and set <code>model</code> to <code className="break-all text-foreground">{deployment.model_name}</code></>
                                )}. InferiaLLM checks access and records usage.
                            </p>
                            {routes.map(route => (
                                <EndpointAddress key={route} label={`${route} endpoint`}
                                    url={`${inferenceBaseUrl}/v1/${route}`} />
                            ))}
                            {supportsChatFiles(deployment) && (
                                <details className="mt-4 text-sm">
                                    <summary className="cursor-pointer font-medium">Read text from images (OCR)</summary>
                                    <p className="my-2 text-muted-foreground">Requires a vision model. Send one PNG or JPEG as a base64 image with the model name.</p>
                                    <EndpointAddress label="OCR endpoint" url={`${inferenceBaseUrl}/v1/ocr`} />
                                </details>
                            )}
                            {isRerank && <p className="mt-3 text-sm text-muted-foreground">
                                Send a query and a list of documents. Each result identifies the original document by its zero-based index.
                            </p>}
                            {isVideoGen && (
                                <p className="mt-3 break-words text-sm text-muted-foreground">
                                    For a queued video, use the returned ID and the same key to check progress.{" "}
                                    <code className="break-all">GET {inferenceBaseUrl}/v1/videos/{"{id}"}?model={encodeURIComponent(deployment.model_name || "")}</code>
                                </p>
                            )}
                            {deployment.endpoint_url && (
                                <div className="mt-6 border-t pt-4">
                                    <button type="button" aria-expanded={showRawEndpoint}
                                        className="text-sm font-medium underline underline-offset-4"
                                        onClick={() => setShowRawEndpoint(!showRawEndpoint)}>
                                        {showRawEndpoint ? "Hide" : "Show"} private server address
                                    </button>
                                    {showRawEndpoint && (
                                        <>
                                            <p className="my-2 text-sm text-muted-foreground">
                                                InferiaLLM forwards requests here. Direct calls bypass its access checks and usage tracking.
                                                Keep this address private.
                                            </p>
                                            <EndpointAddress label="private server address" url={deployment.endpoint_url} />
                                        </>
                                    )}
                                </div>
                            )}
                            {isEmbedding && !isExternal && (
                                <div className="mt-6 grid md:grid-cols-2 gap-6">
                                    <div>
                                        <div className="text-xs text-muted-foreground font-mono mb-1 uppercase">Embedding Engine</div>
                                        <div className="flex items-center gap-2 p-3 bg-muted rounded border">
                                            <Cpu className="w-4 h-4 text-purple-500" />
                                            <span className="font-mono text-sm">{deployment.engine || "—"}</span>
                                        </div>
                                    </div>
                                    <div>
                                        <div className="text-xs text-muted-foreground font-mono mb-1 uppercase">Model Type</div>
                                        <div className="flex items-center gap-2 p-3 bg-muted rounded border">
                                            <Database className="w-4 h-4 text-purple-500" />
                                            <span className="font-mono text-sm">Embedding{deployment.gpu_per_replica == null ? "" : deployment.gpu_per_replica > 0 ? " (GPU)" : " (CPU)"}</span>
                                        </div>
                                    </div>
                                </div>
                            )}
                        </>
                    )}
                </div>
            </div>
        </div>
    )
}

function EndpointAddress({ url, label }: { url: string; label: string }) {
    return (
        <div className="mt-2 flex items-center justify-between gap-3 border bg-muted px-4 py-2">
            <code className="break-all text-sm">{url}</code>
            <button type="button" aria-label={`Copy ${label}`}
                className="shrink-0 p-2 text-muted-foreground hover:bg-accent"
                onClick={async () => {
                    try {
                        await navigator.clipboard.writeText(url)
                        toast.success("Address copied")
                    } catch {
                        toast.error("Could not copy the address")
                    }
                }}>
                <Copy aria-hidden className="h-4 w-4" />
            </button>
        </div>
    )
}
