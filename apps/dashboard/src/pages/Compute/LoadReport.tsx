import { useState } from "react";
import { Button } from "@/components/ui/button";
import { readReport, type Measurement } from "./readLoadReport";

export function LoadReport({ apply }: { apply: (rate: string) => void }) {
  const [measurement, setMeasurement] = useState<Measurement>();
  const [error, setError] = useState(false);

  async function read(input: HTMLInputElement) {
    const file = input.files?.[0];
    setMeasurement(undefined);
    setError(false);
    if (!file) return;
    try {
      if (file.size > 256 * 1024) throw new Error();
      const result = readReport(await file.text());
      if (input.files?.[0] === file) setMeasurement(result);
    } catch {
      if (input.files?.[0] === file) setError(true);
    }
  }

  return <details className="mt-4">
    <summary className="cursor-pointer font-medium">Use a load test</summary>
    <div className="mt-3 space-y-3 border-l pl-4">
      <p className="text-muted-foreground">Choose the JSON report from a stepped load test. The file stays in your browser.</p>
      <input aria-label="Load test report" type="file" accept=".json,application/json"
        className="w-full min-w-0 truncate text-xs file:mr-3 file:border file:bg-background file:px-3 file:py-2 file:text-foreground"
        onChange={event => read(event.currentTarget)} />
      {error && <p role="alert">Choose a complete site load report generated with --rates, up to 256 KiB.</p>}
      {measurement && <div className="space-y-2" aria-live="polite">
        <p>{measurement.tested ? `Passed at ${measurement.tested} requests/s.` : "No rate passed every check."}
          {measurement.missed && ` Stopped at ${measurement.missed} requests/s.`}</p>
        {measurement.rate !== null && <>
          <p className="text-muted-foreground">At the highest passing rate, at least {measurement.rate} replies/s met all three time limits. Use this value only if you tested one model replica.</p>
          <Button type="button" variant="outline" onClick={() => apply(String(measurement.rate))}>
            Use {measurement.rate} requests/s per replica
          </Button>
        </>}
      </div>}
    </div>
  </details>;
}
