import { InfoHint } from "@/components/ui/info-hint";
import { Select } from "@/components/ui/select";
import { useReducer } from "react"
import { Check, ChevronRight, Search } from "lucide-react"
import { toast } from "sonner"
import { useNavigate, Link, useSearchParams } from "react-router-dom"
import { cn } from "@/lib/utils"
import { useAuth } from "@/context/AuthContext"
import { computeApi } from "@/lib/api"
import { useQuery } from "@tanstack/react-query"
import { ConfigService } from "@/services/configService"
import { useInstanceCatalog, type InstanceType } from "@/hooks/useInstanceCatalog"
import { InstanceDropdown } from "@/components/compute/InstanceDropdown"
import { hasCredentialEditor, isConfigured, useComputeProviders, usesWorkerRegistration } from "@/hooks/useComputeProviders"
import { poolRequest, validNodeLimit, type ComputeResource, getOnlineNodeCount, sortResourcesByAvailability, type SortByValue } from "./poolRequest"

// Use only for the AWS adapter when live region discovery is unavailable.
const awsRegions = [
    { id: "us-east-1", name: "N. Virginia (us-east-1)", available: true },
    { id: "us-east-2", name: "Ohio (us-east-2)", available: true },
    { id: "us-west-1", name: "N. California (us-west-1)", available: true },
    { id: "us-west-2", name: "Oregon (us-west-2)", available: true },
    { id: "eu-west-1", name: "Ireland (eu-west-1)", available: true },
    { id: "eu-west-2", name: "London (eu-west-2)", available: true },
    { id: "eu-central-1", name: "Frankfurt (eu-central-1)", available: true },
    { id: "ap-south-1", name: "Mumbai (ap-south-1)", available: true },
    { id: "ap-southeast-1", name: "Singapore (ap-southeast-1)", available: true },
    { id: "ap-southeast-2", name: "Sydney (ap-southeast-2)", available: true },
    { id: "ap-northeast-1", name: "Tokyo (ap-northeast-1)", available: true },
    { id: "ca-central-1", name: "Canada (ca-central-1)", available: true },
]

function catalogRowToSelectedResource(inst: InstanceType) {
    return {
        gpu_type: inst.gpu_model || "(none)",
        gpu_count: inst.gpu_count,
        gpu_memory_gb: inst.gpu_ram_gb,
        vcpu: inst.vcpu,
        ram_gb: inst.ram_gb,
        price_per_hour: inst.price_per_hour,
        provider_resource_id: inst.name,
    };
}

interface NewPoolState {
    step: number;
    selectedProvider: string;
    selectedResource: ComputeResource | null;
    poolName: string;
    isCreating: boolean;
    searchQuery: string;
    minVram: number;
    sortBy: SortByValue;
    gpuVendorFilter: string;
    selectedRegion: string;
    maxNodes: string;
    gpuCount: number;
}

type NewPoolAction =
    | { type: "SET_STEP"; payload: number }
    | { type: "SET_PROVIDER"; payload: string }
    | { type: "SET_RESOURCE"; payload: ComputeResource }
    | { type: "SET_POOL_NAME"; payload: string }
    | { type: "SET_CREATING"; payload: boolean }
    | { type: "SET_SEARCH"; payload: string }
    | { type: "SET_VRAM"; payload: number }
    | { type: "SET_SORT"; payload: SortByValue }
    | { type: "SET_REGION"; payload: string }
    | { type: "SET_MAX_NODES"; payload: string }
    | { type: "SET_GPU_COUNT"; payload: number }
    | { type: "SET_GPU_VENDOR_FILTER"; payload: NewPoolState["gpuVendorFilter"] };

const initialState: NewPoolState = {
    step: 1,
    selectedProvider: "",
    selectedResource: null,
    poolName: "",
    isCreating: false,
    searchQuery: "",
    minVram: 0,
    sortBy: "price_asc",
    gpuVendorFilter: "all",
    selectedRegion: "",
    maxNodes: "",
    gpuCount: 1,
};

function poolReducer(state: NewPoolState, action: NewPoolAction): NewPoolState {
    switch (action.type) {
        case "SET_STEP": return { ...state, step: action.payload };
        case "SET_PROVIDER": return { ...initialState, selectedProvider: action.payload, step: 2 };
        case "SET_RESOURCE": return {
            ...state,
            selectedResource: action.payload,
            gpuCount: action.payload.gpu_count == null ? state.gpuCount : Math.max(1, action.payload.gpu_count),
        };
        case "SET_POOL_NAME": return { ...state, poolName: action.payload };
        case "SET_CREATING": return { ...state, isCreating: action.payload };
        case "SET_SEARCH": return { ...state, searchQuery: action.payload, selectedResource: null };
        case "SET_VRAM": return { ...state, minVram: action.payload, selectedResource: null };
        case "SET_SORT": return { ...state, sortBy: action.payload };
        case "SET_MAX_NODES": return { ...state, maxNodes: action.payload };
        case "SET_REGION": return { ...state, selectedRegion: action.payload };
        case "SET_GPU_COUNT": return { ...state, gpuCount: action.payload };
        case "SET_GPU_VENDOR_FILTER": return { ...state, gpuVendorFilter: action.payload, selectedResource: null };
        default: return state;
    }
}

