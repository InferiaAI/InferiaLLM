#!/usr/bin/env python3
"""Pure logic for InferiaLLM's ``setup.sh``: secret generation, input validation,
URL derivation, and complete ``.env`` rendering.

Runtime dependencies: **Python 3 standard library only** (so it runs from a bare
checkout). The Fernet key is produced with stdlib base64/urandom — it is a valid
``cryptography.fernet.Fernet`` key without importing ``cryptography`` here (the
test suite verifies validity with the real ``Fernet`` class).

Design notes baked in from prior production incidents:
  * ``DATABASE_URL`` is **bare** ``postgresql://`` — orchestration passes it
    straight to ``asyncpg.create_pool`` which rejects ``postgresql+asyncpg://``.
  * ``SECRET_ENCRYPTION_KEY`` must be a valid Fernet key or the provider seeder
    silently skips.
  * Passwords forbid ``$`` / quotes / backtick / whitespace so they are safe both
    for shell handling and for the ``.env`` that doubles as a compose interpolation
    file; bcrypt truncates at 72 bytes so we cap there.
"""
from __future__ import annotations

import argparse
import base64
import os
import re
import secrets
import sys
from pathlib import Path
from urllib.parse import urlparse

# bcrypt hashes only the first 72 bytes of a password; anything longer is
# silently truncated, so a user typing a long passphrase would authenticate with
# a prefix. Reject it loudly instead.
MAX_PASSWORD_BYTES = 72
MIN_PASSWORD_BYTES = 8

DEFAULT_WORKER_IMAGE = "inferia-worker"
DEFAULT_WORKER_IMAGE_TAG = "local"
AUTH_MODES = ("local", "inferiaauth", "oidc")

_FORBIDDEN_PW = set("$\"'`")
_PASSWORD_ALPHABET = (
    "abcdefghijklmnopqrstuvwxyz"
    "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
    "0123456789"
)
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


class SetupError(Exception):
    """Raised on any invalid input or unsatisfiable configuration."""


# --------------------------------------------------------------------------- #
# secret generation
# --------------------------------------------------------------------------- #
def gen_hex(n: int = 32) -> str:
    """Return ``n`` random bytes as a hex string (``2*n`` chars)."""
    return secrets.token_hex(n)


def gen_fernet_key() -> str:
    """Return a valid Fernet key: URL-safe base64 of 32 random bytes."""
    return base64.urlsafe_b64encode(os.urandom(32)).decode("ascii")


def gen_password(n: int = 24) -> str:
    """Return a strong, shell/compose-safe alphanumeric password of length ``n``."""
    return "".join(secrets.choice(_PASSWORD_ALPHABET) for _ in range(n))


# --------------------------------------------------------------------------- #
# validation
# --------------------------------------------------------------------------- #
def validate_password(pw: str) -> str:
    nbytes = len(pw.encode("utf-8"))
    if nbytes > MAX_PASSWORD_BYTES:
        raise SetupError(
            f"password is {nbytes} bytes; bcrypt truncates at {MAX_PASSWORD_BYTES} "
            f"bytes — choose a shorter password (<= {MAX_PASSWORD_BYTES} bytes)."
        )
    if nbytes < MIN_PASSWORD_BYTES:
        raise SetupError(
            f"password must be at least {MIN_PASSWORD_BYTES} bytes long."
        )
    if any(c.isspace() for c in pw):
        raise SetupError("password must not contain whitespace.")
    bad = sorted(_FORBIDDEN_PW & set(pw))
    if bad:
        raise SetupError(
            "password must not contain any of $ \" ' ` "
            f"(found: {' '.join(bad)}) — these break the .env / compose interpolation."
        )
    return pw


def validate_email(email: str) -> str:
    if not _EMAIL_RE.match(email or ""):
        raise SetupError(f"invalid email address: {email!r}")
    return email


