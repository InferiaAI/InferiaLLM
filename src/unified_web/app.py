"""Unified parent ASGI app — single web port for the whole surface.

Collapses the three historical web ports into one in-process app:

* ``/api``  → the api_gateway app (control plane: auth, RBAC, proxy)
* ``/inf``  → the inference app  (data plane: OpenAI-compatible endpoints)
* ``/v2/*`` → the OCI registry mirror, at the ROOT (the OCI spec hard-codes
              ``<host>/v2``, so it CANNOT live under ``/api``)
* ``/``     → the built dashboard SPA (StaticFiles + index.html fallback)

The route/mount registration ORDER is load-bearing: ``/v2``, ``/api`` and
``/inf`` are all registered BEFORE the ``/`` catch-all, or the SPA mount would
shadow them.
"""

import os
import asyncio
from contextlib import asynccontextmanager

from fastapi import FastAPI, Response
from api_gateway.gateway import health_routes
from api_gateway.config import settings as api_settings
from common.singleflight import SingleFlight

from api_gateway.app import app as gateway_app
from api_gateway.gateway.proxy_routes import ollama_registry_router
from api_gateway.rbac.oauth_router import router as oauth_router
from common.exception_handlers import register_exception_handlers
from inference.app import app as inference_app
from inference.client import api_gateway_client
from unified_web.accounting import LocalAccounting, is_local_gateway
from unified_web.maintenance import MaintenanceGate
from unified_web.spa import SPAStaticFiles


def _dashboard_dir() -> str:
    """Serve the bundled dashboard unless INFERIA_DASHBOARD_DIR overrides it."""
    base = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # -> src/
    return os.environ.get("INFERIA_DASHBOARD_DIR", os.path.join(base, "dashboard"))


@asynccontextmanager
async def combined_lifespan(app: FastAPI):
    """Drive BOTH mounted sub-apps' lifespans under the unified app.

    Starlette does NOT auto-run a mounted sub-app's lifespan, so without this
    the gateway's startup (DB seed, config polling, catalog declare) and the
    inference app's shutdown (httpx client close) would never fire. Nest the
    two child lifespan contexts so startup runs gateway-then-inference and
    shutdown unwinds inference-then-gateway.
    """
    async with gateway_app.router.lifespan_context(gateway_app):
        local = is_local_gateway(api_gateway_client.base_url)
        accounting = LocalAccounting() if local else None
        api_gateway_client.accounting = accounting
        gateway_app.state.revoke_inference_key = (
            api_gateway_client.context_cache.revoke if local else None
        )
        try:
            # The inference client finishes its pending logs while the writer
            # and the gateway database are both still available.
            async with inference_app.router.lifespan_context(inference_app):
                yield
        finally:
            api_gateway_client.accounting = None
            gateway_app.state.revoke_inference_key = None
            if accounting:
                await accounting.drain()


async def _check_ready(*, serving_only: bool = False) -> bool:
    checks = [health_routes.check_database(), health_routes.check_redis()]
    if not serving_only:
        checks.append(health_routes.check_service(
            "Orchestration", f"{api_settings.orchestration_url}/health", timeout=2
        ))
    try:
        dependencies = await asyncio.wait_for(asyncio.gather(*checks), timeout=3)
    except (asyncio.TimeoutError, OSError):
        return False
    return all(dependency.status == "online" for dependency in dependencies)


def build_unified_app() -> FastAPI:
    """Construct the parent FastAPI app with all mounts wired in order."""
    parent = FastAPI(
        lifespan=combined_lifespan,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    # The routers below run on the parent, not on a mount, so they get no
    # handlers from gateway_app or inference_app. Without this a validation
    # error on a parent route falls through to FastAPI's default handler,
    # which echoes the submitted value back in `input`.
    register_exception_handlers(parent)
    marker = os.getenv("INFERIA_MAINTENANCE_FILE")
    if marker:
        if not os.path.isabs(marker) or not os.path.isdir(os.path.dirname(marker)):
            raise ValueError("INFERIA_MAINTENANCE_FILE needs an absolute path in an existing directory")
        parent.add_middleware(MaintenanceGate, marker=marker)
    probes = SingleFlight()

    @parent.get("/livez", include_in_schema=False)
    async def live():
        return Response(status_code=200)

    @parent.get("/servingz", include_in_schema=False)
    async def serving():
        # Kubernetes can continue serving existing managed endpoints while the
        # separate controller restarts. Deployment operations still need it.
        available = await probes.run(("serving",), lambda: _check_ready(serving_only=True))
        return Response(status_code=200 if available else 503, headers={"Cache-Control": "no-store"})

    @parent.get("/readyz", include_in_schema=False)
    async def ready():
        # Never return connection strings, failure details or credentials.
        available = await probes.run(("ready",), _check_ready)
        return Response(status_code=200 if available else 503, headers={"Cache-Control": "no-store"})


    # /v2/{path} at the ROOT — registered FIRST so the SPA catch-all can't shadow it.
    parent.include_router(ollama_registry_router)
    # /auth/start + /auth/callback at the ROOT. These are BROWSER redirect targets,
    # not XHR: OAUTH_REDIRECT_URI is configured as "<host>/auth/callback" (root) and
    # the IdP redirects the browser straight there, so the handler CANNOT live only
    # under /api (the redirect would hit the SPA catch-all → 404 after login). The
    # same router is also reachable under /api via gateway_app (the SPA kicks the
    # flow off at /api/auth/start); both paths share one self-contained handler.
    parent.include_router(oauth_router)
    parent.mount("/api", gateway_app)
    parent.mount("/inf", inference_app)
    dash = _dashboard_dir()
    if os.path.isdir(dash):
        # LAST: the "/" SPA catch-all. Guarded so importing this module is safe
        # even when the built dashboard dir is absent.
        parent.mount("/", SPAStaticFiles(directory=dash, html=True))
    return parent


app = build_unified_app()
