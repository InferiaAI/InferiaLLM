import { useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { AudioLines, Columns2, FileCheck2, Play, Plus, RefreshCw, Square, Trash2 } from "lucide-react";
import { isAxiosError } from "axios";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Select } from "@/components/ui/select";
import { useAuth } from "@/context/AuthContext";
import { cn } from "@/lib/utils";
import { runModelSet, type Config, type Stage, type StageResult } from "@/lib/modelSets";
import { listSets, pageSize, removeSet, saveSet, useOptions, type SavedSet } from "@/services/modelSetService";

const initial: Config = {
  name: "", mode: "voice", primary_id: "", secondary_id: null,
  transcription_id: null, speech_id: null, voice: "alloy",
  instructions: "", temperature: 0.3, max_tokens: 256, timeout_seconds: 60,
};
const modes = [
  { mode: "voice", title: "Voice agent", icon: AudioLines },
  { mode: "review", title: "Draft and review", icon: FileCheck2 },
  { mode: "compare", title: "Compare", icon: Columns2 },
] as const;
type Slot = { stage: Stage; label: string };
const slots: Record<Config["mode"], Slot[]> = {
  voice: [
    { stage: "transcription", label: "Speech to text" },
    { stage: "primary", label: "Response model" },
    { stage: "speech", label: "Text to speech" },
  ],
  review: [{ stage: "primary", label: "Draft" }, { stage: "secondary", label: "Reviewer" }],
  compare: [{ stage: "primary", label: "Model A" }, { stage: "secondary", label: "Model B" }],
};

function Recording({ blob }: { blob: Blob }) {
  const player = useRef<HTMLAudioElement>(null);
  useEffect(() => {
    const url = URL.createObjectURL(blob);
    player.current!.src = url;
    return () => URL.revokeObjectURL(url);
  }, [blob]);
  return <audio className="w-full" controls aria-label="Voice reply" ref={player} />;
}

function Results({ mode, results }: { mode: Config["mode"]; results: Partial<Record<Stage, StageResult>> }) {
  if (!Object.keys(results).length) return null;
  return <section aria-label="Results" aria-live="polite" className={cn(
    "grid divide-y border", mode === "compare" && "sm:grid-cols-2 sm:divide-x sm:divide-y-0",
  )}>
    {slots[mode].map(({ stage, label }) => {
      const result = results[stage];
      if (!result) return null;
      return <article className="min-w-0 space-y-3 p-5" key={stage}>
        <div className="flex flex-wrap items-baseline justify-between gap-2">
          <h3 className="font-semibold">{label}</h3>
          <span className="text-xs tabular-nums text-muted-foreground">
            {result.status === "running" ? "Running…" : [
              result.ms != null && result.ms + " ms", result.tokens != null && result.tokens + " tokens",
            ].filter(Boolean).join(" · ")}
          </span>
        </div>
        {result.error && <p role="alert">{result.error}</p>}
        {result.text && <p className="whitespace-pre-wrap break-words leading-6">{result.text}</p>}
        {result.audio && <Recording blob={result.audio}/>}
      </article>;
    })}
  </section>;
}

export default function MultiModel() {
  const { user } = useAuth();
  return <Editor key={user?.org_id} org={user?.org_id ?? ""}/>;
}