export default function NewPool() {
    const [params] = useSearchParams()
    const ids = params.getAll("provider")
    const requested = ids.length === 1 && /^[a-z][a-z0-9_-]{0,62}$/.test(ids[0]) ? ids[0] : ""
    return <PoolWizard key={requested} requested={requested} />
}

function PoolWizard({ requested }: { requested: string }) {
    const navigate = useNavigate()
    const { user, organizations, hasPermission } = useAuth()
    const [state, dispatch] = useReducer(poolReducer, requested
        ? { ...initialState, selectedProvider: requested, step: 2 } : initialState);
    function chooseProvider() {
        if (requested) navigate("/dashboard/compute/pools/new", { replace: true })
        else dispatch({ type: "SET_STEP", payload: 1 })
    }
    const {
        step,
        selectedProvider,
        selectedResource,
        poolName,
        isCreating,
        searchQuery,
        minVram,
        sortBy,
        selectedRegion,
        gpuCount,
        gpuVendorFilter,
    } = state;

    const catalog = useComputeProviders()
    const providers = catalog.data ?? []
    const hasManagedProvider = catalog.isFetchedAfterMount && !catalog.isError && hasPermission("organization:view") &&
        providers.some(p => hasCredentialEditor(p) && (!requested || p.id === requested))
    const config = useQuery({
        queryKey: ["providerConfig"],
        queryFn: () => ConfigService.getProviderConfig(),
        enabled: hasManagedProvider,
    })
    const eligible = providers.filter(p => isConfigured(p, hasManagedProvider && !config.isError ? config.data : undefined))
    const provider = !catalog.isError && !(requested && catalog.isFetching)
        ? eligible.find(p => p.id === selectedProvider) : undefined
    const isWorker = provider?.pool_mode === "worker" || (provider?.pool_mode === "cluster" && provider.credential_mode === "none")
    const isAws = provider?.pool_mode === "aws"
    const isClusterProvider = isAws || (!isWorker && provider?.pool_mode === "cluster")
    const isManual = (!isWorker && provider?.pool_mode === "cluster") ||
        (provider?.pool_mode === "direct" && provider.credential_mode === "operator")
    const needsDiscovery = provider?.pool_mode === "direct" && !isManual
    const isEndpoint = isManual && provider?.pool_mode === "direct" && provider.capabilities.features?.existing_endpoint === true
    const endpointId = selectedResource?.provider_resource_id.trim() ?? ""
    const invalidEndpoint = isEndpoint && (!/^[A-Za-z0-9-]{1,63}$/.test(endpointId) || !/[A-Za-z0-9]/.test(endpointId))

    // Scoped query keys keep late responses for one provider out of another provider's form.
    const resources = useQuery({
        queryKey: ["computeResources", selectedProvider],
        queryFn: async () => {
            const res = await computeApi.get<{ resources: ComputeResource[] }>(
                `/deployment/provider/resources?provider=${encodeURIComponent(selectedProvider)}`,
            )
            return res.data.resources
        },
        enabled: step === 2 && needsDiscovery,
        retry: false,
    })
    const availableResources = resources.data ?? []
    const hardware = [...new Set(availableResources.map(hardwareType))].sort()
    const { data: awsCatalog, isLoading: loadingAwsCatalog } = useInstanceCatalog(
        selectedRegion || undefined, isAws && step === 2,
    )

    // Fetch live AWS regions from the orchestration service. Falls back to
    // the static awsRegions list when the endpoint is unavailable or returns
    // fallback:true. Enabled only when the user is on the AWS path to avoid
    // unnecessary requests on GCP / worker pools.
    const { data: liveRegions } = useQuery({
        queryKey: ["aws-regions"],
        queryFn: () => ConfigService.listAwsRegions(),
        staleTime: 60 * 60 * 1000,
        enabled: isAws && step === 2,
    })

    // Compute the region option list: prefer live regions when available and
    // not a fallback response, else fall back to the static awsRegions array.
    // For known region IDs we preserve the human-readable name from the static
    // list; unknown IDs (returned only by live discovery) use the raw id as
    // the display name.
    const awsRegionOptions =
        liveRegions && !liveRegions.fallback && liveRegions.regions.length
            ? liveRegions.regions.map((id) => {
                const known = awsRegions.find((r) => r.id === id);
                return { id, name: known ? known.name : id, available: true };
              })
            : awsRegions;

    const maxNodes = state.maxNodes ? Number(state.maxNodes) : undefined
    const invalidLimit = !/^\d*$/.test(state.maxNodes) || !validNodeLimit(maxNodes)
    const nodeLimit = (
        <div className="space-y-2">
            <div className="flex items-center gap-1"><label htmlFor="max-nodes" className="block text-sm font-medium">Max nodes (optional)</label><InfoHint label="Server limit">Caps the number of servers that can join this pool. Leave it empty to allow more servers to be added later.</InfoHint></div>
            <input
                id="max-nodes" inputMode="numeric"
                placeholder="No pool limit"
                value={state.maxNodes}
                aria-invalid={invalidLimit}
                aria-describedby={invalidLimit ? "limit-error" : undefined}
                onChange={e => dispatch({ type: "SET_MAX_NODES", payload: e.target.value })}
                className="h-10 w-full max-w-md rounded-md border bg-background px-3 text-sm focus:ring-1 focus:ring-ring"
            />
            {invalidLimit && <p id="limit-error" role="alert" className="text-sm text-red-600">Enter a whole number from 1 to 2,147,483,647.</p>}
        </div>
    )

    const invalidGpuLimit = isWorker && (!Number.isInteger(gpuCount) || gpuCount < 1 || gpuCount > 256)
    const manualReady = !invalidEndpoint && !!selectedResource?.gpu_type?.trim() &&
        (!isClusterProvider || !!selectedRegion.trim()) &&
        Number.isSafeInteger(gpuCount) && gpuCount >= 1

    const handleCreate = async () => {
        if (!provider || catalog.isError || isCreating || invalidLimit || invalidGpuLimit || invalidEndpoint) return
        if (!poolName.trim()) {
            toast.error("Please give your pool a name")
            return
        }
        const targetOrgId = user?.org_id || organizations?.[0]?.id;
        if (!targetOrgId) {
            toast.error("Organization context missing. Please reload.")
            return
        }

        dispatch({ type: "SET_CREATING", payload: true })

        try {
            const payload = poolRequest({
                provider,
                name: poolName,
                orgId: targetOrgId,
                resource: selectedResource,
                region: selectedRegion,
                maxNodes,
                gpuCount,
            })
            const createRes = await computeApi.post("/deployment/createpool", payload)
            const newPoolId = createRes?.data?.pool_id || createRes?.data?.id;

            toast.success("Pool created");
            if (!newPoolId) {
                navigate("/dashboard/compute/pools");
                return;
            }
            // A worker pool starts empty: the Workers tab is where a token is
            // minted for each host, so land there rather than on Overview.
            navigate(
                usesWorkerRegistration(provider)
                    ? `/dashboard/compute/pools/${newPoolId}/workers`
                    : `/dashboard/compute/pools/${newPoolId}`,
            );
        } catch (error) {
            const detail = (error as { response?: { data?: { detail?: unknown } } }).response?.data?.detail
            toast.error(typeof detail === "string" ? detail : error instanceof Error ? error.message : "Pool creation failed")
        } finally {
            dispatch({ type: "SET_CREATING", payload: false })
        }
    }

    if ((hasManagedProvider && config.isLoading) || catalog.isLoading || ((requested || step === 1) && catalog.isFetching)) {
        return (
            <div role="status" className="py-12 text-center text-sm text-muted-foreground">
                Loading providers…
            </div>
        )
    }

    return (
        <div className="mx-auto max-w-2xl space-y-6 text-foreground">
            <header className="space-y-3">
                <Link to="/dashboard/compute/pools" className="text-sm text-muted-foreground hover:underline">Compute pools</Link>
                <h1 className="text-[27px] font-semibold tracking-[-.04em]">New compute pool</h1>
            </header>

            {catalog.isError ? (
                <div role="alert" className="rounded-lg border p-6">
                    Could not load enabled providers.{" "}
                    <button className="underline" onClick={() => void catalog.refetch()}>Retry</button>
                </div>
            ) : step > 1 && !provider ? (
                <div role="alert">
                    This provider is no longer available.{" "}
                    <button className="underline" onClick={chooseProvider}>Choose another provider</button>
                </div>
            ) : null}

            {step === 1 && !catalog.isError && (
                <>
                    {hasManagedProvider && config.isError && (
                        <p role="alert">
                            Could not verify managed credentials.{" "}
                            <button className="underline" onClick={() => void config.refetch()}>Retry</button>
                        </p>
                    )}
                    {eligible.length === 0 ? (
                        <p className="border-t py-12 text-center text-sm text-muted-foreground">
                            No compute providers are ready. Check the enabled providers and credentials.
                        </p>
                    ) : (
                        <section aria-labelledby="choose-provider">
                            <h2 id="choose-provider" className="text-base font-semibold">Where will the model run?</h2>
                            <p className="mt-1 mb-4 text-sm leading-6 text-muted-foreground">A pool groups servers or connects an existing service. Choose one connection per pool.</p>
                            <div className="divide-y border-y">
                                {eligible.map(p => (
                                    <button key={p.id} type="button"
                                        onClick={() => dispatch({ type: "SET_PROVIDER", payload: p.id })}
                                        className="flex w-full items-center justify-between gap-4 py-4 text-left hover:bg-muted/30">
                                        <span className="min-w-0 space-y-1 text-sm [overflow-wrap:anywhere]">
                                            <span className="block font-semibold">{p.display_name}</span>
                                            <span className="block text-muted-foreground">{usesWorkerRegistration(p)
                                                ? "Use dedicated GPU servers you control. Install one worker on each server."
                                                : p.capabilities.features?.existing_endpoint
                                                    ? "Connect a model that is already running. Its operator manages hardware and scaling."
                                                    : p.description}</span>
                                            {p.capabilities?.is_ephemeral && !p.capabilities.features?.existing_endpoint && <span className="block text-xs text-muted-foreground">Temporary capacity</span>}
                                        </span>
                                        <ChevronRight aria-hidden className="h-4 w-4 shrink-0 text-muted-foreground" />
                                    </button>
                                ))}
                            </div>
                        </section>
                    )}
                    {hasManagedProvider && hasPermission("organization:update") && (
                        <Link to="/dashboard/settings/providers/cloud" className="inline-block text-sm underline underline-offset-4">
                            Manage provider credentials
                        </Link>
                    )}
                    <ComputeGuide workers={eligible.some(usesWorkerRegistration)} />
                </>
            )}

            {/* Step 2: Register existing hosts. */}
            {step === 2 && !catalog.isError && isWorker && (
                <div className="space-y-6">
                    <div className="border-y py-6">
                        <h2 className="mb-1 text-lg font-semibold">{provider.display_name} pool</h2>
                        <p className="mb-6 text-sm text-muted-foreground">
                            Group servers with the same GPU model and memory. Only include dedicated servers with capacity to spare.
                        </p>

                        <div className="space-y-2">
                            <div className="flex items-center gap-1"><label htmlFor="worker-pool-name" className="block text-sm font-medium">
                                Pool name
                            </label><InfoHint label="Pool name">This identifies the group in the console. A pool starts empty until you connect the servers.</InfoHint></div>
                            <input
                                id="worker-pool-name"
                                type="text"
                                placeholder="e.g. dc1-gpus, lab-h100s"
                                value={poolName}
                                onChange={(e) => dispatch({ type: "SET_POOL_NAME", payload: e.target.value })}
                                className="h-10 w-full max-w-md rounded-md border bg-background px-3 text-sm outline-none focus:ring-1 focus:ring-ring"
                                autoComplete="off"
                            />
                            <p className="text-xs text-muted-foreground">
                                Use letters, numbers, dashes or underscores.
                            </p>
                        </div>

                        <div className="mt-4 space-y-4">
                            <div className="space-y-2">
                                <div className="flex items-center gap-1"><label htmlFor="worker-region" className="block text-sm font-medium">Region (optional)</label><InfoHint label="Region">A name for the site or room housing these servers. Use the same name for pools in the same location.</InfoHint></div>
                                <input
                                    id="worker-region"
                                    placeholder="e.g. dc-west"
                                    value={selectedRegion}
                                    onChange={e => dispatch({ type: "SET_REGION", payload: e.target.value })}
                                    className="h-10 w-full max-w-md rounded-md border bg-background px-3 text-sm focus:ring-1 focus:ring-ring"
                                />
                            </div>
                            <div className="space-y-2">
                                <div className="flex items-center gap-1"><label htmlFor="worker-gpus" className="block text-sm font-medium">Maximum GPUs per model copy</label><InfoHint label="GPUs per copy">A copy is one running instance of a model. Pick the largest allocation a single server can support. The recipe sets what each copy actually requests.</InfoHint></div>
                                <input id="worker-gpus" inputMode="numeric" aria-describedby="gpu-limit-help" aria-invalid={invalidGpuLimit}
                                    value={gpuCount || ""} className="h-10 w-full max-w-md border px-3 text-sm"
                                    onChange={e => {
                                        const value = e.target.value
                                        if (/^\d{0,3}$/.test(value)) dispatch({ type: "SET_GPU_COUNT", payload: Number(value) })
                                    }} />
                                <p className="text-xs text-muted-foreground" id="gpu-limit-help">Set this to the most GPUs one model can use on one server. A limit of 4 allows recipes that need 1 to 4 GPUs. The worker reports actual hardware.</p>
                                {invalidGpuLimit && <p role="alert" className="text-sm">Enter a whole number from 1 to 256.</p>}
                            </div>
                            {nodeLimit}
                            <p className="text-xs text-muted-foreground">Each node is one registered server. This limit does not start servers or reserve GPUs.</p>
                        </div>
                        <p className="mt-6 text-sm text-muted-foreground">
                            Next, choose Add worker. You’ll get two setup files for one server. Repeat for each server.
                        </p>
                    </div>

                    <div className="flex items-center justify-between">
                        <button
                            onClick={chooseProvider}
                            className={backAction}
                        >
                            Back
                        </button>
                        <button
                            onClick={handleCreate}
                            disabled={isCreating || invalidLimit || invalidGpuLimit || !poolName.trim()}
                            className={primaryAction}
                        >
                            {isCreating ? "Creating…" : "Create pool"}
                        </button>
                    </div>
                </div>
            )}

            {step === 2 && !catalog.isError && (isAws || isManual) && (
                <div className="space-y-6">
                    <div className="border-y py-6">
                        <h2 className="mb-4 text-lg font-semibold">{provider?.display_name} configuration</h2>
                        {isAws && (
                            <p className="mb-4 text-sm text-muted-foreground">
                                A superadmin sets account credentials in Integrations → Compute providers. Your infrastructure team configures networking, images and permissions.
                            </p>
                        )}

                        {/* Region Selection */}
                        {isEndpoint ? <div className="space-y-3">
                            <label htmlFor="endpoint-id" className="block text-sm font-medium">Resource ID</label>
                            <input id="endpoint-id" className="w-full border bg-background px-3 py-2 text-sm" maxLength={63}
                                placeholder="e.g. rack-1" autoComplete="off" spellCheck={false}
                                aria-describedby="endpoint-help" aria-invalid={!!endpointId && invalidEndpoint}
                                value={selectedResource?.provider_resource_id ?? ""}
                                onChange={event => dispatch({ type: "SET_RESOURCE", payload: {
                                    provider_resource_id: event.target.value, gpu_type: event.target.value,
                                } })} />
                            <p id="endpoint-help" className="text-sm leading-6 text-muted-foreground">
                                Ask your operator for the ID assigned to your organization and model. Use the exact name under <code>endpoints</code> in
                                the server file set by <code className="break-all">INFERIA_ENDPOINTS_FILE</code>. For example, if the entry is <code>rack-1</code>, enter <code>rack-1</code>.
                                Keep URLs and keys out of this field.
                            </p>
                            {endpointId && invalidEndpoint && <p role="alert" className="text-sm">Use letters, numbers and hyphens only.</p>}
                        </div> : <>
                        <div className="mb-6">
                            <label htmlFor="pool-region" className="text-sm font-medium mb-2 block">
                                {isAws ? "Select Region" : isClusterProvider ? "Region or zone" : "Region (optional)"}
                            </label>
                            {isAws ? (
                                <Select
                                    id="pool-region"
                                    data-testid="aws-region-select"
                                    value={selectedRegion}
                                    onChange={(e) => dispatch({ type: "SET_REGION", payload: e.target.value })}
                                >
                                    <option value="">Select a region…</option>
                                    {awsRegionOptions.map((r) => (
                                        <option key={r.id} value={r.id}>{r.name}</option>
                                    ))}
                                </Select>
                            ) : (
                                <input id="pool-region" value={selectedRegion}
                                    onChange={e => dispatch({ type: "SET_REGION", payload: e.target.value })}
                                    className="w-full px-3 py-2 rounded-md border bg-background text-sm" />
                            )}
                        </div>

                        <div className="mb-6">
                            {isAws && <p className="text-sm font-medium mb-2">Select Instance Type</p>}
                            {isAws ? (() => {
                                // GPU-first: heavy → normal → cpu
                                const flatInstances = awsCatalog
                                    ? [
                                        ...awsCatalog.heavy_gpu,
                                        ...awsCatalog.normal_gpu,
                                        ...awsCatalog.cpu,
                                      ]
                                    : [];
                                return (
                                    <InstanceDropdown
                                        instances={flatInstances}
                                        value={selectedResource?.provider_resource_id ?? null}
                                        loading={loadingAwsCatalog && !awsCatalog}
                                        onSelect={(inst) =>
                                            dispatch({
                                                type: "SET_RESOURCE",
                                                payload: catalogRowToSelectedResource(inst),
                                            })
                                        }
                                    />
                                );
                            })() : (
                                <div className="space-y-4">
                                    <label className="block text-sm font-medium">
                                        {isClusterProvider ? "Machine type" : "Resource or GPU type"}
                                        <input className="mt-2 w-full px-3 py-2 rounded-md border bg-background text-sm"
                                            value={selectedResource?.gpu_type ?? ""}
                                            onChange={e => dispatch({ type: "SET_RESOURCE", payload: {
                                                provider_resource_id: selectedResource?.provider_resource_id ?? "",
                                                gpu_type: e.target.value,
                                            } })} />
                                    </label>
                                    {!isClusterProvider && (
                                        <label className="block text-sm font-medium">
                                            Resource ID (optional)
                                            <input className="mt-2 w-full px-3 py-2 rounded-md border bg-background text-sm"
                                                value={selectedResource?.provider_resource_id ?? ""}
                                                onChange={e => dispatch({ type: "SET_RESOURCE", payload: {
                                                    ...selectedResource, provider_resource_id: e.target.value,
                                                } })} />
                                        </label>
                                    )}
                                    <p className="text-xs text-muted-foreground">
                                        Use identifiers from your compute provider. Keep credentials out of these fields.
                                    </p>
                                </div>
                            )}
                        </div>

                        {provider?.capabilities?.supports_multi_gpu !== false && isManual && (
                            <div className="mb-6" data-testid="gpu-count">
                                <label htmlFor="gpu-count" className="text-sm font-medium mb-2 block">Number of GPUs</label>
                                <input id="gpu-count" type="number" required min={1} step={1}
                                    value={gpuCount || ""}
                                    onChange={e => dispatch({ type: "SET_GPU_COUNT", payload: Number(e.target.value) })}
                                    className="w-full px-3 py-2 rounded-md border bg-background text-sm" />
                            </div>
                        )}
                        {isAws && !!selectedResource?.gpu_count && (
                            <p className="text-sm" data-testid="gpu-count">
                                GPUs per instance: {selectedResource.gpu_count}
                            </p>
                        )}

                        {isAws && selectedRegion && selectedResource && (
                            <div className="mt-4 border-t pt-4">
                                <div className="text-sm font-medium">
                                    Summary: 1x {selectedResource.provider_resource_id} in {selectedRegion}
                                </div>
                                {selectedResource.price_per_hour != null && (
                                    <div className="text-sm text-muted-foreground">
                                        Estimated: ${selectedResource.price_per_hour.toFixed(2)}/hr
                                    </div>
                                )}
                            </div>
                        )}
                        </>}
                    </div>

                    <div className="flex justify-between">
                        <button
                            onClick={chooseProvider}
                            className={backAction}
                        >
                            Back
                        </button>
                        <button
                            onClick={() => dispatch({ type: "SET_STEP", payload: 3 })}
                            disabled={!manualReady}
                            className={primaryAction}
                        >
                            Continue
                        </button>
                    </div>
                </div>
            )}

            {step === 2 && !catalog.isError && needsDiscovery && (
                <div className="space-y-6">
                    <div className="flex flex-wrap items-center justify-between gap-3">
                        <h2 className="text-lg font-semibold">{provider.display_name} resources</h2>
                        {hardware.length > 1 && (
                            <Select aria-label="Hardware" value={gpuVendorFilter} className="sm:w-48"
                                onChange={e => dispatch({ type: "SET_GPU_VENDOR_FILTER", payload: e.target.value })}>
                                <option value="all">All hardware</option>
                                {hardware.map(type => <option key={type} value={type}>{type}</option>)}
                            </Select>
                        )}
                    </div>

                    <ResourceFilter
                        searchQuery={searchQuery}
                        setSearchQuery={(q) => dispatch({ type: "SET_SEARCH", payload: q })}
                        minVram={minVram}
                        setMinVram={(v) => dispatch({ type: "SET_VRAM", payload: v })}
                        sortBy={sortBy}
                        setSortBy={(s) => dispatch({ type: "SET_SORT", payload: s })}
                    />

                    {resources.isLoading ? (
                        <div className="text-center py-12 text-muted-foreground">Loading available resources…</div>
                    ) : resources.isError ? (
                        <div role="alert">
                            Could not discover available resources.{" "}
                            <button className="underline" onClick={() => void resources.refetch()}>Retry</button>
                        </div>
                    ) : (() => {
                        const filteredResources = availableResources
                            .filter(res => {
                                // gpu_type is null on CPU-only nodes (k8s discovery
                                // reports it straight from node capacity), so guard
                                // both fields before lowercasing.
                                const matchesSearch = (res.gpu_type ?? "").toLowerCase().includes(searchQuery.toLowerCase()) ||
                                    (res.provider_resource_id ?? "").toLowerCase().includes(searchQuery.toLowerCase());
                                const matchesVram = (res.gpu_memory_gb ?? 0) >= minVram;
                                const matchesVendor = gpuVendorFilter === "all" || hardwareType(res) === gpuVendorFilter;
                                return matchesSearch && matchesVram && matchesVendor;
                            });

                        const sortedResources = sortResourcesByAvailability(filteredResources, sortBy);

                        const allZeroNodes = availableResources.length > 0 && availableResources.every(
                            resource => reportsOnlineNodes(resource) && getOnlineNodeCount(resource) === 0
                        );

                        return (
                            <>
                                {allZeroNodes && (
                                    <p role="status" className="text-sm text-muted-foreground">
                                        No nodes are online. Deployment may wait for capacity.
                                    </p>
                                )}
                                {availableResources.length === 0 ? (
                                    <p className="text-sm text-muted-foreground">This provider has no resources available.</p>
                                ) : sortedResources.length === 0 ? (
                                    <p className="text-sm text-muted-foreground">No resources match the current filters.</p>
                                ) : (
                                    <div className="max-h-[28rem] divide-y overflow-y-auto border-y">
                                        {sortedResources.map(res => (
                                            <ResourceRow
                                                key={res.provider_resource_id}
                                                resource={res}
                                                isSelected={selectedResource?.provider_resource_id === res.provider_resource_id}
                                                onSelect={r => dispatch({ type: "SET_RESOURCE", payload: r })}
                                            />
                                        ))}
                                    </div>
                                )}
                            </>
                        );
                    })()}

                    <div className="flex justify-between">
                        <button
                            onClick={chooseProvider}
                            className={backAction}
                        >
                            Back
                        </button>
                        <button
                            onClick={() => selectedResource && dispatch({ type: "SET_STEP", payload: 3 })}
                            disabled={!selectedResource || resources.isError}
                            className={primaryAction}
                        >
                            Continue
                        </button>
                    </div>
                </div>
            )}

            {/* Step 3: Review */}
            {step === 3 && provider && !catalog.isError && (
                <div className="space-y-6">
                    <div className="space-y-4 border-y py-6">
                        <h2 className="text-lg font-semibold">Review pool</h2>
                        <div className="space-y-2">
                            <label htmlFor="pool-name" className="text-sm font-medium">Pool name</label>
                            <input
                                id="pool-name"
                                className="w-full px-3 py-2 border rounded-md bg-background dark:border-border focus:ring-2 focus:ring-ring outline-none"
                                placeholder="e.g. production-inference"
                                value={poolName}
                                onChange={(e) => dispatch({ type: "SET_POOL_NAME", payload: e.target.value })}
                            />
                        </div>

                        {provider.pool_mode === "direct" && !isEndpoint && nodeLimit}
                        {isEndpoint ? <dl className="space-y-2 border-t pt-4 text-sm">
                            <div className="flex justify-between gap-3"><dt>Provider</dt><dd>{provider.display_name}</dd></div>
                            <div className="flex justify-between gap-3"><dt>Resource ID</dt><dd className="break-all">{endpointId}</dd></div>
                        </dl> : <PoolDetails
                            providerName={provider.display_name}
                            resource={selectedResource}
                            region={selectedRegion}
                            gpuCount={gpuCount}
                        />}

                    </div>

                    <div className="flex justify-between gap-3">
                        <button
                            onClick={() => dispatch({ type: "SET_STEP", payload: 2 })}
                            className={backAction}
                        >
                            Back
                        </button>
                        <button
                            onClick={handleCreate}
                            disabled={isCreating || invalidLimit || !poolName.trim()}
                            className={primaryAction}
                        >
                            {isCreating ? "Creating…" : "Create pool"}
                        </button>
                    </div>
                </div>
            )}

        </div>
    )
}

