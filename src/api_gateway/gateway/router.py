"""
API Gateway router for inference endpoints.
Handles request routing to the orchestration layer.
"""

from typing import Dict, Optional

from api_gateway.db.database import get_db
from common.inference_privacy import inference_client_ip
from fastapi import (
    APIRouter,
    Depends,
    HTTPException,
    Request,
    status,
    BackgroundTasks,
    Query,
)
from api_gateway.models import (
    ModelInfo,
    ModelsListResponse,
)
from api_gateway.rbac.router import router as auth_router
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select
from api_gateway.db.models import Deployment, Organization

from api_gateway.gateway.rate_limiter import rate_limiter
from api_gateway.gateway.http_client import gateway_http_client
from api_gateway.security.encryption import LogEncryption
from api_gateway.config import settings
import httpx
import asyncio
import cachetools


import logging

logger = logging.getLogger(__name__)

encryption_service = None
encryption_available = False

if settings.log_encryption_key:
    try:
        encryption_service = LogEncryption(settings.log_encryption_key)
        encryption_available = True
    except Exception as e:
        logger.critical(f"Failed to initialize log encryption: {e}")
        raise RuntimeError(
            f"Log encryption key provided but initialization failed: {e}"
        )
elif settings.is_production:
    logger.warning(
        "LOG_ENCRYPTION_KEY is unset. Request payloads will be omitted from inference logs."
    )

router = APIRouter(prefix="/internal", tags=["Internal Inference"])
router.include_router(auth_router)


# --- Policy Engine: Internal Endpoints ---
from api_gateway.policy.engine import policy_engine
from api_gateway.policy.replicas import worker_replicas
from pydantic import BaseModel


class QuotaCheckRequest(BaseModel):
    user_id: str
    model: str = "default"


class UsageTrackRequest(BaseModel):
    user_id: str
    model: str
    usage: Dict[str, int]  # prompt_tokens, completion_tokens, total_tokens


@router.post("/policy/check_quota")
async def check_user_quota(
    request: QuotaCheckRequest, db: AsyncSession = Depends(get_db)
):
    """
    Check if user has sufficient quota.
    Raises 429 if exceeded.
    """
    await policy_engine.check_quota(db, request.user_id, request.model)
    return {"status": "ok", "message": "Quota within limits"}


@router.post("/policy/track_usage")
async def track_user_usage(
    request: UsageTrackRequest,
    background_tasks: BackgroundTasks,
    db: AsyncSession = Depends(get_db),
):
    """
    Increment user usage stats.
    Uses Redis for real-time tracking and background task for Postgres persistence.
    """
    # 1. Immediate Redis update for quota enforcement
    await policy_engine.increment_redis_only(
        db, request.user_id, request.model, request.usage
    )

    # 2. Background DB persistence
    background_tasks.add_task(
        policy_engine.persist_usage_db,
        db,
        request.user_id,
        request.model,
        request.usage,
    )

    return {"status": "ok", "message": "Usage tracking initiated"}


# --- Inference Logging ---
import uuid

from api_gateway.db.models import InferenceLog
from api_gateway.models import InferenceLogCreate


def prepare_inference_log(log_data: InferenceLogCreate, log_id: str) -> InferenceLog:
    """Prepare the same redacted row for single and bulk writes."""
    fields = log_data.model_dump(exclude={"request_payload"})
    fields["ip_address"] = inference_client_ip(fields["ip_address"])
    payload = None
    if log_data.request_payload and encryption_available and encryption_service:
        payload = {
            "encrypted": True,
            "ciphertext": encryption_service.encrypt(log_data.request_payload),
        }
    # Never downgrade to plaintext when the encryption key is unavailable.
    return InferenceLog(id=log_id, request_payload=payload, **fields)


async def enforce_payload_preference(db: AsyncSession, rows: list[InferenceLog]) -> None:
    """Discard cached opt-ins revoked while a request streamed or waited in a batch."""
    deployment_ids = {row.deployment_id for row in rows if row.request_payload}
    if not deployment_ids:
        return
    # Resolve ownership from the stored deployment. One query per batch, and
    # no additional database work for the default metadata-only path.
    allowed = await db.scalars(
        select(Deployment.id)
        .join(Organization, Deployment.org_id == Organization.id)
        .where(Deployment.id.in_(deployment_ids), Organization.log_payloads.is_(True))
    )
    enabled = {str(deployment_id) for deployment_id in allowed}
    for row in rows:
        if row.request_payload and str(row.deployment_id) not in enabled:
            row.request_payload = None


async def _persist_log_background(log_data: InferenceLogCreate, log_id: str):
    """Split services use an independent session after the HTTP response."""
    from api_gateway.db.database import AsyncSessionLocal

    try:
        async with AsyncSessionLocal() as db:
            row = prepare_inference_log(log_data, log_id)
            await enforce_payload_preference(db, [row])
            db.add(row)
            await db.commit()
    except Exception as exc:
        logger.error("Inference log %s was not persisted (%s)", log_id, type(exc).__name__)


