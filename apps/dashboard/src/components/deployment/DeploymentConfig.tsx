import { RecipeDetails, validRecipe, type Recipe } from "./RecipeDetails";
import { Select } from "@/components/ui/select";
import { diffusionImage as defaultDiffusionImage } from "@/lib/engineImages";
import { useEffect, useReducer, useState } from "react"
import { buildVllmSettings } from "@/pages/newDeploymentSpec";
import { computeApi } from "@/lib/api"
import { toast } from "sonner"
import {
    Save,
    RotateCcw,
    Settings2,
    Database,
    Layers,
    Server,
    Cloud,
    Terminal,
    ShieldCheck,
    Zap,
    ChevronDown,
    ChevronRight,
    Image
} from "lucide-react"
import { cn } from "@/lib/utils"
import { LazyMotion, domAnimation, m, AnimatePresence } from "framer-motion"

// Legacy deployments store some runtime settings at either level. Preserve
// unknown adapter fields while giving the editor types for the fields it uses.
interface RuntimeSettings {
    [key: string]: unknown
    max_model_len?: number
    gpu_memory_utilization?: number
    gpu_util?: number
    mem_fraction_static?: number
    dtype?: string
    enforce_eager?: boolean
    max_num_seqs?: number
    kv_cache_dtype?: string
    trust_remote_code?: boolean
    quantization?: string | null
}

export interface DeploymentConfiguration extends RuntimeSettings {
    approved_recipe?: Recipe
    config?: RuntimeSettings
    model_id?: string
    image?: string
    cmd?: string[]
    env?: Record<string, string>
    cuda_module_loading?: string | null
    nvidia_disable_cuda_compat?: string | null
    required_cuda?: string[] | null
    pooling?: string
    gpu?: boolean
    git_repo?: string
    training_script?: string
    dataset_url?: string
    hf_token?: string
    model_offload?: boolean
    group_offload?: boolean
}

interface DeploymentData {
    id?: string
    deployment_id?: string
    model_name?: string
    engine?: string
    workload_type?: string
    model_type?: string
    replicas?: number
    inference_model?: string
    endpoint?: string
    configuration?: DeploymentConfiguration
    auto_replica_enabled?: boolean
    tokens_per_second_threshold?: number | null
    autoscaling?: Record<string, number>
    pool_provider?: string | null
}

interface DeploymentConfigProps {
    deployment: DeploymentData
    onUpdate?: () => void
}

type State = {
    loading: boolean;
    config: DeploymentConfiguration;
    replicas: number;
    inferenceModel: string;
    vllmImage: string;
    maxModelLen: string;
    gpuUtil: string;
    gitRepo: string;
    trainingScript: string;
    datasetUrl: string;
    hfToken: string;
    // Advanced VLLM config
    dtype: string;
    enforceEager: boolean;
    maxNumSeqs: string;
    kvCacheDtype: string;
    trustRemoteCode: boolean;
    cudaModuleLoading: string;
    nvidiaDisableCudaCompat: string;
    quantization: string;
    cudaVersions: string[];
    // Embedding config
    port: string;
    batchSize: string;
    maxBatchTokens: string;
    pooling: string;
    requiredCpu: string;
    requiredRam: string;
    gpuEnabled: boolean;
    // Diffusion (image/video) config
    diffusionImage: string;
    diffusionPort: string;
    diffusionMinVram: string;
    diffusionTrustRemoteCode: boolean;
    diffusionModelOffload: boolean;
    diffusionGroupOffload: boolean;
    // Auto-replica
    autoReplicaEnabled: boolean;
    tokensPerSecondThreshold: string;
    kedaP95Seconds: string;
    kedaMaxReplicas: string;
    kedaInFlightPerReplica: string;
    kedaMinSamples: string;
};

type Action =
    | { type: 'SET_LOADING'; payload: boolean }
    | { [K in keyof State]: { type: 'SET_FIELD'; field: K; value: State[K] } }[keyof State]
    | { type: 'INIT_CONFIG'; payload: Partial<State> };

const initialState = (deployment: DeploymentData): State => ({
    loading: false,
    config: {},
    replicas: deployment?.replicas || 1,
    inferenceModel: deployment?.inference_model || "",
    vllmImage: "",
    maxModelLen: "",
    gpuUtil: "",
    gitRepo: "",
    trainingScript: "",
    datasetUrl: "",
    hfToken: "",
    // Advanced VLLM defaults (matching backend defaults)
    dtype: "auto",
    enforceEager: false,
    maxNumSeqs: "",
    kvCacheDtype: "auto",
    trustRemoteCode: false,
    cudaModuleLoading: "LAZY",
    nvidiaDisableCudaCompat: "1",
    quantization: "",
    cudaVersions: ["12.9", "13.0", "13.1", "13.2"],
    // Advanced Embedding defaults
    port: "8080",
    batchSize: "32",
    maxBatchTokens: "16384",
    pooling: "cls",
    requiredCpu: "2",
    requiredRam: "4096",
    gpuEnabled: false,
    // Diffusion defaults
    diffusionImage: defaultDiffusionImage,
    diffusionPort: "8080",
    diffusionMinVram: "8",
    diffusionTrustRemoteCode: true,
    diffusionModelOffload: false,
    diffusionGroupOffload: false,
    // Auto-replica defaults
    autoReplicaEnabled: false,
    tokensPerSecondThreshold: "10",
    kedaP95Seconds: "",
    kedaMaxReplicas: "",
    kedaInFlightPerReplica: "",
    kedaMinSamples: "",
});

function reducer(state: State, action: Action): State {
    switch (action.type) {
        case 'SET_LOADING':
            return { ...state, loading: action.payload };
        case 'SET_FIELD':
            return { ...state, [action.field]: action.value };
        case 'INIT_CONFIG':
            return { ...state, ...action.payload };
        default:
            return state;
    }
}

export default function DeploymentConfig(props: DeploymentConfigProps) {
    const recipe = props.deployment.configuration?.approved_recipe;
    if (!recipe) return <LegacyDeploymentConfig {...props} />;
    if (!validRecipe(recipe)) return <p role="alert">Unable to read this deployment’s recipe.</p>;
    return (
        <div className="max-w-3xl space-y-4">
            <header>
                <h2 className="text-lg font-semibold">{recipe.name}</h2>
                <p className="text-sm text-muted-foreground">To change these settings, deploy a new recipe.</p>
            </header>
            <RecipeDetails recipe={recipe} />
            <details className="text-sm">
                <summary className="cursor-pointer">Recipe identifier</summary>
                <p className="mt-2 font-mono">{recipe.id}</p>
                <p className="break-all font-mono">SHA-256 {recipe.digest}</p>
            </details>
        </div>
    );
}

