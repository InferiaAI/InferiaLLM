from datetime import datetime
from typing import List, Literal, Optional, get_args

from pydantic import BaseModel, Field

from api_gateway.schemas.logging import InferenceLogResponse
from api_gateway.schemas.common import UTCDateTime

InsightsStatusFilter = Literal["all", "success", "error"]
InsightsGranularity = Literal["hour", "day"]
InsightsDeploymentTypeFilter = Literal[
    "all", "inference", "embedding", "image_generation", "video_generation", "audio_generation", "rerank"
]


class InsightsFilterParams(BaseModel):
    start_time: datetime
    end_time: datetime
    deployment_id: Optional[str] = None
    model: Optional[str] = None
    ip_address: Optional[str] = None
    status: InsightsStatusFilter = "all"
    deployment_type: InsightsDeploymentTypeFilter = "all"


class InsightsTotals(BaseModel):
    requests: int = 0
    successful_requests: int = 0
    failed_requests: int = 0
    streaming_requests: int = 0
    server_errors: int = 0
    rate_limited_requests: int = 0
    success_rate: float = 0.0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0


class InsightsLatency(BaseModel):
    avg: float = 0.0
    # Coverage of the average. Two streaming rows in a hundred otherwise
    # look the same as a hundred out of a hundred.
    samples: int = 0


class InsightsFirstToken(InsightsLatency):
    p95: float | None = None


class InsightsThroughput(BaseModel):
    # Aggregate rates use wall time across the entire selected window.
    requests_per_minute: float = 0.0
    tokens_per_second: float = 0.0
    # Mean of individual request rates, including the initial wait.
    avg_tokens_per_second: float = 0.0
    # Per-stream estimate at the gateway, excluding the wait for the first token.
    avg_decode_tokens_per_second: float | None = None
    decode_samples: int = 0
    p95_tpot_ms: float | None = None


class ServiceTargets(BaseModel):
    success_pct: float
    first_token_ms: int
    first_token_pct: float
    on_time_streams: int


class InsightsPerformanceBucket(BaseModel):
    bucket_start: UTCDateTime
    requests: int
    failed_requests: int
    streaming_requests: int
    server_errors: int
    rate_limited_requests: int
    ttft_samples: int
    on_time_streams: int
    p95_ttft_ms: float | None
    decode_samples: int
    p95_tpot_ms: float | None
    prompt_tokens: int
    completion_tokens: int


class InsightsPerformanceResponse(BaseModel):
    start_time: UTCDateTime
    end_time: UTCDateTime
    interval_seconds: int
    models: list[str] = Field(max_length=500)
    targets: ServiceTargets
    p95_ttft_ms: float | None
    p95_tpot_ms: float | None
    p50_decode_tokens_per_second: float | None
    buckets: list[InsightsPerformanceBucket] = Field(max_length=60)


class InsightsSummaryResponse(BaseModel):
    targets: ServiceTargets | None = None
    totals: InsightsTotals
    latency_ms: InsightsLatency
    # Separate from latency: it is a fraction of a request's duration, not a
    # kind of it, and only streaming requests have one.
    ttft_ms: InsightsFirstToken = InsightsFirstToken()
    throughput: InsightsThroughput
    # Optional chart sample, in request order. No customer or prompt data.
    recent_latency_ms: list[int] = Field(default_factory=list, max_length=48)


class InsightsTimeseriesBucket(BaseModel):
    bucket_start: UTCDateTime
    requests: int = 0
    failed_requests: int = 0
    success_rate: float = 0.0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    avg_latency_ms: float = 0.0
    # None when nothing streamed in this bucket. Zero would claim a first token
    # arrived instantly, and anything summing these would dilute the average
    # with every bucket that had no streaming traffic.
    avg_ttft_ms: Optional[float] = None
    avg_decode_tokens_per_second: float | None = None


class InsightsTimeseriesResponse(BaseModel):
    granularity: InsightsGranularity
    buckets: List[InsightsTimeseriesBucket] = Field(default_factory=list)


class InsightsPagination(BaseModel):
    limit: int
    offset: int
    total: int


class InsightsLogsResponse(BaseModel):
    items: List[InferenceLogResponse] = Field(default_factory=list)
    pagination: InsightsPagination


class InsightsTopIp(BaseModel):
    ip_address: str
    requests: int
    success_rate: float
    total_tokens: int


class InsightsTopIpsResponse(BaseModel):
    items: List[InsightsTopIp] = Field(default_factory=list)


class InsightsTopModel(BaseModel):
    model: str
    requests: int
    success_rate: float
    total_tokens: int


class InsightsTopModelsResponse(BaseModel):
    items: List[InsightsTopModel] = Field(default_factory=list)


class InsightsDeploymentFilterOption(BaseModel):
    id: str
    model_name: str
    model_type: Optional[str] = None


class InsightsFiltersResponse(BaseModel):
    client_ip_logging: bool = False
    deployments: List[InsightsDeploymentFilterOption] = Field(default_factory=list)
    models: List[str] = Field(default_factory=list)
    ip_addresses: List[str] = Field(default_factory=list)
    status_options: List[InsightsStatusFilter] = Field(
        default_factory=lambda: ["all", "success", "error"]
    )
    deployment_types: List[InsightsDeploymentTypeFilter] = Field(
        default_factory=lambda: list(get_args(InsightsDeploymentTypeFilter))
    )
