import api, { computeApi } from "@/lib/api";
import { encodePathName } from "@/lib/pathName";

export interface AWSConfig {
    access_key_id?: string;
    secret_access_key?: string;
    region?: string;
    // Account-wide provisioning defaults (formerly per-pool metadata).
    // Pulumi reads these when creating EC2 clusters. All optional —
    // leaving them blank lets Pulumi pick sane defaults.
    subnet_id?: string;
    security_group_ids?: string[];
    ami_id?: string;
    iam_instance_profile?: string;
    root_volume_gb?: number;
    worker_image_tag?: string;
}

export interface CloudConfig {
    aws: AWSConfig;
}

export interface HuggingFaceConfig {
    token?: string;
    tokens?: { name: string; token: string; is_active?: boolean }[];
}

export interface ProvidersConfig {
    cloud: CloudConfig;
    huggingface: HuggingFaceConfig;
}

export interface ProviderConfigResponse {
    providers: ProvidersConfig;
    hf_token_from_env: boolean;
}

// Initial state helper
export const initialProviderConfig: ProvidersConfig = {
    cloud: { aws: {} },
    huggingface: { token: "", tokens: [] }
};

export interface ProviderCredentialResponse {
    provider: string;
    name: string;
    credential_type: string;
    is_active: boolean;
    created_at?: string;
}

export interface ProviderCredentialListResponse {
    credentials: ProviderCredentialResponse[];
}

export interface HfTokenResponse {
    name: string;
    is_active: boolean;
    created_at?: string;
}

export interface AwsRegionsResponse { regions: string[]; fallback: boolean; }
export interface AwsInstanceType {
    instance_type: string; vcpus: number; memory_gb: number;
    gpu_count: number; gpu_model: string | null; is_gpu: boolean;
    gpu_ram_gb: number; price_per_hour: number | null;
}
export interface AwsInstanceTypesResponse { instance_types: AwsInstanceType[]; fallback: boolean; }

export const ConfigService = {
    async getProviderConfig(): Promise<ProvidersConfig> {
        const { data } = await api.get<ProviderConfigResponse>('/management/config/providers');
        return data.providers;
    },

    async getProviderConfigFull(): Promise<ProviderConfigResponse> {
        const { data } = await api.get<ProviderConfigResponse>('/management/config/providers');
        return data;
    },

    async updateProviderConfig(config: {
        cloud?: Partial<CloudConfig>;
        huggingface?: HuggingFaceConfig;
    }): Promise<void> {
        // Wrap in parent object to match backend expectation
        await api.post('/management/config/providers', { providers: config });
    },

    async listProviderCredentials(provider: string): Promise<ProviderCredentialResponse[]> {
        const { data } = await api.get<ProviderCredentialListResponse>(`/management/config/providers/${provider}/credentials`);
        return data.credentials;
    },

    async addProviderCredential(
        provider: string,
        name: string,
        credentialType: string,
        value: string
    ): Promise<{ provider: string; name: string }> {
        const { data } = await api.post(`/management/config/providers/${provider}/credentials`, {
            name,
            credential_type: credentialType,
            value
        });
        return data;
    },

    async updateProviderCredential(
        provider: string,
        name: string,
        updates: { credential_type?: string; value?: string; is_active?: boolean }
    ): Promise<void> {
        await api.put(`/management/config/providers/${provider}/credentials/${encodePathName(name)}`, updates);
    },

    async deleteProviderCredential(provider: string, name: string): Promise<void> {
        await api.delete(`/management/config/providers/${provider}/credentials/${encodePathName(name)}`);
    },

    async listHfTokens(): Promise<HfTokenResponse[]> {
        const credentials = await this.listProviderCredentials('huggingface');
        return credentials
            .filter(c => c.credential_type === 'token')
            .map(c => ({
                name: c.name,
                is_active: c.is_active,
                created_at: c.created_at,
            }));
    },

    async addHfToken(name: string, token: string): Promise<{ name: string }> {
        return this.addProviderCredential('huggingface', name, 'token', token);
    },

    async deleteHfToken(name: string): Promise<void> {
        return this.deleteProviderCredential('huggingface', name);
    },

    // Engine-cache AMI admin endpoints (gateway proxy → /api/v1/admin/aws/engine-ami)
    async listEngineAmis(region: string): Promise<{ ami_id: string; vllm_tag?: string; region: string; created: string }[]> {
        const { data } = await computeApi.get<{ amis: { ami_id: string; vllm_tag?: string; region: string; created: string }[] }>('/admin/aws/engine-ami', { params: { region } });
        return data.amis;
    },

    async startEngineBake(body: { region: string; vllm_tag?: string }): Promise<{ bake_id: string; status: string }> {
        const { data } = await computeApi.post<{ bake_id: string; status: string }>('/admin/aws/engine-ami/bake', body);
        return data;
    },

    async pollBakeStatus(bakeId: string): Promise<{ status: string; phase?: string; message?: string; ami_id?: string; region: string; log?: string[]; started_at?: string }> {
        const { data } = await computeApi.get(`/admin/aws/engine-ami/bake/${bakeId}`);
        return data;
    },

    async listAwsRegions(): Promise<AwsRegionsResponse> {
        const { data } = await computeApi.get<AwsRegionsResponse>('/admin/aws/regions');
        return data;
    },
    async listAwsInstanceTypes(region: string): Promise<AwsInstanceTypesResponse> {
        const { data } = await computeApi.get<AwsInstanceTypesResponse>('/admin/aws/instance-types', { params: { region } });
        return data;
    },

    async listHfTokenNames(): Promise<string[]> {
        const { data } = await api.get<{ names: string[] }>('/management/config/providers/huggingface/token-names');
        return data.names;
    },
};
