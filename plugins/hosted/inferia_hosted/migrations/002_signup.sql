-- A single operator policy applies to every replica of this hosted service.
CREATE TABLE IF NOT EXISTS inferia_hosted.signup_settings (
    singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton),
    mode text NOT NULL CHECK (mode IN ('closed', 'invite', 'public')),
    updated_by text,
    updated_at timestamptz NOT NULL DEFAULT now()
);

-- Reissuing replaces the previous digest for the same normalized address.
CREATE TABLE IF NOT EXISTS inferia_hosted.invitations (
    email text PRIMARY KEY,
    token_digest bytea NOT NULL UNIQUE CHECK (octet_length(token_digest) = 32),
    created_by text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    expires_at timestamptz NOT NULL
);

CREATE INDEX IF NOT EXISTS hosted_invitations_expiry
    ON inferia_hosted.invitations (expires_at);
