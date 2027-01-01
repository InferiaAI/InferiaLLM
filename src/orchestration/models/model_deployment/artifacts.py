"""Offline checks shared by imported snapshots and Hugging Face manifests."""

from __future__ import annotations

import re
from collections.abc import Iterable

HF_RECIPES = ("vllm", "vllm-omni", "tei", "infinity", "inferia-diffusion")

# A pipeline tag describes a task, not a guarantee of support for a
# particular model architecture. The selected recipe still needs a trial.
_CHAT = {
    "text-generation",
    "image-text-to-text",
    "audio-text-to-text",
    "video-text-to-text",
    "any-to-any",
}
_EMBEDDING = {"feature-extraction", "sentence-similarity"}
_MEDIA = {
    "image_generation": {"text-to-image", "image-to-image"},
    "video_generation": {"text-to-video", "image-to-video", "video-to-video"},
}
ENGINE_PIPELINE_MAP = {
    "vllm": {
        "inference": _CHAT,
        "embedding": _EMBEDDING,
        "rerank": {"text-classification", "text-ranking", "rerank", "reranking"},
        "audio_generation": {"automatic-speech-recognition"},
    },
    "vllm-omni": {**_MEDIA, "audio_generation": {"text-to-speech"}},
    "sglang": {"inference": _CHAT},
    "tei": {"embedding": _EMBEDDING},
    "infinity": {"embedding": _EMBEDDING},
    "localai": {"inference": _CHAT, "embedding": _EMBEDDING, **_MEDIA},
    "inferia-diffusion": _MEDIA,
    "ollama": {"inference": _CHAT, "embedding": _EMBEDDING},
}

# Keep this about what the configured launcher can consume. A repository
# with GGUF files needs an explicit file and tokenizer, which the current
# vLLM repository launcher does not select.
_SHARD = re.compile(r"(.+)-([0-9]{1,9})-of-([0-9]{1,9})(\.safetensors|\.bin|\.pt)$")


def transformer_snapshot_error(paths: Iterable[str]) -> str | None:
    """Check file layout without deserializing weights or executing model code."""
    names = {name for name in paths if "/" not in name}
    weights = {
        name
        for name in names
        if name.endswith((".safetensors", ".bin", ".pt"))
        and not name.startswith(("adapter_model.", "training_args.", "optimizer."))
    }
    if not weights and any(name.lower().endswith(".gguf") for name in names):
        return "This recipe cannot select a GGUF file. Use an Ollama release or a compatible model endpoint."
    if "config.json" not in names:
        return "The checkpoint needs a config.json at the repository root."
    if not weights:
        return "No model weights found. Supply a complete checkpoint, including the base model for adapters."

    groups: dict[tuple[str, str], tuple[int, set[int]]] = {}
    for name in weights:
        match = _SHARD.fullmatch(name)
        if not match:
            continue
        prefix, number, total, suffix = match.groups()
        index, count = int(number), int(total)
        expected, seen = groups.setdefault((prefix, suffix), (count, set()))
        if count != expected or not 1 <= index <= count or index in seen:
            return "Inconsistent weight shard numbers. Check the model revision."
        seen.add(index)
    if any(len(seen) != count for count, seen in groups.values()):
        return "Missing weight shards. Copy every part of the same checkpoint."
    return None
