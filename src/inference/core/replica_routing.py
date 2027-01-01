"""Local vLLM routing for trusted worker inventory. No prompt cache or I/O."""

import hashlib
import hmac
import json
import secrets
from contextlib import contextmanager
from dataclasses import dataclass
from urllib.parse import urlparse

from cachetools import LRUCache
from fastapi import HTTPException

from common.admission import NotDispatched
from common.circuit_breaker import CircuitBreaker
from common.replica_routing import MAX_REPLICAS, replica_cluster, routing
from .metrics import replica_routes
from .worker_routing import DEPLOYMENT_ID_HEADER, ROUTE_CLUSTER_HEADER


@dataclass
class WorkerState:
    breaker: CircuitBreaker
    active: int = 0

    @contextmanager
    def track(self):
        self.active += 1
        try:
            yield
        finally:
            self.active -= 1


def _prefix(messages: list) -> bytes | None:
    """Bound work even for very long histories, images and tool results."""
    if not isinstance(messages, list):
        return None
    remaining = routing.prefix_chars
    parts = []
    for message in messages[:8]:
        if not isinstance(message, dict):
            break
        role, content = message.get("role"), message.get("content")
        if not isinstance(content, str) or not isinstance(role, str):
            break
        text = content[:remaining]
        parts.append((role[:32], text))
        remaining -= len(text)
        if not remaining:
            break
    if routing.prefix_chars - remaining < 128:
        return None
    return json.dumps(parts, separators=(",", ":")).encode()


class ReplicaRouter:
    """Rendezvous hashing with a load bound and per-target failure isolation."""

    def __init__(self):
        self.workers = LRUCache(maxsize=4096)

    async def route(self, deployment, org_id, payload, headers, envoy_url, *, cache_scope=None):
        """Set upstream-only fields on fresh request copies, never cached context."""
        if (
            routing.worker_routing != "prefix"
            or deployment.get("engine") != "vllm"
            or not deployment.get("inference_token")
        ):
            return None

        candidates = []
        replicas = deployment.get("worker_replicas") or []
        for replica in replicas[:MAX_REPLICAS]:
            # The supplied Envoy config uses plaintext upstream sockets. Never
            # downgrade a worker that was registered with a TLS endpoint.
            if envoy_url and urlparse(replica["endpoint"]).scheme != "http":
                continue
            key = replica_cluster(replica["id"], replica["node_id"])
            state = self.workers.get(key)
            if state is None:
                state = WorkerState(CircuitBreaker(
                    failure_threshold=1, recovery_timeout=10, name=key
                ))
                self.workers[key] = state
            if await state.breaker._can_execute():
                candidates.append((key, state, replica))

        if not org_id or not deployment.get("id"):
            raise HTTPException(503, "Incomplete worker routing context")
        if not candidates:
            replica_routes.labels(reason="unavailable").inc()
            raise NotDispatched("no-replica", "No healthy worker replica available", 2)

        # Derive a deployment-specific vLLM cache salt from trusted context.
        # A caller-provided value must not select another tenant's KV blocks.
        scope = json.dumps(["inferia-v1", str(org_id), str(deployment["id"])]).encode()
        secret = hmac.digest(deployment["inference_token"].encode(), scope, "sha256")
        if cache_scope:
            # A shared hosted serving key covers many customers. Subdivide
            # the deployment's cache without sending account IDs to workers.
            secret = hmac.digest(secret, cache_scope.encode(), "sha256")
        payload["cache_salt"] = secret.hex()
        least = min(state.active for _, state, _ in candidates)
        prefix = _prefix(payload["messages"])
        if prefix is None:
            choice = secrets.choice([c for c in candidates if c[1].active == least])
            reason = "least_busy"
        else:
            affinity = hmac.digest(secret, prefix, "sha256")

            def score(candidate):
                return hashlib.sha256(affinity + candidate[0].encode()).digest()

            choice = max(candidates, key=score)
            reason = "prefix"
            if choice[1].active > least + routing.prefix_load_skew:
                choice = max((c for c in candidates if c[1].active == least), key=score)
                reason = "spillover"

        key, state, target = choice
        replica_routes.labels(reason=reason).inc()
        headers[DEPLOYMENT_ID_HEADER] = target["id"]
        if envoy_url:
            headers[ROUTE_CLUSTER_HEADER] = key
        return envoy_url or target["endpoint"], state


replica_router = ReplicaRouter()
