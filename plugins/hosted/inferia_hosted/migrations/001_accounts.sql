-- Separate customer identities, credentials and accounting from operator RBAC.
CREATE SCHEMA IF NOT EXISTS inferia_hosted;

CREATE TABLE IF NOT EXISTS inferia_hosted.accounts (
    account_id uuid PRIMARY KEY,
    email text NOT NULL UNIQUE,
    kind text NOT NULL CHECK (kind IN ('customer', 'distributor')),
    active boolean NOT NULL DEFAULT true,
    password_hash bytea,
    key_digest bytea UNIQUE NOT NULL,
    key_prefix text NOT NULL,
    session_digest bytea UNIQUE,
    session_expires_at timestamptz,
    balance_micros bigint NOT NULL DEFAULT 0 CHECK (balance_micros >= 0),
    held_micros bigint NOT NULL DEFAULT 0 CHECK (held_micros BETWEEN 0 AND balance_micros),
    total_spent_micros bigint NOT NULL DEFAULT 0 CHECK (total_spent_micros >= 0),
    total_requests bigint NOT NULL DEFAULT 0 CHECK (total_requests >= 0),
    created_at timestamptz NOT NULL DEFAULT now(),
    CHECK ((kind = 'customer') = (password_hash IS NOT NULL)),
    CHECK ((session_digest IS NULL) = (session_expires_at IS NULL))
);

CREATE TABLE IF NOT EXISTS inferia_hosted.grants (
    reference text PRIMARY KEY,
    account_id uuid NOT NULL REFERENCES inferia_hosted.accounts,
    amount_micros bigint NOT NULL CHECK (amount_micros > 0),
    operator_id text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS inferia_hosted.requests (
    request_id uuid PRIMARY KEY,
    account_id uuid NOT NULL REFERENCES inferia_hosted.accounts,
    model text NOT NULL,
    reserved_micros bigint NOT NULL CHECK (reserved_micros >= 0),
    charge_micros bigint CHECK (charge_micros BETWEEN 0 AND reserved_micros),
    input_tokens bigint CHECK (input_tokens >= 0),
    output_tokens bigint CHECK (output_tokens >= 0),
    settled_by text,
    settlement_reason text,
    created_at timestamptz NOT NULL DEFAULT now(),
    settled_at timestamptz,
    CHECK ((settled_at IS NULL) = (charge_micros IS NULL)),
    CHECK ((settled_at IS NULL) = (input_tokens IS NULL)),
    CHECK ((settled_at IS NULL) = (output_tokens IS NULL))
);

CREATE INDEX IF NOT EXISTS hosted_requests_by_account
    ON inferia_hosted.requests (account_id, created_at DESC);
CREATE INDEX IF NOT EXISTS hosted_unsettled
    ON inferia_hosted.requests (created_at) WHERE settled_at IS NULL;