def validate_no_env_breaking(value: str, field: str) -> str:
    """Reject ``$ " ' ```` in a value destined for the ``.env``.

    The generated ``.env`` doubles as the docker-compose interpolation source, so
    an unescaped double-quote breaks the quoted line and a ``$`` / backtick is
    re-interpreted by compose. Passwords already enforce this; the other
    user-supplied free-form fields (email, IdP URL, OAuth client id, HF token)
    must too, or a stray character silently corrupts the file.
    """
    if "\n" in value or "\r" in value:
        raise SetupError(f"{field} must fit on one line")
    bad = sorted(_FORBIDDEN_PW & set(value or ""))
    if bad:
        raise SetupError(
            f"{field} must not contain any of $ \" ' ` "
            f"(found: {' '.join(bad)}) — these break the .env / compose interpolation."
        )
    return value


def parse_origin(url: str) -> str:
    """Validate a public URL and return its origin (``scheme://netloc``)."""
    parsed = urlparse((url or "").strip())
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise SetupError(
            f"invalid public URL {url!r}: expected http(s)://host[:port]"
        )
    return f"{parsed.scheme}://{parsed.netloc}"


# --------------------------------------------------------------------------- #
# URL derivation
# --------------------------------------------------------------------------- #
def derive_urls(origin: str) -> dict:
    """Derive all origin-dependent .env URLs from the public origin."""
    return {
        "ALLOWED_ORIGINS": f"http://localhost:3001,http://127.0.0.1:3001,{origin}",
        "DASHBOARD_API_GATEWAY_URL": f"{origin}/api",
        "DASHBOARD_INFERENCE_URL": f"{origin}/inf",
        "OAUTH_REDIRECT_URI": f"{origin}/auth/callback",
        "INFERIA_CONTROL_PLANE_EXTERNAL_URL": f"{origin}/api",
        "INFERIA_MODEL_MIRROR_BASE": f"{origin}/api",
    }


