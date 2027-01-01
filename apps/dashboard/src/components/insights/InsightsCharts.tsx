import { Bar, BarChart, CartesianGrid, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import type { InsightsTopIp, InsightsTopModel } from "@/services/insightsService";
import { share } from "./measurements";

const count = new Intl.NumberFormat("en-US");
const compact = new Intl.NumberFormat("en-US", { notation: "compact", maximumFractionDigits: 1 });

type Interval = {
  label: string;
  successful_requests: number;
  failed_requests: number;
  prompt_tokens: number;
  completion_tokens: number;
  total_tokens: number;
};

const series = {
  requests: [["successful_requests", "Successful"], ["failed_requests", "Failed"]],
  tokens: [["prompt_tokens", "Input"], ["completion_tokens", "Output"]],
  embeddings: [["total_tokens", "Processed"]],
} as const;

export function IntervalChart({ data, metric }: { data: Interval[]; metric: keyof typeof series }) {
  return (
    <>
      <ul className="mb-3 flex gap-4 text-xs text-muted-foreground">
        {series[metric].map(([field, name], i) => (
          <li key={field} className="flex items-center gap-2">
            <span className={i ? "size-2.5 bg-muted-foreground" : "size-2.5 bg-foreground"} />{name}
          </li>
        ))}
      </ul>
      <ResponsiveContainer width="100%" height={200}>
        <BarChart data={data}>
          <CartesianGrid strokeDasharray="3 3" opacity={0.25} vertical={false} />
          <XAxis dataKey="label" tick={{ fontSize: 11 }} minTickGap={18} />
          <YAxis tick={{ fontSize: 11 }} tickFormatter={v => compact.format(v)} allowDecimals={false} width={48} />
          <Tooltip contentStyle={{ background: "hsl(var(--card))" }} cursor={{ fill: "hsl(var(--muted))" }}
            formatter={value => count.format(Number(value))} />
          {series[metric].map(([field, name], i) => (
            <Bar key={field} name={name} dataKey={field} stackId="total" maxBarSize={36} isAnimationActive={false}
              fill={i ? "hsl(var(--muted-foreground))" : "hsl(var(--foreground))"} />
          ))}
        </BarChart>
      </ResponsiveContainer>
    </>
  );
}

// The gateway returns a limited ranking. Every share uses the full request
// count for the filters, even when some models fall outside the ranking.
export function TrafficRanking({ items, total, label }: {
  items: Array<InsightsTopIp | InsightsTopModel>;
  total: number;
  label: "Model" | "Address";
}) {
  if (!items.length) return <p className="text-sm text-muted-foreground">No entries for these filters.</p>;
  return (
    <div className="overflow-x-auto">
      <table className="w-full text-right text-xs tabular-nums">
        <thead className="text-muted-foreground">
          <tr>
            <th className="py-2 text-left font-medium">{label}</th>
            <th className="pl-4 font-medium">Requests</th>
            <th className="pl-4 font-medium">Share</th>
            <th className="pl-4 font-medium">Tokens</th>
          </tr>
        </thead>
        <tbody>
          {items.map(item => {
            const name = "model" in item ? item.model : item.ip_address;
            return (
              <tr key={name} className="border-t">
                <th className="min-w-20 break-all py-3 text-left font-medium">{name}</th>
                <td className="pl-4">{count.format(item.requests)}</td>
                <td className="pl-4">{share(item.requests, total)}</td>
                <td className="pl-4">{count.format(item.total_tokens)}</td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}
