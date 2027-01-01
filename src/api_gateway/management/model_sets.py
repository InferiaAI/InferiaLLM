"""Organization-scoped saved model selections, separate from inference authorization."""

from typing import Annotated, Literal, Self
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator
from pydantic_core import PydanticCustomError
from sqlalchemy import (
    Column,
    Float,
    ForeignKey,
    Integer,
    String,
    UniqueConstraint,
    Uuid,
    func,
    select,
)
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from api_gateway.db.database import Base, get_db
from api_gateway.db.models import AuditLog, Deployment
from api_gateway.management.dependencies import get_current_user_context
from api_gateway.rbac.authorization import authz_service
from api_gateway.schemas.auth import PermissionEnum, UserContext

router = APIRouter(prefix="/model-sets", tags=["Model sets"])


class ModelSetConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    name: Annotated[
        str,
        StringConstraints(
            strip_whitespace=True,
            min_length=1,
            max_length=80,
            pattern=r"^[^\x00-\x1f]+$",
        ),
    ]
    mode: Literal["voice", "review", "compare"]
    primary_id: UUID
    secondary_id: UUID | None = None
    transcription_id: UUID | None = None
    speech_id: UUID | None = None
    instructions: str = Field(default="", max_length=2000, pattern=r"^[^\x00]*$")
    temperature: float = Field(default=0.7, ge=0, le=2, strict=True)
    max_tokens: int = Field(default=1024, ge=1, le=4096, strict=True)
    voice: Annotated[
        str,
        StringConstraints(
            strip_whitespace=True,
            min_length=1,
            max_length=64,
            pattern=r"^[^\x00-\x1f]+$",
        ),
    ] = "alloy"
    timeout_seconds: int = Field(default=60, ge=5, le=180, strict=True)

    @model_validator(mode="after")
    def validate_slots(self) -> Self:
        if self.mode == "voice":
            if not self.transcription_id or not self.speech_id or self.secondary_id:
                raise PydanticCustomError(
                    "voice_slots",
                    "Choose transcription, chat and speech deployments only",
                )
        elif (
            not self.secondary_id
            or self.primary_id == self.secondary_id
            or self.transcription_id
            or self.speech_id
        ):
            raise PydanticCustomError(
                "chat_slots", "Choose two distinct chat deployments only"
            )
        return self


class ModelSet(ModelSetConfig):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    version: int


class ModelSetPage(BaseModel):
    items: list[ModelSet]
    total: int


class SavedModelSet(Base):
    __tablename__ = "model_sets"
    __table_args__ = (UniqueConstraint("org_id", "name"),)

    id = Column(Uuid, primary_key=True)
    org_id = Column(
        String, ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False
    )
    name = Column(String(80), nullable=False)
    mode = Column(String, nullable=False)
    primary_id = Column(Uuid, nullable=False)
    secondary_id = Column(Uuid)
    transcription_id = Column(Uuid)
    speech_id = Column(Uuid)
    instructions = Column(String(2000), nullable=False)
    temperature = Column(Float, nullable=False)
    max_tokens = Column(Integer, nullable=False)
    voice = Column(String(64), nullable=False)
    timeout_seconds = Column(Integer, nullable=False)
    version = Column(Integer, nullable=False, default=1)


def _authorize(request: Request, permission: PermissionEnum) -> UserContext:
    user = get_current_user_context(request)
    authz_service.require_permission(user, permission)
    if not user.org_id:
        raise HTTPException(400, "Select an organization first")
    return user


async def _validate_deployments(db: AsyncSession, org_id: str, config: ModelSetConfig):
    # A single deployment may implement both audio endpoints. Never fetch its
    # credentials or endpoint. Lock selected rows through the configuration write.
    chat = {config.primary_id}
    if config.secondary_id:
        chat.add(config.secondary_id)
    audio = {i for i in (config.transcription_id, config.speech_id) if i}
    rows = await db.execute(
        select(Deployment.id, Deployment.model_type, Deployment.engine)
        .where(
            Deployment.org_id == org_id,
            Deployment.auto_replica_parent_id.is_(None),
            Deployment.id.in_(chat | audio),
        )
        .order_by(Deployment.id)
        .with_for_update(read=True)
    )
    deployments = rows.all()
    types = {ident: kind for ident, kind, _ in deployments}
    if any(types.get(i) != "inference" for i in chat) or any(
        types.get(i) != "audio_generation" for i in audio
    ):
        raise HTTPException(
            422, "Choose deployments of the required types in this organization"
        )
    for ident, _, engine in deployments:
        if ident == config.transcription_id and (engine or "").lower() in {"vllm-omni", "vllm_omni"}:
            raise HTTPException(422, "Choose a model that can transcribe recordings")
        if ident == config.speech_id and (engine or "").lower() == "vllm":
            raise HTTPException(422, "Choose a model that can produce speech")


