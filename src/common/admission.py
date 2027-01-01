"""Local gateway contract. No upstream status or response body implies safe replay."""

from fastapi import HTTPException

CACHE_SCOPE = "X-Inferia-Cache-Scope"
CHECK_ADMISSION = "X-Inferia-Check-Admission"
NOT_DISPATCHED = "X-Inferia-Not-Dispatched"
# Shared limits are terminal for this request. Retrying them would amplify load.
FAILOVER_STATUS = {"capacity": 429, "no-replica": 503, "circuit-open": 503, "connect": 502}
REJECTION_STATUS = {**FAILOVER_STATUS, "gateway-busy": 429, "pool-timeout": 503}


class NotDispatched(HTTPException):
    """Only raise before a request could have reached the inference engine."""

    def __init__(self, reason: str, detail: str, retry_after: int = 1):
        self.reason = reason
        super().__init__(
            REJECTION_STATUS[reason], detail,
            headers={NOT_DISPATCHED: reason, "Retry-After": str(retry_after)},
        )
