"""
Database configuration and session management.
Using SQLAlchemy with asyncpg.
"""

from api_gateway.config import settings
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker
from sqlalchemy.ext.declarative import declarative_base

# Provided Connection String
# Note: Ensure we use the sqlalchemy-compatible URL from settings
DATABASE_URL = settings.database_url
if DATABASE_URL.startswith("postgresql://"):
    DATABASE_URL = DATABASE_URL.replace("postgresql://", "postgresql+asyncpg://", 1)

engine = create_async_engine(
    DATABASE_URL,
    echo=False,
    hide_parameters=True,
    future=True,
    pool_pre_ping=True,
    pool_recycle=1800,
    # Bound connections per process. Sudden stream completions should queue
    # briefly here instead of exhausting the server's remaining slots.
    pool_size=settings.database_pool_size,
    max_overflow=settings.database_max_overflow,
    # Columns are timestamp without time zone holding UTC; func.now() defaults
    # follow the session timezone, so pin it rather than trust the server's.
    connect_args={"server_settings": {"timezone": "UTC"}},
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
