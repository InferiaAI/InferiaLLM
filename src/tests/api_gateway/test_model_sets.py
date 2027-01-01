"""Saved configurations use dashboard identity and never grant inference access."""

import asyncio
import os
from pathlib import Path
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from pydantic import ValidationError
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.schema import CreateSchema, DropSchema

from api_gateway.db.database import Base, get_db
from api_gateway.db.models import (
    AuditLog,
    Deployment,
    Organization,
    Role,
    User,
    UserOrganization,
)
from api_gateway.management.model_sets import ModelSetConfig
from api_gateway.management.router import router
from api_gateway.rbac import middleware
from api_gateway.rbac.auth import auth_service
from common.exception_handlers import register_exception_handlers

BASE = "/api/management/model-sets"
CHAT, SECOND, AUDIO, FOREIGN, HIDDEN = (str(uuid4()) for _ in range(5))
REVIEW = dict(name="Peer review", mode="review", primary_id=CHAT, secondary_id=SECOND)
VOICE = dict(
    name="Voice", mode="voice", primary_id=CHAT, transcription_id=AUDIO, speech_id=AUDIO
)


@pytest.mark.parametrize(
    "change",
    [
        {"name": "  "},
        {"name": "a" * 81},
        {"voice": "a" * 65},
        {"instructions": "a" * 2001},
        {"primary_id": "bad"},
        {"secondary_id": None},
        {"secondary_id": CHAT},
        {"mode": "voice"},
        {"speech_id": AUDIO},
        {"transcription_id": AUDIO},
        {"temperature": -0.01},
        {"temperature": 2.1},
        {"temperature": True},
        {"temperature": float("nan")},
        {"timeout_seconds": 4},
        {"timeout_seconds": 181},
        {"max_tokens": 0},
        {"max_tokens": 4097},
        {"org_id": "other"},
        {"api_key": "ignored"},
        {"endpoint": "https://invalid.test"},
    ],
)
def test_rejects_invalid_configuration(change):
    with pytest.raises(ValidationError):
        ModelSetConfig.model_validate(REVIEW | change)


