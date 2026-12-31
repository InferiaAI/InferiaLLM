import { Select } from "@/components/ui/select";
import { useState, useRef, useEffect } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { computeApi, INFERENCE_URL } from "@/lib/api";
import { useQuery } from "@tanstack/react-query";
import { toast } from "sonner";
import { Loader2, Bot, User, Trash2, Settings2, ChevronDown } from "lucide-react";
import { Button } from "@/components/ui/button";
import { MediaInterface } from "@/components/sandbox/MediaInterface";
import { cn } from "@/lib/utils";
import { getToken } from "@/lib/tokenStore";
import { ChatInterface } from "@/components/sandbox/ChatInterface";
import { useSandboxChat } from "@/hooks/useSandboxChat";
import type { ChatMessage } from "@/lib/sandboxChatStore";
import { useReadyDeployments, type Deployment } from "@/hooks/useReadyDeployments";

type ModelCategory = "inference" | "embedding" | "image" | "video" | "audio";

interface DeploymentStatus {
  deployment_id: string;
  state: string;
  model_name: string;
  engine?: string;
  model_type?: string;
  configuration?: { workload_type?: string };
}

function linkedDeployment(status: DeploymentStatus | undefined, id: string | null): Deployment | undefined {
  if (!status || status.deployment_id !== id || !status.model_name ||
      !["READY", "RUNNING"].includes(status.state)) return;
  return {
    id, name: status.model_name, modelName: status.model_name, status: status.state,
    model_type: status.model_type || "inference", engine: status.engine, endpointUrl: "",
    workload_type: status.configuration?.workload_type,
  };
}

export default function Sandbox() {
  const [params, setParams] = useSearchParams();
  const requestedId = params.get("deployment");
  const list = useReadyDeployments();
  const page = list.data ?? [];
  // A link can point past the first page. Resolve that exact ID instead of
  // selecting a different model or fetching the entire deployment history.
  const listed = requestedId ? page.find(d => d.id === requestedId) : page[0];
  const linkedId = requestedId && /^[a-f0-9]{8}-(?:[a-f0-9]{4}-){3}[a-f0-9]{12}$/i.test(requestedId)
    ? requestedId : undefined;
  const selectedId = listed?.id ?? linkedId;
  const details = useQuery({
    queryKey: ["deployment-details", selectedId],
    queryFn: async () => {
      const { data } = await computeApi.get<DeploymentStatus>(`/deployment/status/${selectedId}`);
      return data;
    },
    enabled: list.isSuccess && !!selectedId,
    retry: false,
    gcTime: 0,
  });
  const selectedDeployment = listed ?? linkedDeployment(details.data, requestedId);
  const deployments = !listed && selectedDeployment ? [selectedDeployment, ...page] : page;
  const isLoading = list.isLoading || (!listed && details.isLoading);
  const isError = list.isError;
  const effectiveCategory = selectedDeployment ? getCategoryFromModelType(
    selectedDeployment.model_type, selectedDeployment.engine,
    details.data?.configuration?.workload_type ?? selectedDeployment.workload_type,
  ) : "inference";

  return (
    <div className="mx-auto max-w-5xl space-y-5">
      <header className="flex flex-wrap items-center justify-between gap-2">
        <h1 className="text-2xl font-semibold tracking-tight">Sandbox</h1>
        {!isLoading && !isError && deployments.length > 0 && (
          <span className="text-sm text-muted-foreground">{deployments.length} deployment{deployments.length === 1 ? "" : "s"} ready</span>
        )}
      </header>

      {deployments.length > 0 && (
        <div className="flex flex-wrap items-center gap-3">
          <label htmlFor="sandbox-deployment" className="text-sm font-medium">Deployment</label>
          <Select id="sandbox-deployment" value={selectedDeployment?.id ?? ""}
            onChange={event => setParams({ deployment: event.target.value }, { replace: true })} className="sm:w-80">
            {!selectedDeployment && <option value="" disabled>Choose a deployment</option>}
            {deployments.map(dep => <option key={dep.id} value={dep.id}>{dep.name}</option>)}
          </Select>
          {selectedDeployment && (
            <div className="flex flex-wrap items-center gap-3 text-xs text-muted-foreground">
              <span className="capitalize text-emerald-700 dark:text-emerald-400">{selectedDeployment.status.toLowerCase()}</span>
            </div>
          )}
        </div>
      )}

      {!selectedDeployment ? (
        <div className="space-y-2 border border-border bg-card p-8 text-center text-sm">
          <h2 className="font-medium">
            {isLoading ? "Loading deployments…" : isError ? "Could not load deployments" :
              requestedId ? "This deployment is unavailable" : "No deployments are ready yet"}
          </h2>
          {!isLoading && (isError ? (
            <Button variant="outline" size="sm" onClick={() => void list.refetch()}>Retry</Button>
          ) : (
            <p className="text-muted-foreground">
              {deployments.length > 0 && "Choose another deployment or "}
              <Link to="/dashboard/deployments" className="text-foreground underline underline-offset-4">
                {deployments.length > 0 ? "check deployment status" : "View deployments"}
              </Link>
            </p>
          ))}
        </div>
      ) : (
        <section key={selectedId} className="border border-border bg-card">
          {effectiveCategory === "inference" && (
            <div className="flex max-h-[max(420px,calc(100dvh-16rem))] flex-col">
              <ChatInterface deployment={selectedDeployment} />
            </div>
          )}
          {effectiveCategory === "audio" && (
            <div className="space-y-3 p-5 text-sm">
              <p>Select <strong className="break-all">{selectedDeployment.name}</strong> for speech to text or text to speech in a voice agent.</p>
              <Link to="/dashboard/multi-model" className="console-primary">Open Multi-model</Link>
            </div>
          )}
          {effectiveCategory === "embedding" && <EmbeddingInterface deployment={selectedDeployment} />}
          {effectiveCategory === "image" && selectedDeployment.engine === "vllm-omni" && (
            <div className="flex max-h-[max(420px,calc(100dvh-16rem))] flex-col">
              <OmniImageInterface deployment={selectedDeployment} />
            </div>
          )}
          {(effectiveCategory === "video" || (effectiveCategory === "image" && selectedDeployment.engine !== "vllm-omni")) && (
            <MediaInterface key={effectiveCategory} deployment={selectedDeployment} kind={effectiveCategory} />
          )}
        </section>
      )}
    </div>
  );
}