@router.post("/logs/create")
async def create_inference_log(
    log_data: InferenceLogCreate,
    background_tasks: BackgroundTasks,
):
    """
    Create an inference log entry.
    Offloaded to background task for performance.
    """
    log_id = str(uuid.uuid4())
    background_tasks.add_task(_persist_log_background, log_data, log_id)
    return {"status": "ok", "log_id": log_id}


# In-memory cache for models list (30s TTL)
models_cache = cachetools.TTLCache(maxsize=100, ttl=30)


def _health_check_headers(d: Deployment) -> dict:
    """Auth header for a deployment's health check, or none if it has no key.

    There is deliberately no fallback to `settings.internal_api_key`. That key
    only authenticates routes under `/internal/`, so it could never authorise a
    health check anyway, and the endpoint is chosen by whoever created the
    deployment — sending it there hands the platform's service credential to
    them.
    """
    # configuration is automatically decrypted JSON from EncryptedJSON column
    config = d.configuration or {}
    provider_key = (
        config.get("api_key") or config.get("key") or config.get("token")
    )
    if not provider_key:
        logger.warning(
            "Deployment %s has no api_key in its configuration; "
            "health-checking %s without authentication",
            d.id, d.endpoint,
        )
        return {}
    return {"Authorization": f"Bearer {provider_key}"}


@router.get("/models", response_model=ModelsListResponse)
async def list_models(
    request: Request,
    skip: int = Query(0, ge=0, description="Number of models to skip"),
    limit: int = Query(
        50, ge=1, le=100, description="Maximum number of models to return"
    ),
    db: AsyncSession = Depends(get_db),
):
    """
    List available models with pagination.
    """
    # 1. Validate API Key
    auth_header = request.headers.get("Authorization")
    has_bearer = bool(auth_header and auth_header.startswith("Bearer "))
    key_record = (
        await policy_engine.verify_api_key(db, auth_header.split(" ")[1])
        if has_bearer else None
    )

    # Every caller reaches this route through the inference service, so the
    # peer address is shared; a valid key is what tells callers apart.
    await rate_limiter.check_rate_limit(
        request, key=f"apikey:{key_record.id}" if key_record else None
    )

    if not has_bearer:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing or invalid Authorization header",
            headers={"WWW-Authenticate": "Bearer"},
        )

    if not key_record:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid API Key",
            headers={"WWW-Authenticate": "Bearer"},
        )

    # Without this the query below becomes `org_id IS NULL`, handing a key
    # with no organization every orgless deployment. The management endpoint
    # returns nothing in this case; match it.
    if not key_record.org_id:
        return ModelsListResponse(data=[])

    # Check cache after authentication (include org_id to avoid cross-org leaks)
    bound_id = key_record.deployment_id
    cache_key = (key_record.org_id, bound_id, skip, limit)
    if cache_key in models_cache:
        return models_cache[cache_key]

    # Get this org's models from the database (real deployments) with
    # pagination. Only return models in a 'running' state (READY or RUNNING).
    query = select(Deployment).where(
        (Deployment.org_id == key_record.org_id)
        & Deployment.auto_replica_parent_id.is_(None)
        & (Deployment.state.in_(["RUNNING", "READY", "ready"]))
    )
    if bound_id:
        query = query.where(Deployment.id == bound_id)
    result = await db.execute(query.order_by(Deployment.id).offset(skip).limit(limit))
    all_deployments = result.scalars().all()

    async def check_health(
        client: httpx.AsyncClient, d: Deployment
    ) -> Optional[Deployment]:
        # Orchestration owns pooled readiness. A probe using the deployment
        # credential cannot authenticate to a worker's pool proxy and a
        # single parent endpoint says nothing about its serving replicas.
        if d.pool_id or d.engine not in {"vllm", "vllm-omni", "ollama", "triton"}:
            return d

        if (
            not d.endpoint
            or not d.endpoint.startswith(("http://", "https://"))
        ):
            return None

        try:
            headers = _health_check_headers(d)

            base = d.endpoint.rstrip("/").removesuffix("/v1")
            health_url = f"{base}/v1/models"
            resp = await client.get(health_url, headers=headers, timeout=5.0)

            # Validate status code AND that response is valid JSON
            if resp.status_code == 200:
                try:
                    data = resp.json()
                    if isinstance(data, dict):
                        return d
                    else:
                        logger.warning(
                            f"Health check failed for {d.model_name}: Response is JSON but not a dictionary"
                        )
                except Exception:
                    logger.warning(
                        f"Health check failed for {d.model_name}: Invalid JSON response"
                    )
            else:
                logger.warning(
                    f"Health check failed for {d.model_name}: Status {resp.status_code}"
                )
        except Exception as e:
            logger.warning(
                "Health check failed for deployment %s (%s)", d.id, type(e).__name__
            )

        return None

    # Run health checks in parallel with bounded concurrency
    _health_semaphore = asyncio.Semaphore(10)

    async def _bounded_check(client, d):
        async with _health_semaphore:
            return await check_health(client, d)

    # Deployment endpoints are third-party hosts: use the client that carries
    # no internal API key.
    client = gateway_http_client.get_proxy_client()
    health_results = await asyncio.gather(
        *(_bounded_check(client, d) for d in all_deployments), return_exceptions=True
    )

    deployments = [
        d for d in health_results if isinstance(d, Deployment) and d is not None
    ]

    mock_models = [
        ModelInfo(
            id=str(d.model_name),
            model_name=str(d.model_name),
            created=int(d.created_at.timestamp()) if d.created_at is not None else 0,
            owned_by=str(d.org_id) if d.org_id is not None else "system",
            description=f"Model deployment for {d.model_name} ({d.engine})",
        )
        for d in deployments
    ]

    response = ModelsListResponse(data=mock_models)

    # Cache the response
    models_cache[cache_key] = response

    return response


