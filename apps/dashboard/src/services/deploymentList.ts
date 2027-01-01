import { computeApi } from "@/lib/api";

export interface Deployment {
  deployment_id: string;
  model_name?: string;
  inference_model?: string;
  engine?: string;
  created_at?: string | null;
  state?: string;
  replicas?: number;
  auto_replica_enabled?: boolean;
  error_message?: string | null;
  pool_id?: string;
  is_external?: boolean;
  endpoint?: string;
}

interface DeploymentResponse {
  deployments: Deployment[];
  total?: number;
}

export function isExternal(d: Deployment) {
  // Older gateways omit the flag and return an empty pool ID for direct connections.
  return !d.pool_id && (d.is_external ?? (d.pool_id === "" && !!d.endpoint));
}

export function deploymentName(d: Deployment) {
  return d.model_name || `Deployment ${d.deployment_id.slice(0, 8)}`;
}

// The deployment record stores the configured count, not the live count
// maintained by the cluster autoscaler.
export function deploymentCapacity(d: Deployment) {
  if (isExternal(d)) return "External endpoint";
  if (d.auto_replica_enabled) return "Autoscaled";
  if (d.replicas == null) return "—";
  return d.replicas + (d.replicas === 1 ? " replica" : " replicas");
}

export function deploymentStatus(d: Deployment) {
  const state = d.state?.toUpperCase() || "UNKNOWN";
  if (isExternal(d)) {
    if (state === "READY" || state === "RUNNING") return "Enabled";
    if (state === "STOPPED" || state === "TERMINATED") return "Disabled";
  }
  return state.charAt(0) + state.slice(1).toLowerCase().replaceAll("_", " ");
}

export async function listDeploymentPage(
  params: { org_id: string; limit: number; offset: number; external_only?: boolean },
  signal?: AbortSignal,
) {
  const { data } = await computeApi.get<DeploymentResponse>("/deployment/deployments", {
    params, signal,
  });
  if (!Array.isArray(data?.deployments) || data.deployments.some(d => !d?.deployment_id)) {
    throw new Error("Invalid deployment list");
  }
  return data;
}
