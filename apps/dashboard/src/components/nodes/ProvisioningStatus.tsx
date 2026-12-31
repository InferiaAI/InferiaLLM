import { CheckCircle2, Circle, Loader2, XCircle } from "lucide-react";
import { cn } from "@/lib/utils";
import { ALL_PHASES, type ProvisioningSummary, type ProvisioningPhase } from "@/services/provisioningService";

const PHASE_LABELS: Record<string, string> = {
  preflight: "Preflight checks",
  provisioning: "Provision compute",
  bootstrapping: "Start worker",
  ready: "Ready",
};

function PhaseIcon({ status }: { status: ProvisioningPhase["status"] | "pending" }) {
  if (status === "running") {
    return <Loader2 className="w-4 h-4 animate-spin text-foreground" data-icon="spinner" />;
  }
  if (status === "succeeded") {
    return <CheckCircle2 className="w-4 h-4 text-emerald-500" data-icon="check" />;
  }
  if (status === "failed") {
    return <XCircle className="w-4 h-4 text-destructive" data-icon="error" />;
  }
  return <Circle className="w-4 h-4 text-muted-foreground/40" data-icon="pending" />;
}

export default function ProvisioningStatus(
  { summary, attemptCount = 0 }:
  { summary: ProvisioningSummary; attemptCount?: number },
) {
  const byPhase = new Map(summary.phases.map(p => [p.phase, p]));
  const failed = summary.phases.find(p => p.status === "failed");
  // Only surface the "Attempt N" badge when we've genuinely retried —
  // a first-attempt job has attempt_count=1 and no badge is helpful.
  const showAttemptBadge = attemptCount > 1;

  // The reconciler publishes a fixed sequence. Direct providers can supply
  // their own phases, and a registered worker may have no job history.
  const standard = new Set<string>(ALL_PHASES);
  const reported = [...byPhase.keys()];
  const phaseSkeleton = reported.length && reported.every(phase => standard.has(phase))
    ? ALL_PHASES : reported;

  return (
    <div className="rounded-md border border-border bg-card text-card-foreground p-6">
      <div className="flex items-center justify-between mb-4">
        <h3 className="text-sm font-semibold">Provisioning Status</h3>
        {showAttemptBadge && (
          <span
            className="px-2 py-0.5 rounded border border-border text-muted-foreground text-xs font-medium"
            data-testid="provisioning-attempt-badge"
          >
            Attempt {attemptCount}
          </span>
        )}
      </div>
      {summary.error && !failed && (
        <p role="alert" className="mb-4 text-sm text-destructive">{summary.error.message || summary.error.code}</p>
      )}
      {!summary.error && phaseSkeleton.length === 0 && (
        <p className="text-sm text-muted-foreground">
          {summary.current_phase ? `Current phase · ${summary.current_phase.replaceAll("_", " ")}` : "No provisioning events recorded."}
        </p>
      )}
      {failed && (
        <div className="mb-4 rounded-md border border-destructive/30 text-destructive px-3 py-2 text-sm">
          <div className="font-semibold">Provisioning failed at {PHASE_LABELS[failed.phase] || failed.phase}</div>
          {failed.last_message && (
            <div className="font-mono text-xs mt-1 break-all">{failed.last_message}</div>
          )}
        </div>
      )}
      <ol className="space-y-2">
        {phaseSkeleton.map((phase) => {
          const p = byPhase.get(phase);
          let status: ProvisioningPhase["status"] | "pending" = p?.status ?? "pending";
          if (phase === "ready" && summary.current_phase === "ready" && status === "pending" && summary.terminal && !failed && !summary.error) {
            status = "succeeded";
          }
          return (
            <li
              key={phase}
              data-testid={`phase-row-${phase}`}
              className={cn(
                "flex items-start gap-3 text-sm",
                status === "pending" && "text-muted-foreground/60",
              )}
            >
              <div className="mt-0.5"><PhaseIcon status={status} /></div>
              <div className="flex-1">
                <div className="font-medium">{PHASE_LABELS[phase] || phase.replaceAll("_", " ")}</div>
                {status === "running" && p?.last_message && (
                  <div className="text-xs text-muted-foreground font-mono mt-0.5 break-all">
                    {p.last_message}
                  </div>
                )}
              </div>
            </li>
          );
        })}
      </ol>
    </div>
  );
}
