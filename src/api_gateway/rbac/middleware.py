from fastapi import Request, HTTPException, status, Depends
from fastapi.security import HTTPBearer
from typing import Optional, List
from fastapi.responses import JSONResponse
from cachetools import TTLCache
import logging

from api_gateway.models import UserContext
from api_gateway.rbac.auth import auth_service
from api_gateway.config import httpx_verify, settings
from api_gateway.db.database import AsyncSessionLocal
from api_gateway.rbac.external_org import ensure_external_org
from api_gateway.rbac.permissions import (
    expand_catalog_permissions,
    normalize_permissions,
)
from api_gateway.rbac.jwks_verifier import (
    JWKSVerifier,
    JWKSVerifyError,
)
from api_gateway.rbac.shadow_user import get_or_create_shadow_user

logger = logging.getLogger(__name__)

security = HTTPBearer()


def _route_path(request) -> str:
    """Path relative to the ASGI root_path. Under a sub-app mount Starlette sets
    scope['root_path'] (e.g. '/api') but leaves request.url.path un-stripped, so
    middleware path checks must strip root_path to see the gateway-relative path.
    In standalone (un-mounted) mode root_path is '' and this is a no-op."""
    path = request.url.path
    root = request.scope.get("root_path", "")
    if isinstance(root, str) and root and path.startswith(root):
        stripped = path[len(root):]
        return stripped if stripped.startswith("/") else "/" + stripped
    return path

# Short-TTL cache: (token) → (user, org_id, roles, permissions)
# 30s TTL avoids stale permissions while eliminating 3 DB queries/request
_auth_cache: TTLCache = TTLCache(maxsize=2048, ttl=30)


def forget_user(user_id: str) -> None:
    """Drop the user's cached tokens, so ended sessions stop at once.

    Per process, like the cache; another worker can serve one for up to its TTL.
    """
    for token, ctx in list(_auth_cache.items()):
        if getattr(ctx, "user_id", None) == user_id:
            _auth_cache.pop(token, None)


def _auth_error_response(
    status_code: int, detail: str, headers: Optional[dict] = None
) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content={"detail": detail},
        headers=headers or {},
    )


async def _resolve_local_token(db, token: str) -> UserContext:
    """Validate a locally-issued JWT and build UserContext."""
    user, org_id, roles = await auth_service.get_current_user(db, token)

    from sqlalchemy.future import select
    from api_gateway.db.models import Role

    permissions_set = set()
    if roles:
        stmt = select(Role).where(Role.name.in_(roles))
        result = await db.execute(stmt)
        role_records = result.scalars().all()
        for r in role_records:
            if r.permissions:
                permissions_set.update(r.permissions)

    permissions, _, _ = normalize_permissions(permissions_set)

    return UserContext(
        user_id=user.id,
        username=user.email,
        email=user.email,
        roles=roles,
        permissions=permissions,
        org_id=org_id,
        quota_limit=10000,
        quota_used=0,
        local_session=True,
    )


# Lazily-built JWKSVerifier singleton. Re-instantiating per request would
# defeat the JWKS cache and force a network round-trip on every API call.
_verifier: Optional[JWKSVerifier] = None


def _get_verifier() -> JWKSVerifier:
    global _verifier
    if _verifier is None:
        # Generic OIDC IdPs issue tokens with aud = client_id, while
        # InferiaAuth issues aud = app_namespace ("inferiallm").
        audience = (
            settings.oauth_client_id
            if settings.auth_provider == "oidc"
            else settings.app_namespace
        )
        _verifier = JWKSVerifier(
            jwks_url=settings.external_auth_url.rstrip("/") + "/.well-known/jwks.json",
            issuer=settings.external_auth_issuer,
            audience=audience,
            cache_ttl=settings.oauth_jwks_cache_ttl_seconds,
            verify=httpx_verify(settings),
        )
    return _verifier


async def _resolve_external_token(db, token: str) -> UserContext:
    """Verify an inferia-auth-issued JWT and build a UserContext.

    Roles and permissions come straight from the JWT claims — the local
    DB is consulted only to mint/resolve a shadow-user row so that org
    memberships, audit log foreign keys, and API key references remain
    valid. This is per spec §9.1: 'roles and permissions come straight
    from the JWT'.
    """
    try:
        claims = _get_verifier().verify_sync(token)
    except JWKSVerifyError as e:
        logger.info("External token verification failed: %s", e)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid token",
            headers={"WWW-Authenticate": "Bearer"},
        )

    sub = claims.get("sub", "")
    external_user_id = sub.split(":", 1)[1] if ":" in sub else sub
    email = claims.get("email", "")

    user, _local_org_id, _local_roles = await get_or_create_shadow_user(
        db, email=email, external_id=external_user_id
    )

    # org_id source-of-truth: explicit 'org_id' claim if present, else
    # first entry of org_ids[], else None.
    org_id = claims.get("org_id")
    if not org_id:
        org_ids = claims.get("org_ids") or []
        org_id = org_ids[0] if org_ids else None

    # The IdP org has no local row by default; provision a shadow org (and
    # membership) so org-keyed local features (org info, audit FKs, API keys)
    # work. Best-effort — never blocks auth.
    if org_id:
        await ensure_external_org(db, org_id, user_id=user.id, bearer_token=token)

    return UserContext(
        user_id=user.id,
        username=user.email,
        email=user.email,
        roles=list(claims.get("roles") or []),
        # Catalog keys (inferiallm:*) expand to their local PermissionEnum
        # equivalents so route guards and the dashboard recognise them.
        permissions=expand_catalog_permissions(claims.get("permissions") or []),
        org_id=org_id,
        quota_limit=10000,
        quota_used=0,
    )


