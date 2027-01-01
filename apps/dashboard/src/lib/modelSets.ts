import { audioTasks } from "@/lib/audioTasks";
import type { Deployment } from "@/hooks/useReadyDeployments";
import {
  checkRecording, sandboxPost, SandboxError as RunError, transcribe, synthesize,
} from "@/lib/sandboxGateway";
import { parseThinking } from "@/lib/parseThinking";
import { getToken } from "@/lib/tokenStore";

export type Config = {
  name: string;
  mode: "voice" | "review" | "compare";
  primary_id: string;
  secondary_id: string | null;
  transcription_id: string | null;
  speech_id: string | null;
  instructions: string;
  temperature: number;
  max_tokens: number;
  voice: string;
  timeout_seconds: number;
};

export type Stage = "primary" | "secondary" | "transcription" | "speech";
export type StageResult = {
  stage: Stage;
  status: "running" | "done" | "error";
  ms?: number;
  text?: string;
  audio?: Blob;
  error?: string;
  tokens?: number;
};

const stageNames = {
  primary: "Primary model",
  secondary: "Second model",
  transcription: "Transcription",
  speech: "Speech",
};

function validate(config: Config, input: string | File) {
  if (!["voice", "review", "compare"].includes(config.mode)) throw new RunError("Choose a model set mode.");
  if (typeof config.name !== "string" || config.name.trim().length > 80) throw new RunError("Use up to 80 characters for the name.");
  if (typeof config.instructions !== "string" || config.instructions.length > 2000) throw new RunError("Use up to 2,000 characters for instructions.");
  if (typeof config.voice !== "string" || config.voice.length > 64) throw new RunError("Use up to 64 characters for the voice.");
  if (!Number.isFinite(config.temperature) || config.temperature < 0 || config.temperature > 2) {
    throw new RunError("Set temperature between 0 and 2.");
  }
  if (!Number.isInteger(config.max_tokens) || config.max_tokens < 1 || config.max_tokens > 4096) {
    throw new RunError("Set a whole token limit between 1 and 4,096.");
  }
  if (!Number.isInteger(config.timeout_seconds) || config.timeout_seconds < 5 || config.timeout_seconds > 180) {
    throw new RunError("Set a timeout of 5 to 180 seconds.");
  }
  if (config.mode === "voice") {
    checkRecording(input);
  } else if (typeof input !== "string" || !input.trim()) {
    throw new RunError("Enter a prompt.");
  }
}

function resolveModel(deployments: Deployment[], id: string | null, stage: Stage): string {
  const deployment = deployments.find(item => item.id === id);
  const kind = stage === "primary" || stage === "secondary" ? "inference" : "audio_generation";
  const label = stageNames[stage];
  if (!id || !deployment || !["READY", "RUNNING"].includes(deployment.status.toUpperCase())) {
    throw new RunError(`${label} needs a ready deployment.`);
  }
  if (deployment.model_type !== kind) {
    throw new RunError(`${label} needs ${kind === "inference" ? "a chat" : "an audio"} deployment.`);
  }
  if ((stage === "speech" || stage === "transcription") && !audioTasks(deployment.engine).includes(stage)) {
    throw new RunError(label + " is unavailable on this deployment.");
  }
  // The sandbox gateway routes by model alias, never by a browser-provided endpoint.
  const model = deployment.modelName?.trim();
  if (!model || model === "-") throw new RunError(`${label} has no model name.`);
  return model;
}

function cancelled() {
  return new DOMException("Run cancelled.", "AbortError");
}

/**
 * Validation failures reject before a request starts. A failed stage reports
 * its own error, then rejects the run after any parallel sibling has settled.
 * Caller cancellation is silent apart from an AbortError rejection.
 */
