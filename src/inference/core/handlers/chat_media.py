"""Validate inline chat attachments and build a separate, file-free log payload."""

import base64

from anyio import to_thread
from fastapi import HTTPException

from common.media import pcm_wave, validate_image, validate_mp4

CHAT_MEDIA_ENGINES = frozenset({"vllm", "vllm-omni", "sglang", "openai", "generic"})
MAX_FILES = 4
MAX_BYTES = 16 << 20
_MEDIA_FIELDS = {
    "image",
    "images",
    "image_url",
    "input_image",
    "video",
    "videos",
    "video_url",
    "audio_url",
    "input_audio",
    "ref_audio",
    "file",
    "file_url",
    "files",
    "input_reference",
    "media_io_kwargs",
    "mm_processor_kwargs",
    "multi_modal_data",
    "multi_modal_uuids",
    "multimodal_data",
    "image_embeds",
    "audio_embeds",
    "video_embeds",
    "attachments",
    "audio",
    "document",
    "source",
    "image_prompt",
    "media",
    "media_url",
    "audio_data",
    "video_data",
    "image_data",
    "image_input",
}


def _inline(part: dict) -> tuple[str, str]:
    kind = part["type"]
    value = part.get(kind)
    if not isinstance(value, dict) or set(part) != {"type", kind}:
        raise HTTPException(400, "Invalid chat attachment")
    if kind == "input_audio":
        if (
            set(value) == {"format", "data"}
            and value["format"] == "wav"
            and isinstance(value["data"], str)
        ):
            return "audio/wav", value["data"]
        raise HTTPException(400, "Send WAV audio as base64")
    allowed = {"url", "detail"} if kind == "image_url" else {"url"}
    if set(value) - allowed or value.get("detail", "auto") not in ("auto", "high", "low"):
        raise HTTPException(400, "Invalid attachment options")
    url = value.get("url")
    types = ("image/png", "image/jpeg") if kind == "image_url" else ("video/mp4",)
    if isinstance(url, str):
        for mime in types:
            prefix = f"data:{mime};base64,"
            if url.startswith(prefix):
                return mime, url[len(prefix) :]
    raise HTTPException(400, "Only inline PNG, JPEG and MP4 data URLs are accepted")


def _validate_files(parts: list[dict]) -> None:
    remaining = MAX_BYTES
    for part in parts:
        mime, encoded = _inline(part)
        if len(encoded) > 4 * ((remaining + 2) // 3):
            raise HTTPException(413, "Chat attachments exceed 16 MiB")
        try:
            data = base64.b64decode(encoded, validate=True)
            remaining -= len(data)
            if remaining < 0:
                raise HTTPException(413, "Chat attachments exceed 16 MiB")
            if mime == "audio/wav":
                clean = pcm_wave(data, 60)
                if clean != data:
                    part["input_audio"]["data"] = base64.b64encode(clean).decode("ascii")
            elif mime == "video/mp4":
                validate_mp4(data)
            elif validate_image(data) != mime:
                raise ValueError("Mismatched image type")
        except ValueError:
            raise HTTPException(400, "Invalid or oversized chat attachment") from None


async def checked_chat(body: dict, engine: str) -> dict:
    """Return the original text request or a copy with media contents omitted."""
    extra = body.get("extra_body", {})
    if (
        _MEDIA_FIELDS.intersection(body)
        or not isinstance(extra, dict)
        or (_MEDIA_FIELDS | {"extra_body", "messages"}).intersection(extra)
    ):
        raise HTTPException(400, "Use inline chat content parts for media")

    files = []
    safe_messages = []
    for message in body["messages"]:
        if not isinstance(message, dict) or _MEDIA_FIELDS.intersection(message):
            raise HTTPException(400, "Invalid chat message")
        content = message.get("content")
        if content is None or isinstance(content, str):
            safe_messages.append(message)
            continue
        if not isinstance(content, list):
            raise HTTPException(400, "Expected text or a list of content parts")
        safe_parts = []
        for part in content:
            if not isinstance(part, dict):
                raise HTTPException(400, "Invalid content part")
            kind = part.get("type")
            if kind in ("text", "refusal"):
                if not isinstance(part.get(kind), str) or set(part) - {
                    "type",
                    kind,
                    "cache_control",
                }:
                    raise HTTPException(400, "Invalid text part")
                safe_parts.append(part)
                continue
            if (
                kind not in ("image_url", "input_audio", "video_url")
                or message.get("role") != "user"
            ):
                raise HTTPException(400, "Unsupported chat content part")
            files.append(part)
            if len(files) > MAX_FILES:
                raise HTTPException(400, "At most four chat attachments are allowed")
            safe_parts.append({"type": kind})
        safe_messages.append({**message, "content": safe_parts})

    if not files:
        return body
    if engine not in CHAT_MEDIA_ENGINES:
        raise HTTPException(400, "Use a chat deployment that supports inline media")
    await to_thread.run_sync(_validate_files, files)
    return {**body, "messages": safe_messages}
