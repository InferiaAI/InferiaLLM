import { ServiceTargets } from "@/components/insights/ServiceTargets";
import { useAuth } from "@/context/AuthContext";
import { Select } from "@/components/ui/select";
import { InfoHint } from "@/components/ui/info-hint";
import { type ComponentType, type ReactNode, useCallback, useEffect, useMemo, useReducer } from "react";
import { useQuery } from "@tanstack/react-query";
import {
    Activity,
    Download,
    Gauge,
    Layers3,
    RotateCcw,
    TrendingUp,
    TriangleAlert,
    MessageSquare,
    VectorSquare,
} from "lucide-react";
import { useDebouncedValue } from "@/hooks/useDebouncedValue";
import { Suspense, lazy } from "react";
import { ResponsiveContainer, BarChart, Bar, XAxis, YAxis, CartesianGrid, Tooltip } from "recharts";

const RequestVolumeChart = lazy(() => import("@/components/insights/InsightsCharts").then(m => ({ default: m.RequestVolumeChart })));
const TokenUsageChart = lazy(() => import("@/components/insights/InsightsCharts").then(m => ({ default: m.TokenUsageChart })));
const ModelDistributionChart = lazy(() => import("@/components/insights/InsightsCharts").then(m => ({ default: m.ModelDistributionChart })));
const TrafficByIpChart = lazy(() => import("@/components/insights/InsightsCharts").then(m => ({ default: m.TrafficByIpChart })));

import { Pagination } from "@/components/ui/Pagination";
import { Skeleton } from "@/components/ui/Skeleton";
import { EmptyState } from "@/components/ui/empty-state";
import { cn } from "@/lib/utils";
import {
    type InferenceLogItem,
    type InsightsGranularity,
    type InsightsTimeseriesBucket,
    type InsightsQueryParams,
    type InsightsStatus,
    type InsightsDeploymentType,
    insightsService,
} from "@/services/insightsService";
import { useSearchParams } from "react-router-dom";

type TimePreset = "30m" | "1h" | "5h" | "24h" | "7d" | "30d" | "custom";

const QUERY_STALE_TIME = 30 * 1000;
const IP_DEBOUNCE_DELAY = 300;
const DEFAULT_PAGE_SIZE = 20;
const PAGE_SIZE_OPTIONS = [20, 50, 100];

function toLocalDateTimeInputValue(date: Date): string {
    const local = new Date(date.getTime() - date.getTimezoneOffset() * 60000);
    return local.toISOString().slice(0, 16);
}

function parseLocalDateTimeInputValue(value: string): Date | null {
    const parsed = new Date(value);
    return Number.isNaN(parsed.getTime()) ? null : parsed;
}

function formatNumber(value: number, maxFractionDigits = 2): string {
    return new Intl.NumberFormat(undefined, { maximumFractionDigits: maxFractionDigits }).format(value);
}

function measure(value: number | null | undefined, unit: string): string {
    return value == null ? "—" : `${formatNumber(value)} ${unit}`;
}

// Mirror the gateway's per-stream calculation. The stored tokens_per_second
// includes the initial wait and measures the whole request.
function outputSpeed(log: InferenceLogItem): number | null {
    const { ttft_ms, latency_ms, completion_tokens } = log;
    if (!log.is_streaming || log.status_code >= 400 || ttft_ms == null || ttft_ms < 0 ||
        latency_ms == null || latency_ms <= ttft_ms || completion_tokens <= 1) return null;
    return (completion_tokens - 1) * 1000 / (latency_ms - ttft_ms);
}