# --------------------------------------------------------------------------- #
# .env construction
# --------------------------------------------------------------------------- #
def build_env(
    *,
    origin: str,
    app_port: int,
    auth_mode: str,
    email: str,
    password: str,
    pg_password: str,
    secrets_map: dict,
    external_auth_url: str | None = None,
    oauth_client_id: str | None = None,
    worker_image: str = DEFAULT_WORKER_IMAGE,
    worker_image_tag: str = DEFAULT_WORKER_IMAGE_TAG,
    hf_token: str = "",
) -> dict:
    """Build the complete, ordered ``.env`` key/value mapping.

    ``secrets_map`` must provide JWT_SECRET_KEY, INTERNAL_API_KEY,
    SECRET_ENCRYPTION_KEY, LOG_ENCRYPTION_KEY.
    """
    if auth_mode not in AUTH_MODES:
        raise SetupError(f"unknown auth mode {auth_mode!r}; choose one of {AUTH_MODES}")
    validate_email(email)
    validate_no_env_breaking(email, "email")
    validate_password(password)
    validate_no_env_breaking(hf_token, "hf-token")
    if not re.fullmatch(r"[a-z0-9][a-z0-9._:/-]*", worker_image) or ":" in worker_image.split("/")[-1]:
        raise SetupError("worker-image must be a repository without a tag")
    if not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}", worker_image_tag):
        raise SetupError("invalid worker-image-tag")

    is_sso = auth_mode in ("inferiaauth", "oidc")
    if is_sso and not (external_auth_url and oauth_client_id):
        raise SetupError(
            f"auth mode {auth_mode!r} requires --external-auth-url and --oauth-client-id"
        )
    if is_sso:
        validate_no_env_breaking(external_auth_url, "external-auth-url")
        validate_no_env_breaking(oauth_client_id, "oauth-client-id")

    urls = derive_urls(origin)
    ext_auth = external_auth_url if is_sso else ""
    ext_issuer = external_auth_url if is_sso else ""

    env: dict[str, str] = {}
    # --- Application Core ---
    env["ENVIRONMENT"] = "production"
    env["LOG_LEVEL"] = "INFO"
    env["INFERIA_LOG_CLIENT_IPS"] = "false"
    env["INFERIA_DEPLOYMENT_RECIPES_FILE"] = "/etc/inferia/recipes/approved.json"
    # --- Secrets / superadmin ---
    env["SUPERADMIN_EMAIL"] = email
    env["SUPERADMIN_PASSWORD"] = password
    # --- External SSO / auth ---
    env["AUTH_PROVIDER"] = auth_mode
    env["EXTERNAL_AUTH_URL"] = ext_auth
    env["EXTERNAL_AUTH_ISSUER"] = ext_issuer
    env["APP_NAMESPACE"] = "inferiallm"
    env["OAUTH_CLIENT_ID"] = oauth_client_id if is_sso else ""
    env["OAUTH_REDIRECT_URI"] = urls["OAUTH_REDIRECT_URI"] if is_sso else ""
    env["OAUTH_JWKS_CACHE_TTL_SECONDS"] = "3600"
    env["CATALOG_ADMIN_TOKEN"] = ""
    env["EXTERNAL_SERVICE_ID"] = ""
    env["OIDC_GROUPS_CLAIM"] = "groups"
    env["OIDC_ROLE_MAP"] = "{}"
    env["OIDC_DEFAULT_ROLE"] = "viewer"
    env["VERIFY_SSL"] = "true"
    env["SSL_CA_BUNDLE"] = ""
    env["JWT_SECRET_KEY"] = secrets_map["JWT_SECRET_KEY"]
    env["INFERIA_WORKER_JWT_SECRET"] = gen_hex()
    env["INTERNAL_API_KEY"] = secrets_map["INTERNAL_API_KEY"]
    env["SECRET_ENCRYPTION_KEY"] = secrets_map["SECRET_ENCRYPTION_KEY"]
    env["LOG_ENCRYPTION_KEY"] = secrets_map["LOG_ENCRYPTION_KEY"]
    env["INFERIA_SSH_AUTHORIZED_KEYS_FILE"] = "./.ssh/authorized_keys"
    # --- Single-port web ---
    env["APP_PORT"] = str(app_port)
    env["APP_BIND_ADDRESS"] = "127.0.0.1"
    env["APP_STOP_GRACE_PERIOD"] = "120s"
    # Trust no proxy until the operator names theirs: "*" let any client set
    # its own IP with X-Forwarded-For.
    env["FORWARDED_ALLOW_IPS"] = ""
    env["ALLOWED_ORIGINS"] = urls["ALLOWED_ORIGINS"]
    env["DASHBOARD_API_GATEWAY_URL"] = urls["DASHBOARD_API_GATEWAY_URL"]
    env["DASHBOARD_INFERENCE_URL"] = urls["DASHBOARD_INFERENCE_URL"]
    env["DASHBOARD_WEB_SOCKET_URL"] = ""
    env["DASHBOARD_SIDECAR_URL"] = ""
    env["INFERIA_CONTROL_PLANE_EXTERNAL_URL"] = urls["INFERIA_CONTROL_PLANE_EXTERNAL_URL"]
    env["INFERIA_MODEL_MIRROR_BASE"] = urls["INFERIA_MODEL_MIRROR_BASE"]
    # --- Internal service ports (loopback) ---
    env["INFERIA_COMPUTE_PROVIDERS"] = "worker"
    env["INFERIA_WORKER_ROUTING"] = "default"
    env["MAX_CONCURRENT_DEPLOYS"] = "8"
    env["DATABASE_POOL_SIZE"] = "8"
    env["DATABASE_MAX_OVERFLOW"] = "0"
    env["INSIGHTS_CONCURRENCY"] = "2"
    env["INSIGHTS_TIMEOUT_MS"] = "5000"
    env["INFERIA_TARGET_SUCCESS_PCT"] = "99.9"
    env["INFERIA_TARGET_FIRST_TOKEN_MS"] = "2000"
    env["INFERIA_TARGET_FIRST_TOKEN_PCT"] = "95"
    env["INFERIA_ACCOUNTING_BATCH_SIZE"] = "64"
    env["INFERIA_ACCOUNTING_WAIT_MS"] = "4"
    env["ORCHESTRATION_DB_POOL_MIN"] = "2"
    env["ORCHESTRATION_DB_POOL_MAX"] = "20"
    env["REDIS_MAX_CONNECTIONS"] = "20"
    env["REDIS_POOL_WAIT_SECONDS"] = "2"
    env["UPSTREAM_PER_DEPLOYMENT_MAX_IN_FLIGHT"] = "100"
    env["UPSTREAM_PER_DEPLOYMENT_MAX_QUEUED"] = "128"
    env["UPSTREAM_MAX_QUEUED"] = "1024"
    env["HTTP_PORT"] = "8080"
    env["GRPC_PORT"] = "50051"
    env["DEPIN_SIDECAR_PORT"] = "3000"
    # --- Context / timeouts ---
    env["CONTEXT_CACHE_TTL"] = "60"
    env["CONTEXT_CACHE_MAXSIZE"] = "1000"
    env["UPSTREAM_HTTP_TIMEOUT_SECONDS"] = "600"
    env["UPSTREAM_HTTP_CONNECT_TIMEOUT_SECONDS"] = "20"
    # --- Worker / AWS ---
    env["INFERIA_WORKER_IMAGE"] = worker_image
    env["INFERIA_WORKER_IMAGE_TAG"] = worker_image_tag
    env["INFERIA_BAKE_SSM_INSTANCE_PROFILE"] = "inferia-engine-ami-builder"
    env["INFERIA_HF_TOKEN"] = hf_token
    # --- Postgres (bare DSN; password reused across all three) ---
    env["POSTGRES_USER"] = "inferia"
    env["POSTGRES_PASSWORD"] = pg_password
    env["DATABASE_URL"] = f"postgresql://inferia:{pg_password}@postgres:5432/inferia"
    env["DATABASE_SSL"] = "false"
    env["PG_ADMIN_USER"] = "inferia"
    env["PG_ADMIN_PASSWORD"] = pg_password
    env["INFERIA_DB"] = "inferia"
    # --- Redis ---
    env["REDIS_HOST"] = "redis"
    env["REDIS_PORT"] = "6379"
    env["REDIS_DB"] = "0"
    env["REDIS_USERNAME"] = "default"
    env["REDIS_PASSWORD"] = ""
    env["REDIS_SSL"] = "false"
    # --- Model cache ---
    env["INFERIA_MODEL_CACHE_DIR"] = ""
    env["INFERIA_MODEL_CACHE_MAX_GB"] = "100"
    env["INFERIA_MODEL_EGRESS"] = "true"
    return env


