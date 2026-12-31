import { Select } from "@/components/ui/select";
import { useEffect, useRef, useState, type FormEvent } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { INFERENCE_URL } from "@/lib/api";
import { getToken } from "@/lib/tokenStore";
import { cn } from "@/lib/utils";
import type { Deployment } from "@/hooks/useReadyDeployments";

const endpoints = { Generate: "generations", Edit: "edits", Extend: "extensions", Variations: "variations" };
type Mode = keyof typeof endpoints;
type MediaProps = { kind: "image" | "video"; deployment: Deployment };
type Output = { url?: string; video_url?: string; b64_json?: string; id?: string };
type Result = Output & { data?: Output[]; status?: string; error?: string };
const field = "block mt-1 h-10 w-full border border-input bg-background px-3 text-sm";
const sizes = {
  image: ["512x512", "768x768", "1024x1024", "1024x576", "576x1024"],
  video: ["720x1280", "1280x720", "1024x1024"],
};

export function MediaInterface({ kind, deployment }: MediaProps) {
  const [mode, setMode] = useState<Mode>("Generate");
  const modes: Mode[] = ["Generate", "Edit", kind === "image" ? "Variations" : "Extend"];
  return (
    <>
      <div className="flex flex-wrap border-b border-border">
        {modes.map(option => (
          <Button key={option} variant="ghost" aria-pressed={mode === option} onClick={() => setMode(option)}
            className={cn("-mb-px rounded-none border-b-2", mode === option ? "border-foreground" : "border-transparent text-muted-foreground")}>
            {option}
          </Button>
        ))}
      </div>
      <MediaForm key={mode} kind={kind} deployment={deployment} mode={mode} />
    </>
  );
}

function asBase64(file: File) {
  return new Promise<string>((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result).split(",")[1]);
    reader.onerror = () => reject(new Error("Could not read the selected file."));
    reader.readAsDataURL(file);
  });
}

function outputUrls(data: Result) {
  return (data.data?.length ? data.data : [data]).flatMap(item => {
    const url = item.url || item.video_url;
    if (url) return [url];
    return item.b64_json ? ["data:image/png;base64," + item.b64_json] : [];
  });
}

const base = INFERENCE_URL.replace(/\/$/, "") + "/v1";

async function pollVideo(id: string, model: string, signal: AbortSignal) {
  const url = `${base}/videos/${encodeURIComponent(id)}?model=${encodeURIComponent(model)}`;
  for (let attempt = 0; attempt < 60; attempt++) {
    await new Promise(resolve => setTimeout(resolve, 2000));
    signal.throwIfAborted();
    const response = await fetch(url, { headers: { Authorization: `Bearer ${getToken()}`, "x-sandbox": "true" }, signal });
    if (response.status >= 500) continue;
    if (!response.ok) throw new Error("Could not check the video job.");
    const result: Result = await response.json();
    if (result.status === "failed") throw new Error(result.error || "Video processing failed.");
    const urls = outputUrls(result);
    if (urls.length) return urls;
  }
  throw new Error("Video generation timed out.");
}

