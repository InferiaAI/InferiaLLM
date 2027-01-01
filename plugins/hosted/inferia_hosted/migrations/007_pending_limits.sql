ALTER TABLE inferia_hosted.accounts ADD COLUMN IF NOT EXISTS pending_limit integer
    CHECK (pending_limit BETWEEN 1 AND 100000);

-- Existing reservations count immediately, even those for zero-priced work.
CREATE INDEX IF NOT EXISTS hosted_pending_by_account
    ON inferia_hosted.requests (account_id) WHERE settled_at IS NULL;

CREATE TABLE IF NOT EXISTS inferia_hosted.pending_limit_changes (
    event_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    account_id uuid NOT NULL REFERENCES inferia_hosted.accounts,
    operator_id text NOT NULL,
    pending_limit integer,
    recorded_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
