"""Inference analytics only. Authentication, rate limits and audit have separate policies."""

import os


def client_ip_logging_enabled() -> bool:
    return os.getenv("INFERIA_LOG_CLIENT_IPS") == "true"


def inference_client_ip(address: str | None) -> str | None:
    return address if client_ip_logging_enabled() else None
