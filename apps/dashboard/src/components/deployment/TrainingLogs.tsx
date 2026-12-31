import { useEffect, useRef, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { computeApi } from "@/lib/api";
import { RefreshCcw } from "lucide-react";

export default function TrainingLogs({ deploymentId }: { deploymentId: string }) {
    const [autoRefresh, setAutoRefresh] = useState(false);
    const scrollRef = useRef<HTMLPreElement>(null);
    const logs = useQuery({
        queryKey: ["training-logs", deploymentId],
        queryFn: async () => {
            const path = `/deployment/logs/${deploymentId}`;
            const { data } = await computeApi.get(path);
            const entries = data?.source === "none" ? (await computeApi.get(path + "/persisted")).data.logs : data?.logs;
            if (entries == null) return "";
            return (Array.isArray(entries) ? entries : [entries])
                .map((entry: unknown) => typeof entry === "string" ? entry : JSON.stringify(entry))
                .join("\n").replace(/[^\n\r]*\r(?!\n)/g, "");
        },
        refetchInterval: autoRefresh ? 5000 : false,
        retry: false,
    });

    useEffect(() => {
        if (scrollRef.current) scrollRef.current.scrollTop = scrollRef.current.scrollHeight;
    }, [logs.data]);

    return (
        <section className="rounded-md border border-border bg-card text-sm">
            <div className="flex flex-wrap items-center gap-3 border-b border-border px-4 py-3">
                <h3 className="mr-auto font-medium">Training logs</h3>
                <label className="flex items-center gap-2">
                    <input type="checkbox" checked={autoRefresh} onChange={event => setAutoRefresh(event.target.checked)} className="accent-foreground" />
                    Refresh every 5 seconds
                </label>
                <button type="button" onClick={() => void logs.refetch()} disabled={logs.isFetching}
                    className="rounded-md p-2 hover:bg-muted" aria-label="Refresh logs">
                    <RefreshCcw className={logs.isFetching ? "h-4 w-4 animate-spin" : "h-4 w-4"} />
                </button>
            </div>
            {logs.isError && <p role="alert" className="p-4 text-destructive">Could not load training logs.</p>}
            <pre ref={scrollRef} className="h-[500px] overflow-auto whitespace-pre-wrap break-all p-4 font-mono text-xs text-foreground">
                {logs.data || (logs.isLoading ? "Loading logs…" : "No logs available yet.")}
            </pre>
        </section>
    );
}
