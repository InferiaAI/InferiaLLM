from fastapi import APIRouter, Depends, HTTPException, status, Request, Query
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from sqlalchemy.ext.asyncio import AsyncSession

from api_gateway.models import (
    AuthToken,
    LoginRequest,
    UserInfoResponse,
    RegisterRequest,
    RegisterInviteRequest,
    InviteResponse,
    TOTPSetupResponse,
    TOTPVerifyRequest,
)
from api_gateway.rbac.auth import auth_service
from api_gateway.rbac.middleware import get_current_user_from_request
from api_gateway.rbac.authorization import authz_service
from api_gateway.db.database import get_db
from api_gateway.db.models import (
    User as DBUser,
    Organization as DBOrganization,
    Invitation as DBInvitation,
    UserOrganization,
)
from api_gateway.models import OrganizationBasicInfo, SwitchOrgRequest, AuditLogCreate
from api_gateway.schemas.auth import ChangePasswordRequest, TOTPDisableRequest
from api_gateway.audit.service import audit_service
from api_gateway.rbac.local_identity_guard import require_local_identity
from api_gateway.config import settings
from sqlalchemy.future import select
from sqlalchemy import func
from datetime import datetime, timezone
import pyotp
import qrcode
from qrcode.image.pure import PyPNGImage
import io
import base64

# Fix import path for common module
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent.parent.parent))
from common.rate_limit import (
    login_account_limiter,
    login_rate_limiter,
    register_rate_limiter,
)

import cachetools

# A 2FA code stays valid for its whole 30s step, and pyotp accepts it in other
# digit scripts too, so remember each user's last accepted step, not the text.
# Per process, which matches the in-memory login limiter.
_last_totp_step = cachetools.TTLCache(maxsize=10000, ttl=90)


def _normalized_email(value) -> str:
    """The form authenticate_user looks users up by."""
    return (value or "").strip().lower()


def _login_failed(username: str) -> None:
    """Count a failed attempt against the account, from whatever address."""
    login_account_limiter.is_allowed(username, "any")


def utcnow_naive():
    return datetime.now(timezone.utc).replace(tzinfo=None)


router = APIRouter(prefix="/auth", tags=["Authentication"])

security = HTTPBearer()

def build_invite_link_path(token: str) -> str:
    return f"/auth/accept-invite?token={token}"


@router.post("/login", response_model=AuthToken)
async def login(
    request: LoginRequest, http_request: Request, db: AsyncSession = Depends(get_db)
):
    """
    Login endpoint to authenticate user and receive JWT tokens.

    When AUTH_PROVIDER=external:
      1. Try superadmin credentials locally first (always available).
      2. If not superadmin, delegate to inferia-auth and auto-provision
         a shadow user in the local DB.

    When AUTH_PROVIDER=local (default): standard local-DB authentication.
    Rate limited: 5 attempts per minute.
    """
    from api_gateway.config import settings as _settings

    # When external SSO is active, /auth/login is reserved for the
    # superadmin (break-glass). Everyone else MUST go through /auth/start
    # so PKCE + state cookies are issued. See spec §9.3.
    username = _normalized_email(request.username)
    superadmin = _normalized_email(_settings.superadmin_email)
    if _settings.is_external_mode and (not superadmin or username != superadmin):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Direct password sign in is disabled. Use /auth/start.",
        )

    # Rate limiting check
    client_ip = http_request.client.host if http_request.client else "unknown"

    is_allowed, retry_after = login_rate_limiter.is_allowed(username, client_ip)
    account_wait = login_account_limiter.blocked_for(username, "any")
    if account_wait:
        is_allowed, retry_after = False, account_wait
    if not is_allowed:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=f"Too many login attempts. Try again in {retry_after} seconds.",
            headers={"Retry-After": str(retry_after)},
        )

    use_external = (
        _settings.auth_provider == "external" and _settings.external_auth_url
    )

    # --- Superadmin local login (always active) ---
    user = await auth_service.authenticate_user(db, request.username, request.password)

    if user:
        # 2FA check
        if user.totp_enabled:
            if not request.totp_code:
                raise HTTPException(status_code=403, detail="TOTP_REQUIRED")
            totp = pyotp.TOTP(user.totp_secret)
            now = datetime.now()
            step = totp.timecode(now)
            replayed = _last_totp_step.get(user.id, -1) >= step
            if replayed or not totp.verify(request.totp_code, for_time=now):
                _login_failed(username)
                raise HTTPException(status_code=401, detail="Invalid 2FA Code")
            _last_totp_step[user.id] = step
        return await auth_service.login(db, request)

    # --- External auth path ---
    if use_external:
        from api_gateway.rbac.external_auth import external_login
        from api_gateway.rbac.shadow_user import get_or_create_shadow_user

        ext_result = await external_login(request.username, request.password)
        if ext_result is None:
            await auth_service.log_failed_login(db, request.username)
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Incorrect username or password",
                headers={"WWW-Authenticate": "Bearer"},
            )

        # Provision shadow user so local DB references work
        ext_email = (ext_result.get("user") or {}).get("email", request.username)
        ext_user_id = (ext_result.get("user") or {}).get("id", "")
        await get_or_create_shadow_user(db, email=ext_email, external_id=ext_user_id)

        # Return the external tokens directly — the middleware will
        # introspect them on subsequent requests.
        return AuthToken(
            access_token=ext_result["access_token"],
            refresh_token=ext_result.get("refresh_token"),
            token_type="bearer",
            expires_in=900,
        )

    # --- Local auth failure ---
    _login_failed(username)
    await auth_service.log_failed_login(db, request.username)
    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Incorrect username or password",
        headers={"WWW-Authenticate": "Bearer"},
    )


