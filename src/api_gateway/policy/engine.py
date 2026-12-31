import asyncio
import hashlib
import logging
from datetime import date
from functools import cached_property
from typing import Dict, Optional

import cachetools
from api_gateway.db.models import Usage as DBUsage
from fastapi import HTTPException, status
from api_gateway.models import UserContext
from sqlalchemy import func, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select

# Hardcoded Limits for MVP (TODO: Move to Policy/Plan configuration)
DEFAULT_DAILY_REQUEST_LIMIT = 1000
DEFAULT_DAILY_TOKEN_LIMIT = 100000

from typing import Any

from api_gateway.db.models import ApiKey as DBApiKey
from api_gateway.db.models import Deployment as DBDeployment
from api_gateway.db.models import Policy as DBPolicy
from api_gateway.db.models import Organization as DBOrganization
from api_gateway.rbac.auth import auth_service
from api_gateway.config import settings
from common.singleflight import SingleFlight


import redis.asyncio as redis

# Fix import path for common module
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent.parent.parent))
from common.circuit_breaker import circuit_breaker, CircuitBreakerError

logger = logging.getLogger(__name__)

logger = logging.getLogger(__name__)


class PolicyEngine:
    def __init__(self):
        # The sandbox and API-key checks are distinct authorization paths.
        # TTL=10 seconds to ensure reasonably fresh configs/keys while offloading DB
        # Reduced from 60s to handle real-time setting changes better
        self.context_cache = cachetools.TTLCache(maxsize=2000, ttl=10)

        # Cache for Org ID lookups from API Key ID: Key=api_key_id, Value=org_id
        self.org_id_cache = cachetools.TTLCache(maxsize=5000, ttl=300)

        # Cache for Quota Policies: Key=org_id, Value=PolicyConfigDict
        self.quota_policy_cache = cachetools.TTLCache(maxsize=2000, ttl=60)

        # Lock to protect TTLCache instances from concurrent async access
        self._cache_lock = asyncio.Lock()

        # Redis Client for Quotas (shared pool)
        from api_gateway.gateway.redis_pool import get_redis_client
        self.redis = get_redis_client()

    @cached_property
    def _key_checks(self):
        workers = settings.api_key_verify_concurrency
        return asyncio.Semaphore(workers), SingleFlight(limit=workers * 8)

    async def verify_api_key(
        self, db: AsyncSession, api_key: str
    ) -> Optional[DBApiKey]:
        """
        Verify if an API key is valid. Returns the key record if valid, None otherwise.
        """
        if not api_key:
            return None

        # Optimistic lookup by prefix
        prefix = api_key[:6] + "..."
        # Revoking a key only clears is_active, so the lookup must check it.
        stmt = select(DBApiKey).where(
            (DBApiKey.prefix == prefix) & DBApiKey.is_active.is_(True)
        )
        result = await db.execute(stmt)
        candidates = result.scalars().all()

        # Each request checks current active rows in its own session. Share
        # only an in-progress bcrypt result for this exact key/hash pair.
        slots, checks = self._key_checks
        digest = hashlib.sha256(api_key.encode()).digest()

        async def verify(stored_hash):
            async with slots:
                return await asyncio.to_thread(auth_service.verify_password, api_key, stored_hash)

        for key_record in candidates:
            stored = key_record.key_hash
            try:
                match = await checks.run((digest, stored), lambda: verify(stored))
            except asyncio.QueueFull:
                raise HTTPException(
                    status_code=503, detail="API key verification is busy",
                    headers={"Retry-After": "1"},
                ) from None
            if match:
                return key_record

        return None

    async def _fetch_inference_token(self, db: AsyncSession, deployment_id) -> tuple[Optional[str], Optional[str]]:
        """Pool inference token + pool_id for a deployment, or (None, None).

        Worker-hosted deploys (ollama/vllm on an InferiaLLM worker) are
        reached via the worker's :8080 inference proxy, which requires this
        token as the bearer. The gateway has no ComputePool ORM model, so we
        join compute_pools by the deployment's pool_id with a raw query.
        Returns (None, None) for deploys whose pool has no token (e.g.
        external/k8s), leaving the legacy auth path unchanged.
        """
        try:
            res = await db.execute(
                text(
                    "SELECT p.inference_token, d.pool_id "
                    "FROM model_deployments d "
                    "JOIN compute_pools p ON p.id = d.pool_id "
                    "WHERE d.deployment_id = :did"
                ),
                {"did": str(deployment_id)},
            )
            row = res.one_or_none()
            if row is None:
                return None, None
            return row[0], str(row[1]) if row[1] else None
        except Exception:
            logger.exception(
                "resolve_context: inference_token lookup failed for %s",
                deployment_id,
            )
            return None, None

    async def _resolve_sandbox_context(
        self,
        db: AsyncSession,
        org_id: str,
        user_id: str,
        model: str,
        model_type: str,
        cache_key: tuple,
    ) -> Dict[str, Any]:
        """
        Resolve context for sandbox mode - uses org_id and user_id directly.
        """
        # Look up deployment by org_id and model
        stmt = (
            select(DBDeployment, DBOrganization)
            .join(DBOrganization, DBDeployment.org_id == DBOrganization.id)
            .where(
                (DBDeployment.org_id == org_id)
                & DBDeployment.auto_replica_parent_id.is_(None)
                & (
                    (DBDeployment.model_name == model)
                    | (DBDeployment.llmd_resource_name == model)
                )
                & (DBDeployment.model_type == model_type)
            )
        )

        result = await db.execute(stmt)
        row = result.first()

        if not row:
            return {
                "valid": False,
                "error": (
                    f"No deployment for model '{model}' of type '{model_type}' "
                    "in this organization"
                ),
                "reason": "model_not_found",
            }

        deployment, organization = row

        # Validate Deployment State
        if deployment.state not in ["RUNNING", "READY", "ready"]:
            return {
                "valid": False,
                "error": f"Model '{model}' is currently {deployment.state}. Please start the deployment first.",
            }

        # Convert deployment to dict
        deployment_dict = {
            "id": deployment.id,
            "model_name": deployment.model_name,
            "endpoint": deployment.endpoint,
            "engine": deployment.engine,
            "configuration": deployment.configuration,
            "org_id": deployment.org_id,
            "policies": deployment.policies,
            "inference_model": deployment.inference_model,
            # Pool inference token: lets the inference data plane auth to a
            # worker-hosted deploy's :8080 proxy. Internal-only (this context
            # goes to the inference service, never the dashboard).
            # pool_id: identifies the compute pool for Envoy proxy routing.
            "_token_and_pool": await self._fetch_inference_token(db, deployment.id),
        }

        _tok, _pid = deployment_dict.pop("_token_and_pool")
        deployment_dict["inference_token"] = _tok
        deployment_dict["pool_id"] = _pid

        # For sandbox mode, return minimal config (no policies enforcement)
        config = {
            "rate_limit": {"enabled": False},
        }

        # Cache the result (lock protects TTLCache internal state)
        async with self._cache_lock:
            self.context_cache[cache_key] = {
                "valid": True,
                "deployment": deployment_dict,
                "_updated_at": getattr(deployment, "updated_at", None),
                "config": config,
                "user_id_context": user_id,
                "org_id": org_id,
                "log_payloads": getattr(organization, "log_payloads", False) is True,
            }

            return self.context_cache[cache_key]

    @staticmethod
    async def _direct_route_current(db: AsyncSession, cached: dict) -> bool:
        """A running external server outlives its route. Check admission on the primary."""
        deployment = cached["deployment"]
        stmt = select(DBDeployment.updated_at).where(
            DBDeployment.id == deployment["id"],
            DBDeployment.org_id == deployment["org_id"],
            DBDeployment.pool_id.is_(None),
            DBDeployment.state.in_(("RUNNING", "READY", "ready")),
        )
        if "_key_id" in cached:
            stmt = stmt.join(DBApiKey, DBApiKey.org_id == DBDeployment.org_id).where(
                DBApiKey.id == cached["_key_id"],
                DBApiKey.is_active.is_(True),
                DBApiKey.deployment_id == cached["_key_binding"],
            )
        row = (await db.execute(stmt)).first()
        return row is not None and row[0] == cached["_updated_at"]

    async def resolve_context(
        self,
        db: AsyncSession,
        api_key: str,
        model: str,
        model_type: str = "inference",
        sandbox: bool = False,
    ) -> Dict[str, Any]:
        """
        Resolve complete inference context (Deployment + Policies) from an API Key.
        """
        cache_key = (api_key, model, model_type, sandbox)
        async with self._cache_lock:
            cached = self.context_cache.get(cache_key)
        if cached is not None:
            if cached["deployment"].get("pool_id") or await self._direct_route_current(db, cached):
                return cached
            # Resolve an edited route or newly bound key from scratch. No database
            # work holds the shared cache lock, including on a concurrent refresh.
            async with self._cache_lock:
                if self.context_cache.get(cache_key) is cached:
                    self.context_cache.pop(cache_key, None)

        # Handle sandbox mode - api_key is in format "sandbox:{org_id}:{user_id}"
        if sandbox and api_key.startswith("sandbox:"):
            parts = api_key.split(":")
            if len(parts) != 3:
                return {"valid": False, "error": "Invalid sandbox token format"}

            org_id = parts[1]
            user_id = parts[2]

            return await self._resolve_sandbox_context(
                db, org_id, user_id, model, model_type, cache_key
            )

        # 1. Verify API Key
        auth_key_record = await self.verify_api_key(db, api_key)

        if not auth_key_record:
            return {"valid": False, "error": "Invalid API Key"}

        # 2. Resolve Deployment and Organization
        stmt = select(DBDeployment, DBOrganization).join(
            DBOrganization, DBDeployment.org_id == DBOrganization.id
        )

        key_is_bound = bool(auth_key_record.deployment_id)
        if key_is_bound:
            stmt = stmt.where(
                (DBDeployment.id == auth_key_record.deployment_id)
                & (DBDeployment.org_id == auth_key_record.org_id)
            )
        else:
            # Three columns because three fields hold names a user might send.
            # `inference_model` is the model id, which is what the dashboard shows.
            stmt = stmt.where(
                (DBDeployment.org_id == auth_key_record.org_id)
                & DBDeployment.auto_replica_parent_id.is_(None)
                & (
                    (DBDeployment.model_name == model)
                    | (DBDeployment.llmd_resource_name == model)
                    | (DBDeployment.inference_model == model)
                )
                & (DBDeployment.model_type == model_type)
            )

        result = await db.execute(stmt)
        row = result.first()

        if not row:
            # The two branches above fail for unrelated reasons, and one message
            # for both sends the reader looking in the wrong place.
            if key_is_bound:
                return {
                    "valid": False,
                    "error": "This API key is bound to a deployment that no longer exists",
                }
            return {
                "valid": False,
                "error": (
                    f"No deployment for model '{model}' of type '{model_type}' "
                    "in this organization"
                ),
                "reason": "model_not_found",
            }

        deployment, organization = row

        # 2.1 Validate Deployment State (Only allow active models for inference)
        if deployment.state not in ["RUNNING", "READY", "ready"]:
            return {
                "valid": False,
                "error": f"Model '{model}' is currently {deployment.state}. Please start the deployment first.",
            }

        # Convert deployment to dict for caching and session independence
        deployment_dict = {
            "id": deployment.id,
            "model_name": deployment.model_name,
            "endpoint": deployment.endpoint,
            "engine": deployment.engine,
            "configuration": deployment.configuration,
            "org_id": deployment.org_id,
            "policies": deployment.policies,
            "inference_model": deployment.inference_model,
            "_token_and_pool": await self._fetch_inference_token(db, deployment.id),
        }

        _tok, _pid = deployment_dict.pop("_token_and_pool")
        deployment_dict["inference_token"] = _tok
        deployment_dict["pool_id"] = _pid

        # 3. Fetch Policies (DB + Deployment Metadata)
        try:
            stmt = select(DBPolicy).where(
                (DBPolicy.org_id == auth_key_record.org_id)
                & (
                    (DBPolicy.deployment_id == deployment.id)
                    | (DBPolicy.deployment_id.is_(None))
                )
            )
            result = await db.execute(stmt)
            policies = result.scalars().all()

            # Seed rate_limit so apply_policy (which only writes keys already
            # present in `config`) actually populates it. Without this key the
            # rate_limit policy would be silently dropped.
            config = {
                "rate_limit": {"enabled": False},
            }

            # --- MERGE LOGIC ---
            # 1. Org Policies (DB)
            # 2. Deployment Policies (DB - overrides Org)
            # 3. Deployment Inline Policies (Metadata - overrides DB)

            org_policies = [p for p in policies if not p.deployment_id]
            dep_policies = [p for p in policies if p.deployment_id]

            sorted_policies = org_policies + dep_policies

            # Helper to merge config
            def apply_policy(p_type, p_config):
                p_type = p_type.lower()
                if p_type in config and p_config:
                    policy_cfg = p_config.copy()
                    if "enabled" not in policy_cfg:
                        policy_cfg["enabled"] = p_type not in ("rate_limit",)
                    config[p_type] = policy_cfg

            # Apply DB Policies
            for p in sorted_policies:
                apply_policy(p.policy_type, p.config_json)

            # Apply Inline Policies (from Deployment Metadata)
            if deployment.policies:
                # Expecting dict like {"rate_limit": {...}}
                for p_type, p_cfg in deployment.policies.items():
                    apply_policy(p_type, p_cfg)

        except Exception as e:
            # Log error?
            return {"valid": False, "error": f"Policy Logic Error: {str(e)}"}

        final_result = {
            "valid": True,
            "deployment": deployment_dict,
            "_updated_at": getattr(deployment, "updated_at", None),
            "_key_id": auth_key_record.id,
            "_key_binding": auth_key_record.deployment_id,
            "config": config,
            "user_id_context": f"apikey:{auth_key_record.id}",
            "log_payloads": getattr(organization, "log_payloads", False) is True,
        }

        # Update Cache (lock protects TTLCache internal state)
        async with self._cache_lock:
            self.context_cache[cache_key] = final_result
        return final_result

    async def check_policy(self, user: UserContext, action: str, resource: str) -> bool:
        """
        Check if a user is allowed to perform an action on a resource based on defined policies.
        Currently primarily delegates to RBAC for permissions and this engine for limits.
        """
        # Placeholder for complex policy logic
        return True

    async def _resolve_org_id(self, db: AsyncSession, user_id: str):
        """The organisation an API key belongs to, or None.

        Cached, because the quota check and the usage increment both need it
        and they arrive as separate requests.
        """
        if not user_id.startswith("apikey:"):
            return None
        try:
            api_key_id = user_id.split(":")[1]
        except (ValueError, IndexError):
            return None
        if not api_key_id:
            return None

        async with self._cache_lock:
            cached = self.org_id_cache.get(api_key_id)
        if cached is not None:
            return cached

        stmt = select(DBApiKey.org_id).where(DBApiKey.id == api_key_id)
        result = await db.execute(stmt)
        org_id = result.scalars().first()
        if org_id:
            async with self._cache_lock:
                self.org_id_cache[api_key_id] = org_id
        return org_id

    @staticmethod
    def _quota_keys(scope: str, today_str: str, model: str) -> tuple:
        """The pair of daily counter keys for one quota scope.

        Built in one place because the check and the increment have to agree:
        a limit counted against a different key than it is enforced on is not
        a limit. The scope is the organisation, since that is what the quota
        policy is attached to — counting per API key let an org multiply its
        own limit by the number of keys it had issued.
        """
        return (
            f"usage:{scope}:{today_str}:{model}:requests",
            f"usage:{scope}:{today_str}:{model}:tokens",
        )

    async def _quota_scope(self, db: AsyncSession, user_id: str) -> str:
        """What the daily counters are counted against.

        The organisation where there is one. Anything else — a sandbox token,
        a malformed key — falls back to the caller's own identity, which is
        narrower than the org and so cannot overspend someone else's quota.
        """
        org_id = await self._resolve_org_id(db, user_id)
        return f"org:{org_id}" if org_id else user_id

    async def check_quota(
        self, db: AsyncSession, user_id: str, model: str = "default"
    ) -> None:
        """
        Check if user has exceeded their quota for the day using Redis.
        Raises HTTPException if quota exceeded.
        """
        today_str = date.today().isoformat()

        # Initialize limits with defaults
        limit_requests = DEFAULT_DAILY_REQUEST_LIMIT
        limit_tokens = DEFAULT_DAILY_TOKEN_LIMIT

        # 1. The org owns both the limit and the counters it is enforced on.
        org_id = await self._resolve_org_id(db, user_id)
        scope = f"org:{org_id}" if org_id else user_id
        req_key, tok_key = self._quota_keys(scope, today_str, model)

        # 2. If Org ID found, fetch quota policy
        if org_id:
            async with self._cache_lock:
                cached_policy = self.quota_policy_cache.get(org_id)
            if cached_policy is not None:
                policy_config = cached_policy
                limit_requests = policy_config.get("request_limit", limit_requests)
                limit_tokens = policy_config.get("token_limit", limit_tokens)
            else:
                stmt = select(DBPolicy).where(
                    (DBPolicy.org_id == org_id)
                    & (DBPolicy.policy_type == "quota")
                    & (DBPolicy.deployment_id.is_(None))  # Org-wide quota policy
                )
                result = await db.execute(stmt)
                quota_policy = result.scalars().first()

                if quota_policy and quota_policy.config_json:
                    policy_config = quota_policy.config_json
                    async with self._cache_lock:
                        self.quota_policy_cache[org_id] = policy_config
                    limit_requests = policy_config.get("request_limit", limit_requests)
                    limit_tokens = policy_config.get("token_limit", limit_tokens)

        # 3. Check Redis Usage with Circuit Breaker
        try:
            current_requests, current_tokens = await self._check_redis_quota(
                req_key, tok_key
            )

            used_requests = int(current_requests) if current_requests else 0
            used_tokens = int(current_tokens) if current_tokens else 0

            if used_requests >= limit_requests:
                raise HTTPException(
                    status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                    detail=f"Daily quota exceeded (Request Limit). Limit: {limit_requests}. Used: {used_requests}.",
                )
            if used_tokens >= limit_tokens:
                raise HTTPException(
                    status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                    detail=f"Daily quota exceeded (Token Limit). Limit: {limit_tokens}. Used: {used_tokens}.",
                )

        except CircuitBreakerError:
            # Circuit breaker is open - Redis is down, fail open for availability
            logger.warning(
                "Redis circuit breaker is OPEN - allowing request (fail open)"
            )
            pass
        except redis.RedisError as e:
            # Other Redis errors - log and fail open
            logger.error(f"Redis Quota Check Failed - Failing Open: {e}")
            pass

    @circuit_breaker(
        "redis_quota",
        failure_threshold=3,
        recovery_timeout=30.0,
        expected_exception=redis.RedisError,
    )
    async def _check_redis_quota(self, req_key: str, tok_key: str) -> tuple:
        """Check Redis quota with circuit breaker protection."""
        current_requests = await self.redis.get(req_key)
        current_tokens = await self.redis.get(tok_key)
        return current_requests, current_tokens

    async def increment_usage(
        self, db: AsyncSession, user_id: str, model: str, usage_data: Dict[str, int]
    ) -> None:
        """
        Increment user's quota usage in Redis (Primary) and Async Postgres (Secondary).
        """
        # 1. Redis Increment (Atomic & Immediate)
        await self.increment_redis_only(db, user_id, model, usage_data)

        # 2. Postgres Persistence (Ideally backgrounded, but keeping signature for now)
        await self.persist_usage_db(db, user_id, model, usage_data)

    async def increment_redis_only(
        self,
        db: AsyncSession,
        user_id: str,
        model: str,
        usage_data: Dict[str, int],
    ) -> None:
        """Increment usage in Redis for real-time quota checks with circuit breaker.

        Takes a session because the counters are keyed by organisation, and the
        caller only knows the API key. `check_quota` resolves the same thing on
        the read side; the two must agree or the limit does not bind.
        """
        today_str = date.today().isoformat()
        total_incr = usage_data.get("total_tokens", 0)

        scope = await self._quota_scope(db, user_id)
        req_key, tok_key = self._quota_keys(scope, today_str, model)

        try:
            await self._increment_redis_with_breaker(req_key, tok_key, total_incr)
        except CircuitBreakerError:
            logger.warning("Redis circuit breaker is OPEN - skipping usage increment")
        except redis.RedisError as e:
            logger.error(f"Redis Usage Increment Failed: {e}")

    @circuit_breaker(
        "redis_quota",
        failure_threshold=3,
        recovery_timeout=30.0,
        expected_exception=redis.RedisError,
    )
    async def _increment_redis_with_breaker(
        self, req_key: str, tok_key: str, total_incr: int
    ) -> None:
        """Increment Redis usage with circuit breaker protection."""
        async with self.redis.pipeline(transaction=True) as pipe:
            await pipe.incr(req_key, amount=1)
            await pipe.incrby(tok_key, amount=total_incr)
            await pipe.expire(req_key, 172800)
            await pipe.expire(tok_key, 172800)
            await pipe.execute()

    async def persist_usage_db(
        self, db: AsyncSession, user_id: str, model: str, usage_data: Dict[str, int]
    ) -> None:
        """Persist usage to Postgres for long-term reporting."""
        today = date.today()
        prompt_incr = usage_data.get("prompt_tokens", 0)
        compl_incr = usage_data.get("completion_tokens", 0)
        total_incr = usage_data.get("total_tokens", 0)

        stmt = insert(DBUsage).values(
            user_id=user_id,
            date=today,
            model=model,
            request_count=1,
            prompt_tokens=prompt_incr,
            completion_tokens=compl_incr,
            total_tokens=total_incr,
        )

        stmt = stmt.on_conflict_do_update(
            constraint="_user_daily_model_usage_uc",
            set_={
                "request_count": DBUsage.request_count + 1,
                "prompt_tokens": DBUsage.prompt_tokens + prompt_incr,
                "completion_tokens": DBUsage.completion_tokens + compl_incr,
                "total_tokens": DBUsage.total_tokens + total_incr,
                "updated_at": func.now(),
            },
        )

        try:
            await db.execute(stmt)
            await db.commit()
        except Exception as e:
            logger.error(f"DB Usage Persist Failed: {e}")

    async def get_quotas(self, db: AsyncSession, user_id: str) -> dict:
        """
        Get usage quotas for a user for today (from Redis if available).
        """
        today_str = date.today().isoformat()

        req_key = (
            f"usage:{user_id}:{today_str}:*:requests"  # We need model breakdown or sum?
        )
        # Redis keys include model, so getting total requires pattern match or sum.
        # Simple implementation: Fallback to DB for "Get Quota" view since it aggregates.
        # Or just return default limits.

        # For simplicity in this phase, let's read from DB for the dashboard view to ensure consistency with historical data.
        # Redis is optimization for real-time checks. DB is source of truth for reporting.

        today = date.today()
        stmt = select(
            func.sum(DBUsage.total_tokens), func.sum(DBUsage.request_count)
        ).where((DBUsage.user_id == user_id) & (DBUsage.date == today))
        result = await db.execute(stmt)
        total_tokens, total_requests = result.first()

        return {
            "limit_requests": DEFAULT_DAILY_REQUEST_LIMIT,
            "used_requests": total_requests or 0,
            "limit_tokens": DEFAULT_DAILY_TOKEN_LIMIT,
            "used_tokens": total_tokens or 0,
            "reset_at": "23:59:59 (UTC)",
        }


policy_engine = PolicyEngine()
