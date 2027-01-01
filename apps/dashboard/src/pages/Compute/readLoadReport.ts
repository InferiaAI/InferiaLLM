export type Measurement = {
  tested: number | null;
  missed: number | null;
  rate: number | null;
};

const checks = ["schedule", "sample_size", "success", "integrity", "first_text", "completion", "decode", "coverage", "accounting"];

// Accept a complete sequence through the first failed run. A single passing
// repeat or a rounded target rate cannot substitute for measured throughput.
export function readReport(text: string): Measurement {
  const report = JSON.parse(text);
  const { rates, runs, repeats, deployment_id: id } = report;
  if (report.format !== "inferia.load.v1" || typeof id !== "string" || !id ||
      !Array.isArray(rates) || !rates.length || !Array.isArray(runs) || !runs.length ||
      !Number.isSafeInteger(repeats) || repeats < 1 || rates.length * repeats > 32 ||
      runs.length > rates.length * repeats ||
      !rates.every((r, i) => Number.isInteger(r) && r > (rates[i - 1] ?? 0) && r <= 10000)) {
    throw new Error();
  }
  let tested = null, missed = null, rate = null, lowest = Infinity;
  for (const [i, run] of runs.entries()) {
    const target = rates[Math.floor(i / repeats)];
    if (run.deployment_id !== id || run.target_rps !== target || typeof run.passed !== "boolean") {
      throw new Error();
    }
    if (!run.passed) {
      if (i !== runs.length - 1) throw new Error();
      missed = target;
      break;
    }
    const { on_time, success, elapsed_seconds, scheduled, seconds } = run;
    if (!checks.every(key => run.checks?.[key] === true) ||
        ![on_time, success, seconds].every(Number.isSafeInteger) ||
        success < 100 || success > scheduled || scheduled !== target * seconds ||
        run.attempted !== scheduled || run.dropped !== 0 || run.gateway?.successful_requests !== success ||
        !Number.isFinite(elapsed_seconds) || elapsed_seconds < seconds || on_time < 1 || on_time > success) {
      throw new Error();
    }
    lowest = Math.min(lowest, Math.floor(on_time * 1e6 / elapsed_seconds) / 1e6);
    if ((i + 1) % repeats === 0) {
      tested = target;
      rate = lowest;
      lowest = Infinity;
    }
  }
  if (report.passed !== (missed === null) || (!missed && runs.length !== rates.length * repeats) ||
      report.highest_passed_rps !== tested || report.on_time_rps_floor !== rate) throw new Error();
  return { tested, missed, rate };
}