# NEW: Context Resolution for Inference Gateway
from api_gateway.db.database import get_db
from fastapi import Depends
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession


class ResolveContextRequest(BaseModel):
    api_key: str
    model: str
    model_type: str = "inference"
    sandbox: bool = False


from typing import Dict


class ResolveContextResponse(BaseModel):
    valid: bool
    error: Optional[str] = None
    reason: Optional[str] = None
    deployment: Optional[Dict] = None
    rate_limit_config: Optional[Dict] = None
    user_id_context: Optional[str] = None
    org_id: Optional[str] = None
    log_payloads: bool = False


@router.post("/context/resolve", response_model=ResolveContextResponse)
async def resolve_inference_context(
    request: ResolveContextRequest, db: AsyncSession = Depends(get_db)
):
    """
    Resolve inference context from API Key and Model.
    Used by Inference Gateway to fetch config.
    """
    # Delegate to Policy Engine
    result = await policy_engine.resolve_context(
        db, request.api_key, request.model, request.model_type, request.sandbox
    )

    if not result["valid"]:
        return ResolveContextResponse(
            valid=False, error=result["error"], reason=result.get("reason")
        )

    deployment = result["deployment"]
    config = result["config"]
    user_id_context = result["user_id_context"]

    return ResolveContextResponse(
        valid=True,
        deployment={
            "id": deployment["id"],
            "model_name": deployment["model_name"],
            "endpoint": deployment["endpoint"],
            "engine": deployment["engine"],
            "configuration": deployment["configuration"],
            "inference_model": deployment.get("inference_model"),
            # Pass the pool inference_token through to the inference data plane
            # so it can auth to a worker-hosted deploy's :8080 proxy. This is
            # the internal resolve channel (internal-API-key gated), never the
            # dashboard-facing deployment API.
            "inference_token": deployment.get("inference_token"),
            "pool_id": deployment.get("pool_id"),
            "worker_replicas": await worker_replicas(db, deployment),
        },
        rate_limit_config=config.get("rate_limit"),
        user_id_context=user_id_context,
        org_id=deployment["org_id"],
        log_payloads=result.get("log_payloads") is True,
    )


@router.get("/config/provider")
async def get_provider_config_internal(request: Request):
    """
    Internal endpoint for sidecars to fetch masked provider config.
    Protected by Internal API Key (via middleware).
    Only returns non-sensitive configuration - secrets/keys are masked.
    """

    def mask_credentials(config: dict) -> dict:
        """Recursively mask sensitive fields in provider config."""
        if not isinstance(config, dict):
            return config

        masked = {}
        sensitive_keys = {
            "key",
            "api_key",
            "secret",
            "secret_access_key",
            "password",
            "mnemonic",
            "token",
            "credential",
        }

        for k, v in config.items():
            if k.lower() in sensitive_keys:
                if v and isinstance(v, str) and len(v) > 4:
                    masked[k] = v[:4] + "****"
                else:
                    masked[k] = "****"
            elif isinstance(v, dict):
                masked[k] = mask_credentials(v)
            elif isinstance(v, list):
                masked[k] = [
                    mask_credentials(item) if isinstance(item, dict) else item
                    for item in v
                ]
            else:
                masked[k] = v

        return masked

    providers = settings.providers.model_dump()
    masked_providers = mask_credentials(providers)

    return {"providers": masked_providers}


@router.get("/config/credentials")
async def get_provider_credentials_internal(request: Request):
    """
    Internal endpoint for sidecar services to fetch UNMASKED credentials.
    REQUIRES valid X-Internal-API-Key header - only for service-to-service auth.
    This endpoint should ONLY be called by trusted internal services.
    """
    # Double-check internal API key is present and valid
    api_key = request.headers.get("X-Internal-API-Key") or request.headers.get(
        "X-Internal-Key"
    )
    if not api_key or api_key != settings.internal_api_key:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Invalid or missing internal API key",
        )

    # Return unmasked credentials only to authenticated internal services
    return {"providers": settings.providers.model_dump()}
