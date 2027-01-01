"""Customer sessions and operator-only credit and distributor management."""
from __future__ import annotations

import asyncio
import secrets
from typing import Annotated, Literal
from uuid import UUID, uuid4

import bcrypt
from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel, ConfigDict, EmailStr, Field, SecretStr, ValidationError

from api_gateway.management.dependencies import get_current_user_context
from api_gateway.rbac.authorization import authz_service
from common.rate_limit import RateLimiter

from . import ledger
from .offer import ModelId


def no_store(response: Response):
    response.headers["Cache-Control"] = "no-store"


def operator(request: Request) -> str:
    user = get_current_user_context(request)
    authz_service.require_superadmin(user)
    return str(user.user_id)


router = APIRouter(prefix="/hosted", dependencies=[Depends(no_store)])
admin = APIRouter(prefix="/admin", dependencies=[Depends(operator)])
_auth_limit = RateLimiter(max_requests=10, window_seconds=60, block_duration_seconds=60)
_email_limit = RateLimiter(max_requests=10, window_seconds=60, block_duration_seconds=60)

# Never SELECT * here. Password and credential digests stay in PostgreSQL.
_DETAILS = """account_id, email, kind, key_prefix, balance_micros, held_micros,
              balance_micros-held_micros AS available_micros, total_spent_micros, total_requests"""
_SESSION = "session_digest=$1 AND session_expires_at > now() AND active"


class Payload(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)


class Identity(Payload):
    email: EmailStr


ModelSelection = Annotated[list[ModelId], Field(min_length=1, max_length=256)]


class Distributor(Identity):
    model_ids: ModelSelection | None = None


class DistributorAccess(Payload):
    # Require an explicit null to restore access to all distributor offers.
    model_ids: ModelSelection | None


class PendingLimit(Payload):
    pending_limit: Annotated[int, Field(strict=True, ge=1, le=100_000)] | None


class Credentials(Identity):
    password: SecretStr

    def password_bytes(self) -> bytes:
        password = self.password.get_secret_value().encode()
        if not 12 <= len(password) <= 72:
            raise HTTPException(422, "Password must be 12–72 UTF-8 bytes")
        return password


class Signup(Credentials):
    invitation_token: SecretStr | None = None


class SignupPolicy(Payload):
    mode: Literal["closed", "invite", "public"]


class InvitationImport(Payload):
    emails: list[EmailStr] = Field(min_length=1, max_length=250)


class Grant(Payload):
    account_id: UUID
    amount_micros: int = Field(gt=0, le=10**12, strict=True)
    reference: str = Field(pattern=r"^[a-zA-Z0-9_.:/-]{1,128}$")


class Settlement(Payload):
    request_id: UUID
    charge_micros: int = Field(ge=0, strict=True)
    input_tokens: int = Field(ge=0, strict=True)
    output_tokens: int = Field(ge=0, strict=True)
    reason: str = Field(min_length=1, max_length=256)


async def _parse(request: Request, model):
    if request.headers.get("content-type", "").partition(";")[0].strip().lower() != "application/json":
        raise HTTPException(415, "Expected JSON")
    # Enforce the same limit on chunked and fixed-length public requests.
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > 4096:
            raise HTTPException(413, "Credentials too large")
        body.extend(chunk)
    try:
        credentials = model.model_validate_json(body)
    except ValidationError:
        raise HTTPException(422, "Provide a valid email and password") from None
    ip = request.client.host if request.client else "unknown"
    for limiter, subject in ((_auth_limit, ip), (_email_limit, credentials.email.lower())):
        ok, retry = limiter.is_allowed("hosted", ledger.digest(subject).hex())
        if not ok:
            raise HTTPException(429, "Too many attempts", headers={"Retry-After": str(retry)})
    return credentials


async def _credentials(request: Request) -> Credentials:
    return await _parse(request, Credentials)


async def _signup(request: Request) -> Signup:
    return await _parse(request, Signup)


def _session(request: Request) -> bytes:
    auth = request.headers.get("authorization", "").split()
    if len(auth) != 2 or auth[0].lower() != "bearer":
        raise HTTPException(401, "Sign in required")
    return ledger.digest(auth[1])


def _require_session(row):
    if row is None:
        raise HTTPException(401, "Session expired or invalid")
    return dict(row)


def _new_key() -> str:
    return "ihk_" + secrets.token_urlsafe(32)