function LegacyDeploymentConfig({ deployment, onUpdate }: DeploymentConfigProps) {
    const [state, dispatch] = useReducer(reducer, deployment, initialState);
    const [isAdvancedOpen, setIsAdvancedOpen] = useState(false);
    const {
        loading, config, replicas, inferenceModel, vllmImage, maxModelLen, gpuUtil,
        gitRepo, trainingScript, datasetUrl, hfToken,
        port, batchSize, maxBatchTokens, pooling, requiredCpu, requiredRam, gpuEnabled,
        dtype, enforceEager, maxNumSeqs, kvCacheDtype, trustRemoteCode, cudaModuleLoading, nvidiaDisableCudaCompat, quantization, cudaVersions
    } = state;

    const isTraining = deployment?.workload_type === "training"
    const isVllm = deployment?.engine === "vllm"
    const isSglang = deployment?.engine === "sglang"
    const isVllmFamily = isVllm || isSglang
    const isEmbedding = deployment?.engine === "tei" || deployment?.engine === "infinity"
    const isVideoGen = deployment?.model_type === "video_generation" || deployment?.workload_type === "video"
    const isImageGen = (deployment?.model_type === "image_generation" || (deployment?.engine === "inferia-diffusion" && !isVideoGen)) && !isVllmFamily && !isEmbedding
    const isDiffusion = isImageGen || isVideoGen

    useEffect(() => {
        if (deployment?.configuration) {
            const c = deployment.configuration
            const updates: Partial<State> = { config: c };
            if (isVllmFamily) {
                updates.vllmImage = c.image || (isSglang ? "" : "docker.io/vllm/vllm-openai:v0.22.1");
                // The nested block is the older form, and the one the backend prefers.
                const saved = { ...c, ...(c.config || {}) };
                const savedGpuUtil = saved.gpu_memory_utilization ?? saved.gpu_util ?? saved.mem_fraction_static;
                if (saved.max_model_len != null) updates.maxModelLen = String(saved.max_model_len);
                if (savedGpuUtil != null) updates.gpuUtil = String(savedGpuUtil);
                if (c.cmd) {
                    const mLenIdx = c.cmd.indexOf("--max-model-len")
                    if (mLenIdx !== -1) updates.maxModelLen = c.cmd[mLenIdx + 1]
                    const gUtilIdx = c.cmd.indexOf("--gpu-memory-utilization")
                    if (gUtilIdx !== -1) updates.gpuUtil = c.cmd[gUtilIdx + 1]
                }
                if (c.env?.HF_TOKEN) updates.hfToken = c.env.HF_TOKEN
                // Parse advanced config from metadata
                updates.dtype = saved.dtype || "auto";
                updates.enforceEager = saved.enforce_eager ?? false;
                updates.maxNumSeqs = saved.max_num_seqs ? String(saved.max_num_seqs) : "";
                updates.kvCacheDtype = saved.kv_cache_dtype || "auto";
                updates.trustRemoteCode = saved.trust_remote_code ?? false;
                updates.cudaModuleLoading = c.cuda_module_loading || "LAZY";
                updates.nvidiaDisableCudaCompat = c.nvidia_disable_cuda_compat || "1";
                updates.quantization = saved.quantization || "";
                updates.cudaVersions = c.required_cuda || ["12.9", "13.0", "13.1", "13.2"];
            }
            if (isEmbedding) {
                updates.port = String(c.port || (deployment.engine === "infinity" ? 7997 : 8080));
                updates.batchSize = String(c.batch_size || 32);
                updates.maxBatchTokens = String(c.max_batch_tokens || 16384);
                updates.pooling = c.pooling || "cls";
                updates.requiredCpu = String(c.required_cpu || 2);
                updates.requiredRam = String(c.required_ram || 4096);
                updates.gpuEnabled = c.gpu ?? false;
            }
            if (isTraining) {
                updates.gitRepo = c.git_repo || "";
                updates.trainingScript = c.training_script || "";
                updates.datasetUrl = c.dataset_url || "";
                updates.hfToken = c.hf_token || "";
            }
            if (isDiffusion) {
                updates.diffusionImage = c.image || defaultDiffusionImage;
                updates.diffusionPort = String(c.port || 8080);
                updates.diffusionMinVram = String(c.min_vram || 8);
                updates.diffusionTrustRemoteCode = c.trust_remote_code ?? true;
                updates.diffusionModelOffload = c.model_offload ?? false;
                updates.diffusionGroupOffload = c.group_offload ?? false;
                if (c.env?.HF_TOKEN) updates.hfToken = c.env.HF_TOKEN;
            }
            // Auto-replica fields from deployment (top-level columns)
            if (deployment?.auto_replica_enabled !== undefined) {
                updates.autoReplicaEnabled = deployment.auto_replica_enabled;
            }
            if (deployment?.tokens_per_second_threshold !== undefined && deployment?.tokens_per_second_threshold !== null) {
                updates.tokensPerSecondThreshold = String(deployment.tokens_per_second_threshold);
            }
            const keda = deployment?.autoscaling || {};
            if (keda.p95_seconds != null) updates.kedaP95Seconds = String(keda.p95_seconds);
            if (keda.max_replicas != null) updates.kedaMaxReplicas = String(keda.max_replicas);
            if (keda.in_flight_per_replica != null) updates.kedaInFlightPerReplica = String(keda.in_flight_per_replica);
            if (keda.min_samples != null) updates.kedaMinSamples = String(keda.min_samples);
            dispatch({ type: 'INIT_CONFIG', payload: updates });
        }
    }, [deployment, isVllmFamily, isSglang, isTraining, isEmbedding, isDiffusion])

    const handleSave = async () => {
        dispatch({ type: 'SET_LOADING', payload: true });
        try {
            const updatedConfig: DeploymentConfiguration = { ...config }
            if (isVllm) {
                updatedConfig.image = vllmImage
                if (updatedConfig.cmd) {
                    const cmd = [...updatedConfig.cmd]
                    updatedConfig.cmd = cmd
                    // Helper to update or append flag with value
                    const updateFlag = (flag: string, value: string) => {
                        const idx = cmd.indexOf(flag)
                        if (idx !== -1) cmd[idx + 1] = value
                        else cmd.push(flag, value)
                    }
                    // Helper to toggle boolean flag
                    const toggleFlag = (flag: string, enabled: boolean) => {
                        const idx = cmd.indexOf(flag)
                        if (enabled && idx === -1) cmd.push(flag)
                        else if (!enabled && idx !== -1) cmd.splice(idx, 1)
                    }

                    if (maxModelLen) updateFlag("--max-model-len", maxModelLen)
                    if (gpuUtil) updateFlag("--gpu-memory-utilization", gpuUtil)
                    if (maxNumSeqs) updateFlag("--max-num-seqs", maxNumSeqs)
                    updateFlag("--dtype", dtype || "auto")
                    updateFlag("--kv-cache-dtype", kvCacheDtype || "auto")

                    if (quantization) updateFlag("--quantization", quantization)

                    toggleFlag("--trust-remote-code", trustRemoteCode)
                    toggleFlag("--enforce-eager", enforceEager)
                }

                if (hfToken) {
                    updatedConfig.env = { ...updatedConfig.env, HF_TOKEN: hfToken }
                }

                if (cudaModuleLoading || nvidiaDisableCudaCompat) {
                    updatedConfig.env = {
                        ...updatedConfig.env,
                        ...(cudaModuleLoading ? { CUDA_MODULE_LOADING: cudaModuleLoading } : {}),
                        ...(nvidiaDisableCudaCompat ? { NVIDIA_DISABLE_CUDA_COMPAT: nvidiaDisableCudaCompat } : {})
                    }
                }

                // Replace the saved settings, in the nested block too: it wins on
                // the backend, so a value left there would undo this edit.
                const settingKeys = ["max_model_len", "gpu_memory_utilization", "gpu_util", "dtype", "quantization",
                    "enforce_eager", "max_num_seqs", "kv_cache_dtype", "trust_remote_code"];
                const nested = { ...(updatedConfig.config || {}) };
                for (const key of settingKeys) {
                    delete updatedConfig[key];
                    delete nested[key];
                }
                if (updatedConfig.config) updatedConfig.config = nested;
                Object.assign(updatedConfig, buildVllmSettings({ maxModelLen, gpuUtil, dtype, quantization, enforceEager }));
                if (parseInt(maxNumSeqs) > 0) updatedConfig.max_num_seqs = parseInt(maxNumSeqs);
                if (kvCacheDtype && kvCacheDtype !== "auto") updatedConfig.kv_cache_dtype = kvCacheDtype;
                if (trustRemoteCode) updatedConfig.trust_remote_code = true;
                updatedConfig.cuda_module_loading = cudaModuleLoading || null;
                updatedConfig.nvidia_disable_cuda_compat = nvidiaDisableCudaCompat || null;
                updatedConfig.required_cuda = cudaVersions.length > 0 ? cudaVersions : null;
            }
            if (isSglang) {
                if (vllmImage.trim()) updatedConfig.image = vllmImage.trim();
                else delete updatedConfig.image;
                if (hfToken) {
                    updatedConfig.env = { ...updatedConfig.env, HF_TOKEN: hfToken }
                }
                updatedConfig.dtype = dtype;
                updatedConfig.max_model_len = parseInt(maxModelLen) || 8192;
                updatedConfig.mem_fraction_static = parseFloat(gpuUtil) || 0.90;
                updatedConfig.quantization = quantization || null;
                updatedConfig.trust_remote_code = trustRemoteCode;
            }
            if (isEmbedding) {
                updatedConfig.port = parseInt(port) || 8080;
                updatedConfig.batch_size = parseInt(batchSize) || 32;
                updatedConfig.max_batch_tokens = parseInt(maxBatchTokens) || 16384;
                updatedConfig.pooling = pooling;
                updatedConfig.required_cpu = parseInt(requiredCpu) || 2;
                updatedConfig.required_ram = parseInt(requiredRam) || 4096;
                updatedConfig.gpu = gpuEnabled;
            }
            if (isTraining) {
                updatedConfig.git_repo = gitRepo
                updatedConfig.training_script = trainingScript
                updatedConfig.dataset_url = datasetUrl
                updatedConfig.hf_token = hfToken
            }
            if (isDiffusion) {
                if (state.diffusionImage.trim()) updatedConfig.image = state.diffusionImage.trim();
                else delete updatedConfig.image;
                updatedConfig.port = parseInt(state.diffusionPort) || 8080;
                updatedConfig.min_vram = parseInt(state.diffusionMinVram) || 8;
                updatedConfig.trust_remote_code = state.diffusionTrustRemoteCode;
                updatedConfig.model_offload = state.diffusionModelOffload;
                updatedConfig.group_offload = state.diffusionGroupOffload;
                if (hfToken) {
                    updatedConfig.env = { ...updatedConfig.env, HF_TOKEN: hfToken }
                }
            }
            const payload: DeploymentData = { configuration: updatedConfig, replicas: replicas, inference_model: inferenceModel || undefined }
            if (isEmbedding) {
                payload.inference_model = updatedConfig.model_id || inferenceModel;
            }
            // Auto-replica fields are sent as top-level properties
            if (state.autoReplicaEnabled) {
                payload.auto_replica_enabled = true;
                payload.tokens_per_second_threshold = parseFloat(state.tokensPerSecondThreshold) || 10;
            } else {
                payload.auto_replica_enabled = false;
                payload.tokens_per_second_threshold = null;
            }
            const autoscaling: Record<string, number> = {};
            if (state.kedaP95Seconds) autoscaling.p95_seconds = parseInt(state.kedaP95Seconds);
            if (state.kedaMaxReplicas) autoscaling.max_replicas = parseInt(state.kedaMaxReplicas);
            if (state.kedaInFlightPerReplica) autoscaling.in_flight_per_replica = parseInt(state.kedaInFlightPerReplica);
            if (state.kedaMinSamples) autoscaling.min_samples = parseInt(state.kedaMinSamples);
            if (Object.keys(autoscaling).length > 0) payload.autoscaling = autoscaling;
            await computeApi.patch(`/deployment/update/${deployment.id || deployment.deployment_id}`, payload)
            toast.success("Configuration updated successfully")
            if (onUpdate) onUpdate()
        } catch {
            toast.error("Failed to update configuration")
        } finally {
            dispatch({ type: 'SET_LOADING', payload: false });
        }
    }

    return (
        <LazyMotion features={domAnimation}>
            <m.div initial={{ opacity: 0, y: 20 }} animate={{ opacity: 1, y: 0 }} className="space-y-6">
                <Header loading={loading} onSave={handleSave} onRefresh={onUpdate} />
                <div className="grid grid-cols-1 lg:grid-cols-3 gap-6">
                    <div className="lg:col-span-2 space-y-6">
                        <GeneralSettings replicas={replicas} inferenceModel={inferenceModel} dispatch={dispatch} />

                        {/* Auto-Replica Section */}
                        {isVllmFamily && (
                            <AutoReplicaSettings
                                autoReplicaEnabled={state.autoReplicaEnabled}
                                tokensPerSecondThreshold={state.tokensPerSecondThreshold}
                                isK8s={deployment?.pool_provider === "k8s"}
                                state={state}
                                dispatch={dispatch}
                            />
                        )}

                        <AnimatePresence mode="wait">
                            {isVllmFamily && <VllmSettings
                                engine={deployment?.engine || ""}
                                vllmImage={vllmImage}
                                maxModelLen={maxModelLen}
                                gpuUtil={gpuUtil}
                                dtype={dtype}
                                enforceEager={enforceEager}
                                maxNumSeqs={maxNumSeqs}
                                kvCacheDtype={kvCacheDtype}
                                trustRemoteCode={trustRemoteCode}
                                cudaModuleLoading={cudaModuleLoading}
                                nvidiaDisableCudaCompat={nvidiaDisableCudaCompat}
                                quantization={quantization}
                                cudaVersions={cudaVersions}
                                isAdvancedOpen={isAdvancedOpen}
                                setIsAdvancedOpen={setIsAdvancedOpen}
                                dispatch={dispatch}
                            />}
                            {isEmbedding && <EmbeddingSettings
                                engine={deployment?.engine || ""}
                                port={port}
                                batchSize={batchSize}
                                maxBatchTokens={maxBatchTokens}
                                pooling={pooling}
                                requiredCpu={requiredCpu}
                                requiredRam={requiredRam}
                                gpuEnabled={gpuEnabled}
                                isAdvancedOpen={isAdvancedOpen}
                                setIsAdvancedOpen={setIsAdvancedOpen}
                                dispatch={dispatch}
                            />}
                            {isTraining && <TrainingSettings gitRepo={gitRepo} trainingScript={trainingScript} datasetUrl={datasetUrl} dispatch={dispatch} />}
                            {isDiffusion && <DiffusionSettings
                                isVideoGen={isVideoGen}
                                diffusionImage={state.diffusionImage}
                                diffusionPort={state.diffusionPort}
                                diffusionMinVram={state.diffusionMinVram}
                                diffusionTrustRemoteCode={state.diffusionTrustRemoteCode}
                                diffusionModelOffload={state.diffusionModelOffload}
                                diffusionGroupOffload={state.diffusionGroupOffload}
                                dispatch={dispatch}
                            />}
                        </AnimatePresence>
                    </div>
                    <div className="space-y-6">
                        <EnvironmentSecrets hfToken={hfToken} dispatch={dispatch} />
                        <ProTip />
                    </div>
                </div>
            </m.div>
        </LazyMotion>
    )
}