@pytest_asyncio.fixture
async def site(monkeypatch):
    dsn = os.getenv("TEST_DATABASE_URL")
    if not dsn:
        pytest.skip("requires TEST_DATABASE_URL")
    schema = f"model_sets_test_{uuid4().hex}"
    engine = create_async_engine(
        dsn.replace("postgresql://", "postgresql+asyncpg://"),
        execution_options={"schema_translate_map": {None: schema}},
    )
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    migration = (
        Path(__file__).parents[2] / "infra/schema/migrations/20261231f_model_sets.sql"
    )
    tables = [
        m.__table__
        for m in (AuditLog, Deployment, Organization, Role, User, UserOrganization)
    ]
    try:
        async with engine.begin() as conn:
            await conn.execute(CreateSchema(schema))
            await conn.run_sync(Base.metadata.create_all, tables=tables)
            await conn.execute(text(f"SET LOCAL search_path TO {schema}"))
            for _ in range(2):
                await conn.execute(text(migration.read_text()))
        try:
            users = {}
            async with sessions.begin() as db:
                db.add_all([Organization(id=o, name=o) for o in ("site", "other")])
                db.add_all(
                    [
                        Role(
                            name="operator",
                            permissions=[
                                f"deployment:{a}"
                                for a in ("list", "create", "update", "delete")
                            ],
                        ),
                        Role(name="viewer", permissions=["deployment:list"]),
                    ]
                )
                for name in ("operator", "viewer", "foreign"):
                    users[name] = User(
                        id=name, email=f"{name}@example.test", password_hash="unused"
                    )
                    db.add(users[name])
                await db.flush()
                for name in users:
                    db.add(
                        UserOrganization(
                            user_id=name,
                            org_id="other" if name == "foreign" else "site",
                            role="viewer" if name == "viewer" else "operator",
                        )
                    )
                for deployment in (CHAT, SECOND, AUDIO, FOREIGN, HIDDEN):
                    db.add(
                        Deployment(
                            id=UUID(deployment),
                            org_id="other" if deployment == FOREIGN else "site",
                            model_name=deployment,
                            endpoint="https://private.test",
                            model_type="audio_generation"
                            if deployment == AUDIO
                            else "inference",
                            auto_replica_parent_id=UUID(CHAT)
                            if deployment == HIDDEN
                            else None,
                        )
                    )

            def headers(name):
                token = auth_service.create_access_token(
                    users[name], "other" if name == "foreign" else "site", "operator"
                )
                return {"Authorization": f"Bearer {token}"}

            async def get_session():
                async with sessions() as session:
                    yield session

            monkeypatch.setattr(middleware.settings, "auth_provider", "local")
            monkeypatch.setattr(middleware, "_auth_cache", {})
            monkeypatch.setattr(middleware, "AsyncSessionLocal", sessions)
            gateway = FastAPI()
            register_exception_handlers(gateway)
            gateway.include_router(router)
            gateway.middleware("http")(middleware.auth_middleware)
            gateway.dependency_overrides[get_db] = get_session
            root = FastAPI()
            root.mount("/api", gateway)
            async with AsyncClient(
                transport=ASGITransport(app=root), base_url="http://test"
            ) as client:
                yield client, headers, sessions
        finally:
            async with engine.begin() as conn:
                await conn.execute(DropSchema(schema, cascade=True))
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_bearer_permissions_and_ownership(site):
    client, headers, sessions = site
    assert (await client.get(BASE)).status_code == 401
    assert (
        await client.get(BASE, headers={"Authorization": "Bearer invalid"})
    ).status_code == 401
    assert (await client.get(BASE, headers=headers("viewer"))).json() == {
        "items": [],
        "total": 0,
    }
    assert (
        await client.post(BASE, headers=headers("viewer"), json=REVIEW)
    ).status_code == 403
    client.headers.update(headers("operator"))
    for data in (
        REVIEW | {"secondary_id": i}
        for i in (AUDIO, FOREIGN, HIDDEN, CHAT, str(uuid4()))
    ):
        assert (await client.post(BASE, json=data)).status_code == 422
    for change in (
        {"speech_id": None},
        {"transcription_id": SECOND},
        {"secondary_id": SECOND},
    ):
        assert (await client.post(BASE, json=VOICE | change)).status_code == 422
    assert (
        await client.post(BASE, json=REVIEW | {"api_key": "secret"})
    ).status_code == 422
    response = await client.post(BASE, json=VOICE)
    assert response.status_code == 201
    item = response.json()
    assert item["version"] == 1 and item["voice"] == "alloy"
    assert "private.test" not in response.text and "org_id" not in item
    path = BASE + "/" + item["id"]
    assert (await client.get(path, headers=headers("viewer"))).json() == item
    assert (await client.get(path, headers=headers("foreign"))).status_code == 404
    assert (await client.get(BASE, headers=headers("foreign"))).json() == {
        "items": [],
        "total": 0,
    }
    for name, status in (("viewer", 403), ("foreign", 404)):
        assert (
            await client.put(path + "?version=1", headers=headers(name), json=VOICE)
        ).status_code == status
        assert (
            await client.delete(path + "?version=1", headers=headers(name))
        ).status_code == status
    async with sessions() as db:
        assert len((await db.scalars(select(AuditLog))).all()) == 1


