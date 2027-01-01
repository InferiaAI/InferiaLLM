from datetime import datetime, timedelta, timezone
from typing import Annotated, Any, List
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy import Float, and_, cast, func, select, true
from sqlalchemy.dialects.postgresql import array_agg
from sqlalchemy.ext.asyncio import AsyncSession
from common.inference_privacy import client_ip_logging_enabled

from api_gateway.config import settings
from api_gateway.db.reporting import aggregate_report, detail_report
from api_gateway.db.models import (
    Deployment as DBDeployment,
    InferenceLog as DBInferenceLog,
)
from api_gateway.management.dependencies import (
    get_current_user_context,
)
from api_gateway.rbac.authorization import authz_service
from api_gateway.schemas.auth import PermissionEnum
from api_gateway.schemas.common import utcnow_naive
from api_gateway.schemas.insights import (
    InsightsDeploymentFilterOption,
    InsightsDeploymentTypeFilter,
    InsightsFiltersResponse,
    InsightsFirstToken,
    InsightsGranularity,
    InsightsLogsResponse,
    InsightsPagination,
    InsightsPerformanceBucket,
    InsightsPerformanceResponse,
    InsightsStatusFilter,
    InsightsSummaryResponse,
    InsightsThroughput,
    InsightsTimeseriesBucket,
    InsightsTimeseriesResponse,
    InsightsLatency,
    InsightsTotals,
    InsightsTopIp,
    InsightsTopIpsResponse,
    InsightsTopModel,
    InsightsTopModelsResponse,
    ServiceTargets,
)

router = APIRouter(prefix="/insights", tags=["Insights"])

MAX_RANGE_DAYS = 90
PERFORMANCE_INTERVAL_SECONDS = {15: 30, 60: 60, 1440: 1800}