async def _create(conn, email: str, password_hash: bytes | None, *, model_ids=None):
    key = _new_key()
    session = secrets.token_urlsafe(32) if password_hash else None
    account = await conn.fetchrow(
        f"""INSERT INTO inferia_hosted.accounts
           (account_id, email, kind, password_hash, key_digest, key_prefix,
            session_digest, session_expires_at, model_ids)
           VALUES ($1,$2,$3,$4,$5,$6,$7, CASE WHEN $7::bytea IS NOT NULL
              THEN now() + interval '12 hours' END, $8)
           ON CONFLICT (email) DO NOTHING RETURNING {_DETAILS}""",
        uuid4(), email, "customer" if password_hash else "distributor",
        password_hash, ledger.digest(key), key[:12], ledger.digest(session) if session else None, model_ids,
    )
    if not account:
        raise HTTPException(409, "Account already registered")
    result = {**dict(account), "api_key": key}
    if session:
        result["session_token"] = session
    return result


async def _check_signup(db, email: str, digest: bytes | None, *, redeem: bool):
    mode = await ledger.signup_mode(db, lock=redeem)
    if mode == "closed":
        raise HTTPException(403, "New registrations are closed")
    if mode == "invite":
        match = """FROM inferia_hosted.invitations WHERE email=$1
                   AND token_digest=$2 AND expires_at > clock_timestamp()"""
        query = "DELETE " + match + " RETURNING true" if redeem else "SELECT true " + match
        if not digest or not await db.fetchval(query, email, digest):
            raise HTTPException(403, "A valid invitation for this email address is required")


@router.post("/signup", status_code=201)
async def signup(request: Request, body: Signup = Depends(_signup)):
    password = body.password_bytes()
    email = body.email.lower()
    digest = ledger.digest(body.invitation_token.get_secret_value()) if body.invitation_token else None
    # Reject ineligible requests before bcrypt. No connection is held during hashing.
    await _check_signup(ledger.pool(), email, digest, redeem=False)
    async with request.app.state.hosted_hash_slots:
        hashed = await asyncio.to_thread(bcrypt.hashpw, password, bcrypt.gensalt(rounds=12))
    # Lock the current policy and consume the invitation in the account transaction.
    async with ledger.pool().acquire() as conn, conn.transaction():
        await _check_signup(conn, email, digest, redeem=True)
        return await _create(conn, email, hashed)


@router.post("/login")
async def login(request: Request, body: Credentials = Depends(_credentials)):
    password = body.password_bytes()
    email = body.email.lower()
    hashed = await ledger.pool().fetchval(
        """SELECT password_hash FROM inferia_hosted.accounts
           WHERE email=$1 AND active AND kind='customer'""", email,
    )
    async with request.app.state.hosted_hash_slots:
        if not hashed:
            # Spend the same hashing cost for missing or disabled accounts.
            await asyncio.to_thread(bcrypt.hashpw, password, bcrypt.gensalt(rounds=12))
            raise HTTPException(401, "Invalid credentials")
        if not await asyncio.to_thread(bcrypt.checkpw, password, hashed):
            raise HTTPException(401, "Invalid credentials")
    session = secrets.token_urlsafe(32)
    account = await ledger.pool().fetchrow(
        f"""UPDATE inferia_hosted.accounts SET session_digest=$2,
              session_expires_at=now()+interval '12 hours'
           WHERE email=$1 AND active AND password_hash=$3 RETURNING {_DETAILS}""",
        email, ledger.digest(session), hashed,
    )
    return {**_require_session(account), "session_token": session}


@router.post("/logout", status_code=204)
async def logout(request: Request):
    await ledger.pool().execute(
        """UPDATE inferia_hosted.accounts SET session_digest=NULL,
           session_expires_at=NULL WHERE session_digest=$1""", _session(request),
    )


@router.get("/account")
async def account(request: Request):
    session = _session(request)
    async with (
        ledger.pool().acquire(timeout=3) as conn,
        conn.transaction(isolation="repeatable_read", readonly=True),
    ):
        row = await conn.fetchrow(
            f"SELECT {_DETAILS} FROM inferia_hosted.accounts WHERE {_SESSION}", session,
        )
        result = _require_session(row)
        result["recent_requests"] = [dict(item) for item in await conn.fetch(
            """SELECT request_id, model, reserved_micros, charge_micros, input_tokens,
                      output_tokens, created_at, settled_at
               FROM inferia_hosted.requests WHERE account_id=$1
               ORDER BY created_at DESC, request_id DESC LIMIT 10""",
            result["account_id"],
        )]
        result["credit_grants"] = [dict(item) for item in await conn.fetch(
            """SELECT created_at, amount_micros
               FROM inferia_hosted.grants WHERE account_id=$1
               ORDER BY created_at DESC, amount_micros DESC LIMIT 10""",
            result["account_id"],
        )]
    return result


