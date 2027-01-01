from pydantic import BaseModel, ConfigDict, field_validator, model_validator
from typing import Optional, List, Dict, Any, Literal
from api_gateway.schemas.common import UTCDateTime
from common.model_types import validate_rerank_endpoint


# --- Organization ---
class OrganizationCreate(BaseModel):
    name: str
    log_payloads: bool = False


class OrganizationResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    name: str
    log_payloads: bool = False
    created_at: UTCDateTime

    @field_validator("log_payloads", mode="before")
    @classmethod
    def _explicit_payload_opt_in(cls, value: Any) -> bool:
        # Older schemas allow NULL. Never present it as consent.
        return value is True


class OrganizationCreated(OrganizationResponse):
    api_key: str


class OrganizationUpdate(BaseModel):
    name: Optional[str] = None
    log_payloads: Optional[bool] = None


# --- User ---
class UserCreate(BaseModel):
    email: str
    password: str
    role: Literal["admin", "member"] = "member"


class UserResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    email: str
    role: str
    org_id: Optional[str] = None
    created_at: UTCDateTime


# --- Invitation ---
class InviteRequest(BaseModel):
    email: str
    role: Literal["admin", "member"] = "member"


class InviteResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    email: str
    role: str
    token: str
    invite_link: str
    status: str
    expires_at: UTCDateTime
    created_at: UTCDateTime


class InvitationListResponse(BaseModel):
    invitations: List[InviteResponse]


class RegisterRequest(BaseModel):
    email: str
    password: str
    organization_name: Optional[str] = None  # For new organization
    invite_token: Optional[str] = None  # For joining existing organization


class RegisterInviteRequest(BaseModel):
    token: str
    password: str
    name: Optional[str] = None  # Optional name if we start supporting it


# --- Deployment ---
class DeploymentCreate(BaseModel):
    name: str  # e.g. "My production model" (maps to model_name)
    model_name: str  # e.g. "gpt-4"
    provider: str  # (maps to engine)
    endpoint_url: Optional[str] = None  # (maps to endpoint)
    credentials_json: Dict[str, Any]  # (maps to configuration)
    model_type: str = "inference"  # inference, embedding, image_generation, etc.

    # Prefill-decode (disaggregated) deployment fields
    prefill_replicas: Optional[int] = None
    decode_replicas: Optional[int] = None
    prefill_gpu_indices: Optional[List[int]] = None
    decode_gpu_indices: Optional[List[int]] = None

    # Auto-replica settings
    auto_replica_enabled: bool = False
    tokens_per_second_threshold: Optional[float] = None

    @model_validator(mode="after")
    def validate_task(self):
        if self.model_type == "rerank":
            validate_rerank_endpoint(
                self.provider, self.endpoint_url, has_key=bool(self.credentials_json.get("api_key"))
            )
        return self


class DeploymentResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str  # UUID converted to string
    model_name: str
    engine: Optional[str] = None  # Provider type (openai, anthropic, vllm, etc.)
    endpoint: Optional[str] = None  # API endpoint URL
    org_id: Optional[str] = None
    llmd_resource_name: Optional[str] = None  # Custom deployment name
    inference_model: Optional[str] = None  # Backend model identifier
    model_type: str = "inference"  # inference, embedding, image_generation, etc.
    auto_replica_enabled: bool = False
    tokens_per_second_threshold: Optional[float] = None
    auto_replica_last_scale_at: Optional[UTCDateTime] = None
    created_at: Optional[UTCDateTime] = None

    # Validator to convert UUID to string
    @field_validator("id", mode="before")
    @classmethod
    def convert_uuid_to_str(cls, v):
        if v is not None:
            return str(v)
        return v


# --- API Keys ---
class ApiKeyCreate(BaseModel):
    name: str
    days_valid: int = 30
    deployment_id: Optional[str] = None


class ApiKeyResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    name: str
    prefix: str
    is_active: bool
    created_at: UTCDateTime
    last_used_at: Optional[UTCDateTime] = None


class ApiKeyCreatedResponse(ApiKeyResponse):
    secret_key: str  # The raw key "sk-..."
