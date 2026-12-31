"""Gateway startup, including real PostgreSQL transactions in isolated schemas."""

import asyncio
import os
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
import pytest_asyncio
from sqlalchemy import func, select, text, update
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.schema import CreateSchema, DropSchema

from api_gateway import app, bootstrap_db
from api_gateway.config import settings
from api_gateway.db.database import Base
from api_gateway.db.models import Organization, Role, User, UserOrganization
from api_gateway.rbac import initialization as seed

pytestmark = pytest.mark.asyncio


@pytest.mark.parametrize("mode", [None, "initialize", "verify", "bad-value", ""])
async def test_gateway_refuses_to_start_on_errors(monkeypatch, mode):
    if mode is None:
        monkeypatch.delenv("INFERIA_BOOTSTRAP_MODE", raising=False)
    else:
        monkeypatch.setenv("INFERIA_BOOTSTRAP_MODE", mode)
    initialize = AsyncMock(side_effect=RuntimeError("seed failed"))
    verify = AsyncMock(side_effect=RuntimeError("seed absent"))
    monkeypatch.setattr(seed, "initialize_default_org", initialize)
    monkeypatch.setattr(seed, "verify_bootstrap", verify)
    expected = {
        None: "seed failed",
        "initialize": "seed failed",
        "verify": "seed absent",
    }
    with pytest.raises(
        RuntimeError, match=expected.get(mode, "INFERIA_BOOTSTRAP_MODE")
    ):
        async with app.lifespan(app.app):
            pytest.fail("A failed bootstrap must stop startup")
    assert initialize.await_count == int(mode in (None, "initialize"))
    assert verify.await_count == int(mode == "verify")


async def test_cli_requires_database(monkeypatch):
    monkeypatch.setattr(bootstrap_db, "DATABASE_URL", "")
    with pytest.raises(RuntimeError, match="DATABASE_URL"):
        await bootstrap_db.bootstrap()


@pytest_asyncio.fixture
async def sessions(monkeypatch):
    dsn = os.getenv("TEST_DATABASE_URL")
    if not dsn:
        pytest.skip("requires TEST_DATABASE_URL")
    schema = f"bootstrap_test_{uuid4().hex}"
    engine = create_async_engine(
        dsn.replace("postgresql://", "postgresql+asyncpg://", 1),
        execution_options={"schema_translate_map": {None: schema}},
    )
    monkeypatch.setattr(settings, "auth_provider", "local")
    monkeypatch.setattr(settings, "superadmin_email", "operator@example.test")
    monkeypatch.setattr(settings, "superadmin_password", "temporary-password")
    monkeypatch.setattr(settings, "default_org_name", "Site")
    tables = [model.__table__ for model in (Role, Organization, User, UserOrganization)]
    try:
        async with engine.begin() as conn:
            await conn.execute(CreateSchema(schema))
            await conn.run_sync(Base.metadata.create_all, tables=tables)
        try:
            yield async_sessionmaker(engine, autoflush=False, expire_on_commit=False)
        finally:
            async with engine.begin() as conn:
                await conn.execute(DropSchema(schema, cascade=True))
    finally:
        await engine.dispose()


async def test_concurrent_initializers_and_read_only_replicas(sessions, monkeypatch):
    async def initialize():
        async with sessions() as db:
            await seed.initialize_default_org(db)

    await asyncio.gather(initialize(), initialize(), initialize())
    monkeypatch.setattr(settings, "superadmin_password", None)
    async with sessions() as db:
        await seed.verify_bootstrap(db)
        assert await db.scalar(text("SHOW transaction_read_only")) == "on"
        for model, n in (
            (Role, 2),
            (Organization, 1),
            (User, 1),
            (UserOrganization, 1),
        ):
            assert await db.scalar(select(func.count()).select_from(model)) == n
        owner = (await db.scalars(select(User))).one()
        assert await db.scalar(select(Organization.log_payloads)) is False
        assert seed.auth_service.verify_password(
            "temporary-password", owner.password_hash
        )

    async with sessions.begin() as db:
        other = Organization(name="Unrelated tenant")
        db.add(other)
        await db.flush()
        db.add(UserOrganization(user_id=owner.id, org_id=other.id, role="member"))
        await db.execute(update(User).values(default_org_id=other.id))
        await db.execute(
            update(Role).where(Role.name == "member").values(permissions=[])
        )
    await initialize()
    async with sessions() as db:
        await seed.verify_bootstrap(db)
        assert await db.scalar(select(User.default_org_id)) == other.id
        assert (
            await db.scalar(
                select(UserOrganization.role).where(UserOrganization.org_id == other.id)
            )
            == "member"
        )
        assert (
            await db.scalar(select(Role.permissions).where(Role.name == "member")) == []
        )

    async with sessions.begin() as db:
        await db.execute(update(UserOrganization).values(role="member"))
    for check in (seed.initialize_default_org, seed.verify_bootstrap):
        async with sessions() as db:
            with pytest.raises(RuntimeError, match="no admin membership"):
                await check(db)
    async with sessions() as db:
        assert list(await db.scalars(select(UserOrganization.role))) == [
            "member",
            "member",
        ]


