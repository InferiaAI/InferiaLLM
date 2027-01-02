"""Process-local deployment authorization, shared by the gateway and inference."""

from cachetools import TTLCache


class ContextCache(TTLCache):
    # A lookup started before a revocation can finish afterwards. A generation
    # change prevents it from warming the cache or accepting new waiters.
    generation = 0

    def revoke(self, key_id: str) -> None:
        """Remove all aliases for one API key, without storing a second index."""
        self.generation += 1
        identity = f"apikey:{key_id}"
        # Run synchronously on the owning event loop. Only revocation scans
        # the bounded cache. A key may expire while the scan is in progress.
        for key in tuple(self):
            if self.get(key, {}).get("user_id_context") == identity:
                self.pop(key, None)
