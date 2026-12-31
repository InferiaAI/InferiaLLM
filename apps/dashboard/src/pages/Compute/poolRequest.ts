import type { ComputeProvider } from "@/hooks/useComputeProviders";

export type ComputeResource = {
    provider_resource_id: string;
    gpu_type?: string | null;
    gpu_count?: number;
    gpu_memory_gb?: number | null;
    gpu_vendor?: string;
    ram_gb?: number;
    vcpu?: number;
    region?: string;
    pricing_model?: string;
    price_per_hour?: number | null;
    online_nodes?: number;
    metadata?: { online_nodes?: number; market_address?: string };
};

interface PoolSelection {
    provider: ComputeProvider;
    name: string;
    orgId: string;
    resource: ComputeResource | null;
    region: string;
    gpuCount: number;
    credential?: string;
    maxNodes?: number;
}

// The control plane stores this optional cap as a PostgreSQL integer.
export function validNodeLimit(value?: number): boolean {
    return value === undefined || (Number.isInteger(value) && value >= 1 && value <= 2_147_483_647);
}

export function poolRequest(selection: PoolSelection) {
    const { provider, resource, credential, gpuCount } = selection;
    const name = selection.name.trim();
    const { maxNodes } = selection;
    if (!validNodeLimit(maxNodes)) {
        throw new Error("Max nodes must be a whole number from 1 to 2,147,483,647");
    }
    const region = selection.region.trim() || resource?.region?.trim();
    const pool = {
        ...(region && { region_constraint: [region] }),
        ...(maxNodes !== undefined && { max_nodes: maxNodes }),
        pool_name: name,
        owner_type: "organization",
        owner_id: selection.orgId,
        provider: provider.id === "worker" ? "on_prem" : provider.id,
        is_dedicated: false,
        scheduling_policy_json: JSON.stringify({ strategy: "best_fit" }),
    };

    if (provider.pool_mode === "worker" || (provider.pool_mode === "cluster" && provider.credential_mode === "none")) {
        if (!Number.isInteger(gpuCount) || gpuCount < 1 || gpuCount > 256) {
            throw new Error("Choose between 1 and 256 GPUs per model copy");
        }
        return {
            ...pool,
            gpu_count: gpuCount,
            allowed_gpu_types: ["any"],
            max_cost_per_hour: 0,
            provider_pool_id: `worker:${name}`,
            metadata: { agent_kind: "worker" },
        };
    }
    if (!resource) throw new Error("Select a compute resource");

    const resourceId = resource.provider_resource_id.trim();
    const gpuType = resource.gpu_type?.trim();
    if ((provider.pool_mode === "cluster" || provider.pool_mode === "aws") && !region) {
        throw new Error("Select a region");
    }
    if (!Number.isSafeInteger(gpuCount) || gpuCount < 1) throw new Error("Specify a positive GPU count");
    if (provider.credential_mode === "operator" && !gpuType) throw new Error("Specify a GPU type");

    const aws = provider.pool_mode === "aws";
    return {
        ...pool,
        allowed_gpu_types: [aws ? resourceId : gpuType || "any"],
        max_cost_per_hour: resource.price_per_hour ?? 0,
        provider_pool_id: aws ? `aws/${resourceId}` : resource.metadata?.market_address || resourceId,
        gpu_count: gpuCount,
        ...(provider.credential_mode === "managed" && credential && { provider_credential_name: credential }),
    };
}

export type SortByValue = "price_asc" | "price_desc" | "memory" | "availability";

export function getOnlineNodeCount(resource: ComputeResource) {
    return resource.online_nodes ?? resource.metadata?.online_nodes ?? 0;
}

/** Order by availability first. Unknown prices sort last in either direction. */
export function sortResourcesByAvailability<T extends ComputeResource>(resources: T[], sortBy: SortByValue): T[] {
    return [...resources].sort((a, b) => {
        const available = Number(getOnlineNodeCount(b) > 0) - Number(getOnlineNodeCount(a) > 0);
        if (available) return available;
        if (sortBy === "memory") return (b.gpu_memory_gb ?? 0) - (a.gpu_memory_gb ?? 0);
        if (a.price_per_hour == null) return b.price_per_hour == null ? 0 : 1;
        if (b.price_per_hour == null) return -1;
        return (a.price_per_hour - b.price_per_hour) * (sortBy === "price_desc" ? -1 : 1);
    });
}