@router.post("/keys/rotate")
async def rotate(request: Request):
    key = _new_key()
    row = await ledger.pool().fetchrow(
        f"""UPDATE inferia_hosted.accounts SET key_digest=$2, key_prefix=$3
           WHERE {_SESSION} RETURNING key_prefix""",
        _session(request), ledger.digest(key), key[:12],
    )
    return {**_require_session(row), "api_key": key}


async def _policy(db):
    row = await db.fetchrow(
        """SELECT mode, (SELECT count(*) FROM inferia_hosted.invitations
                          WHERE expires_at > now()) AS pending_invitations
           FROM inferia_hosted.signup_settings WHERE singleton"""
    )
    if not row:
        raise HTTPException(503, "Signup settings unavailable")
    return dict(row)


@admin.get("/signup")
async def signup_policy():
    return await _policy(ledger.pool())


@admin.put("/signup")
async def update_signup(body: SignupPolicy, operator_id: str = Depends(operator)):
    async with ledger.pool().acquire() as conn, conn.transaction():
        await conn.execute(
            """UPDATE inferia_hosted.signup_settings
               SET mode=$1, updated_by=$2, updated_at=now() WHERE singleton""",
            body.mode, operator_id,
        )
        # Public registration removes the guarantee of exclusive email access.
        if body.mode == "public":
            await conn.execute("DELETE FROM inferia_hosted.invitations")
        return await _policy(conn)


@admin.post("/invitations", status_code=201)
async def invite(body: InvitationImport, operator_id: str = Depends(operator)):
    emails = list(dict.fromkeys(email.lower() for email in body.emails))
    tokens = {email: secrets.token_urlsafe(32) for email in emails}
    async with ledger.pool().acquire() as conn, conn.transaction():
        # Serialize imports with concurrent reissues and new account creation.
        mode = await conn.fetchval(
            "SELECT mode FROM inferia_hosted.signup_settings WHERE singleton FOR UPDATE"
        )
        if mode not in {"closed", "invite"}:
            raise HTTPException(409, "Set signup to closed or invite before importing addresses")
        await conn.execute("DELETE FROM inferia_hosted.invitations WHERE expires_at <= now()")
        rows = await conn.fetch(
            """INSERT INTO inferia_hosted.invitations (email, token_digest, created_by, expires_at)
               SELECT i.email, i.digest, $3, now() + interval '7 days'
               FROM unnest($1::text[], $2::bytea[]) AS i(email, digest)
               WHERE NOT EXISTS (SELECT 1 FROM inferia_hosted.accounts a WHERE a.email=i.email)
               ON CONFLICT (email) DO UPDATE SET token_digest=excluded.token_digest,
                   created_by=excluded.created_by, created_at=now(), expires_at=excluded.expires_at
               RETURNING email, expires_at""",
            emails, [ledger.digest(tokens[email]) for email in emails], operator_id,
        )
    issued = {row["email"]: row["expires_at"] for row in rows}
    return {
        "invitations": [
            {"email": email, "token": tokens[email], "expires_at": issued[email]}
            for email in emails if email in issued
        ],
        "skipped": [email for email in emails if email not in issued],
    }


def _validate_selection(request: Request, model_ids: list[str] | None):
    if model_ids is None:
        return
    models = request.app.state.hosted_models
    if len(set(model_ids)) != len(model_ids) or any(
        name not in models or not models[name].distributor for name in model_ids
    ):
        raise HTTPException(422, "Select distinct models available to distributors")


async def _record_access(conn, account_id, operator_id, model_ids):
    await conn.execute(
        """INSERT INTO inferia_hosted.distributor_access (account_id, operator_id, model_ids)
           VALUES ($1, $2, $3)""", account_id, operator_id, model_ids,
    )


