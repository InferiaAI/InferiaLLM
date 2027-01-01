"""ModelCacheRepo — asyncpg-backed repository for the model_cache table."""
from __future__ import annotations

import json
from uuid import UUID


def manifest_files(row: dict) -> dict:
    """Read a cached file manifest with either asyncpg JSON codec."""
    files = row.get("file_meta")
    if isinstance(files, str):
        try:
            files = json.loads(files)
        except json.JSONDecodeError:
            return {}
    return files if isinstance(files, dict) else {}


class ModelCacheRepo:
    """Repository for `model_cache` rows.

    Parameters
    ----------
    db:
        An asyncpg connection pool.  ``pool.acquire()`` must be usable as an
        async context manager that yields a connection.
    """

    def __init__(self, db):
        self.db = db  # asyncpg pool — supports `async with self.db.acquire() as conn`

    # ------------------------------------------------------------------
    # Write helpers
    # ------------------------------------------------------------------

    async def upsert(self, *, source: str, model_id: str, revision: str = "main", engine_hint: str | None = None) -> dict:
        """Insert or (on conflict) touch ``updated_at``; return the row.

        Note: ``ON CONFLICT DO UPDATE SET updated_at=now()`` does NOT refresh
        ``engine_hint`` — the first caller to register a ``(source, model_id,
        revision)`` triplet owns ``engine_hint`` until the row is deleted.
        """
        async with self.db.acquire() as conn:
            row = await conn.fetchrow(
                """
                INSERT INTO model_cache (source, model_id, revision, engine_hint)
                VALUES ($1, $2, $3, $4)
                ON CONFLICT (source, model_id, revision)
                DO UPDATE SET updated_at = now()
                RETURNING *
                """,
                source, model_id, revision, engine_hint,
            )
            if row is None:
                raise RuntimeError("model_cache upsert returned no row")
            return dict(row)

    async def set_progress(
        self,
        cache_id,
        *,
        bytes_total: int | None = None,
        bytes_done: int | None = None,
        status: str | None = None,
    ) -> None:
        """Partially update progress fields; ``None`` values are left unchanged."""
        async with self.db.acquire() as conn:
            await conn.execute(
                """
                UPDATE model_cache SET
                  bytes_total = COALESCE($2, bytes_total),
                  bytes_done  = COALESCE($3, bytes_done),
                  status      = COALESCE($4, status),
                  -- A row that reached 'cached' has no error. Leaving the old
                  -- text behind reports a failure on a model that is now fine.
                  error       = CASE WHEN COALESCE($4, status) = 'cached'
                                     THEN NULL ELSE error END,
                  updated_at  = now()
                WHERE id = $1
                """,
                UUID(str(cache_id)), bytes_total, bytes_done, status,
            )

    async def set_status(self, cache_id, status: str, error: str | None = None) -> None:
        """Set ``status`` (and optional ``error``) on a cache row."""
        async with self.db.acquire() as conn:
            await conn.execute(
                "UPDATE model_cache SET status=$2, error=$3, updated_at=now() WHERE id=$1",
                UUID(str(cache_id)), status, error,
            )

    async def reconcile_orphaned_downloads(self, *, message: str) -> int:
        """Mark every still-``downloading`` row as ``error``; return the count.

        Called once on control-plane startup. In-flight download tasks live
        only in the :class:`DownloadManager`'s in-memory ``_tasks`` dict, so a
        crash/restart loses them while the DB row stays ``downloading`` forever
        — never finishing, never eviction-eligible (``lru_candidates`` only
        considers ``cached``). Resetting them to ``error`` surfaces the failure
        in the UI and lets the user re-add (which starts a fresh download).
        """
        async with self.db.acquire() as conn:
            res = await conn.execute(
                "UPDATE model_cache SET status='error', error=$1, updated_at=now() "
                "WHERE status='downloading'",
                message,
            )
        # asyncpg returns e.g. "UPDATE 3" — parse the trailing count.
        try:
            return int(res.rsplit(" ", 1)[-1])
        except (ValueError, AttributeError):
            return 0

    async def touch(self, cache_id) -> None:
        """Refresh ``last_used_at`` to now (record access)."""
        async with self.db.acquire() as conn:
            await conn.execute(
                "UPDATE model_cache SET last_used_at=now() WHERE id=$1",
                UUID(str(cache_id)),
            )

    async def touch_by_key(self, *, source: str, model_id: str, revision: str = "main") -> None:
        """Refresh ``last_used_at`` by natural key."""
        async with self.db.acquire() as conn:
            await conn.execute(
                "UPDATE model_cache SET last_used_at=now() WHERE source=$1 AND model_id=$2 AND revision=$3",
                source, model_id, revision,
            )

    async def delete(self, cache_id) -> None:
        """Hard-delete a cache row."""
        async with self.db.acquire() as conn:
            await conn.execute(
                "DELETE FROM model_cache WHERE id=$1",
                UUID(str(cache_id)),
            )

    # ------------------------------------------------------------------
    # Read helpers
    # ------------------------------------------------------------------

    async def get(self, cache_id) -> dict | None:
        """Fetch a single row by primary key; returns ``None`` if not found."""
        async with self.db.acquire() as conn:
            row = await conn.fetchrow(
                "SELECT * FROM model_cache WHERE id=$1",
                UUID(str(cache_id)),
            )
            return dict(row) if row else None

    async def get_by_key(self, *, source: str, model_id: str, revision: str = "main") -> dict | None:
        """Fetch a single row by the natural unique key."""
        async with self.db.acquire() as conn:
            row = await conn.fetchrow(
                "SELECT * FROM model_cache WHERE source=$1 AND model_id=$2 AND revision=$3",
                source, model_id, revision,
            )
            return dict(row) if row else None

    async def is_mirrored(self, *, source: str, model_id: str) -> bool:
        """Whether any revision of the model is cached or being fetched."""
        async with self.db.acquire() as conn:
            row = await conn.fetchrow(
                "SELECT 1 FROM model_cache WHERE source=$1 AND model_id=$2 "
                "AND status IN ('cached', 'downloading', 'pending') LIMIT 1",
                source, model_id,
            )
            return row is not None

    async def set_metadata(
        self, cache_id, *, commit_sha: str | None, file_meta: dict,
        pinned: bool | None = None,
    ) -> None:
        """Record what the mirror needs to answer HF metadata offline."""
        sets = ['commit_sha=$2', 'file_meta=$3::jsonb']
        args = [UUID(str(cache_id)), commit_sha, json.dumps(file_meta)]
        if pinned is not None:
            sets.append(f'pinned=${len(args) + 1}')
            args.append(pinned)
        async with self.db.acquire() as conn:
            await conn.execute(
                f"UPDATE model_cache SET {', '.join(sets)}, updated_at=now() "
                "WHERE id=$1",
                *args,
            )

    async def get_by_commit(
        self, *, source: str, model_id: str, commit_sha: str,
    ) -> dict | None:
        """Fetch a row by commit. snapshot_download asks for files by
        commit, not by the revision the row was cached under.
        """
        async with self.db.acquire() as conn:
            row = await conn.fetchrow(
                "SELECT * FROM model_cache "
                "WHERE source=$1 AND model_id=$2 AND commit_sha=$3",
                source, model_id, commit_sha,
            )
            return dict(row) if row else None

    async def list_all(self) -> list[dict]:
        """Return all rows, newest first."""
        async with self.db.acquire() as conn:
            return [dict(r) for r in await conn.fetch(
                "SELECT * FROM model_cache ORDER BY created_at DESC",
            )]

    async def lru_candidates(self, *, exclude_model_ids: set[str]) -> list[dict]:
        """Return cached rows ordered by ``last_used_at`` ASC (oldest first).

        Only rows with ``status='cached'`` are considered eviction candidates.
        Pinned rows are never candidates: an imported model cannot be
        downloaded again on an install with no egress.
        Rows whose ``model_id`` is in *exclude_model_ids* are filtered out
        (i.e. models currently in use by a deployment).  When *exclude_model_ids*
        is empty, all cached rows are returned (``<> ALL('{}')`` is TRUE for
        every row).
        """
        async with self.db.acquire() as conn:
            rows = await conn.fetch(
                """
                SELECT * FROM model_cache
                WHERE status = 'cached'
                  AND NOT pinned
                  AND model_id <> ALL($1::text[])
                ORDER BY last_used_at ASC
                """,
                list(exclude_model_ids),
            )
            return [dict(r) for r in rows]
