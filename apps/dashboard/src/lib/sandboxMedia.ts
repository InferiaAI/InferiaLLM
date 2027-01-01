import { SandboxError, sandboxBase } from "./sandboxGateway";

type Kind = "image" | "video";
type Output = { url?: string; video_url?: string; b64_json?: string; id?: string; status?: string };
export type MediaResponse = Output & { data?: Output[] };

export const mediaTypes = {
  image: ["image/png", "image/jpeg", "image/webp"],
  video: ["video/mp4", "video/webm"],
};

const maxUpload = 16 * 1024 * 1024;

export function encodeUpload(kind: Kind, file: File, signal: AbortSignal) {
  if (!file.size || !mediaTypes[kind].includes(file.type)) {
    throw new SandboxError(kind === "image" ? "Choose a PNG, JPEG or WebP image." : "Choose an MP4 or WebM video.");
  }
  return readUpload(file, signal);
}

export function supportsChatFiles(deployment: { model_type?: string; engine?: string }) {
  return deployment.model_type === "inference" &&
    ["vllm", "vllm-omni", "vllm_omni", "sglang", "openai", "generic"].includes(deployment.engine ?? "");
}

export const chatFileTypes = ["image/png", "image/jpeg", "video/mp4", "audio/wav", "audio/x-wav", "audio/wave", "audio/vnd.wave"];

export function chatFileError(file: File) {
  if (!file.size || !chatFileTypes.includes(file.type)) return "Choose a PNG, JPEG, WAV or MP4 file.";
  if (file.size > maxUpload) return "Choose a file of 16 MiB or less.";
}

export async function chatContent(text: string, file: File, signal: AbortSignal) {
  const url = await readUpload(file, signal);
  const part = file.type.startsWith("audio/")
    ? { type: "input_audio", input_audio: { format: "wav", data: url.slice(url.indexOf(",") + 1) } }
    : file.type === "video/mp4"
      ? { type: "video_url", video_url: { url } }
      : { type: "image_url", image_url: { url } };
  return [{ type: "text", text }, part];
}

function readUpload(file: File, signal: AbortSignal) {
  signal.throwIfAborted();
  if (file.size > maxUpload) throw new SandboxError("Choose a file of 16 MiB or less.");
  return new Promise<string>((resolve, reject) => {
    const reader = new FileReader();
    const abort = () => reader.abort();
    signal.addEventListener("abort", abort, { once: true });
    reader.onloadend = () => {
      signal.removeEventListener("abort", abort);
      if (typeof reader.result === "string") resolve(reader.result);
      else reject(new SandboxError("Could not read the selected file."));
    };
    reader.readAsDataURL(file);
  });
}

// Never let an upstream server trigger arbitrary browser requests. A remote
// result is an explicit link. Inline output is restricted to the expected type.
export function mediaSource(kind: Kind, value: unknown) {
  if (typeof value !== "string") return;
  if (value.startsWith("data:")) {
    const comma = value.indexOf(",");
    if (comma < 0 || !mediaTypes[kind].some(type => value.startsWith("data:" + type + ";base64,"))) return;
    if (/^[A-Za-z0-9+/]+={0,2}$/.test(value.slice(comma + 1))) return value;
  } else if (value.startsWith("https://")) {
    try {
      const url = new URL(value);
      if (!url.username && !url.password) return url.href;
    } catch {
      return;
    }
  }
}

function output(kind: Kind, item: Output) {
  if (item.status === "failed" || item.status === "cancelled" || item.status === "canceled") {
    throw new SandboxError("The model did not finish the job.");
  }
  return item.b64_json
    ? "data:" + mediaTypes[kind][0] + ";base64," + item.b64_json : item.url || item.video_url;
}

async function pollVideo(id: string, model: string, token: string, signal: AbortSignal) {
  if (!/^[a-zA-Z0-9_.-]{1,600}$/.test(id) || id === "." || id === "..") throw new SandboxError("Invalid video job ID.");
  const url = sandboxBase + "/videos/" + id + "?model=" + encodeURIComponent(model);
  // The same deadline covers the upload, request and all status checks.
  for (;;) {
    await new Promise(resolve => setTimeout(resolve, 2000));
    signal.throwIfAborted();
    const response = await fetch(url, {
      headers: { Authorization: "Bearer " + token, "x-sandbox": "true" },
      signal, redirect: "error", cache: "no-store",
    });
    if (response.status === 404) throw new SandboxError("Video job unavailable. The job may have expired.");
    if (!response.ok) throw new SandboxError(`Could not check the video job (HTTP ${response.status}).`);
    const result: MediaResponse = await response.json();
    const src = output("video", result) || (result.data?.[0] && output("video", result.data[0]));
    if (src) return src;
    if (result.status === "completed") throw new SandboxError("The video job returned no file.");
  }
}

export async function mediaResults(kind: Kind, result: MediaResponse, count: number, model: string, token: string, signal: AbortSignal) {
  const items = result.data?.length ? result.data : [result];
  if (items.length > count) throw new SandboxError("The model returned more results than requested.");
  return Promise.all(items.map(async item => {
    const src = output(kind, item);
    if (src) return src;
    if (kind === "video" && item.id) return pollVideo(item.id, model, token, signal);
    throw new SandboxError("No " + kind + " returned.");
  }));
}