function EmbeddingInterface({ deployment }: { deployment: Deployment }) {
  const [input, setInput] = useState("");
  const [embeddings, setEmbeddings] = useState<number[] | null>(null);
  const [isLoading, setIsLoading] = useState(false);
  const [copied, setCopied] = useState(false);

  const handleGenerate = async () => {
    if (!input.trim() || isLoading) return;
    setIsLoading(true);
    try {
      const inferenceBaseUrl = INFERENCE_URL.replace(/\/$/, "");
      const token = getToken();
      const response = await fetch(`${inferenceBaseUrl}/v1/embeddings`, {
        method: "POST",
        headers: { "Content-Type": "application/json", "Authorization": `Bearer ${token}`, "x-sandbox": "true" },
        body: JSON.stringify({ model: deployment.modelName, input: input.trim() }),
      });
      if (!response.ok) throw new Error(`API Error: ${response.status}`);
      const data = await response.json();
      const embedding = data.data?.[0]?.embedding;
      if (embedding) setEmbeddings(embedding);
      else throw new Error("No embedding returned");
    } catch (error) {
      toast.error(error instanceof Error ? error.message : "Failed");
    } finally {
      setIsLoading(false);
    }
  };

  const handleCopy = () => {
    if (embeddings) {
      navigator.clipboard.writeText(JSON.stringify(embeddings));
      setCopied(true);
      setTimeout(() => setCopied(false), 2000);
    }
  };

  return (
    <div className="space-y-4 p-4 sm:p-6">
      <div className="space-y-3">
        <textarea value={input} onChange={(e) => setInput(e.target.value)} aria-label="Text to embed" placeholder="Enter text to embed…" className="w-full h-24 px-3 py-2 border bg-background text-sm resize-none" disabled={isLoading} />
        <div className="flex justify-between items-center">
          <Button onClick={handleGenerate} disabled={!input.trim() || isLoading}>
            {isLoading ? "Computing…" : "Compute embeddings"}
          </Button>
          {embeddings && <span className="text-xs text-muted-foreground">{embeddings.length} dimensions</span>}
        </div>
      </div>
      <div className="overflow-y-auto">
        {embeddings && (
          <div className="space-y-2">
            <div className="flex justify-between">
              <h4 className="text-sm font-medium">Embedding Vector</h4>
              <button onClick={handleCopy} className="text-xs">{copied ? "Copied!" : "Copy"}</button>
            </div>
            <div className="p-3 bg-muted border font-mono text-xs overflow-x-auto max-h-64">
              [{embeddings.slice(0, 50).map((v) => v.toFixed(6)).join(", ")}{embeddings.length > 50 && ` ... +${embeddings.length - 50} more`}]
            </div>
          </div>
        )}
      </div>
    </div>
  );
}

