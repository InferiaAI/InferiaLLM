"""Bound PostgreSQL writers in the unified web process.

Redis quota increments remain immediate. The hosted credit ledger never uses
this path. It needs a separate, durable transaction for every settlement.
"""

from __future__ import annotations

import asyncio
import logging
import os
import uuid
from collections import deque
from datetime import date
from urllib.parse import urlsplit

from prometheus_client import Counter, Gauge
from sqlalchemy import func
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import DataError, IntegrityError

from api_gateway.db.database import AsyncSessionLocal
from api_gateway.db.models import Usage
from api_gateway.gateway.router import (
    enforce_payload_preference,
    policy_engine,
    prepare_inference_log,
)
from api_gateway.models import InferenceLogCreate

logger = logging.getLogger(__name__)
_pending = Gauge("inferia_accounting_pending", "Uncommitted events", ["kind"])
_flushes = Counter("inferia_accounting_flushes", "Committed transactions", ["kind"])
_events = Counter("inferia_accounting_events", "Accounting events", ["kind", "result"])


def is_local_gateway(url: str) -> bool:
    """Leave explicitly remote/split gateway clients on their HTTP transport."""
    parsed = urlsplit(url)
    return (
        parsed.scheme == "http"
        and parsed.hostname in {"127.0.0.1", "localhost", "::1"}
        and parsed.port == int(os.environ.get("APP_PORT", 8000))
        and parsed.path.rstrip("/") == "/api"
        and not (parsed.username or parsed.password or parsed.query or parsed.fragment)
    )


class _Writer:
    """One writer per table. The producer waits for commit, even for a small batch."""

    def __init__(self, kind, write, size, delay):
        self.kind = kind
        self.write = write
        self.size = size
        self.delay = delay
        self.slots = asyncio.Semaphore(2 * size)
        self.queue = deque()
        self.full = asyncio.Event()
        self.runner = None

    async def submit(self, item):
        await self.slots.acquire()
        done = asyncio.get_running_loop().create_future()
        self.queue.append((item, done))
        _pending.labels(self.kind).inc()
        if len(self.queue) >= self.size:
            self.full.set()
        if self.runner is None or self.runner.done():
            self.runner = asyncio.create_task(self._run())
        # Client cancellation never cancels an already accepted write.
        if not await asyncio.shield(done):
            raise RuntimeError(f"{self.kind} write failed, check accounting metrics")

    async def drain(self):
        if self.runner:
            self.full.set()
            await asyncio.shield(self.runner)

    async def _run(self):
        while self.queue:
            if len(self.queue) < self.size and self.delay:
                try:
                    async with asyncio.timeout(self.delay):
                        await self.full.wait()
                except TimeoutError:
                    pass
            self.full.clear()
            batch = [
                self.queue.popleft() for _ in range(min(self.size, len(self.queue)))
            ]
            await self._commit(batch)

    async def _commit(self, batch):
        try:
            await self.write([item for item, _ in batch])
        except Exception as exc:
            # Only isolate bad rows on a known statement rejection. Never
            # replay a connection failure with an ambiguous commit outcome.
            if isinstance(exc, (IntegrityError, DataError)) and len(batch) > 1:
                middle = len(batch) // 2
                await self._commit(batch[:middle])
                await self._commit(batch[middle:])
                return
            logger.error(
                "Failed to write %d %s events (%s)",
                len(batch),
                self.kind,
                type(exc).__name__,
            )
            success = False
        else:
            _flushes.labels(self.kind).inc()
            success = True
        _events.labels(self.kind, "committed" if success else "failed").inc(len(batch))
        _pending.labels(self.kind).dec(len(batch))
        for _, done in batch:
            done.set_result(success)
            self.slots.release()


async def _write_logs(rows):
    async with AsyncSessionLocal() as db, db.begin():
        await enforce_payload_preference(db, rows)
        db.add_all(rows)


async def _write_usage(entries):
    # Sort before acquiring row locks. Concurrent processes may see the
    # same users in different orders. Each conflict key must occur once.
    totals = {}
    fields = ("prompt_tokens", "completion_tokens", "total_tokens")
    for day, user, model, usage in entries:
        key = day, user, model
        if key not in totals:
            totals[key] = dict(
                date=day,
                user_id=user,
                model=model,
                request_count=0,
                prompt_tokens=0,
                completion_tokens=0,
                total_tokens=0,
            )
        row = totals[key]
        row["request_count"] += 1
        for field in fields:
            row[field] += usage.get(field, 0)
    stmt = insert(Usage).values([totals[key] for key in sorted(totals)])
    delta = {
        key: getattr(Usage, key) + stmt.excluded[key]
        for key in (*fields, "request_count")
    }
    async with AsyncSessionLocal() as db, db.begin():
        await db.execute(
            stmt.on_conflict_do_update(
                constraint="_user_daily_model_usage_uc",
                set_={**delta, "updated_at": func.now()},
            )
        )


class LocalAccounting:
    def __init__(self):
        size = int(os.getenv("INFERIA_ACCOUNTING_BATCH_SIZE", "64"))
        delay_ms = int(os.getenv("INFERIA_ACCOUNTING_WAIT_MS", "4"))
        if not 1 <= size <= 256 or not 0 <= delay_ms <= 50:
            raise ValueError(
                "Accounting batch size must be 1–256 and wait must be 0–50 ms"
            )
        self.logs = _Writer("logs", _write_logs, size, delay_ms / 1000)
        self.usage = _Writer("usage", _write_usage, size, delay_ms / 1000)

    async def track_usage(self, user_id, model, usage):
        day = date.today()
        async with AsyncSessionLocal() as db:
            await policy_engine.increment_redis_only(db, user_id, model, usage)
        await self.usage.submit((day, user_id, model, usage))

    async def log_inference(self, data):
        record = InferenceLogCreate.model_validate(data)
        await self.logs.submit(prepare_inference_log(record, str(uuid.uuid4())))

    async def drain(self):
        await asyncio.gather(self.logs.drain(), self.usage.drain())