function MediaForm({ kind, mode, deployment }: MediaProps & { mode: Mode }) {
  const [outputs, setOutputs] = useState<string[]>([]);
  const [loading, setLoading] = useState(false);
  const job = useRef<AbortController | null>(null);
  useEffect(() => () => job.current?.abort(), []);
  const isImage = kind === "image";
  const generate = mode === "Generate";
  const requiresPrompt = generate || mode === "Extend" || (isImage && mode === "Edit");

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (loading) return;
    const fields = new FormData(event.currentTarget);
    const prompt = String(fields.get("prompt") ?? "").trim();
    if (requiresPrompt && !prompt) {
      toast.error("Enter a prompt.");
      return;
    }
    const controller = new AbortController();
    job.current = controller;
    const { signal } = controller;
    setLoading(true);
    setOutputs([]);
    try {
      const body: Record<string, unknown> = {
        model: deployment.modelName,
        prompt: prompt || undefined,
        n: Number(fields.get("n")),
        size: fields.get("size"),
      };
      const file = fields.get("file");
      if (file instanceof File && file.size) body[kind] = await asBase64(file);
      for (const key of ["response_format", "style", "scheduler", "negative_prompt", "input_reference"]) {
        const value = String(fields.get(key) ?? "").trim();
        if (value) body[key] = value;
      }
      if (Number(fields.get("seed"))) body.seed = Number(fields.get("seed"));
      if (!isImage) body.seconds = Number(fields.get("seconds"));
      const response = await fetch(`${base}/${kind}s/${endpoints[mode]}`, {
        method: "POST", signal,
        headers: { "Content-Type": "application/json", Authorization: `Bearer ${getToken()}`, "x-sandbox": "true" },
        body: JSON.stringify(body),
      });
      if (!response.ok) throw new Error(`Request failed (${response.status}).`);
      const result: Result = await response.json();
      let urls = outputUrls(result);
      if (!isImage && !urls.length) {
        const ids = (result.data?.length ? result.data : [result]).flatMap(item => item.id ? [item.id] : []);
        const snapshots = await Promise.all(ids.map(id => pollVideo(id, deployment.modelName, signal)));
        urls = snapshots.flat();
      }
      if (!urls.length) throw new Error(`No ${kind} returned.`);
      setOutputs(urls);
    } catch (error) {
      if (!signal.aborted) toast.error(error instanceof Error ? error.message : "Request failed.");
    } finally {
      controller.abort();
      setLoading(false);
    }
  }

  return (
    <form onSubmit={submit} className="space-y-4 p-4 text-sm sm:p-6">
      {!generate && (
        <label className="block">Upload {kind}
          <input type="file" required accept={kind + "/*"} name="file" className="mt-2 block max-w-full file:mr-3 file:border file:border-input file:bg-muted file:px-3 file:py-2" />
        </label>
      )}
      {mode !== "Variations" && (
        <textarea name="prompt" aria-label="Prompt" required={requiresPrompt}
          placeholder={generate ? `Describe the ${kind}…` : mode === "Extend" ? "Describe the extension…" : "Describe the edit…"}
          className="block h-28 w-full resize-y border border-input bg-background p-3" />
      )}
      {generate && (isImage
        ? <input name="negative_prompt" aria-label="Negative prompt" className={field} placeholder="What to avoid (optional)" />
        : <input name="input_reference" aria-label="Reference image URL" className={field} placeholder="Reference image URL (optional)" />)}
      <details>
        <summary className="cursor-pointer text-muted-foreground">Settings</summary>
        <div className="mt-3 grid grid-cols-2 gap-4 text-xs sm:grid-cols-3">
          <label>Count<input type="number" name="n" defaultValue={1} min={1} max={isImage ? 4 : 2} required className={field} /></label>
          <label>Size
            <Select name="size" defaultValue={isImage ? "1024x1024" : "720x1280"}>
              {sizes[kind].map(size => <option key={size}>{size}</option>)}
            </Select>
          </label>
          {!isImage && <label>Duration (seconds)<input type="number" name="seconds" min={4} max={20} defaultValue={mode === "Extend" ? 8 : 4} required className={field} /></label>}
          {isImage && (
            <>
              <label>Format<Select name="response_format">
                <option value="b64_json">Base64</option><option value="url">URL</option>
              </Select></label>
              <label>Style<Select name="style">
                <option value="">None</option>
                {["natural", "vivid", "anime", "photorealistic"].map(style => <option key={style}>{style}</option>)}
              </Select></label>
              <label>Scheduler<Select name="scheduler">
                <option value="">Default</option><option value="EulerDiscreteScheduler">Euler</option>
                <option>DPM++ 2M</option><option value="UniPCMultistepScheduler">UniPC</option><option value="DDIMScheduler">DDIM</option>
              </Select></label>
              <label>Seed<input type="number" name="seed" min={0} placeholder="Random" className={field} /></label>
            </>
          )}
        </div>
      </details>
      <div className="flex justify-end">
        <Button disabled={loading} type="submit">{loading ? "Processing…" : mode === "Variations" ? "Create variations" : mode + " " + kind}</Button>
      </div>
      {outputs.map((url, index) => isImage
        ? <img key={index} src={url} alt={`Image ${index + 1}`} className="mx-auto max-w-full border" />
        : <video key={index} src={url} controls className="mx-auto max-h-96 max-w-full border" />)}
    </form>
  );
}