async def _load(
    db: AsyncSession, org_id: str, set_id: UUID, version: int | None = None
):
    stmt = select(SavedModelSet).where(
        SavedModelSet.org_id == org_id, SavedModelSet.id == set_id
    )
    if version is not None:
        stmt = stmt.with_for_update()
    record = await db.scalar(stmt)
    if record is None:
        raise HTTPException(404, "Model set not found")
    if version is not None and record.version != version:
        raise HTTPException(409, "Model set changed. Reload it and retry.")
    return record


async def _commit(
    db: AsyncSession, user: UserContext, record: SavedModelSet, action: str
):
    # The audit must commit with the mutation. Omit names and free-form text.
    db.add(
        AuditLog(
            user_id=user.user_id,
            org_id=user.org_id,
            category="deployment",
            action=f"model_set.{action}",
            resource_type="model_set",
            resource_id=str(record.id),
            details={"mode": record.mode, "version": record.version},
        )
    )
    try:
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        if getattr(exc.orig, "sqlstate", None) == "23505":
            raise HTTPException(
                409, "A model set with that name already exists"
            ) from None
        raise


@router.get("")
async def list_model_sets(
    request: Request,
    offset: int = Query(0, ge=0, le=2_147_483_647),
    limit: int = Query(50, ge=1, le=100),
    db: AsyncSession = Depends(get_db),
) -> ModelSetPage:
    user = _authorize(request, PermissionEnum.DEPLOYMENT_LIST)
    scoped = SavedModelSet.org_id == user.org_id
    total = await db.scalar(
        select(func.count()).select_from(SavedModelSet).where(scoped)
    )
    rows = await db.scalars(
        select(SavedModelSet)
        .where(scoped)
        .order_by(SavedModelSet.name)
        .offset(offset)
        .limit(limit)
    )
    return ModelSetPage(items=list(rows), total=total)


@router.get("/{set_id}", response_model=ModelSet)
async def get_model_set(
    set_id: UUID, request: Request, db: AsyncSession = Depends(get_db)
):
    user = _authorize(request, PermissionEnum.DEPLOYMENT_LIST)
    return await _load(db, user.org_id, set_id)


@router.post("", response_model=ModelSet, status_code=201)
async def create_model_set(
    config: ModelSetConfig, request: Request, db: AsyncSession = Depends(get_db)
):
    user = _authorize(request, PermissionEnum.DEPLOYMENT_CREATE)
    await _validate_deployments(db, user.org_id, config)
    record = SavedModelSet(
        id=uuid4(), org_id=user.org_id, version=1, **config.model_dump()
    )
    db.add(record)
    await _commit(db, user, record, "create")
    return record


@router.put("/{set_id}", response_model=ModelSet)
async def update_model_set(
    set_id: UUID,
    config: ModelSetConfig,
    request: Request,
    version: int = Query(..., ge=1),
    db: AsyncSession = Depends(get_db),
):
    user = _authorize(request, PermissionEnum.DEPLOYMENT_UPDATE)
    record = await _load(db, user.org_id, set_id, version)
    await _validate_deployments(db, user.org_id, config)
    for key, value in config.model_dump().items():
        setattr(record, key, value)
    record.version += 1
    await _commit(db, user, record, "update")
    return record


@router.delete("/{set_id}", status_code=204)
async def delete_model_set(
    set_id: UUID,
    request: Request,
    version: int = Query(..., ge=1),
    db: AsyncSession = Depends(get_db),
):
    user = _authorize(request, PermissionEnum.DEPLOYMENT_DELETE)
    record = await _load(db, user.org_id, set_id, version)
    await db.delete(record)
    await _commit(db, user, record, "delete")
    return Response(status_code=204)
