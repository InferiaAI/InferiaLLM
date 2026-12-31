"""Reported card capacity for operators. Never used to authorize placement."""

from time import monotonic

from pydantic import BaseModel, ConfigDict, Field, ValidationError


class ReportedGPU(BaseModel):
    model_config = ConfigDict(
        strict=True, str_strip_whitespace=True, from_attributes=True
    )

    index: int = Field(ge=0, lt=256)
    name: str = Field(min_length=1, max_length=128)
    mem_total_mib: int = Field(gt=0, le=2**31 - 1)


def reported_cards(samples, expected: int) -> list[ReportedGPU]:
    """Reject partial or ambiguous sets, including device-file-only detection."""
    if not isinstance(samples, list) or not 0 < len(samples) == expected <= 256:
        return []
    try:
        cards = [ReportedGPU.model_validate(sample) for sample in samples]
    except ValidationError:
        return []
    if len({card.index for card in cards}) != expected:
        return []
    if any(
        not card.name.isprintable() or card.name.lower() in {"nvidia", "unknown"}
        for card in cards
    ):
        return []
    return cards


def live_specs(connections) -> list[dict]:
    """Summarize distinct card capacities. Never carry samples across reconnects."""
    # Heartbeats normally arrive every five seconds. Use server reception time.
    cutoff = monotonic() - 60
    specs = set()
    for conn in connections:
        report = conn.extras.get("gpu_inventory")
        if not report or report[0] < cutoff or not report[1]:
            return []
        specs.update((card.name, card.mem_total_mib) for card in report[1])
    return [{"gpu_type": name, "vram": mib / 1024} for name, mib in sorted(specs)]
