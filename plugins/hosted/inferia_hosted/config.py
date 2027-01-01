"""Read hosted service settings only when this extension is explicitly enabled."""

import os
import re

from pydantic import EmailStr, TypeAdapter


def enabled() -> bool:
    return os.getenv("INFERIA_HOSTED_ENABLED", "").strip().lower() == "true"


def service_concurrency() -> int:
    value = os.getenv("INFERIA_HOSTED_SERVICE_CONCURRENCY", "8")
    if not re.fullmatch(r"[0-9]{1,2}", value) or not 1 <= int(value) <= 64:
        raise ValueError("Set INFERIA_HOSTED_SERVICE_CONCURRENCY to 1–64 per process")
    return int(value)


def video_limits() -> tuple[int, int]:
    """Outstanding asynchronous jobs in the shared ledger, including dispatch."""
    def setting(name, default, maximum):
        raw = os.getenv(name, str(default))
        if not re.fullmatch(r"[0-9]{1,6}", raw) or not 1 <= int(raw) <= maximum:
            raise ValueError(f"Set {name} to an integer between 1 and {maximum}")
        return int(raw)

    account = setting("INFERIA_HOSTED_VIDEO_ACCOUNT_LIMIT", 4, 1024)
    total = setting("INFERIA_HOSTED_VIDEO_GLOBAL_LIMIT", 128, 100000)
    if account > total:
        raise ValueError("INFERIA_HOSTED_VIDEO_ACCOUNT_LIMIT exceeds the global limit")
    return account, total


def initial_signup_mode() -> str:
    mode = os.getenv("INFERIA_HOSTED_SIGNUP_MODE", "").strip().lower() or "closed"
    if mode not in {"closed", "invite", "public"}:
        raise ValueError("INFERIA_HOSTED_SIGNUP_MODE must be closed, invite or public")
    return mode


def support_email() -> str | None:
    """Expose only a deliberately published contact address to customers."""
    address = os.getenv("INFERIA_HOSTED_SUPPORT_EMAIL")
    if not address:
        return None
    try:
        # Single mailbox suitable for a mailto link. No display names,
        # URI parameters, percent escapes or additional recipients.
        if not re.fullmatch(r"[a-zA-Z0-9._+-]{1,64}@[a-zA-Z0-9.-]+", address):
            raise ValueError
        return TypeAdapter(EmailStr).validate_python(address)
    except ValueError:
        raise ValueError(
            "Set INFERIA_HOSTED_SUPPORT_EMAIL to a single public email address"
        ) from None


def database_url() -> str:
    from api_gateway.config import settings

    return settings.database_url.replace("postgresql+asyncpg://", "postgresql://", 1)