def merge_preserve(existing: dict, fresh: dict, *, overrides=()) -> dict:
    """Keep site settings by default, including keys owned by installed plugins."""
    replace = {"JWT_SECRET_KEY", "INTERNAL_API_KEY", *overrides}
    out = {**fresh, **{k: v for k, v in existing.items() if k not in replace}}
    if existing.get("JWT_SECRET_KEY") and not existing.get("INFERIA_WORKER_JWT_SECRET"):
        # Older installations enrolled workers using the original user key.
        # Preserve those registrations while rotating the user-session key.
        out["INFERIA_WORKER_JWT_SECRET"] = validate_no_env_breaking(
            existing["JWT_SECRET_KEY"], "legacy worker signing key"
        )
    return out


# --------------------------------------------------------------------------- #
# render / parse
# --------------------------------------------------------------------------- #
# Matches an ``.env`` assignment line so we can rewrite just its value while
# preserving comments / blank lines verbatim. Leading whitespace is tolerated.
_ENV_ASSIGN_RE = re.compile(r"^\s*([A-Za-z_][A-Za-z0-9_]*)\s*=")


def default_template_path() -> Path:
    """Return the repo-root ``.env.example`` relative to this helper's location.

    The helper lives at ``<repo>/scripts/setup/inferia_setup.py``; the template
    sits at ``<repo>/.env.example`` (``parents[2]``).
    """
    return Path(__file__).resolve().parents[2] / ".env.example"