@pytest.mark.asyncio
async def test_pagination_competing_edits_and_atomic_audit(site):
    client, headers, sessions = site
    client.headers.update(headers("operator"))
    response = await client.post(
        BASE, json=REVIEW | {"instructions": "private instructions"}
    )
    assert response.status_code == 201
    item = response.json()
    path = BASE + "/" + item["id"]
    assert (await client.post(BASE, json=REVIEW)).status_code == 409
    voice = (await client.post(BASE, json=VOICE)).json()
    assert (await client.get(BASE + "?limit=1&offset=1")).json() == {
        "items": [voice],
        "total": 2,
    }
    assert (await client.get(BASE + "?offset=5")).json() == {"items": [], "total": 2}
    assert (await client.get(BASE + "?limit=101")).status_code == 422
    assert (await client.put(path, json=VOICE)).status_code == 422
    assert (await client.delete(path)).status_code == 422
    writes = await asyncio.gather(
        *(
            client.put(
                path + "?version=1", json=REVIEW | {"mode": "compare", "name": name}
            )
            for name in ("First", "Second")
        )
    )
    assert sorted(r.status_code for r in writes) == [200, 409]
    saved = next(r.json() for r in writes if r.status_code == 200)
    assert saved["version"] == 2 and saved["mode"] == "compare"
    assert (await client.get(path)).json() == saved
    assert (await client.delete(path + "?version=1")).status_code == 409
    assert (await client.delete(path + "?version=2")).status_code == 204
    assert (await client.get(path)).status_code == 404
    async with sessions() as db:
        events = (
            await db.scalars(
                select(AuditLog)
                .where(AuditLog.resource_id == item["id"])
                .order_by(AuditLog.timestamp)
            )
        ).all()
        assert [e.action for e in events] == [
            "model_set.create",
            "model_set.update",
            "model_set.delete",
        ]
        assert [e.details["version"] for e in events] == [1, 2, 2]
        assert all(
            e.org_id == "site"
            and e.user_id == "operator"
            and set(e.details) == {"mode", "version"}
            for e in events
        )


@pytest.mark.asyncio
async def test_voice_rejects_reversed_single_task_models(site):
    client, headers, sessions = site
    client.headers.update(headers("operator"))
    synthesis = uuid4()
    async with sessions.begin() as db:
        row = await db.get(Deployment, UUID(AUDIO))
        row.engine = "vllm"
        db.add(Deployment(id=synthesis, model_name="speaker", org_id="site",
                          model_type="audio_generation", engine="vllm-omni"))
    assert (await client.post(BASE, json=VOICE)).status_code == 422
    voice = VOICE | {"speech_id": str(synthesis)}
    assert (await client.post(BASE, json=voice | {"transcription_id": str(synthesis)})).status_code == 422
    assert (await client.post(BASE, json=voice)).status_code == 201


@pytest.mark.asyncio
async def test_options_are_bounded_and_do_not_substitute_missing_models(site):
    client, headers, sessions = site
    path = "/api/management/deployment-options"
    async with sessions.begin() as db:
        for dep in (CHAT, SECOND, FOREIGN, HIDDEN, AUDIO):
            row = await db.get(Deployment, UUID(dep))
            row.state = "FAILED" if dep == SECOND else "RUNNING"
        row = await db.get(Deployment, UUID(CHAT))
        row.model_name = "team_%"
        for i in range(55):
            db.add(Deployment(model_name=f"team-{i}", org_id="site", state="READY"))
    assert (await client.get(path, params={"kind": "inference"})).status_code == 401
    client.headers.update(headers("viewer"))
    first = (await client.get(path, params={"kind": "inference"})).json()
    assert first["more"] and len(first["items"]) == 50
    assert set(first["items"][0]) == {"id", "name", "model_type", "engine", "status"}
    filtered = (await client.get(path, params={"kind": "inference", "q": "_%"})).json()
    assert [row["id"] for row in filtered["items"]] == [CHAT]
    params = {"kind": "inference", "selected": [CHAT, FOREIGN, SECOND], "q": "other"}
    selected = (await client.get(path, params=params)).json()
    assert selected == filtered
    audio = (await client.get(path, params={"kind": "audio_generation"})).json()
    assert [row["id"] for row in audio["items"]] == [AUDIO]
    params["selected"] = [CHAT, FOREIGN, SECOND, HIDDEN]
    assert (await client.get(path, params=params)).status_code == 422
