from datetime import datetime, timezone
from typing import Annotated

from pydantic import AfterValidator, PlainSerializer, WithJsonSchema


def _path_name(value: str) -> str:
    """New names must round-trip through a single decoded URL path segment."""
    name = value.strip()
    if not name.strip(".") or "/" in name or "\\" in name:
        raise ValueError("Names cannot be empty, contain slashes or consist only of dots")
    if any(ord(char) < 32 or 127 <= ord(char) <= 159 for char in name):
        raise ValueError("Names cannot contain control characters")
    return name


# Apply only to creates. Stored names must remain readable after an upgrade.
NewPathName = Annotated[str, AfterValidator(_path_name)]


def utcnow_naive():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _as_utc_iso(value: datetime) -> str:
    """Naive values are stored as UTC; say so, or browsers read them as local time."""
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.isoformat()


# A datetime that leaves the API with its UTC offset, e.g. "...T08:37:11+00:00".
UTCDateTime = Annotated[
    datetime,
    PlainSerializer(_as_utc_iso, return_type=str, when_used="json"),
    WithJsonSchema({"type": "string", "format": "date-time"}),
]