def render_env(env: dict) -> str:
    """Flat fallback renderer: one quoted ``KEY="VALUE"`` per line, no comments.

    Used when no ``.env.example`` template is available. The template-mirroring
    :func:`render_env_from_template` is preferred so the generated ``.env`` stays
    human-readable and aligned with the example.
    """
    return "".join(f'{k}="{v}"\n' for k, v in env.items())


def render_env_from_template(template: str, env: dict) -> str:
    """Render a ``.env`` that mirrors ``template`` (``.env.example``) line by line.

    * Comment lines (``# ...``) and blank lines are preserved **verbatim** and in
      the same positions, so the generated file reads exactly like the example —
      easy to scan and to edit by hand.
    * Each ``KEY=...`` assignment whose ``KEY`` is in ``env`` is rewritten to
      ``KEY="<value>"`` (always double-quoted). This is safe because every value
      is either machine-generated (hex/base64/derived URLs — no quotes) or a
      user-supplied free-form field that :func:`build_env` has already screened
      with :func:`validate_no_env_breaking` / :func:`validate_password`, so no
      value can contain a ``"`` / ``$`` / backtick that would break the quoted
      line or docker-compose interpolation.
    * A template ``KEY`` not present in ``env`` keeps its example line unchanged.
    * Any ``env`` key **absent** from the template is appended in a clearly
      labelled trailing block, so a value can never be silently dropped if the
      template and :func:`build_env` ever drift out of sync.
    """
    seen: set[str] = set()
    out: list[str] = []
    for raw in template.splitlines():
        stripped = raw.strip()
        if not stripped or stripped.startswith("#"):
            out.append(raw)
            continue
        m = _ENV_ASSIGN_RE.match(raw)
        if m and m.group(1) in env:
            key = m.group(1)
            out.append(f'{key}="{env[key]}"')
            seen.add(key)
        else:
            # not an assignment we generate (or an unrecognized line) — keep it
            out.append(raw)
    leftover = [k for k in env if k not in seen]
    if leftover:
        out.append("")
        out.append("# --- Additional (generated; not in .env.example) ---")
        out.extend(f'{k}="{env[k]}"' for k in leftover)
    return "\n".join(out) + "\n"


def parse_env_text(text: str, *, strict=False) -> dict:
    """Read single-line assignments. Reject unsupported syntax before rewriting."""
    settings = {}
    for number, line in enumerate(text.splitlines(), 1):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        match = _ENV_ASSIGN_RE.match(line)
        if not match:
            if strict:
                raise SetupError(f"cannot safely regenerate line {number}. Use one KEY=value per line.")
            continue
        key = match.group(1)
        raw = line[match.end():].strip()
        if raw.startswith(("'", '"')):
            quote = raw[0]
            quoted = re.fullmatch(rf"{quote}((?:\\.|[^{quote}\\])*){quote}\s*(?:#.*)?", raw)
            if not quoted:
                raise SetupError(f"cannot safely regenerate quoted value on line {number}. Use a single line.")
            settings[key] = quoted.group(1)
        else:
            settings[key] = re.split(r"\s+#", raw, maxsplit=1)[0]
    return settings


