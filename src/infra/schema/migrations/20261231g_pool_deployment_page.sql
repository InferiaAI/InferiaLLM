-- @SPLIT@
-- Scope the directory and its count to a pool within one organization, in stable page order.
CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_deployment_org_pool_page
    ON model_deployments (org_id, pool_id, created_at DESC, deployment_id DESC);
-- @SPLIT@
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT FROM pg_index WHERE indexrelid = 'ix_deployment_org_pool_page'::regclass
        AND indrelid = 'model_deployments'::regclass AND indisvalid
    ) THEN
        RAISE EXCEPTION 'Inspect and repair ix_deployment_org_pool_page before retrying migration';
    END IF;
END $$;