function Header({ loading, onSave, onRefresh }: { loading: boolean; onSave: () => void; onRefresh?: () => void }) {
    return (
        <div className="flex items-center justify-between">
            <div className="flex items-center gap-3">
                <div className="p-2 bg-ember-500/10 rounded-lg"><Settings2 className="w-5 h-5 text-ember-500" /></div>
                <div><h2 className="text-xl font-bold tracking-tight">Deployment Configuration</h2><p className="text-sm text-muted-foreground font-mono">Customize engine parameters and runtime settings</p></div>
            </div>
            <div className="flex items-center gap-2">
                <button onClick={() => onRefresh?.()} className="p-2 text-muted-foreground hover:text-foreground hover:bg-muted rounded-lg transition-colors"><RotateCcw className="w-5 h-5" /></button>
                <button onClick={onSave} disabled={loading} className="flex items-center gap-2 px-4 py-2 bg-ember-600 hover:bg-ember-500 text-white rounded-lg font-medium transition-colors shadow-lg shadow-ember-500/20 active:scale-95 disabled:opacity-50">{loading ? <Zap className="w-4 h-4 animate-spin" /> : <Save className="w-4 h-4" />} Save Changes</button>
            </div>
        </div>
    );
}

function GeneralSettings({ replicas, inferenceModel, dispatch }: { replicas: number; inferenceModel: string; dispatch: React.Dispatch<Action> }) {
    return (
        <div className="bg-card border border-border rounded-2xl p-6 hover:border-ember-500/30 transition-colors duration-300">
            <div className="flex items-center gap-2 mb-6 text-foreground"><Server className="w-4 h-4 text-ember-500 dark:text-ember-400" /><h3 className="text-sm font-bold uppercase tracking-wider font-mono">General Settings</h3></div>
            <div className="grid grid-cols-1 md:grid-cols-2 gap-6">
                <div className="space-y-2"><label htmlFor="replicas" className="text-xs font-bold text-muted-foreground uppercase tracking-tighter ml-1">Replicas</label><div className="relative group/input"><input id="replicas" type="number" min="1" value={replicas} onChange={e => dispatch({ type: 'SET_FIELD', field: 'replicas', value: parseInt(e.target.value) })} className="w-full bg-card border border-border rounded-xl px-4 py-3 text-foreground focus:outline-none focus:ring-2 focus:ring-ember-500/40 font-mono" /><div className="absolute right-3 top-3.5 text-muted-foreground pointer-events-none group-focus-within/input:text-ember-500"><Layers className="w-4 h-4" /></div></div></div>
                <div className="space-y-2"><label htmlFor="inference-model" className="text-xs font-bold text-muted-foreground uppercase tracking-tighter ml-1">Inference Model</label><div className="relative group/input"><input id="inference-model" value={inferenceModel} onChange={e => dispatch({ type: 'SET_FIELD', field: 'inferenceModel', value: e.target.value })} className="w-full bg-card border border-border rounded-xl px-4 py-3 text-foreground focus:outline-none focus:ring-2 focus:ring-ember-500/40 font-mono" placeholder="e.g. meta-llama/Llama-3-8B" /><div className="absolute right-3 top-3.5 text-muted-foreground pointer-events-none group-focus-within/input:text-ember-500"><Cloud className="w-4 h-4" /></div></div></div>
            </div>
        </div>
    );
}

