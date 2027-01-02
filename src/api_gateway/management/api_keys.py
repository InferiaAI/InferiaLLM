from fastapi import APIRouter, Depends, HTTPException, Request, Query, Response
from sqlalchemy import func
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select
from typing import List
import uuid
from datetime import datetime, timezone


def utcnow_naive():
    return datetime.now(timezone.utc).replace(tzinfo=None)


from api_gateway.db.database import get_db
from api_gateway.db.models import ApiKey as DBApiKey
from api_gateway.db.models import Deployment as DBDeployment
from api_gateway.schemas.management import ApiKeyCreate, ApiKeyResponse, ApiKeyCreatedResponse
from api_gateway.schemas.auth import PermissionEnum
from api_gateway.management.dependencies import get_current_user_context
from api_gateway.policy.engine import policy_engine
from api_gateway.rbac.authorization import authz_service
from api_gateway.rbac.auth import auth_service

router = APIRouter(tags=["API Keys"])


@router.post("/api-keys", response_model=ApiKeyCreatedResponse, status_code=201)
async def create_api_key(
    key_data: ApiKeyCreate, request: Request, db: AsyncSession = Depends(get_db)
):
    user_ctx = get_current_user_context(request)
    authz_service.require_permission(user_ctx, PermissionEnum.API_KEY_CREATE)

    if not user_ctx.org_id:
        raise HTTPException(
            status_code=400, detail="Action requires organization context"
        )

    if key_data.deployment_id:
        # A key bound to another org's deployment would serve that deployment.
        try:
            deployment_uuid = uuid.UUID(key_data.deployment_id)
        except ValueError:
            raise HTTPException(status_code=404, detail="Deployment not found")
        owned = await db.execute(
            select(DBDeployment.id).where(
                (DBDeployment.id == deployment_uuid)
                & (DBDeployment.org_id == user_ctx.org_id)
            )
        )
        if owned.scalar_one_or_none() is None:
            raise HTTPException(status_code=404, detail="Deployment not found")

    raw_key = f"sk-{uuid.uuid4().hex}"
    key_hash = auth_service.get_password_hash(raw_key)
    prefix = raw_key[:6] + "..."

    new_key = DBApiKey(
        name=key_data.name,
        key_hash=key_hash,
        prefix=prefix,
        org_id=user_ctx.org_id,
        deployment_id=key_data.deployment_id,
    )

    db.add(new_key)
    await db.commit()
    await db.refresh(new_key)

    # Log API Key creation
    from api_gateway.audit.service import audit_service
    from api_gateway.models import AuditLogCreate

    await audit_service.log_event(
        db,
        AuditLogCreate(
            user_id=user_ctx.user_id,
            org_id=user_ctx.org_id,
            action="api_key.create",
            resource_type="api_key",
            resource_id=new_key.id,
            details={
                "name": new_key.name,
                "prefix": new_key.prefix,
                "deployment_id": new_key.deployment_id,
            },
            status="success",
        ),
    )

    return ApiKeyCreatedResponse(
        id=new_key.id,
        name=new_key.name,
        prefix=new_key.prefix,
        is_active=new_key.is_active,
        created_at=new_key.created_at,
        last_used_at=new_key.last_used_at,
        secret_key=raw_key,
    )


@router.get("/api-keys", response_model=List[ApiKeyResponse])
async def list_api_keys(
    request: Request,
    response: Response,
    skip: int = Query(0, ge=0, description="Number of API keys to skip"),
    limit: int = Query(
        50, ge=1, le=100, description="Maximum number of API keys to return"
    ),
    db: AsyncSession = Depends(get_db),
):
    """Return key metadata, newest first, with the organization total in X-Total-Count."""
    user_ctx = get_current_user_context(request)
    authz_service.require_permission(user_ctx, PermissionEnum.API_KEY_LIST)

    response.headers["Access-Control-Expose-Headers"] = "X-Total-Count"
    if not user_ctx.org_id:
        response.headers["X-Total-Count"] = "0"
        return []

    owned = DBApiKey.org_id == user_ctx.org_id
    # Count and page the same snapshot without reading stored key hashes.
    result = await db.execute(
        select(
            DBApiKey.id,
            DBApiKey.name,
            DBApiKey.prefix,
            DBApiKey.is_active,
            DBApiKey.created_at,
            DBApiKey.last_used_at,
            func.count().over().label("total"),
        )
        .where(owned)
        .order_by(DBApiKey.created_at.desc(), DBApiKey.id)
        .offset(skip)
        .limit(limit)
    )
    rows = result.mappings().all()
    total = rows[0]["total"] if rows else 0
    if skip and not rows:
        # An out-of-range page has no row to carry the window count.
        total = await db.scalar(select(func.count()).select_from(DBApiKey).where(owned))
    response.headers["X-Total-Count"] = str(total)
    return rows


@router.delete("/api-keys/{key_id}", status_code=204)
async def revoke_api_key(
    key_id: str, request: Request, db: AsyncSession = Depends(get_db)
):
    user_ctx = get_current_user_context(request)
    authz_service.require_permission(user_ctx, PermissionEnum.API_KEY_REVOKE)

    if not user_ctx.org_id:
        raise HTTPException(
            status_code=400, detail="Action requires organization context"
        )

    result = await db.execute(
        select(DBApiKey).where(
            (DBApiKey.id == key_id) & (DBApiKey.org_id == user_ctx.org_id)
        )
    )
    api_key = result.scalars().first()

    if not api_key:
        raise HTTPException(status_code=404, detail="API Key not found")

    # Soft delete / deactivation
    api_key.is_active = False
    api_key.last_used_at = utcnow_naive()
    await db.commit()

    # Evict only after commit. The unified app also owns the inference cache.
    policy_engine.context_cache.revoke(api_key.id)
    revoke_local = getattr(request.app.state, "revoke_inference_key", None)
    if revoke_local:
        revoke_local(api_key.id)

    # Log revocation
    from api_gateway.audit.service import audit_service
    from api_gateway.models import AuditLogCreate

    await audit_service.log_event(
        db,
        AuditLogCreate(
            user_id=user_ctx.user_id,
            org_id=user_ctx.org_id,
            action="api_key.revoke",
            resource_type="api_key",
            resource_id=key_id,
            details={"name": api_key.name, "prefix": api_key.prefix},
            status="success",
        ),
    )
    return None
