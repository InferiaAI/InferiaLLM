"""Share concurrent work without sharing a caller's cancellation or retaining results."""

import asyncio
from typing import Any, Callable, Coroutine, TypeVar

T = TypeVar("T")


class SingleFlight:
    """One instance per event loop, with optional bounded admission."""

    def __init__(self, limit: int | None = None):
        self._pending: dict[tuple, asyncio.Task] = {}
        self._limit = limit

    async def run(self, key: tuple, work: Callable[[], Coroutine[Any, Any, T]]) -> T:
        # No suspension until the task and its cleanup are registered.
        task = self._pending.get(key)
        if task is None:
            if self._limit is not None and len(self._pending) >= self._limit:
                raise asyncio.QueueFull

            def finished(done: asyncio.Task):
                self._pending.pop(key, None)
                if not done.cancelled():
                    done.exception()  # Observe errors even if all callers left.

            task = asyncio.create_task(work())
            self._pending[key] = task
            task.add_done_callback(finished)
        return await asyncio.shield(task)
