"""Limits and routing for the SQL used by the dashboard."""

import asyncio
import inspect
import os
from unittest.mock import Mock

import pytest
from fastapi import HTTPException
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from api_gateway.db.database import engine_options
from api_gateway.db.reporting import Reports, aggregate_report, detail_report
from api_gateway.management import insights


def test_tls_settings_reach_asyncpg_as_dsn_options():
    options = engine_options(
        "postgresql://reader@db/site?sslmode=verify-full&sslrootcert=%2Fca.pem",
        timeout=3,
    )
    url = options["url"]
    args = options["connect_args"]
    assert url.drivername == "postgresql+asyncpg" and not url.query
    assert args["timeout"] == 3 and args["server_settings"] == {"timezone": "UTC"}
    assert make_url(args["dsn"]).query == {
        "sslmode": "verify-full",
        "sslrootcert": "/ca.pem",
    }


@pytest.mark.parametrize(
    "route,dependency",
    [
        ("performance", aggregate_report),
        ("summary", aggregate_report),
        ("timeseries", aggregate_report),
        ("top_models", aggregate_report),
        ("filters", detail_report),
        ("top_ips", detail_report),
        ("logs", detail_report),
    ],
)
def test_replica_scope(route, dependency):
    fn = getattr(insights, f"get_insights_{route}")
    parameter = inspect.signature(fn).parameters["db"]
    assert parameter.default.dependency is dependency
    assert parameter.default.scope == "function"


@pytest.mark.asyncio
async def test_report_deadline_rejection_and_recovery():
    reports = Reports(async_sessionmaker(), url="", limit=1, timeout_ms=50)
    async with reports.session(aggregate=False):
        with pytest.raises(HTTPException) as busy:
            async with reports.session(aggregate=True):
                pytest.fail("excess report admitted")
        assert busy.value.status_code == 503
        assert "Retry-After" in busy.value.headers
    with pytest.raises(HTTPException) as timeout:
        async with reports.session(aggregate=True):
            await asyncio.sleep(1)
    assert timeout.value.status_code == 503
    assert reports.inflight == 0


@pytest.mark.asyncio
async def test_reader_outage_never_spills_traffic_to_primary():
    primary = Mock()
    reports = Reports(primary, url="", limit=2, timeout_ms=500)
    reports.reader = Mock(side_effect=OSError("private diagnostic"))
    with pytest.raises(HTTPException) as error:
        async with reports.session(aggregate=True):
            pytest.fail("failed connection was used")
    assert error.value.status_code == 503 and "private" not in str(error.value.detail)
    primary.assert_not_called()
    assert reports.inflight == 0


@pytest.mark.asyncio
async def test_postgres_read_only_scope_does_not_leak_to_the_next_request():
    dsn = os.getenv("TEST_DATABASE_URL")
    if not dsn:
        pytest.skip("TEST_DATABASE_URL is required")
    engine = create_async_engine(
        dsn.replace("postgresql://", "postgresql+asyncpg://", 1),
        pool_size=1,
        max_overflow=0,
    )
    primary = async_sessionmaker(engine)
    # Separate physical connections to the same test database stand in for
    # the two roles. A distinct backend PID verifies the routing boundary.
    reports = Reports(primary, url=dsn, limit=2, timeout_ms=5000)
    try:
        async with primary() as db:
            original_pid = await db.scalar(text("SELECT pg_backend_pid()"))
            original_timeout = await db.scalar(text("SHOW statement_timeout"))
        for aggregate in [True, False]:
            async with reports.session(aggregate=aggregate) as db:
                pid = await db.scalar(text("SELECT pg_backend_pid()"))
                assert (pid != original_pid) is aggregate
                assert await db.scalar(text("SHOW transaction_read_only")) == "on"
                assert await db.scalar(text("SHOW statement_timeout")) == "5s"
        async with primary() as db:
            assert await db.scalar(text("SELECT pg_backend_pid()")) == original_pid
            assert await db.scalar(text("SHOW transaction_read_only")) == "off"
            assert await db.scalar(text("SHOW statement_timeout")) == original_timeout
    finally:
        await reports.close()
        await engine.dispose()