function VllmSettings({
    engine, vllmImage, maxModelLen, gpuUtil,
    dtype, enforceEager, maxNumSeqs, kvCacheDtype, trustRemoteCode, cudaModuleLoading, nvidiaDisableCudaCompat, quantization, cudaVersions,
    isAdvancedOpen, setIsAdvancedOpen, dispatch
}: {
    engine: string; vllmImage: string; maxModelLen: string; gpuUtil: string;
    dtype: string; enforceEager: boolean; maxNumSeqs: string;
    kvCacheDtype: string; trustRemoteCode: boolean;
    cudaModuleLoading: string; nvidiaDisableCudaCompat: string; quantization: string;
    cudaVersions: string[];
    isAdvancedOpen: boolean; setIsAdvancedOpen: (open: boolean) => void;
    dispatch: React.Dispatch<Action>
}) {
    const isSglang = engine === "sglang"

    return (
        <m.div initial={{ opacity: 0, x: -20 }} animate={{ opacity: 1, x: 0 }} exit={{ opacity: 0, x: 20 }} className="bg-card border border-border rounded-2xl p-6 hover:border-ember-500/30 transition-colors duration-300">
            <div className="flex items-center gap-2 mb-6 text-foreground"><Zap className="w-4 h-4 text-ember-500 dark:text-ember-400" /><h3 className="text-sm font-bold uppercase tracking-wider font-mono">{isSglang ? "SGLang" : "vLLM"} Optimization</h3></div>
            <div className="space-y-6">
                <div className="space-y-2"><label htmlFor="vllm-image" className="text-xs font-bold text-muted-foreground uppercase tracking-tighter ml-1">Container Image</label><input id="vllm-image" value={vllmImage} onChange={e => dispatch({ type: 'SET_FIELD', field: 'vllmImage', value: e.target.value })} className="w-full bg-card border border-border rounded-xl px-4 py-3 text-foreground focus:outline-none focus:ring-2 focus:ring-ember-500/40 font-mono text-sm" /></div>
                {!isSglang && (<div className="space-y-2">
                    <label className="text-xs font-bold text-muted-foreground uppercase tracking-tighter ml-1">Required CUDA Versions</label>
                    <div className="flex flex-wrap gap-2">
                        {["12.0", "12.1", "12.2", "12.3", "12.4", "12.5", "12.6", "12.7", "12.8", "12.9", "13.0", "13.1", "13.2"].map(v => (
                            <label key={v} className={cn("inline-flex items-center gap-1.5 px-2.5 py-1 rounded-lg border text-xs font-bold cursor-pointer transition-colors", cudaVersions.includes(v) ? "bg-ember-50 border-ember-300 text-ember-700 dark:bg-ember-900/20 dark:border-ember-700 dark:text-ember-400" : "bg-card border-border text-muted-foreground dark:bg-card hover:border-ember-300 dark:hover:border-ember-700")}>
                                <input
                                    type="checkbox"
                                    checked={cudaVersions.includes(v)}
                                    onChange={e => {
                                        const updated = e.target.checked
                                            ? [...cudaVersions, v].sort()
                                            : cudaVersions.filter(c => c !== v);
                                        dispatch({ type: 'SET_FIELD', field: 'cudaVersions', value: updated });
                                    }}
                                    className="sr-only"
                                />
                                {v}
                            </label>
                        ))}
                    </div>
                </div>)}
                <div className="grid grid-cols-1 md:grid-cols-2 gap-6">
                    <div className="space-y-2"><label htmlFor="max-model-len" className="text-xs font-bold text-muted-foreground uppercase tracking-tighter ml-1">Max Model Length</label><input id="max-model-len" placeholder="Auto" value={maxModelLen} onChange={e => dispatch({ type: 'SET_FIELD', field: 'maxModelLen', value: e.target.value })} className="w-full bg-card border border-border rounded-xl px-4 py-3 text-foreground focus:outline-none focus:ring-2 focus:ring-ember-500/40 font-mono" /></div>
                    <div className="space-y-2"><label htmlFor="gpu-util" className="text-xs font-bold text-muted-foreground uppercase tracking-tighter ml-1">{isSglang ? "Mem Fraction Static" : "GPU Util"}</label><input id="gpu-util" placeholder="Auto" value={gpuUtil} onChange={e => dispatch({ type: 'SET_FIELD', field: 'gpuUtil', value: e.target.value })} className="w-full bg-card border border-border rounded-xl px-4 py-3 text-foreground focus:outline-none focus:ring-2 focus:ring-ember-500/40 font-mono" /></div>
                </div>

                {/* Advanced Config Section */}
                <div className="border-t border-border pt-4">
                    <button
                        onClick={() => setIsAdvancedOpen(!isAdvancedOpen)}
                        className="flex items-center gap-2 text-xs font-bold text-muted-foreground uppercase tracking-wider hover:text-ember-500 transition-colors"
                    >
                        {isAdvancedOpen ? <ChevronDown className="w-4 h-4" /> : <ChevronRight className="w-4 h-4" />}
                        Advanced Configuration
                    </button>

                    {isAdvancedOpen && (
                        <m.div
                            initial={{ opacity: 0, height: 0 }}
                            animate={{ opacity: 1, height: "auto" }}
                            exit={{ opacity: 0, height: 0 }}
                            className="mt-4 grid grid-cols-1 md:grid-cols-2 gap-4"
                        >
                            <div className="space-y-2">
                                <label htmlFor="dtype" className="text-xs font-bold text-muted-foreground uppercase tracking-tighter ml-1">Data Type (dtype)</label>
                                <Select id="dtype" value={dtype} onChange={e => dispatch({ type: 'SET_FIELD', field: 'dtype', value: e.target.value })} className="font-mono">
                                    <option value="auto">auto</option>
                                    <option value="float16">float16</option>
                                    <option value="bfloat16">bfloat16</option>
                                    <option value="float32">float32</option>
                                </Select>
                            </div>

                            <div className="space-y-2">
                                <label htmlFor="kv-cache-dtype" className="text-xs font-bold text-muted-foreground uppercase tracking-tighter ml-1">KV Cache dtype</label>
                                <Select id="kv-cache-dtype" value={kvCacheDtype} onChange={e => dispatch({ type: 'SET_FIELD', field: 'kvCacheDtype', value: e.target.value })} className="font-mono">
                                    <option value="auto">auto</option>
                                    <option value="fp8">fp8</option>
                                    <option value="fp8_e4m3">fp8_e4m3</option>
                                    <option value="fp8_e5m2">fp8_e5m2</option>
                                </Select>
                            </div>

                            <div className="space-y-2">
                                <label htmlFor="max-num-seqs" className="text-xs font-bold text-muted-foreground uppercase tracking-tighter ml-1">Max Num Sequences</label>
                                <input id="max-num-seqs" type="number" min="1" placeholder="Auto" value={maxNumSeqs} onChange={e => dispatch({ type: 'SET_FIELD', field: 'maxNumSeqs', value: e.target.value })} className="w-full bg-card border border-border rounded-xl px-4 py-3 text-foreground focus:outline-none focus:ring-2 focus:ring-ember-500/40 font-mono text-sm" />
                            </div>

                            <div className="space-y-2">
                                <label htmlFor="quantization" className="text-xs font-bold text-muted-foreground uppercase tracking-tighter ml-1">Quantization</label>
                                <Select id="quantization" value={quantization} onChange={e => dispatch({ type: 'SET_FIELD', field: 'quantization', value: e.target.value })} className="font-mono">
                                    <option value="">None</option>
                                    <option value="awq">AWQ</option>
                                    <option value="awq_marlin">AWQ Marlin</option>
                                    <option value="gptq">GPTQ</option>
                                    <option value="gptq_marlin">GPTQ Marlin</option>
                                    <option value="fp8">FP8</option>
                                    <option value="bitsandbytes">BitsAndBytes</option>
                                    <option value="gguf">GGUF</option>
                                    <option value="compressed-tensors">Compressed Tensors</option>
                                    <option value="experts_int8">Experts INT8</option>
                                </Select>
                            </div>

                            <div className="flex items-center gap-3">
                                <input
                                    id="trust-remote-code"
                                    type="checkbox"
                                    checked={trustRemoteCode}
                                    onChange={e => dispatch({ type: 'SET_FIELD', field: 'trustRemoteCode', value: e.target.checked })}
                                    className="w-4 h-4 rounded border-border bg-background text-ember-500 focus:ring-ember-500/40"
                                />
                                <label htmlFor="trust-remote-code" className="text-xs font-bold text-muted-foreground uppercase tracking-tighter">Trust Remote Code</label>
                            </div>

                            <div className="flex items-center gap-3">
                                <input
                                    id="enforce-eager"
                                    type="checkbox"
                                    checked={enforceEager}
                                    onChange={e => dispatch({ type: 'SET_FIELD', field: 'enforceEager', value: e.target.checked })}
                                    className="w-4 h-4 rounded border-border bg-background text-ember-500 focus:ring-ember-500/40"
                                />
                                <label htmlFor="enforce-eager" className="text-xs font-bold text-muted-foreground uppercase tracking-tighter">Enforce Eager Mode</label>
                            </div>

                            {!isSglang && (
                            <div className="flex items-center gap-3">
                                <input
                                    id="cuda-module-loading"
                                    type="checkbox"
                                    checked={!!cudaModuleLoading}
                                    onChange={e => dispatch({ type: 'SET_FIELD', field: 'cudaModuleLoading', value: e.target.checked ? "LAZY" : "" })}
                                    className="w-4 h-4 rounded border-border bg-background text-ember-500 focus:ring-ember-500/40"
                                />
                                <label htmlFor="cuda-module-loading" className="text-xs font-bold text-muted-foreground uppercase tracking-tighter">CUDA Module Loading: LAZY</label>
                            </div>
                            )}

                            {!isSglang && (
                            <div className="flex items-center gap-3">
                                <input
                                    id="nvidia-disable-cuda-compat"
                                    type="checkbox"
                                    checked={!!nvidiaDisableCudaCompat}
                                    onChange={e => dispatch({ type: 'SET_FIELD', field: 'nvidiaDisableCudaCompat', value: e.target.checked ? "1" : "" })}
                                    className="w-4 h-4 rounded border-border bg-background text-ember-500 focus:ring-ember-500/40"
                                />
                                <label htmlFor="nvidia-disable-cuda-compat" className="text-xs font-bold text-muted-foreground uppercase tracking-tighter">NVIDIA Disable CUDA Compat</label>
                            </div>
                            )}
                        </m.div>
                    )}
                </div>
            </div>
        </m.div>
    );
}

