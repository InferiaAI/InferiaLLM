"""
Database configuration and session management.
Using SQLAlchemy with asyncpg.
"""

from sqlalchemy.engine import URL, make_url
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker
from sqlalchemy.orm import declarative_base

from api_gateway.config import settings

DATABASE_URL = settings.database_url


def engine_options(dsn: str, **connect_args) -> dict:
    """Keep PostgreSQL TLS settings on the driver DSN for all gateway pools."""
    url = make_url(dsn)
    if url.drivername not in ("postgres", "postgresql", "postgresql+asyncpg"):
        raise ValueError("Database URL must use PostgreSQL")
    url = url.set(drivername="postgresql+asyncpg")
    # SQLAlchemy turns URL query parameters into keyword arguments. asyncpg
    # accepts sslmode and certificate paths only as part of the connection URL.
    tls = {k: v for k, v in url.query.items() if k.startswith("ssl") and k != "ssl"}
    if tls:
        if "ssl" in url.query:
            raise ValueError("Use sslmode for PostgreSQL TLS settings")
        connect_args["dsn"] = URL.create("postgresql", query=tls).render_as_string()
        url = url.difference_update_query(tls)
    # Database timestamps use UTC, including defaults supplied by now().
    connect_args["server_settings"] = {"timezone": "UTC"}
    return {"url": url, "connect_args": connect_args}


engine = create_async_engine(
    **engine_options(DATABASE_URL),
    echo=False,
    hide_parameters=True,
    future=True,
    pool_pre_ping=True,
    pool_recycle=1800,
    # Bound connections per process. Sudden stream completions should queue
    # briefly here instead of exhausting the server's remaining slots.
    pool_size=settings.database_pool_size,
    max_overflow=settings.database_max_overflow,
)

AsyncSessionLocal = async_sessionmaker(
    engine,
    expire_on_commit=False,
    autoflush=False,
)

Base = declarative_base()


async def get_db():
    """Dependency for getting async DB session."""
    async with AsyncSessionLocal() as session:
        try:
            yield session
        finally:
            await session.close()
