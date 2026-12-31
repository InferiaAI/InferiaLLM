import { useQuery } from "@tanstack/react-query";
import { computeApi } from "@/lib/api";
import type { ProvidersConfig } from "@/services/configService";

export interface ComputeProvider {
    id: string;
    display_name: string;
    description: string;
    adapter_type: "cloud" | "on_prem" | "depin";
    pool_mode: "worker" | "direct" | "cluster" | "aws";
    credential_mode: "managed" | "operator" | "none";
    capabilities: {
        features?: { existing_endpoint?: boolean };
        is_ephemeral?: boolean;
        pricing_model?: string;
        supports_log_streaming?: boolean;
        supports_multi_gpu?: boolean;
    };
}

type Catalog = Record<string, Omit<ComputeProvider, "id">>;

// Never synthesize providers on a failed lookup. A stale deployment must
// also avoid rendering a pool form it does not know how to submit.
export function useComputeProviders(enabled = true) {
    return useQuery({
        queryKey: ["registeredProviders"],
        queryFn: async () => {
            const { data } = await computeApi.get<{ providers: Catalog }>("/inventory/providers");
            if (!data?.providers || typeof data.providers !== "object" || Array.isArray(data.providers)) {
                throw new Error("Invalid compute provider catalog");
            }
            return Object.entries(data.providers)
                .filter(([id, p]) =>
                    id !== "on_prem" && /^[a-z][a-z0-9_-]{0,62}$/.test(id) &&
                    typeof p?.display_name === "string" && p.display_name.trim() &&
                    typeof p.description === "string" &&
                    !!p.capabilities && typeof p.capabilities === "object" && !Array.isArray(p.capabilities) &&
                    ["cloud", "on_prem", "depin"].includes(p.adapter_type) &&
                    ["worker", "direct", "cluster", "aws"].includes(p.pool_mode) &&
                    ["managed", "operator", "none"].includes(p.credential_mode) &&
                    (p.pool_mode !== "aws" || id === "aws")
                )
                .map(([id, p]) => ({ ...p, id }));
        },
        enabled,
        staleTime: 0,
        retry: false,
    });
}

// The only pool mode with a dashboard-managed account is the EC2 reconciler.
// Never offer a secret editor based on a plugin's name alone.
export function hasCredentialEditor(provider: ComputeProvider): boolean {
    return provider.pool_mode === "aws" && provider.credential_mode === "managed";
}

export function isConfigured(provider: ComputeProvider, config?: ProvidersConfig | null): boolean {
    if (provider.credential_mode !== "managed") return true;
    const account = config?.cloud?.aws;
    return hasCredentialEditor(provider) && !!(account?.access_key_id && account.secret_access_key);
}

/** The worker adapter is stored as on_prem on existing pools. */
export function providerForPool(catalog: ComputeProvider[] | undefined, id?: string) {
    return catalog?.find(p => p.id === (id === "on_prem" ? "worker" : id));
}

/** Host registration is the provisioning path for existing clusters. */
export function usesWorkerRegistration(provider?: ComputeProvider) {
    return provider?.pool_mode === "worker" || provider?.pool_mode === "cluster";
}