function Editor({ org }: { org: string }) {
  const { hasPermission } = useAuth();
  const cache = useQueryClient();
  const [saved, setSaved] = useState<SavedSet>();
  const [config, setConfig] = useState(initial);
  const [offset, setOffset] = useState(0);
  const [search, setSearch] = useState("");
  const [query, setQuery] = useState("");
  const [prompt, setPrompt] = useState("");
  const [file, setFile] = useState<File>();
  const [results, setResults] = useState<Partial<Record<Stage, StageResult>>>({});
  const [running, setRunning] = useState(false);
  const [writing, setWriting] = useState(false);
  const [error, setError] = useState("");
  const controller = useRef<AbortController | null>(null);
  const upload = useRef<HTMLInputElement>(null);

  useEffect(() => () => controller.current?.abort(), []);
  useEffect(() => {
    const timer = setTimeout(() => setQuery(search.trim()), 250);
    return () => clearTimeout(timer);
  }, [search]);

  const voice = config.mode === "voice";
  const directory = useQuery({
    queryKey: ["model-sets", org, offset], queryFn: ({ signal }) => listSets(offset, signal),
    enabled: !!org, retry: false,
  });
  const chat = useOptions(org, "inference", [config.primary_id, config.secondary_id], query);
  const audio = useOptions(org, "audio_generation", [config.transcription_id, config.speech_id], query, voice);
  const all = [...(chat.data?.items ?? []), ...(voice ? audio.data?.items ?? [] : [])];
  const loading = chat.isPending || (voice && audio.isPending);
  const failed = chat.isError || (voice && audio.isError);
  const complete = slots[config.mode].every(({ stage }) =>
    all.some(item => item.id === config[`${stage}_id`] &&
      item.model_type === (stage === "speech" || stage === "transcription" ? "audio_generation" : "inference")));
  const canSave = hasPermission(saved ? "deployment:update" : "deployment:create");
  const busy = running || writing;
  const currentPage = directory.data?.items ?? [];
  const total = directory.data?.total ?? 0;
  const missingChat = !query && (chat.data?.items.length ?? 0) < (voice ? 1 : 2);
  const missingAudio = !query && voice && !audio.data?.items.length;

  function update(patch: Partial<Config>) {
    setConfig(previous => ({ ...previous, ...patch }));
    setResults({});
    setError("");
  }
  function reset(record?: SavedSet) {
    setSaved(record);
    if (record) {
      const fields = Object.keys(initial) as (keyof Config)[];
      setConfig(Object.fromEntries(fields.map(key => [key, record[key]])) as Config);
    } else setConfig(initial);
    setPrompt("");
    setFile(undefined);
    if (upload.current) upload.current.value = "";
    setSearch("");
    setQuery("");
    setResults({});
    setError("");
  }
  function changeMode(mode: Config["mode"]) {
    if (mode === config.mode) return;
    update({ mode, transcription_id: null, speech_id: null, secondary_id: mode === "voice" ? null : config.secondary_id });
    setFile(undefined);
    setSearch("");
    setQuery("");
  }
  async function persist(remove = false) {
    if (busy) return;
    if (remove && (!saved || !window.confirm('Delete “' + saved.name + '”? The deployments will keep running.'))) return;
    setWriting(true);
    setError("");
    try {
      if (remove && saved) {
        await removeSet(saved);
        reset();
        setOffset(0);
      } else {
        const result = await saveSet({ ...config, name: config.name.trim(), voice: config.voice.trim() || "alloy" }, saved);
        setSaved(result);
        setConfig(previous => ({ ...previous, name: result.name }));
      }
      toast.success(remove ? "Configuration deleted" : "Configuration saved");
      await cache.invalidateQueries({ queryKey: ["model-sets", org] });
    } catch (e) {
      const status = isAxiosError(e) ? e.response?.status : null;
      setError(status === 409 ? "This name is taken or the saved version changed. Refresh and reopen the configuration."
        : status === 422 ? "Check the model choices and limits." : "Could not update this configuration.");
    } finally { setWriting(false); }
  }
  async function run() {
    const input = voice ? file : prompt.trim();
    if (!input || !complete || controller.current) return;
    const task = new AbortController();
    controller.current = task;
    setRunning(true);
    setError("");
    setResults({});
    try {
      // Resolve the selected IDs again immediately before sending user data.
      const fresh = await Promise.all(voice ? [chat.refetch(), audio.refetch()] : [chat.refetch()]);
      if (fresh.some(r => r.isError)) throw new Error("Could not verify the selected deployments.");
      if (task.signal.aborted) return;
      await runModelSet(config, fresh.flatMap(r => r.data?.items ?? []), input, task.signal,
        result => setResults(previous => ({ ...previous, [result.stage]: result })));
    } catch (e) {
      if (!task.signal.aborted) setError(e instanceof Error ? e.message : "Test failed.");
    } finally {
      if (task.signal.aborted) { setResults({}); setError("Test stopped."); }
      controller.current = null;
      setRunning(false);
    }
  }

  return <div className="space-y-6 text-sm">
    <header className="flex flex-wrap items-center justify-between gap-3">
      <h1 className="text-[27px] font-semibold leading-9 tracking-[-.04em]">Multi-model</h1>
      <div className="flex min-w-0 flex-wrap items-center gap-2">
        {(total > 0 || saved) && <Select disabled={busy} aria-label="Saved configurations" className="w-52"
          value={saved?.id ?? ""} onChange={e => reset(currentPage.find(s => s.id === e.target.value))}>
          <option value="">New configuration</option>
          {saved && !currentPage.some(s => s.id === saved.id) && <option value={saved.id}>{saved.name}</option>}
          {currentPage.map(s => <option key={s.id} value={s.id}>{s.name}</option>)}
        </Select>}
        {(offset > 0 || total > pageSize) && <>
          <Button variant="outline" disabled={!offset || busy} onClick={() => setOffset(offset - pageSize)}>Previous</Button>
          <Button variant="outline" disabled={offset + pageSize >= total || busy} onClick={() => setOffset(offset + pageSize)}>Next</Button>
        </>}
        <Button variant="outline" size="icon" aria-label="Refresh models and configurations" disabled={busy}
          onClick={() => { void directory.refetch(); void chat.refetch(); if (voice) void audio.refetch(); }}><RefreshCw size={15}/></Button>
        {saved && <Button variant="outline" disabled={busy} onClick={() => reset()}><Plus size={15}/>New</Button>}
      </div>
    </header>
    {directory.isError && <p role="alert">Could not load saved configurations. Refresh to try again.</p>}
    <fieldset disabled={busy} className="min-w-0 space-y-5">
      <div role="group" aria-label="Mode" className="flex flex-wrap gap-x-5 border-b">
        {modes.map(({ mode, title, icon: Icon }) =>
          <button key={mode} type="button" aria-pressed={config.mode === mode} onClick={() => changeMode(mode)}
            className={cn("-mb-px flex items-center gap-2 border-b-2 py-3 font-medium", config.mode === mode
              ? "border-foreground" : "border-transparent text-muted-foreground hover:text-foreground")}>
            <Icon size={16}/>{title}
          </button>)}
      </div>
      {(search || query || chat.data?.more || (voice && audio.data?.more)) &&
        <Input type="search" maxLength={128} className="max-w-sm" aria-label="Find a deployment" placeholder="Find a deployment"
          value={search} onChange={e => setSearch(e.target.value)}/>}
      <div className="border">
        <div className={cn("grid gap-5 p-5", voice ? "md:grid-cols-3" : "sm:grid-cols-2")}>
          {slots[config.mode].map(({ label, stage }) => {
            const key = `${stage}_id` as const;
            const source = stage === "transcription" || stage === "speech" ? audio : chat;
            const options = (source.data?.items ?? []).filter(item =>
              stage === "primary" ? item.id !== config.secondary_id : stage !== "secondary" || item.id !== config.primary_id);
            const value = config[key] || "";
            return <label className="min-w-0 space-y-2" key={stage}>
              <span className="block font-medium">{label}</span>
              <Select aria-label={label} value={value} disabled={source.isPending || source.isError || !options.length}
                onChange={e => update({ [key]: e.target.value || (key === "primary_id" ? "" : null) })}>
                <option value="">{source.isPending ? "Loading…" : options.length ? "Select a deployment" : "None available"}</option>
                {value && !options.some(d => d.id === value) && <option disabled value={value}>Unavailable</option>}
                {options.map(d => <option key={d.id} value={d.id}>{d.name}</option>)}
              </Select>
            </label>;
          })}
        </div>
        {failed ? <p role="alert" className="px-5 pb-5">Could not load deployments. Refresh to try again.</p>
          : !loading && (missingChat || missingAudio) && <p className="px-5 pb-5 text-muted-foreground">
            {missingAudio ? "Connect speech recognition and speech synthesis to test a voice agent." :
              voice ? "Deploy a chat model to generate replies." : "This mode needs two running chat deployments."}{" "}
            <Link className="font-medium text-foreground underline underline-offset-4"
              to={hasPermission("deployment:create") ? "/dashboard/deployments/new" + (missingAudio ? "?type=audio" : "") : "/dashboard/deployments"}>
              {hasPermission("deployment:create") ? "New deployment" : "View deployments"}
            </Link>
          </p>}
        <details className="border-t">
          <summary className="cursor-pointer px-5 py-3 font-medium">Response settings</summary>
          <div className="grid gap-4 px-5 pb-5 sm:grid-cols-3">
            <label className="space-y-2 sm:col-span-3">Instructions
              <textarea className="block w-full border bg-background p-3" rows={2} maxLength={2000}
                value={config.instructions} onChange={e => update({instructions: e.target.value})}/>
            </label>
            {voice && <label className="space-y-2 sm:col-span-3">Voice
              <Input maxLength={64} value={config.voice} onChange={e => update({voice: e.target.value})}/>
            </label>}
            {([["temperature", "Temperature", 0, 2, 0.1], ["max_tokens", "Max output tokens", 1, 4096, 1],
              ["timeout_seconds", "Time limit (seconds)", 5, 180, 1]] as const).map(([key, title, min, max, step]) =>
                <label key={key} className="space-y-2">{title}
                  <Input type="number" min={min} max={max} step={step} value={Number.isFinite(config[key]) ? config[key] : ""}
                    onChange={e => update({[key]: e.target.valueAsNumber})}/>
                </label>)}
          </div>
        </details>
        {(canSave || saved) && <div className="flex flex-wrap items-center gap-2 border-t bg-sidebar px-5 py-3">
          <Input className="min-w-36 max-w-sm flex-1" aria-label="Configuration name" placeholder="Configuration name"
            readOnly={!canSave} maxLength={80} value={config.name} onChange={e => setConfig({...config, name:e.target.value})}/>
          {canSave && <Button variant="outline" disabled={!complete || !config.name.trim() || failed}
            onClick={() => void persist()}>{saved ? "Save changes" : "Save configuration"}</Button>}
          {saved && hasPermission("deployment:delete") && <Button variant="ghost" size="icon"
            aria-label="Delete configuration" onClick={() => void persist(true)}><Trash2 size={16}/></Button>}
        </div>}
      </div>
    </fieldset>
    <section className="space-y-3">
      <h2 className="text-lg font-semibold">{voice ? "Test a voice message" : config.mode === "compare" ? "Compare responses" : "Test a review"}</h2>
      <div className="flex flex-wrap items-end gap-3">
        {voice ? <Input ref={upload} type="file" accept="audio/*" aria-label="Voice message" disabled={busy}
          className="h-auto min-w-48 flex-1 p-2 file:mr-3 file:border-0 file:bg-muted file:px-3 file:py-2 file:text-foreground"
          onChange={e => { setFile(e.target.files?.[0]); setResults({}); setError(""); }}/>
          : <textarea value={prompt} onChange={e => { setPrompt(e.target.value); setResults({}); setError(""); }}
            aria-label="Test message" rows={3} maxLength={16000} disabled={busy} placeholder="Enter a message"
            className="min-w-48 flex-1 border border-input bg-background p-3"/>}
        {running ? <Button variant="outline" onClick={() => controller.current?.abort()}><Square size={14}/>Stop</Button>
          : <Button onClick={() => void run()} disabled={!complete || failed || writing || !(voice ? file : prompt.trim())}>
            <Play size={14}/>Run test</Button>}
      </div>
    </section>
    {error && !Object.values(results).some(r => r.error && error.endsWith(r.error)) && <p role="alert">{error}</p>}
    <Results mode={config.mode} results={results}/>
  </div>;
}