interface OmniParams {
  height: number;
  width: number;
  steps: number;
  cfgScale: number;
  seed: number;
  negativePrompt: string;
}

// Legacy Omni deployments use chat. The gateway resolves image_generation
// deployments only through its images API, even when the engine is the same.
function OmniImageInterface({ deployment }: { deployment: Deployment }) {
  const { messages, send, clear, isLoading } = useSandboxChat(deployment.id, {
    modelName: deployment.modelName,
    isImageModel: deployment.model_type === "image_generation",
  });
  const [prompt, setPrompt] = useState("");
  const [showParams, setShowParams] = useState(false);
  const [confirmClear, setConfirmClear] = useState(false);
  const [params, setParams] = useState<OmniParams>({
    height: 1024,
    width: 1024,
    steps: 50,
    cfgScale: 4.0,
    seed: 0,
    negativePrompt: "",
  });
  const messagesEndRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (messagesEndRef.current) messagesEndRef.current.scrollTop = messagesEndRef.current.scrollHeight;
  }, [messages]);

  const handleClear = () => {
    if (!confirmClear) {
      setConfirmClear(true);
      setTimeout(() => setConfirmClear(false), 3000);
      return;
    }
    clear();
    setConfirmClear(false);
  };

  const handleGenerate = async (e: React.FormEvent) => {
    e.preventDefault();
    const trimmed = prompt.trim();
    if (!trimmed || isLoading) return;
    setConfirmClear(false);
    setPrompt("");
    const extraBody: Record<string, unknown> = {
      height: params.height,
      width: params.width,
      num_inference_steps: params.steps,
      true_cfg_scale: params.cfgScale,
    };
    if (params.seed > 0) extraBody.seed = params.seed;
    if (params.negativePrompt.trim()) extraBody.negative_prompt = params.negativePrompt.trim();
    await send(trimmed, extraBody);
  };

  const updateParam = <K extends keyof OmniParams>(key: K, value: OmniParams[K]) =>
    setParams((prev) => ({ ...prev, [key]: value }));

  return (
    <div className="flex min-h-0 flex-auto flex-col">
      {/* Header row: params toggle + clear button */}
      <div className="flex items-center justify-between border-b">
        <button
          aria-expanded={showParams}
          onClick={() => setShowParams((p) => !p)}
          className="flex flex-1 items-center justify-between px-4 py-2 text-left text-sm hover:bg-muted/50"
        >
          <span className="flex items-center gap-2">
            <Settings2 className="w-4 h-4" />
            Settings
          </span>
          <ChevronDown className={cn("w-4 h-4 transition-transform", showParams && "rotate-180")} />
        </button>
        <button
          onClick={handleClear}
          disabled={messages.length === 0 || isLoading}
          className={cn(
            "mx-2 flex shrink-0 items-center gap-1.5 px-2.5 py-1 text-xs font-medium transition-colors disabled:opacity-40",
            confirmClear
              ? "bg-red-500/15 text-red-600 hover:bg-red-500/25"
              : "text-muted-foreground hover:bg-muted",
          )}
        >
          <Trash2 className="h-3.5 w-3.5" />
          {confirmClear ? "Confirm?" : "Clear"}
        </button>
      </div>

      {/* Collapsible generation params */}
      {showParams && (
        <div className="max-h-[30dvh] overflow-y-auto border-b px-4 pb-3 pt-2">
          <div className="grid grid-cols-2 gap-3 sm:grid-cols-3">
            <div>
              <label htmlFor="omni-height" className="mb-1 block text-xs font-medium">Height</label>
              <input id="omni-height"
                type="number" step="64" min="256" max="2048"
                value={params.height}
                onChange={(e) => updateParam("height", parseInt(e.target.value) || 1024)}
                className="w-full border bg-background px-3 py-1.5 text-sm"
              />
            </div>
            <div>
              <label htmlFor="omni-width" className="mb-1 block text-xs font-medium">Width</label>
              <input id="omni-width"
                type="number" step="64" min="256" max="2048"
                value={params.width}
                onChange={(e) => updateParam("width", parseInt(e.target.value) || 1024)}
                className="w-full border bg-background px-3 py-1.5 text-sm"
              />
            </div>
            <div>
              <label htmlFor="omni-steps" className="mb-1 block text-xs font-medium">Steps</label>
              <input id="omni-steps"
                type="number" min="1" max="100"
                value={params.steps}
                onChange={(e) => updateParam("steps", parseInt(e.target.value) || 50)}
                className="w-full border bg-background px-3 py-1.5 text-sm"
              />
            </div>
            <div>
              <label htmlFor="omni-cfgScale" className="mb-1 block text-xs font-medium">CFG Scale</label>
              <input id="omni-cfgScale"
                type="number" min="1" max="20" step="0.1"
                value={params.cfgScale}
                onChange={(e) => updateParam("cfgScale", parseFloat(e.target.value) || 4.0)}
                className="w-full border bg-background px-3 py-1.5 text-sm"
              />
            </div>
            <div>
              <label htmlFor="omni-seed" className="mb-1 block text-xs font-medium">Seed (0 = random)</label>
              <input id="omni-seed"
                type="number" min="0"
                value={params.seed}
                onChange={(e) => updateParam("seed", parseInt(e.target.value) || 0)}
                className="w-full border bg-background px-3 py-1.5 text-sm"
              />
            </div>
            <div>
              <label htmlFor="omni-negativePrompt" className="mb-1 block text-xs font-medium">Negative Prompt</label>
              <input id="omni-negativePrompt"
                type="text"
                value={params.negativePrompt}
                onChange={(e) => updateParam("negativePrompt", e.target.value)}
                placeholder="What to avoid..."
                className="w-full border bg-background px-3 py-1.5 text-sm"
              />
            </div>
          </div>
        </div>
      )}

      {/* Message thread */}
      <div ref={messagesEndRef} className={cn("min-h-0 flex-auto space-y-4 overflow-y-auto", messages.length > 0 && "p-4")}>
        {messages.map(msg => <OmniImageMessage key={msg.id} message={msg} />)}
        {isLoading && (
          <div className="flex items-center gap-2 text-sm text-muted-foreground">
            <Loader2 className="h-4 w-4 animate-spin" />
            Generating image…
          </div>
        )}
      </div>

      {/* Prompt input */}
      <form onSubmit={handleGenerate} className="border-t p-4">
        <div className="flex gap-2">
          <input
            type="text"
            value={prompt}
            onChange={(e) => setPrompt(e.target.value)}
            aria-label="Image prompt" placeholder="Describe the image…"
            disabled={isLoading}
            className="min-w-0 flex-1 border bg-background px-4 py-2 text-sm outline-none focus:ring-1 focus:ring-ring"
          />
          <Button type="submit" disabled={!prompt.trim() || isLoading}>
            {isLoading ? "Generating…" : "Generate"}
          </Button>
        </div>
      </form>
    </div>
  );
}