function EmbeddingSettings({
    engine, port, batchSize, maxBatchTokens, pooling, requiredCpu, requiredRam, gpuEnabled,
    isAdvancedOpen, setIsAdvancedOpen, dispatch
}: {
    engine: string; port: string; batchSize: string; maxBatchTokens: string; pooling: string;
    requiredCpu: string; requiredRam: string; gpuEnabled: boolean;
    isAdvancedOpen: boolean; setIsAdvancedOpen: (open: boolean) => void;
    dispatch: React.Dispatch<Action>
}) {
    return (
        <m.div initial={{ opacity: 0, x: -20 }} animate={{ opacity: 1, x: 0 }} exit={{ opacity: 0, x: 20 }} className="bg-card border border-border rounded-2xl p-6 hover:border-ember-500/30 transition-colors duration-300">
            <div className="flex items-center gap-2 mb-6 text-foreground"><Database className="w-4 h-4 text-ember-500 dark:text-ember-400" /><h3 className="text-sm font-bold uppercase tracking-wider font-mono">Embedding Optimization</h3></div>
            <div className="space-y-6">
                <div className="grid grid-cols-1 md:grid-cols-2 gap-6">
                    {engine === "infinity" && (
                        <div className="space-y-2"><label htmlFor="batch-size" className="text-xs font-bold text-muted-foreground uppercase tracking-tighter ml-1">Batch Size</label><input id="batch-size" type="number" value={batchSize} onChange={e => dispatch({ type: 'SET_FIELD', field: 'batchSize', value: e.target.value })} className="w-full bg-card border border-border rounded-xl px-4 py-3 text-foreground focus:outline-none focus:ring-2 focus:ring-ember-500/40 font-mono" /></div>
                    )}
                    {engine === "tei" && (
                        <div className="space-y-2"><label htmlFor="max-batch-tokens" className="text-xs font-bold text-muted-foreground uppercase tracking-tighter ml-1">Max Batch Tokens</label><input id="max-batch-tokens" type="number" value={maxBatchTokens} onChange={e => dispatch({ type: 'SET_FIELD', field: 'maxBatchTokens', value: e.target.value })} className="w-full bg-card border border-border rounded-xl px-4 py-3 text-foreground focus:outline-none focus:ring-2 focus:ring-ember-500/40 font-mono" /></div>
                    )}
                    <div className="flex items-center gap-3 pt-6">
                        <input
                            id="gpu-enabled"
                            type="checkbox"
                            checked={gpuEnabled}
                            onChange={e => dispatch({ type: 'SET_FIELD', field: 'gpuEnabled', value: e.target.checked })}
                            className="w-4 h-4 rounded border-border bg-background text-ember-500 focus:ring-ember-500/40"
                        />
                        <label htmlFor="gpu-enabled" className="text-xs font-bold text-muted-foreground uppercase tracking-tighter">Enable GPU Acceleration</label>
                    </div>
                </div>

                <div className="border-t border-border pt-4">
                    <button
                        onClick={() => setIsAdvancedOpen(!isAdvancedOpen)}
                        className="flex items-center gap-2 text-xs font-bold text-muted-foreground uppercase tracking-wider hover:text-ember-500 transition-colors"
                    >
                        {isAdvancedOpen ? <ChevronDown className="w-4 h-4" /> : <ChevronRight className="w-4 h-4" />}
                        Advanced Hardware Configuration
                    </button>

                    {isAdvancedOpen && (
                        <m.div
                            initial={{ opacity: 0, height: 0 }}
                            animate={{ opacity: 1, height: "auto" }}
                            exit={{ opacity: 0, height: 0 }}
                            className="mt-4 grid grid-cols-1 md:grid-cols-2 gap-4"
                        >
                            <div className="space-y-2">
                                <label htmlFor="req-cpu" className="text-xs font-bold text-muted-foreground uppercase tracking-tighter ml-1">CPU Cores</label>
                                <input id="req-cpu" type="number" value={requiredCpu} onChange={e => dispatch({ type: 'SET_FIELD', field: 'requiredCpu', value: e.target.value })} className="w-full bg-card border border-border rounded-xl px-4 py-3 text-foreground focus:outline-none focus:ring-2 focus:ring-ember-500/40 font-mono text-sm" />
                            </div>

                            <div className="space-y-2">
                                <label htmlFor="req-ram" className="text-xs font-bold text-muted-foreground uppercase tracking-tighter ml-1">RAM (MB)</label>
                                <input id="req-ram" type="number" value={requiredRam} onChange={e => dispatch({ type: 'SET_FIELD', field: 'requiredRam', value: e.target.value })} className="w-full bg-card border border-border rounded-xl px-4 py-3 text-foreground focus:outline-none focus:ring-2 focus:ring-ember-500/40 font-mono text-sm" />
                            </div>

                            {engine === "tei" && (
                                <div className="space-y-2">
                                    <label htmlFor="pooling-strategy" className="text-xs font-bold text-muted-foreground uppercase tracking-tighter ml-1">Pooling Strategy</label>
                                    <Select id="pooling-strategy" value={pooling} onChange={e => dispatch({ type: 'SET_FIELD', field: 'pooling', value: e.target.value })} className="font-mono">
                                        <option value="cls">CLS</option>
                                        <option value="mean">Mean</option>
                                        <option value="last_token">Last Token</option>
                                    </Select>
                                </div>
                            )}

                            <div className="space-y-2">
                                <label htmlFor="port" className="text-xs font-bold text-muted-foreground uppercase tracking-tighter ml-1">Service Port</label>
                                <input id="port" type="number" value={port} onChange={e => dispatch({ type: 'SET_FIELD', field: 'port', value: e.target.value })} className="w-full bg-card border border-border rounded-xl px-4 py-3 text-foreground focus:outline-none focus:ring-2 focus:ring-ember-500/40 font-mono text-sm" />
                            </div>
                        </m.div>
                    )}
                </div>
            </div>
        </m.div>
    );
}

