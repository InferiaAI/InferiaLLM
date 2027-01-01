"""
Concurrency limiter for upstream inference calls.
"""

import asyncio
from collections import Counter
from contextlib import asynccontextmanager
from typing import AsyncGenerator, Optional
from weakref import WeakValueDictionary

from cachetools import TTLCache

from common.admission import NotDispatched
from inference.config import settings
from inference.core import metrics


class UpstreamConcurrencyLimiter:
    """
    Applies optional global and per-deployment in-flight limits to upstream requests.
    """

    def __init__(self):
        self._global_semaphore: Optional[asyncio.Semaphore] = None
        self._global_limit = settings.upstream_global_max_in_flight
        self._per_deployment_limit = settings.upstream_per_deployment_max_in_flight
        self._acquire_timeout_seconds = settings.upstream_slot_acquire_timeout_seconds
        self._max_queued = int(settings.upstream_max_queued)
        self._max_queued_per_deployment = int(settings.upstream_per_deployment_max_queued)
        self._queued = 0
        self._waiting: Counter[str] = Counter()
        self._deployment_semaphores: TTLCache = TTLCache(maxsize=10000, ttl=300)
        # Active holders and queued waiters keep a strong reference. Even
        # after TTL or LRU eviction they must share the same semaphore.
        self._live: WeakValueDictionary[str, asyncio.Semaphore] = WeakValueDictionary()
        self._lock: Optional[asyncio.Lock] = None

    def _ensure_initialized(self):
        """Create asyncio primitives on first use (after fork)."""
        if self._lock is None:
            self._lock = asyncio.Lock()
        if self._global_semaphore is None and self._global_limit > 0:
            self._global_semaphore = asyncio.Semaphore(self._global_limit)

    async def _get_or_create_deployment_semaphore(
        self, deployment_key: str
    ) -> Optional[asyncio.Semaphore]:
        if self._per_deployment_limit <= 0:
            return None

        async with self._lock:
            if deployment_key not in self._deployment_semaphores:
                semaphore = self._live.get(deployment_key)
                if semaphore is None:
                    semaphore = asyncio.Semaphore(self._per_deployment_limit)
                    self._live[deployment_key] = semaphore
                self._deployment_semaphores[deployment_key] = semaphore
            return self._deployment_semaphores[deployment_key]

    async def _acquire_or_timeout(self, semaphore, key, deadline):
        # Avoid scheduling a task on the uncontended path. Both counters
        # apply only while waiting, so a full queue cannot reject an idle
        # deployment with a free global slot.
        if not semaphore.locked():
            await semaphore.acquire()
            return
        remaining = deadline - asyncio.get_running_loop().time()
        if (remaining <= 0 or self._queued >= self._max_queued
                or self._waiting[key] >= self._max_queued_per_deployment):
            raise self._overloaded(semaphore)
        self._queued += 1
        self._waiting[key] += 1
        try:
            await asyncio.wait_for(semaphore.acquire(), timeout=remaining)
        except asyncio.TimeoutError as e:
            raise self._overloaded(semaphore) from e
        finally:
            self._queued -= 1
            self._waiting[key] -= 1
            if not self._waiting[key]:
                del self._waiting[key]

    def _overloaded(self, semaphore) -> NotDispatched:
        shared = (
            semaphore is self._global_semaphore
            or (self._global_semaphore is not None and self._global_semaphore.locked())
            or (self._max_queued > 0 and self._queued >= self._max_queued)
        )
        return NotDispatched(
            "gateway-busy" if shared else "capacity",
            "Server is handling too many concurrent requests. Please retry.",
        )

    @asynccontextmanager
    async def limit(self, deployment_key: str) -> AsyncGenerator[None, None]:
        self._ensure_initialized()
        acquired_global = False
        acquired_deployment = False
        deployment_semaphore: Optional[asyncio.Semaphore] = None
        counted_queued = False
        counted_in_flight = False

        try:
            # Counted before the acquire, not after: a request with no free
            # slot blocks below, and that wait is the queue.
            metrics.queued.labels(deployment=deployment_key).inc()
            counted_queued = True

            # Never let a saturated deployment reserve global slots while
            # waiting for local capacity. Both waits share a single budget.
            deadline = asyncio.get_running_loop().time() + self._acquire_timeout_seconds
            deployment_semaphore = await self._get_or_create_deployment_semaphore(
                deployment_key
            )
            if deployment_semaphore is not None:
                await self._acquire_or_timeout(deployment_semaphore, deployment_key, deadline)
                acquired_deployment = True
            if self._global_semaphore is not None:
                await self._acquire_or_timeout(self._global_semaphore, deployment_key, deadline)
                acquired_global = True

            metrics.queued.labels(deployment=deployment_key).dec()
            counted_queued = False
            metrics.in_flight.labels(deployment=deployment_key).inc()
            counted_in_flight = True

            yield
        finally:
            if counted_queued:
                metrics.queued.labels(deployment=deployment_key).dec()
            if counted_in_flight:
                metrics.in_flight.labels(deployment=deployment_key).dec()
            if acquired_deployment and deployment_semaphore is not None:
                deployment_semaphore.release()
            if acquired_global and self._global_semaphore is not None:
                self._global_semaphore.release()


upstream_concurrency_limiter = UpstreamConcurrencyLimiter()