@router.post("/register", response_model=AuthToken, dependencies=[Depends(require_local_identity)])
async def register(reg_data: RegisterRequest, db: AsyncSession = Depends(get_db)):
    """
    Public registration is DISABLED.
    Use invitation links to register.
    """
    raise HTTPException(
        status_code=403,
        detail="Public registration is disabled. Please ask an administrator for an invitation.",
    )


@router.post("/register-invite", response_model=AuthToken, dependencies=[Depends(require_local_identity)])
async def register_invite(
    reg_data: RegisterInviteRequest,
    http_request: Request,
    db: AsyncSession = Depends(get_db),
):
    """
    Register a new user via invitation.
    Rate limited: 3 attempts per hour per IP.
    """
    # Rate limiting check — use ASGI-level client IP only.
    client_ip = http_request.client.host if http_request.client else "unknown"

    is_allowed, retry_after = register_rate_limiter.is_allowed("invite", client_ip)
    if not is_allowed:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=f"Too many registration attempts. Try again in {retry_after} seconds.",
            headers={"Retry-After": str(retry_after)},
        )

    # 1. Validate Invite
    invite_query = select(DBInvitation).where(DBInvitation.token == reg_data.token)
    invite_result = await db.execute(invite_query)
    invite = invite_result.scalars().first()

    if not invite:
        raise HTTPException(status_code=404, detail="Invalid invitation token")
    if invite.accepted_at:
        raise HTTPException(status_code=400, detail="Invitation already accepted")
    if invite.expires_at < utcnow_naive():
        raise HTTPException(status_code=400, detail="Invitation expired")

    # 2. Check if user exists (Should use Accept Invite flow if exists, but handling edge cases)
    existing = await db.execute(
        select(DBUser).where(func.lower(DBUser.email) == invite.email.lower())
    )
    if existing.scalars().first():
        raise HTTPException(
            status_code=400,
            detail="User already exists. Please login and accept the invitation.",
        )

    # 3. Create User
    hashed_pw = auth_service.get_password_hash(reg_data.password)
    new_user = DBUser(
        email=invite.email,
        password_hash=hashed_pw,
        default_org_id=invite.org_id,  # Set default org to invite org
    )
    db.add(new_user)
    await db.flush()  # Get ID

    # 4. Create UserOrganization link
    uo = UserOrganization(user_id=new_user.id, org_id=invite.org_id, role=invite.role)
    db.add(uo)

    # 5. Mark invite accepted
    invite.accepted_at = utcnow_naive()

    await db.commit()
    await db.refresh(new_user)

    await audit_service.log_event(
        db,
        AuditLogCreate(
            user_id=new_user.id,
            org_id=invite.org_id,
            action="user.register_invite",
            resource_type="user",
            resource_id=new_user.id,
            details={"email": invite.email, "role": invite.role},
            status="success",
        ),
    )

    # 6. Organization Info
    stmt_org = select(DBOrganization).where(DBOrganization.id == invite.org_id)
    org_res = await db.execute(stmt_org)
    target_org = org_res.scalars().first()

    org_info = OrganizationBasicInfo(
        id=target_org.id, name=target_org.name, role=invite.role
    )

    # 7. Auto Login
    access_token = auth_service.create_access_token(
        new_user, org_id=invite.org_id, role=invite.role
    )
    refresh_token = auth_service.create_refresh_token(new_user, org_id=invite.org_id)

    return AuthToken(
        access_token=access_token,
        refresh_token=refresh_token,
        token_type="bearer",
        expires_in=auth_service.access_token_expire_minutes * 60,
        organizations=[org_info],
    )


