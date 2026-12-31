"""Tests for concurrency limiter TTLCache and streaming slot release (#72, #75)."""

import asyncio
import pytest
from cachetools import TTLCache
from fastapi import HTTPException

from inference.core.concurrency_limiter import UpstreamConcurrencyLimiter


@pytest.mark.asyncio
@pytest.mark.parametrize("evict", ["ttl", "lru"])
async def test_active_deployment_survives_cache_eviction(evict):
    now = [0]
    limiter = UpstreamConcurrencyLimiter()
    limiter._deployment_semaphores = TTLCache(maxsize=1, ttl=10, timer=lambda: now[0])
    limiter._per_deployment_limit = 1
    limiter._acquire_timeout_seconds = 0.01
    async with limiter.limit("pinned"):
        if evict == "ttl":
            now[0] += 11
        else:
            async with limiter.limit("other"):
                pass
        assert "pinned" not in limiter._deployment_semaphores
        with pytest.raises(HTTPException) as e:
            async with limiter.limit("pinned"):
                pytest.fail("cache eviction reset a live slot")
        assert e.value.status_code == 429
    async with limiter.limit("pinned"):
        pass


@pytest.mark.asyncio
async def test_saturated_model_cannot_reserve_global_slots_and_queue_is_bounded():
    limiter = UpstreamConcurrencyLimiter()
    limiter._global_limit = 2
    limiter._per_deployment_limit = 1
    limiter._max_queued = 2
    limiter._max_queued_per_deployment = 1
    limiter._acquire_timeout_seconds = 3

    async def attempt(key):
        async with limiter.limit(key):
            pass

    async with limiter.limit("hot"):
        blocked = asyncio.create_task(attempt("hot"))
        await asyncio.sleep(0)
        assert limiter._queued == 1
        with pytest.raises(HTTPException) as exc:
            await asyncio.wait_for(attempt("hot"), 0.5)
        assert exc.value.status_code == 429 and exc.value.headers["Retry-After"] == "1"
        await asyncio.wait_for(attempt("cold"), 0.5)
        async with limiter.limit("cold"):
            busy = asyncio.create_task(attempt("third"))
            await asyncio.sleep(0)
            assert limiter._queued == 2
            with pytest.raises(HTTPException):
                await asyncio.wait_for(attempt("fourth"), 0.5)
            busy.cancel()
            blocked.cancel()
            await asyncio.gather(busy, blocked, return_exceptions=True)
            assert limiter._queued == 0 and not limiter._waiting
        await attempt("third")
    assert limiter._global_semaphore._value == 2


@pytest.mark.asyncio
async def test_zero_queue_rejects_only_when_busy():
    limiter = UpstreamConcurrencyLimiter()
    limiter._per_deployment_limit = 1
    limiter._max_queued = 0
    async with limiter.limit("busy"):
        with pytest.raises(HTTPException):
            async with limiter.limit("busy"):
                pytest.fail("wait disabled")
        async with limiter.limit("idle"):
            pass


class TestConcurrencyLimiterTTLCache:
    def test_deployment_semaphores_is_ttl_cache(self):
        """_deployment_semaphores must be a TTLCache, not a plain dict."""
        limiter = UpstreamConcurrencyLimiter()
        assert isinstance(limiter._deployment_semaphores, TTLCache)

    def test_deployment_semaphores_bounded(self):
        limiter = UpstreamConcurrencyLimiter()
        assert limiter._deployment_semaphores.maxsize > 0

    def test_deployment_semaphores_has_ttl(self):
        limiter = UpstreamConcurrencyLimiter()
        assert limiter._deployment_semaphores.ttl > 0

    @pytest.mark.asyncio
    async def test_get_or_create_creates_semaphore(self):
        limiter = UpstreamConcurrencyLimiter()
        limiter._ensure_initialized()
        # Need per-deployment limit > 0
        limiter._per_deployment_limit = 10

        sem = await limiter._get_or_create_deployment_semaphore("dep-1")
        assert isinstance(sem, asyncio.Semaphore)
        assert "dep-1" in limiter._deployment_semaphores

    @pytest.mark.asyncio
    async def test_get_or_create_returns_same_semaphore(self):
        limiter = UpstreamConcurrencyLimiter()
        limiter._ensure_initialized()
        limiter._per_deployment_limit = 10

        s1 = await limiter._get_or_create_deployment_semaphore("dep-2")
        s2 = await limiter._get_or_create_deployment_semaphore("dep-2")
        assert s1 is s2

    @pytest.mark.asyncio
    async def test_limit_context_manager_acquires_and_releases(self):
        limiter = UpstreamConcurrencyLimiter()
        limiter._global_limit = 2
        limiter._per_deployment_limit = 0
        limiter._acquire_timeout_seconds = 5

        async with limiter.limit("dep-test"):
            pass  # should not raise

    @pytest.mark.asyncio
    async def test_limit_raises_429_on_timeout(self):
        from fastapi import HTTPException

        limiter = UpstreamConcurrencyLimiter()
        limiter._global_limit = 1
        limiter._per_deployment_limit = 0
        limiter._acquire_timeout_seconds = 0.01

        # Acquire the only slot
        limiter._ensure_initialized()
        await limiter._global_semaphore.acquire()

        with pytest.raises(HTTPException) as exc:
            async with limiter.limit("dep-x"):
                pass

        assert exc.value.status_code == 429

        # Cleanup
        limiter._global_semaphore.release()

    @pytest.mark.asyncio
    async def test_ensure_initialized_idempotent(self):
        limiter = UpstreamConcurrencyLimiter()
        limiter._global_limit = 5
        limiter._ensure_initialized()
        lock1 = limiter._lock
        sem1 = limiter._global_semaphore
        limiter._ensure_initialized()
        assert limiter._lock is lock1
        assert limiter._global_semaphore is sem1

    @pytest.mark.asyncio
    async def test_no_global_semaphore_when_limit_zero(self):
        limiter = UpstreamConcurrencyLimiter()
        limiter._global_limit = 0
        limiter._ensure_initialized()
        assert limiter._global_semaphore is None

    @pytest.mark.asyncio
    async def test_no_deployment_semaphore_when_limit_zero(self):
        limiter = UpstreamConcurrencyLimiter()
        limiter._ensure_initialized()
        limiter._per_deployment_limit = 0
        sem = await limiter._get_or_create_deployment_semaphore("dep")
        assert sem is None

    @pytest.mark.asyncio
    async def test_failed_request_releases_slots(self):
        """If an exception occurs inside `limit()`, slots must still be released."""
        limiter = UpstreamConcurrencyLimiter()
        limiter._global_limit = 1
        limiter._per_deployment_limit = 0
        limiter._acquire_timeout_seconds = 5

        try:
            async with limiter.limit("dep-err"):
                raise ValueError("boom")
        except ValueError:
            pass

        # Global semaphore should be available again
        limiter._ensure_initialized()
        # Can acquire without blocking
        acquired = limiter._global_semaphore._value >= 1
        assert acquired
