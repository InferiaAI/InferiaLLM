import { useState, useRef, useEffect } from "react";
import { toast } from "sonner";
import {
  Send,
  Loader2,
  Settings2,
  ChevronDown,
  Trash2,
  Copy,
  Check,
} from "lucide-react";
import { Button } from "@/components/ui/button";
import { TextSettings, type TextOptions } from "./TextSettings";
import { readCompletion } from "./readCompletion";
import { cn } from "@/lib/utils";
import { INFERENCE_URL } from "@/lib/api";
import { getToken } from "@/lib/tokenStore";
import { useSandboxChat } from "@/hooks/useSandboxChat";
import { parseThinking } from "@/lib/parseThinking";
import { MarkdownMessage } from "./MarkdownMessage";
import { ThinkingBlock } from "./ThinkingBlock";
import type { ChatMessage } from "@/lib/sandboxChatStore";

/** Minimal shape the chat needs from a deployment (structurally compatible
 *  with the page's richer Deployment type). */
export interface ChatDeployment {
  id: string;
  modelName: string;
}

export function ChatInterface({ deployment }: { deployment: ChatDeployment }) {
  const { messages, setMessages, clear } = useSandboxChat(deployment.id);
  const [input, setInput] = useState("");
  const [systemPrompt, setSystemPrompt] = useState("");
  const [isLoading, setIsLoading] = useState(false);
  const [showSettings, setShowSettings] = useState(false);
  const [confirmClear, setConfirmClear] = useState(false);
  const [options, setOptions] = useState<TextOptions>({});
  const [draft, setDraft] = useState("");
  const conversation = useRef<HTMLDivElement>(null);
  const request = useRef<AbortController | null>(null);

  useEffect(() => () => request.current?.abort(), [deployment.id]);

  useEffect(() => {
    if (conversation.current) conversation.current.scrollTop = conversation.current.scrollHeight;
  }, [messages, draft]);

  const handleClear = () => {
    if (!confirmClear) {
      setConfirmClear(true);
      setTimeout(() => setConfirmClear(false), 3000);
      return;
    }
    clear();
    setConfirmClear(false);
  };

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!input.trim() || isLoading) return;

    // Re-send only the final answer for prior assistant turns — never the raw
    // <think> scratchpad (it degrades multi-turn quality / breaks reasoning
    // chat templates).
    const history = messages.map((m) => ({
      role: m.role,
      content: m.role === "assistant" ? parseThinking(m.content, m.reasoning).answer : m.content,
    }));
    const fullMessages = systemPrompt.trim()
      ? [{ role: "system" as const, content: systemPrompt.trim() }, ...history, { role: "user" as const, content: input.trim() }]
      : [...history, { role: "user" as const, content: input.trim() }];

    const userMessage: ChatMessage = {
      id: crypto.randomUUID(),
      role: "user",
      content: input.trim(),
      timestamp: new Date(),
    };
    setMessages((prev) => [...prev, userMessage]);
    setInput("");
    setIsLoading(true);
    setConfirmClear(false);
    const controller = new AbortController();
    request.current = controller;

    try {
      const inferenceBaseUrl = INFERENCE_URL.replace(/\/$/, "");
      const token = getToken();
      const response = await fetch(`${inferenceBaseUrl}/v1/chat/completions`, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Authorization: `Bearer ${token}`,
          "x-sandbox": "true",
        },
        signal: controller.signal,
        body: JSON.stringify({ model: deployment.modelName, messages: fullMessages, ...options }),
      });

      if (!response.ok) {
        const err = await response.json().catch(() => ({}));
        throw new Error(err.detail || `API Error: ${response.status}`);
      }

      const result = await readCompletion(response, text => setDraft(parseThinking(text).answer));
      const assistantMessage: ChatMessage = {
        id: crypto.randomUUID(),
        role: "assistant",
        ...result,
        timestamp: new Date(),
      };
      setMessages((prev) => [...prev, assistantMessage]);
    } catch (error) {
      if (!controller.signal.aborted) toast.error(error instanceof Error ? error.message : "Failed to generate response");
    } finally {
      setDraft("");
      setIsLoading(false);
    }
  };

  return (
    <form onSubmit={handleSubmit} className="flex min-h-0 flex-auto flex-col">
      {messages.length > 0 && (
        <div ref={conversation} role="log" aria-label="Conversation"
          className="min-h-0 flex-auto divide-y divide-border overflow-y-auto px-4 sm:px-6">
          {messages.map(message => <ChatMessageItem key={message.id} message={message} />)}
          {isLoading && <div className="whitespace-pre-wrap break-words py-4 text-sm">{draft || "Generating…"}</div>}
        </div>
      )}
      <div className={cn("shrink-0 space-y-3 p-4 sm:p-6", messages.length ? "border-t" : "")}>
        <div className="border border-input bg-background focus-within:ring-1 focus-within:ring-ring">
          <textarea
            aria-label="Message"
            value={input}
            onChange={event => setInput(event.target.value)}
            onKeyDown={event => {
              if (event.key === "Enter" && !event.shiftKey && !event.nativeEvent.isComposing) {
                event.preventDefault();
                event.currentTarget.form?.requestSubmit();
              }
            }}
            placeholder="Type your message…"
            rows={messages.length ? 2 : 4}
            className="block max-h-40 w-full resize-y bg-transparent px-4 py-3 text-sm outline-none"
            disabled={isLoading}
          />
          <div className="flex flex-wrap items-center gap-2 px-2 pb-2">
            <Button type="button" variant="ghost" size="sm" aria-expanded={showSettings}
              className="gap-1.5 rounded-none text-muted-foreground" onClick={event => {
                if (!showSettings || event.currentTarget.form?.reportValidity()) setShowSettings(!showSettings);
              }}>
              <Settings2 className="h-4 w-4" />
              <span className="sr-only">System prompt and </span>Settings
              <ChevronDown className={cn("h-3 w-3", showSettings && "rotate-180")} />
            </Button>
            {messages.length > 0 && (
              <Button type="button" variant="ghost" size="sm" onClick={handleClear} disabled={isLoading}
                className={cn("gap-1.5 rounded-none", confirmClear ? "text-destructive" : "text-muted-foreground")}>
                <Trash2 className="h-3.5 w-3.5" />{confirmClear ? "Confirm?" : "Clear"}
              </Button>
            )}
            <Button type="submit" size="sm" disabled={!input.trim() || isLoading} aria-label="Send"
              className="ml-auto gap-2 rounded-none">
              {isLoading ? <Loader2 className="h-4 w-4 animate-spin" /> : <Send className="h-4 w-4" />} Send
            </Button>
          </div>
        </div>
        {showSettings && (
          <div className="max-h-[32dvh] space-y-3 overflow-y-auto">
            <label className="block text-xs">System prompt
              <textarea value={systemPrompt} onChange={event => setSystemPrompt(event.target.value)}
                placeholder="Optional system prompt…" className="mt-1 block h-16 w-full resize-y border border-input bg-background px-3 py-2 text-sm" />
            </label>
            <TextSettings options={options} onChange={setOptions} />
          </div>
        )}
      </div>
    </form>
  );
}