@router.post("/accept-invite", response_model=AuthToken, dependencies=[Depends(require_local_identity)])
async def accept_invitation(
    request: Request,
    token: str,  # passed as query param or body? Let's assume query for simplicity or body wrapper
    db: AsyncSession = Depends(get_db),
):
    """
    Accept an invitation to join an organization.
    User must be authenticated.
    """
    user_context = get_current_user_from_request(request)

    # Validate Invite
    invite_query = select(DBInvitation).where(DBInvitation.token == token)
    invite_result = await db.execute(invite_query)
    invite = invite_result.scalars().first()

    if not invite:
        raise HTTPException(status_code=404, detail="Invalid invitation token")
    if invite.accepted_at:
        raise HTTPException(status_code=400, detail="Invitation already accepted")
    if invite.expires_at < utcnow_naive():
        raise HTTPException(status_code=400, detail="Invitation expired")

    # Check if email matches current user?
    # Logic: User A (email A) might be invited as email B?
    # Strict matching is safer.
    if invite.email.lower() != user_context.email.lower():
        raise HTTPException(
            status_code=403, detail="Invitation email does not match logged in user"
        )

    # Check if already member
    stmt_check = select(UserOrganization).where(
        UserOrganization.user_id == user_context.user_id,
        UserOrganization.org_id == invite.org_id,
    )
    existing_membership = await db.execute(stmt_check)
    if existing_membership.scalars().first():
        # Already member, just mark accepted if not?
        pass
    else:
        # Link User
        uo = UserOrganization(
            user_id=user_context.user_id, org_id=invite.org_id, role=invite.role
        )
        db.add(uo)

    # Mark invite accepted
    invite.accepted_at = utcnow_naive()
    # db.add(invite) # Already attached

    await db.commit()

    await audit_service.log_event(
        db,
        AuditLogCreate(
            user_id=user_context.user_id,
            org_id=invite.org_id,
            action="user.accept_invite",
            resource_type="invitation",
            resource_id=invite.id,
            details={"org_id": invite.org_id, "role": invite.role},
            status="success",
        ),
    )

    # Return updated token with new org context?
    # Or just return success. But frontend might want to switch immediately.
    # Let's return new AuthToken context switched to new org.

    user_res = await db.execute(select(DBUser).where(DBUser.id == user_context.user_id))
    user = user_res.scalars().first()

    # Fetch all orgs for token
    stmt_orgs = (
        select(UserOrganization, DBOrganization)
        .join(DBOrganization, UserOrganization.org_id == DBOrganization.id)
        .where(UserOrganization.user_id == user.id)
    )
    orgs_res = await db.execute(stmt_orgs)
    orgs_data = orgs_res.all()
    org_list = [
        OrganizationBasicInfo(id=org.id, name=org.name, role=link.role)
        for link, org in orgs_data
    ]

    # Generate tokens for the NEW org
    access_token = auth_service.create_access_token(
        user, org_id=invite.org_id, role=invite.role
    )
    refresh_token = auth_service.create_refresh_token(user, org_id=invite.org_id)

    return AuthToken(
        access_token=access_token,
        refresh_token=refresh_token,
        token_type="bearer",
        expires_in=auth_service.access_token_expire_minutes * 60,
        organizations=org_list,
    )


