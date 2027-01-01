"""Atomic prepaid accounting. One micro is one millionth of a US dollar."""
from __future__ import annotations

import hashlib
from contextlib import asynccontextmanager
from importlib.resources import files
from uuid import UUID

import asyncpg
from fastapi import HTTPException

from . import config

_pool: asyncpg.Pool | None = None


async def migrate(dsn: str) -> None:
    migrations = files(__package__).joinpath("migrations")
    # The first reporting migration aggregates all historical requests.
    # Allow a larger window only on this dedicated migration connection.
    conn = await asyncpg.connect(dsn, timeout=10, command_timeout=1800)
    try:
        async with conn.transaction():
            await conn.execute("SELECT pg_advisory_xact_lock(88559238)")
            for name in (
                "001_accounts.sql",
                "002_signup.sql",
                "003_reporting.sql",
                "004_credit_history.sql",
                "005_video_jobs.sql",
            ):
                await conn.execute(migrations.joinpath(name).read_text(encoding="utf-8"))
            await conn.execute(
                """INSERT INTO inferia_hosted.signup_settings(mode) VALUES ($1)
                   ON CONFLICT (singleton) DO NOTHING""",
                config.initial_signup_mode(),
            )
    finally:
        await conn.close()


async def start(dsn: str) -> None:
    global _pool
    db = await asyncpg.create_pool(dsn, min_size=1, max_size=8, timeout=10, command_timeout=10)
    try:
        # A missing migration must stop paid traffic before the first request.
        await db.execute(
            """SELECT a.held_micros, g.reference, r.settled_at, i.token_digest, d.amount_micros
               FROM inferia_hosted.accounts a, inferia_hosted.grants g,
                    inferia_hosted.requests r, inferia_hosted.invitations i,
                    inferia_hosted.daily_usage d LIMIT 0"""
        )
        await db.execute(
            """SELECT request_id, account_id, channel, fingerprint, status, size, seconds,
                      handle, result_digest, expires_at, poll_after, lease
               FROM inferia_hosted.video_jobs LIMIT 0"""
        )
        await signup_mode(db)
    except BaseException:
        await db.close()
        raise
    _pool = db


async def close() -> None:
    global _pool
    if _pool is not None:
        db, _pool = _pool, None
        await db.close()


def pool() -> asyncpg.Pool:
    if _pool is None:
        raise HTTPException(503, "Hosted database unavailable")
    return _pool


async def signup_mode(db, *, lock: bool = False) -> str:
    mode = await db.fetchval(
        "SELECT mode FROM inferia_hosted.signup_settings WHERE singleton"
        + (" FOR SHARE" if lock else "")
    )
    if mode not in {"closed", "invite", "public"}:
        raise HTTPException(503, "Signup settings unavailable")
    return mode


def digest(token: str) -> bytes:
    # For random API/session secrets and limiter IDs. Passwords use bcrypt.
    return hashlib.sha256(token.encode()).digest()


async def authorize(key: str) -> tuple[UUID, str]:
    row = await pool().fetchrow(
        "SELECT account_id, kind FROM inferia_hosted.accounts WHERE key_digest=$1 AND active",
        digest(key),
    )
    if row is None:
        raise HTTPException(401, "Invalid hosted API key")
    return row["account_id"], row["kind"]


def _check_count(value: int) -> None:
    if type(value) is not int or not 0 <= value < 2**63:
        raise HTTPException(422, "Expected a nonnegative integer in range")


