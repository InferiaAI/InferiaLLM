import { useEffect, useRef, useState } from "react";
import { getToken } from "@/lib/tokenStore";
import { openSocket, toWsUrl } from "@/lib/api";
import { cn } from "@/lib/utils";
import {
  getProvisioningLogs,
  getEC2Console,
  type ProvisioningEvent,
} from "@/services/provisioningService";
import { getNodeLogStream, logStreamUrl } from "@/services/nodeService";
import { stripAnsi } from "./stripAnsi";
import type { ComputeProvider } from "@/hooks/useComputeProviders";

interface Props {
  nodeId: string;
  deploymentId?: string;
  containerId?: string;
  className?: string;
  poolMode?: ComputeProvider["pool_mode"];
  nodeState?: string;
}

export default function NodeLogs(props: Props) {
  const isAwsProvisioning =
    props.poolMode === "aws" &&
    (props.nodeState === "provisioning" || props.nodeState === "terminated");

  if (isAwsProvisioning) {
    return <AwsProvisioningLogs nodeId={props.nodeId} className={props.className} />;
  }

  return (
    <NodeLogsWS
      key={JSON.stringify([props.nodeId, props.poolMode, props.deploymentId, props.containerId])}
      direct={props.poolMode === "direct"}
      nodeId={props.nodeId}
      deploymentId={props.deploymentId}
      containerId={props.containerId}
      className={props.className}
    />
  );
}

function NodeLogsWS({
  direct,
  nodeId,
  deploymentId,
  containerId,
  className,
}: {
  direct: boolean;
  nodeId: string;
  deploymentId?: string;
  containerId?: string;
  className?: string;
}) {
  const [lines, setLines] = useState<string[]>([]);
  const [status, setStatus] = useState<"connecting" | "open" | "closed" | "error">("connecting");
  const [autoScroll, setAutoScroll] = useState(true);
  const [errorMsg, setErrorMsg] = useState<string>("");
  const [attempt, setAttempt] = useState(0);
  const preRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    let cancelled = false;
    let ws: WebSocket | undefined;

    const connect = async () => {
      if (!getToken()) throw new Error("Sign in again to view logs.");
      const stream = direct ? await getNodeLogStream(nodeId) : null;
      if (cancelled) return;
      const params = new URLSearchParams();
      if (deploymentId) params.set("deployment", deploymentId);
      if (containerId) params.set("container", containerId);
      const qs = params.toString();
      const url = stream ? logStreamUrl(stream) : toWsUrl(`/v1/admin/workers/${nodeId}/logs${qs ? `?${qs}` : ""}`);
      const socket = openSocket(url);
      ws = socket;

      socket.onopen = () => {
        if (cancelled) return;
        setStatus("open");
        if (stream?.subscription) socket.send(JSON.stringify(stream.subscription));
      };
      socket.onmessage = (event) => {
        if (cancelled) return;
        let text = String(event.data);
        try {
          const obj = JSON.parse(text);
          if (obj.type === "error") {
            setStatus("error");
            setErrorMsg(obj.message || "Log stream failed.");
            return;
          }
          if (obj.type !== "log") return;
          const prefix = obj.stream === "stderr" ? "[ERR] " : obj.stream === "stdout" ? "[OUT] " : "";
          text = prefix + (typeof obj.data === "string" ? obj.data : JSON.stringify(obj.data ?? ""));
        } catch { /* A worker can also emit plain text. */ }
        const next = stripAnsi(text).split("\n").filter(line => line.trim());
        setLines(previous => [...previous, ...next].slice(-2000));
      };
      socket.onerror = () => {
        if (cancelled) return;
        setStatus("error");
        setErrorMsg("Log connection failed.");
      };
      socket.onclose = () => {
        if (!cancelled) setStatus(current => current === "error" ? current : "closed");
      };
    };
    void connect().catch((error: unknown) => {
      if (cancelled) return;
      setStatus("error");
      setErrorMsg(error instanceof Error ? error.message : "Could not open the log stream.");
    });
    return () => {
      cancelled = true;
      ws?.close();
    };
  }, [nodeId, deploymentId, containerId, direct, attempt]);

  useEffect(() => {
    if (autoScroll && preRef.current) {
      preRef.current.scrollTop = preRef.current.scrollHeight;
    }
  }, [lines, autoScroll]);

  return (
    <div className={cn("rounded-md border border-border bg-card text-card-foreground overflow-hidden", className)}>
      <div className="flex items-center justify-between px-4 py-2 border-b text-xs">
        <div className="flex items-center gap-3 font-mono">
          <span
            className={cn(
              "inline-flex items-center gap-1.5 px-2 py-0.5 rounded border",
              status === "open" && "border-emerald-500/20 text-emerald-600 dark:text-emerald-400 bg-emerald-500/10",
              status === "connecting" && "border-border text-muted-foreground",
              status === "closed" && "border-muted-foreground/20 text-muted-foreground bg-muted-foreground/10",
              status === "error" && "border-red-500/20 text-red-600 dark:text-red-400 bg-red-500/10",
            )}
          >
            <span
              className={cn(
                "w-1.5 h-1.5 rounded-full",
                status === "open" && "bg-emerald-500",
                status === "connecting" && "bg-muted-foreground",
                status === "closed" && "bg-muted-foreground",
                status === "error" && "bg-red-500",
              )}
            />
            {status}
          </span>
          <span className="text-muted-foreground">{lines.length} lines</span>
          {errorMsg && <span className="text-red-600 dark:text-red-400">{errorMsg}</span>}
        </div>
        <div className="flex items-center gap-3">
          {(status === "error" || status === "closed") && (
            <button
              onClick={() => {
                setStatus("connecting");
                setErrorMsg("");
                setLines([]);
                setAttempt(value => value + 1);
              }}
              className="px-2 py-0.5 rounded border bg-background hover:bg-muted/50 font-medium"
            >
              Retry
            </button>
          )}
          <label className="inline-flex items-center gap-2 cursor-pointer">
            <input
              type="checkbox"
              checked={autoScroll}
              onChange={(e) => setAutoScroll(e.target.checked)}
              className="accent-foreground"
            />
            Auto-scroll
          </label>
        </div>
      </div>
      <div
        ref={preRef}
        className="h-[480px] overflow-y-auto bg-background text-foreground font-mono text-xs p-4 whitespace-pre-wrap break-all"
      >
        {lines.length === 0 ? (
          <div className="text-muted-foreground">{status === "closed" || status === "error" ? "No logs received." : "Waiting for log data…"}</div>
        ) : (
          lines.map((l, i) => <div key={i}>{l}</div>)
        )}
      </div>
    </div>
  );
}

