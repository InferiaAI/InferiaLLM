import { useState } from "react";
import { Button } from "@/components/ui/button";
import { InfoHint } from "@/components/ui/info-hint";
import { Input } from "@/components/ui/input";
import { LoadReport } from "./LoadReport";
import { empty, estimate, example, format, isDecimal, projectSales, type Field } from "./capacityPlan";

function line(label: string, value: string) {
  return (
    <div className="flex flex-wrap justify-between gap-x-3">
      <dt className="text-muted-foreground">{label}</dt>
      <dd className="font-medium tabular-nums">{value}</dd>
    </div>
  );
}

export default function Capacity() {
  const [values, setValues] = useState(empty);
  const [illustrative, setIllustrative] = useState(false);
  const [reset, setReset] = useState(0);
  const { errors: planErrors, layout, result } = estimate(values);
  const { errors: priceErrors, daily } = projectSales(values, layout?.total, result?.throughput);
  const errors = { ...planErrors, ...priceErrors };
  const hasErrors = Object.keys(planErrors).length > 0;

  function startOver(sample: boolean) {
    setIllustrative(sample);
    setValues(sample ? example : empty);
    setReset(n => n + 1);
  }

  function field(key: Field, label: string, hint?: string) {
    const id = "capacity-" + key;
    return (
      <div className="min-w-0 space-y-1">
        <div className="flex min-h-6 items-center gap-1">
          <label className="font-medium" htmlFor={id}>{label}</label>
          {hint && <InfoHint label={label}>{hint}</InfoHint>}
        </div>
        <Input id={id} inputMode={isDecimal(key) ? "decimal" : "numeric"}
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
          <Button variant="outline" onClick={() => startOver(true)}>Load 800-GPU example</Button>
          <Button variant="ghost" onClick={() => startOver(false)}>Clear</Button>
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
            <LoadReport key={reset} apply={rate => setValues(current => ({ ...current, rate }))} />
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

      <details className="border-t">
        <summary className="cursor-pointer py-4 text-base font-semibold">Daily costs and revenue</summary>
        <div className="grid items-start gap-8 lg:grid-cols-[1.4fr_1fr]">
          <fieldset className="min-w-0">
            <legend className="mb-1 font-semibold">Chat pricing in USD</legend>
            <p className="mb-3 text-muted-foreground">Use the same request mix as your benchmark. Include idle and reserved GPUs in your costs. These estimates stay in this browser.</p>
            <div className="grid gap-4 sm:grid-cols-2">
              {field("gpuCost", "Cost per GPU-hour", "Include rent or depreciation, power, networking and any other costs spread across the fleet.")}
              {field("sales", "Average paid requests/s", "Average over the full day, including quiet hours. Only completed, billable requests count.")}
              {field("inputTokens", "Input tokens per request", "Use a whole number for a typical paid prompt, including any billable context.")}
              {field("outputTokens", "Output tokens per request", "Use a typical billed reply length.")}
              {field("inputPrice", "Price per 1M input tokens")}
              {field("outputPrice", "Price per 1M output tokens")}
            </div>
          </fieldset>
          <section aria-labelledby="daily-results" className="min-w-0 space-y-3 border-t pt-5 lg:border-l lg:border-t-0 lg:pl-7 lg:pt-0">
            <h2 id="daily-results" className="font-semibold">24-hour estimate</h2>
            {illustrative && <p>Hypothetical traffic, costs and prices.</p>}
            <div aria-live="polite" aria-atomic="true" className="space-y-3 [overflow-wrap:anywhere]">
              {daily ? (
                <>
                  <dl className="space-y-2">
                    {line("GPU-hours", daily.gpuHours)}
                    {line("Paid requests/s served", daily.sold)}
                    {line("Fleet cost", daily.cost)}
                    {line("Revenue", daily.revenue)}
                    {line("Revenue less cost", daily.balance)}
                  </dl>
                  <dl className="space-y-2 border-t pt-3">
                    {line("Cost per 1M total tokens", daily.costPerMillion ?? "No sales")}
                    {line("Break-even share of peak", daily.breakEven ?? "Out of reach")}
                  </dl>
                  {daily.capped && <p className="font-medium">Demand exceeds the peak estimate. Revenue is capped at the planned rate.</p>}
                  {!result?.gateway && <p>Gateway capacity is unknown. It may limit sales.</p>}
                  {!daily.breakEven && <p className="font-medium">Even at peak all day, these prices cannot cover the fleet cost.</p>}
                  <p className="text-muted-foreground">Total tokens include input and output. Break-even is the average share of planned requests/s needed to cover the costs you entered.</p>
                </>
              ) : <p>{!result ? "Complete the peak estimate above first."
                : Object.keys(priceErrors).length ? "Check the pricing inputs marked with errors."
                : "Enter all six values to estimate daily revenue and break-even traffic."}</p>}
            </div>
          </section>
        </div>
      </details>
    </div>
  );
}
