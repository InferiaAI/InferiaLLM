"""Read-only operator views. Amounts are strings in microdollars, never floats."""

from __future__ import annotations

import csv
import io
import os
from datetime import date, datetime, timedelta, timezone
from typing import Literal
from urllib.parse import urlsplit
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response

from . import ledger
from .accounts import no_store, operator

router = APIRouter(
    prefix="/hosted/admin", dependencies=[Depends(operator), Depends(no_store)]
)


def public_origin() -> str | None:
    """Only operator-owned HTTPS origins may be offered as distribution links."""
    raw = os.getenv("INFERIA_HOSTED_PUBLIC_ORIGIN", "")
    if not raw:
        return None
    try:
        parsed = urlsplit(raw)
        if (
            parsed.scheme != "https"
            or not parsed.hostname
            or parsed.port == 0
            or parsed.netloc.endswith(":")
            or parsed.path not in {"", "/"}
            or not raw.isascii()
            or not raw.isprintable()
            or any(c in raw for c in " @%?#\\")
        ):
            raise ValueError
        return raw.rstrip("/")
    except ValueError:
        raise ValueError(
            "Set INFERIA_HOSTED_PUBLIC_ORIGIN to a bare HTTPS origin"
        ) from None


@router.get("/directory")
async def directory(
    kind: Literal["customer", "distributor"],
    limit: int = Query(20, ge=1, le=100),
    offset: int = Query(0, ge=0, le=2147483647),
    q: str = Query("", max_length=128),
):
    condition = "kind=$1 AND ($2::text='' OR strpos(lower(email), lower($2)) > 0)"
    args = kind, q.strip()
    db = ledger.pool()
    async with (
        db.acquire(timeout=3) as conn,
        conn.transaction(isolation="repeatable_read", readonly=True),
    ):
        rows = await conn.fetch(
            f"""
            SELECT account_id, email, active, kind, key_prefix, model_ids, pending_limit,
                (balance_micros-held_micros)::text AS available_micros,
                total_spent_micros::text, total_requests::text
            FROM inferia_hosted.accounts WHERE {condition}
            ORDER BY created_at DESC, account_id DESC LIMIT $3 OFFSET $4
        """,
            *args,
            limit,
            offset,
        )
        if len(rows) < limit and (rows or not offset):
            total = offset + len(rows)
        else:
            total = await conn.fetchval(
                f"SELECT count(*) FROM inferia_hosted.accounts WHERE {condition}", *args
            )
    return {"accounts": [dict(row) for row in rows], "total": total}


_SUMS = """
    sum(requests)::bigint AS requests,
    sum(requests-pending-released)::bigint AS settled,
    sum(pending)::bigint AS pending,
    sum(released)::bigint AS refunded,
    sum(amount_micros)::text AS amount_micros,
    sum(input_tokens)::bigint AS prompt_tokens,
    sum(output_tokens)::bigint AS completion_tokens
"""


@router.get("/report")
async def report(request: Request, days: int = Query(7, ge=1, le=30)):
    today = datetime.now(timezone.utc).date()
    rows = await ledger.pool().fetch(
        f"""
        SELECT CASE WHEN partner='' THEN 'customer' ELSE 'distributor' END AS kind, {_SUMS}
        FROM inferia_hosted.daily_usage WHERE day BETWEEN $1 AND $2 GROUP BY 1
    """,
        today - timedelta(days=days - 1),
        today,
    )
    by_kind = {row["kind"]: dict(row) for row in rows}
    channels = [
        by_kind.get(
            kind,
            dict(
                kind=kind,
                requests=0,
                settled=0,
                pending=0,
                refunded=0,
                amount_micros="0",
                prompt_tokens=0,
                completion_tokens=0,
            ),
        )
        for kind in ("customer", "distributor")
    ]
    return {
        "days": days,
        "public_origin": request.app.state.hosted_public_origin,
        "models": [
            {"id": offer.id, "public": offer.public, "distributor": offer.distributor}
            for offer in request.app.state.hosted_models.values()
        ],
        "channels": channels,
    }


@router.get("/distributors/{account_id}/statement")
async def statement(
    account_id: UUID, month: str = Query(pattern=r"^20[0-9]{2}-(0[1-9]|1[0-2])$")
):
    start = date.fromisoformat(f"{month}-01")
    end = (start.replace(day=28) + timedelta(days=4)).replace(day=1)
    db = ledger.pool()
    if not await db.fetchval(
        "SELECT true FROM inferia_hosted.accounts WHERE account_id=$1 AND kind='distributor'",
        account_id,
    ):
        raise HTTPException(404, "Unknown distributor")
    rows = await db.fetch(
        f"""
        SELECT model, {_SUMS} FROM inferia_hosted.daily_usage
        WHERE partner <> '' AND partner=$1 AND day >= $2 AND day < $3
        GROUP BY model ORDER BY model
    """,
        str(account_id),
        start,
        end,
    )
    data = io.StringIO(newline="")
    writer = csv.writer(data)
    writer.writerow(
        [
            "month_utc",
            "distributor_id",
            "model",
            "requests",
            "settled",
            "pending",
            "released",
            "charge_usd_micros",
            "input_tokens",
            "output_tokens",
        ]
    )
    for row in rows:
        model = row["model"]
        if not model[:1].isascii() or not model[:1].isalnum():
            model = "'" + model
        writer.writerow([month, str(account_id), model, *list(row)[1:]])
    return Response(
        data.getvalue(),
        media_type="text/csv",
        headers={
            "Cache-Control": "no-store",
            "Content-Disposition": f'attachment; filename="usage-{account_id}-{month}.csv"',
        },
    )