// ─── AWS provisioning log viewer (polls REST; no WebSocket) ──────────────────

function AwsProvisioningLogs({ nodeId, className }: { nodeId: string; className?: string }) {
  const [events, setEvents] = useState<ProvisioningEvent[]>([]);
  const [consoleLogs, setConsoleLogs] = useState<string[] | null>(null);
  const [consoleLoading, setConsoleLoading] = useState(false);
  const afterRef = useRef(0);

  useEffect(() => {
    let cancelled = false;
    const tick = async () => {
      try {
        const r = await getProvisioningLogs(nodeId, afterRef.current);
        if (cancelled) return;
        if (r.events.length) {
          setEvents(prev => [...prev, ...r.events].slice(-2000));
          if (r.next_after != null) {
            afterRef.current = r.next_after;
          }
        }
      } catch { /* swallow */ }
    };
    void tick();
    const h = window.setInterval(() => void tick(), 2000);
    return () => { cancelled = true; window.clearInterval(h); };
  }, [nodeId]);

  const fetchConsole = async () => {
    setConsoleLoading(true);
    try {
      const c = await getEC2Console(nodeId);
      setConsoleLogs(c.logs);
    } finally { setConsoleLoading(false); }
  };

  return (
    <div className={cn("space-y-3", className)}>
      <div className="flex justify-end">
        <button
          onClick={() => void fetchConsole()}
          disabled={consoleLoading}
          className="h-8 px-3 border rounded-md text-xs hover:bg-muted/50"
        >
          {consoleLoading ? "Fetching…" : "Fetch EC2 console"}
        </button>
      </div>
      {consoleLogs && (
        <details open className="rounded-md border bg-card p-3">
          <summary className="text-xs font-semibold cursor-pointer">
            EC2 console output ({consoleLogs.length} lines)
          </summary>
          <pre className="mt-2 text-[11px] font-mono whitespace-pre-wrap break-all max-h-72 overflow-auto">
            {consoleLogs.join("\n")}
          </pre>
        </details>
      )}
      <div className="rounded-md border bg-card font-mono text-[11px] p-3 max-h-96 overflow-auto">
        {events.length === 0 ? (
          <div className="text-muted-foreground">Waiting for events…</div>
        ) : (
          events.map(e => (
            <div key={e.id} className={cn(
              "py-0.5",
              e.status === "failed" && "text-red-500",
              e.phase === "cloud_init" && "text-muted-foreground",
            )}>
              <span className="opacity-60">[{e.phase}/{e.status}]</span>{" "}
              {e.message ?? ""}
            </div>
          ))
        )}
      </div>
    </div>
  );
}