function TrainingSettings({ gitRepo, trainingScript, datasetUrl, dispatch }: { gitRepo: string; trainingScript: string; datasetUrl: string; dispatch: React.Dispatch<Action> }) {
    return (
        <m.div initial={{ opacity: 0, x: -20 }} animate={{ opacity: 1, x: 0 }} exit={{ opacity: 0, x: 20 }} className="bg-card border border-border rounded-2xl p-6 hover:border-amber-500/30 transition-colors duration-300">
            <div className="flex items-center gap-2 mb-6 text-foreground"><Terminal className="w-4 h-4 text-amber-500 focus:text-amber-400" /><h3 className="text-sm font-bold uppercase tracking-wider font-mono">Training Orchestration</h3></div>
            <div className="space-y-6">
                <div className="space-y-2"><label htmlFor="git-repo" className="text-xs font-bold text-muted-foreground uppercase tracking-tighter ml-1">Git Repository</label><input id="git-repo" value={gitRepo} onChange={e => dispatch({ type: 'SET_FIELD', field: 'gitRepo', value: e.target.value })} className="w-full bg-card border border-border rounded-xl px-4 py-3 text-foreground focus:outline-none focus:ring-2 focus:ring-amber-500/40 font-mono text-sm" placeholder="https://..." /></div>
                <div className="space-y-2"><label htmlFor="training-script" className="text-xs font-bold text-muted-foreground uppercase tracking-tighter ml-1">Training Command</label><textarea id="training-script" rows={3} value={trainingScript} onChange={e => dispatch({ type: 'SET_FIELD', field: 'trainingScript', value: e.target.value })} className="w-full bg-card border border-border rounded-xl px-4 py-3 text-foreground focus:outline-none focus:ring-2 focus:ring-amber-500/40 font-mono text-sm resize-none" /></div>
                <div className="space-y-2"><label htmlFor="dataset-url" className="text-xs font-bold text-muted-foreground uppercase tracking-tighter ml-1">Dataset URL</label><input id="dataset-url" value={datasetUrl} onChange={e => dispatch({ type: 'SET_FIELD', field: 'datasetUrl', value: e.target.value })} className="w-full bg-card border border-border rounded-xl px-4 py-3 text-foreground focus:outline-none focus:ring-2 focus:ring-amber-500/40 font-mono text-sm" /></div>
            </div>
        </m.div>
    );
}