def _catalog_role_permissions(role_name: str) -> list[str]:
    """Return the permission keys for a catalog role, or [] for unknown roles (fail-closed)."""
    from api_gateway.rbac.catalog import CATALOG

    for r in CATALOG.roles:
        if r.name == role_name:
            return list(r.permissions)
    return []  # unknown role -> no permissions (fail-closed)


async def _resolve_oidc_token(db, token: str) -> UserContext:
    """Verify a generic enterprise OIDC token and build a UserContext.

    The user's IdP groups (read from the claim named by oidc_groups_claim)
    are matched against oidc_role_map; the first matching group wins. If no
    group matches, or the map is empty, oidc_default_role is used.
    """
    try:
        claims = _get_verifier().verify_sync(token)
    except JWKSVerifyError as e:
        logger.info("OIDC token verification failed: %s", e)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid token",
            headers={"WWW-Authenticate": "Bearer"},
        )

    sub = claims.get("sub", "")
    external_user_id = sub.split(":", 1)[1] if ":" in sub else sub
    email = claims.get("email", "")

    user, _local_org_id, _local_roles = await get_or_create_shadow_user(
        db, email=email, external_id=external_user_id
    )

    org_id = claims.get("org_id")
    if not org_id:
        org_ids = claims.get("org_ids") or []
        org_id = org_ids[0] if org_ids else None

    # Same shadow-org provisioning as the inferiaauth path.
    if org_id:
        await ensure_external_org(db, org_id, user_id=user.id, bearer_token=token)

    # An empty map used to make every directory user an admin. Admins are
    # now granted only through the map (see the startup warning in app.py).
    role_map = settings.oidc_role_map or {}
    groups = claims.get(settings.oidc_groups_claim) or []
    if isinstance(groups, str):
        groups = [groups]
    role = next(
        (role_map[g] for g in groups if g in role_map),
        settings.oidc_default_role,
    )
    # Catalog-role keys expand to their local equivalents, same as the
    # inferiaauth path.
    perms = expand_catalog_permissions(_catalog_role_permissions(role))

    return UserContext(
        user_id=user.id,
        username=user.email,
        email=user.email,
        roles=[role],
        permissions=perms,
        org_id=org_id,
        quota_limit=10000,
        quota_used=0,
    )


