"""Hosted catalog schema shared by the gateway and offline operator tools."""

from pydantic import BaseModel, ConfigDict, Field


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)


class Offer(Strict):
    id: str = Field(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9._/-]{0,127}$")
    name: str = Field(min_length=1, max_length=150)
    service_key_env: str = Field(pattern=r"^INFERIA_SERVING_[A-Z0-9_]+$")
    max_input_tokens: int = Field(ge=1, le=10_000_000)
    max_output_tokens: int = Field(ge=1, le=1_000_000)
    # Older catalogs specify independent limits. Most chat engines enforce a
    # single context window, so a shorter reply can leave room for more input.
    shared_context: bool = False
    input_micros_per_million: int = Field(ge=0, le=10**10)
    output_micros_per_million: int = Field(ge=0, le=10**10)
    country_code: str = Field(pattern=r"^[A-Z]{2}$")
    region: str = Field(min_length=1, max_length=64)
    distributor: bool
    public: bool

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
