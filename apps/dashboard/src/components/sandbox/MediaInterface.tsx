import { Select } from "@/components/ui/select";
import { useState, type FormEvent } from "react";
import { Button } from "@/components/ui/button";
import { useSandboxTask } from "@/hooks/useSandboxTask";
import { SandboxError } from "@/lib/sandboxGateway";
import { encodeUpload, mediaResults, mediaTypes, type MediaResponse } from "@/lib/sandboxMedia";
import { MediaOutput } from "./MediaOutput";
import { cn } from "@/lib/utils";
import type { Deployment } from "@/hooks/useReadyDeployments";

const endpoints = { Generate: "generations", Edit: "edits", Extend: "extensions", Variations: "variations" };
type Mode = keyof typeof endpoints;
type MediaProps = { kind: "image" | "video"; deployment: Deployment };
const field = "block mt-1 h-10 w-full border border-input bg-background px-3 text-sm";
const sizes = {
  image: ["512x512", "768x768", "1024x1024", "1024x576", "576x1024"],
  video: ["720x1280", "1280x720", "1024x1024"],
};

const externalSizes = {
  image: ["1024x1024", "1536x1024", "1024x1536", "auto"],
  video: ["720x1280", "1280x720"],
};

export function MediaInterface({ kind, deployment }: MediaProps) {
  const [mode, setMode] = useState<Mode>("Generate");
  const external = ["openai", "vllm-omni", "vllm_omni"].includes(deployment.engine ?? "");
  if (external) return <MediaForm mode="Generate" kind={kind} deployment={deployment} external />;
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

function MediaForm({ kind, mode, deployment, external }: MediaProps & { mode: Mode; external?: boolean }) {
  const { pending, error, result, run, cancel } = useSandboxTask<string[]>();
  const [upload, setUpload] = useState<File>();
  // Keep job IDs in this tool only. A slow job can be checked again without
  // repeating the submission or placing its signed ID in browser history.
  const [job, setJob] = useState<MediaResponse>();
  const isImage = kind === "image";
  const generate = mode === "Generate";
  const requiresPrompt = generate || mode === "Extend" || (isImage && mode === "Edit");
  const fileKind = generate ? "image" : kind;

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const fields = new FormData(event.currentTarget);
    void run(async ({ post, token, signal }) => {
      const prompt = String(fields.get("prompt") ?? "").trim();
      if (requiresPrompt && !prompt) throw new SandboxError("Enter a prompt.");
      if (!generate && !upload) throw new SandboxError("Choose a file.");
      const count = Number(fields.get("n") ?? 1);
      const model = deployment.modelName;
      const body: Record<string, unknown> = { model, prompt: prompt || undefined, n: count, size: fields.get("size") };
      if (upload) body[generate ? "input_reference" : kind] = await encodeUpload(fileKind, upload, signal);
      signal.throwIfAborted();
      for (const key of ["response_format", "style", "scheduler", "negative_prompt"]) {
        const value = String(fields.get(key) ?? "").trim();
        if (value) body[key] = value;
      }
      if (fields.get("seed")) body.seed = Number(fields.get("seed"));
      if (!isImage) body.seconds = Number(fields.get("seconds"));
      setJob(undefined);
      const response = await post(kind + "s/" + endpoints[mode], body);
      const data: MediaResponse = await response.json();
      signal.throwIfAborted();
      if (kind === "video" && (data.id || data.data?.some(item => item.id))) setJob(data);
      return mediaResults(kind, data, count, model, token, signal);
    });
  }

  return (
    <form onSubmit={submit} className="space-y-4 p-4 text-sm sm:p-6">
      <fieldset disabled={pending} className="min-w-0 space-y-4">
        {mode !== "Variations" && (
          <textarea name="prompt" maxLength={32000} aria-label="Prompt" required={requiresPrompt}
            placeholder={generate ? `Describe the ${kind}…` : mode === "Extend" ? "Describe the extension…" : "Describe the edit…"}
            className="block h-28 w-full resize-y border border-input bg-background p-3" />
        )}
        {generate && isImage && !external && (
          <input name="negative_prompt" maxLength={32000} aria-label="Negative prompt" className={field} placeholder="What to avoid (optional)" />
        )}
        {(!generate || !isImage) && (
          <div>
            <label className="block">{generate ? "Reference image (optional)" : "Upload " + kind}
              <input type="file" required={!generate} accept={mediaTypes[fileKind].join(",")} aria-describedby="upload-limit"
                onChange={e => setUpload(e.target.files?.[0])}
                className="my-2 block max-w-full file:mr-3 file:border file:border-input file:bg-muted file:px-3 file:py-2" />
            </label>
            <p id="upload-limit" className="text-xs text-muted-foreground">
              {fileKind === "image" ? "PNG, JPEG or WebP" : "MP4 or WebM"} · Up to 16 MiB
            </p>
          </div>
        )}
        <details>
          <summary className="cursor-pointer text-muted-foreground">Settings</summary>
          <div className="mt-3 grid grid-cols-2 gap-4 text-xs sm:grid-cols-3">
            {(!external || isImage) && <label>Count<input type="number" name="n" defaultValue={1} min={1} max={isImage ? 4 : 2} required className={field} /></label>}
            <label>Size
              <Select name="size" defaultValue={isImage ? "1024x1024" : "720x1280"}>
                {(external ? externalSizes : sizes)[kind].map(size => <option key={size}>{size}</option>)}
              </Select>
            </label>
            {!isImage && <label>Duration (seconds)<input type="number" name="seconds" min={4} max={20} defaultValue={mode === "Extend" ? 8 : 4} required className={field} /></label>}
            {isImage && !external && (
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
      </fieldset>
      <div className="flex flex-wrap justify-end gap-2">
        {!pending && !result && job && <Button type="button" variant="outline"
          onClick={() => void run(({ token, signal }) => mediaResults("video", job, 2, deployment.modelName, token, signal))}>
          Resume video check
        </Button>}
        {pending ? <Button key="cancel" type="button" variant="outline" onClick={cancel}>Stop waiting</Button>
          : <Button key="submit" type="submit">{mode === "Variations" ? "Create variations" : mode + " " + kind}</Button>}
      </div>
      {error && <p role="alert">{error}</p>}
      <div role="status" className="space-y-4">
        {pending && (isImage ? "Processing image…" : "Processing video. The job may continue if you stop waiting.")}
        {result?.map((url, index) => <MediaOutput key={index} kind={kind} url={url}
          label={`${isImage ? "Image" : "Video"} ${index + 1}`} />)}
      </div>
    </form>
  );
}
