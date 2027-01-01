import { INFERENCE_URL } from "@/lib/api";

export class SandboxError extends Error {}

function httpFailure(status: number) {
  const message = status === 401 ? "Sign in again."
    : status === 403 ? "Check your deployment permissions."
    : status === 404 ? "Check that the deployment is ready."
    : status === 413 ? "The input is too large."
    : status === 429 ? "Rate limit reached. Try again later."
    : "The model request failed.";
  return new SandboxError(`${message} (HTTP ${status})`);
}

export const sandboxBase = INFERENCE_URL.replace(/\/+$/, "") + "/v1";

// Pin one session to the entire run, including dependent voice stages.
export function sandboxPost(token: string, signal: AbortSignal) {
  return async (path: string, body: FormData | Record<string, unknown>) => {
    const headers = new Headers({ Authorization: "Bearer " + token, "x-sandbox": "true" });
    if (!(body instanceof FormData)) headers.set("Content-Type", "application/json");
    const response = await fetch(sandboxBase + "/" + path, {
      method: "POST", headers, signal, redirect: "error", cache: "no-store",
      body: body instanceof FormData ? body : JSON.stringify(body),
    });
    if (!response.ok) throw httpFailure(response.status);
    return response;
  };
}

type Post = ReturnType<typeof sandboxPost>;

// The gateway's 25 MiB request limit includes multipart headers.
const MAX_AUDIO_BYTES = 24 * 1024 * 1024;
const MAX_SPEECH_CHARS = 4096;

export function checkRecording(input: unknown): asserts input is File {
  if (!(input instanceof File) || !input.size ||
      !(input.type.startsWith("audio/") || (!input.type && /\.(mp3|wav|ogg|webm|flac|m4a|opus)$/i.test(input.name)))) {
    throw new SandboxError("Choose a non-empty audio file.");
  }
  if (input.size > MAX_AUDIO_BYTES) throw new SandboxError("Choose an audio file of 24 MiB or less.");
}

export async function transcribe(post: Post, model: string, file: File) {
  const form = new FormData();
  form.set("model", model);
  form.set("file", file);
  const response = await post("audio/transcriptions", form);
  const text = response.headers.get("content-type")?.startsWith("text/plain")
    ? await response.text() : (await response.json())?.text;
  if (typeof text !== "string" || !text.trim()) throw new SandboxError("No speech was detected.");
  return { text: text.trim() };
}

export async function synthesize(post: Post, model: string, input: string, voice: string) {
  if (!input.trim() || Array.from(input).length > MAX_SPEECH_CHARS) {
    throw new SandboxError("Enter between 1 and 4,096 characters for speech.");
  }
  const response = await post("audio/speech", { model, input, voice });
  const audio = await response.blob();
  if (!audio.size || !audio.type.startsWith("audio/")) throw new SandboxError("The model returned no playable audio.");
  return { audio };
}
