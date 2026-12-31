"""Read hosted service settings only when this extension is explicitly enabled."""

import os


def enabled() -> bool:
    return os.getenv("INFERIA_HOSTED_ENABLED", "").strip().lower() == "true"


def initial_signup_mode() -> str:
    mode = os.getenv("INFERIA_HOSTED_SIGNUP_MODE", "").strip().lower() or "closed"
    if mode not in {"closed", "invite", "public"}:
        raise ValueError("INFERIA_HOSTED_SIGNUP_MODE must be closed, invite or public")
    return mode


def database_url() -> str:
    from api_gateway.config import settings

    return settings.database_url.replace("postgresql+asyncpg://", "postgresql://", 1)
