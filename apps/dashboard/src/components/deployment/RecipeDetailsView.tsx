import type { Recipe } from "./RecipeDetails";

const labels: Record<string, string> = {
  gpu_memory_utilization: "GPU memory target",
  max_model_len: "Context length (tokens)",
  max_num_seqs: "Concurrent sequences",
  max_num_batched_tokens: "Tokens per batch",
  dtype: "Precision",
  kv_cache_dtype: "KV cache precision",
  enable_prefix_caching: "Prefix caching",
  enforce_eager: "Eager execution",
  autoscale_p95_seconds: "P95 latency target (seconds)",
  autoscale_max_replicas: "Maximum replicas",
  autoscale_in_flight_per_replica: "Active requests per replica",
  autoscale_min_samples: "Minimum samples for scaling",
};

function humanize(value: string) {
  return value.replaceAll("_", " ").replace(/^./, letter => letter.toUpperCase());
}

export function RecipeDetails({ recipe }: { recipe: Recipe }) {
  const auto = Object.keys(recipe.settings).some(key => key.startsWith("autoscale_"));
  const fields = [
    ["Model", recipe.model],
    ["Revision", recipe.revision],
    ["Task", recipe.model_type === "inference" ? "Chat" :
      recipe.model_type === "rerank" ? "Document reranking" : humanize(recipe.model_type)],
    ...(recipe.engine ? [["Runtime", recipe.engine]] : []),
    ...(recipe.source === "endpoint"
      ? [["Capacity", "Existing service"]]
      : [["Replicas", String(recipe.replicas)], ["GPUs per replica", String(recipe.gpu_per_replica)]]),
    ...Object.entries(recipe.settings).map(([key, value]) => [
      labels[key] ?? humanize(key),
      typeof value === "boolean" ? (value ? "On" : "Off")
        : key === "gpu_memory_utilization" && typeof value === "number"
          ? value.toLocaleString(undefined, { style: "percent", maximumFractionDigits: 2 }) : String(value),
    ]),
    ["Scaling", recipe.source === "endpoint" ? "Managed by the connected service"
      : auto ? "Automatic within cluster limits" : "Fixed at launch"],
    ["Measurements", recipe.evidence || "No measurements supplied."],
  ];
  return (
    <section className="border bg-card px-5 py-4">
      <h2 className="mb-3 font-semibold">Details</h2>
      <dl className="space-y-2.5">
        {fields.map(([label, value]) => (
          <div key={label} className="grid gap-1 sm:grid-cols-[2fr_3fr] sm:gap-4">
            <dt className="text-muted-foreground">{label}</dt>
            <dd className="min-w-0 font-medium [overflow-wrap:anywhere]">{value}</dd>
          </div>
        ))}
      </dl>
      {auto && <p className="mt-3 border-t pt-3 text-xs leading-5 text-muted-foreground">
        The cluster can add copies as requests queue or responses slow down. Each copy needs the GPU count above on a suitable server. The cluster must have free capacity.
      </p>}
    </section>
  );
}