async def test_failed_hash_rolls_back_seed_and_cli_propagates(sessions, monkeypatch):
    def hash_failure(password):
        raise RuntimeError("password hash failed")

    monkeypatch.setattr(seed.auth_service, "get_password_hash", hash_failure)
    engine = sessions.kw["bind"]
    monkeypatch.setattr(bootstrap_db, "create_async_engine", lambda *a, **kw: engine)
    with pytest.raises(RuntimeError, match="password hash failed"):
        await bootstrap_db.bootstrap()
    async with sessions() as db:
        for model in (Role, Organization, User, UserOrganization):
            assert await db.scalar(select(func.count()).select_from(model)) == 0
        with pytest.raises(RuntimeError, match="built-in roles"):
            await seed.verify_bootstrap(db)


@pytest.mark.parametrize("provider", ["oidc", "inferiaauth"])
async def test_sso_only_sites_and_missing_local_seed(sessions, monkeypatch, provider):
    monkeypatch.setattr(settings, "auth_provider", provider)
    monkeypatch.setattr(settings, "superadmin_email", None)
    monkeypatch.setattr(settings, "superadmin_password", None)
    async with sessions() as db:
        await seed.initialize_default_org(db)
    async with sessions() as db:
        await seed.verify_bootstrap(db)
        assert await db.scalar(select(User.id)) is None
        assert await db.scalar(select(Organization.name)) == "Site"

    monkeypatch.setattr(settings, "auth_provider", "local")
    async with sessions() as db:
        with pytest.raises(RuntimeError, match="SUPERADMIN_EMAIL"):
            await seed.verify_bootstrap(db)
    monkeypatch.setattr(settings, "superadmin_email", "owner@example.test")
    async with sessions() as db:
        with pytest.raises(RuntimeError, match="superadmin is missing"):
            await seed.verify_bootstrap(db)
    async with sessions() as db:
        with pytest.raises(RuntimeError, match="SUPERADMIN_PASSWORD"):
            await seed.initialize_default_org(db)
    async with sessions.begin() as db:
        db.add(
            User(
                email=settings.superadmin_email, password_hash="!external-auth-managed!"
            )
        )
    for check in (seed.initialize_default_org, seed.verify_bootstrap):
        async with sessions() as db:
            with pytest.raises(RuntimeError, match="local password account"):
                await check(db)


async def test_seed_refuses_an_unrelated_organization(sessions):
    async with sessions.begin() as db:
        db.add(Organization(name="Another site"))
    async with sessions() as db:
        with pytest.raises(RuntimeError, match="DEFAULT_ORG_NAME"):
            await seed.initialize_default_org(db)
    async with sessions() as db:
        assert await db.scalar(select(User.id)) is None
        assert await db.scalar(select(UserOrganization.id)) is None
        assert await db.scalar(select(Role.name)) is None


async def test_mismatched_email_cannot_create_a_second_owner(sessions, monkeypatch):
    async with sessions() as db:
        await seed.initialize_default_org(db)
    monkeypatch.setattr(settings, "superadmin_email", "someone-else@example.test")
    async with sessions() as db:
        with pytest.raises(RuntimeError, match="SUPERADMIN_EMAIL"):
            await seed.initialize_default_org(db)
    async with sessions() as db:
        with pytest.raises(RuntimeError, match="superadmin is missing"):
            await seed.verify_bootstrap(db)
        assert list(await db.scalars(select(User.email))) == ["operator@example.test"]
