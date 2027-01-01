"""Hosted catalog schema shared by the gateway and offline operator tools."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)


class Deployment(Strict):
    id: str = Field(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9._/-]{0,127}$")
    name: str = Field(min_length=1, max_length=150)
    service_key_env: str = Field(pattern=r"^INFERIA_SERVING_[A-Z0-9_]+$")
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
    max_characters: int | None = Field(default=None, ge=1, le=4096)
    max_page_tokens: int | None = Field(default=None, ge=16, le=4096)
    max_documents: int | None = Field(default=None, ge=2, le=32)
    size: str | None = Field(default=None, pattern=r"^[1-9][0-9]{1,3}x[1-9][0-9]{1,3}$")
    seconds: int | None = Field(default=None, ge=1, le=60)
    voice: str | None = Field(default=None, pattern=r"^[a-zA-Z0-9][a-zA-Z0-9._-]{0,63}$")

    @model_validator(mode="after")
    def validate_limits(self):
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
        return {
            **self.model_dump(exclude={"service_key_env", "distributor", "public"}, exclude_none=True),
            "path": SERVICE_PATHS[self.task],
        }


class Offer(Deployment):
    max_input_tokens: int = Field(ge=1, le=10_000_000)
    max_output_tokens: int = Field(ge=1, le=1_000_000)
    # Older catalogs specify independent limits. Most chat engines enforce a
    # single context window, so a shorter reply can leave room for more input.
    shared_context: bool = False
    input_micros_per_million: int = Field(ge=0, le=10**10)
    output_micros_per_million: int = Field(ge=0, le=10**10)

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
