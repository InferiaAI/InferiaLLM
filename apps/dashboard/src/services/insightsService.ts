import api from "@/lib/api";

export type InsightsStatus = "all" | "success" | "error";
export type InsightsGranularity = "hour" | "day";
export type InsightsDeploymentType = "all" | "inference" | "embedding" | "image_generation" | "video_generation" | "audio_generation" | "rerank";

export interface InsightsQueryParams {
    start_time: string;
    end_time: string;
    deployment_id?: string;
    model?: string;
    ip_address?: string;
    status?: InsightsStatus;
    deployment_type?: InsightsDeploymentType;
}

export interface InsightsTotals {
    requests: number;
    successful_requests: number;
    failed_requests: number;
    server_errors?: number;
    rate_limited_requests?: number;
    streaming_requests?: number;
    success_rate: number;
    prompt_tokens: number;
    completion_tokens: number;
    total_tokens: number;
}

export interface InsightsLatency {
    avg: number;
    samples: number;
    p95?: number | null;
}

export interface InsightsThroughput {
    requests_per_minute: number;
    tokens_per_second: number;
    avg_tokens_per_second: number;
    /** Mean per-stream rate after the first token. */
    avg_decode_tokens_per_second?: number | null;
    decode_samples?: number;
    p95_tpot_ms?: number | null;
}

interface ServiceTargets {
    success_pct: number;
    first_token_ms: number;
    first_token_pct: number;
    on_time_streams: number;
}

export interface PerformanceQuery {
    minutes: 15 | 60 | 1440;
    model?: string;
}

export interface PerformanceReport {
    start_time: string;
    end_time: string;
    interval_seconds: number;
    models: string[];
    targets: ServiceTargets;
    /** Whole-window measurements, never averages of bucket percentiles. */
    p95_ttft_ms?: number | null;
    p95_tpot_ms?: number | null;
    p50_decode_tokens_per_second?: number | null;
    buckets: {
        bucket_start: string;
        requests: number;
        failed_requests: number;
        server_errors?: number;
        rate_limited_requests?: number;
        streaming_requests?: number;
        ttft_samples: number;
        decode_samples?: number;
        on_time_streams: number;
        p95_ttft_ms: number | null;
        p95_tpot_ms?: number | null;
        prompt_tokens: number;
        completion_tokens: number;
    }[];
}

export interface InsightsSummaryResponse {
    targets?: ServiceTargets;
    recent_latency_ms?: number[];
    totals: InsightsTotals;
    latency_ms: InsightsLatency;
    ttft_ms: InsightsLatency;
    throughput: InsightsThroughput;
}

export interface InsightsTimeseriesBucket {
    bucket_start: string;
    requests: number;
    failed_requests: number;
    success_rate: number;
    prompt_tokens: number;
    completion_tokens: number;
    total_tokens: number;
    avg_latency_ms: number;
    /** null when nothing streamed in this bucket. */
    avg_ttft_ms: number | null;
    avg_decode_tokens_per_second?: number | null;
}

export interface InsightsTimeseriesResponse {
    granularity: InsightsGranularity;
    buckets: InsightsTimeseriesBucket[];
}

export interface InferenceLogItem {
    id: string;
    deployment_id: string;
    user_id: string;
    model: string;
    ip_address: string | null;
    request_id: string | null;
    request_payload: Record<string, unknown> | null;
    latency_ms: number | null;
    ttft_ms: number | null;
    tokens_per_second: number | null;
    prompt_tokens: number;
    completion_tokens: number;
    total_tokens: number;
    status_code: number;
    error_message: string | null;
    is_streaming: boolean;
    applied_policies: string[] | null;
    created_at: string;
}

export interface InsightsLogsPagination {
    limit: number;
    offset: number;
    total: number;
}

export interface InsightsLogsResponse {
    items: InferenceLogItem[];
    pagination: InsightsLogsPagination;
}

export interface InsightsDeploymentFilterOption {
    id: string;
    model_name: string;
    model_type?: string;
}

export interface InsightsFiltersResponse {
    /** Absent on older gateways. Only explicit true permits client address analytics. */
    client_ip_logging?: boolean;
    deployments: InsightsDeploymentFilterOption[];
    models: string[];
    ip_addresses: string[];
    status_options: InsightsStatus[];
    deployment_types: InsightsDeploymentType[];
}

export interface InsightsTopIp {
    ip_address: string;
    requests: number;
    success_rate: number;
    total_tokens: number;
}

export interface InsightsTopIpsResponse {
    items: InsightsTopIp[];
}

export interface InsightsTopModel {
    model: string;
    requests: number;
    success_rate: number;
    total_tokens: number;
}

export interface InsightsTopModelsResponse {
    items: InsightsTopModel[];
}

export interface InsightsLogsQueryParams extends InsightsQueryParams {
    limit?: number;
    offset?: number;
    request_id?: string;
}

export interface InsightsTimeseriesQueryParams extends InsightsQueryParams {
    granularity: InsightsGranularity;
}

// One tab should fit even the smallest reporting pool. Avoid queuing stale
// filters when the operator changes the window, organization or page.
let pending = Promise.resolve();

function report<T>(name: string, params: InsightsQueryParams | PerformanceQuery, signal?: AbortSignal): Promise<T> {
    const request = pending.then(async () => {
        signal?.throwIfAborted();
        const { data } = await api.get<T>(`/management/insights/${name}`, {
            params, signal, timeout: 15_000,
        });
        return data;
    });
    // Keep a failure local to its chart. History can still succeed.
    pending = request.then(() => undefined, () => undefined);
    return request;
}

export const insightsService = {
    getPerformance(params: PerformanceQuery, signal?: AbortSignal) {
        return report<PerformanceReport>("performance", params, signal);
    },
    getSummary(params: InsightsQueryParams & { include_samples?: boolean }, signal?: AbortSignal) {
        return report<InsightsSummaryResponse>("summary", params, signal);
    },
    getTimeseries(params: InsightsTimeseriesQueryParams, signal?: AbortSignal) {
        return report<InsightsTimeseriesResponse>("timeseries", params, signal);
    },
    getLogs(params: InsightsLogsQueryParams, signal?: AbortSignal) {
        return report<InsightsLogsResponse>("logs", params, signal);
    },
    getFilters(params: Pick<InsightsQueryParams, "start_time" | "end_time" | "deployment_type">, signal?: AbortSignal) {
        return report<InsightsFiltersResponse>("filters", params, signal);
    },
    getTopIps(params: InsightsQueryParams, signal?: AbortSignal) {
        return report<InsightsTopIpsResponse>("top-ips", params, signal);
    },
    getTopModels(params: InsightsQueryParams, signal?: AbortSignal) {
        return report<InsightsTopModelsResponse>("top-models", params, signal);
    },
};
