"""A site can use its own PostgreSQL database, credentials and TLS policy."""

import os
from unittest.mock import AsyncMock, patch

import pytest
from sqlalchemy.engine import make_url

from cli import init


@pytest.mark.asyncio
async def test_init_and_migrate_use_the_same_database():
    env = {
        "PG_ADMIN_USER": "admin",
        "PG_ADMIN_PASSWORD": "admin@:/#",
        "DATABASE_URL": (
            "postgresql+asyncpg://SiteOwner:p%40%2F%23@[::1]:5543/site_a"
            "?sslmode=verify-full&sslrootcert=%2Fetc%2Froot.pem"
        ),
    }
    conn = AsyncMock()
    conn.fetchval.side_effect = [None, "'password'", None]
    with (
        patch.dict(os.environ, env, clear=True),
        patch.object(init.asyncpg, "connect", return_value=conn) as connect,
        patch.object(init, "_execute_schema") as schema,
        patch.object(init, "_apply_migrations") as migrate,
        patch.object(init, "_bootstrap_api_gateway") as seed,
    ):
        await init._init()
        await init.run_migrations()

    owner = make_url(env["DATABASE_URL"]).set(drivername="postgresql")
    admin = owner.set(username="admin", password=env["PG_ADMIN_PASSWORD"])
    assert [make_url(c.args[0]) for c in connect.await_args_list] == [
        admin.set(database="template1"),
        admin,
    ]
    conn.fetchval.assert_any_await("SELECT quote_literal($1)", "p@/#")
    assert 'CREATE ROLE "SiteOwner"' in conn.execute.await_args_list[0].args[0]
    assert make_url(schema.await_args.args[0]) == owner
    assert [make_url(c.args[0]) for c in migrate.await_args_list] == [owner, owner]
    assert make_url(seed.call_args.args[0]) == owner


def test_split_variables_keep_raw_password_and_override_url():
    env = {
        "DATABASE_URL": "postgresql://user:urlpw@db/default?sslmode=require",
        "INFERIA_DB": "site",
        "INFERIA_DB_PASSWORD": "literal%2F",
        "PG_PORT": "5544",
    }
    with patch.dict(os.environ, env, clear=True):
        url = init.database_url()
    assert url.database == "site" and url.port == 5544
    assert url.password == "literal%2F"
    assert url.query == {"sslmode": "require"}


def test_split_variables_default_to_inferia():
    env = {
        "INFERIA_DB_USER": "site_owner",
        "INFERIA_DB_PASSWORD": "raw",
        "PG_HOST": "db",
        "PG_PORT": "5432",
    }
    with patch.dict(os.environ, env, clear=True):
        assert init.database_url().database == "inferia"