@router.get("/invitations/{token}", response_model=InviteResponse)
async def get_invite_info(token: str, db: AsyncSession = Depends(get_db)):
    """Get public invitation info by token (for UI display)."""
    invite_query = select(DBInvitation).where(DBInvitation.token == token)
    result = await db.execute(invite_query)
    invite = result.scalars().first()

    if not invite:
        raise HTTPException(status_code=404, detail="Invitation not found")

    if invite.expires_at < utcnow_naive():
        raise HTTPException(status_code=400, detail="Invitation expired")

    if invite.accepted_at:
        raise HTTPException(status_code=400, detail="Invitation already accepted")

    return InviteResponse(
        id=invite.id,
        email=invite.email,
        role=invite.role,
        token=invite.token,
        invite_link=build_invite_link_path(invite.token),
        status="pending",
        expires_at=invite.expires_at,
        created_at=invite.created_at,
    )


@router.post("/refresh", response_model=AuthToken)
async def refresh_token(
    credentials: HTTPAuthorizationCredentials = Depends(security),
    db: AsyncSession = Depends(get_db),
):
    """Refresh access token using refresh token."""
    from api_gateway.config import settings as _settings

    # Try local refresh first (covers superadmin tokens)
    try:
        return await auth_service.refresh_access_token(credentials.credentials, db)
    except HTTPException:
        pass

    # Fall back to external refresh if configured
    use_external = (
        _settings.auth_provider == "external" and _settings.external_auth_url
    )
    if use_external:
        from api_gateway.rbac.external_auth import external_refresh

        ext_result = await external_refresh(credentials.credentials)
        if ext_result:
            return AuthToken(
                access_token=ext_result["access_token"],
                refresh_token=ext_result.get("refresh_token"),
                token_type="bearer",
                expires_in=900,
            )

    raise HTTPException(status_code=401, detail="Refresh failed")


@router.post("/logout")
async def logout(request: Request, db: AsyncSession = Depends(get_db)):
    """End every session the caller has, on every device.

    A session from an external IdP is the IdP's to end; the dashboard sends
    the user to its logout page.
    """
    user_context = get_current_user_from_request(request)
    if user_context.local_session:
        user = (
            await db.execute(select(DBUser).where(DBUser.id == user_context.user_id))
        ).scalars().first()
        if user:
            await auth_service.end_sessions(db, user)
    return {"message": "Successfully logged out"}


@router.post("/password", response_model=AuthToken, dependencies=[Depends(require_local_identity)])
async def change_password(
    payload: ChangePasswordRequest, request: Request, db: AsyncSession = Depends(get_db)
):
    """Change the caller's password and end their other sessions.

    Returns fresh tokens so the session that made the change stays signed in.
    """
    user_context = get_current_user_from_request(request)
    _refuse_if_account_blocked(user_context)
    user = (
        await db.execute(select(DBUser).where(DBUser.id == user_context.user_id))
    ).scalars().first()
    if not user or not auth_service.verify_password(payload.current_password, user.password_hash):
        _login_failed(_normalized_email(user_context.email))
        raise HTTPException(status_code=400, detail="Current password is incorrect")
    if payload.new_password == payload.current_password:
        raise HTTPException(status_code=400, detail="New password must differ from the current one")

    user.password_hash = auth_service.get_password_hash(payload.new_password)
    await auth_service.end_sessions(db, user)  # commits the new hash too

    await audit_service.log_event(
        db,
        AuditLogCreate(
            user_id=user.id, org_id=user_context.org_id, action="user.password_changed",
            resource_type="user", resource_id=user.id, status="success",
        ),
    )
    role = user_context.roles[0] if user_context.roles else "member"
    return AuthToken(
        access_token=auth_service.create_access_token(user, org_id=user_context.org_id, role=role),
        refresh_token=auth_service.create_refresh_token(user, org_id=user_context.org_id),
        token_type="bearer",
        expires_in=auth_service.access_token_expire_minutes * 60,
    )


@router.get("/organizations")
async def list_organizations(
    request: Request,
    skip: int = Query(0, ge=0, description="Number of organizations to skip"),
    limit: int = Query(
        50, ge=1, le=100, description="Maximum number of organizations to return"
    ),
    db: AsyncSession = Depends(get_db),
):
    """List organizations the current user belongs to with pagination."""
    user_context = get_current_user_from_request(request)

    stmt = (
        select(UserOrganization, DBOrganization)
        .join(DBOrganization, UserOrganization.org_id == DBOrganization.id)
        .where(UserOrganization.user_id == user_context.user_id)
        .offset(skip)
        .limit(limit)
    )

    result = await db.execute(stmt)
    orgs_data = result.all()

    org_list = []
    for uo, org in orgs_data:
        org_list.append(OrganizationBasicInfo(id=org.id, name=org.name, role=uo.role))

    return org_list


