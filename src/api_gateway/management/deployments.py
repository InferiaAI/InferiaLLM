from fastapi import APIRouter, Depends, HTTPException, Request, Query
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import delete, update
from sqlalchemy.future import select
from typing import List, Literal
from uuid import UUID

from api_gateway.db.database import get_db
from api_gateway.db.models import (
    ApiKey as DBApiKey,
    Deployment as DBDeployment,
    InferenceLog as DBInferenceLog,
    Policy as DBPolicy,
)
from api_gateway.schemas.management import (
    DeploymentCreate,
    DeploymentResponse,
)
from api_gateway.schemas.logging import InferenceLogResponse
from api_gateway.schemas.auth import PermissionEnum
from api_gateway.management.dependencies import get_current_user_context
from api_gateway.rbac.authorization import authz_service
from api_gateway.schemas.inference import ModelInfo, ModelsListResponse

router = APIRouter(tags=["Deployments"])


@router.get("/deployment-options")
async def deployment_options(
    request: Request,
    kind: Literal["inference", "audio_generation"],
    q: str = Query("", max_length=128),
    selected: list[UUID] = Query(default=[], max_length=3),
    db: AsyncSession = Depends(get_db),
):
    """Ready, routable deployments for one slot, including any current choices."""
    user = get_current_user_context(request)
    authz_service.require_permission(user, PermissionEnum.DEPLOYMENT_LIST)
    if not user.org_id:
        return {"items": [], "more": False}

    ready = select(
        DBDeployment.id.label("id"),
        DBDeployment.model_name.label("name"),
        DBDeployment.model_type,
        DBDeployment.engine,
        DBDeployment.state.label("status"),
    ).where(
        DBDeployment.org_id == user.org_id,
        DBDeployment.auto_replica_parent_id.is_(None),
        DBDeployment.model_type == kind,
        DBDeployment.state.in_(("RUNNING", "READY", "ready")),
    )
    # An earlier choice can be beyond the first page or outside the search.
    # A removed or inaccessible deployment must never turn into a different one.
    selection = DBDeployment.id.in_(selected)
    match = DBDeployment.model_name.icontains(q.strip(), autoescape=True)
    stmt = ready.where(selection | match).order_by(
        selection.desc(), DBDeployment.model_name, DBDeployment.id
    )
    limit = 50 + len(selected)
    result = await db.execute(stmt.limit(limit + 1))
    rows = result.mappings().all()
    return {"items": rows[:limit], "more": len(rows) > limit}


@router.post("/deployments", response_model=DeploymentResponse, status_code=201)
async def create_deployment(
    deployment_data: DeploymentCreate,
    request: Request,
    db: AsyncSession = Depends(get_db),
):
    user_ctx = get_current_user_context(request)
    authz_service.require_permission(user_ctx, PermissionEnum.DEPLOYMENT_CREATE)

    if not user_ctx.org_id:
        raise HTTPException(
            status_code=400, detail="Action requires organization context"
        )

    # Check if a deployment with the same name already exists in this org
    existing = await db.execute(
        select(DBDeployment).where(
            (DBDeployment.model_name == deployment_data.name)
            & (DBDeployment.org_id == user_ctx.org_id)
        )
    )
    if existing.scalars().first():
        raise HTTPException(
            status_code=409,
            detail="A deployment with this name already exists. Please try another name.",
        )

    # Merge prefill-decode fields into configuration so they flow to the worker
    config = dict(deployment_data.credentials_json)
    if deployment_data.prefill_replicas is not None:
        config["prefill_replicas"] = deployment_data.prefill_replicas
    if deployment_data.decode_replicas is not None:
        config["decode_replicas"] = deployment_data.decode_replicas
    if deployment_data.prefill_gpu_indices is not None:
        config["prefill_gpu_indices"] = deployment_data.prefill_gpu_indices
    if deployment_data.decode_gpu_indices is not None:
        config["decode_gpu_indices"] = deployment_data.decode_gpu_indices

    new_deployment = DBDeployment(
        model_name=deployment_data.name,
        inference_model=deployment_data.model_name,
        engine=deployment_data.provider,
        endpoint=deployment_data.endpoint_url,
        configuration=config,
        org_id=user_ctx.org_id,
        model_type=deployment_data.model_type,
    )

    db.add(new_deployment)
    await db.flush() # Get the ID before commit

    await db.commit()
    await db.refresh(new_deployment)

    # Log deployment creation
    from api_gateway.audit.service import audit_service
    from api_gateway.models import AuditLogCreate

    await audit_service.log_event(
        db,
        AuditLogCreate(
            user_id=user_ctx.user_id,
            org_id=user_ctx.org_id,
            action="deployment.create",
            resource_type="deployment",
            resource_id=new_deployment.id,
            details={
                "name": new_deployment.model_name,
                "model": new_deployment.inference_model,
                "engine": new_deployment.engine,
            },
            status="success",
        ),
    )

    return new_deployment


@router.get("/deployments", response_model=List[DeploymentResponse])
async def list_deployments(
    request: Request,
    skip: int = Query(0, ge=0, description="Number of deployments to skip"),
    limit: int = Query(
        50, ge=1, le=100, description="Maximum number of deployments to return"
    ),
    db: AsyncSession = Depends(get_db),
):
    """List deployments with pagination."""
    user_ctx = get_current_user_context(request)
    authz_service.require_permission(user_ctx, PermissionEnum.DEPLOYMENT_LIST)

    if not user_ctx.org_id:
        return []

    deployments_result = await db.execute(
        select(DBDeployment)
        .where(DBDeployment.org_id == user_ctx.org_id)
        .offset(skip)
        .limit(limit)
    )
    return deployments_result.scalars().all()


