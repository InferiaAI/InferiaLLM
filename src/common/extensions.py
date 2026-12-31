"""Extensions installed alongside InferiaLLM, found through the ``inferia.extensions`` entry point.

Each entry point names a callable that returns an extension object. The gateway
calls its ``mount(app)`` at startup, the migrate step its ``migrate(dsn)``, and the
inference app its ``before_request(...)`` on each chat request; an extension may
provide any of them. With nothing installed nothing changes, and an extension
that fails is logged and skipped. Operators can instead set INFERIA_EXTENSIONS
to an explicit list of required names, or the empty string to load none.
"""
from __future__ import annotations

import logging
import os
from functools import lru_cache
from importlib.metadata import entry_points

from starlette.exceptions import HTTPException

log = logging.getLogger(__name__)

GROUP = "inferia.extensions"


@lru_cache(maxsize=1)
def installed() -> tuple:
    found = []
    plugins = list(entry_points(group=GROUP))
    selection = os.getenv("INFERIA_EXTENSIONS")
    if selection is not None:
        names = [part.strip() for part in selection.split(",")] if selection.strip() else []
        if len(set(names)) != len(names):
            raise ValueError("Duplicate extension in INFERIA_EXTENSIONS")
        for name in names:
            matches = [ep for ep in plugins if ep.name == name]
            if not name or len(matches) != 1:
                raise RuntimeError(f"Missing or ambiguous extension: {name!r}")
            found.append(matches[0].load()())
        return tuple(found)
    for ep in plugins:
        try:
            found.append(ep.load()())
        except Exception:
            log.exception("extension %s failed to load; skipped", ep.name)
    return tuple(found)


def mount_all(app) -> None:
    for ext in installed():
        if not hasattr(ext, "mount"):
            continue
        try:
            ext.mount(app)
        except Exception:
            if "INFERIA_EXTENSIONS" in os.environ:
                raise
            log.exception("extension %r failed to mount; skipped", ext)


async def migrate_all(dsn: str) -> None:
    for ext in installed():
        if not hasattr(ext, "migrate"):
            continue
        try:
            await ext.migrate(dsn)
        except Exception:
            if "INFERIA_EXTENSIONS" in os.environ:
                raise
            log.exception("extension %r failed to migrate; skipped", ext)


async def before_request(**request) -> None:
    """Let extensions check a request before the engine is called.

    ``request`` holds request_id, user_id, org_id, deployment_id, model,
    request_type and body (the JSON body, never file uploads). An extension
    refuses by raising HTTPException, which reaches the client like core's own
    refusals. A failing required check blocks the request with HTTP 503.
    """
    for ext in installed():
        hook = getattr(ext, "before_request", None)
        if hook is None:
            continue
        try:
            await hook(**request)
        except HTTPException:
            raise
        except Exception:
            if "INFERIA_EXTENSIONS" in os.environ:
                log.exception("Required extension check failed")
                raise HTTPException(503, "Inference policy unavailable") from None
            log.exception("extension %r failed in before_request; skipped", ext)
