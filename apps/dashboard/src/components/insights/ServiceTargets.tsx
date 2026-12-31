import type { InsightsSummaryResponse } from "@/services/insightsService";

function Objective({ name, goal, good, count }: { name: string; goal: number; good: number; count: number }) {
    const met = good * 100 >= goal * count;
    const percentage = count ? (good / count).toLocaleString(undefined, {
        style: "percent", maximumFractionDigits: 3,
    }) : null;
    return (
        <div className="flex flex-wrap justify-between gap-2 py-3">
            <dt>{name} <span className="text-muted-foreground">· Target {goal}%</span></dt>
            <dd className="tabular-nums">
                {count
                    ? <>{good.toLocaleString()} of {count.toLocaleString()} ({percentage}) <strong className="ml-2 font-semibold">{met ? "Met" : "Below target"}</strong></>
                    : "No measurements"}
            </dd>
        </div>
    );
}

export function ServiceTargets({ summary, streams }: { summary: InsightsSummaryResponse; streams: boolean }) {
    const { totals, ttft_ms, targets } = summary;
    if (!targets) return null;
    return (
        <section className="border bg-card px-4 py-4 text-sm" aria-labelledby="service-targets">
            <h2 id="service-targets" className="font-semibold">Service targets</h2>
            <dl className="divide-y">
                <Objective name="Successful requests" goal={targets.success_pct}
                    good={totals.successful_requests} count={totals.requests} />
                {streams && <Objective name={`First token within ${targets.first_token_ms / 1000} s`}
                    goal={targets.first_token_pct} good={targets.on_time_streams} count={ttft_ms?.samples ?? 0} />}
            </dl>
            <details className="text-xs leading-5 text-muted-foreground">
                <summary className="cursor-pointer">How to use these targets</summary>
                <p className="mt-2">These site objectives (SLOs) cover the selected period and deployments. Success counts logged responses below HTTP 400. Only streams with a recorded first token count toward the time target.</p>
                <p>If a target is missed, check waiting requests and available GPUs. Review the recipe’s scaling limits before adding capacity. Changing a reporting target does not change capacity.</p>
                <p>For a customer agreement (SLA), also measure timeouts, rejected requests and interrupted streams at the client. Keep the agreed exclusions and remedies with the contract.</p>
            </details>
        </section>
    );
}
