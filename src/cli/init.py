import asyncio
import logging
import os
import re
import subprocess
import sys
from pathlib import Path

import asyncpg
from dotenv import load_dotenv
from sqlalchemy.engine import URL, make_url
from sqlalchemy.exc import ArgumentError

from common.extensions import migrate_all

logger = logging.getLogger(__name__)


load_dotenv()

_IDENTIFIER_RE = re.compile(r"^[a-zA-Z_][a-zA-Z0-9_]*$")


def _safe_ident(name: str) -> str:
    if not name:
        return ""
    if not _IDENTIFIER_RE.fullmatch(name):
        raise ValueError(f"Unsafe SQL identifier: {name}")
    return name


def _require_env(name: str, fallback: str | None = None) -> str:
    value = os.getenv(name) or fallback
    if not value:
        raise RuntimeError(f"Missing required environment variable: {name}")
    return value


def database_url() -> URL:
    """Resolve the same PostgreSQL target for the container probe, init and migrate."""
    raw = os.getenv("DATABASE_URL")
    try:
        url = make_url(raw) if raw else URL.create("postgresql")
    except (ArgumentError, ValueError):
        raise RuntimeError("Invalid DATABASE_URL") from None
    if url.drivername not in ("postgres", "postgresql", "postgresql+asyncpg"):
        raise RuntimeError("DATABASE_URL must use PostgreSQL")
    # Keep the legacy split settings, including raw passwords, as overrides.
    # SQLAlchemy decodes URL credentials for CREATE ROLE and escapes them on render.
    host = os.getenv("PG_HOST") if raw else _require_env("PG_HOST")
    port = os.getenv("PG_PORT") if raw else _require_env("PG_PORT")
    return url.set(
        drivername="postgresql",
        username=_safe_ident(_require_env("INFERIA_DB_USER", url.username)),
        password=_require_env("INFERIA_DB_PASSWORD", url.password),
        database=_safe_ident(os.getenv("INFERIA_DB") or url.database or "inferia"),
        host=host or url.host,
        port=int(port) if port else url.port,
    )


BASE_DIR = Path(__file__).parent.parent
SCHEMA_DIR = BASE_DIR / "infra" / "schema"

# Path to API Gateway bootstrap script
API_GATEWAY_BOOTSTRAP_SCRIPT = BASE_DIR / "api_gateway" / "bootstrap_db.py"


MIGRATIONS_DIR = SCHEMA_DIR / "migrations"


_MIGRATION_LOCK_ID = 0x1EF1A0  # any fixed int64, shared by every runner


async def _apply_migrations(dsn: str):
    """Apply core's migrations, then those of installed extensions."""
    await _apply_core_migrations(dsn)
    await migrate_all(dsn)


