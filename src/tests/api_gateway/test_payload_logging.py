"""Payload capture is opt-in, including through the sandbox and delayed writes."""

import os
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from api_gateway.db.models import InferenceLog, Organization
from api_gateway.gateway import router
from api_gateway.policy.engine import PolicyEngine
from api_gateway.schemas.management import OrganizationCreate, OrganizationResponse


def test_organization_defaults_are_private():
    assert not OrganizationCreate(name="site").log_payloads
    assert OrganizationCreate(name="site", log_payloads=True).log_payloads
    assert Organization.log_payloads.default.arg is False
    for value in (False, True, None):
        result = OrganizationResponse(
            id="id", name="site", created_at=datetime.now(), log_payloads=value
        )
        assert result.log_payloads is (value is True)
        org = SimpleNamespace(**result.model_dump(), api_key="creation-only")
        assert "api_key" not in OrganizationResponse.model_validate(org).model_dump()
    assert not router.ResolveContextResponse(valid=True).log_payloads


@pytest.mark.asyncio
@pytest.mark.parametrize("sandbox", [True, False])
@pytest.mark.parametrize(
    "org", [{}, {"log_payloads": None}, {"log_payloads": False}, {"log_payloads": True}]
)
async def test_context_requires_organization_opt_in(monkeypatch, sandbox, org):
    engine = PolicyEngine()
    engine.verify_api_key = AsyncMock(
        return_value=SimpleNamespace(org_id="site", deployment_id=None, id="k")
    )
    engine._fetch_inference_token = AsyncMock(return_value=(None, None))
    monkeypatch.setattr(router, "policy_engine", engine)
    monkeypatch.setattr(router, "worker_replicas", AsyncMock(return_value=None))
    dep = SimpleNamespace(
        id=uuid4(),
        model_name="test",
        org_id="site",
        state="READY",
        engine="vllm",
        configuration={},
        endpoint="https://backend.test",
        inference_model="test",
        policies={},
    )
    result = MagicMock()
    result.first.return_value = dep, SimpleNamespace(**org)
    result.scalars.return_value.all.return_value = []
    db = AsyncMock()
    db.execute.return_value = result
    request = router.ResolveContextRequest(
        model="test", api_key="sandbox:site:user" if sandbox else "key", sandbox=sandbox
    )
    response = await router.resolve_inference_context(request, db)
    assert response.valid
    assert response.log_payloads is (org.get("log_payloads") is True)


@pytest.mark.asyncio
async def test_metadata_only_rows_need_no_additional_database_work():
    session = AsyncMock()
    await router.enforce_payload_preference(
        session, [InferenceLog(request_payload=None)]
    )
    session.scalars.assert_not_called()


@pytest.mark.asyncio
async def test_migration_preserves_choices_and_stale_batch_cannot_override_them():
    dsn = os.getenv("TEST_DATABASE_URL")
    if not dsn:
        pytest.skip("requires TEST_DATABASE_URL")
    migration = (
        Path(__file__).parents[2]
        / "infra/schema/migrations/20261231e_payload_logging.sql"
    )
    engine = create_async_engine(dsn.replace("postgresql://", "postgresql+asyncpg://"))
    try:
        async with engine.begin() as conn:
            await conn.execute(text("SET LOCAL search_path TO pg_temp"))
            await conn.execute(
                text(
                    "CREATE TEMP TABLE organizations (id text, log_payloads boolean DEFAULT TRUE)"
                )
            )
            await conn.execute(
                text(
                    "CREATE TEMP TABLE model_deployments (deployment_id uuid, org_id text)"
                )
            )
            await conn.execute(
                text(
                    "INSERT INTO organizations VALUES ('opt-in', true), ('off', false), ('old', NULL)"
                )
            )
            for _ in range(2):
                await conn.execute(text(migration.read_text()))
            await conn.execute(text("INSERT INTO organizations (id) VALUES ('new')"))
            settings = dict(
                (await conn.execute(text("SELECT * FROM organizations"))).all()
            )
            assert settings == {"opt-in": True, "off": False, "old": None, "new": False}

            rows = {}
            for org in (*settings, "missing"):
                deployment_id = uuid4()
                await conn.execute(
                    text("INSERT INTO model_deployments VALUES (:id, :org)"),
                    {"id": deployment_id, "org": org},
                )
                rows[org] = InferenceLog(
                    deployment_id=str(deployment_id),
                    request_payload={"encrypted": True},
                    total_tokens=10,
                )
            async with AsyncSession(conn) as db:
                await router.enforce_payload_preference(db, list(rows.values()))
            assert [org for org, row in rows.items() if row.request_payload] == [
                "opt-in"
            ]
            assert all(row.total_tokens == 10 for row in rows.values())
    finally:
        await engine.dispose()