const primaryAction = "console-primary disabled:cursor-not-allowed disabled:opacity-50"
const backAction = "console-button"

function hardwareType(resource: ComputeResource) {
    return resource.gpu_vendor && resource.gpu_vendor !== "none"
        ? resource.gpu_vendor.toUpperCase()
        : resource.gpu_type ? "GPU" : "CPU"
}

function reportsOnlineNodes(resource: ComputeResource) {
    return (resource.online_nodes ?? resource.metadata?.online_nodes) != null
}

function ResourceFilter({ searchQuery, setSearchQuery, minVram, setMinVram, sortBy, setSortBy }: {
    searchQuery: string; setSearchQuery: (value: string) => void
    minVram: number; setMinVram: (value: number) => void
    sortBy: SortByValue; setSortBy: (value: SortByValue) => void
}) {
    return (
        <div className="flex flex-col md:flex-row gap-3">
            <div className="relative flex-1">
                <Search className="absolute left-3 top-1/2 -translate-y-1/2 w-4 h-4 text-muted-foreground" />
                <input
                    name="gpuSearch"
                    placeholder="Search resources" aria-label="Search resources"
                    value={searchQuery}
                    onChange={(e) => setSearchQuery(e.target.value)}
                    autoComplete="off"
                    className="w-full pl-10 pr-4 py-2 bg-background border dark:border-border rounded-lg outline-none focus:ring-2 focus:ring-ring transition-colors text-sm"
                />
            </div>
            <Select aria-label="Minimum GPU memory" value={minVram} onChange={(e) => setMinVram(Number(e.target.value))} className="md:w-52">
                <option value={0}>All memory</option>
                <option value={8}>8GB+ VRAM</option>
                <option value={16}>16GB+ VRAM</option>
                <option value={24}>24GB+ VRAM</option>
                <option value={40}>40GB+ VRAM</option>
                <option value={80}>80GB+ VRAM</option>
            </Select>
            <Select aria-label="Sort resources" value={sortBy} onChange={(e) => setSortBy(e.target.value as SortByValue)} className="md:w-52">
                <option value="price_asc">Lowest price first</option>
                <option value="price_desc">Highest price first</option>
                <option value="memory">Most memory first</option>
                <option value="availability">Online first</option>
            </Select>
        </div>
    )
}

