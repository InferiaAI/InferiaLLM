"""Bound dashboard queries separately from the inference path."""

import asyncio
import logging
from contextlib import asynccontextmanager

from fastapi import HTTPException
from prometheus_client import Counter, Gauge
from sqlalchemy import event, text
from sqlalchemy.exc import DBAPIError, TimeoutError as PoolTimeout
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from api_gateway.config import settings
from api_gateway.db.database import AsyncSessionLocal

log = logging.getLogger(__name__)
active = Gauge("inferia_reports_active", "Admitted dashboard requests")
rejected = Counter(
    "inferia_reports_rejected", "Dashboard requests rejected", ["reason"]
)


def unavailable(reason):
    rejected.labels(reason).inc()
    return HTTPException(
        status_code=503,
        detail="Reporting temporarily unavailable",
        headers={"Retry-After": "5"},
    )


class Reports:
    def __init__(self, primary, *, url, limit, timeout_ms):
        self.primary = primary
        self.limit = limit
        self.timeout_ms = timeout_ms
        self.inflight = 0
        self.engine = None
        self.reader = primary
        if url:
            if not url.startswith(("postgresql://", "postgresql+asyncpg://")):
                raise ValueError("INSIGHTS_DATABASE_URL must use PostgreSQL")
            self.engine = create_async_engine(
                url.replace("postgresql://", "postgresql+asyncpg://", 1),
                pool_size=limit,
                max_overflow=0,
                pool_pre_ping=True,
                pool_timeout=1,
                pool_recycle=1800,
                hide_parameters=True,
                connect_args={"timeout": 3, "server_settings": {"timezone": "UTC"}},
            )
            self.reader = async_sessionmaker(self.engine, expire_on_commit=False)

    def _begin(self, session, transaction, connection):
        # Run on first SQL, after the endpoint's access and range checks.
        # The limits are transaction-local even on a reused primary connection.
        connection.execute(text("SET TRANSACTION READ ONLY"))
        connection.execute(
            text("SELECT set_config('statement_timeout', :timeout, true)"),
            {"timeout": f"{self.timeout_ms}ms"},
        )

    @asynccontextmanager
    async def session(self, *, aggregate):
        # A single event-loop turn admits or rejects, without a waiter queue.
        if self.inflight >= self.limit:
            raise unavailable("busy")
        self.inflight += 1
        active.inc()
        factory = self.reader if aggregate else self.primary
        try:
            async with factory() as db:
                event.listen(db.sync_session, "after_begin", self._begin)
                async with asyncio.timeout(self.timeout_ms / 1000):
                    yield db
        except (TimeoutError, PoolTimeout) as exc:
            raise unavailable("timeout") from exc
        except (DBAPIError, OSError) as exc:
            # No retry or primary fallback when a reader is saturated.
            log.warning("Dashboard database unavailable (%s)", type(exc).__name__)
            raise unavailable("database") from exc
        finally:
            active.dec()
            self.inflight -= 1

    async def close(self):
        if self.engine is not None:
            await self.engine.dispose()


reports = Reports(
    AsyncSessionLocal,
    url=settings.insights_database_url,
    limit=min(settings.insights_concurrency, max(1, settings.database_pool_size - 1)),
    timeout_ms=settings.insights_timeout_ms,
)


async def aggregate_report():
    async with reports.session(aggregate=True) as db:
        yield db


async def detail_report():
    async with reports.session(aggregate=False) as db:
        yield db
