"""Provision the API gateway schema and initial local administrator."""

import argparse
import asyncio
import logging

from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from api_gateway.db.database import DATABASE_URL, Base
from api_gateway.rbac.initialization import initialize_default_org

logger = logging.getLogger(__name__)


async def bootstrap(reset: bool = False):
    if not DATABASE_URL:
        raise RuntimeError("DATABASE_URL must be set for database bootstrap")

    engine = create_async_engine(
        DATABASE_URL,
        hide_parameters=True,
        connect_args={"server_settings": {"timezone": "UTC"}},
    )
    try:
        # Include schema creation and any explicitly requested reset in the
        # transaction. A failed seed must fail the CLI and roll back its changes.
        async with engine.begin() as conn:
            if reset:
                logger.warning("Dropping all API gateway tables before recreation")
                await conn.run_sync(Base.metadata.drop_all)
            await conn.run_sync(Base.metadata.create_all)
            async with AsyncSession(conn, expire_on_commit=False) as session:
                await initialize_default_org(session)
    finally:
        await engine.dispose()
    logger.info("API gateway bootstrap complete")


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    parser = argparse.ArgumentParser(description="Bootstrap API Gateway DB state.")
    parser.add_argument(
        "--reset",
        action="store_true",
        help="Drop and recreate API Gateway tables before bootstrapping.",
    )
    args = parser.parse_args()
    asyncio.run(bootstrap(reset=args.reset))
