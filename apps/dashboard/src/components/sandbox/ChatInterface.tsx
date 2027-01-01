import { memo, useEffect, useRef, useState } from "react";
import { toast } from "sonner";
import {
  ArrowUp, Check, CodeXml, Copy, LetterText, Loader2, MessageSquare,
  Paperclip, SlidersHorizontal, Square, Table2, Terminal, Trash2, X,
} from "lucide-react";
import { Button } from "@/components/ui/button";
import { InfoHint } from "@/components/ui/info-hint";
import { chatContent, chatFileError, chatFileTypes } from "@/lib/sandboxMedia";
import { SandboxError } from "@/lib/sandboxGateway";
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

export interface ChatDeployment {
  threadId: string | null;
  modelName: string;
  engine?: string;
  model_type?: string;
}

const examples = [
  { label: "Short answer", icon: LetterText, prompt: "Explain why the sky is blue in two sentences." },
  { label: "Compare", icon: Table2, prompt: "Compare solar and wind power in a table with three rows." },
  { label: "Write code", icon: CodeXml, prompt: "Write a Python function that groups a list of words by their first letter. Include a test." },
];

export function ChatInterface({ deployment }: { deployment: ChatDeployment }) {
  const { messages, setMessages, clear } = useSandboxChat(deployment.threadId);
  const [input, setInput] = useState("");
  const [systemPrompt, setSystemPrompt] = useState("");
  const acceptsFiles = deployment.model_type === "inference" &&
    ["vllm", "vllm-omni", "vllm_omni", "sglang", "openai", "generic"].includes(deployment.engine ?? "");
  const picker = useRef<HTMLInputElement>(null);
  const [file, setFile] = useState<File>();
  const [fileError, setFileError] = useState("");
  // Keep the single file question and reply out of saved and replayed history.
  const [fileTurn, setFileTurn] = useState<ChatMessage[]>([]);
  const [pending, setPending] = useState<ChatMessage | null>(null);
  const [showSettings, setShowSettings] = useState(false);
  const [confirmClear, setConfirmClear] = useState(false);
  const [options, setOptions] = useState<TextOptions>({ stream: true });
  const [draft, setDraft] = useState("");
  const composer = useRef<HTMLTextAreaElement>(null);
  const conversation = useRef<HTMLDivElement>(null);
  const followOutput = useRef(true);
  const request = useRef<AbortController | null>(null);

  useEffect(() => () => request.current?.abort(), [deployment.threadId]);

  useEffect(() => {
    if (!confirmClear) return;
    const timeout = setTimeout(() => setConfirmClear(false), 3000);
    return () => clearTimeout(timeout);
  }, [confirmClear]);

  useEffect(() => {
    const log = conversation.current;
    if (log && followOutput.current) log.scrollTop = log.scrollHeight;
  }, [messages, fileTurn, pending, draft, showSettings]);

  function handleClear() {
    if (!confirmClear) {
      setConfirmClear(true);
      return;
    }
    clear();
    setFileTurn([]);
    setConfirmClear(false);
    composer.current?.focus();
  }

  async function handleSubmit(e: React.FormEvent) {
    e.preventDefault();
    if (!input.trim() || request.current || (fileError && !file)) return;

    // Only completed turns belong in the next prompt. Never replay model reasoning.
    const attachment = acceptsFiles ? file : undefined;
    const history = attachment ? [] : messages.map((m) => ({
      role: m.role,
      content: m.role === "assistant" ? parseThinking(m.content, m.reasoning).answer : m.content,
    }));
    const userMessage: ChatMessage = {
      id: crypto.randomUUID(),
      role: "user",
      content: input.trim(),
      timestamp: new Date(),
    };
    followOutput.current = true;
    setPending(userMessage);
    setFileTurn([]);
    setFileError("");
    setInput("");
    setConfirmClear(false);
    const controller = new AbortController();
    request.current = controller;
    const started = performance.now();

    try {
      const token = getToken();
      if (!token) throw new SandboxError("Sign in again to test this deployment.");
      const question = attachment ? await chatContent(userMessage.content, attachment, controller.signal) : userMessage.content;
      controller.signal.throwIfAborted();
      const fullMessages = [
        ...(systemPrompt.trim() ? [{ role: "system", content: systemPrompt.trim() }] : []),
        ...history,
        { role: "user", content: question },
      ];
      const response = await fetch(`${INFERENCE_URL.replace(/\/$/, "")}/v1/chat/completions`, {
        method: "POST", redirect: "error", cache: "no-store",
        headers: {
          "Content-Type": "application/json",
          Authorization: `Bearer ${token}`,
          "x-sandbox": "true",
        },
        signal: controller.signal,
        body: JSON.stringify({
          model: deployment.modelName,
          messages: fullMessages,
          ...options,
          ...(options.stream ? { stream_options: { include_usage: true } } : {}),
        }),
      });

      if (!response.ok) {
        if (attachment) throw new SandboxError(`File request failed (HTTP ${response.status}). Check the format and the model’s supported inputs.`);
        const err = await response.json().catch(() => ({}));
        throw new Error(err.detail || `API Error: ${response.status}`);
      }

      let firstTextMs: number | undefined;
      const result = await readCompletion(response, text => {
        const answer = parseThinking(text).answer;
        if (answer) firstTextMs ??= Math.round(performance.now() - started);
        setDraft(answer);
      });
      controller.signal.throwIfAborted();
      const assistantMessage: ChatMessage = {
        id: crypto.randomUUID(),
        role: "assistant",
        ...result,
        firstTextMs,
        timestamp: new Date(),
      };
      if (attachment) {
        setFileTurn([userMessage, assistantMessage]);
        setFile(undefined);
      } else {
        setMessages(prev => [...prev, userMessage, assistantMessage]);
      }
    } catch (error) {
      setInput(input);
      if (controller.signal.aborted) setFile(undefined);
      else if (attachment) setFileError(error instanceof SandboxError ? error.message : "Could not read the file response.");
      else toast.error(error instanceof Error ? error.message : "Failed to generate response");
    } finally {
      request.current = null;
      setDraft("");
      setPending(null);
    }
  }

  return (
    <form onSubmit={handleSubmit} className="flex h-[max(24rem,calc(100dvh-14rem))] flex-col sm:h-[max(24rem,calc(100dvh-12rem))]">
      <div className="flex shrink-0 items-center gap-1 border-b px-3 py-2 sm:px-5">
        <h2 className="mr-auto flex items-center gap-2 text-sm font-medium">
          <MessageSquare size={16} className="hidden sm:block" />Chat
        </h2>
        <Button type="button" variant="ghost" size="sm" aria-expanded={showSettings} aria-controls={showSettings ? "chat-settings" : undefined}
          className={cn("px-2 text-[13px]", showSettings && "bg-muted")} onClick={event => {
            if (!showSettings || event.currentTarget.form?.reportValidity()) setShowSettings(!showSettings);
          }}>
          <SlidersHorizontal size={15} />
          <span className="sr-only">System prompt and </span>Settings
        </Button>
        <Button type="button" variant="ghost" size="sm" onClick={handleClear}
          disabled={!!pending || !(messages.length || fileTurn.length)} className={cn("px-2 text-[13px]", confirmClear && "bg-muted")}>
          <Trash2 size={15} />{confirmClear ? "Confirm clear" : "Clear"}
        </Button>
      </div>
      {showSettings && (
        <fieldset id="chat-settings" disabled={!!pending} className="max-h-[32dvh] shrink-0 overflow-y-auto border-b bg-sidebar">
          <div className="mx-auto max-w-4xl space-y-3 p-4 sm:px-6">
            <label className="block text-xs">System prompt
              <textarea value={systemPrompt} onChange={event => setSystemPrompt(event.target.value)}
                placeholder="Optional system prompt…" className="mt-1 block h-16 w-full resize-y border border-input bg-background px-3 py-2 text-sm" />
            </label>
            <TextSettings options={options} onChange={setOptions} />
          </div>
        </fieldset>
      )}
      {!messages.length && !fileTurn.length && !pending ? (
        <div className="flex min-h-0 flex-1 overflow-y-auto">
          <div className="m-auto flex max-w-full flex-col items-center gap-4 p-4 sm:gap-5">
            <div className="hidden size-11 place-items-center bg-foreground text-background sm:grid">
              <Terminal aria-hidden="true" size={24} />
            </div>
            <h3 className="text-lg font-semibold tracking-tight sm:text-xl">Test a prompt</h3>
            <div className="flex flex-wrap justify-center gap-2">
              {examples.map(({ label, icon: Icon, prompt }) => (
                <button key={label} type="button" className="console-button h-9 px-2 text-[13px] sm:px-3"
                  disabled={!!input && !examples.some(example => example.prompt === input)}
                  onClick={() => {
                    setInput(prompt);
                    composer.current?.focus();
                  }}>
                  <Icon size={15} className="text-muted-foreground" />{label}
                </button>
              ))}
            </div>
          </div>
        </div>
      ) : (
        <div ref={conversation} role="log" aria-label="Conversation" aria-busy={!!pending}
          className="min-h-0 flex-1 overflow-y-auto overscroll-contain"
          onScroll={event => {
            const { scrollTop, scrollHeight, clientHeight } = event.currentTarget;
            followOutput.current = scrollHeight - clientHeight - scrollTop < 48;
          }}>
          <div className="mx-auto max-w-4xl divide-y px-4 sm:px-6">
            {messages.map(message => <ChatMessageItem key={message.id} message={message} model={deployment.modelName} />)}
            {!!fileTurn.length && <section>
              <p className="pt-4 text-xs text-muted-foreground">File question · Cleared on your next message</p>
              {fileTurn.map(message => <ChatMessageItem key={message.id} message={message} model={deployment.modelName} />)}
            </section>}
            {pending && <>
              <ChatMessageItem message={pending} />
              <div className="space-y-2 py-5 text-sm">
                <div className="flex min-h-8 items-center gap-2 text-[13px] font-semibold">
                  <Loader2 className="size-4 shrink-0 animate-spin" />
                  <span className="truncate">{deployment.modelName}</span>
                </div>
                <p className="whitespace-pre-wrap leading-relaxed [overflow-wrap:anywhere]">{draft || "Generating…"}</p>
              </div>
            </>}
          </div>
        </div>
      )}
      <div className="mx-auto w-full max-w-4xl shrink-0 p-3 pt-2 sm:p-6 sm:pt-3">
        {fileError && <div role="alert" className="mb-2 flex items-center gap-2 text-sm">
          {fileError}
          <button type="button" aria-label="Dismiss file error" className="console-icon ml-auto" onClick={() => setFileError("")}>
            <X size={15} />
          </button>
        </div>}
        <div className="border border-input bg-background focus-within:border-foreground">
          {acceptsFiles && file && <div className="border-b bg-sidebar px-3 py-2 text-xs">
            <div className="flex items-center gap-2">
              <Paperclip size={14} className="shrink-0" />
              <span className="min-w-0 truncate font-medium">{file.name}</span>
              <button type="button" disabled={!!pending} aria-label="Remove file" className="console-icon ml-auto"
                onClick={() => { setFile(undefined); setFileError(""); composer.current?.focus(); }}>
                <X size={15} />
              </button>
            </div>
            <p className="text-muted-foreground">This question and reply stay out of saved chat and later prompts.</p>
          </div>}
          <textarea
            ref={composer}
            aria-label="Message"
            value={input}
            onChange={event => setInput(event.target.value)}
            onKeyDown={event => {
              if (event.key === "Enter" && !event.shiftKey && !event.nativeEvent.isComposing) {
                event.preventDefault();
                event.currentTarget.form?.requestSubmit();
              }
            }}
            placeholder={file ? "Ask about this file…" : "Type your message…"}
            rows={2}
            className="block max-h-[min(10rem,20dvh)] min-h-16 w-full resize-none bg-transparent px-4 py-3 text-base leading-relaxed outline-none [field-sizing:content] sm:text-sm"
            readOnly={!!pending}
          />
          <div className="flex items-center gap-3 px-2 pb-2 pl-4">
            {acceptsFiles && !file && <div className="flex items-center">
              <input type="file" ref={picker} hidden aria-label="Chat attachment" accept={chatFileTypes.join(",")}
                disabled={!!pending} onChange={event => {
                  const selected = event.currentTarget.files?.[0];
                  event.currentTarget.value = "";
                  if (!selected) return;
                  const error = chatFileError(selected);
                  setFileError(error ?? "");
                  if (!error) setFile(selected);
                  composer.current?.focus();
                }} />
              <Button type="button" size="sm" variant="ghost" disabled={!!pending} className="-ml-2 px-2"
                onClick={() => picker.current?.click()}><Paperclip size={15} />Attach</Button>
              <InfoHint label="File support">
                Use a model that supports the file. Attach one PNG, JPEG, WAV or MP4 up to 16 MiB.
                Images and video can be up to 4096 × 4096. Audio and video can be up to 60 seconds.
                Use 16-bit PCM WAV with one or two channels at 8–48 kHz.
              </InfoHint>
            </div>}
            <span className="hidden text-xs text-muted-foreground sm:block">Shift + Enter for a new line</span>
            {pending ? (
              <Button key="stop" type="button" size="sm" className="ml-auto" onClick={() => {
                request.current?.abort();
                composer.current?.focus();
              }}>
                <Square size={12} fill="currentColor" /> Stop
              </Button>
            ) : (
              <Button key="send" type="submit" size="sm" disabled={!input.trim() || (!!fileError && !file)} className="ml-auto">
                Send <ArrowUp size={16} />
              </Button>
            )}
          </div>
        </div>
      </div>
    </form>
  );
}

