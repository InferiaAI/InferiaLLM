"""Pod-local admission control. Only a local operator can create the marker."""

import os

from starlette.responses import JSONResponse, Response
from starlette.types import ASGIApp, Receive, Scope, Send


_OBSERVABILITY = {
    "/livez",
    "/api/health",
    "/api/health/services",
    "/inf/health",
    "/inf/metrics",
}
# Allow already admitted requests to finish their gateway calls. The mounted
# gateway still authenticates each POST with its internal API key.
_CALLBACKS = {
    "/api/internal/context/resolve",
    "/api/internal/policy/check_quota",
    "/api/internal/policy/track_usage",
    "/api/internal/logs/create",
    "/api/audit/internal/log",
}
_HEADERS = {"Cache-Control": "no-store", "Retry-After": "30"}


class MaintenanceGate:
    def __init__(self, app: ASGIApp, marker: str):
        self.app = app
        self.marker = marker

    def active(self) -> bool:
        # Use a local filesystem. Read no contents and never follow a symlink.
        try:
            os.lstat(self.marker)
        except FileNotFoundError:
            return False
        except OSError:
            # Do not admit new traffic if the marker cannot be inspected.
            return True
        return True

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        # Decide once per request or connection. In particular, never wrap or
        # interrupt an admitted stream's send/receive channels.
        if scope["type"] not in {"http", "websocket"} or not self.active():
            await self.app(scope, receive, send)
            return
        if scope["type"] == "websocket":
            await send({"type": "websocket.close", "code": 1013})
            return

        path = scope["path"]
        root = scope.get("root_path", "").rstrip("/")
        if root and path.startswith(root + "/"):
            path = path[len(root) :]
        method = scope["method"]
        if (method in {"GET", "HEAD"} and path in _OBSERVABILITY) or (
            method == "POST" and path in _CALLBACKS
        ):
            await self.app(scope, receive, send)
            return

        if path in {"/readyz", "/servingz"}:
            response = Response(status_code=503, headers=_HEADERS)
        else:
            response = JSONResponse(
                {"detail": "Service temporarily unavailable for maintenance"},
                status_code=503,
                headers=_HEADERS,
            )
        await response(scope, receive, send)
