import { useState } from "react";
import { Button } from "@/components/ui/button";
import { InfoHint } from "@/components/ui/info-hint";
import { Input } from "@/components/ui/input";

const empty = {
  hosts: "", devices: "", width: "", reserve: "",
  rate: "", utilization: "", demand: "", gateway: "",
};
const example = {
  hosts: "100", devices: "8", width: "4", reserve: "5",
  rate: "2.5", utilization: "80", demand: "3", gateway: "400",
};
type Field = keyof typeof empty;
const isRate = (key: Field) => key === "rate" || key === "demand" || key === "gateway";

// Integer millionths keep user estimates exact at whole-user boundaries.
function rate(text: string) {
  const [integer, fraction = ""] = text.split(".");
  return BigInt(integer + fraction.padEnd(6, "0"));
}

function format(value: bigint, decimals = 0) {
  const scale = 10n ** BigInt(decimals);
  const fraction = (value % scale).toString().padStart(decimals, "0").replace(/0+$/, "");
  return (value / scale).toLocaleString("en-US") + (fraction ? "." + fraction : "");
}

function estimate(values: typeof empty) {
  const errors: Partial<Record<Field, string>> = {};
  function read(key: Field) {
    const text = values[key].trim();
    if (!text) return null;
    if (text.length > 16) {
      errors[key] = "Enter up to 16 characters.";
    } else if (isRate(key)) {
      const value = /^(?:\d+(?:\.\d{0,6})?|\.\d{1,6})$/.test(text) ? rate(text) : 0n;
      if (value > 0n) return value;
      errors[key] = "Use a positive rate with up to six decimal places.";
    } else if (key === "utilization") {
      if (/^\d+$/.test(text) && BigInt(text) > 0n && BigInt(text) <= 100n) return BigInt(text);
      errors[key] = "Enter a whole percentage from 1 to 100.";
    } else {
      if (/^\d+$/.test(text) && (key === "reserve" || BigInt(text) > 0n)) return BigInt(text);
      errors[key] = key === "reserve" ? "Enter zero or more whole hosts." : "Enter a positive whole number.";
    }
    return null;
  }
  const hosts = read("hosts"), devices = read("devices"), width = read("width"), reserve = read("reserve");
  const speed = read("rate"), utilization = read("utilization"), demand = read("demand"), gateway = read("gateway");
  if (hosts && reserve !== null && reserve >= hosts) errors.reserve = "Leave at least one host in service.";
  if (devices && width && width > devices) errors.width = "Each copy must fit on a single host.";
  if (!hosts || !devices || !width || reserve === null || errors.reserve || errors.width) return { errors };

  const serving = hosts - reserve;
  const replicas = serving * (devices / width);
  const layout = {
    replicas, total: hosts * devices, usable: replicas * width,
    reserved: reserve * devices, stranded: serving * (devices % width),
  };
  if (!speed || !utilization || errors.gateway) return { errors, layout };
  const model = replicas * speed;
  const limit = gateway && gateway < model ? gateway : model;
  const throughput = limit * utilization; // millionths times a whole percentage
  const users = demand ? throughput * 60n / (100n * demand) : null;
  return { errors, layout, result: { model, gateway, throughput, users } };
}

