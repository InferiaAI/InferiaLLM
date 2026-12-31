-- Keep the old type for migration replay. A provider ID is an operator-selected
-- plugin key, not a schema version. Preserve existing values and unique indexes.
-- Fail quickly rather than queueing requests behind a long-lived transaction.
SET LOCAL lock_timeout = '5s';
DO $$
DECLARE
    target text;
BEGIN
    FOREACH target IN ARRAY ARRAY['provider_resources','compute_pools','compute_inventory']
    LOOP
        IF EXISTS (
            SELECT 1 FROM information_schema.columns
            WHERE table_schema='public' AND table_name=target
              AND column_name='provider' AND udt_name='provider_type'
        ) THEN
            EXECUTE format('ALTER TABLE public.%I ALTER COLUMN provider TYPE text USING provider::text', target);
            EXECUTE format('ALTER TABLE public.%I ADD CHECK (provider ~ ''^[a-z][a-z0-9_-]{0,62}$'')', target);
        END IF;
    END LOOP;
END $$;