export function ChatMessageItem({ message }: { message: ChatMessage }) {
  const [copied, setCopied] = useState(false);
  const isUser = message.role === "user";
  const parsed = isUser ? null : parseThinking(message.content, message.reasoning);
  const answer = parsed?.answer ?? "";
  const hasThinking = !!parsed?.thinking;
  // A thinking-only turn shows just the disclosure — no empty answer bubble.
  const showBubble = isUser || answer.length > 0 || !hasThinking;

  const handleCopy = () => {
    void navigator.clipboard?.writeText(isUser ? message.content : (answer || message.content));
    setCopied(true);
    setTimeout(() => setCopied(false), 2000);
  };

  return (
    <div className="min-w-0 space-y-2 break-words py-5">
      <div className="text-xs font-medium text-muted-foreground">{isUser ? "You" : "Assistant"}</div>
      <div>
        {isUser ? (
          <p className="whitespace-pre-wrap text-sm">{message.content}</p>
        ) : (
          <>
            {parsed?.thinking && <ThinkingBlock thinking={parsed.thinking} />}
            {answer ? (
              <MarkdownMessage content={answer} />
            ) : !hasThinking ? (
              <p className="text-sm italic text-muted-foreground">No response generated</p>
            ) : null}
          </>
        )}
        {showBubble && (
          <div className="mt-2 flex items-center justify-end gap-2">
            {!isUser && typeof message.tokens === "number" && (
              <span className="text-xs text-muted-foreground">{message.tokens} {message.tokens === 1 ? "token" : "tokens"}</span>
            )}
            <button type="button" onClick={handleCopy} aria-label="Copy message" className="p-1 hover:bg-accent">
              {copied ? <Check className="w-3 h-3 text-foreground" /> : <Copy className="w-3 h-3 text-muted-foreground" />}
            </button>
          </div>
        )}
      </div>
    </div>
  );
}
