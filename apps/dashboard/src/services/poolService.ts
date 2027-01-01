import { computeApi } from "@/lib/api";

export interface PoolView {
  pool_id: string;
  pool_name: string;
  provider: string;
  provider_name?: string;
  provider_enabled?: boolean;
  uses_worker_registration?: boolean;
  worker_count?: number | null;
  connected_workers?: number | null;
  deployment_count?: number | null;
  is_active: boolean;
  owner_type: string;
  owner_id: string;
  allowed_gpu_types: string[];
  gpu_specs?: { gpu_type: string; vram: number }[];
  max_cost_per_hour: number;
  is_dedicated: boolean;
  scheduling_policy_json: string;
  provider_pool_id: string;
  provider_credential_name: string;
  cluster_id: string;
  pool_type: string;
  gpu_count: number;
  region_constraint?: string[] | null;
  max_nodes?: number | null;
  lifecycle_state: string;
  created_at: string;
  updated_at: string;
}

export async function getPool(poolId: string): Promise<PoolView> {
  const res = await computeApi.get<PoolView>(`/deployment/pool/${poolId}`);
  return res.data;
}

export interface PoolPage {
  pools: PoolView[];
  total: number;
}

/** Search and page on the server so a match can be outside the first batch. */
export async function listPoolsPage(
  orgId: string,
  params: { limit: number; offset: number; q: string },
  signal?: AbortSignal,
): Promise<PoolPage> {
  const { data } = await computeApi.get<PoolPage>(
    `/deployment/listPools/${encodeURIComponent(orgId)}`,
    { params, signal },
  );
  if (!Array.isArray(data?.pools) || !Number.isSafeInteger(data.total) || data.total < 0) {
    throw new Error("Invalid pool page");
  }
  return data;
}

/**
 * Delete (destroy) a pool and every node in it.
 *
 * Route: DELETE /api/v1/deployment/pool/{pool_id}
 */
export async function deletePool(poolId: string): Promise<void> {
  await computeApi.delete(`/deployment/pool/${poolId}`);
}