async def grant(account_id: UUID, amount_micros: int, reference: str, operator_id: str) -> bool:
    """Return False on an identical replay. Reject reuse for different terms."""
    _check_count(amount_micros)
    if not amount_micros or not reference.strip() or not operator_id:
        raise HTTPException(422, "Amount, grant reference and operator are required")
    async with pool().acquire() as conn, conn.transaction():
        try:
            created = await conn.fetchval(
                """INSERT INTO inferia_hosted.grants (reference, account_id, amount_micros, operator_id)
                   VALUES ($1,$2,$3,$4) ON CONFLICT DO NOTHING RETURNING true""",
                reference, account_id, amount_micros, operator_id,
            )
        except asyncpg.ForeignKeyViolationError:
            raise HTTPException(404, "Unknown account") from None
        if not created:
            same = await conn.fetchval(
                """SELECT account_id=$2 AND amount_micros=$3
                   FROM inferia_hosted.grants WHERE reference=$1""",
                reference, account_id, amount_micros,
            )
            if not same:
                raise HTTPException(409, "Grant reference already used for different terms")
            return False
        await conn.execute(
            """UPDATE inferia_hosted.accounts SET balance_micros=balance_micros+$2
               WHERE account_id=$1""", account_id, amount_micros,
        )
        return True


@asynccontextmanager
async def _transaction(connection):
    """A job transition and its ledger entry must commit together."""
    if connection is not None:
        if not connection.is_in_transaction():
            raise RuntimeError("Expected an open ledger transaction")
        yield connection
    else:
        async with pool().acquire() as conn, conn.transaction():
            yield conn


async def reserve(
    account_id: UUID, request_id: UUID, model: str, amount_micros: int, *, connection=None,
) -> None:
    """Reserve before dispatch. A request ID is single-use, including after refunds."""
    _check_count(amount_micros)
    async with _transaction(connection) as conn:
        created = await conn.fetchval(
            """INSERT INTO inferia_hosted.requests (request_id, account_id, model, reserved_micros)
               VALUES ($1,$2,$3,$4) ON CONFLICT DO NOTHING RETURNING true""",
            request_id, account_id, model, amount_micros,
        )
        if not created:
            raise HTTPException(409, "Duplicate request")
        # The conditional UPDATE serializes concurrent spending on the account.
        held = await conn.fetchval(
            """UPDATE inferia_hosted.accounts SET held_micros=held_micros+$2
               WHERE account_id=$1 AND active AND balance_micros-held_micros >= $2
               RETURNING true""", account_id, amount_micros,
        )
        if not held:
            raise HTTPException(402, "Insufficient available credit")


async def settle(
    request_id: UUID, charge_micros: int, input_tokens: int, output_tokens: int,
    *, operator_id: str | None = None, reason: str | None = None, connection=None,
) -> None:
    """Finalize only once. A zero charge releases the entire reservation."""
    actual = (charge_micros, input_tokens, output_tokens)
    for value in actual:
        _check_count(value)
    async with _transaction(connection) as conn:
        row = await conn.fetchrow(
            """SELECT account_id, reserved_micros, charge_micros, input_tokens, output_tokens
               FROM inferia_hosted.requests WHERE request_id=$1 FOR UPDATE""", request_id,
        )
        if row is None:
            raise HTTPException(404, "Reservation not found")
        if row["charge_micros"] is not None:
            if tuple(row[2:]) != actual:
                raise HTTPException(409, "Request already settled with different usage")
            return
        if connection is None and operator_id and await conn.fetchval(
            "SELECT true FROM inferia_hosted.video_jobs WHERE request_id=$1", request_id,
        ):
            raise HTTPException(409, "Video jobs settle automatically on retrieval or expiry")
        if charge_micros > row["reserved_micros"]:
            raise HTTPException(409, "Charge exceeds reservation")
        await conn.execute(
            """UPDATE inferia_hosted.accounts
               SET held_micros=held_micros-$2, balance_micros=balance_micros-$3,
                   total_spent_micros=total_spent_micros+$3, total_requests=total_requests+1
               WHERE account_id=$1""", row["account_id"], row["reserved_micros"], charge_micros,
        )
        await conn.execute(
            """UPDATE inferia_hosted.requests SET charge_micros=$2, input_tokens=$3,
                   output_tokens=$4, settled_at=now(), settled_by=$5, settlement_reason=$6
               WHERE request_id=$1""",
            request_id, *actual, operator_id, reason,
        )