function csvCell(value: string | number): string {
    if (typeof value === "number") return String(value);
    const text = /^\s*[=+@-]/.test(value) ? "'" + value : value;
    return /[",\r\n]/.test(text) ? `"${text.replaceAll('"', '""')}"` : text;
}

function formatBucketLabel(value: string, granularity: InsightsGranularity): string {
    const date = new Date(value);
    if (Number.isNaN(date.getTime())) return value;
    if (granularity === "hour") {
        return date.toLocaleString(undefined, { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" });
    }
    return date.toLocaleDateString(undefined, { month: "short", day: "numeric", timeZone: "UTC" });
}

type State = {
    deploymentType: InsightsDeploymentType;
    timePreset: TimePreset;
    customStart: string;
    customEnd: string;
    deploymentId: string;
    ipAddress: string;
    requestId: string;
    status: InsightsStatus;
    page: number;
    pageSize: number;
};

type Action =
    | { type: 'SET_FIELD'; field: keyof State; value: State[keyof State] }
    | { type: 'SET_DEPLOYMENT_TYPE'; payload: InsightsDeploymentType }
    | { type: 'CLEAR_FILTERS' };

const createInitialState = (defaultStart: Date, now: Date): State => ({
    deploymentType: "inference",
    timePreset: "7d",
    customStart: toLocalDateTimeInputValue(defaultStart),
    customEnd: toLocalDateTimeInputValue(now),
    deploymentId: "",
    ipAddress: "",
    requestId: "",
    status: "all",
    page: 1,
    pageSize: DEFAULT_PAGE_SIZE,
});

function getPositiveParam(value: string | null, fallback: number) {
    const parsed = Number(value);
    return Number.isFinite(parsed) && parsed > 0 ? Math.floor(parsed) : fallback;
}

function createInitialStateFromParams(searchParams: URLSearchParams, defaultStart: Date, now: Date): State {
    const baseState = createInitialState(defaultStart, now);
    const deploymentType = searchParams.get("deploymentType");
    const timePreset = searchParams.get("timePreset");
    const status = searchParams.get("status");

    const page = getPositiveParam(searchParams.get("page"), 1);
    const parsedPageSize = getPositiveParam(searchParams.get("pageSize"), DEFAULT_PAGE_SIZE);

    return {
        ...baseState,
        deploymentType: deploymentType === "embedding" || deploymentType === "all" ? deploymentType : baseState.deploymentType,
        timePreset:
            timePreset === "30m" || timePreset === "1h" || timePreset === "5h" || timePreset === "24h" || timePreset === "7d" || timePreset === "30d" || timePreset === "custom"
                ? timePreset
                : baseState.timePreset,
        customStart: searchParams.get("customStart") || baseState.customStart,
        customEnd: searchParams.get("customEnd") || baseState.customEnd,
        deploymentId: searchParams.get("deploymentId") || "",
        requestId: searchParams.get("requestId") || "",
        status: status ? (status as InsightsStatus) : baseState.status,
        page,
        pageSize: PAGE_SIZE_OPTIONS.includes(parsedPageSize) ? parsedPageSize : DEFAULT_PAGE_SIZE,
    };
}

function reducer(state: State, action: Action): State {
    switch (action.type) {
        case 'SET_FIELD':
            return { ...state, [action.field]: action.value };
        case 'SET_DEPLOYMENT_TYPE':
            return { ...state, deploymentType: action.payload, deploymentId: "", page: 1 };
        case 'CLEAR_FILTERS':
            return { ...state, deploymentId: "", ipAddress: "", requestId: "", status: "all", page: 1 };
        default:
            return state;
    }
}

export default function Insights() {
    const { user } = useAuth();
    if (!user) return null;
    const scope = JSON.stringify([user.org_id, user.user_id]);
    return <Usage key={scope} scope={scope} />;
}

function Usage({ scope }: { scope: string }) {
    const [searchParams, setSearchParams] = useSearchParams();
    const now = new Date();
    const defaultStart = new Date(now.getTime() - 7 * 24 * 60 * 60 * 1000);

    const [state, dispatch] = useReducer(
        reducer,
        null,
        () => createInitialStateFromParams(searchParams, defaultStart, now)
    );
    const {
        deploymentType, timePreset, customStart, customEnd,
        deploymentId, ipAddress, requestId, status, page, pageSize
    } = state;

    useEffect(() => {
        const next = new URLSearchParams(searchParams);

        const setOrDelete = (key: string, value: string | null) => {
            if (!value) {
                next.delete(key);
                return;
            }
            next.set(key, value);
        };

        setOrDelete("deploymentType", deploymentType === "inference" ? null : deploymentType);
        setOrDelete("timePreset", timePreset === "7d" ? null : timePreset);
        setOrDelete("customStart", timePreset === "custom" ? customStart : null);
        setOrDelete("customEnd", timePreset === "custom" ? customEnd : null);
        setOrDelete("deploymentId", deploymentId || null);
        // IP searches stay local to this page. Strip old links without replaying them.
        next.delete("ipAddress");
        next.delete("ip_address");
        setOrDelete("requestId", requestId.trim() || null);
        setOrDelete("status", status === "all" ? null : status);
        setOrDelete("page", page > 1 ? String(page) : null);
        setOrDelete("pageSize", pageSize !== DEFAULT_PAGE_SIZE ? String(pageSize) : null);

        if (next.toString() !== searchParams.toString()) {
            setSearchParams(next, { replace: true });
        }
    }, [deploymentType, timePreset, customStart, customEnd, deploymentId, requestId, status, page, pageSize, searchParams, setSearchParams]);

    const debouncedIpAddress = useDebouncedValue(ipAddress.trim(), IP_DEBOUNCE_DELAY);
    const debouncedRequestId = useDebouncedValue(requestId.trim(), IP_DEBOUNCE_DELAY);

    const range = useMemo(() => {
        const end = new Date();
        if (timePreset === "30m") {
            return { start: new Date(end.getTime() - 30 * 60 * 1000), end };
        }
        if (timePreset === "1h") {
            return { start: new Date(end.getTime() - 60 * 60 * 1000), end };
        }
        if (timePreset === "5h") {
            return { start: new Date(end.getTime() - 5 * 60 * 60 * 1000), end };
        }
        if (timePreset === "24h") {
            return { start: new Date(end.getTime() - 24 * 60 * 60 * 1000), end };
        }
        if (timePreset === "7d") {
            return { start: new Date(end.getTime() - 7 * 24 * 60 * 60 * 1000), end };
        }
        if (timePreset === "30d") {
            return { start: new Date(end.getTime() - 30 * 24 * 60 * 60 * 1000), end };
        }

        const parsedStart = parseLocalDateTimeInputValue(customStart);
        const parsedEnd = parseLocalDateTimeInputValue(customEnd);
        if (!parsedStart || !parsedEnd || parsedStart >= parsedEnd) {
            return { start: new Date(end.getTime() - 7 * 24 * 60 * 60 * 1000), end };
        }
        return { start: parsedStart, end: parsedEnd };
    }, [timePreset, customStart, customEnd]);

    const filterParams = {
        start_time: range.start.toISOString(),
        end_time: range.end.toISOString(),
        deployment_type: deploymentType,
    };
    const filtersQuery = useQuery({
        queryKey: ["insights", "filters", scope, filterParams],
        queryFn: async ({ signal }) => {
            // Replace stale suggestions on failure instead of retaining the last
            // successful response while the rest of the page remains usable.
            const data = await insightsService.getFilters(filterParams, signal).catch(() => null);
            if (!data) return null;
            return data.client_ip_logging === true ? data : { ...data, ip_addresses: [] };
        },
        gcTime: 0,
        staleTime: 0,
        retry: false,
        refetchOnMount: "always",
        refetchOnWindowFocus: "always",
    });
    // A cached response or a failed refresh cannot grant access to client addresses.
    const checked = filtersQuery.isFetchedAfterMount && !filtersQuery.isFetching;
    const filters = checked && filtersQuery.isSuccess ? filtersQuery.data : undefined;
    const showIps = filters?.client_ip_logging === true;
    useEffect(() => {
        if (checked && !showIps && ipAddress) {
            dispatch({ type: "SET_FIELD", field: "ipAddress", value: "" });
            dispatch({ type: "SET_FIELD", field: "page", value: 1 });
        }
    }, [checked, showIps, ipAddress]);

    const ip = showIps && ipAddress.trim() === debouncedIpAddress ? debouncedIpAddress : "";
    const baseParams: InsightsQueryParams = {
        ...filterParams,
        deployment_id: deploymentId || undefined,
        ...(ip ? { ip_address: ip } : {}),
        status,
    };
    const granularity: InsightsGranularity =
        range.end.getTime() - range.start.getTime() <= 48 * 3600000 ? "hour" : "day";

    // Drop sensitive results on scope or policy changes. Only the filter query
    // revalidates on focus, so a previously selected IP cannot be resent first.
    const options = {
        enabled: checked && (!showIps || !ipAddress.trim() || !!ip),
        staleTime: QUERY_STALE_TIME,
        gcTime: 0,
        refetchOnWindowFocus: false,
        refetchOnReconnect: false,
        retry: false,
    };
    const key = [scope, baseParams, showIps ? filtersQuery.dataUpdatedAt : null];
    const summaryQuery = useQuery({
        ...options,
        queryKey: ["insights", "summary", ...key],
        queryFn: ({ signal }) => insightsService.getSummary(baseParams, signal),
    });
    const timeseriesQuery = useQuery({
        ...options,
        queryKey: ["insights", "timeseries", ...key, granularity],
        queryFn: ({ signal }) => insightsService.getTimeseries({ ...baseParams, granularity }, signal),
    });
    const topIpsQuery = useQuery({
        ...options,
        enabled: options.enabled && showIps,
        queryKey: ["insights", "top-ips", ...key],
        queryFn: ({ signal }) => insightsService.getTopIps(baseParams, signal),
    });
    const topModelsQuery = useQuery({
        ...options,
        queryKey: ["insights", "top-models", ...key],
        queryFn: ({ signal }) => insightsService.getTopModels(baseParams, signal),
    });
    const logsQuery = useQuery({
        ...options,
        queryKey: ["insights", "logs", ...key, debouncedRequestId, page, pageSize],
        queryFn: async ({ signal }) => {
            const data = await insightsService.getLogs({
                ...baseParams,
                request_id: debouncedRequestId || undefined,
                limit: pageSize,
                offset: (page - 1) * pageSize,
            }, signal);
            // Older gateways can return IPs even without advertising the setting.
            if (showIps) return data;
            return { ...data, items: data.items.map(log => ({ ...log, ip_address: null })) };
        },
    });

    const summary = summaryQuery.data;
    const timeseries = timeseriesQuery.data;
    const logs = logsQuery.isError ? undefined : logsQuery.data;
    const failedReports = [summaryQuery, timeseriesQuery, topModelsQuery, ...(showIps ? [topIpsQuery] : [])]
        .filter(query => query.isError);

    const isEmbedding = deploymentType === "embedding";
    const filteredDeployments = useMemo(() => {
        const deployments = filters?.deployments || [];
        return deployments.filter((d) => {
            if (deploymentType === "all") return true;
            return d.model_type === deploymentType || (!d.model_type && deploymentType === "inference");
        });
    }, [filters?.deployments, deploymentType]);

    const chartData = useMemo(
        () =>
            (timeseries?.buckets || []).map((bucket) => ({
                ...bucket,
                label: formatBucketLabel(bucket.bucket_start, granularity),
                successful_requests: Math.max(bucket.requests - bucket.failed_requests, 0),
            })),
        [timeseries?.buckets, granularity]
    );
    const requestQualityData = useMemo(() => chartData.slice(-12), [chartData]);
    const chartTotals = useMemo(() => {
        const totalBuckets = chartData.length || 1;
        const totalRequests = chartData.reduce((sum, item) => sum + item.requests, 0);
        const totalSuccess = chartData.reduce((sum, item) => sum + item.successful_requests, 0);
        const totalFailed = chartData.reduce((sum, item) => sum + item.failed_requests, 0);
        const avgReqPerBucket = totalRequests / totalBuckets;
        const peakRequestsBucket = chartData.reduce(
            (acc, item) => (item.requests > acc.requests ? item : acc),
            chartData[0] || { label: "-", requests: 0 }
        );
        return {
            totalRequests,
            totalSuccess,
            totalFailed,
            avgReqPerBucket,
            peakRequestsBucket,
        };
    }, [chartData]);

    const totalItems = logs?.pagination.total ?? 0;
    const historyColumns = 7 + Number(showIps) + (isEmbedding ? 0 : 2);
    const totalPages = Math.max(1, Math.ceil(totalItems / pageSize));

    const isInitialLoading =
        !options.enabled ||
        summaryQuery.isLoading ||
        timeseriesQuery.isLoading ||
        topIpsQuery.isLoading ||
        topModelsQuery.isLoading;
    const hasNoData = (summary?.totals.requests ?? 0) === 0 && !isInitialLoading;

    const hasActiveFilters = deploymentId !== "" || (showIps && ipAddress !== "") || requestId !== "" || status !== "all";

    const clearFilters = useCallback(() => {
        dispatch({ type: 'CLEAR_FILTERS' });
    }, []);

    const exportLogsToCSV = useCallback(() => {
        if (!logs?.items.length) return;
        const headers = [
            "Timestamp", "Request ID", "Deployment ID", "Model", ...(showIps ? ["IP Address"] : []),
            "Prompt Tokens", "Completion Tokens", "Total Tokens",
            ...(isEmbedding ? [] : ["Time to first token (ms)", "Estimated output speed (tokens/s)", "Full request rate (tokens/s)"]),
            "Total duration (ms)", "Status",
        ];
        const rows = logs.items.map((log) => [
            log.created_at,
            log.request_id || "",
            log.deployment_id,
            log.model,
            ...(showIps ? [log.ip_address || ""] : []),
            log.prompt_tokens,
            log.completion_tokens,
            log.total_tokens,
            ...(isEmbedding ? [] : [log.ttft_ms ?? "", outputSpeed(log) ?? "", log.tokens_per_second ?? ""]),
            log.latency_ms ?? "",
            log.status_code,
        ]);
        const csvContent = [headers, ...rows].map((row) => row.map(csvCell).join(",")).join("\n");
        const blob = new Blob([csvContent], { type: "text/csv;charset=utf-8;" });
        const link = document.createElement("a");
        link.href = URL.createObjectURL(blob);
        link.download = `insights-logs-${new Date().toISOString().split("T")[0]}.csv`;
        link.click();
        URL.revokeObjectURL(link.href);
    }, [logs, showIps, isEmbedding]);

    return (
        <div className="space-y-6">
            <div className="flex flex-col gap-1">
                <h1 className="text-2xl font-semibold tracking-tight">Usage</h1>
            </div>

            <div className="flex border-b">
                <button
                    type="button"
                    onClick={() => {
                        dispatch({ type: 'SET_DEPLOYMENT_TYPE', payload: "inference" });
                    }}
                    className={cn(
                        "flex items-center gap-2 px-4 py-2.5 text-sm font-medium border-b-2 -mb-px transition-colors",
                        deploymentType === "inference"
                            ? "border-primary text-primary"
                            : "border-transparent text-muted-foreground hover:text-foreground"
                    )}
                >
                    <MessageSquare className="h-4 w-4" />
                    Inference
                </button>
                <button
                    type="button"
                    onClick={() => {
                        dispatch({ type: 'SET_DEPLOYMENT_TYPE', payload: "embedding" });
                    }}
                    className={cn(
                        "flex items-center gap-2 px-4 py-2.5 text-sm font-medium border-b-2 -mb-px transition-colors",
                        deploymentType === "embedding"
                            ? "border-primary text-primary"
                            : "border-transparent text-muted-foreground hover:text-foreground"
                    )}
                >
                    <VectorSquare className="h-4 w-4" />
                    Embeddings
                </button>
            </div>

            <div className="rounded-xl border bg-card p-4">
                {checked && !filters && (
                    <p role="status" className="mb-3 text-sm text-muted-foreground">
                        Some filters are unavailable.{" "}
                        <button type="button" className="underline" onClick={() => void filtersQuery.refetch()}>Retry</button>
                    </p>
                )}
                <div className={cn("grid gap-3 md:grid-cols-2", timePreset === "custom"
                    ? showIps ? "lg:grid-cols-6" : "lg:grid-cols-5"
                    : showIps ? "lg:grid-cols-4" : "md:grid-cols-3")}>
                    <div className="space-y-1">
                        <label htmlFor="insight-time-preset" className="text-xs font-semibold uppercase tracking-wider text-muted-foreground">Time range</label>
                        <Select
                            id="insight-time-preset"
                            name="timePreset"
                            value={timePreset}
                            onChange={(e) => {
                                dispatch({ type: 'SET_FIELD', field: 'timePreset', value: e.target.value as TimePreset });
                                dispatch({ type: 'SET_FIELD', field: 'page', value: 1 });
                            }}
                        >
                            <option value="30m">Last 30 mins</option>
                            <option value="1h">Last 1 hour</option>
                            <option value="5h">Last 5 hours</option>
                            <option value="24h">Last 24 hours</option>
                            <option value="7d">Last 7 days</option>
                            <option value="30d">Last 30 days</option>
                            <option value="custom">Custom</option>
                        </Select>
                    </div>

                    {timePreset === "custom" && (
                        <>
                            <div className="space-y-1">
                                <label htmlFor="insight-custom-start" className="text-xs font-semibold uppercase tracking-wider text-muted-foreground">Start</label>
                                <input
                                    id="insight-custom-start"
                                    name="customStart"
                                    type="datetime-local"
                                    value={customStart}
                                    onChange={(e) => {
                                        dispatch({ type: 'SET_FIELD', field: 'customStart', value: e.target.value });
                                        dispatch({ type: 'SET_FIELD', field: 'page', value: 1 });
                                    }}
                                    className="h-9 w-full rounded-md border bg-background px-3 text-sm"
                                />
                            </div>
                            <div className="space-y-1">
                                <label htmlFor="insight-custom-end" className="text-xs font-semibold uppercase tracking-wider text-muted-foreground">End</label>
                                <input
                                    id="insight-custom-end"
                                    name="customEnd"
                                    type="datetime-local"
                                    value={customEnd}
                                    onChange={(e) => {
                                        dispatch({ type: 'SET_FIELD', field: 'customEnd', value: e.target.value });
                                        dispatch({ type: 'SET_FIELD', field: 'page', value: 1 });
                                    }}
                                    className="h-9 w-full rounded-md border bg-background px-3 text-sm"
                                />
                            </div>
                        </>
                    )}

                    <div className="space-y-1">
                        <label htmlFor="insight-deployment-id" className="text-xs font-semibold uppercase tracking-wider text-muted-foreground">Deployment</label>
                        <Select
                            id="insight-deployment-id"
                            name="deploymentId"
                            value={deploymentId}
                            onChange={(e) => {
                                dispatch({ type: 'SET_FIELD', field: 'deploymentId', value: e.target.value });
                                dispatch({ type: 'SET_FIELD', field: 'page', value: 1 });
                            }}
                        >
                            <option value="">All {isEmbedding ? "embedding" : "inference"} deployments</option>
                            {filteredDeployments.map((deployment) => (
                                <option key={deployment.id} value={deployment.id}>
                                    {deployment.model_name} ({(deployment.id || "").slice(0, 8)})
                                </option>
                            ))}
                        </Select>
                    </div>

                    <div className="space-y-1">
                        <label htmlFor="insight-status" className="text-xs font-semibold uppercase tracking-wider text-muted-foreground">Status</label>
                        <Select
                            id="insight-status"
                            name="status"
                            value={status}
                            onChange={(e) => {
                                dispatch({ type: 'SET_FIELD', field: 'status', value: e.target.value as InsightsStatus });
                                dispatch({ type: 'SET_FIELD', field: 'page', value: 1 });
                            }}
                        >
                            {(filters?.status_options || ["all", "success", "error"]).map((option) => (
                                <option key={option} value={option}>
                                    {option[0].toUpperCase() + option.slice(1)}
                                </option>
                            ))}
                        </Select>
                    </div>

                    {showIps && (
                        <div className="space-y-1">
                            <label htmlFor="insight-ip-address" className="text-xs font-semibold uppercase tracking-wider text-muted-foreground">IP Address</label>
                            <input
                                id="insight-ip-address"
                                name="ipAddress"
                                type="text"
                                list="insights-ip-options"
                                value={ipAddress}
                                onChange={(e) => {
                                    dispatch({ type: 'SET_FIELD', field: 'ipAddress', value: e.target.value });
                                    dispatch({ type: 'SET_FIELD', field: 'page', value: 1 });
                                }}
                                placeholder="All IPs"
                                autoComplete="off"
                                spellCheck={false}
                                className="h-9 w-full rounded-md border bg-background px-3 text-sm"
                            />
                            <datalist id="insights-ip-options">
                                {(filters?.ip_addresses || []).map((ipOption) => (
                                    <option key={ipOption} value={ipOption} />
                                ))}
                            </datalist>
                        </div>
                    )}
                </div>
                {hasActiveFilters && (
                    <div className="mt-3 flex justify-end">
                        <button
                            type="button"
                            onClick={clearFilters}
                            className="inline-flex items-center gap-1.5 text-xs text-muted-foreground hover:text-foreground transition-colors"
                        >
                            <RotateCcw className="h-3.5 w-3.5" />
                            Clear all filters
                        </button>
                    </div>
                )}
            </div>

            {failedReports.length ? (
                <div className="border p-4 text-sm" role="alert">
                    Usage report unavailable.{" "}
                    <button className="underline" onClick={() => failedReports.forEach(query => void query.refetch())}>Retry report</button>
                </div>
            ) : <>
            {summary && !isEmbedding && (
                <div className="grid gap-3 lg:grid-cols-2">
                    <StreamMetric title="Time to first token" unit="ms"
                        samples={summary.ttft_ms?.samples ?? 0} average={summary.ttft_ms?.avg}
                        data={chartData} field="avg_ttft_ms" granularity={granularity}
                        help="The average wait until the gateway receives the first token (TTFT). Only streams with a recorded first token count." />
                    <StreamMetric title="Output speed" unit="tokens/s"
                        samples={summary.throughput.decode_samples ?? 0} average={summary.throughput.avg_decode_tokens_per_second}
                        data={chartData} field="avg_decode_tokens_per_second" granularity={granularity}
                        help="Estimated tokens per second (TPS) after the first token. Each successful stream with at least two output tokens and measurable time after the first counts once. The gateway includes the time to finish the stream." />
                </div>
            )}
            {summary && (
                <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
                    <MetricCard icon={Activity} title="Requests" value={formatNumber(summary.totals.requests, 0)}
                        subtitle={`${formatNumber(summary.totals.successful_requests, 0)} successful`} />
                    <MetricCard icon={TrendingUp} title="Success rate"
                        value={summary.totals.requests ? `${formatNumber(summary.totals.success_rate, 3)}%` : "—"}
                        subtitle={`${formatNumber(summary.totals.failed_requests, 0)} failed`} />
                    <MetricCard icon={Layers3} title="Tokens" value={formatNumber(summary.totals.total_tokens, 0)}
                        subtitle={isEmbedding ? "Processed" : `${formatNumber(summary.totals.prompt_tokens, 0)} in · ${formatNumber(summary.totals.completion_tokens, 0)} out`} />
                    <MetricCard icon={Gauge} title="Total duration"
                        value={summary.latency_ms.samples ? measure(summary.latency_ms.avg, "ms") : "—"}
                        subtitle={!isEmbedding && summary.throughput.avg_tokens_per_second > 0
                            ? `Full request · ${measure(summary.throughput.avg_tokens_per_second, "tokens/s")}`
                            : "Average from start to finish"} />
                </div>
            )}
            {summary && status === "all" && !ip && <ServiceTargets summary={summary} streams={!isEmbedding} />}

            {isInitialLoading && (
                <div className="grid gap-4 lg:grid-cols-2">
                    <Skeleton className="h-[320px] w-full" />
                    <Skeleton className="h-[320px] w-full" />
                </div>
            )}

            {!isInitialLoading && hasNoData && (
                <EmptyState
                    icon={TriangleAlert}
                    title={`No ${isEmbedding ? "embedding" : "inference"} data in selected range`}
                    description="Try expanding the date range or removing one or more filters."
                />
            )}

            {!isInitialLoading && !hasNoData && (
                <>
                    <div className="grid gap-4 lg:grid-cols-2">
                        <ChartCard title="Request outcomes">
                            <ChartLegend
                                items={[
                                    { label: "Successful", colorClass: "bg-green-600" },
                                    { label: "Failed", colorClass: "bg-red-500" },
                                ]}
                            />
                            <RequestQualityGraph data={requestQualityData} />
                            <ChartSummary
                                items={[
                                    `Successful: ${formatNumber(chartTotals.totalSuccess, 0)}`,
                                    `Failed: ${formatNumber(chartTotals.totalFailed, 0)}`,
                                    `Failure rate: ${formatNumber(
                                        chartTotals.totalRequests > 0
                                            ? (chartTotals.totalFailed / chartTotals.totalRequests) * 100
                                            : 0
                                    )}%`,
                                ]}
                            />
                        </ChartCard>

                        <ChartCard title="Requests over time" subtitle={`${granularity === "hour" ? "Hourly" : "Daily"} requests`}>
                            <ChartLegend items={[{ label: "Requests", colorClass: "bg-ember-600" }]} />
                            <Suspense fallback={<Skeleton className="h-[260px] w-full" />}>
                                <RequestVolumeChart data={chartData} />
                            </Suspense>
                            <ChartSummary
                                items={[
                                    `Total: ${formatNumber(chartTotals.totalRequests, 0)}`,
                                    `Average per ${granularity}: ${formatNumber(chartTotals.avgReqPerBucket, 1)}`,
                                    `Peak: ${peakBucketText(
                                        chartTotals.peakRequestsBucket.label,
                                        chartTotals.peakRequestsBucket.requests
                                    )}`,
                                ]}
                            />
                        </ChartCard>

                        <ChartCard
                            title={isEmbedding ? "Tokens Processed" : "Token Usage"}
                            subtitle={isEmbedding ? "Total tokens processed over time" : "Prompt vs completion tokens"}
                        >
                            <Suspense fallback={<Skeleton className="h-[260px] w-full" />}>
                                <TokenUsageChart data={chartData} isEmbedding={isEmbedding} />
                            </Suspense>
                        </ChartCard>
                    </div>

                    <div className={cn("grid gap-4", showIps && "lg:grid-cols-2")}>
                        <ChartCard title="Requests by model">
                            <Suspense fallback={<Skeleton className="h-[260px] w-full" />}>
                                <ModelDistributionChart data={topModelsQuery.data?.items || []} />
                            </Suspense>
                            <ChartSummary
                                items={[
                                    `Models active: ${topModelsQuery.data?.items.length || 0}`,
                                    `Top model: ${topModelsQuery.data?.items[0]?.model || "-"
                                    }`,
                                ]}
                            />
                        </ChartCard>

                        {showIps && (
                            <ChartCard title="Top IPs by Traffic" subtitle="Top active clients by request volume">
                                <ChartLegend items={[{ label: "Requests", colorClass: "bg-purple-600" }]} />
                                <Suspense fallback={<Skeleton className="h-[260px] w-full" />}>
                                    <TrafficByIpChart data={topIpsQuery.data?.items || []} />
                                </Suspense>
                                <ChartSummary
                                    items={[
                                        `Unique IPs: ${topIpsQuery.data?.items.length || 0}`,
                                        `Top IP: ${topIpsQuery.data?.items[0]
                                            ? `${topIpsQuery.data.items[0].ip_address} (${formatNumber(
                                                topIpsQuery.data.items[0].requests
                                            )})`
                                            : "-"
                                        }`,
                                    ]}
                                />
                            </ChartCard>
                        )}
                    </div>

                    {isEmbedding && chartData.length > 0 && (
                        <ChartCard title="Average total duration" subtitle="Time to complete each embedding request">
                            <Trend data={chartData} field="avg_latency_ms" unit="ms" granularity={granularity} />
                        </ChartCard>
                    )}

                    <div className="rounded-xl border bg-card shadow-sm overflow-hidden">
                        <div className="border-b px-4 py-3">
                            <h3 className="font-semibold">{granularity === "hour" ? "Hourly" : "Daily"} totals</h3>
                        </div>
                        <div className="overflow-x-auto">
                            <table className="w-full min-w-[760px] text-sm">
                                <thead className="bg-muted/40 text-muted-foreground">
                                    <tr>
                                        <th className="px-4 py-3 text-left font-medium">Time</th>
                                        <th className="px-4 py-3 text-left font-medium">Requests</th>
                                        <th className="px-4 py-3 text-left font-medium">Success %</th>
                                        {!isEmbedding && <>
                                            <th className="px-4 py-3 text-left font-medium">Avg. first token</th>
                                            <th className="px-4 py-3 text-left font-medium">Avg. output speed</th>
                                        </>}
                                        <th className="px-4 py-3 text-left font-medium">Avg. total duration</th>
                                        <th className="px-4 py-3 text-left font-medium">Total Tokens</th>
                                    </tr>
                                </thead>
                                <tbody className="divide-y">
                                    {chartData.slice(-12).map((bucket) => (
                                        <tr key={bucket.bucket_start} className="hover:bg-muted/20">
                                            <td className="px-4 py-3 text-xs font-mono text-muted-foreground">
                                                {bucket.label}
                                            </td>
                                            <td className="px-4 py-3">{formatNumber(bucket.requests, 0)}</td>
                                            <td className="px-4 py-3">{formatNumber(bucket.success_rate)}%</td>
                                            {!isEmbedding && <>
                                                <td className="px-4 py-3 tabular-nums">{measure(bucket.avg_ttft_ms, "ms")}</td>
                                                <td className="px-4 py-3 tabular-nums">{measure(bucket.avg_decode_tokens_per_second, "tokens/s")}</td>
                                            </>}
                                            <td className="px-4 py-3 tabular-nums">{measure(bucket.avg_latency_ms, "ms")}</td>
                                            <td className="px-4 py-3">{formatNumber(bucket.total_tokens, 0)}</td>
                                        </tr>
                                    ))}
                                </tbody>
                            </table>
                        </div>
                    </div>
                </>
            )}

            </>}
            <div className="border bg-card overflow-hidden">
                <div className="border-b px-4 py-3 flex flex-wrap gap-3 items-center justify-between">
                    <h3 className="font-semibold">Request history</h3>
                    <div className="flex flex-wrap items-center gap-2">
                        <input
                            id="insight-request-id"
                            aria-label="Find a request by its ID"
                            type="search"
                            value={requestId}
                            onChange={(e) => {
                                dispatch({ type: 'SET_FIELD', field: 'requestId', value: e.target.value });
                                dispatch({ type: 'SET_FIELD', field: 'page', value: 1 });
                            }}
                            placeholder="Find request ID"
                            maxLength={128}
                            autoComplete="off"
                            spellCheck={false}
                            className="h-8 w-56 rounded-md border bg-background px-3 text-xs font-mono"
                        />
                        {logs?.items.length ? (
                            <button
                                type="button"
                                onClick={exportLogsToCSV}
                                className="inline-flex items-center gap-1.5 rounded-md border bg-background px-3 py-1.5 text-xs font-medium hover:bg-muted transition-colors"
                            >
                                <Download className="h-3.5 w-3.5" />
                                Export CSV
                            </button>
                        ) : null}
                    </div>
                </div>

                <div className="overflow-x-auto">
                    <table className="w-full min-w-[980px] text-sm">
                        <thead className="bg-muted/40 text-muted-foreground">
                            <tr>
                                <th className="px-4 py-3 text-left font-medium">Timestamp</th>
                                <th className="px-4 py-3 text-left font-medium">Request ID</th>
                                <th className="px-4 py-3 text-left font-medium">Deployment</th>
                                <th className="px-4 py-3 text-left font-medium">Model</th>
                                {showIps && <th className="px-4 py-3 text-left font-medium">IP</th>}
                                <th className="px-4 py-3 text-left font-medium">{isEmbedding ? "Tokens" : "Tokens (In/Out)"}</th>
                                {!isEmbedding && <>
                                    <th className="px-4 py-3 text-left font-medium">First token</th>
                                    <th className="px-4 py-3 text-left font-medium">Output speed</th>
                                </>}
                                <th className="px-4 py-3 text-left font-medium">Total duration</th>
                                <th className="px-4 py-3 text-left font-medium">Status</th>
                            </tr>
                        </thead>
                        <tbody className="divide-y">
                            {(logs?.items || []).map((log) => (
                                <tr key={log.id} className="hover:bg-muted/20">
                                    <td className="px-4 py-3 text-xs font-mono text-muted-foreground">
                                        {new Date(log.created_at).toLocaleString()}
                                    </td>
                                    <td className="px-4 py-3 text-xs font-mono" title={log.request_id || undefined}>
                                        {!log.request_id ? "-"
                                            : log.request_id.length > 14 ? `${log.request_id.slice(0, 12)}…` : log.request_id}
                                    </td>
                                    <td className="px-4 py-3 text-xs font-mono">
                                        {String(log.deployment_id).slice(0, 8)}…
                                    </td>
                                    <td className="px-4 py-3">{log.model}</td>
                                    {showIps && <td className="px-4 py-3 font-mono text-xs">{log.ip_address || "-"}</td>}
                                    <td className="px-4 py-3 font-mono text-xs">
                                        {isEmbedding
                                            ? formatNumber(log.total_tokens, 0)
                                            : `${formatNumber(log.total_tokens, 0)} (${formatNumber(log.prompt_tokens, 0)}/${formatNumber(log.completion_tokens, 0)})`
                                        }
                                    </td>
                                    {!isEmbedding && <>
                                        <td className="whitespace-nowrap px-4 py-3 tabular-nums">{measure(log.ttft_ms, "ms")}</td>
                                        <td className="whitespace-nowrap px-4 py-3 tabular-nums">{measure(outputSpeed(log), "tokens/s")}</td>
                                    </>}
                                    <td className="whitespace-nowrap px-4 py-3 tabular-nums">{measure(log.latency_ms, "ms")}</td>
                                    <td className="px-4 py-3">
                                        <span
                                            className={cn(
                                                "inline-flex items-center rounded-full px-2 py-0.5 text-xs font-medium border",
                                                log.status_code < 400
                                                    ? "bg-green-500/10 text-green-600 border-green-500/30"
                                                    : "bg-red-500/10 text-red-500 border-red-500/30"
                                            )}
                                        >
                                            {log.status_code}
                                        </span>
                                    </td>
                                </tr>
                            ))}
                            {logsQuery.isError && (
                                <tr><td colSpan={historyColumns} role="alert" className="p-4">
                                    Request history unavailable.{" "}
                                    <button className="underline" onClick={() => void logsQuery.refetch()}>Retry history</button>
                                </td></tr>
                            )}
                            {options.enabled && !logsQuery.isError && !logsQuery.isLoading && (logs?.items.length || 0) === 0 && (
                                <tr>
                                    <td colSpan={historyColumns} className="px-4 py-8 text-center text-muted-foreground">
                                        {debouncedRequestId
                                            ? "No log with this request ID in the selected time range."
                                            : "No logs found for the selected filters."}
                                    </td>
                                </tr>
                            )}
                        </tbody>
                    </table>
                </div>

                {(logs?.pagination.total || 0) > 0 && (
                    <Pagination
                        currentPage={page}
                        totalPages={totalPages}
                        onPageChange={(p) => dispatch({ type: 'SET_FIELD', field: 'page', value: p })}
                        pageSize={pageSize}
                        onPageSizeChange={(size) => {
                            dispatch({ type: 'SET_FIELD', field: 'pageSize', value: size });
                            dispatch({ type: 'SET_FIELD', field: 'page', value: 1 });
                        }}
                        totalItems={totalItems}
                    />
                )}
            </div>
        </div>
    );
}

type TrendProps = {
    data: InsightsTimeseriesBucket[];
    field: "avg_ttft_ms" | "avg_decode_tokens_per_second" | "avg_latency_ms";
    unit: "ms" | "tokens/s";
    granularity: InsightsGranularity;
};

function Trend({ data, field, unit, granularity }: TrendProps) {
    // The API skips silent hours and days. Preserve those gaps without
    // turning missing measurements into zeros or connecting unrelated points.
    const interval = granularity === "hour" ? 3600000 : 86400000;
    const byTime = new Map(data.map(bucket => [Date.parse(bucket.bucket_start), bucket[field]]));
    const first = Date.parse(data[0].bucket_start);
    const last = Date.parse(data[data.length - 1].bucket_start);
    // Guard against an invalid gateway range before filling the gaps.
    if (last - first > 90 * 86400000) return null;
    const columns = [];
    for (let time = first; time <= last; time += interval) {
        columns.push({
            label: formatBucketLabel(new Date(time).toISOString(), granularity),
            value: byTime.get(time) ?? null,
        });
    }
    return (
        <ResponsiveContainer width="100%" height={134}>
            <BarChart data={columns}>
                <CartesianGrid strokeDasharray="3 3" vertical={false} opacity={0.3} />
                <XAxis dataKey="label" tick={{ fontSize: 11 }} minTickGap={18} />
                <YAxis tick={{ fontSize: 11 }} width={48} />
                <Tooltip
                    contentStyle={{ background: "hsl(var(--card))", border: "1px solid hsl(var(--border))" }}
                    cursor={{ fill: "hsl(var(--muted))" }}
                    formatter={(value) => measure(Number(value), unit)}
                />
                <Bar dataKey="value" name="Average" fill="hsl(var(--foreground))" maxBarSize={36} isAnimationActive={false} />
            </BarChart>
        </ResponsiveContainer>
    );
}

function StreamMetric({ title, average, samples, help, ...trend }: TrendProps & {
    title: string;
    average: number | null | undefined;
    samples: number;
    help: string;
}) {
    const measured = samples > 0 && average != null;
    return (
        <section aria-label={title} className="min-w-0 border bg-card p-4">
            <h2 className="flex items-center gap-1 text-sm font-medium">
                {title}<InfoHint label={title}>{help}</InfoHint>
            </h2>
            <div className="mb-1 mt-2 text-2xl font-semibold tracking-tight tabular-nums">
                {measured ? measure(average, trend.unit) : "—"}
            </div>
            <p className="text-xs text-muted-foreground">
                {measured ? <>
                    {trend.field === "avg_decode_tokens_per_second" ? "Estimated average" : "Average"}
                    {" over "}{formatNumber(samples, 0)} {samples === 1 ? "stream" : "streams"}
                </> : "No measured streams"}
            </p>
            {measured && trend.data.length > 1 && <div className="mt-4"><Trend {...trend} /></div>}
        </section>
    );
}

function MetricCard({
    icon: Icon,
    title,
    value,
    subtitle,
}: {
    icon: ComponentType<{ className?: string }>;
    title: string;
    value: string;
    subtitle: string;
}) {
    return (
        <div className="min-w-0 border bg-card p-4">
            <div className="mb-3 flex items-center justify-between">
                <span className="text-sm font-medium">{title}</span>
                <Icon className="h-4 w-4 text-muted-foreground" />
            </div>
            <div className="text-xl font-semibold tabular-nums break-words">{value}</div>
            <div className="mt-1 text-xs text-muted-foreground">{subtitle}</div>
        </div>
    );
}

function ChartCard({
    title,
    subtitle,
    children,
}: {
    title: string;
    subtitle?: string;
    children: ReactNode;
}) {
    return (
        <div className="min-w-0 border bg-card p-4">
            <div className="mb-3 flex items-start justify-between">
                <div>
                    <h3 className="font-semibold">{title}</h3>
                    {subtitle && <p className="text-xs text-muted-foreground">{subtitle}</p>}
                </div>
            </div>
            {children}
        </div>
    );
}

function ChartLegend({
    items,
}: {
    items: Array<{ label: string; colorClass: string }>;
}) {
    return (
        <div className="mb-2 flex flex-wrap items-center gap-3 text-xs text-muted-foreground">
            {items.map((item) => (
                <span key={item.label} className="inline-flex items-center gap-1.5">
                    <span className={cn("h-2.5 w-2.5 rounded-full", item.colorClass)} />
                    {item.label}
                </span>
            ))}
        </div>
    );
}

function ChartSummary({ items }: { items: string[] }) {
    return (
        <div className="mt-2 grid gap-2 border-t pt-2 text-xs text-muted-foreground md:grid-cols-3">
            {items.map((item) => (
                <span key={item}>{item}</span>
            ))}
        </div>
    );
}

function peakBucketText(label: string, value: number, unit = "req") {
    return `${label} (${formatNumber(value)} ${unit})`;
}

function RequestQualityGraph({
    data,
}: {
    data: Array<{
        bucket_start: string;
        label: string;
        successful_requests: number;
        failed_requests: number;
    }>;
}) {
    const maxBucketValue = Math.max(
        1,
        ...data.map((item) => Math.max(item.successful_requests, item.failed_requests))
    );

    return (
        <div className="h-[260px] rounded-md border bg-muted/10 p-3">
            <div className="flex h-full items-end gap-2 overflow-x-auto pb-8">
                {data.map((item) => (
                    <div key={item.bucket_start} className="flex min-w-[72px] flex-col items-center gap-2">
                        <div className="flex h-[170px] w-full items-end justify-center gap-1">
                            <div className="flex h-full w-5 flex-col items-center justify-end">
                                <div
                                    className="w-full rounded-t bg-green-600"
                                    style={{
                                        height: `${Math.max(
                                            (item.successful_requests / maxBucketValue) * 100,
                                            item.successful_requests > 0 ? 3 : 0
                                        )}%`,
                                    }}
                                    title={`Successful: ${item.successful_requests}`}
                                />
                            </div>
                            <div className="flex h-full w-5 flex-col items-center justify-end">
                                <div
                                    className="w-full rounded-t bg-red-500"
                                    style={{
                                        height: `${Math.max(
                                            (item.failed_requests / maxBucketValue) * 100,
                                            item.failed_requests > 0 ? 3 : 0
                                        )}%`,
                                    }}
                                    title={`Failed: ${item.failed_requests}`}
                                />
                            </div>
                        </div>
                        <div className="text-[11px] text-muted-foreground">
                            {item.successful_requests}/{item.failed_requests}
                        </div>
                        <div className="w-full truncate text-center text-[11px] text-muted-foreground">
                            {item.label}
                        </div>
                    </div>
                ))}
            </div>
        </div>
    );
}