def _to_utc_naive(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value
    return value.astimezone(timezone.utc).replace(tzinfo=None)


def _validate_time_window(start_time: datetime, end_time: datetime) -> None:
    if start_time >= end_time:
        raise HTTPException(
            status_code=400,
            detail="Invalid time range: start_time must be before end_time",
        )

    if end_time - start_time > timedelta(days=MAX_RANGE_DAYS):
        raise HTTPException(
            status_code=400,
            detail=f"Invalid time range: maximum allowed range is {MAX_RANGE_DAYS} days",
        )


def _normalize_time_window(
    start_time: datetime, end_time: datetime
) -> tuple[datetime, datetime]:
    normalized_start = _to_utc_naive(start_time)
    normalized_end = _to_utc_naive(end_time)
    _validate_time_window(normalized_start, normalized_end)
    return normalized_start, normalized_end


def _window_filters(org_id: str, start: datetime, end: datetime) -> List[Any]:
    """Use the same half-open UTC window for reports, history and selectors."""
    return [
        DBDeployment.org_id == org_id,
        DBInferenceLog.created_at >= start,
        DBInferenceLog.created_at < end,
    ]


def _build_filters(
    org_id: str,
    start_time: datetime,
    end_time: datetime,
    deployment_id: str | None,
    model: str | None,
    ip_address: str | None,
    status: InsightsStatusFilter,
    deployment_type: InsightsDeploymentTypeFilter,
    request_id: str | None = None,
) -> List[Any]:
    conditions = _window_filters(org_id, start_time, end_time)

    if deployment_id:
        try:
            normalized_deployment_id = UUID(deployment_id)
        except ValueError as exc:
            raise HTTPException(
                status_code=400, detail="Invalid deployment_id"
            ) from exc
        conditions.append(DBInferenceLog.deployment_id == normalized_deployment_id)

    if model:
        conditions.append(DBInferenceLog.model == model)

    if ip_address and client_ip_logging_enabled():
        conditions.append(DBInferenceLog.ip_address == ip_address)

    if request_id:
        conditions.append(DBInferenceLog.request_id == request_id)

    if status == "success":
        conditions.append(DBInferenceLog.status_code < 400)
    elif status == "error":
        conditions.append(DBInferenceLog.status_code >= 400)

    if deployment_type != "all":
        conditions.append(DBDeployment.model_type == deployment_type)

    return conditions


def _to_float(value: Any) -> float:
    return float(value) if value is not None else 0.0


def _to_int(value: Any) -> int:
    return int(value) if value is not None else 0


def _latency_expr():
    """Total request duration. Recorded for every request, streaming or not."""
    return DBInferenceLog.latency_ms


def _ttft_expr():
    """Time to first token, which only a streaming request has.

    Averaged over the rows that have one rather than filled in from latency.
    TTFT is a fraction of a request's duration, so mixing the two produces a
    number that moves with the streaming share of traffic instead of with
    performance.
    """
    return DBInferenceLog.ttft_ms


def _ttft_sample():
    """Count measured first tokens on successful streams only."""
    log = DBInferenceLog
    return and_(
        log.status_code.between(200, 399),
        log.is_streaming.is_(True),
        log.ttft_ms >= 0,
        log.latency_ms.is_(None) | (log.latency_ms >= log.ttft_ms),
    )


def _decode_sample():
    log = DBInferenceLog
    return and_(
        _ttft_sample(),
        log.completion_tokens > 1,
        log.latency_ms > log.ttft_ms,
    )


def _decode_tokens():
    # Cast before the arithmetic so long responses cannot overflow INT4.
    return cast(DBInferenceLog.completion_tokens, Float) - 1


def _decode_ms():
    return cast(DBInferenceLog.latency_ms, Float) - DBInferenceLog.ttft_ms


def _decode_rate():
    return _decode_tokens() * 1000.0 / func.nullif(_decode_ms(), 0)


def _stream_metrics(selected):
    """Shared coverage, failure counts and per-stream percentiles."""
    log = DBInferenceLog
    measured = selected & _ttft_sample()
    decoded = selected & _decode_sample()
    # Time per output token is a per-stream average after the first token.
    # The gateway cannot observe the gaps between individual generated tokens.
    tpot = _decode_ms() / func.nullif(_decode_tokens(), 0)
    return (
        func.count()
        .filter(selected, log.is_streaming.is_(True))
        .label("streaming_requests"),
        func.count()
        .filter(selected, log.status_code.between(500, 599))
        .label("server_errors"),
        func.count()
        .filter(selected, log.status_code == 429)
        .label("rate_limited_requests"),
        func.count(log.ttft_ms).filter(measured).label("ttft_samples"),
        func.count()
        .filter(measured, log.ttft_ms <= settings.target_first_token_ms)
        .label("on_time_streams"),
        func.percentile_cont(0.95)
        .within_group(log.ttft_ms)
        .filter(measured)
        .label("p95_ttft_ms"),
        func.count().filter(decoded).label("decode_samples"),
        func.percentile_cont(0.95)
        .within_group(tpot)
        .filter(decoded)
        .label("p95_tpot_ms"),
    )


def _avg_decode_rate():
    """Mean output rate after the first token, measured at the gateway."""
    return (
        func.avg(_decode_rate())
        .filter(_decode_sample())
        .label("avg_decode_tokens_per_second")
    )


def _service_targets(on_time_streams: int) -> ServiceTargets:
    return ServiceTargets(
        success_pct=settings.target_success_pct,
        first_token_ms=settings.target_first_token_ms,
        first_token_pct=settings.target_first_token_pct,
        on_time_streams=on_time_streams,
    )


@router.get("/performance", response_model=InsightsPerformanceResponse)
async def get_insights_performance(
    request: Request,
    minutes: Annotated[
        int, Query(description="Window in minutes (15, 60 or 1440)")
    ] = 60,
    model: Annotated[str | None, Query(min_length=1)] = None,
    db: AsyncSession = Depends(aggregate_report, scope="function"),
):
    """Return occupied intervals and the active models in the same UTC window."""
    user_ctx = get_current_user_context(request)
    authz_service.require_permission(user_ctx, PermissionEnum.DEPLOYMENT_LIST)
    if not user_ctx.org_id:
        raise HTTPException(
            status_code=400, detail="Action requires organization context"
        )

    seconds = PERFORMANCE_INTERVAL_SECONDS.get(minutes)
    if seconds is None:
        raise HTTPException(status_code=422, detail="Choose 15, 60 or 1440 minutes")
    end = utcnow_naive()
    start = end - timedelta(minutes=minutes)
    log = DBInferenceLog
    bucket_start = func.date_bin(
        timedelta(seconds=seconds), log.created_at, start
    ).label("bucket_start")

    # Filter the measurements, leaving the model picker independent of the
    # selection. Both use one read of the same tenant and half-open window.
    selected = log.model == model if model is not None else true()
    stmt = (
        select(
            bucket_start,
            array_agg(log.model.distinct())[1:500].label("models"),
            func.count().filter(selected).label("requests"),
            func.count()
            .filter(selected, log.status_code >= 400)
            .label("failed_requests"),
            *_stream_metrics(selected),
            func.percentile_cont(0.5)
            .within_group(_decode_rate())
            .filter(selected, _decode_sample())
            .label("p50_decode_tokens_per_second"),
            func.coalesce(func.sum(log.prompt_tokens).filter(selected), 0).label(
                "prompt_tokens"
            ),
            func.coalesce(func.sum(log.completion_tokens).filter(selected), 0).label(
                "completion_tokens"
            ),
        )
        .select_from(log)
        .join(DBDeployment, log.deployment_id == DBDeployment.id)
        .where(*_window_filters(user_ctx.org_id, start, end))
        # ROLLUP computes whole-window percentiles from the original samples.
        # Its final row has a null timestamp, even when the window is empty.
        .group_by(func.rollup(bucket_start))
        .order_by(bucket_start.asc().nulls_last())
    )
    *rows, overall = (await db.execute(stmt)).all()
    buckets = [
        InsightsPerformanceBucket.model_validate(row, from_attributes=True)
        for row in rows
        if row.requests
    ]
    return InsightsPerformanceResponse(
        start_time=start,
        end_time=end,
        interval_seconds=seconds,
        models=sorted(name for name in (overall.models or []) if name),
        targets=_service_targets(overall.on_time_streams),
        p95_ttft_ms=overall.p95_ttft_ms,
        p95_tpot_ms=overall.p95_tpot_ms,
        p50_decode_tokens_per_second=overall.p50_decode_tokens_per_second,
        buckets=buckets,
    )


@router.get("/summary", response_model=InsightsSummaryResponse)
async def get_insights_summary(
    request: Request,
    start_time: datetime = Query(..., description="Start datetime (ISO-8601)"),
    end_time: datetime = Query(..., description="End datetime (ISO-8601)"),
    deployment_id: str | None = Query(None),
    model: str | None = Query(None),
    ip_address: str | None = Query(None),
    status: InsightsStatusFilter = Query("all"),
    deployment_type: InsightsDeploymentTypeFilter = Query("all"),
    include_samples: bool = False,
    db: AsyncSession = Depends(aggregate_report, scope="function"),
):
    user_ctx = get_current_user_context(request)
    authz_service.require_permission(user_ctx, PermissionEnum.DEPLOYMENT_LIST)

    if not user_ctx.org_id:
        raise HTTPException(
            status_code=400, detail="Action requires organization context"
        )

    normalized_start, normalized_end = _normalize_time_window(start_time, end_time)
    filters = _build_filters(
        user_ctx.org_id,
        normalized_start,
        normalized_end,
        deployment_id,
        model,
        ip_address,
        status,
        deployment_type,
    )

    success_condition = DBInferenceLog.status_code < 400
    failed_condition = DBInferenceLog.status_code >= 400

    summary_stmt = (
        select(
            func.count(DBInferenceLog.id).label("requests"),
            func.count(DBInferenceLog.id)
            .filter(success_condition)
            .label("successful_requests"),
            func.count(DBInferenceLog.id)
            .filter(failed_condition)
            .label("failed_requests"),
            func.coalesce(func.sum(DBInferenceLog.prompt_tokens), 0).label(
                "prompt_tokens"
            ),
            func.coalesce(func.sum(DBInferenceLog.completion_tokens), 0).label(
                "completion_tokens"
            ),
            func.coalesce(func.sum(DBInferenceLog.total_tokens), 0).label(
                "total_tokens"
            ),
            func.avg(_latency_expr())
            .filter(_latency_expr().isnot(None))
            .label("avg_latency_ms"),
            func.avg(_ttft_expr()).filter(_ttft_sample()).label("avg_ttft_ms"),
            func.count(_latency_expr()).label("latency_samples"),
            *_stream_metrics(true()),
            func.avg(DBInferenceLog.tokens_per_second)
            .filter(DBInferenceLog.tokens_per_second.isnot(None))
            .label("avg_tokens_per_second"),
            _avg_decode_rate(),
        )
        .select_from(DBInferenceLog)
        .join(DBDeployment, DBInferenceLog.deployment_id == DBDeployment.id)
        .where(*filters)
    )

    summary_result = await db.execute(summary_stmt)
    summary = summary_result.first()

    requests = _to_int(summary.requests)
    successful_requests = _to_int(summary.successful_requests)
    failed_requests = _to_int(summary.failed_requests)
    prompt_tokens = _to_int(summary.prompt_tokens)
    completion_tokens = _to_int(summary.completion_tokens)
    total_tokens = _to_int(summary.total_tokens)
    avg_latency = _to_float(summary.avg_latency_ms)
    avg_ttft = _to_float(getattr(summary, "avg_ttft_ms", 0.0))
    latency_samples = _to_int(getattr(summary, "latency_samples", 0))
    ttft_samples = _to_int(getattr(summary, "ttft_samples", 0))
    avg_tokens_per_second = _to_float(getattr(summary, "avg_tokens_per_second", 0.0))

    success_rate = (successful_requests / requests * 100.0) if requests > 0 else 0.0
    # Use elapsed wall time so overlapping requests and idle periods count.
    window_seconds = (normalized_end - normalized_start).total_seconds()

    recent = []
    if include_samples and latency_samples:
        # Same organization, filters and read-only report budget as the totals.
        # Fetch only timings. Loading entire log rows would also read payloads.
        timings = await db.scalars(
            select(DBInferenceLog.latency_ms)
            .join(DBDeployment, DBInferenceLog.deployment_id == DBDeployment.id)
            .where(*filters, DBInferenceLog.latency_ms.isnot(None))
            .order_by(DBInferenceLog.created_at.desc(), DBInferenceLog.id.desc())
            .limit(48)
        )
        recent = list(reversed(timings.all()))

    return InsightsSummaryResponse(
        targets=_service_targets(_to_int(getattr(summary, "on_time_streams", 0))),
        recent_latency_ms=recent,
        totals=InsightsTotals(
            requests=requests,
            successful_requests=successful_requests,
            failed_requests=failed_requests,
            streaming_requests=_to_int(getattr(summary, "streaming_requests", 0)),
            server_errors=_to_int(getattr(summary, "server_errors", 0)),
            rate_limited_requests=_to_int(getattr(summary, "rate_limited_requests", 0)),
            success_rate=success_rate,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            total_tokens=total_tokens,
        ),
        latency_ms=InsightsLatency(avg=avg_latency, samples=latency_samples),
        ttft_ms=InsightsFirstToken(
            avg=avg_ttft,
            samples=ttft_samples,
            p95=getattr(summary, "p95_ttft_ms", None),
        ),
        throughput=InsightsThroughput(
            requests_per_minute=requests * 60 / window_seconds,
            tokens_per_second=completion_tokens / window_seconds,
            p95_tpot_ms=getattr(summary, "p95_tpot_ms", None),
            avg_tokens_per_second=avg_tokens_per_second,
            avg_decode_tokens_per_second=getattr(
                summary, "avg_decode_tokens_per_second", None
            ),
            decode_samples=_to_int(getattr(summary, "decode_samples", 0)),
        ),
    )


@router.get("/timeseries", response_model=InsightsTimeseriesResponse)
async def get_insights_timeseries(
    request: Request,
    start_time: datetime = Query(..., description="Start datetime (ISO-8601)"),
    end_time: datetime = Query(..., description="End datetime (ISO-8601)"),
    deployment_id: str | None = Query(None),
    model: str | None = Query(None),
    ip_address: str | None = Query(None),
    status: InsightsStatusFilter = Query("all"),
    deployment_type: InsightsDeploymentTypeFilter = Query("all"),
    granularity: InsightsGranularity = Query("day"),
    db: AsyncSession = Depends(aggregate_report, scope="function"),
):
    user_ctx = get_current_user_context(request)
    authz_service.require_permission(user_ctx, PermissionEnum.DEPLOYMENT_LIST)

    if not user_ctx.org_id:
        raise HTTPException(
            status_code=400, detail="Action requires organization context"
        )

    normalized_start, normalized_end = _normalize_time_window(start_time, end_time)
    filters = _build_filters(
        user_ctx.org_id,
        normalized_start,
        normalized_end,
        deployment_id,
        model,
        ip_address,
        status,
        deployment_type,
    )

    success_condition = DBInferenceLog.status_code < 400
    failed_condition = DBInferenceLog.status_code >= 400
    bucket_start = func.date_trunc(granularity, DBInferenceLog.created_at).label(
        "bucket_start"
    )

    timeseries_stmt = (
        select(
            bucket_start,
            func.count(DBInferenceLog.id).label("requests"),
            func.count(DBInferenceLog.id)
            .filter(failed_condition)
            .label("failed_requests"),
            func.coalesce(func.sum(DBInferenceLog.prompt_tokens), 0).label(
                "prompt_tokens"
            ),
            func.coalesce(func.sum(DBInferenceLog.completion_tokens), 0).label(
                "completion_tokens"
            ),
            func.coalesce(func.sum(DBInferenceLog.total_tokens), 0).label(
                "total_tokens"
            ),
            func.avg(_latency_expr())
            .filter(_latency_expr().isnot(None))
            .label("avg_latency_ms"),
            func.avg(_ttft_expr()).filter(_ttft_sample()).label("avg_ttft_ms"),
            _avg_decode_rate(),
            func.count(DBInferenceLog.id)
            .filter(success_condition)
            .label("successful_requests"),
        )
        .select_from(DBInferenceLog)
        .join(DBDeployment, DBInferenceLog.deployment_id == DBDeployment.id)
        .where(*filters)
        .group_by(bucket_start)
        .order_by(bucket_start.asc())
    )

    timeseries_result = await db.execute(timeseries_stmt)
    rows = timeseries_result.all()

    buckets: List[InsightsTimeseriesBucket] = []
    for row in rows:
        row_requests = _to_int(row.requests)
        row_failed = _to_int(row.failed_requests)
        row_success = _to_int(row.successful_requests)
        row_success_rate = (
            (row_success / row_requests * 100.0) if row_requests > 0 else 0.0
        )
        buckets.append(
            InsightsTimeseriesBucket(
                bucket_start=row.bucket_start,
                requests=row_requests,
                failed_requests=row_failed,
                success_rate=row_success_rate,
                prompt_tokens=_to_int(row.prompt_tokens),
                completion_tokens=_to_int(row.completion_tokens),
                total_tokens=_to_int(row.total_tokens),
                avg_latency_ms=_to_float(row.avg_latency_ms),
                avg_decode_tokens_per_second=getattr(
                    row, "avg_decode_tokens_per_second", None
                ),
                # Deliberately not _to_float: None here means nothing
                # streamed in this bucket, which is not the same as 0 ms.
                avg_ttft_ms=(
                    float(row.avg_ttft_ms)
                    if getattr(row, "avg_ttft_ms", None) is not None
                    else None
                ),
            )
        )

    return InsightsTimeseriesResponse(granularity=granularity, buckets=buckets)


@router.get("/top-ips", response_model=InsightsTopIpsResponse)
async def get_insights_top_ips(
    request: Request,
    start_time: datetime = Query(..., description="Start datetime (ISO-8601)"),
    end_time: datetime = Query(..., description="End datetime (ISO-8601)"),
    deployment_id: str | None = Query(None),
    model: str | None = Query(None),
    ip_address: str | None = Query(None),
    status: InsightsStatusFilter = Query("all"),
    deployment_type: InsightsDeploymentTypeFilter = Query("all"),
    limit: int = Query(12, ge=1, le=100),
    db: AsyncSession = Depends(detail_report, scope="function"),
):
    user_ctx = get_current_user_context(request)
    authz_service.require_permission(user_ctx, PermissionEnum.DEPLOYMENT_LIST)

    if not user_ctx.org_id:
        raise HTTPException(
            status_code=400, detail="Action requires organization context"
        )

    normalized_start, normalized_end = _normalize_time_window(start_time, end_time)
    filters = _build_filters(
        user_ctx.org_id,
        normalized_start,
        normalized_end,
        deployment_id,
        model,
        ip_address,
        status,
        deployment_type,
    )

    if not client_ip_logging_enabled():
        return InsightsTopIpsResponse()

    success_condition = DBInferenceLog.status_code < 400

    # Ensure we filter out empty IPs
    ip_filters = list(filters)
    ip_filters.append(DBInferenceLog.ip_address.isnot(None))
    ip_filters.append(DBInferenceLog.ip_address != "")

    top_ips_stmt = (
        select(
            DBInferenceLog.ip_address,
            func.count(DBInferenceLog.id).label("requests"),
            func.count(DBInferenceLog.id)
            .filter(success_condition)
            .label("successful_requests"),
            func.coalesce(func.sum(DBInferenceLog.total_tokens), 0).label(
                "total_tokens"
            ),
        )
        .select_from(DBInferenceLog)
        .join(DBDeployment, DBInferenceLog.deployment_id == DBDeployment.id)
        .where(*ip_filters)
        .group_by(DBInferenceLog.ip_address)
        .order_by(func.count(DBInferenceLog.id).desc())
        .limit(limit)
    )

    result = await db.execute(top_ips_stmt)
    rows = result.all()

    items = []
    for row in rows:
        requests = _to_int(row.requests)
        successful_requests = _to_int(row.successful_requests)
        success_rate = (successful_requests / requests * 100.0) if requests > 0 else 0.0

        items.append(
            InsightsTopIp(
                ip_address=row.ip_address,
                requests=requests,
                success_rate=success_rate,
                total_tokens=_to_int(row.total_tokens),
            )
        )

    return InsightsTopIpsResponse(items=items)


@router.get("/top-models", response_model=InsightsTopModelsResponse)
async def get_insights_top_models(
    request: Request,
    start_time: datetime = Query(..., description="Start datetime (ISO-8601)"),
    end_time: datetime = Query(..., description="End datetime (ISO-8601)"),
    deployment_id: str | None = Query(None),
    model: str | None = Query(None),
    ip_address: str | None = Query(None),
    status: InsightsStatusFilter = Query("all"),
    deployment_type: InsightsDeploymentTypeFilter = Query("all"),
    limit: int = Query(10, ge=1, le=50),
    db: AsyncSession = Depends(aggregate_report, scope="function"),
):
    user_ctx = get_current_user_context(request)
    authz_service.require_permission(user_ctx, PermissionEnum.DEPLOYMENT_LIST)

    if not user_ctx.org_id:
        raise HTTPException(
            status_code=400, detail="Action requires organization context"
        )

    normalized_start, normalized_end = _normalize_time_window(start_time, end_time)
    filters = _build_filters(
        user_ctx.org_id,
        normalized_start,
        normalized_end,
        deployment_id,
        model,
        ip_address,
        status,
        deployment_type,
    )

    success_condition = DBInferenceLog.status_code < 400

    top_models_stmt = (
        select(
            DBInferenceLog.model,
            func.count(DBInferenceLog.id).label("requests"),
            func.count(DBInferenceLog.id)
            .filter(success_condition)
            .label("successful_requests"),
            func.coalesce(func.sum(DBInferenceLog.total_tokens), 0).label(
                "total_tokens"
            ),
        )
        .select_from(DBInferenceLog)
        .join(DBDeployment, DBInferenceLog.deployment_id == DBDeployment.id)
        .where(*filters)
        .group_by(DBInferenceLog.model)
        .order_by(func.count(DBInferenceLog.id).desc())
        .limit(limit)
    )

    result = await db.execute(top_models_stmt)
    rows = result.all()

    items = []
    for row in rows:
        requests = _to_int(row.requests)
        successful_requests = _to_int(row.successful_requests)
        success_rate = (successful_requests / requests * 100.0) if requests > 0 else 0.0

        items.append(
            InsightsTopModel(
                model=row.model,
                requests=requests,
                success_rate=success_rate,
                total_tokens=_to_int(row.total_tokens),
            )
        )

    return InsightsTopModelsResponse(items=items)


@router.get("/logs", response_model=InsightsLogsResponse)
async def get_insights_logs(
    request: Request,
    start_time: datetime = Query(..., description="Start datetime (ISO-8601)"),
    end_time: datetime = Query(..., description="End datetime (ISO-8601)"),
    deployment_id: str | None = Query(None),
    model: str | None = Query(None),
    ip_address: str | None = Query(None),
    request_id: str | None = Query(None, max_length=128),
    status: InsightsStatusFilter = Query("all"),
    deployment_type: InsightsDeploymentTypeFilter = Query("all"),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    db: AsyncSession = Depends(detail_report, scope="function"),
):
    user_ctx = get_current_user_context(request)
    authz_service.require_permission(user_ctx, PermissionEnum.DEPLOYMENT_LIST)

    if not user_ctx.org_id:
        raise HTTPException(
            status_code=400, detail="Action requires organization context"
        )

    normalized_start, normalized_end = _normalize_time_window(start_time, end_time)
    filters = _build_filters(
        user_ctx.org_id,
        normalized_start,
        normalized_end,
        deployment_id,
        model,
        ip_address,
        status,
        deployment_type,
        request_id=request_id,
    )

    clamped_limit = min(max(limit, 1), 200)

    count_stmt = (
        select(func.count(DBInferenceLog.id))
        .select_from(DBInferenceLog)
        .join(DBDeployment, DBInferenceLog.deployment_id == DBDeployment.id)
        .where(*filters)
    )
    total_result = await db.execute(count_stmt)
    total = _to_int(total_result.scalar())

    logs_stmt = (
        DBInferenceLog.select_for_reporting()
        .join(DBDeployment, DBInferenceLog.deployment_id == DBDeployment.id)
        .where(*filters)
        # A batch can have many rows with the same creation timestamp.
        .order_by(DBInferenceLog.created_at.desc(), DBInferenceLog.id.desc())
        .limit(clamped_limit)
        .offset(offset)
    )
    logs_result = await db.execute(logs_stmt)
    logs = logs_result.scalars().all()

    return InsightsLogsResponse(
        items=logs,
        pagination=InsightsPagination(limit=clamped_limit, offset=offset, total=total),
    )


@router.get("/filters", response_model=InsightsFiltersResponse)
async def get_insights_filters(
    request: Request,
    start_time: datetime = Query(..., description="Start datetime (ISO-8601)"),
    end_time: datetime = Query(..., description="End datetime (ISO-8601)"),
    deployment_type: InsightsDeploymentTypeFilter = Query("all"),
    db: AsyncSession = Depends(detail_report, scope="function"),
):
    user_ctx = get_current_user_context(request)
    authz_service.require_permission(user_ctx, PermissionEnum.DEPLOYMENT_LIST)

    if not user_ctx.org_id:
        raise HTTPException(
            status_code=400, detail="Action requires organization context"
        )

    normalized_start, normalized_end = _normalize_time_window(start_time, end_time)

    deployment_conditions = [DBDeployment.org_id == user_ctx.org_id]
    if deployment_type != "all":
        deployment_conditions.append(DBDeployment.model_type == deployment_type)

    deployments_stmt = (
        select(DBDeployment.id, DBDeployment.model_name, DBDeployment.model_type)
        .where(*deployment_conditions)
        .order_by(DBDeployment.model_name.asc())
    )
    deployments_result = await db.execute(deployments_stmt)
    deployments = [
        InsightsDeploymentFilterOption(
            id=str(row.id),
            model_name=row.model_name,
            model_type=row.model_type,
        )
        for row in deployments_result.all()
    ]

    log_conditions = _window_filters(user_ctx.org_id, normalized_start, normalized_end)
    if deployment_type != "all":
        log_conditions.append(DBDeployment.model_type == deployment_type)

    models_stmt = (
        select(DBInferenceLog.model)
        .select_from(DBInferenceLog)
        .join(DBDeployment, DBInferenceLog.deployment_id == DBDeployment.id)
        .where(*log_conditions)
        .distinct()
        .order_by(DBInferenceLog.model.asc())
        .limit(500)
    )
    models_result = await db.execute(models_stmt)
    models = [row.model for row in models_result.all() if row.model]

    if not client_ip_logging_enabled():
        return InsightsFiltersResponse(deployments=deployments, models=models)

    ip_conditions = list(log_conditions)
    ip_conditions.append(DBInferenceLog.ip_address.isnot(None))
    ip_conditions.append(DBInferenceLog.ip_address != "")

    ip_addresses_stmt = (
        select(DBInferenceLog.ip_address)
        .select_from(DBInferenceLog)
        .join(DBDeployment, DBInferenceLog.deployment_id == DBDeployment.id)
        .where(*ip_conditions)
        .distinct()
        .order_by(DBInferenceLog.ip_address.asc())
        .limit(1000)
    )
    ip_addresses_result = await db.execute(ip_addresses_stmt)
    ip_addresses = [
        row.ip_address for row in ip_addresses_result.all() if row.ip_address
    ]

    return InsightsFiltersResponse(
        client_ip_logging=True,
        deployments=deployments,
        models=models,
        ip_addresses=ip_addresses,
        status_options=["all", "success", "error"],
        deployment_types=["all", "inference", "embedding"],
    )
