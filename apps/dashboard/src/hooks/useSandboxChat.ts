import { useCallback, useEffect, useRef, useState, type Dispatch, type SetStateAction } from "react";
import { toast } from "sonner";
import { INFERENCE_URL } from "@/lib/api";
import { getToken } from "@/lib/tokenStore";
import { clearChat, loadChat, saveChat, type ChatMessage } from "@/lib/sandboxChatStore";

export interface UseSandboxChatOpts {
  /** Model name sent in the `model` field of /v1/chat/completions requests. */
  modelName?: string;
  /** Set true when the deployment is an image-generation model (inferia-diffusion).
   *  Routes to /v1/images/generations and parses the images API response format
   *  instead of the chat completions format. */
  isImageModel?: boolean;
}

export interface UseSandboxChat {
  messages: ChatMessage[];
  setMessages: Dispatch<SetStateAction<ChatMessage[]>>;
  clear: () => void;
  hydrated: boolean;
  /** True while a `send()` call is in flight. */
  isLoading: boolean;
  /**
   * Send a single-turn prompt via /v1/chat/completions with `x-sandbox: true`.
   * When `extraBody` is provided it is nested under the `"extra_body"` key in
   * the JSON body (raw-HTTP form understood by vLLM-Omni and compatible servers).
   * Handles both plain-text responses and vLLM-Omni image responses
   * (`choices[0].message.content[0].image_url.url`).
   * No-op when `opts.modelName` was not supplied to the hook.
   */
  send: (prompt: string, extraBody?: Record<string, unknown>) => Promise<void>;
}

/**
 * Owns the chat message list for a signed-in operator: loads the stored thread on
 * mount / thread change and persists every change.
 *
 * Loading uses React's "adjust state during render when a prop changes"
 * pattern (https://react.dev/reference/react/useState#storing-information-from-previous-renders):
 * when `threadId` flips, `messages` is reloaded synchronously *during
 * render*, before any effect runs. That is precisely what prevents the
 * stale-write clobber — by the time the persist effect fires, `messages`
 * already holds the NEW thread, so it can never write the previous
 * thread under the new key. (No effect-based hydration → no cascading-render
 * effect, and no need for a separate "skip first persist" guard.)
 */
export function useSandboxChat(threadId: string | null, opts?: UseSandboxChatOpts): UseSandboxChat {
  const [messages, setMessages] = useState<ChatMessage[]>(() => loadChat(threadId));
  const [loadedFor, setLoadedFor] = useState<string | null>(threadId);
  const [isLoading, setIsLoading] = useState(false);
  const request = useRef<AbortController | null>(null);
  useEffect(() => () => {
    request.current?.abort();
    request.current = null;
  }, [threadId]);

  // Reload synchronously during render when the deployment changes.
  if (threadId !== loadedFor) {
    setLoadedFor(threadId);
    setIsLoading(false);
    setMessages(loadChat(threadId));
  }

  useEffect(() => {
    if (messages.length) saveChat(threadId, messages);
    else clearChat(threadId);
  }, [messages, threadId]);

  const clear = useCallback(() => setMessages([]), []);

  const send = useCallback(async (prompt: string, extraBody?: Record<string, unknown>) => {
    if (!opts?.modelName || request.current) return;

    const controller = new AbortController();
    request.current = controller;
    setIsLoading(true);

    setMessages((prev) => [
      ...prev,
      { id: crypto.randomUUID(), role: "user", content: prompt, timestamp: new Date() },
    ]);

    try {
      const base = INFERENCE_URL.replace(/\/$/, "");
      const token = getToken();
      const isImage = opts.isImageModel ?? false;
      const endpoint = isImage ? "/v1/images/generations" : "/v1/chat/completions";
      const body: Record<string, unknown> = isImage
        ? {
            model: opts.modelName,
            prompt,
            n: 1,
            response_format: "b64_json",
            ...extraBody,
          }
        : {
            model: opts.modelName,
            messages: [{ role: "user", content: prompt }],
            ...(extraBody && Object.keys(extraBody).length > 0 ? { extra_body: extraBody } : {}),
          };

      const res = await fetch(`${base}${endpoint}`, {
        method: "POST",
        signal: controller.signal,
        headers: {
          "Content-Type": "application/json",
          Authorization: `Bearer ${token}`,
          "x-sandbox": "true",
        },
        body: JSON.stringify(body),
      });

      if (!res.ok) {
        const err = await res.json().catch(() => ({})) as { detail?: string };
        throw new Error(err.detail || `API Error: ${res.status}`);
      }

      let content = "";
      let imageUrl: string | undefined;
      let tokens: number | undefined;

      if (isImage) {
        const data = await res.json() as {
          data?: Array<{ url?: string; b64_json?: string }>;
        };
        const imgData = data.data?.[0];
        if (imgData?.b64_json) {
          imageUrl = `data:image/png;base64,${imgData.b64_json}`;
        } else if (imgData?.url) {
          imageUrl = imgData.url;
        }
      } else {
        const data = await res.json() as {
          choices?: Array<{ message?: { content?: unknown } }>;
          usage?: { completion_tokens?: number };
        };
        const rawContent = data.choices?.[0]?.message?.content;
        tokens = typeof data.usage?.completion_tokens === "number" ? data.usage.completion_tokens : undefined;

        if (Array.isArray(rawContent)) {
          // vLLM-Omni returns an array of typed content blocks.
          const imgBlock = rawContent.find(
            (c): c is { type: "image_url"; image_url: { url: string } } =>
              typeof c === "object" && c !== null && (c as { type?: string }).type === "image_url",
          );
          if (imgBlock) {
            imageUrl = imgBlock.image_url.url;
          } else {
            content = rawContent
              .map((c) => (typeof (c as { text?: unknown }).text === "string" ? (c as { text: string }).text : ""))
              .join("");
          }
        } else {
          content = typeof rawContent === "string" ? rawContent : "";
        }
      }

      controller.signal.throwIfAborted();
      setMessages((prev) => [
        ...prev,
        {
          id: crypto.randomUUID(),
          role: "assistant",
          content,
          imageUrl,
          tokens,
          timestamp: new Date(),
        },
      ]);
    } catch (err) {
      if (!controller.signal.aborted) toast.error(err instanceof Error ? err.message : "Failed to generate");
    } finally {
      if (request.current === controller) {
        request.current = null;
        setIsLoading(false);
      }
    }
  }, [opts?.modelName, opts?.isImageModel]);

  return { messages, setMessages, clear, hydrated: loadedFor === threadId, isLoading, send };
}