function ResourceRow({ resource, isSelected, onSelect }: {
    resource: ComputeResource;
    isSelected: boolean;
    onSelect: (resource: ComputeResource) => void;
}) {
    const online = reportsOnlineNodes(resource) ? getOnlineNodeCount(resource) : null
    const details = [
        resource.gpu_type || "CPU",
        resource.gpu_memory_gb ? `${resource.gpu_memory_gb} GB VRAM` : null,
        resource.vcpu != null ? `${resource.vcpu} vCPU` : null,
        resource.ram_gb != null ? `${resource.ram_gb} GB RAM` : null,
    ].filter(Boolean).join(" · ")
    return (
        <button
            type="button"
            aria-pressed={isSelected}
            onClick={() => onSelect(resource)}
            className={cn("flex w-full items-center gap-3 px-2 py-3 text-left text-sm hover:bg-muted/40 focus-visible:-outline-offset-2",
                isSelected && "bg-muted")}
        >
            <span className="min-w-0 flex-1 space-y-1 [overflow-wrap:anywhere]">
                <span className="block font-semibold">{resource.provider_resource_id}</span>
                <span className="block text-xs text-muted-foreground">{details}</span>
                {online !== null && (
                    <span className="inline-flex items-center gap-2 text-xs">
                        <span aria-hidden className={cn("h-1.5 w-1.5 rounded-full", online > 0 ? "bg-emerald-500" : "bg-muted-foreground")} />
                        {online} online
                    </span>
                )}
            </span>
            <span className="text-right tabular-nums">
                {resource.price_per_hour != null
                    ? `$${resource.price_per_hour.toFixed(2)}/hr`
                    : "—"}
                {resource.pricing_model && resource.pricing_model !== "fixed" && (
                    <span className="block text-xs text-muted-foreground">{resource.pricing_model}</span>
                )}
            </span>
            <Check aria-hidden className={cn("h-4 w-4 shrink-0", !isSelected && "invisible")} />
        </button>
    )
}