function DiffusionSettings({
    isVideoGen, diffusionImage, diffusionPort, diffusionMinVram,
    diffusionTrustRemoteCode, diffusionModelOffload, diffusionGroupOffload, dispatch
}: {
    isVideoGen: boolean; diffusionImage: string; diffusionPort: string; diffusionMinVram: string;
    diffusionTrustRemoteCode: boolean; diffusionModelOffload: boolean; diffusionGroupOffload: boolean;
    dispatch: React.Dispatch<Action>
}) {
    return (
        <m.div initial={{ opacity: 0, x: -20 }} animate={{ opacity: 1, x: 0 }} exit={{ opacity: 0, x: 20 }} className="bg-card border border-border rounded-2xl p-6 hover:border-ember-500/30 transition-colors duration-300">
            <div className="flex items-center gap-2 mb-6 text-foreground"><Image className="w-4 h-4 text-ember-500 dark:text-ember-400" /><h3 className="text-sm font-bold uppercase tracking-wider font-mono">{isVideoGen ? "Video Generation" : "Image Generation"} Settings</h3></div>
            <div className="space-y-6">
                <div className="space-y-2"><label htmlFor="diffusion-image" className="text-xs font-bold text-muted-foreground uppercase tracking-tighter ml-1">Container Image</label><input id="diffusion-image" placeholder="Use the site image" value={diffusionImage} onChange={e => dispatch({ type: 'SET_FIELD', field: 'diffusionImage', value: e.target.value })} className="w-full bg-card border border-border rounded-xl px-4 py-3 text-foreground focus:outline-none focus:ring-2 focus:ring-ember-500/40 font-mono text-sm" /></div>
                <div className="grid grid-cols-1 md:grid-cols-2 gap-6">
                    <div className="space-y-2"><label htmlFor="diffusion-port" className="text-xs font-bold text-muted-foreground uppercase tracking-tighter ml-1">Service Port</label><input id="diffusion-port" type="number" value={diffusionPort} onChange={e => dispatch({ type: 'SET_FIELD', field: 'diffusionPort', value: e.target.value })} className="w-full bg-card border border-border rounded-xl px-4 py-3 text-foreground focus:outline-none focus:ring-2 focus:ring-ember-500/40 font-mono" /></div>
                    <div className="space-y-2"><label htmlFor="diffusion-min-vram" className="text-xs font-bold text-muted-foreground uppercase tracking-tighter ml-1">Min VRAM (GB)</label><input id="diffusion-min-vram" type="number" min="1" value={diffusionMinVram} onChange={e => dispatch({ type: 'SET_FIELD', field: 'diffusionMinVram', value: e.target.value })} className="w-full bg-card border border-border rounded-xl px-4 py-3 text-foreground focus:outline-none focus:ring-2 focus:ring-ember-500/40 font-mono" /></div>
                </div>
                <div className="grid grid-cols-1 md:grid-cols-3 gap-4">
                    <div className="flex items-center gap-3">
                        <input id="diffusion-trust-remote" type="checkbox" checked={diffusionTrustRemoteCode} onChange={e => dispatch({ type: 'SET_FIELD', field: 'diffusionTrustRemoteCode', value: e.target.checked })} className="w-4 h-4 rounded border-border bg-background text-ember-500 focus:ring-ember-500/40" />
                        <label htmlFor="diffusion-trust-remote" className="text-xs font-bold text-muted-foreground uppercase tracking-tighter">Trust Remote Code</label>
                    </div>
                    <div className="flex items-center gap-3">
                        <input id="diffusion-model-offload" type="checkbox" checked={diffusionModelOffload} onChange={e => dispatch({ type: 'SET_FIELD', field: 'diffusionModelOffload', value: e.target.checked })} className="w-4 h-4 rounded border-border bg-background text-ember-500 focus:ring-ember-500/40" />
                        <label htmlFor="diffusion-model-offload" className="text-xs font-bold text-muted-foreground uppercase tracking-tighter">Model Offload</label>
                    </div>
                    <div className="flex items-center gap-3">
                        <input id="diffusion-group-offload" type="checkbox" checked={diffusionGroupOffload} onChange={e => dispatch({ type: 'SET_FIELD', field: 'diffusionGroupOffload', value: e.target.checked })} className="w-4 h-4 rounded border-border bg-background text-ember-500 focus:ring-ember-500/40" />
                        <label htmlFor="diffusion-group-offload" className="text-xs font-bold text-muted-foreground uppercase tracking-tighter">Group Offload</label>
                    </div>
                </div>
            </div>
        </m.div>
    );
}