@router.post("/switch-org", response_model=AuthToken, dependencies=[Depends(require_local_identity)])
async def switch_organization(
    data: SwitchOrgRequest, request: Request, db: AsyncSession = Depends(get_db)
):
    """Switch user context to another organization."""
    user_context = get_current_user_from_request(request)

    # Verify membership
    stmt = select(UserOrganization).where(
        UserOrganization.user_id == user_context.user_id,
        UserOrganization.org_id == data.org_id,
    )
    result = await db.execute(stmt)
    uo = result.scalars().first()

    if not uo:
        raise HTTPException(
            status_code=403, detail="User is not a member of this organization"
        )

    # Get User object
    user_res = await db.execute(select(DBUser).where(DBUser.id == user_context.user_id))
    user = user_res.scalars().first()

    # Update default Org? Optionally. Let's do it for persistence.
    user.default_org_id = data.org_id
    await db.commit()

    await audit_service.log_event(
        db,
        AuditLogCreate(
            user_id=user_context.user_id,
            org_id=data.org_id,
            action="user.switch_org",
            resource_type="organization",
            resource_id=data.org_id,
            status="success",
        ),
    )

    # Return new tokens
    access_token = auth_service.create_access_token(
        user, org_id=data.org_id, role=uo.role
    )
    refresh_token = auth_service.create_refresh_token(user, org_id=data.org_id)

    # We should return orgs list too? AuthToken model has it.
    # We can fetch them or just not return (empty list implies only token update).
    # Ideally frontend might want fresh org list.

    # Reuse list logic
    stmt_orgs = (
        select(UserOrganization, DBOrganization)
        .join(DBOrganization, UserOrganization.org_id == DBOrganization.id)
        .where(UserOrganization.user_id == user.id)
    )
    orgs_res = await db.execute(stmt_orgs)
    orgs_data = orgs_res.all()
    org_list = [
        OrganizationBasicInfo(id=org.id, name=org.name, role=uo.role)
        for uo, org in orgs_data
    ]

    return AuthToken(
        access_token=access_token,
        refresh_token=refresh_token,
        token_type="bearer",
        expires_in=auth_service.access_token_expire_minutes * 60,
        organizations=org_list,
    )


@router.get("/me", response_model=UserInfoResponse)
async def get_current_user_info(request: Request, db: AsyncSession = Depends(get_db)):
    """Get current authenticated user information."""
    user_context = get_current_user_from_request(request)

    # Fetch fresh user data for status flags
    stmt = select(DBUser).where(DBUser.id == user_context.user_id)
    result = await db.execute(stmt)
    user = result.scalars().first()

    if not user:
        raise HTTPException(status_code=404, detail="User not found")

    # In external modes (oidc / inferiaauth) MFA is owned by the IdP;
    # the shadow row's totp_enabled value is meaningless and must not be
    # surfaced — it could mislead the UI into showing a 2FA prompt.
    effective_totp_enabled = False if settings.is_external_mode else user.totp_enabled

    # Map UserContext pydantic model to UserInfoResponse
    return UserInfoResponse(
        user_id=user_context.user_id,
        username=user_context.username,
        email=user_context.email,
        roles=user_context.roles,
        permissions=user_context.permissions,
        org_id=user_context.org_id,
        created_at=user.created_at,
        is_active=user_context.is_active,
        totp_enabled=effective_totp_enabled,
        is_superadmin=authz_service.is_superadmin(user_context),
    )


@router.get("/permissions")
async def get_user_permissions(request: Request):
    """Get current user's permissions and allowed models."""
    user_context = get_current_user_from_request(request)
    permissions = user_context.permissions or []
    allowed_models = authz_service.get_allowed_models(user_context)
    return {
        "permissions": permissions,
        "allowed_models": allowed_models,
    }


def _refuse_while_2fa_on(user) -> None:
    """Re-enrolling would let a stolen session swap in its own authenticator;
    turning 2FA off first needs the password and a current code."""
    if user.totp_enabled:
        raise HTTPException(
            status_code=409,
            detail="2FA is already on. Turn it off first (needs your password and a code).",
        )


