CREATE INDEX IF NOT EXISTS hosted_account_directory
    ON inferia_hosted.accounts (kind, created_at DESC, account_id DESC);

-- One-time backfill under the extension migration lock, with traffic drained.
-- Group retail accounts together. Only partners need individual statements.
-- Spread concurrent updates across 256 counters per UTC day, channel and model.
DO $$
BEGIN
    IF to_regclass('inferia_hosted.daily_usage') IS NULL THEN
        LOCK TABLE inferia_hosted.requests IN SHARE ROW EXCLUSIVE MODE;
        CREATE TABLE inferia_hosted.daily_usage (
            day date NOT NULL,
            partner text NOT NULL,
            model text NOT NULL,
            shard smallint NOT NULL,
            requests bigint NOT NULL,
            pending bigint NOT NULL,
            released bigint NOT NULL,
            input_tokens numeric NOT NULL,
            output_tokens numeric NOT NULL,
            amount_micros numeric NOT NULL,
            PRIMARY KEY (day, partner, model, shard)
        );
        CREATE INDEX hosted_statement_period ON inferia_hosted.daily_usage (partner, day)
            WHERE partner <> '';
        INSERT INTO inferia_hosted.daily_usage
        SELECT (r.created_at AT TIME ZONE 'UTC')::date,
               CASE WHEN a.kind='distributor' THEN a.account_id::text ELSE '' END,
               r.model, get_byte(uuid_send(r.request_id), 0),
               count(*), count(*) FILTER (WHERE r.settled_at IS NULL),
               count(*) FILTER (WHERE charge_micros=0 AND input_tokens=0 AND output_tokens=0),
               coalesce(sum(input_tokens),0), coalesce(sum(output_tokens),0), coalesce(sum(charge_micros),0)
        FROM inferia_hosted.requests r JOIN inferia_hosted.accounts a USING (account_id)
        GROUP BY 1,2,3,4;
    END IF;
END $$;

-- Update in the ledger transaction. Replayed requests and settlements do not
-- modify the source row, and a failed reservation rolls back its counters.
CREATE OR REPLACE FUNCTION inferia_hosted.record_usage() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
    partner_key text;
    added integer := (TG_OP = 'INSERT')::integer;
BEGIN
    IF TG_OP = 'UPDATE' AND (OLD.settled_at IS NOT NULL OR NEW.settled_at IS NULL) THEN
        RETURN NEW;
    END IF;
    SELECT CASE WHEN kind='distributor' THEN account_id::text ELSE '' END
        INTO STRICT partner_key FROM inferia_hosted.accounts WHERE account_id=NEW.account_id;
    INSERT INTO inferia_hosted.daily_usage AS d VALUES (
        (NEW.created_at AT TIME ZONE 'UTC')::date, partner_key, NEW.model,
        get_byte(uuid_send(NEW.request_id), 0),
        added, added - (NEW.settled_at IS NOT NULL)::integer,
        CASE WHEN NEW.charge_micros=0 AND NEW.input_tokens=0 AND NEW.output_tokens=0 THEN 1 ELSE 0 END,
        coalesce(NEW.input_tokens,0), coalesce(NEW.output_tokens,0), coalesce(NEW.charge_micros,0)
    )
    ON CONFLICT (day, partner, model, shard) DO UPDATE SET
        requests=d.requests+EXCLUDED.requests, pending=d.pending+EXCLUDED.pending,
        released=d.released+EXCLUDED.released,
        input_tokens=d.input_tokens+EXCLUDED.input_tokens,
        output_tokens=d.output_tokens+EXCLUDED.output_tokens,
        amount_micros=d.amount_micros+EXCLUDED.amount_micros;
    RETURN NEW;
END $$;

-- Acquire summary row locks after account updates on both reserve and settle.
-- An immediate insert trigger would reverse that order on reserve.
DROP TRIGGER IF EXISTS hosted_daily_usage ON inferia_hosted.requests;
CREATE CONSTRAINT TRIGGER hosted_daily_usage
AFTER INSERT OR UPDATE ON inferia_hosted.requests
DEFERRABLE INITIALLY DEFERRED
FOR EACH ROW EXECUTE FUNCTION inferia_hosted.record_usage();
