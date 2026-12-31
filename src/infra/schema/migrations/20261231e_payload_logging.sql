-- Keep existing organizations' choices. Only future inserts inherit this default.
ALTER TABLE organizations ALTER COLUMN log_payloads SET DEFAULT FALSE;