export async function runModelSet(
  config: Config,
  deployments: Deployment[],
  input: string | File,
  signal: AbortSignal,
  onUpdate: (result: StageResult) => void,
): Promise<void> {
  if (signal.aborted) throw cancelled();
  validate(config, input);
  const { mode, temperature, max_tokens, timeout_seconds } = config;
  const instructions = config.instructions.trim();
  const voice = config.voice.trim() || "alloy";
  const primary = resolveModel(deployments, config.primary_id, "primary");
  const secondary = mode === "voice" ? "" : resolveModel(deployments, config.secondary_id, "secondary");
  if (secondary === primary) throw new RunError("Choose two different chat models.");
  const transcription = mode === "voice" ? resolveModel(deployments, config.transcription_id, "transcription") : "";
  const speech = mode === "voice" ? resolveModel(deployments, config.speech_id, "speech") : "";
  const token = getToken();
  if (!token) throw new RunError("Sign in to run this model set.");

  const controller = new AbortController();
  const stop = () => controller.abort();
  const timer = setTimeout(stop, timeout_seconds * 1000);
  signal.addEventListener("abort", stop, { once: true });

  const post = sandboxPost(token, controller.signal);

  async function run<T extends { text: string; tokens?: number } | { audio: Blob }>(
    stage: Stage, task: () => Promise<T>,
  ): Promise<T> {
    if (signal.aborted) throw cancelled();
    const start = performance.now();
    const elapsed = () => Math.round(performance.now() - start);
    onUpdate({ stage, status: "running" });
    if (signal.aborted) throw cancelled();

    // Race the complete stage, including body consumption, against one shared
    // deadline. Late responses cannot update the UI or start dependent calls.
    let interrupt: () => void;
    const interrupted = new Promise<never>((_, reject) => {
      interrupt = () => reject(cancelled());
      controller.signal.addEventListener("abort", interrupt, { once: true });
    });
    try {
      controller.signal.throwIfAborted();
      const output = await Promise.race([task(), interrupted]);
      controller.signal.throwIfAborted();
      onUpdate({ stage, status: "done", ms: elapsed(), ...output });
      return output;
    } catch (error) {
      if (signal.aborted) throw cancelled();
      const message = controller.signal.aborted ? "The run timed out."
        : error instanceof RunError ? error.message
        : "Could not read a valid response from the gateway.";
      onUpdate({ stage, status: "error", ms: elapsed(), error: message });
      throw new RunError(`${stageNames[stage]} failed. ${message}`);
    } finally {
      controller.signal.removeEventListener("abort", interrupt!);
    }
  }

  function chat(stage: "primary" | "secondary", prompt: string, draft?: string) {
    return run(stage, async () => {
      const messages = [
        ...(instructions ? [{ role: "system", content: instructions }] : []),
        { role: "user", content: prompt },
      ];
      if (draft) messages.push(
        { role: "assistant", content: draft },
        { role: "user", content: "Review the draft for accuracy, completeness and clarity. Return only the improved answer to the original request." },
      );
      const response = await post("chat/completions", {
        model: stage === "primary" ? primary : secondary,
        messages, temperature, max_tokens, stream: false,
      });
      const data = await response.json();
      const text = parseThinking(data?.choices?.[0]?.message?.content).answer;
      if (!text) throw new RunError("The model returned no answer.");
      const tokens = data.usage?.completion_tokens;
      return Number.isSafeInteger(tokens) && tokens >= 0 ? { text, tokens } : { text };
    });
  }

  try {
    if (mode === "voice" && input instanceof File) {
      const transcript = await run("transcription", () => transcribe(post, transcription, input));
      const answer = await chat("primary", transcript.text);
      await run("speech", () => synthesize(post, speech, answer.text, voice));
    } else if (typeof input === "string") {
      const prompt = input.trim();
      if (mode === "review") {
        const draft = await chat("primary", prompt);
        await chat("secondary", prompt, draft.text);
      } else {
        const results = await Promise.allSettled([chat("primary", prompt), chat("secondary", prompt)]);
        const failure = results.find(result => result.status === "rejected");
        if (failure) throw failure.reason;
      }
    }
    if (signal.aborted) throw cancelled();
  } finally {
    clearTimeout(timer);
    signal.removeEventListener("abort", stop);
  }
}
