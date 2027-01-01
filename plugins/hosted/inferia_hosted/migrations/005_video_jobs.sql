-- Payloads stay at the model server. A handle is usable only with the private
-- serving credential. The request row remains the authoritative price and hold.
CREATE TABLE IF NOT EXISTS inferia_hosted.video_jobs (
    request_id uuid PRIMARY KEY REFERENCES inferia_hosted.requests(request_id),
    account_id uuid NOT NULL REFERENCES inferia_hosted.accounts(account_id),
    channel text NOT NULL CHECK (channel IN ('customer','distributor')),
    fingerprint bytea NOT NULL CHECK (octet_length(fingerprint) = 32),
    status text NOT NULL DEFAULT 'queued' CHECK (status IN ('queued','processing','completed','failed','expired')),
    size text NOT NULL,
    seconds integer NOT NULL CHECK (seconds BETWEEN 4 AND 20),
    handle text CHECK (length(handle) BETWEEN 1 AND 600),
    result_digest bytea CHECK (octet_length(result_digest) = 32),
    expires_at timestamptz NOT NULL DEFAULT now() + interval '1 hour',
    poll_after timestamptz NOT NULL DEFAULT '-infinity',
    lease uuid,
    CHECK ((status IN ('processing','completed')) = (handle IS NOT NULL)),
    CHECK ((status = 'completed') = (result_digest IS NOT NULL))
);

CREATE INDEX IF NOT EXISTS hosted_video_active ON inferia_hosted.video_jobs (expires_at, account_id)
    WHERE status IN ('queued','processing');
CREATE INDEX IF NOT EXISTS hosted_video_retention ON inferia_hosted.video_jobs (expires_at)
    WHERE status IN ('expired','failed','completed');
