"""Hosted catalog schema shared by the gateway and offline operator tools."""

from hashlib import blake2b
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)


ModelId = Annotated[str, Field(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9._/-]{0,127}$")]
KeyVariable = Annotated[str, Field(pattern=r"^INFERIA_SERVING_[A-Z0-9_]+$")]


class Deployment(Strict):
    id: ModelId
    name: str = Field(min_length=1, max_length=150)
    service_key_env: KeyVariable
    country_code: str = Field(pattern=r"^[A-Z]{2}$")
    region: str = Field(min_length=1, max_length=64)
    distributor: bool
    public: bool


SERVICE_PATHS = {
    "ocr": "/v1/ocr",
    "rerank": "/v1/rerank",
    "embedding": "/v1/embeddings",
    "image": "/v1/images/generations",
    "video": "/v1/videos/generations",
    "speech": "/v1/audio/speech",
    "transcription": "/v1/audio/transcriptions",
}


class ServiceOffer(Deployment):
    """One bounded output per request. The operator sets expensive parameters."""

    task: Literal["ocr", "rerank", "embedding", "image", "video", "speech", "transcription"]
    request_micros: int = Field(gt=0, le=10**10)
    async_jobs: bool = False
    max_characters: int | None = Field(default=None, ge=1, le=4096)
    max_page_tokens: int | None = Field(default=None, ge=16, le=4096)
    max_documents: int | None = Field(default=None, ge=2, le=32)
    size: str | None = Field(default=None, pattern=r"^[1-9][0-9]{1,3}x[1-9][0-9]{1,3}$")
    seconds: int | None = Field(default=None, ge=1, le=60)
    voice: str | None = Field(default=None, pattern=r"^[a-zA-Z0-9][a-zA-Z0-9._-]{0,63}$")

    @model_validator(mode="after")
    def validate_limits(self):
        if self.async_jobs and self.task != "video":
            raise ValueError("Only video offers can accept asynchronous jobs")
        required = {
            "ocr": {"max_page_tokens"},
            "rerank": {"max_documents", "max_characters"},
            "embedding": {"max_characters"},
            "speech": {"max_characters", "voice"},
            "transcription": {"seconds"},
            "image": {"max_characters", "size"},
            "video": {"max_characters", "size", "seconds"},
        }[self.task]
        limits = {"max_characters", "voice", "seconds", "size", "max_page_tokens", "max_documents"}
        if {field for field in limits if getattr(self, field) is not None} != required:
            raise ValueError(f"{self.task} requires only these limits: {', '.join(sorted(required))}")
        if self.task == "rerank" and self.max_characters * (self.max_documents + 1) > 131072:
            raise ValueError("Query and documents must fit 131072 characters in total")
        if self.size and max(map(int, self.size.split("x"))) > 2048:
            raise ValueError("Image and video sides cannot exceed 2048 pixels")
        if self.task == "video" and not 4 <= self.seconds <= 20:
            raise ValueError("Video duration must be 4 to 20 seconds")
        return self

    def listing(self):
        private = {"service_key_env", "distributor", "public"}
        if not self.async_jobs:
            private.add("async_jobs")
        return {
            **self.model_dump(exclude=private, exclude_none=True),
            "path": SERVICE_PATHS[self.task],
        }


class Fallback(Strict):
    deployment: ModelId
    service_key_env: KeyVariable
    channel: Literal["public", "distributor", "both"]

    def allows(self, kind: str) -> bool:
        channel = {"customer": "public", "distributor": "distributor"}.get(kind)
        return channel is not None and self.channel in (channel, "both")


class Candidate(Fallback):
    percent: int = Field(ge=1, le=100)


class Offer(Deployment):
    deployment: ModelId | None = None
    candidate: Candidate | None = None
    fallback: Fallback | None = None
    max_input_tokens: int = Field(ge=1, le=10_000_000)
    max_output_tokens: int = Field(ge=1, le=1_000_000)
    # Older catalogs specify independent limits. Most chat engines enforce a
    # single context window, so a shorter reply can leave room for more input.
    shared_context: bool = False
    input_micros_per_million: int = Field(ge=0, le=10**10)
    output_micros_per_million: int = Field(ge=0, le=10**10)

    @model_validator(mode="after")
    def validate_routes(self):
        deployments = {self.deployment or self.id}
        keys = {self.service_key_env}
        for name, other in (("candidate", self.candidate), ("fallback", self.fallback)):
            if other is None:
                continue
            if other.deployment in deployments or other.service_key_env in keys:
                raise ValueError(f"Use a separate deployment and scoped credential for the {name}")
            if ((other.allows("customer") and not self.public)
                    or (other.allows("distributor") and not self.distributor)):
                raise ValueError(f"Publish the model to the selected {name} channel first")
            deployments.add(other.deployment)
            keys.add(other.service_key_env)
        return self

    def route(self, account: UUID, kind: str) -> tuple[str, str]:
        """Assign accounts consistently across replicas, retries and key rotations."""
        other = self.candidate
        if other and other.allows(kind):
            # Neither the caller's request ID nor the percentage changes the bucket.
            digest = blake2b(account.bytes + self.id.encode(), digest_size=8).digest()
            if int.from_bytes(digest, "big") % 100 < other.percent:
                return other.deployment, other.service_key_env
        return self.deployment or self.id, self.service_key_env

    def charge(self, prompt: int, completion: int) -> int:
        # Round once per request, to the next whole millionth of a dollar.
        return (prompt * self.input_micros_per_million +
                completion * self.output_micros_per_million + 999_999) // 1_000_000

    def price(self, kind: str) -> dict:
        micros = (self.input_micros_per_million if kind == "prompt"
                  else self.output_micros_per_million)
        return {"type": kind, "unit": "token", "cost_usd": f"0.{micros:012d}"}

    def feed(self):
        return {
            "schema_version": "2.4", "id": self.id, "name": self.name,
            "input_modalities": [{
                "type": "text",
                "supported_inputs": {"max_context_length": {"value": self.max_input_tokens, "unit": "token"}},
                "pricing": [self.price("prompt")],
            }],
            "output_modalities": [{
                "type": "text", "streaming": True,
                "max_length": {"value": self.max_output_tokens, "unit": "token"},
                "supported_parameters": {
                    "temperature": {"type": "range", "min": 0, "max": 2},
                    "max_tokens": {"type": "integer", "min": 1, "max": self.max_output_tokens, "unit": "token"},
                },
                "pricing": [self.price("completion")],
            }],
            "datacenters": [{"country_code": self.country_code, "region": self.region}],
        }