async def _apply_core_migrations(dsn: str):
    """Apply any unapplied SQL migrations from the migrations directory.

    Supports @SPLIT@ marker to separate transactional and concurrent chunks.
    Migrations split on @SPLIT@ are executed in two phases:
    1. Transactional chunk (before @SPLIT@) - runs inside BEGIN/COMMIT
    2. Concurrent chunk (after @SPLIT@) - runs outside transaction (for CREATE INDEX CONCURRENTLY, etc.)
    """
    if not MIGRATIONS_DIR.exists():
        return

    migration_files = sorted(
        f for f in MIGRATIONS_DIR.iterdir()
        if f.suffix == ".sql" and f.name[0].isdigit()
    )
    if not migration_files:
        return

    conn = await asyncpg.connect(dsn)
    try:
        # Services that boot together all run migrations, so take a lock first.
        # Poll rather than block in pg_advisory_lock: a session waiting inside
        # that call holds a snapshot, and a CREATE INDEX CONCURRENTLY chunk in
        # the lock holder would wait on it forever. Closing the connection
        # releases the lock.
        while not await conn.fetchval(
            "SELECT pg_try_advisory_lock($1)", _MIGRATION_LOCK_ID
        ):
            await asyncio.sleep(0.5)

        # Create tracking table if it doesn't exist
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS schema_migrations (
                filename VARCHAR PRIMARY KEY,
                applied_at TIMESTAMP DEFAULT now()
            )
        """)

        applied = {
            row["filename"]
            for row in await conn.fetch("SELECT filename FROM schema_migrations")
        }

        for mf in migration_files:
            if mf.name in applied:
                continue
            print(f"[inferia:init] Applying migration: {mf.name}")

            sql_content = mf.read_text()
            chunks = sql_content.split("-- @SPLIT@")

            # First chunk (transactional)
            if chunks:
                transactional_sql = chunks[0].strip()
                if transactional_sql:
                    try:
                        async with conn.transaction():
                            await conn.execute(transactional_sql)
                    except Exception as e:
                        print(f"[inferia:init] Migration failed ({mf.name}): {e}")
                        raise

            # Subsequent chunks (concurrent, outside transaction)
            for i, concurrent_sql in enumerate(chunks[1:], start=1):
                concurrent_sql = concurrent_sql.strip()
                if concurrent_sql:
                    try:
                        print(f"[inferia:init] Applying migration {mf.name} (concurrent chunk {i})")
                        await conn.execute(concurrent_sql)
                    except Exception as e:
                        print(f"[inferia:init] Concurrent chunk {i} failed ({mf.name}): {e}")
                        raise

            # Mark migration as applied only after all chunks (transactional + concurrent) succeed
            try:
                async with conn.transaction():
                    await conn.execute(
                        "INSERT INTO schema_migrations (filename) VALUES ($1)",
                        mf.name,
                    )
            except Exception as e:
                print(f"[inferia:init] Failed to record migration ({mf.name}): {e}")
                raise
    finally:
        await conn.close()


async def _execute_schema(dsn: str, sql_file: Path, label: str):
    if not sql_file.exists():
        print(f"[inferia:init] Skipping schema (not found): {label}")
        return

    print(f"[inferia:init] Applying schema: {label}")
    conn = await asyncpg.connect(dsn)

    try:
        await conn.execute("BEGIN")
        await conn.execute(sql_file.read_text())
        await conn.execute("COMMIT")

    except (
        asyncpg.DuplicateObjectError,
        asyncpg.DuplicateTableError,
        asyncpg.DuplicateFunctionError,
        asyncpg.DuplicatePreparedStatementError,
        asyncpg.UniqueViolationError,
    ) as e:
        # Idempotent behavior: schema already applied
        print(
            f"[inferia:init] Schema already initialized, skipping ({label}): "
            f"{e.__class__.__name__}"
        )

    finally:
        await conn.close()


def _bootstrap_api_gateway(database_url: str):
    if not API_GATEWAY_BOOTSTRAP_SCRIPT.exists():
        raise RuntimeError(
            f"API Gateway bootstrap script not found: {API_GATEWAY_BOOTSTRAP_SCRIPT}"
        )

    print(
        "[inferia:init] Bootstrapping API Gateway database (tables, default org, super admin)"
    )

    # --------------------------------------------------
    # Minimal, api_gateway-scoped environment ONLY
    # --------------------------------------------------
    clean_env = {
        # Required runtime basics
        "PYTHONPATH": os.getenv("PYTHONPATH", ""),
        "PATH": os.getenv("PATH", ""),
        "VIRTUAL_ENV": os.getenv("VIRTUAL_ENV", ""),
        # API Gateway DB - Explicitly passed
        "DATABASE_URL": database_url,
        # Envs for Super Admin creation (passed from current env)
        "SUPERADMIN_EMAIL": os.getenv("SUPERADMIN_EMAIL", ""),
        "SUPERADMIN_PASSWORD": os.getenv("SUPERADMIN_PASSWORD", ""),
        "DEFAULT_ORG_NAME": os.getenv("DEFAULT_ORG_NAME", ""),
        # Security/Auth secrets required by API Gateway Config
        "INTERNAL_API_KEY": os.getenv("INTERNAL_API_KEY", ""),
        "JWT_SECRET_KEY": os.getenv("JWT_SECRET_KEY", ""),
        # We also need these if config.py requires them to validate settings
        # although defaults are set in config.py now.
        # Optional: logging / runtime
        "ENV": os.getenv("ENV", "local"),
        "PGSSLROOTCERT": os.getenv("PGSSLROOTCERT", ""),
        "PGSSLCERT": os.getenv("PGSSLCERT", ""),
        "PGSSLKEY": os.getenv("PGSSLKEY", ""),
        "PGSSLMODE": os.getenv("PGSSLMODE", ""),
    }

    # Remove empty values
    clean_env = {k: v for k, v in clean_env.items() if v}

    subprocess.run(
        [sys.executable, str(API_GATEWAY_BOOTSTRAP_SCRIPT)],
        check=True,
        env=clean_env,
    )


async def _init():
    url = database_url()
    inferia_db = url.database
    inferia_user = url.username
    role = f'"{inferia_user}"'
    admin = url.set(
        username=_require_env("PG_ADMIN_USER"),
        password=os.getenv("PG_ADMIN_PASSWORD", ""),
    )

    print(f"[inferia:init] Connecting as admin to bootstrap {inferia_db}")
    conn = await asyncpg.connect(
        admin.set(database="template1").render_as_string(hide_password=False)
    )

    try:
        # --------------------------------------------------
        # Create inferia role
        # --------------------------------------------------
        role_exists = await conn.fetchval(
            "SELECT 1 FROM pg_roles WHERE rolname = $1",
            inferia_user,
        )

        if not role_exists:
            print(f"[inferia:init] Creating role: {inferia_user}")
            # Use quote_literal() to safely escape the password and prevent
            # SQL injection from passwords containing single quotes.
            escaped_pw = await conn.fetchval(
                "SELECT quote_literal($1)", url.password
            )
            await conn.execute(
                f"CREATE ROLE {role} LOGIN PASSWORD {escaped_pw}"
            )
        else:
            print(f"[inferia:init] Role exists: {inferia_user}")

        # --------------------------------------------------
        # Create database
        # --------------------------------------------------
        db_exists = await conn.fetchval(
            "SELECT 1 FROM pg_database WHERE datname = $1",
            inferia_db,
        )

        if not db_exists:
            print(f"[inferia:init] Creating database: {inferia_db}")
            await conn.execute(f'CREATE DATABASE "{inferia_db}" OWNER {role}')
        else:
            print(f"[inferia:init] Database exists: {inferia_db}")

    finally:
        await conn.close()

    # --------------------------------------------------
    # Fix schema ownership + privileges
    # --------------------------------------------------
    print(f"[inferia:init] Repairing privileges on {inferia_db}")
    conn = await asyncpg.connect(admin.render_as_string(hide_password=False))
    try:
        await conn.execute(
            f"""
            ALTER SCHEMA public OWNER TO {role};
            GRANT ALL ON SCHEMA public TO {role};
            GRANT ALL ON ALL TABLES IN SCHEMA public TO {role};
            GRANT ALL ON ALL SEQUENCES IN SCHEMA public TO {role};

            ALTER DEFAULT PRIVILEGES IN SCHEMA public
            GRANT ALL ON TABLES TO {role};

            ALTER DEFAULT PRIVILEGES IN SCHEMA public
            GRANT ALL ON SEQUENCES TO {role};
            """
        )
    finally:
        await conn.close()

    # --------------------------------------------------
    # Apply schemas as inferia
    # --------------------------------------------------
    inferia_dsn = url.render_as_string(hide_password=False)

    await _execute_schema(
        inferia_dsn,
        SCHEMA_DIR / "global_schema.sql",
        "global_schema",
    )

    # --------------------------------------------------
    # Apply incremental migrations
    # --------------------------------------------------
    await _apply_migrations(inferia_dsn)

    # --------------------------------------------------
    # Application-level bootstrap (API Gateway only)
    # --------------------------------------------------

    _bootstrap_api_gateway(inferia_dsn)

    print("\n[inferia:init] Bootstrap complete")


def init_databases():
    asyncio.run(_init())


async def run_migrations():
    """Standalone migration runner for existing installations."""
    await _apply_migrations(database_url().render_as_string(hide_password=False))
    print("[inferia:migrate] Done")
