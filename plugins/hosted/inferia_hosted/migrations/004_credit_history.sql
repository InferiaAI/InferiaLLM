-- Read a customer's latest credits without scanning grants for other accounts.
CREATE INDEX IF NOT EXISTS hosted_grants_by_account
    ON inferia_hosted.grants (account_id, created_at DESC, amount_micros DESC);
