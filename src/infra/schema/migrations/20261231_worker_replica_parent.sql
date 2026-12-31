-- Only the autoscaler can establish membership. Deployment configuration
-- is user supplied and may also be encrypted, so don't derive trust from it.
ALTER TABLE model_deployments
    ADD COLUMN IF NOT EXISTS auto_replica_parent_id uuid
        REFERENCES model_deployments(deployment_id) ON DELETE SET NULL;
CREATE INDEX IF NOT EXISTS idx_model_deployments_replica_parent
    ON model_deployments (auto_replica_parent_id, created_at)
    WHERE auto_replica_parent_id IS NOT NULL;
