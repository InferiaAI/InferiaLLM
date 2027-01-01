"""Legacy adapter name. Video job handling lives in handlers.video."""

from .image import InferaDiffusionImageAdapter


class InferaDiffusionVideoAdapter(InferaDiffusionImageAdapter):
    def get_chat_path(self) -> str:
        return "/generate/v1/videos/generations"