export default function Capacity() {
  const [values, setValues] = useState(empty);
  const [illustrative, setIllustrative] = useState(false);
  const { errors, layout, result } = estimate(values);
  const hasErrors = Object.keys(errors).length > 0;

  function field(key: Field, label: string, hint?: string) {
    const id = "capacity-" + key;
    return (
      <div className="min-w-0 space-y-1">
        <div className="flex min-h-6 items-center gap-1">
          <label className="font-medium" htmlFor={id}>{label}</label>
          {hint && <InfoHint label={label}>{hint}</InfoHint>}
        </div>
        <Input id={id} inputMode={isRate(key) ? "decimal" : "numeric"}
          value={values[key]} onChange={event => setValues({ ...values, [key]: event.target.value })}
          required={key !== "gateway"} autoComplete="off" aria-invalid={!!errors[key]}
          aria-describedby={errors[key] ? id + "-error" : undefined} className="h-10 tabular-nums aria-invalid:border-foreground" />
        {errors[key] && <p id={id + "-error"} className="text-xs font-medium">{errors[key]}</p>}
      </div>
    );
  }

  return (
    <div className="max-w-6xl space-y-6 text-sm text-foreground">
      <header className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="mb-1 text-[27px] font-semibold leading-9 tracking-[-.04em]">Capacity planner</h1>
          <p className="text-muted-foreground">Estimate how much traffic one model can serve on identical GPU hosts.</p>
        </div>
        <div className="flex flex-wrap gap-2">
          <Button variant="outline" onClick={() => { setIllustrative(true); setValues(example); }}>Load 800-GPU example</Button>
          <Button variant="ghost" onClick={() => { setIllustrative(false); setValues(empty); }}>Clear</Button>
        </div>
      </header>

      <div className="grid items-start gap-8 border-t pt-6 lg:grid-cols-[1.4fr_1fr]">
        <div className="min-w-0 space-y-6">
          <fieldset className="min-w-0">
            <legend className="mb-3 text-base font-semibold">Hardware</legend>
            <div className="grid gap-4 sm:grid-cols-2">
              {field("hosts", "Total hosts", "Include the hosts you plan to reserve for failures.")}
              {field("devices", "GPUs per host", "Count the GPUs assigned to this model on each host.")}
              {field("width", "GPUs per replica", "One replica is one complete model copy. All its GPUs must fit on the same host.")}
              {field("reserve", "Hosts held in reserve", "Allow for failed hosts or maintenance. Enter 0 to use all hosts.")}
            </div>
          </fieldset>
          <fieldset className="min-w-0">
            <legend className="mb-1 text-base font-semibold">Benchmark and traffic</legend>
            <p className="mb-3 text-muted-foreground">Measure successful requests at your latency target with the same model, runtime, GPU layout and prompt mix.</p>
            <div className="grid gap-4 sm:grid-cols-2">
              {field("rate", "Requests/s per replica", "Use sustained throughput for one complete replica. Include streaming, output lengths and cache behavior.")}
              {field("utilization", "Target utilization (%)", "Applied once to the lower measured limit. At 80%, 20% remains for bursts.")}
              {field("demand", "Peak requests/min per active user", "Divide peak requests per minute including retries by the number of active users in that minute.")}
              {field("gateway", "Gateway requests/s (optional)", "Measure the entire gateway fleet with authentication and policy checks. Leave blank for a model-only estimate.")}
            </div>
          </fieldset>
        </div>

        <section aria-labelledby="capacity-results" className="min-w-0 border-t pt-5 lg:border-l lg:border-t-0 lg:pl-7 lg:pt-0">
          <h2 id="capacity-results" className="text-base font-semibold">Peak estimate</h2>
          {illustrative && <p className="mt-2 font-medium">Hypothetical example. Replace all values with your own measurements.</p>}
          <div role="status" className="mt-4 space-y-4 [overflow-wrap:anywhere]">
            {layout && (
              <div>
                <p className="font-semibold tabular-nums">{format(layout.replicas)} model {layout.replicas === 1n ? "replica" : "replicas"}</p>
                <p className="mt-1 text-muted-foreground">
                  {format(layout.usable)} of {format(layout.total)} GPUs usable · {format(layout.reserved)} reserved · {format(layout.stranded)} stranded
                </p>
                {layout.stranded > 0n && <p className="text-muted-foreground">Leftover GPUs on each host cannot fit another copy.</p>}
              </div>
            )}
            {result && (
              <>
                <dl className="space-y-3 border-y py-4">
                  <div>
                    <dt className="text-muted-foreground">Requests per second</dt>
                    <dd className="break-all text-2xl font-semibold tabular-nums">{format(result.throughput, 8)}</dd>
                  </div>
                  {result.users !== null && <div>
                    <dt className="text-muted-foreground">Active users in the peak minute</dt>
                    <dd className="break-all text-2xl font-semibold tabular-nums">{format(result.users)}</dd>
                  </div>}
                </dl>
                <p>{!result.gateway ? "Model only. Gateway capacity is unknown."
                  : result.gateway < result.model ? "Gateway throughput limits this estimate."
                  : result.gateway === result.model ? "Model and gateway limits are equal."
                  : "Model throughput limits this estimate."}</p>
              </>
            )}
            {hasErrors ? <p>Check the inputs marked with errors.</p>
              : !layout ? <p>Enter the host layout and reserve to see how many model copies fit.</p>
              : !result ? <p>Enter measured replica throughput and target utilization to estimate requests per second.</p>
              : result.users === null ? <p>Enter peak requests per active user to estimate users.</p> : null}
          </div>
          <p className="mt-4 text-muted-foreground">Assumes balanced traffic. Verify latency and failure recovery under load. Active users can make several requests in a minute.</p>
        </section>
      </div>
    </div>
  );
}