def _refuse_if_account_blocked(user_context) -> None:
    """Wrong passwords on /password and /totp/disable count toward the login
    cap (_login_failed), so a stolen session cannot guess without limit."""
    wait = login_account_limiter.blocked_for(_normalized_email(user_context.email), "any")
    if wait:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=f"Too many attempts. Try again in {wait} seconds.",
            headers={"Retry-After": str(wait)},
        )


@router.post("/totp/setup", response_model=TOTPSetupResponse, dependencies=[Depends(require_local_identity)])
async def totp_setup(request: Request, db: AsyncSession = Depends(get_db)):
    """
    Generate secret and QR code for TOTP setup.
    User must be authenticated.
    """
    user_context = get_current_user_from_request(request)

    # Generate Secret
    secret = pyotp.random_base32()

    # Generate QR Code
    uri = pyotp.totp.TOTP(secret).provisioning_uri(
        name=user_context.email, issuer_name="Inferia LLM"
    )

    img = qrcode.make(uri, image_factory=PyPNGImage)
    buffered = io.BytesIO()
    img.save(buffered)
    qr_b64 = base64.b64encode(buffered.getvalue()).decode()

    # Store secret temporarily or in DB?
    # Fetch User
    stmt = select(DBUser).where(DBUser.id == user_context.user_id)
    result = await db.execute(stmt)
    user = result.scalars().first()

    if not user:
        raise HTTPException(status_code=404, detail="User not found")
    _refuse_while_2fa_on(user)

    user.totp_pending_secret = secret
    # user.totp_enabled = False # Keep false until verified
    await db.commit()

    return TOTPSetupResponse(secret=secret, qr_code=f"data:image/png;base64,{qr_b64}")


@router.post("/totp/verify", dependencies=[Depends(require_local_identity)])
async def totp_verify(
    payload: TOTPVerifyRequest, request: Request, db: AsyncSession = Depends(get_db)
):
    """
    Verify and enable TOTP.
    """
    user_context = get_current_user_from_request(request)

    stmt = select(DBUser).where(DBUser.id == user_context.user_id)
    result = await db.execute(stmt)
    user = result.scalars().first()

    if not user or not user.totp_pending_secret:
        raise HTTPException(status_code=400, detail="TOTP setup not requested")
    _refuse_while_2fa_on(user)

    totp = pyotp.TOTP(user.totp_pending_secret)
    if not totp.verify(payload.totp_code):
        raise HTTPException(status_code=400, detail="Invalid Code")

    user.totp_secret = user.totp_pending_secret
    user.totp_pending_secret = None
    user.totp_enabled = True
    await db.commit()

    await audit_service.log_event(
        db,
        AuditLogCreate(
            user_id=user_context.user_id,
            org_id=user_context.org_id,
            action="user.2fa_enabled",
            resource_type="user",
            resource_id=user_context.user_id,
            status="success",
        ),
    )

    return {"status": "enabled"}


@router.post("/totp/disable", dependencies=[Depends(require_local_identity)])
async def totp_disable(
    payload: TOTPDisableRequest, request: Request, db: AsyncSession = Depends(get_db)
):
    """Disable TOTP. Needs the password and a current code: a stolen session
    alone must not be able to remove the second factor."""
    user_context = get_current_user_from_request(request)
    _refuse_if_account_blocked(user_context)

    stmt = select(DBUser).where(DBUser.id == user_context.user_id)
    result = await db.execute(stmt)
    user = result.scalars().first()

    if not user:
        raise HTTPException(status_code=404, detail="User not found")
    if not auth_service.verify_password(payload.password, user.password_hash):
        _login_failed(_normalized_email(user_context.email))
        raise HTTPException(status_code=400, detail="Password is incorrect")
    if not (user.totp_enabled and user.totp_secret and pyotp.TOTP(user.totp_secret).verify(payload.totp_code)):
        _login_failed(_normalized_email(user_context.email))
        raise HTTPException(status_code=400, detail="Invalid 2FA code")

    user.totp_enabled = False
    user.totp_secret = None
    await db.commit()

    await audit_service.log_event(
        db,
        AuditLogCreate(
            user_id=user_context.user_id,
            org_id=user_context.org_id,
            action="user.2fa_disabled",
            resource_type="user",
            resource_id=user_context.user_id,
            status="success",
        ),
    )

    return {"status": "disabled"}
