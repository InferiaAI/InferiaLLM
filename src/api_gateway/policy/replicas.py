"""Authorized worker targets for an already resolved deployment."""

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from common.replica_routing import MAX_REPLICAS, routing


async def worker_replicas(db: AsyncSession, deployment: dict) -> list[dict] | None:
    if (
        routing.worker_routing != "prefix"
        or not deployment.get("inference_token")
        or not deployment.get("pool_id")
        or deployment.get("engine") != "vllm"
    ):
        return None

    # A shared model or pool never confers membership. Check the parent again
    # since the policy engine can serve a recently cached authorization.
    rows = await db.execute(
        text("""
            SELECT d.deployment_id, i.id AS node_id,
                   COALESCE(NULLIF(i.advertise_url, ''), i.expose_url) AS endpoint
              FROM model_deployments parent
              JOIN model_deployments d ON
                    (d.deployment_id = parent.deployment_id
                     OR d.auto_replica_parent_id = parent.deployment_id)
                 AND d.org_id = parent.org_id
                 AND d.pool_id = parent.pool_id
                 AND d.engine = parent.engine
                 AND d.inference_model IS NOT DISTINCT FROM parent.inference_model
                 AND d.model_type = parent.model_type
              JOIN compute_inventory i ON i.pool_id = d.pool_id
                 AND i.id = ANY(CASE WHEN cardinality(d.node_ids) > 0
                                     THEN d.node_ids ELSE ARRAY[d.target_node_id] END)
             WHERE parent.deployment_id = :deployment_id
               AND parent.org_id = :org_id
               AND parent.pool_id = :pool_id
               AND parent.state = 'RUNNING' AND d.state = 'RUNNING'
               AND i.state = 'ready' AND i.health_score >= 50
               AND i.last_heartbeat > now() - INTERVAL '5 minutes'
               AND (i.metadata->>'terminating') IS DISTINCT FROM 'true'
               AND (NULLIF(i.advertise_url, '') IS NOT NULL OR NULLIF(i.expose_url, '') IS NOT NULL)
             ORDER BY (d.deployment_id = parent.deployment_id) DESC, d.deployment_id, i.id
             LIMIT :limit
        """),
        {
            "deployment_id": deployment["id"],
            "org_id": deployment["org_id"],
            "pool_id": deployment["pool_id"],
            "limit": MAX_REPLICAS,
        },
    )
    return [
        {"id": str(row.deployment_id), "node_id": str(row.node_id), "endpoint": row.endpoint}
        for row in rows
    ]