@router.get(
    "/deployments/{deployment_id}/logs", response_model=List[InferenceLogResponse]
)
async def get_deployment_logs(
    deployment_id: str,
    request: Request,
    limit: int = Query(
        50, ge=1, le=100, description="Maximum number of logs to return"
    ),
    offset: int = Query(0, ge=0, description="Number of logs to skip"),
    db: AsyncSession = Depends(get_db),
):
    user_ctx = get_current_user_context(request)
    authz_service.require_permission(user_ctx, PermissionEnum.DEPLOYMENT_LIST)

    if not user_ctx.org_id:
        raise HTTPException(
            status_code=400, detail="Action requires organization context"
        )

    deployment_result = await db.execute(
        select(DBDeployment).where(
            (DBDeployment.id == deployment_id)
            & (DBDeployment.org_id == user_ctx.org_id)
        )
    )
    deployment = deployment_result.scalars().first()

    if not deployment:
        raise HTTPException(status_code=404, detail="Deployment not found")

    logs_result = await db.execute(
        DBInferenceLog.select_for_reporting()
        .where(DBInferenceLog.deployment_id == deployment_id)
        .order_by(DBInferenceLog.created_at.desc())
        .limit(limit)
        .offset(offset)
    )

    return [InferenceLogResponse.model_validate(row) for row in logs_result.scalars().all()]


@router.get("/deployments/recent-logs", response_model=List[InferenceLogResponse])
async def get_all_inference_logs(
    request: Request,
    limit: int = Query(
        20, ge=1, le=100, description="Maximum number of logs to return"
    ),
    offset: int = Query(0, ge=0, description="Number of logs to skip"),
    db: AsyncSession = Depends(get_db),
):
    user_ctx = get_current_user_context(request)
    authz_service.require_permission(user_ctx, PermissionEnum.DEPLOYMENT_LIST)

    if not user_ctx.org_id:
        raise HTTPException(
            status_code=400, detail="Action requires organization context"
        )

    # Join with deployments to filter by org_id
    logs_result = await db.execute(
        DBInferenceLog.select_for_reporting()
        .join(DBDeployment, DBInferenceLog.deployment_id == DBDeployment.id)
        .where(DBDeployment.org_id == user_ctx.org_id)
        .order_by(DBInferenceLog.created_at.desc())
        .limit(limit)
        .offset(offset)
    )

    return [InferenceLogResponse.model_validate(row) for row in logs_result.scalars().all()]


@router.delete("/deployments/{deployment_id}", status_code=204)
async def delete_deployment(
    deployment_id: str, request: Request, db: AsyncSession = Depends(get_db)
):
    user_ctx = get_current_user_context(request)
    # Using CREATE permission as proxy for management if DELETE doesn't exist,
    # or specific DELETE if available. Checked schemas/auth.py in same turn.
    # Assuming DEPLOYMENT_CREATE implies management power for now, will adjust if DEPLOYMENT_DELETE exists.
    authz_service.require_permission(user_ctx, PermissionEnum.DEPLOYMENT_DELETE)

    if not user_ctx.org_id:
        raise HTTPException(
            status_code=400, detail="Action requires organization context"
        )

    result = await db.execute(
        select(DBDeployment).where(
            (DBDeployment.id == deployment_id)
            & (DBDeployment.org_id == user_ctx.org_id)
        )
    )
    deployment = result.scalars().first()

    if not deployment:
        raise HTTPException(status_code=404, detail="Deployment not found")

    # Defensively clean dependent rows for databases where FK actions were not
    # created with ON DELETE behavior.
    await db.execute(
        update(DBPolicy)
        .where(DBPolicy.deployment_id == deployment.id)
        .values(deployment_id=None)
    )
    await db.execute(
        update(DBApiKey)
        .where(DBApiKey.deployment_id == deployment.id)
        .values(deployment_id=None)
    )
    await db.execute(
        delete(DBInferenceLog).where(DBInferenceLog.deployment_id == deployment.id)
    )
    await db.delete(deployment)
    await db.commit()

    # Log deletion
    from api_gateway.audit.service import audit_service
    from api_gateway.models import AuditLogCreate

    await audit_service.log_event(
        db,
        AuditLogCreate(
            user_id=user_ctx.user_id,
            org_id=user_ctx.org_id,
            action="deployment.delete",
            resource_type="deployment",
            resource_id=deployment_id,
            details={"name": deployment.model_name, "model": deployment.inference_model},
            status="success",
        ),
    )
    return None


@router.get("/models", response_model=ModelsListResponse)
async def list_models(request: Request, db: AsyncSession = Depends(get_db)):
    user_ctx = get_current_user_context(request)
    authz_service.require_permission(user_ctx, PermissionEnum.MODEL_ACCESS)

    # Get available models from database (real deployments for this org)
    if not user_ctx.org_id:
        return ModelsListResponse(data=[])

    result = await db.execute(
        select(DBDeployment).where(
            (DBDeployment.org_id == user_ctx.org_id)
            & (DBDeployment.state.in_(["RUNNING", "READY", "ready"]))
        )
    )
    deployments = result.scalars().all()

    models = [
        ModelInfo(
            id=d.model_name,
            created=int(d.created_at.timestamp()) if d.created_at else 0,
            owned_by=d.org_id,
            description=f"Active deployment: {d.model_name}",
        )
        for d in deployments
    ]

    return ModelsListResponse(data=models)
