-- A single busy API key can exceed 2^31 tokens per day. Schedule this table
-- rewrite during maintenance on large installations.
SET LOCAL lock_timeout = '5s';
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM information_schema.columns
               WHERE table_schema='public' AND table_name='usage_stats'
                 AND column_name IN ('prompt_tokens','completion_tokens','total_tokens','request_count')
                 AND data_type='integer') THEN
        ALTER TABLE public.usage_stats
            ALTER COLUMN prompt_tokens TYPE bigint,
            ALTER COLUMN completion_tokens TYPE bigint,
            ALTER COLUMN total_tokens TYPE bigint,
            ALTER COLUMN request_count TYPE bigint;
    END IF;
END $$;
