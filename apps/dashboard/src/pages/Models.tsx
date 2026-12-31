import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Navigate } from "react-router-dom";
import { RefreshCw, Trash2 } from "lucide-react";
import { toast } from "sonner";
import type { AxiosError } from "axios";
import { Button } from "@/components/ui/button";
import { useAuth } from "@/context/AuthContext";
import { listModels, deleteModel, type CachedModel } from "@/services/modelService";

function formatBytes(bytes: number) {
  if (bytes <= 0) return "0 B";
  const units = ["B", "KiB", "MiB", "GiB", "TiB"];
  const index = Math.min(Math.floor(Math.log(bytes) / Math.log(1024)), units.length - 1);
  return `${(bytes / 1024 ** index).toFixed(1)} ${units[index]}`;
}

function inProgress(model: CachedModel) {
  return model.status === "downloading" || model.status === "pending";
}

export default function Models() {
  const { hasPermission, isSuperadmin } = useAuth();
  // The installation shares a single cache across organizations.
  if (!isSuperadmin || !hasPermission("model:list")) return <Navigate to="/dashboard" replace />;
  return <ModelCache canDelete={hasPermission("model:delete")} />;
}

function ModelCache({ canDelete }: { canDelete: boolean }) {
  const client = useQueryClient();
  const cache = useQuery({
    queryKey: ["model-cache"],
    queryFn: listModels,
    refetchInterval: query => query.state.data?.some(inProgress) ? 3000 : false,
  });
  const removal = useMutation({
    mutationFn: (id: string) => deleteModel(id),
    onSuccess: () => {
      toast.success("Removed from the model cache");
      return client.invalidateQueries({ queryKey: ["model-cache"] });
    },
    onError: (err: AxiosError<{ detail?: string }>) => {
      toast.error(err.response?.data?.detail || "Could not delete the cached model.");
    },
  });

  return (
    <section className="space-y-5">
      <header className="flex items-start justify-between gap-3">
        <div className="space-y-1">
          <h1 className="text-[27px] font-semibold tracking-[-.04em]">Model cache</h1>
          <p className="text-sm text-muted-foreground">Local copies shared by all organizations.</p>
        </div>
        <Button variant="outline" size="icon" aria-label="Refresh cache" disabled={cache.isFetching}
          onClick={() => void cache.refetch()}>
          <RefreshCw aria-hidden size={15} />
        </Button>
      </header>
      {cache.isError ? (
        <div role="alert" className="flex items-center gap-3 border-y py-5 text-sm">
          Could not load the model cache.
          <Button variant="outline" disabled={cache.isFetching} onClick={() => void cache.refetch()}>Retry</Button>
        </div>
      ) : cache.isPending ? (
        <p role="status" className="border-y py-10 text-center text-sm text-muted-foreground">Loading model cache…</p>
      ) : !cache.data.length ? (
        <p className="border-y py-12 text-center text-sm text-muted-foreground">No cached models yet.</p>
      ) : (
        <ul className="divide-y border-y text-sm">
          {cache.data.map(model => {
            const progress = inProgress(model) && model.bytes_total > 0
              ? Math.min(100, Math.round(100 * model.bytes_done / model.bytes_total))
              : null;
            const name = [model.model_id, model.revision].filter(Boolean).join(" @ ");
            return (
              <li key={model.id} className="flex items-start justify-between gap-4 py-4">
                <div className="min-w-0 flex-1 space-y-1.5 [overflow-wrap:anywhere]">
                  <div className="flex flex-wrap items-center gap-x-4 gap-y-1">
                    <span className="font-semibold">{model.model_id}</span>
                    <span className="text-xs capitalize text-muted-foreground">{model.status}</span>
                  </div>
                  <div className="flex flex-wrap gap-x-4 gap-y-1 text-xs text-muted-foreground">
                    <span>{model.source}</span>
                    {model.engine_hint && <span>{model.engine_hint}</span>}
                    {model.revision && <span className="font-mono" title={model.revision}>{model.revision.slice(0, 12)}</span>}
                    {model.status === "cached" ? (
                      <span>{formatBytes(model.bytes_done || model.bytes_total)} on disk</span>
                    ) : model.bytes_total > 0 && (
                      <span>{formatBytes(model.bytes_done)} / {formatBytes(model.bytes_total)}</span>
                    )}
                  </div>
                  {progress !== null && (
                    <div className="flex max-w-xs items-center gap-2 text-xs tabular-nums">
                      <progress className="h-1 flex-1 accent-foreground" aria-label={name} value={progress} max={100} />
                      {progress}%
                    </div>
                  )}
                  {model.status === "error" && model.error && <p className="text-xs">{model.error}</p>}
                </div>
                {canDelete && (
                  <Button variant="outline" size="sm" disabled={removal.isPending} aria-label={`Delete ${name}`}
                    onClick={() => {
                      if (window.confirm(`Delete ${name} from the shared cache for all organizations?`)) {
                        removal.mutate(model.id);
                      }
                    }}>
                    <Trash2 size={14} aria-hidden />Delete
                  </Button>
                )}
              </li>
            );
          })}
        </ul>
      )}
    </section>
  );
}