function OmniImageMessage({ message }: { message: ChatMessage }) {
  const isUser = message.role === "user";
  return (
    <div className={cn("flex gap-3", isUser ? "flex-row-reverse" : "flex-row")}>
      <div
        className={cn(
          "flex h-8 w-8 shrink-0 items-center justify-center",
          isUser ? "bg-muted" : "bg-muted dark:bg-card",
        )}
      >
        {isUser ? (
          <User className="h-4 w-4 text-foreground" />
        ) : (
          <Bot className="h-4 w-4 text-muted-foreground" />
        )}
      </div>
      <div
        className={cn(
          "max-w-[85%] flex-1  p-3",
          isUser
            ? "border border-border bg-background"
            : "border border-border bg-muted",
        )}
      >
        {isUser ? (
          <p className="whitespace-pre-wrap text-sm">{message.content}</p>
        ) : message.imageUrl ? (
          <img
            src={message.imageUrl}
            alt="Generated"
            className="max-w-full "
          />
        ) : (
          <p className="text-sm italic text-muted-foreground">
            {message.content || "No image generated"}
          </p>
        )}
      </div>
    </div>
  );
}

function getCategoryFromModelType(modelType?: string, engine?: string, workloadType?: string): ModelCategory {
  if (modelType === "audio_generation" || engine === "speaches") return "audio";
  if (modelType === "embedding" || engine === "infinity" || engine === "tei") return "embedding";
  if (modelType === "video_generation" || workloadType === "video") return "video";
  if (modelType === "image_generation" || engine === "inferia-diffusion" || engine === "vllm-omni") return "image";
  return "inference";
}
