"""Seed a standalone installation or verify an already initialized replica."""

import asyncio
import logging

from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from api_gateway.db.models import Organization, User, UserOrganization, Role
from api_gateway.config import settings
from api_gateway.rbac.auth import auth_service
from api_gateway.schemas.auth import PermissionEnum
from api_gateway.rbac.permissions import (
    canonical_permissions,
    normalize_permissions,
)

logger = logging.getLogger(__name__)

# Defaults for new installations. Operators may narrow either role later.
MEMBER_PERMISSIONS = [
    PermissionEnum.DEPLOYMENT_LIST.value,
    PermissionEnum.DEPLOYMENT_CREATE.value,
    PermissionEnum.DEPLOYMENT_UPDATE.value,
    PermissionEnum.DEPLOYMENT_DELETE.value,
    PermissionEnum.MODEL_ACCESS.value,
    PermissionEnum.API_KEY_LIST.value,
    PermissionEnum.API_KEY_CREATE.value,
    PermissionEnum.API_KEY_REVOKE.value,
    PermissionEnum.ORG_VIEW.value,
    PermissionEnum.MODEL_LIST.value,
    PermissionEnum.MODEL_ADD.value,
    PermissionEnum.MODEL_DELETE.value,
]

_BUILTIN_ROLES = {
    "admin": ("Administrator with full access", canonical_permissions()),
    "member": ("Standard organization member", sorted(MEMBER_PERMISSIONS)),
}


async def _seed_roles(db: AsyncSession) -> None:
    roles = {role.name: role for role in await db.scalars(select(Role))}
    for name, (description, permissions) in _BUILTIN_ROLES.items():
        if name not in roles:
            db.add(Role(name=name, description=description, permissions=permissions))

    # Keep the legacy permission migration without resetting operator edits.
    for role in roles.values():
        normalized, mapped, unknown = normalize_permissions(role.permissions or [])
        if mapped or unknown:
            logger.info("Migrating legacy permissions on role %s", role.name)
            role.permissions = normalized


def _admin_email() -> str:
    email = (settings.superadmin_email or "").strip()
    if not email and (not settings.is_external_mode or settings.superadmin_password):
        raise RuntimeError("Set SUPERADMIN_EMAIL to the local administrator account")
    return email


async def _has_admin(db: AsyncSession, email: str) -> bool:
    # Use the email index on the normal path. Older installs can have mixed-case
    # addresses. A shadow identity cannot be used for local recovery.
    account = select(User.id, User.password_hash.startswith("$2"))
    row = (await db.execute(account.where(User.email == email))).one_or_none()
    if row is None:
        row = (
            await db.execute(account.where(func.lower(User.email) == email.lower()))
        ).one_or_none()
    if row is None:
        return False

    user_id, local = row
    if not local:
        raise RuntimeError("SUPERADMIN_EMAIL must identify a local password account")

    # default_org_id is a user preference and can point to a different tenant.
    # Never create a membership or restore a revoked grant for an existing user.
    membership = (
        select(UserOrganization.id)
        .join(Organization, Organization.id == UserOrganization.org_id)
        .where(UserOrganization.user_id == user_id, UserOrganization.role == "admin")
        .limit(1)
    )
    if await db.scalar(membership) is None:
        raise RuntimeError(
            "Configured superadmin has no admin membership. Check access grants."
        )
    return True


async def verify_bootstrap(db: AsyncSession) -> None:
    """Require a working seed before serving, without changing any application data."""
    email = _admin_email()
    await db.execute(text("SET TRANSACTION READ ONLY"))
    roles = await db.scalars(select(Role).where(Role.name.in_(_BUILTIN_ROLES)))
    present = {role.name for role in roles if isinstance(role.permissions, list)}
    if present != _BUILTIN_ROLES.keys():
        raise RuntimeError(
            "Missing or invalid built-in roles. Run database bootstrap first."
        )
    if email:
        if not await _has_admin(db, email):
            raise RuntimeError(
                "Configured superadmin is missing. Check database bootstrap."
            )
    elif await db.scalar(select(Organization.id).limit(1)) is None:
        raise RuntimeError("Missing organization. Run database bootstrap first.")


async def initialize_default_org(db: AsyncSession) -> None:
    """Seed roles, organization and initial account in one serialized transaction."""
    email = _admin_email()
    async with db.begin():
        # Serialize concurrent first starts on the same PostgreSQL database.
        await db.execute(
            text("SELECT pg_advisory_xact_lock(hashtext('inferia:gateway:bootstrap'))")
        )
        await _seed_roles(db)
        if email and await _has_admin(db, email):
            return

        # SSO-only sites need no local password account. Existing installations
        # must never acquire a new owner just because an environment value changed.
        has_orgs = await db.scalar(select(Organization.id).limit(1)) is not None
        if not email and has_orgs:
            return
        if email:
            if await db.scalar(select(User.id).limit(1)) is not None:
                raise RuntimeError(
                    "SUPERADMIN_EMAIL does not match an existing account"
                )
            if not (settings.superadmin_password or "").strip():
                raise RuntimeError(
                    "Set SUPERADMIN_PASSWORD for the initial administrator"
                )

        if has_orgs:
            org_id = await db.scalar(
                select(Organization.id).where(
                    Organization.name == settings.default_org_name
                )
            )
            if org_id is None:
                raise RuntimeError(
                    "DEFAULT_ORG_NAME does not match an existing organization"
                )
        else:
            org = Organization(name=settings.default_org_name, log_payloads=False)
            db.add(org)
            await db.flush()
            org_id = org.id

        if email:
            password_hash = await asyncio.to_thread(
                auth_service.get_password_hash, settings.superadmin_password
            )
            user = User(email=email, password_hash=password_hash, default_org_id=org_id)
            db.add(user)
            await db.flush()
            db.add(UserOrganization(user_id=user.id, org_id=org_id, role="admin"))