def _overrides(a, existing: dict, fresh: dict) -> set[str]:
    """Only change supplied options and URLs previously derived by setup."""
    keys = {"SUPERADMIN_EMAIL"}
    for option, key in (
        (a.password, "SUPERADMIN_PASSWORD"), (a.app_port, "APP_PORT"),
        (a.worker_image, "INFERIA_WORKER_IMAGE"), (a.worker_image_tag, "INFERIA_WORKER_IMAGE_TAG"),
        (a.hf_token, "INFERIA_HF_TOKEN"), (a.oauth_client_id, "OAUTH_CLIENT_ID"),
    ):
        if option:
            keys.add(key)
    if a.external_auth_url:
        keys.update(("EXTERNAL_AUTH_URL", "EXTERNAL_AUTH_ISSUER"))
    if fresh["AUTH_PROVIDER"] != existing.get("AUTH_PROVIDER", "local"):
        keys.update(("AUTH_PROVIDER", "EXTERNAL_AUTH_URL", "EXTERNAL_AUTH_ISSUER",
                     "OAUTH_CLIENT_ID", "OAUTH_REDIRECT_URI"))
    gateway = existing.get("DASHBOARD_API_GATEWAY_URL", "")
    if gateway.endswith("/api"):
        previous = derive_urls(gateway[:-4])
        keys.update(k for k, v in previous.items() if existing.get(k) == v)
    return keys


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #
def _cmd_generate_env(a: argparse.Namespace) -> int:
    try:
        origin = parse_origin(a.public_url)
        password = a.password
        generated = False
        if not password:
            password = gen_password()
            generated = True
        secrets_map = {
            "JWT_SECRET_KEY": gen_hex(32),
            "INTERNAL_API_KEY": gen_hex(32),
            "SECRET_ENCRYPTION_KEY": gen_fernet_key(),
            "LOG_ENCRYPTION_KEY": gen_hex(32),
        }
        existing = {}
        site_text = None
        if a.merge and os.path.isfile(a.merge):
            site_text = Path(a.merge).read_text(encoding="utf-8")
            existing = parse_env_text(site_text, strict=True)
        env = build_env(
            origin=origin,
            app_port=int(a.app_port or existing.get("APP_PORT", "8000")),
            auth_mode=a.auth_mode or existing.get("AUTH_PROVIDER", "local"),
            email=a.email,
            password=password,
            pg_password=gen_password(24),
            secrets_map=secrets_map,
            external_auth_url=a.external_auth_url or existing.get("EXTERNAL_AUTH_URL"),
            oauth_client_id=a.oauth_client_id or existing.get("OAUTH_CLIENT_ID"),
            worker_image=a.worker_image or existing.get("INFERIA_WORKER_IMAGE") or DEFAULT_WORKER_IMAGE,
            worker_image_tag=a.worker_image_tag or existing.get("INFERIA_WORKER_IMAGE_TAG") or DEFAULT_WORKER_IMAGE_TAG,
            hf_token=a.hf_token,
        )
        if existing:
            generated = generated and "SUPERADMIN_PASSWORD" not in existing
            env = merge_preserve(existing, env, overrides=_overrides(a, existing, env))
            # Compose treats single quotes, interpolation and comments differently.
            # Patch the original file in place rather than re-quoting operator values.
            env = {k: v for k, v in env.items() if existing.get(k) != v}

        # For new installations, mirror --template or the bundled example.
        template_path = a.template
        if template_path is None:
            dp = default_template_path()
            if dp.is_file():
                template_path = str(dp)
        template_text = site_text
        if not template_text and template_path and os.path.isfile(template_path):
            with open(template_path, "r", encoding="utf-8") as fh:
                template_text = fh.read()
    except (SetupError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    if generated:
        # The secret belongs in the private environment file, never in logs.
        print("GENERATED_SUPERADMIN_PASSWORD", file=sys.stderr)
    if template_text is not None:
        sys.stdout.write(render_env_from_template(template_text, env))
    else:
        sys.stdout.write(render_env(env))
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="inferia_setup",
                                     description="InferiaLLM .env generator")
    sub = parser.add_subparsers(dest="cmd", required=True)

    g = sub.add_parser("generate-env", help="render a complete .env to stdout")
    g.add_argument("--public-url", required=True)
    g.add_argument("--app-port")
    g.add_argument("--auth-mode", choices=AUTH_MODES)
    g.add_argument("--email", required=True)
    g.add_argument("--password", default="")
    g.add_argument("--external-auth-url", default=None)
    g.add_argument("--oauth-client-id", default=None)
    g.add_argument("--worker-image", default=os.getenv("INFERIA_WORKER_IMAGE"))
    g.add_argument("--worker-image-tag", default=os.getenv("INFERIA_WORKER_IMAGE_TAG"))
    g.add_argument("--hf-token", default="")
    g.add_argument("--merge", default=None, help="existing .env whose site settings to keep")
    g.add_argument("--template", default=None,
                   help="path to a .env.example to mirror line-for-line "
                        "(default: repo-root .env.example; falls back to a flat "
                        "render when absent)")
    g.set_defaults(func=_cmd_generate_env)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
