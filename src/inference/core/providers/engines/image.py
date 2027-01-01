"""InferiaDiffusion accepts JSON with inline image and video inputs."""

from .text import ComputeAdapter

_DIFFUSION_FIELDS = {
    "model",
    "prompt",
    "negative_prompt",
    "n",
    "size",
    "response_format",
    "quality",
    "style",
    "step",
    "seed",
    "mode",
    "scheduler",
    "strength",
    "seconds",
    "input_reference",
    "image",
    "mask",
    "video",
}


class InferaDiffusionImageAdapter(ComputeAdapter):
    def get_chat_path(self) -> str:
        return "/v1/images/generations"

    def get_endpoint_path(self, request_type: str) -> str:
        path = super().get_endpoint_path(request_type)
        return "/generate" + path if path.startswith("/v1/videos/") else path

    def transform_request(self, payload: dict) -> dict:
        return {key: value for key, value in payload.items() if key in _DIFFUSION_FIELDS}