export const ChatMessageItem = memo(function ChatMessageItem({ message, model = "Assistant" }: { message: ChatMessage; model?: string }) {
  const [copied, setCopied] = useState(false);
  const isUser = message.role === "user";
  const parsed = isUser ? null : parseThinking(message.content, message.reasoning);
  const answer = parsed?.answer ?? "";
  const canCopy = isUser || answer.length > 0 || !parsed?.thinking;

  useEffect(() => {
    if (!copied) return;
    const timeout = setTimeout(() => setCopied(false), 2000);
    return () => clearTimeout(timeout);
  }, [copied]);

  async function handleCopy() {
    try {
      await navigator.clipboard.writeText(isUser ? message.content : (answer || message.content));
      setCopied(true);
    } catch {
      toast.error("Could not copy. Select the message and copy it manually.");
    }
  }

  return (
    <article className="min-w-0 space-y-2 py-4 [overflow-wrap:anywhere] sm:py-5">
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-xs tabular-nums text-muted-foreground">
        <h3 className="mr-auto text-[13px] font-semibold text-foreground">{isUser ? "You" : model}</h3>
        {!isUser && typeof message.firstTextMs === "number" && (
          <span title="From sending the prompt to receiving the first visible text in this browser">
            First text {message.firstTextMs.toLocaleString()} ms
          </span>
        )}
        {!isUser && typeof message.tokens === "number" && (
          <span>{message.tokens} {message.tokens === 1 ? "token" : "tokens"}</span>
        )}
        {canCopy && (
          <button type="button" onClick={handleCopy} aria-label="Copy message" title={copied ? "Copied" : "Copy message"} className="console-icon">
            {copied ? <Check size={15} className="text-foreground" /> : <Copy size={15} />}
          </button>
        )}
      </div>
      {isUser ? (
        <p className="whitespace-pre-wrap text-sm leading-relaxed">{message.content}</p>
      ) : (
        <>
          {parsed?.thinking && <ThinkingBlock thinking={parsed.thinking} />}
          {answer ? (
            <MarkdownMessage content={answer} />
          ) : !parsed?.thinking ? (
            <p className="text-sm italic text-muted-foreground">No response generated</p>
          ) : null}
        </>
      )}
    </article>
  );
});