function PoolDetails({ providerName, resource, region, gpuCount }: {
    providerName: string
    resource: ComputeResource | null
    region: string
    gpuCount: number
}) {
    const details = [
        ["Provider", providerName],
        ["Region", region.trim() || resource?.region],
        ["Resource ID", resource?.provider_resource_id.trim()],
        ["GPU or machine type", resource?.gpu_type?.trim() || "CPU"],
        ["GPUs", resource?.gpu_type && resource.gpu_type !== "(none)" ? gpuCount : undefined],
        ["Estimated cost per hour", resource?.price_per_hour != null ? `$${resource.price_per_hour.toFixed(2)}` : undefined],
    ]
    return (
        <dl className="pt-4 border-t border-border/60 space-y-3">
            {details.map(([name, value]) => value ? (
                <div key={name} className="flex justify-between gap-4 text-sm">
                    <dt className="text-muted-foreground">{name}</dt>
                    <dd className="font-medium break-all">{value}</dd>
                </div>
            ) : null)}
        </dl>
    )
}

function ComputeGuide({ workers }: { workers: boolean }) {
    return (
        <section className="space-y-4 text-sm leading-6">
            {workers && <>
                <h2 className="font-semibold text-base">Connect your GPU servers</h2>
                <ol className="space-y-3 text-muted-foreground list-decimal pl-5 marker:text-foreground">
                    <li className="pl-1"><strong className="text-foreground font-medium">Check one server.</strong> On a dedicated Linux host, verify that <code>nvidia-smi</code> lists the GPUs you expect. Install Docker Compose and the NVIDIA Container Toolkit.</li>
                    <li className="pl-1"><strong className="text-foreground font-medium">Create a pool.</strong> Choose the connection for your own servers. Set the GPU limit per copy and how many servers can join. Open Workers → Add worker on the new pool.</li>
                    <li className="pl-1"><strong className="text-foreground font-medium">Confirm capacity.</strong> Build the local worker image on the host or use your operator’s registry image. Start the worker with its two setup files. Check the connection and GPU count. Use a fresh token on each host.</li>
                    <li className="pl-1"><strong className="text-foreground font-medium">Test a model.</strong> Approve a recipe for this pool, deploy it and send a request in Sandbox. Confirm the response and check Usage.</li>
                </ol>
            </>}
            <details className="border-y py-3">
                <summary className="cursor-pointer font-medium">Capacity, scaling and service targets</summary>
                <div className="space-y-3 pt-3 text-muted-foreground">
                    <p>For two servers with four GPUs each, a four-GPU recipe needs one whole server per copy. Leave the second server free if you need room to recover from a failure.</p>
                    <p>Enrolling a server adds capacity. Worker pools require you to add servers. For automatic scaling, use a configured Kubernetes cluster and an approved scaling recipe. An existing model service manages its own scaling.</p>
                    <p>A service objective (SLO) is an internal target. For example, aim to start 95% of measured streams within two seconds. Check the selected period in <Link to="/dashboard/insights" className="text-foreground underline">Usage</Link>.</p>
                    <p>A service agreement (SLA) is your promise to customers. Specify the time window, eligible requests and what happens if you miss it. Test peak demand and a server outage before making that promise.</p>
                </div>
            </details>
        </section>
    )
}