async def auth_middleware(request: Request, call_next):
    """
    Authentication middleware that validates JWT token and extracts user context.
    Adds user context to request.state if authenticated.

    Auth branching per AUTH_PROVIDER:
      - inferiaauth: try local (superadmin recovery), fall back to _resolve_external_token
      - oidc:        try local (superadmin recovery), fall back to _resolve_oidc_token
      - local:       _resolve_local_token only
    """
    # No Upgrade/Connection exemption: an HTTP middleware never sees a real
    # handshake, so only a hand-set header could reach one.

    # Path relative to the ASGI root_path. Under the unified app the gateway is
    # mounted at /api, so Starlette sets scope['root_path']='/api' but does NOT
    # strip it from request.url.path — every routing/skip/public decision below
    # must compare against the gateway-relative path or it sees '/api/...' and
    # fails to match (workers 401, /hf 401, login/health/docs 401). In
    # standalone (un-mounted) mode root_path is '' and route_path == url.path.
    route_path = _route_path(request)

    # Trusted, installed extensions can own authentication for exact routes.
    # A wildcard exemption would also expose their operator-only endpoints.
    app_state = getattr(request.scope.get("app"), "state", None)
    routes = getattr(app_state, "extension_public_routes", ())
    if (request.method, route_path) in routes:
        return await call_next(request)

    # Also skip auth for WebSocket endpoint path
    if route_path.startswith("/deployment/ws"):
        return await call_next(request)

    # Skip user-auth for the inferia-worker control-plane endpoints. Workers
    # authenticate with their own bootstrap-JWT (POST /v1/workers/register)
    # and worker-JWT (WS /v1/workers/channel), neither of which match the
    # user-token shape this middleware enforces.
    if route_path.startswith("/v1/workers/"):
        return await call_next(request)

    # Skip user-auth for model-artifact streaming passthroughs (/hf, /v2).
    # Engine containers (ollama, vLLM, etc.) fetch large model files directly
    # via these paths and carry no dashboard JWT.  The orchestration service's
    # InternalAuthMiddleware provides the trust boundary on the other side.
    if route_path.startswith("/hf/") or route_path.startswith("/v2/"):
        return await call_next(request)

    # Skip auth for public endpoints
    public_paths = [
        "/",
        "/health",
        "/health/services",
        "/docs",
        "/redoc",
        "/openapi.json",
        "/auth/login",
        "/auth/register",
        "/auth/refresh",
        "/auth/register-invite",
        "/auth/start",
        "/auth/callback",
        "/audit/internal/log",
    ]
    # Allow /auth/invitations/{token} (exactly one segment after prefix)
    invitation_prefix = "/auth/invitations/"
    is_invitation_lookup = (
        route_path.startswith(invitation_prefix)
        and "/" not in route_path[len(invitation_prefix):]
        and len(route_path) > len(invitation_prefix)
    )

    if (
        route_path in public_paths
        or route_path.startswith("/internal/")
        or is_invitation_lookup
        or request.method == "OPTIONS"
    ):
        return await call_next(request)

    # Extract token from Authorization header
    auth_header = request.headers.get("Authorization")
    if not auth_header:
        return _auth_error_response(
            status.HTTP_401_UNAUTHORIZED,
            "Missing Authorization header",
            headers={"WWW-Authenticate": "Bearer"},
        )

    try:
        scheme, token = auth_header.split()
        if scheme.lower() != "bearer":
            return _auth_error_response(
                status.HTTP_401_UNAUTHORIZED,
                "Invalid authentication scheme",
                headers={"WWW-Authenticate": "Bearer"},
            )
    except ValueError:
        return _auth_error_response(
            status.HTTP_401_UNAUTHORIZED,
            "Invalid Authorization header format",
            headers={"WWW-Authenticate": "Bearer"},
        )

    # Check cache first to avoid DB/network queries per request
    cached = _auth_cache.get(token)
    if cached is not None:
        request.state.user = cached
    else:
        mode = settings.auth_provider

        async with AsyncSessionLocal() as db:
            try:
                if mode == "inferiaauth":
                    try:
                        user_context = await _resolve_local_token(db, token)  # superadmin recovery
                    except HTTPException:
                        user_context = await _resolve_external_token(db, token)
                elif mode == "oidc":
                    try:
                        user_context = await _resolve_local_token(db, token)  # superadmin recovery
                    except HTTPException:
                        user_context = await _resolve_oidc_token(db, token)
                else:  # local
                    user_context = await _resolve_local_token(db, token)

                request.state.user = user_context
                _auth_cache[token] = user_context

            except HTTPException as e:
                return _auth_error_response(
                    e.status_code,
                    e.detail if isinstance(e.detail, str) else str(e.detail),
                    headers=getattr(e, "headers", None),
                )
            except Exception as e:
                return _auth_error_response(
                    status.HTTP_401_UNAUTHORIZED,
                    f"Authentication failed: {str(e)}",
                )

    response = await call_next(request)
    return response


async def resolve_token_to_user_context(db, token: str) -> UserContext:
    """Provider-aware token resolution shared by HTTP middleware and WS auth.

    Branching mirrors auth_middleware:
      - inferiaauth: try local (superadmin recovery), fall back to _resolve_external_token
      - oidc:        try local (superadmin recovery), fall back to _resolve_oidc_token
      - local:       _resolve_local_token only

    Raises HTTPException(401) on any failure.
    """
    mode = settings.auth_provider
    if mode == "inferiaauth":
        try:
            return await _resolve_local_token(db, token)
        except HTTPException:
            return await _resolve_external_token(db, token)
    elif mode == "oidc":
        try:
            return await _resolve_local_token(db, token)
        except HTTPException:
            return await _resolve_oidc_token(db, token)
    else:  # local
        return await _resolve_local_token(db, token)


def get_current_user_from_request(request: Request) -> UserContext:
    """Extract current user from request state."""
    if not hasattr(request.state, "user"):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Not authenticated",
        )
    return request.state.user


def require_role(allowed_roles: List[str]):
    """
    Deprecated dependency factory.

    Role-based checks are intentionally disabled in favor of permission-based RBAC.
    """

    def role_dependency(user: UserContext = Depends(get_current_user_from_request)):
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=(
                "Role-based authorization is disabled. "
                "Use permission-based checks via authz_service.require_permission."
            ),
        )

    return role_dependency