@admin.post("/distributors", status_code=201)
async def distributor(request: Request, body: Distributor, operator_id: str = Depends(operator)):
    if "model_ids" in body.model_fields_set and body.model_ids is None:
        raise HTTPException(422, "Select models or omit model_ids for all distributor offers")
    _validate_selection(request, body.model_ids)
    email = body.email.lower()
    async with ledger.pool().acquire() as conn, conn.transaction():
        await ledger.signup_mode(conn, lock=True)
        await conn.execute("DELETE FROM inferia_hosted.invitations WHERE email=$1", email)
        account = await _create(conn, email, None, model_ids=body.model_ids)
        await _record_access(conn, account["account_id"], operator_id, body.model_ids)
        return {**account, "model_ids": body.model_ids}


@admin.put("/distributors/{account_id}/models")
async def update_distributor_models(
    account_id: UUID, request: Request, body: DistributorAccess, operator_id: str = Depends(operator),
):
    _validate_selection(request, body.model_ids)
    async with ledger.pool().acquire() as conn, conn.transaction():
        row = await conn.fetchrow(
            """UPDATE inferia_hosted.accounts SET model_ids=$2
               WHERE account_id=$1 AND kind='distributor' AND active
               RETURNING account_id, model_ids""", account_id, body.model_ids,
        )
        if not row:
            raise HTTPException(404, "Unknown distributor")
        await _record_access(conn, account_id, operator_id, body.model_ids)
        return dict(row)


@admin.post("/distributors/{account_id}/keys/rotate")
async def rotate_distributor(account_id: UUID):
    key = _new_key()
    row = await ledger.pool().fetchrow(
        """UPDATE inferia_hosted.accounts SET key_digest=$2, key_prefix=$3
           WHERE account_id=$1 AND kind='distributor' AND active RETURNING key_prefix, model_ids""",
        account_id, ledger.digest(key), key[:12],
    )
    if not row:
        raise HTTPException(404, "Unknown distributor")
    return {**dict(row), "api_key": key}


@admin.post("/credits")
async def credits(body: Grant, operator_id: str = Depends(operator)):
    granted = await ledger.grant(body.account_id, body.amount_micros, body.reference, operator_id)
    return {"credited": granted, "reference": body.reference}


@admin.get("/accounts/{account_id}")
async def lookup(account_id: UUID):
    row = await ledger.pool().fetchrow(
        f"SELECT {_DETAILS}, active, model_ids, pending_limit FROM inferia_hosted.accounts WHERE account_id=$1",
        account_id,
    )
    if not row:
        raise HTTPException(404, "Account not found")
    return dict(row)


@admin.put("/accounts/{account_id}/limit")
async def update_pending_limit(
    account_id: UUID, body: PendingLimit, operator_id: str = Depends(operator),
):
    row = await ledger.pool().fetchrow(
        """WITH changed AS (
              UPDATE inferia_hosted.accounts SET pending_limit=$2
              WHERE account_id=$1 AND active RETURNING account_id, pending_limit
           )
           INSERT INTO inferia_hosted.pending_limit_changes (account_id, pending_limit, operator_id)
           SELECT account_id, pending_limit, $3 FROM changed
           RETURNING account_id, pending_limit""",
        account_id, body.pending_limit, operator_id,
    )
    if not row:
        raise HTTPException(404, "Unknown or inactive account")
    return dict(row)


@admin.post("/accounts/{account_id}/suspend")
async def suspend(account_id: UUID):
    row = await ledger.pool().fetchrow(
        """UPDATE inferia_hosted.accounts SET active=false, session_digest=NULL,
           session_expires_at=NULL WHERE account_id=$1 RETURNING account_id""", account_id,
    )
    if not row:
        raise HTTPException(404, "Account not found")
    return {"account_id": account_id, "active": False}


@admin.get("/pending")
async def pending(limit: int = Query(default=50, ge=1, le=500)):
    return [dict(row) for row in await ledger.pool().fetch(
        """SELECT request_id, account_id, model, reserved_micros, created_at
           FROM inferia_hosted.requests WHERE settled_at IS NULL ORDER BY created_at LIMIT $1""",
        limit,
    )]


@admin.post("/settle", status_code=204)
async def reconcile(body: Settlement, operator_id: str = Depends(operator)):
    if not body.reason.strip():
        raise HTTPException(422, "A reason is required")
    await ledger.settle(
        body.request_id, body.charge_micros, body.input_tokens, body.output_tokens,
        operator_id=operator_id, reason=body.reason,
    )


router.include_router(admin)
