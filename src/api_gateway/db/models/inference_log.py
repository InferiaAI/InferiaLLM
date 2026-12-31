from sqlalchemy import Column, String, Integer, DateTime, ForeignKey, func, JSON, Boolean, Float
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy import null, select
from sqlalchemy.orm import with_expression
from common.inference_privacy import client_ip_logging_enabled
from ..database import Base
import uuid


class InferenceLog(Base):
    __tablename__ = "inference_logs"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    deployment_id = Column(
        UUID(as_uuid=True),
        ForeignKey("model_deployments.deployment_id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    user_id = Column(String, index=True, nullable=False)  # User ID or API key context
    ip_address = Column(String, index=True, nullable=True)  # Client IP supplied by caller/proxy
    request_id = Column(String, index=True, nullable=True)  # X-Request-ID; null on rows logged before it was stored

    # Request Info
    request_payload = Column(JSON, nullable=True)  # Full request body (optional to save space)
    model = Column(String, index=True, nullable=False)
    
    # Performance Metrics
    latency_ms = Column(Integer, nullable=True)  # Total request latency in milliseconds
    ttft_ms = Column(Integer, nullable=True)     # Time to first token (for streaming)
    tokens_per_second = Column(Float, nullable=True)  # Output generation speed
    
    # Token Usage
    prompt_tokens = Column(Integer, default=0)
    completion_tokens = Column(Integer, default=0)
    total_tokens = Column(Integer, default=0)
    
    # Response Info
    status_code = Column(Integer, default=200)
    error_message = Column(String, nullable=True)
    is_streaming = Column(Boolean, default=False)
    applied_policies = Column(JSON, nullable=True)  # List of policies applied (e.g. rate_limit, quota)
    
    created_at = Column(DateTime, default=func.now(), index=True)

    @classmethod
    def select_for_reporting(cls):
        """Avoid fetching historical addresses or triggering an ORM lazy load."""
        query = select(cls)
        if not client_ip_logging_enabled():
            query = query.options(with_expression(cls.ip_address, null()))
        return query
