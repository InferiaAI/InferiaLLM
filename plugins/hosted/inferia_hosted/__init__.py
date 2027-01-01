"""Optional API Gateway extension. Importing this module does no I/O."""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from pathlib import Path

from . import config, ledger


class HostedExtension:
    async def migrate(self, dsn: str):
        if config.enabled():
            await ledger.migrate(dsn)

    def mount(self, app):
        if not config.enabled():
            return
        import httpx
        from fastapi.responses import FileResponse
        from . import accounts, media, proxy, reporting, video_jobs
        from .offer import SERVICE_PATHS

        original = app.router.lifespan_context

        @asynccontextmanager
        async def lifespan(application):
            async with original(application) as state:
                application.state.hosted_public_origin = reporting.public_origin()
                application.state.hosted_support_email = config.support_email()
                try:
                    application.state.hosted_models = proxy.load_models()
                except Exception:
                    raise RuntimeError("Invalid hosted model catalog or serving credentials") from None
                application.state.hosted_hash_slots = asyncio.Semaphore(4)
                application.state.hosted_service_slots = asyncio.Semaphore(config.service_concurrency())
                application.state.hosted_video_limits = config.video_limits()
                await ledger.start(config.database_url())
                try:
                    async with httpx.AsyncClient(
                        timeout=httpx.Timeout(120, connect=5), trust_env=False,
                    ) as client:
                        application.state.hosted_client = client
                        # Outstanding holds survive restarts and catalog changes.
                        cleanup = asyncio.create_task(video_jobs.cleanup())
                        try:
                            yield state
                        finally:
                            cleanup.cancel()
                            await asyncio.gather(cleanup, return_exceptions=True)
                finally:
                    await ledger.close()

        app.router.lifespan_context = lifespan
        app.include_router(accounts.router)
        app.include_router(proxy.router)
        app.include_router(media.router)
        app.include_router(video_jobs.router)
        app.include_router(reporting.router)

        assets = Path(__file__).parent / "static"

        @app.get("/hosted/", include_in_schema=False)
        async def portal():
            return FileResponse(assets / "index.html", headers={
                "Cache-Control": "no-store",
                "Content-Security-Policy": (
                    "default-src 'self'; object-src 'none'; base-uri 'none'; "
                    "frame-ancestors 'none'; form-action 'self'"
                ),
            })

        @app.get("/hosted/logo.svg", include_in_schema=False)
        async def logo():
            return FileResponse(assets / "logo.svg", media_type="image/svg+xml")

        @app.get("/hosted/app.js", include_in_schema=False)
        async def javascript():
            return FileResponse(assets / "app.js", media_type="text/javascript")

        @app.get("/hosted/style.css", include_in_schema=False)
        async def stylesheet():
            return FileResponse(assets / "style.css", media_type="text/css")

        # Only these exact paths use customer credentials or public assets.
        # The admin subrouter stays behind operator JWT auth and superadmin checks.
        app.state.extension_public_routes = getattr(app.state, "extension_public_routes", set()) | {
            ("GET", "/hosted/"), ("GET", "/hosted/logo.svg"),
            ("GET", "/hosted/app.js"), ("GET", "/hosted/style.css"),
            ("GET", "/hosted/catalog"), ("GET", "/hosted/v1/models"),
            ("GET", "/hosted/v1/services"),
            ("GET", "/hosted" + video_jobs.PATH), ("POST", "/hosted" + video_jobs.PATH),
            *(("POST", "/hosted" + path) for path in SERVICE_PATHS.values()),
            ("POST", "/hosted/v1/chat/completions"), ("POST", "/hosted/signup"),
            ("POST", "/hosted/login"), ("POST", "/hosted/logout"),
            ("GET", "/hosted/account"), ("POST", "/hosted/keys/rotate"),
        }
