import { useEffect, useRef, useState } from "react";
import { Download, RefreshCcw, Trash2 } from "lucide-react";
import { stripAnsi } from "@/components/nodes/stripAnsi";
import { computeApi, openSocket } from "@/lib/api";
import { logStreamUrl, type NodeLogStream } from "@/services/nodeService";

const MAX_LINES = 2000;

function formatLines(value: unknown): string[] {
    if (value == null) return [];
    if (Array.isArray(value)) return value.flatMap(formatLines);
    if (typeof value === "object") {
        const row = value as Record<string, unknown>;
        return formatLines(row.log ?? row.message ?? row.raw ?? JSON.stringify(value));
    }
    const text = String(value);
    if (text.startsWith("{") || text.startsWith("[")) {
        try {
            const parsed = JSON.parse(text);
            if (Array.isArray(parsed) || parsed?.log != null || parsed?.message != null || parsed?.raw != null) {
                return formatLines(parsed);
            }
        } catch { /* Preserve plain text. */ }
    }
    return stripAnsi(text).split("\n").filter(line => line.trim());
}

export default function TerminalLogs({ deploymentId }: { deploymentId: string }) {
    const [lines, setLines] = useState<string[]>([]);
    const [status, setStatus] = useState<"Connecting" | "Live" | "Stopped" | "Saved logs">("Connecting");
    const [note, setNote] = useState("");
    const [autoScroll, setAutoScroll] = useState(true);
    const [attempt, setAttempt] = useState(0);
    const scrollRef = useRef<HTMLPreElement>(null);

    useEffect(() => {
        let cancelled = false;
        let received = false;
        let finished = false;
        let socket: WebSocket | undefined;
        const path = `/deployment/logs/${deploymentId}`;

        // onerror and onclose may both fire. Fetch one snapshot, and never
        // overwrite live output or the next deployment's buffer.
        async function finish(message = "") {
            if (cancelled || finished) return;
            finished = true;
            setStatus("Stopped");
            setNote(message);
            if (received) return;
            try {
                const { data } = await computeApi.get(path + "/persisted");
                if (cancelled) return;
                const saved = formatLines(data.logs);
                if (saved.length) {
                    setLines(saved.slice(-MAX_LINES));
                    setStatus("Saved logs");
                }
            } catch {
                if (!cancelled) setNote(message || "Could not load saved logs.");
            }
        }

        async function connect() {
            setStatus("Connecting");
            setNote("");
            setLines([]);
            const { data } = await computeApi.get<NodeLogStream>(path + "/stream");
            if (cancelled) return;
            const ws = openSocket(logStreamUrl(data));
            socket = ws;
            ws.onopen = () => {
                if (cancelled || finished) return;
                setStatus("Live");
                if (data.subscription) ws.send(JSON.stringify(data.subscription));
            };
            ws.onmessage = event => {
                if (cancelled || finished) return;
                let content: unknown = event.data;
                try {
                    const message = JSON.parse(event.data);
                    if (message.type === "error") {
                        void finish(message.message || "Log stream failed.");
                        ws.close();
                        return;
                    }
                    if (message.type !== "log") return;
                    content = message.data;
                } catch { /* Some providers send plain text. */ }
                const next = formatLines(content);
                if (!next.length) return;
                received = true;
                setLines(previous => [...previous, ...next].slice(-MAX_LINES));
            };
            ws.onerror = () => void finish("Live connection failed.");
            ws.onclose = () => void finish();
        }
        void connect().catch((error: unknown) => {
            void finish(error instanceof Error ? error.message : "Could not open live logs.");
        });
        return () => {
            cancelled = true;
            socket?.close();
        };
    }, [deploymentId, attempt]);

    useEffect(() => {
        if (autoScroll && scrollRef.current) scrollRef.current.scrollTop = scrollRef.current.scrollHeight;
    }, [lines, autoScroll]);

    function download() {
        const url = URL.createObjectURL(new Blob([lines.join("\n")], { type: "text/plain" }));
        const link = document.createElement("a");
        link.href = url;
        link.download = `logs-${deploymentId}.txt`;
        link.click();
        URL.revokeObjectURL(url);
    }

    return (
        <section className="rounded-md border border-border bg-card text-sm">
            <div className="flex flex-wrap items-center gap-3 border-b border-border px-4 py-3">
                <span role="status" className={status === "Live" ? "text-emerald-700 dark:text-emerald-400" : "text-muted-foreground"}>
                    {status}
                </span>
                <span className="mr-auto text-xs text-muted-foreground">{lines.length} lines</span>
                <label className="flex items-center gap-2">
                    <input className="accent-foreground" type="checkbox" checked={autoScroll} onChange={event => setAutoScroll(event.target.checked)} />
                    Auto-scroll
                </label>
                <button className="rounded-md p-2 hover:bg-muted disabled:opacity-50" disabled={!lines.length}
                    aria-label="Clear displayed logs" onClick={() => setLines([])}><Trash2 className="h-4 w-4" /></button>
                <button className="rounded-md p-2 hover:bg-muted disabled:opacity-50" disabled={!lines.length}
                    aria-label="Download logs" onClick={download}><Download className="h-4 w-4" /></button>
                <button className="rounded-md p-2 hover:bg-muted" aria-label="Reconnect" onClick={() => setAttempt(value => value + 1)}>
                    <RefreshCcw className="h-4 w-4" />
                </button>
            </div>
            {note && <p className="px-4 pt-3 text-muted-foreground">{note}</p>}
            <pre ref={scrollRef} className="h-[500px] overflow-auto whitespace-pre-wrap break-all p-4 font-mono text-xs leading-relaxed text-foreground">
                {lines.length ? lines.join("\n") : status === "Live" ? "Waiting for log data…" : status === "Connecting" ? "Connecting…" : "No logs to display."}
            </pre>
        </section>
    );
}
