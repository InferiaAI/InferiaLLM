"""Handler modules for each inference request type."""

from .audio import AudioHandler
from .completion import CompletionHandler
from .documents import DocumentHandler
from .embedding import EmbeddingHandler
from .image import ImageHandler
from .messages import MessagesHandler
from .video import VideoHandler

__all__ = [
    "AudioHandler",
    "CompletionHandler",
    "DocumentHandler",
    "EmbeddingHandler",
    "ImageHandler",
    "MessagesHandler",
    "VideoHandler",
]
