import asyncio
import os
import time
from datetime import date, timedelta
from unittest.mock import AsyncMock, Mock

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from unified_web import accounting


def test_local_transport_only_for_the_unified_gateway(monkeypatch):
    monkeypatch.setenv("APP_PORT", "8123")
    for host in ("localhost", "127.0.0.1", "[::1]"):
        assert accounting.is_local_gateway(f"http://{host}:8123/api/")
    for url in (
        "http://localhost:8000/api",
        "https://localhost:8123/api",
        "http://gateway:8123/api",
        "http://localhost:8123/other",
    ):
        assert not accounting.is_local_gateway(url)


@pytest.mark.asyncio
async def test_usage_has_an_isolated_session(monkeypatch):
    db = AsyncMock()
    session = Mock(return_value=db)
    monkeypatch.setattr(accounting, "AsyncSessionLocal", session)
    write = AsyncMock()
    monkeypatch.setattr(accounting.policy_engine, "increment_redis_only", write)
    persist = AsyncMock()
    monkeypatch.setattr(accounting, "_write_usage", persist)
    await accounting.LocalAccounting().track_usage(
        "user", "model", {"total_tokens": 37}
    )
    write.assert_awaited_once_with(
        db.__aenter__.return_value, "user", "model", {"total_tokens": 37}
    )
    db.__aexit__.assert_awaited_once()
    persist.assert_awaited_once()


@pytest.mark.asyncio
async def test_backpressure_and_disconnect_do_not_lose_accepted_writes():
    started = asyncio.Event()
    release = asyncio.Event()
    written = []

    async def persist(rows):
        started.set()
        await release.wait()
        written.extend(rows)

    writer = accounting._Writer("logs", persist, 2, 0.05)
    tasks = [asyncio.create_task(writer.submit(i)) for i in range(10)]
    await started.wait()
    assert len(writer.queue) == 2  # two being written and two waiting
    assert not any(task.done() for task in tasks)
    tasks[0].cancel()
    release.set()
    await asyncio.gather(*tasks, return_exceptions=True)
    await writer.drain()
    assert written == list(range(10))


@pytest.mark.asyncio
async def test_isolate_a_rejected_row_and_do_not_replay_unknown_commits():
    written = []

    async def persist(rows):
        if "bad" in rows:
            raise IntegrityError("foreign key", {}, Exception())
        written.extend(rows)

    writer = accounting._Writer("logs", persist, 3, 0.05)
    results = await asyncio.gather(
        *(writer.submit(i) for i in [1, "bad", 2]), return_exceptions=True
    )
    assert written == [1, 2]
    assert isinstance(results[1], RuntimeError)
    assert results[0] is results[2] is None

    uncertain = AsyncMock(side_effect=ConnectionError())
    writer = accounting._Writer("usage", uncertain, 2, 0.05)
    failures = await asyncio.gather(
        writer.submit(1), writer.submit(2), return_exceptions=True
    )
    assert all(isinstance(error, RuntimeError) for error in failures)
    uncertain.assert_awaited_once()


@pytest.mark.asyncio
async def test_usage_batch_roundtrip(monkeypatch):
    """Exercise the actual writer against a temporary PostgreSQL table."""
    dsn = os.environ.get("TEST_DATABASE_URL")
    if not dsn:
        pytest.skip("TEST_DATABASE_URL is required")
    engine = create_async_engine(
        dsn.replace("postgresql://", "postgresql+asyncpg://", 1)
    )
    count = int(os.environ.get("INFERIA_TEST_USAGE_EVENTS", "513"))
    assert count >= 256
    writes = 0

    async def persist(rows):
        nonlocal writes
        writes += 1
        await accounting._write_usage(rows)

    writer = accounting._Writer("usage", persist, 64, 0.004)
    day = date(2026, 12, 31)
    usage = dict(prompt_tokens=3000, completion_tokens=1000, total_tokens=4000)
    try:
        async with engine.connect() as conn:
            # A dedicated connection and transaction-local search path keep
            # the real usage_stats table completely out of the benchmark.
            await conn.execute(text("SET search_path TO pg_temp"))
            await conn.execute(
                text("""
                CREATE TEMP TABLE usage_stats (
                  id text PRIMARY KEY, user_id text NOT NULL, model text NOT NULL,
                  date date NOT NULL, prompt_tokens bigint NOT NULL,
                  completion_tokens bigint NOT NULL, total_tokens bigint NOT NULL,
                  request_count bigint NOT NULL, created_at timestamp, updated_at timestamp,
                  CONSTRAINT _user_daily_model_usage_uc UNIQUE (user_id, date, model)
                )
            """)
            )
            await conn.commit()
            monkeypatch.setattr(
                accounting, "AsyncSessionLocal", async_sessionmaker(conn)
            )
            started = time.perf_counter()
            for offset in range(0, count, 512):
                await asyncio.gather(
                    *(
                        writer.submit((day, "hot", "model", usage))
                        for _ in range(min(512, count - offset))
                    )
                )
            await writer.drain()
            elapsed = time.perf_counter() - started
            print(
                f"daily counters: {count} events, {writes} transactions in {elapsed:.3f}s"
            )
            assert writes <= (count + 63) // 64
            await asyncio.gather(
                writer.submit((day, "other", "model", usage)),
                writer.submit((day, "hot", "another", usage)),
                writer.submit((day + timedelta(days=1), "hot", "model", usage)),
            )
            rows = (
                await conn.execute(
                    text("""
                SELECT user_id, date, model, request_count, prompt_tokens, completion_tokens, total_tokens
                FROM usage_stats ORDER BY request_count DESC
            """)
                )
            ).all()
            assert len(rows) == 4
            assert tuple(rows[0]) == (
                "hot",
                day,
                "model",
                count,
                count * 3000,
                count * 1000,
                count * 4000,
            )
            assert all(tuple(row)[3:] == (1, 3000, 1000, 4000) for row in rows[1:])
    finally:
        await engine.dispose()