const KEDA_TARGETS: { field: Extract<keyof State, `keda${string}`>; label: string; unit?: string; min: number; max: number; fallback: number; hint: string }[] = [
    { field: 'kedaP95Seconds', label: "P95 latency target", unit: "s", min: 1, max: 300, fallback: 10, hint: "Replicas are only added while P95 is above this." },
    { field: 'kedaMaxReplicas', label: "Max replicas", min: 1, max: 50, fallback: 3, hint: "Ceiling KEDA will not scale past." },
    { field: 'kedaInFlightPerReplica', label: "In-flight per replica", min: 1, max: 100, fallback: 3, hint: "Requests one replica is expected to carry." },
    { field: 'kedaMinSamples', label: "Minimum samples", min: 1, max: 1000, fallback: 2, hint: "Below this the window is too quiet to act on." },
];

function KedaTargets({ state, dispatch }: { state: State; dispatch: React.Dispatch<Action> }) {
    return (
        <div className="space-y-4 pt-4 border-t border-border">
            <div>
                <h4 className="text-xs font-bold uppercase tracking-tighter text-muted-foreground">Kubernetes scaling targets</h4>
                <p className="text-[10px] text-muted-foreground font-mono mt-1">
                    Leave a field blank to use the platform default.
                </p>
            </div>
            <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
                {KEDA_TARGETS.map(t => (
                    <div key={t.field} className="space-y-1.5">
                        <label htmlFor={t.field} className="text-xs font-bold text-muted-foreground uppercase tracking-tighter ml-1">
                            {t.label}
                        </label>
                        <div className="relative">
                            <input
                                id={t.field}
                                type="number"
                                min={t.min}
                                max={t.max}
                                step="1"
                                value={String(state[t.field] ?? "")}
                                onChange={e => dispatch({ type: 'SET_FIELD', field: t.field, value: e.target.value })}
                                className="w-full bg-card border border-border rounded-xl px-4 py-3 text-foreground placeholder:text-muted-foreground/50 placeholder:italic focus:outline-none focus:ring-2 focus:ring-ember-500/40 font-mono pr-12"
                                placeholder={`default ${t.fallback}`}
                            />
                            {t.unit && (
                                <span className="absolute right-4 top-1/2 -translate-y-1/2 text-xs text-muted-foreground">{t.unit}</span>
                            )}
                        </div>
                        <p className="text-[10px] text-muted-foreground font-mono">{t.hint}</p>
                    </div>
                ))}
            </div>
        </div>
    );
}

export function AutoReplicaSettings({ autoReplicaEnabled, tokensPerSecondThreshold, isK8s, state, dispatch }: { autoReplicaEnabled: boolean; tokensPerSecondThreshold: string; isK8s: boolean; state: State; dispatch: React.Dispatch<Action> }) {
    return (
        <div className="bg-card border border-border rounded-2xl p-6 hover:border-amber-500/30 transition-colors duration-300">
            <div className="flex items-center gap-2 mb-6 text-foreground">
                <Zap className="w-4 h-4 text-amber-500" />
                <h3 className="text-sm font-bold uppercase tracking-wider font-mono">Auto-Replica</h3>
            </div>
            <div className="space-y-4">
                <div className="flex items-center gap-3">
                    <input
                        id="autoReplicaEnabled"
                        type="checkbox"
                        checked={autoReplicaEnabled}
                        onChange={e => dispatch({ type: 'SET_FIELD', field: 'autoReplicaEnabled', value: e.target.checked })}
                        className="w-4 h-4 rounded border-border bg-background text-ember-500 focus:ring-ember-500/40"
                    />
                    <label htmlFor="autoReplicaEnabled" className="text-xs font-bold text-muted-foreground uppercase tracking-tighter">
                        {isK8s
                            ? "Scale replicas automatically with request load"
                            : "Automatically provision new nodes when throughput degrades"}
                    </label>
                </div>
                {autoReplicaEnabled && !isK8s && (
                    <div className="space-y-2">
                        <label htmlFor="tpsThreshold" className="text-xs font-bold text-muted-foreground uppercase tracking-tighter ml-1">
                            Tokens/sec threshold
                        </label>
                        <div className="relative">
                            <input
                                id="tpsThreshold"
                                type="number"
                                min="0.1"
                                step="0.1"
                                value={tokensPerSecondThreshold}
                                onChange={e => dispatch({ type: 'SET_FIELD', field: 'tokensPerSecondThreshold', value: e.target.value })}
                                className="w-full bg-card border border-border rounded-xl px-4 py-3 text-foreground focus:outline-none focus:ring-2 focus:ring-ember-500/40 font-mono pr-12"
                                placeholder="10"
                            />
                            <span className="absolute right-4 top-1/2 -translate-y-1/2 text-xs text-muted-foreground">tok/s</span>
                        </div>
                        <p className="text-[10px] text-muted-foreground font-mono mt-2">
                            Monitors average tokens/sec over 5-minute windows. Provisions a new pool node when breached.
                        </p>
                    </div>
                )}
                {autoReplicaEnabled && isK8s && <KedaTargets state={state} dispatch={dispatch} />}
            </div>
        </div>
    );
}

function EnvironmentSecrets({ hfToken, dispatch }: { hfToken: string; dispatch: React.Dispatch<Action> }) {
    return (
        <div className="bg-card border border-border rounded-2xl p-6">
            <div className="flex items-center gap-2 mb-6 text-foreground"><ShieldCheck className="w-4 h-4 text-purple-600 dark:text-purple-400" /><h3 className="text-sm font-bold uppercase tracking-wider font-mono">Environment Secrets</h3></div>
            <div className="space-y-2"><label htmlFor="hf-token" className="text-xs font-bold text-muted-foreground uppercase tracking-tighter ml-1">Hugging Face Token</label><input id="hf-token" type="password" value={hfToken} onChange={e => dispatch({ type: 'SET_FIELD', field: 'hfToken', value: e.target.value })} className="w-full bg-card border border-border rounded-xl px-4 py-3 text-foreground focus:outline-none focus:ring-2 focus:ring-purple-500/40 font-mono text-sm" placeholder="hf_••••••••" /><p className="text-[10px] text-muted-foreground font-mono mt-2">Required for gated models.</p></div>
        </div>
    );
}

function ProTip() {
    return (
        <div className="bg-ember-600/10 border border-ember-500/20 rounded-2xl p-6">
            <h4 className="text-sm font-bold text-ember-600 dark:text-ember-400 mb-2">Pro Tip</h4>
            <p className="text-xs text-ember-600/70 dark:text-ember-300/70 leading-relaxed font-mono">Wait for <span className="text-ember-600 dark:text-ember-400 underline">STOPPED</span> state before applying major changes.</p>
        </div>
    );
}
