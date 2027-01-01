import { useRef, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import { Copy } from "lucide-react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { InfoHint } from "@/components/ui/info-hint";
import { Select } from "@/components/ui/select";
import { useAuth } from "@/context/AuthContext";
import { computeApi } from "@/lib/api";
import { cn } from "@/lib/utils";
import { listPoolsPage } from "@/services/poolService";
import { RecipeDetails, validRecipe, type Recipe } from "@/components/deployment/RecipeDetails";

const validName = (name: string) => /^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$/.test(name);

function DeploymentName({ name, onChange }: { name: string; onChange: (value: string) => void }) {
  const invalid = !!name && !validName(name);
  return (
    <div className="space-y-2">
      <label htmlFor="deployment-name" className="font-medium">Deployment name</label>
      <Input id="deployment-name" required maxLength={63} value={name} placeholder="support-chat"
        autoComplete="off" spellCheck={false} aria-invalid={invalid} aria-describedby="name-help"
        onChange={e => onChange(e.target.value)} />
      <p id="name-help" className={cn("text-xs", invalid ? "text-destructive" : "text-muted-foreground")}>
        Use up to 63 lowercase letters or numbers, with hyphens between them.
      </p>
    </div>
  );
}

type Launch = {
  busy: boolean;
  submit: (payload: Record<string, unknown>, onConflict?: () => void) => Promise<void>;
};

export default function NewDeployment() {
  const { user } = useAuth();
  const [params] = useSearchParams();
  if (!user?.org_id) return <p role="status">Select an organization to create a deployment.</p>;
  const audio = params.get("type") === "audio";
  const endpoint = audio || params.get("source") === "endpoint";
  return <Wizard key={JSON.stringify([user.org_id, user.user_id, audio, endpoint])} org={user.org_id} owner={user.user_id} audio={audio} endpoint={endpoint} />;
}

function Wizard({ org, owner, audio, endpoint }: { org: string; owner: string; audio: boolean; endpoint: boolean }) {
  const navigate = useNavigate();
  const cache = useQueryClient();
  const [external, setExternal] = useState(endpoint);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const submitting = useRef(false);

  // Submit directly. Mutation caches and error details can retain endpoint credentials.
  async function submit(payload: Record<string, unknown>, onConflict?: () => void) {
    if (submitting.current) return;
    submitting.current = true;
    setBusy(true);
    setError("");
    try {
      if (external) {
        // Keep upstream validation messages out of the shared HTTP error toast.
        await computeApi.post("/deployment/deploy", payload, { transformResponse: () => null });
      } else {
        await computeApi.post("/deployment/deploy-recipe", payload);
      }
    } catch (err) {
      const status = (err as { response?: { status?: number } })?.response?.status;
      if (!external && status === 409) {
        onConflict?.();
        setError("The recipe changed or this name is already in use. Review the latest recipe and check the name.");
      } else if (external && status === 409) {
        setError("A deployment already uses this name. Choose another name.");
      } else if (status === 403) {
        setError("You don’t have permission to create this deployment.");
      } else {
        setError(external
          ? "Could not connect the endpoint. Check the base URL and re-enter the key if required."
          : "Could not start the deployment. Check the pool and try again.");
      }
      submitting.current = false;
      setBusy(false);
      return;
    }
    for (const queryKey of [["deployments"], ["sandbox-deployments"], ["overview", "deployments"]]) {
      void cache.invalidateQueries({ queryKey });
    }
    toast.success(external ? "Endpoint registered" : "Deployment submitted");
    navigate("/dashboard/deployments");
  }

  return (
    <div className="mx-auto max-w-2xl space-y-6 text-sm">
      <header className="space-y-2">
        <Link to="/dashboard/deployments" className="text-muted-foreground hover:underline">Deployments</Link>
        <h1 className="text-[27px] font-semibold tracking-[-.04em]">New deployment</h1>
      </header>
      <div className="flex flex-wrap gap-5 border-b" role="group" aria-label="Deployment source">
        {[false, true].map(endpoint => (
          <button key={String(endpoint)} type="button" aria-pressed={external === endpoint} disabled={busy}
            onClick={() => { setExternal(endpoint); setError(""); }}
            className={cn("border-b-2 pb-3 font-medium", external === endpoint
              ? "border-foreground" : "border-transparent text-muted-foreground hover:text-foreground")}>
            {endpoint ? "Connect endpoint" : "Deploy a recipe"}
          </button>
        ))}
      </div>
      {external ? <Endpoint busy={busy} submit={submit} audio={audio} owner={owner} org={org} />
        : <PoolForm busy={busy} submit={submit} org={org} />}
      {error && <p role="alert" className="text-destructive">{error}</p>}
    </div>
  );
}

const pageSize = 50;

function PoolForm({ busy, submit, org }: Launch & { org: string }) {
  const [offset, setOffset] = useState(0);
  const [poolId, setPoolId] = useState("");
  const pools = useQuery({
    queryKey: ["deployment-pools", org, offset],
    queryFn: ({ signal }) => listPoolsPage(org, { limit: pageSize, offset, q: "" }, signal),
    refetchOnMount: "always",
    retry: false,
  });
  const available = (pools.data?.pools ?? []).filter(pool =>
    pool.is_active && pool.provider_enabled !== false &&
    !["failed", "error", "stopping", "stopped", "terminating", "terminated"].includes(pool.lifecycle_state?.toLowerCase()));
  const total = pools.data?.total ?? 0;
  const selected = available.find(pool => pool.pool_id === poolId);

  function changePage(next: number) {
    setPoolId("");
    setOffset(next);
  }

  return (
    <div className="space-y-5">
      <div className="space-y-2">
        <div className="flex items-center gap-1">
          <label htmlFor="pool" className="font-medium">Compute pool</label>
          <InfoHint label="Compute pool">Choose where the model should run. For your own servers, connect a worker first and check its GPU count.</InfoHint>
        </div>
        {pools.isError ? (
          <p role="alert">Could not load compute pools. <button className="underline" disabled={pools.isFetching}
            onClick={() => void pools.refetch()}>Retry</button></p>
        ) : pools.isPending ? <p role="status">Loading compute pools…</p> : !available.length ? (
          <p className="text-muted-foreground">{offset || total > pageSize
            ? "No active pools on this page." : "Ask your infrastructure team to attach a compute pool."}</p>
        ) : (
          <Select id="pool" value={selected?.pool_id ?? ""} disabled={busy || pools.isFetching}
            onChange={e => setPoolId(e.target.value)}>
            <option value="">Choose a pool</option>
            {available.map(pool => <option key={pool.pool_id} value={pool.pool_id}>{pool.pool_name}</option>)}
          </Select>
        )}
        {(offset > 0 || total > pageSize) && (
          <nav aria-label="Pool pages" className="flex items-center justify-between">
            <Button variant="outline" size="sm" disabled={!offset || busy || pools.isFetching}
              onClick={() => changePage(offset - pageSize)}>Previous pools</Button>
            <Button variant="outline" size="sm" disabled={offset + pageSize >= total || busy || pools.isFetching}
              onClick={() => changePage(offset + pageSize)}>Next pools</Button>
          </nav>
        )}
      </div>
      {selected && !pools.isError && (
        selected.uses_worker_registration && !selected.connected_workers ? (
          <div className="space-y-2 border p-4">
            <p>{selected.worker_count === 0 ? "No servers have joined this pool yet."
              : selected.connected_workers === 0 ? "All workers are disconnected." : "Worker connection status is unavailable."}</p>
            <Link className="inline-block underline underline-offset-4" to={`/dashboard/compute/pools/${poolId}/workers`}>
              {selected.worker_count === 0 ? "Set up a worker" : "Check workers"}
            </Link>
          </div>
        ) : <RecipeForm key={poolId} org={org} poolId={poolId}
          busy={busy || pools.isFetching} submit={submit} />
      )}
    </div>
  );
}

function RecipeForm({ poolId, org, busy, submit }: Launch & { poolId: string; org: string }) {
  const [selection, setSelection] = useState<Pick<Recipe, "id" | "digest">>();
  const [name, setName] = useState("");
  const recipes = useQuery({
    queryKey: ["deployment-recipes", org, poolId],
    queryFn: async ({ signal }) => {
      const { data } = await computeApi.get<{ recipes: Recipe[] }>("/deployment/recipes", { params: { pool_id: poolId }, signal });
      if (!Array.isArray(data?.recipes) || !data.recipes.every(validRecipe) ||
          new Set(data.recipes.map(recipe => recipe.id)).size !== data.recipes.length) {
        throw new Error("Invalid recipe list");
      }
      return data.recipes;
    },
    staleTime: 0,
    gcTime: 0,
    retry: false,
  });
  if (recipes.isError) return (
    <p role="alert">Could not load approved recipes. <button className="underline" disabled={recipes.isFetching}
      onClick={() => void recipes.refetch()}>Retry</button></p>
  );
  if (!recipes.data) return <p role="status">Loading approved recipes…</p>;
  if (!recipes.data.length) return (
    <div className="space-y-3 border p-5">
      <h2 className="font-semibold">No approved recipes</h2>
      <p>Ask your infrastructure team to approve a recipe for this pool.</p>
      <div className="flex flex-wrap items-center gap-3">
        <code className="select-all break-all text-xs">{poolId}</code>
        <Button type="button" variant="outline" size="sm" onClick={async () => {
          try {
            await navigator.clipboard.writeText(poolId);
            toast.success("Pool ID copied");
          } catch {
            toast.error("Select the pool ID and copy it manually.");
          }
        }}><Copy size={14} />Copy pool ID</Button>
      </div>
    </div>
  );

  // Never silently substitute a new version for the recipe the operator reviewed.
  const recipe = recipes.data.find(item => item.id === selection?.id && item.digest === selection.digest);
  const disabled = busy || recipes.isFetching;
  return (
    <form className="space-y-5" onSubmit={event => {
      event.preventDefault();
      if (disabled || !recipe || !validName(name)) return;
      void submit({ pool_id: poolId, recipe_id: recipe.id, digest: recipe.digest, model_name: name }, () => {
        setSelection(undefined);
        void recipes.refetch();
      });
    }}>
      <div className="space-y-2">
        <div className="flex items-center gap-1">
          <label htmlFor="recipe" className="font-medium">Approved recipe</label>
          <InfoHint label="Approved recipe">A recipe is a model version and the settings your team approved for this pool. Check its GPU needs and measurements before you deploy.</InfoHint>
        </div>
        <Select id="recipe" disabled={disabled} value={recipe?.id ?? ""} onChange={event => {
          const item = recipes.data.find(row => row.id === event.target.value);
          setSelection(item && { id: item.id, digest: item.digest });
        }}>
          <option value="">Choose a recipe</option>
          {recipes.data.map(item => <option key={item.id} value={item.id}>{item.name}</option>)}
        </Select>
        {selection && !recipe && <p role="alert">The selected recipe changed. Choose a recipe to review it again.</p>}
      </div>
      {recipe && (
        <>
          <RecipeDetails recipe={recipe} />
          <fieldset disabled={disabled}><DeploymentName name={name} onChange={setName} /></fieldset>
          <div className="flex justify-end">
            <Button type="submit" disabled={disabled || !validName(name)}>Deploy</Button>
          </div>
        </>
      )}
    </form>
  );
}

function endpointBase(input: string) {
  // Reject ambiguous URLs before the browser can normalize the authority.
  if (!/^https?:\/\/[^/]/i.test(input) || /[\s\\@?#%]/.test(input)) return null;
  try {
    const url = new URL(input);
    if (!url.hostname || url.username || url.password || url.port === "0") return null;
    const path = url.pathname.replace(/\/+$/, "");
    if (/\/(?:chat\/completions|completions|embeddings|rerank|ocr|images(?:\/(?:generations|edits|variations))?|videos(?:\/.*)?|audio(?:\/(?:transcriptions|speech))?|models)$/i.test(path)) return null;
    return url.origin + path;
  } catch {
    return null;
  }
}

function Endpoint({ busy, submit, org, owner, audio }: Launch & { org: string; owner: string; audio: boolean }) {
  const [task, setTask] = useState(audio ? "audio" : "inference");
  const [url, setUrl] = useState("");
  const [model, setModel] = useState("");
  const [name, setName] = useState("");
  const credential = useRef<HTMLInputElement>(null);
  const endpoint = endpointBase(url.trim());
  const secure = endpoint?.startsWith("https://");
  const speech = task === "audio";
  const engine = speech ? "speaches" : "openai";
  const ready = !!endpoint && validName(name) && !!model.trim() && !/\s/.test(model.trim()) && !busy;

  return (
    <form onSubmit={event => {
      event.preventDefault();
      if (!ready) return;
      const key = credential.current?.value.trim() || "";
      if (key && (!secure || !/^[!-~]+$/.test(key))) {
        toast.error("Use HTTPS and enter the API key without spaces.");
        return;
      }
      if (credential.current) credential.current.value = "";
      const upstream = model.trim();
      void submit({
        model_name: name, model_version: "latest", replicas: 1, gpu_per_replica: 0,
        workload_type: "external", engine, endpoint,
        model_type: speech ? "audio_generation" : task, inference_model: upstream,
        configuration: { provider: engine, model: upstream, ...(key && { api_key: key }) },
        owner_id: owner, org_id: org,
      });
    }}>
      <fieldset disabled={busy} className="min-w-0 space-y-5">
        <div className="space-y-2">
          <label htmlFor="task" className="font-medium">Model type</label>
          <Select id="task" value={task} onChange={event => {
            setTask(event.target.value);
            setUrl("");
            setModel("");
          }}>
            <option value="inference">Chat and vision</option>
            <option value="embedding">Embeddings</option>
            <option value="rerank">Document reranking</option>
            <option value="image_generation">Image generation</option>
            <option value="video_generation">Video generation</option>
            <option value="audio">Audio</option>
          </Select>
          <p className="text-muted-foreground">{speech
            ? "Use a Speaches-compatible server. Register separate transcription and speech models individually."
            : task === "image_generation" ? "Use a server that accepts image requests at /v1/images/generations."
            : task === "video_generation" ? "Use a server with a compatible /v1/videos API for creating jobs, checking status and retrieving video."
            : task === "inference" ? "Use a chat server with an OpenAI-compatible API. To read text from images (OCR), choose a vision model and open Read text in Sandbox."
            : task === "rerank" ? "Use a server that accepts a query and documents at /v1/rerank and returns relevance scores."
            : "Use an existing OpenAI-compatible server."}</p>
        </div>
        <div className="space-y-2">
          <label htmlFor="endpoint" className="font-medium">Endpoint URL</label>
          <Input id="endpoint" type="url" required placeholder="https://inference.example.com/v1" autoComplete="off"
            spellCheck={false} value={url} aria-invalid={!!url && !endpoint} aria-describedby="endpoint-help"
            onChange={event => setUrl(event.target.value)} />
          <p id="endpoint-help" className={cn("text-xs", url && !endpoint ? "text-destructive" : "text-muted-foreground")}>
            {url && !endpoint ? "Enter an HTTP or HTTPS base URL without credentials, query parameters, fragments or an operation."
              : endpoint && !secure ? "HTTP sends requests in clear text. Use HTTPS to attach an API key."
                : "Use the API base URL. Private hosts need approval from the gateway operator."}
          </p>
        </div>
        <div className="grid gap-4 sm:grid-cols-2">
          <label className="space-y-2">
            <span className="block font-medium">Model ID</span>
            <Input required autoComplete="off" spellCheck={false} value={model} placeholder="Model on the server"
              onChange={event => setModel(event.target.value)} />
          </label>
          <label className="space-y-2">
            <span className="block font-medium">API key (optional)</span>
            <Input key={url} ref={credential} disabled={!secure} type="password" autoComplete="new-password" spellCheck={false} />
          </label>
        </div>
        <DeploymentName name={name} onChange={setName} />
        <div className="flex flex-wrap items-center justify-between gap-3 border-t pt-5">
          <p className="text-muted-foreground">Test a request after registration.</p>
          <Button type="submit" disabled={!ready}>{busy ? "Registering…" : "Register endpoint"}</Button>
        </div>
      </fieldset>
    </form>
  );
}
