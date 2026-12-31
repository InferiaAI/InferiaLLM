import uuid
from uuid import UUID, uuid4
import json
import logging
from dataclasses import dataclass
from orchestration.constants import NodeState

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ReleaseResult:
    new_allocated: int
    should_destroy: bool


class InventoryRepository:
    def __init__(self, db):
        self.db = db

    async def inven_register_node(
        self,
        *,
        pool_id,
        provider,
        provider_instance_id,
        hostname,
        gpu_total,
        vcpu_total,
        ram_gb_total,
        state,
    ):
        return await self.db.fetchval(
            """
            INSERT INTO compute_inventory (
                pool_id,
                provider,
                provider_instance_id,
                hostname,
                gpu_total,
                vcpu_total,
                ram_gb_total,
                state
            )
            VALUES ($1,$2,$3,$4,$5,$6,$7,$8)
            RETURNING id
            """,
            pool_id,
            provider,
            provider_instance_id,
            hostname,
            gpu_total,
            vcpu_total,
            ram_gb_total,
            state,
        )

    async def heartbeat(self, data: dict):
        query = """
        UPDATE compute_inventory
        SET
            gpu_allocated = $3,
            vcpu_allocated = $4,
            ram_gb_allocated = $5,
            health_score = $6,
            state = $7,
            expose_url = $8,
            last_heartbeat = now(),
            updated_at = now()
        WHERE provider = $1
          AND provider_instance_id = $2
        RETURNING id, expose_url
        """

        # Map incoming states to valid DB enum values
        # Valid enum: ordered, provisioning, ready, busy, unhealthy, terminated, offline
        incoming_state = NodeState.from_incoming(data["state"])

        async with self.db.acquire() as conn:
            # Handle redeployment: if old_provider_instance_id is provided, swap the
            # old node record to the new provider_instance_id so the deployment's
            # node_ids reference stays valid and heartbeats continue on the same row.
            old_instance_id = data.get("old_provider_instance_id")
            if old_instance_id:
                await conn.execute(
                    """
                    UPDATE compute_inventory
                    SET provider_instance_id = $1,
                        updated_at = now()
                    WHERE provider = $2
                      AND provider_instance_id = $3
                    """,
                    data["provider_instance_id"],
                    data["provider"],
                    old_instance_id,
                )

            row = await conn.fetchrow(
                query,
                data["provider"],
                data["provider_instance_id"],
                data["gpu_allocated"],
                data["vcpu_allocated"],
                data["ram_gb_allocated"],
                data["health_score"],
                incoming_state,
                data.get("expose_url"),
            )

            if row:
                res = dict(row)
                node_id = res["id"]
                expose_url = res["expose_url"]

                # Sync logic: If we have an endpoint URL, ensure associated deployments have it
                if expose_url:
                    await conn.execute(
                        """
                        UPDATE model_deployments
                        SET endpoint = $1, updated_at = now()
                        WHERE (node_ids @> ARRAY[$2]::uuid[] OR target_node_id = $2)
                          AND (endpoint IS NULL OR endpoint != $1)
                        """,
                        expose_url,
                        node_id,
                    )
                return res
            return None

    async def mark_unhealthy(self, timeout_seconds: int):
        query = """
        UPDATE compute_inventory
        SET state = 'unhealthy',
            updated_at = now()
        WHERE state IN ('ready', 'busy')
          AND last_heartbeat IS NOT NULL
          AND now() - last_heartbeat > make_interval(secs => $1)
          AND COALESCE(node_class, '') != 'cluster'
        RETURNING id
        """
        async with self.db.acquire() as conn:
            rows = await conn.fetch(query, timeout_seconds)
            return [row["id"] for row in rows]

    async def ensure_node_exists(self, data: dict):
        query = """
        INSERT INTO compute_inventory (
            pool_id,
            provider,
            provider_instance_id,
            hostname,
            gpu_total,
            gpu_allocated,
            vcpu_total,
            vcpu_allocated,
            ram_gb_total,
            ram_gb_allocated,
            state,
            health_score,
            last_heartbeat
        )
        VALUES (
            $1,$2,$3,$4,$5,0,$6,0,$7,0,'provisioning',100,now()
        )
        ON CONFLICT (provider, provider_instance_id)
        DO NOTHING
        """
        async with self.db.acquire() as conn:
            await conn.execute(
                query,
                data["pool_id"],
                data["provider"],
                data["provider_instance_id"],
                data["hostname"],
                data["gpu_total"],
                data["vcpu_total"],
                data["ram_gb_total"],
            )

    async def mark_ready_after_boot(self):
        query = """
        UPDATE compute_inventory
        SET
            state = 'unhealthy',
            updated_at = now()
        WHERE
            state = 'provisioning'
            AND created_at <= now() - INTERVAL '60 seconds'
        RETURNING id
        """

        async with self.db.acquire() as conn:
            rows = await conn.fetch(query)
            return len(rows)

    async def register_node(
        self,
        *,
        pool_id: UUID,
        provider: str,
        provider_instance_id: str,
        provider_resource_id: UUID | None,
        hostname: str,
        gpu_total: int,
        vcpu_total: int,
        ram_gb_total: int,
        state: str,
        node_class: str,
        metadata: dict,
        expose_url: str | None = None,
    ):
        async with self.db.acquire() as conn:
            row = await conn.fetchrow(
                """
                INSERT INTO compute_inventory (
                    pool_id,
                    provider,
                    provider_instance_id,
                    provider_resource_id,
                    hostname,
                    gpu_total,
                    vcpu_total,
                    ram_gb_total,
                    state,
                    node_class,
                    metadata,
                    expose_url,
                    last_heartbeat
                )
                VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,now())
                ON CONFLICT (provider, provider_instance_id)
                DO UPDATE SET
                    expose_url = COALESCE(compute_inventory.expose_url, EXCLUDED.expose_url),
                    state = EXCLUDED.state,
                    last_heartbeat = now(),
                    updated_at = now()
                RETURNING id
                """,
                pool_id,
                provider,
                provider_instance_id,
                provider_resource_id,
                hostname,
                gpu_total,
                vcpu_total,
                ram_gb_total,
                state,
                node_class,
                json.dumps(metadata),
                expose_url,
            )
            return row["id"] if row else None

    async def create_provisioning_placeholder(
        self,
        *,
        pool_id,
        provider: str,
        instance_class: str,
        instance_type: str,
        node_name: str | None = None,
    ) -> UUID:
        """Insert a 'provisioning' placeholder row into compute_inventory.

        Used by the thin-enqueue POST /v1/nodes/add/aws path: the HTTP
        handler must return a node_id immediately so the dashboard can
        link to /nodes/{id} while the reconciler does the actual Pulumi
        work asynchronously.

        The provider_instance_id is set to a unique 'placeholder:<uuid>'
        sentinel because the real EC2 instance-id is not known until the
        Pulumi up phase completes — and the UNIQUE(provider,
        provider_instance_id) constraint on compute_inventory means we
        cannot leave it NULL or share a value across rows. The
        PulumiUpHandler swaps this value for the real i-XXXXXXXXXXX when
        the stack reaches 'ec2_running'.

        agent_kind is set to 'worker' because AWS-provisioned VMs run the
        inferia-worker agent (the worker bootstrap phase installs it).

        Returns the generated node_id (UUID).
        """
        placeholder_instance_id = f"placeholder:{uuid.uuid4()}"
        hostname = node_name or placeholder_instance_id
        async with self.db.acquire() as conn:
            row = await conn.fetchrow(
                """
                INSERT INTO compute_inventory (
                    pool_id,
                    provider,
                    provider_instance_id,
                    hostname,
                    state,
                    agent_kind,
                    instance_class,
                    instance_type,
                    node_name
                )
                VALUES ($1, $2, $3, $4, 'provisioning', 'worker', $5, $6, $7)
                RETURNING id
                """,
                pool_id,
                provider,
                placeholder_instance_id,
                hostname,
                instance_class,
                instance_type,
                node_name,
            )
            return row["id"]

    async def mark_ready(self, *, node_id, last_heartbeat):
        await self.db.execute(
            """
            UPDATE compute_inventory
            SET
              state = 'ready',
              last_heartbeat = $2,
              updated_at = now()
            WHERE id = $1
              AND state = 'provisioning'
            """,
            node_id,
            last_heartbeat,
        )

    async def finalize_direct_node(
        self,
        *,
        node_id: UUID,
        provider_instance_id: str,
        hostname: str,
        gpu_total: int,
        vcpu_total: int,
        ram_gb_total: int,
        node_class: str,
        metadata: dict | None = None,
        expose_url: str | None = None,
        tx=None,
    ) -> bool:
        """Fill in a 'provisioning' placeholder with the details of a
        directly-provisioned (DePIN/k8s) node and mark it 'ready'.

        Only updates rows still in ``state='provisioning'``.  Returns ``True``
        if the row was updated, ``False`` if no row matched (unknown id, or the
        placeholder was already finalized/terminated/cancelled).  The caller
        (T3) should treat ``False`` as a cancellation signal and abort+deprovision
        rather than falsely marking the deploy RUNNING.

        Updates the row by id (the placeholder's sentinel provider_instance_id
        is replaced with the real one). Used by the direct-adapter provisioning
        path; never creates a new row. Pass ``tx`` to run inside a caller's
        transaction (mirrors ``mark_destroy_failed``).
        """
        node_id = uuid.UUID(node_id) if isinstance(node_id, str) else node_id
        q = """
            UPDATE compute_inventory
            SET provider_instance_id=$2, hostname=$3, gpu_total=$4,
                vcpu_total=$5, ram_gb_total=$6, node_class=$7,
                metadata=$8::jsonb, expose_url=$9, state='ready',
                last_heartbeat=now(), updated_at=now()
            WHERE id=$1 AND state='provisioning'
            RETURNING id
        """
        args = (
            node_id,
            provider_instance_id,
            hostname,
            gpu_total,
            vcpu_total,
            ram_gb_total,
            node_class,
            json.dumps(metadata or {}),
            expose_url,
        )
        if tx is not None:
            row = await tx.fetchval(q, *args)
        else:
            async with self.db.acquire() as conn:
                row = await conn.fetchval(q, *args)
        return row is not None

    async def update_heartbeat(self, *, node_id, last_heartbeat):
        await self.db.execute(
            """
            UPDATE compute_inventory
            SET
              last_heartbeat = $2,
              updated_at = now()
            WHERE id = $1
            """,
            node_id,
            last_heartbeat,
        )

    async def sync_node_deployments_endpoint(self, *, node_id, expose_url):
        """Sync endpoint URL to all deployments bound to this node.
        
        When a node's expose_url changes (e.g., on heartbeat or registration),
        update all active deployments bound to the node so their endpoint
        field reflects the current URL. This ensures the dashboard and
        routing layers have the correct endpoint for traffic.
        
        Handles both legacy (node_ids array) and modern (target_node_id)
        deployment bindings.
        
        Args:
            node_id: The UUID of the node whose deployments to update.
            expose_url: The endpoint URL to propagate to deployments.
        """
        if not expose_url:
            return
        
        async with self.db.acquire() as conn:
            await conn.execute(
                """
                UPDATE model_deployments
                SET endpoint = $1, updated_at = now()
                WHERE (node_ids @> ARRAY[$2]::uuid[] OR target_node_id = $2)
                  AND (endpoint IS NULL OR endpoint != $1)
                """,
                expose_url,
                node_id,
            )

    async def update_usage(
        self,
        *,
        node_id,
        gpu_allocated,
        vcpu_allocated,
        ram_gb_allocated,
        health_score,
    ):
        await self.db.execute(
            """
            UPDATE compute_inventory
            SET
              gpu_allocated=$2,
              vcpu_allocated=$3,
              ram_gb_allocated=$4,
              health_score=$5,
              updated_at=now()
            WHERE id=$1
            """,
            node_id,
            gpu_allocated,
            vcpu_allocated,
            ram_gb_allocated,
            health_score,
        )

    async def get_resource_requirement(self, pool_id: UUID):
        query = """
        SELECT
            gpu_total,
            vcpu_total,
            ram_gb_total
        FROM compute_inventory
        WHERE pool_id = $1
        """
        async with self.db.acquire() as conn:
            row = await conn.fetchrow(query, pool_id)
            if row:
                return {
                    "gpu_total": row["gpu_total"],
                    "vcpu_total": row["vcpu_total"],
                    "ram_gb_total": row["ram_gb_total"],
                }
            return None

    async def get_pool_by_id(self, pool_id: UUID):
        """Return all inventory nodes belonging to a pool."""
        query = """
        SELECT *
        FROM compute_inventory
        WHERE pool_id = $1
        """
        async with self.db.acquire() as conn:
            rows = await conn.fetch(query, pool_id)
            return [dict(r) for r in rows]

    async def get_node_by_id(self, node_id: UUID):
        query = """
        SELECT *
        FROM compute_inventory
        WHERE id = $1
        """
        async with self.db.acquire() as conn:
            row = await conn.fetchrow(query, node_id)
            if not row:
                return None
            data = dict(row)
            if data.get("metadata") and isinstance(data["metadata"], str):
                try:
                    data["metadata"] = json.loads(data["metadata"])
                except Exception:
                    pass
            return data

    async def mark_terminated(self, node_id: UUID):
        # Zero the stored resource counters on terminate so the scheduler's
        # capacity gate (allocate_gpu reads gpu_allocated) doesn't stay falsely
        # full if a teardown path flipped the bound deployment terminal without
        # an explicit release_gpu. (The dashboard now derives gpu_allocated live,
        # but the scheduler still reads this stored counter.)
        query = """
        UPDATE compute_inventory
        SET
            state = 'terminated',
            gpu_allocated = 0,
            vcpu_allocated = 0,
            ram_gb_allocated = 0,
            updated_at = now()
        WHERE id = $1
        """
        async with self.db.acquire() as conn:
            await conn.execute(query, node_id)

    async def mark_destroy_failed(self, node_id, reason: str, *, tx=None) -> None:
        """Record a pulumi-destroy failure on the inventory row WITHOUT
        flipping ``state`` to terminated.

        When the reconciler's CancelHandler runs ``pulumi destroy`` and it
        raises a *real* failure (not the idempotent "missing stack" case),
        the node must NOT silently show terminated while its EC2 keeps
        billing. We stamp two metadata flags — ``destroy_failed=true`` and
        ``destroy_error=<reason>`` — and leave the SQL ``state`` column
        untouched so the job can stay retryable and the dashboard can render
        a "teardown failed" banner. Mirrors the metadata shape written by
        ``aws_deprovision._mark_destroy_failed`` so existing greps/tests for
        ``destroy_failed`` keep working.

        Idempotent. Pass ``tx`` to run inside a caller's transaction.
        """
        q = """
            UPDATE compute_inventory
            SET metadata = COALESCE(metadata, '{}'::jsonb)
                           || jsonb_build_object(
                                  'destroy_failed', true,
                                  'destroy_error', $2::text
                              ),
                updated_at = now()
            WHERE id = $1
            """
        if tx is not None:
            await tx.execute(q, node_id, reason)
        else:
            async with self.db.acquire() as conn:
                await conn.execute(q, node_id, reason)

    async def recycle_node(self, node_id: UUID):
        query = """
        UPDATE compute_inventory
        SET
            state = 'ready',
            gpu_allocated = 0,
            vcpu_allocated = 0,
            ram_gb_allocated = 0,
            updated_at = now()
        WHERE id = $1
        """
        async with self.db.acquire() as conn:
            await conn.execute(query, node_id)

    async def get_deployments_for_node(self, node_id: UUID) -> list[UUID]:
        """Find all model deployments assigned to this node."""
        query = """
        SELECT deployment_id FROM model_deployments
        WHERE node_ids @> ARRAY[$1]::uuid[] OR target_node_id = $1
        """
        async with self.db.acquire() as conn:
            rows = await conn.fetch(query, node_id)
            return [row["deployment_id"] for row in rows]

    async def list_xds_nodes(self) -> list[dict]:
        """All non-terminated compute_inventory rows WITH active deployments.

        Returns entries in the format the xDS control plane expects:
          {id, advertise_url, pool_id, engine, model, healthy}
        One entry per (node, engine, model) triple — if a node has multiple
        deployments with different engines or models it will appear for
        each distinct combination. Nodes with NO active deployments are
        excluded (they cannot receive traffic and should not occupy clusters).
        """
        query = """
            SELECT i.id, i.pool_id, i.advertise_url, i.expose_url,
                   i.state, i.health_score, d.engine, d.model
              FROM compute_inventory i
              INNER JOIN LATERAL (
                SELECT DISTINCT md.engine,
                       COALESCE(NULLIF(md.inference_model, ''),
                                NULLIF(md.model_name, ''),
                                '__default__') AS model
                  FROM model_deployments md
                 WHERE (md.node_ids @> ARRAY[i.id] OR md.target_node_id = i.id)
                   AND md.state IN ('RUNNING','DEPLOYING','PENDING_NODE')
              ) d ON true
             WHERE i.state IS DISTINCT FROM 'terminated'
             ORDER BY i.id, d.engine, d.model
        """
        async with self.db.acquire() as conn:
            rows = await conn.fetch(query)
        result = []
        for r in rows:
            node_id = str(r["id"])
            pool_id = str(r["pool_id"]) if r.get("pool_id") else None
            advertise_url = r.get("advertise_url") or r.get("expose_url")
            if not advertise_url:
                continue
            healthy = r["state"] == "ready" and (r.get("health_score", 0) or 0) >= 50
            # engine and model now come from the INNER JOIN — never NULL
            engine = r.get("engine")  # No default — INNER JOIN guarantees a value
            model = r.get("model") or "__default__"
            result.append({
                "id": node_id,
                "advertise_url": advertise_url,
                "pool_id": pool_id,
                "engine": engine,
                "model": model,
                "healthy": healthy,
            })
        return result

    async def get_ready_nodes(self) -> list[dict]:
        """Poll DB for ready nodes with active deployments xDS needs.

        Returns every compute_inventory row in 'ready' state that has at
        least one active (RUNNING/DEPLOYING) deployment bound to it via
        either node_ids or target_node_id. Each (node, engine, model)
        triple is returned as a separate entry so a node serving multiple
        engines/models appears once per combination.

        Fields returned: id, advertise_url, expose_url, pool_id, engine,
        model, endpoint, healthy, last_heartbeat.
        """
        query = """
            SELECT i.id, i.pool_id, i.advertise_url, i.expose_url,
                   i.state, i.health_score, i.last_heartbeat,
                   d.engine, d.model, d.endpoint, d.deployment_id, d.deployment_state
              FROM compute_inventory i
              INNER JOIN LATERAL (
                SELECT md.engine, md.deployment_id, md.state AS deployment_state,
                       COALESCE(NULLIF(md.inference_model, ''),
                                NULLIF(md.model_name, ''),
                                '__default__') AS model,
                       md.endpoint
                  FROM model_deployments md
                 WHERE (md.node_ids @> ARRAY[i.id] OR md.target_node_id = i.id)
                   AND md.state IN ('RUNNING', 'DEPLOYING')
              ) d ON true
             WHERE i.state = 'ready'
               AND (i.advertise_url IS NOT NULL OR i.expose_url IS NOT NULL)
               AND i.last_heartbeat IS NOT NULL
               AND i.last_heartbeat > now() - INTERVAL '5 minutes'
             ORDER BY i.id, d.engine, d.model, d.deployment_id
        """
        async with self.db.acquire() as conn:
            rows = await conn.fetch(query)
        result = []
        for r in rows:
            healthy = (r.get("health_score", 0) or 0) >= 50
            url = r.get("advertise_url") or r.get("expose_url")
            result.append({
                "id": str(r["id"]),
                "advertise_url": url,
                "expose_url": r.get("expose_url"),
                "pool_id": str(r["pool_id"]) if r.get("pool_id") else None,
                "engine": r["engine"],
                "model": r["model"] or "__default__",
                "endpoint": r.get("endpoint"),
                "deployment_id": str(r["deployment_id"]),
                "deployment_state": r["deployment_state"],
                "healthy": healthy,
                "last_heartbeat": r["last_heartbeat"].isoformat() if r["last_heartbeat"] else None,
            })
        return result

    async def list_nodes_by_provider(
        self, provider: str, *, limit: int = 200, offset: int = 0
    ) -> list[dict]:
        """List nodes for a specific provider with pagination."""
        query = """
        SELECT
            id,
            pool_id,
            provider,
            provider_instance_id,
            hostname,
            gpu_total,
            gpu_allocated,
            vcpu_total,
            vcpu_allocated,
            ram_gb_total,
            ram_gb_allocated,
            state,
            health_score,
            expose_url,
            last_heartbeat,
            created_at,
            updated_at
        FROM compute_inventory
        WHERE provider = $1
        ORDER BY created_at DESC
        LIMIT $2 OFFSET $3
        """
        async with self.db.acquire() as conn:
            rows = await conn.fetch(query, provider, limit, offset)
            return [dict(row) for row in rows]

    async def allocate_gpu(
        self,
        node_id: UUID,
        count: int,
        *,
        tx=None,
    ) -> bool:
        """Atomically increment gpu_allocated by `count` iff capacity allows.

        Returns True on success, False on capacity exhaustion. Concurrent
        allocate_gpu calls on the same node racing for the last slot will
        see exactly one winner.

        Allowed states: 'ready' (warm bind) and 'provisioning' (co-wait
        on a placeholder that hasn't booted yet). Nodes flagged
        metadata.terminating=true are excluded.

        Pass `tx` to run inside a caller's transaction (so the row lock
        lives until the caller commits).
        """
        q = """
            UPDATE compute_inventory
               SET gpu_allocated = gpu_allocated + $2
             WHERE id = $1
               AND state IN ('ready', 'provisioning')
               AND (metadata->>'terminating') IS DISTINCT FROM 'true'
               AND gpu_allocated + $2 <= gpu_total
          RETURNING 1
            """
        if tx is not None:
            row = await tx.fetchrow(q, node_id, count)
        else:
            async with self.db.acquire() as conn:
                row = await conn.fetchrow(q, node_id, count)
        return row is not None

    async def release_gpu(
        self,
        node_id: UUID,
        count: int,
        *,
        tx=None,
    ) -> ReleaseResult:
        """Decrement gpu_allocated and signal whether the node should be
        destroyed (last reference released AND no PENDING_NODE/DEPLOYING/
        RUNNING deploys still target it).

        UPDATE + EXISTS run in one CTE so both reads come from a single
        snapshot — eliminates the race where a deploy is inserted between
        the decrement and the destroy check.

        Pass `tx` to run inside a caller's transaction.
        """
        q = """
            WITH dec AS (
              UPDATE compute_inventory
                 SET gpu_allocated = gpu_allocated - $2
               WHERE id = $1
                 AND gpu_allocated >= $2
              RETURNING gpu_allocated
            )
            SELECT
              (SELECT gpu_allocated FROM dec) AS new_alloc,
              NOT EXISTS (
                SELECT 1 FROM model_deployments
                 WHERE target_node_id = $1
                   AND state IN ('PENDING_NODE','DEPLOYING','RUNNING')
              ) AS no_pending
            """
        if tx is not None:
            row = await tx.fetchrow(q, node_id, count)
        else:
            async with self.db.acquire() as conn:
                row = await conn.fetchrow(q, node_id, count)

        new_alloc = row["new_alloc"]
        if new_alloc is None:
            # Underflow defensive path.
            if tx is not None:
                cur = await tx.fetchval(
                    "SELECT gpu_allocated FROM compute_inventory WHERE id=$1",
                    node_id,
                )
            else:
                async with self.db.acquire() as conn:
                    cur = await conn.fetchval(
                        "SELECT gpu_allocated FROM compute_inventory WHERE id=$1",
                        node_id,
                    )
            logger.error(
                "refcount underflow: node=%s released=%d current=%s",
                node_id, count, cur,
            )
            return ReleaseResult(new_allocated=int(cur or 0),
                                  should_destroy=False)

        if new_alloc != 0:
            return ReleaseResult(new_allocated=new_alloc,
                                  should_destroy=False)
        return ReleaseResult(
            new_allocated=0,
            should_destroy=bool(row["no_pending"]),
        )

    async def purge_node(self, node_id, *, tx=None) -> None:
        """Hard-delete a node and ALL of its DB residue in one transaction.

        Today destroying an EC2 only SOFT-deletes the node (state set to
        'terminated'); the rows logically bound to it
        (``provisioning_jobs``, ``node_provisioning_events``,
        ``worker_bootstrap_tokens``, and bound ``model_deployments``)
        accumulate forever, because the inventory row is never hard-deleted.
        This is the authoritative cleanup that removes the lot.

        ``model_deployments.target_node_id`` is defined as
        ``ON DELETE NO ACTION`` (not a cascade), so any deployment row —
        whether active or already terminal — that still references this node
        will cause the step-5 ``DELETE FROM compute_inventory`` to raise a
        ``ForeignKeyViolationError``. Steps 1 and 1b clear those references
        before the inventory row is removed.

        Runs as ONE transaction (the caller's ``tx`` when supplied, else a
        freshly acquired connection + transaction) in this order:

          1. Fail+unbind any NON-terminal deployment still pointing at the
             node so it isn't left hanging on a node about to vanish.
          1b. Detach (NULL ``target_node_id`` only) any TERMINAL deployment
             still pointing at the node. Because ``model_deployments
             .target_node_id`` is ``ON DELETE NO ACTION``, even a terminal
             deployment's dangling reference blocks the step-5 hard-delete
             with a ForeignKeyViolationError. We deliberately do NOT touch
             the terminal deployment's state / endpoint / error_message:
             those record how it ended and must be preserved.
          2. DELETE node_provisioning_events (no FK on node_id — explicit
             delete required).
          3. DELETE worker_bootstrap_tokens (no FK on consumed_node_id —
             explicit delete required).
          4. DELETE provisioning_jobs (FK CASCADE on node_id, deleted
             explicitly so ordering is safe regardless of CASCADE).
          5. DELETE the compute_inventory row itself; the
             ``provisioning_jobs`` FK CASCADE has already been cleared by
             step 4. ``model_deployments`` references were nulled in steps
             1/1b (ON DELETE NO ACTION — no cascade fires).

        Idempotent and safe on a node with no residue / a nonexistent id —
        every statement is a no-op when nothing matches.

        Pass ``tx`` to run inside a caller's transaction.
        """

        async def _run(conn):
            await conn.execute(
                """
                UPDATE model_deployments
                   SET state = 'FAILED',
                       error_message = 'node deleted',
                       target_node_id = NULL,
                       endpoint = NULL
                 WHERE target_node_id = $1
                   AND state NOT IN ('TERMINATED', 'STOPPED', 'FAILED')
                """,
                node_id,
            )
            # Detach terminal deployments without altering their recorded
            # outcome, so the FK no longer pins the inventory row.
            await conn.execute(
                """
                UPDATE model_deployments
                   SET target_node_id = NULL
                 WHERE target_node_id = $1
                """,
                node_id,
            )
            await conn.execute(
                "DELETE FROM node_provisioning_events WHERE node_id = $1",
                node_id,
            )
            await conn.execute(
                "DELETE FROM worker_bootstrap_tokens WHERE consumed_node_id = $1",
                node_id,
            )
            await conn.execute(
                "DELETE FROM provisioning_jobs WHERE node_id = $1",
                node_id,
            )
            await conn.execute(
                "DELETE FROM compute_inventory WHERE id = $1",
                node_id,
            )

        if tx is not None:
            await _run(tx)
        else:
            async with self.db.acquire() as conn:
                async with conn.transaction():
                    await _run(conn)

    async def create_placeholder(
        self,
        *,
        pool_id: UUID,
        gpu_total: int,
        initial_alloc: int,
        agent_kind: str = "worker",
        tx=None,
    ) -> UUID:
        """Insert a state='provisioning' placeholder for a pool whose
        node hasn't booted yet.

        Pass `tx` so this insert lands in the caller's transaction (T7's
        deploy_model uses this to atomically pair ColdStart + placeholder
        insert).
        """
        node_id = uuid4()
        q = """
            INSERT INTO compute_inventory(
              id, pool_id, provider, provider_instance_id, hostname,
              node_name, agent_kind, gpu_total, gpu_allocated,
              vcpu_total, vcpu_allocated, ram_gb_total, ram_gb_allocated,
              state, metadata
            )
            VALUES (
              $1, $2,
              (SELECT provider FROM compute_pools WHERE id=$2),
              $3, '', $4, $5,
              $6, $7, 0, 0, 0, 0, 'provisioning', '{}'::jsonb
            )
            """
        args = (node_id, pool_id, f"placeholder:{node_id}",
                f"node-{node_id}", agent_kind, gpu_total, initial_alloc)
        if tx is not None:
            await tx.execute(q, *args)
        else:
            async with self.db.acquire() as conn:
                await conn.execute(q, *args)
        return node_id


# ---------------------------------------------------------------------------
# Worker-agent extensions (inferia-worker integration).
# ---------------------------------------------------------------------------


class DuplicateNodeError(Exception):
    """Raised by upsert_worker when (pool_id, node_name) is held by a row
    whose agent_kind is not 'worker'."""


async def _upsert_worker_impl(
    self, *, pool_id, node_name, advertise_url, allocatable, labels=None,
):
    """Upsert a (pool_id, node_name) row with agent_kind='worker'.

    Returns the row as a dict. Raises DuplicateNodeError if (pool_id,
    node_name) is held by a non-worker-kind row — those cannot be
    re-purposed in place.

    `labels` is a flat string→string dict (e.g. runtime_env / instance_id /
    region / availability_zone supplied by the worker's cloudenv probe).
    Stored in the `labels` jsonb column for filterable queries.
    """
    labels_json = __import__("json").dumps(labels or {})
    # Share the placer's pool lock for first registrations. Two boots with
    # different names must not both claim the last available slot.
    async with self.db.acquire() as conn, conn.transaction():
        pool = await conn.fetchrow(
            "SELECT max_nodes FROM compute_pools WHERE id=$1 AND is_active "
            "AND lifecycle_state='running' FOR NO KEY UPDATE", pool_id,
        )
        if not pool:
            raise DuplicateNodeError("Pool is unavailable for registration")
        existing = await conn.fetchrow(
            """
            SELECT id, pool_id, node_name, agent_kind, state, advertise_url
            FROM compute_inventory
            WHERE pool_id = $1 AND node_name = $2
            """,
            pool_id, node_name,
        )

        if existing and existing.get("agent_kind") not in (None, "worker"):
            raise DuplicateNodeError(
                f"{pool_id}/{node_name} is held by a non-worker node"
            )

        if pool["max_nodes"] is not None and (not existing or existing["state"] == "terminated"):
            count = await conn.fetchval(
                "SELECT count(*) FROM compute_inventory WHERE pool_id=$1 "
                "AND state IN ('ready','provisioning') "
                "AND (metadata->>'terminating') IS DISTINCT FROM 'true'", pool_id,
            )
            if count >= pool["max_nodes"]:
                raise DuplicateNodeError("Pool node limit reached")

        # 2. Upsert. Use INSERT ON CONFLICT (pool_id, node_name) WHERE
        #    agent_kind='worker' — the migration created a matching partial
        #    unique index for exactly this purpose.
        row = await conn.fetchrow(
            """
            INSERT INTO compute_inventory (
                pool_id, node_name, agent_kind, state,
                advertise_url, gpu_total, vcpu_total, ram_gb_total,
                provider, provider_instance_id, metadata, labels
            )
            VALUES ($1, $2, 'worker', 'provisioning', $3,
                    COALESCE(($4::jsonb ->> 'gpu')::int, 0),
                    COALESCE(($4::jsonb ->> 'cpu')::int, 0),
                    COALESCE(($4::jsonb ->> 'memory_gb')::int, 0),
                    (SELECT provider FROM compute_pools WHERE id=$1), $5, $4, $6::jsonb)
            ON CONFLICT (pool_id, node_name)
                WHERE agent_kind = 'worker' AND node_name IS NOT NULL
            DO UPDATE SET
                advertise_url = COALESCE(EXCLUDED.advertise_url, compute_inventory.advertise_url),
                metadata = EXCLUDED.metadata,
                labels = compute_inventory.labels || EXCLUDED.labels,
                -- Resource totals are refreshed only when the incoming
                -- payload actually reports a non-zero value. The
                -- /api/v1/nodes/add/worker route pre-creates a placeholder
                -- row with allocatable={} (so the dashboard shows the
                -- pending node immediately); the worker's later register
                -- call carries the real capacity probed by telemetry on
                -- the host. Without these COALESCE-on-non-zero updates,
                -- the placeholder's zeros would shadow the worker's real
                -- numbers and the scheduler would refuse to place any
                -- GPU/CPU/RAM workload onto the node.
                gpu_total = CASE WHEN EXCLUDED.gpu_total > 0
                                 THEN EXCLUDED.gpu_total
                                 ELSE compute_inventory.gpu_total END,
                vcpu_total = CASE WHEN EXCLUDED.vcpu_total > 0
                                  THEN EXCLUDED.vcpu_total
                                  ELSE compute_inventory.vcpu_total END,
                ram_gb_total = CASE WHEN EXCLUDED.ram_gb_total > 0
                                    THEN EXCLUDED.ram_gb_total
                                    ELSE compute_inventory.ram_gb_total END,
                updated_at = now()
            RETURNING id, pool_id, node_name, agent_kind, state, advertise_url
            """,
            pool_id, node_name, advertise_url,
            __import__("json").dumps(allocatable),
            f"worker-{pool_id}-{node_name}",
            labels_json,
        )
        return dict(row) if row else {}


async def _list_workers_impl(self, *, pool_id):
    """All agent_kind='worker' rows in the pool, ordered by created_at."""
    async with self.db.acquire() as conn:
        rows = await conn.fetch(
            """
            SELECT id, pool_id, node_name, agent_kind, state,
                   advertise_url, gpu_total, gpu_allocated,
                   vcpu_total, vcpu_allocated, ram_gb_total,
                   ram_gb_allocated, last_heartbeat, metadata,
                   created_at, updated_at
            FROM compute_inventory
            WHERE pool_id = $1 AND agent_kind = 'worker'
            ORDER BY created_at ASC
            """,
            pool_id,
        )
        return [dict(r) for r in rows]


async def _update_heartbeat_with_telemetry_impl(
    self, *, node_id, used, loaded_models, deploy_metrics=None, gpu_inventory=None,
):
    """Persist heartbeat fields specific to the worker protocol."""
    payload = __import__("json").dumps({
        "used": used,
        "loaded_models": loaded_models,
        "gpu_inventory": gpu_inventory or [],
    })
    # Per-deployment metrics stored separately under "deploy_metrics" key,
    # indexed by deployment_id so the getter can extract one deployment's data.
    dm_payload = None
    if deploy_metrics:
        dm_index: dict[str, dict] = {}
        for m in deploy_metrics:
            did = m.get("deployment_id")
            if did:
                dm_index[did] = m
        dm_payload = __import__("json").dumps({"deploy_metrics": dm_index})
    async with self.db.acquire() as conn:
        await conn.execute(
            """
            UPDATE compute_inventory
            SET
              last_heartbeat = now(),
              metadata = COALESCE(metadata, '{}'::jsonb) || $2::jsonb,
              updated_at = now()
            WHERE id = $1
            """,
            node_id, payload,
        )
        if dm_payload:
            await conn.execute(
                """
                UPDATE compute_inventory
                SET metadata = COALESCE(metadata, '{}'::jsonb) || $1::jsonb
                WHERE id = $2
                """,
                dm_payload, node_id,
            )


async def _get_deploy_metrics_impl(self, *, node_id, deployment_id):
    """Return the most recent deploy_metric for a specific deployment on a node."""
    async with self.db.acquire() as conn:
        row = await conn.fetchval(
            """
            SELECT metadata -> 'deploy_metrics' -> $1
            FROM compute_inventory
            WHERE id = $2
            """,
            deployment_id, node_id,
        )
    if row:
        return json.loads(row) if isinstance(row, str) else row
    return None


async def _mark_ready_worker_impl(self, *, node_id):
    """Transition a worker row from provisioning → ready. No-op otherwise."""
    async with self.db.acquire() as conn:
        await conn.execute(
            """
            UPDATE compute_inventory
            SET state = 'ready', updated_at = now()
            WHERE id = $1
              AND state = 'provisioning'
              AND agent_kind = 'worker'
            """,
            node_id,
        )


async def _mark_terminated_worker_impl(self, *, node_id):
    """Transition a node row (by id) to terminated. Idempotent.

    Used by the DELETE /v1/admin/workers/{id} revoke path. The row identity
    (``id``) is already unique and the route verified the row exists, so we
    terminate by id WITHOUT an ``agent_kind = 'worker'`` filter: a DePIN node
    registered with agent_kind='nosana'/'akash' must still flip to terminated
    after its external job is deprovisioned, otherwise the row is stranded
    'ready' even though its compute is gone.
    """
    async with self.db.acquire() as conn:
        await conn.execute(
            """
            UPDATE compute_inventory
            SET state = 'terminated',
                gpu_allocated = 0,
                vcpu_allocated = 0,
                ram_gb_allocated = 0,
                updated_at = now()
            WHERE id = $1
            """,
            node_id,
        )


async def _mark_deprovision_failed_worker_impl(self, *, node_id, reason=None):
    """Stamp ``metadata.deprovision_failed=true`` (+ optional reason) on a node
    whose DePIN ``adapter.deprovision_node`` raised during revoke.

    Mirrors ``mark_destroy_failed`` (the AWS pulumi-destroy analogue): the
    external (paid) job may still be running, so ops need a visible marker
    in addition to the ERROR log ``_deprovision_direct_node`` emits. The
    SQL ``state`` is left to the caller (which still marks terminated so the
    row isn't wedged). Idempotent.
    """
    async with self.db.acquire() as conn:
        await conn.execute(
            """
            UPDATE compute_inventory
            SET metadata = COALESCE(metadata, '{}'::jsonb)
                           || jsonb_build_object(
                                  'deprovision_failed', true,
                                  'deprovision_error', $2::text
                              ),
                updated_at = now()
            WHERE id = $1
            """,
            node_id,
            reason,
        )


# Attach the worker-agent methods to the existing repository class.
InventoryRepository.upsert_worker = _upsert_worker_impl
InventoryRepository.list_workers = _list_workers_impl
InventoryRepository.update_heartbeat_with_telemetry = (
    _update_heartbeat_with_telemetry_impl
)
InventoryRepository.get_deploy_metrics = _get_deploy_metrics_impl
InventoryRepository.mark_ready_worker = _mark_ready_worker_impl
InventoryRepository.mark_terminated_worker = _mark_terminated_worker_impl
InventoryRepository.mark_deprovision_failed_worker = (
    _mark_deprovision_failed_worker_impl
)


# ---------------------------------------------------------------------------
# Node-centric extensions.
# ---------------------------------------------------------------------------


class NodeNotFoundError(Exception):
    """Raised by set_labels / get_node when no inventory row matches the id."""


class NodeTerminatedError(Exception):
    """Raised when an operation is attempted on a terminated node."""


class LabelConflictError(Exception):
    """Raised by set_labels when the same key appears in both add and remove."""


_MAX_LABELS = 32
_MAX_KEY_LEN = 253
_MAX_VAL_LEN = 253


def _validate_labels(add: dict, remove: list[str]) -> None:
    overlap = set(add.keys()) & set(remove)
    if overlap:
        raise LabelConflictError(
            f"labels appear in both add and remove: {sorted(overlap)}"
        )
    if len(add) + len(remove) > _MAX_LABELS:
        raise ValueError(f"labels payload exceeds {_MAX_LABELS} entries")
    for k, v in add.items():
        if not isinstance(k, str) or not k or len(k) > _MAX_KEY_LEN:
            raise ValueError(f"label key length must be 1..{_MAX_KEY_LEN}: {k!r}")
        if not isinstance(v, str) or len(v) > _MAX_VAL_LEN:
            raise ValueError(f"label value length must be 0..{_MAX_VAL_LEN}: {v!r}")
        if any(ord(c) < 0x20 for c in k) or any(ord(c) < 0x20 for c in v):
            raise ValueError("label keys/values must not contain control characters")
    for k in remove:
        if not isinstance(k, str) or not k:
            raise ValueError(f"label remove entries must be non-empty strings: {k!r}")


async def _list_nodes_impl(self, *, org_id, selector=None):
    """All non-terminated compute_inventory rows attached to a pool owned by
    org_id, optionally filtered by a label selector (AND across keys)."""
    # Filter on owner_id only so we catch both canonical
    # owner_type='organization' rows and the legacy createpool path which
    # writes owner_type='user' with owner_id set to the org's UUID anyway.
    # gpu_allocated is DERIVED LIVE from the active deployments bound to the
    # node, NOT the stored compute_inventory.gpu_allocated counter. That stored
    # counter drifts upward whenever a teardown path marks a deployment FAILED /
    # a node terminated without calling release_gpu, which made the dashboard
    # under-report free GPUs (and falsely report a pool "at capacity"). Deriving
    # at read time is self-healing regardless of which path forgot to release.
    # (The stored counter is still the scheduler's atomic capacity gate in
    # allocate_gpu — untouched here; this only changes what the dashboard reads.)
    sql = (
        "SELECT i.id, i.pool_id, i.node_name, i.agent_kind, i.state,"
        "       i.advertise_url, i.expose_url, i.gpu_total,"
        "       COALESCE(("
        "         SELECT SUM(d.gpu_per_replica * d.replicas)"
        "           FROM model_deployments d"
        "          WHERE d.target_node_id = i.id"
        "            AND d.state IN ('PENDING_NODE','DEPLOYING','RUNNING')"
        "       ), 0) AS gpu_allocated,"
        "       i.vcpu_total, i.vcpu_allocated, i.ram_gb_total,"
        "       i.ram_gb_allocated, i.last_heartbeat, i.labels,"
        "       i.metadata, i.provider, i.provider_instance_id,"
        "       i.hostname, i.created_at, i.updated_at "
        "FROM compute_inventory i "
        "JOIN compute_pools p ON p.id = i.pool_id "
        # Match owner_id OR org_id: the legacy createpool path stores a user
        # id in owner_id while org_id holds the org UUID. Scoping on owner_id
        # alone hid a freshly-provisioned node from the dashboard ('the EC2
        # spins but doesn't show'). Matching either column surfaces it.
        "WHERE (p.owner_id = $1 OR p.org_id = $1) "
        "  AND i.state IS DISTINCT FROM 'terminated' "
    )
    args: list = [org_id]
    if selector:
        sql += " AND i.labels @> $2::jsonb "
        args.append(__import__("json").dumps(selector))
    sql += " ORDER BY i.created_at ASC"
    async with self.db.acquire() as conn:
        rows = await conn.fetch(sql, *args)
        return [dict(r) for r in rows]


async def _get_node_impl(self, *, node_id):
    async with self.db.acquire() as conn:
        row = await conn.fetchrow(
            """
            SELECT id, pool_id, node_name, agent_kind, state,
                   advertise_url, expose_url, gpu_total,
                   COALESCE((
                     SELECT SUM(d.gpu_per_replica * d.replicas)
                       FROM model_deployments d
                      WHERE d.target_node_id = compute_inventory.id
                        AND d.state IN ('PENDING_NODE','DEPLOYING','RUNNING')
                   ), 0) AS gpu_allocated,
                   vcpu_total, vcpu_allocated, ram_gb_total, ram_gb_allocated,
                   last_heartbeat, labels, metadata,
                   provider, provider_instance_id, created_at, updated_at
            FROM compute_inventory
            WHERE id = $1
            """,
            node_id,
        )
        return dict(row) if row else None


async def _set_labels_impl(self, *, node_id, add, remove):
    """Apply an add/remove patch to compute_inventory.labels."""
    _validate_labels(add, remove)
    async with self.db.acquire() as conn:
        existing = await conn.fetchrow(
            "SELECT id, labels, state FROM compute_inventory WHERE id = $1",
            node_id,
        )
        if not existing:
            raise NodeNotFoundError(f"node {node_id} not found")
        if existing.get("state") == "terminated":
            raise NodeTerminatedError(f"node {node_id} is terminated")
        # asyncpg returns jsonb as a string by default (no codec registered).
        # Decode before dict() so we don't trip "dictionary update sequence" on
        # the literal '{}' the DB column defaults to.
        current = existing.get("labels") or {}
        if isinstance(current, str):
            try:
                current = __import__("json").loads(current)
            except Exception:
                current = {}
        merged = dict(current)
        merged.update(add)
        for k in remove:
            merged.pop(k, None)
        row = await conn.fetchrow(
            """
            UPDATE compute_inventory
            SET labels = $2::jsonb,
                updated_at = now()
            WHERE id = $1
            RETURNING id, labels, state, pool_id, node_name, agent_kind,
                      advertise_url, gpu_total, gpu_allocated,
                      vcpu_total, vcpu_allocated, ram_gb_total, ram_gb_allocated,
                      last_heartbeat, provider
            """,
            node_id, __import__("json").dumps(merged),
        )
        return dict(row)


async def _soft_delete_node_impl(self, *, node_id):
    """Transition any inventory row to state='terminated'. Idempotent."""
    async with self.db.acquire() as conn:
        await conn.execute(
            """
            UPDATE compute_inventory
            SET state = 'terminated', updated_at = now()
            WHERE id = $1
            """,
            node_id,
        )


async def _mark_deprovision_failed_node_impl(self, *, node_id, reason=None):
    """Stamp ``metadata.deprovision_failed=true`` (+ optional reason) on a node
    whose DePIN ``adapter.deprovision_node`` raised during DELETE /nodes/{id}.

    Node-centric analogue of ``mark_deprovision_failed_worker`` (and of the
    AWS ``mark_destroy_failed``). The caller still soft-deletes the row; this
    just surfaces a POSSIBLE LEAKED external job alongside the ERROR log.
    Idempotent. Accepts node_id as str or UUID.
    """
    nid = uuid.UUID(node_id) if isinstance(node_id, str) else node_id
    async with self.db.acquire() as conn:
        await conn.execute(
            """
            UPDATE compute_inventory
            SET metadata = COALESCE(metadata, '{}'::jsonb)
                           || jsonb_build_object(
                                  'deprovision_failed', true,
                                  'deprovision_error', $2::text
                              ),
                updated_at = now()
            WHERE id = $1
            """,
            nid,
            reason,
        )


async def _list_deprovision_failed_nodes_impl(self):
    """Nodes whose external job may still be running because a deprovision
    call failed, with the pool credential needed to retry it."""
    async with self.db.acquire() as conn:
        rows = await conn.fetch(
            """
            SELECT ci.id, ci.provider::text AS provider, ci.provider_instance_id,
                   cp.provider_credential_name
            FROM compute_inventory ci
            LEFT JOIN compute_pools cp ON cp.id = ci.pool_id
            WHERE ci.metadata->>'deprovision_failed' = 'true'
            """
        )
    return [dict(r) for r in rows]


async def _clear_deprovision_failed_impl(self, *, node_id):
    nid = uuid.UUID(node_id) if isinstance(node_id, str) else node_id
    async with self.db.acquire() as conn:
        await conn.execute(
            """
            UPDATE compute_inventory
            SET metadata = metadata - 'deprovision_failed' - 'deprovision_error',
                updated_at = now()
            WHERE id = $1
            """,
            nid,
        )


async def _set_state_impl(self, *, node_id, state):
    """Set compute_inventory.state to an arbitrary node_state enum value.

    Used by the POST /provisioning/retry path (failed → provisioning) and
    the DELETE /nodes/{id} fallback path (terminal job → terminated).
    The caller is responsible for ensuring the value is a valid
    node_state enum member; invalid values surface as Postgres errors.
    Accepts node_id as either a str or a UUID for convenience.
    """
    nid = uuid.UUID(node_id) if isinstance(node_id, str) else node_id
    async with self.db.acquire() as conn:
        await conn.execute(
            """
            UPDATE compute_inventory
            SET state = $2, updated_at = now()
            WHERE id = $1
            """,
            nid, state,
        )


async def _mark_terminating_node_impl(self, *, node_id):
    """Mark a node as terminating ahead of an async destroy task.

    The node_state Postgres enum does NOT yet include 'terminating'
    (see global_schema.sql); rather than push a destructive migration
    we record the transition by stamping ``metadata.terminating=true``
    so the dashboard can render the in-flight state. The actual SQL
    enum still reads 'ready' or 'provisioning' until the destroy
    completes and ``soft_delete_node`` / the deprovision helper sets
    'terminated'. Idempotent.
    """
    async with self.db.acquire() as conn:
        await conn.execute(
            """
            UPDATE compute_inventory
            SET metadata = COALESCE(metadata, '{}'::jsonb)
                           || jsonb_build_object('terminating', true,
                                                 'terminating_at', now()::text),
                updated_at = now()
            WHERE id = $1
            """,
            node_id,
        )


async def _clear_terminating_node_impl(self, *, node_id):
    """Strip the ``terminating`` / ``terminating_at`` metadata flags from a
    node row.

    The inverse of :meth:`mark_terminating_node`. Used when a destroy that
    was *flagged* (``metadata.terminating='true'`` written ahead of the
    teardown) never actually went in flight — e.g. ``force_cancel`` raised
    and the destroy job was not enqueued. Without this the node would render
    "terminating" forever in the dashboard with no destroy actually running.
    The periodic reaper also re-arms the real teardown for such a node, but
    clearing the flag here avoids a misleading UI in the interim.

    Idempotent: a row with neither key set, or a nonexistent id, is a no-op.
    Accepts ``node_id`` as either a str or a UUID for convenience.
    """
    nid = uuid.UUID(node_id) if isinstance(node_id, str) else node_id
    async with self.db.acquire() as conn:
        await conn.execute(
            """
            UPDATE compute_inventory
            SET metadata = (COALESCE(metadata, '{}'::jsonb)
                            - 'terminating' - 'terminating_at'),
                updated_at = now()
            WHERE id = $1
            """,
            nid,
        )


InventoryRepository.list_nodes = _list_nodes_impl
InventoryRepository.get_node = _get_node_impl
InventoryRepository.set_labels = _set_labels_impl
InventoryRepository.soft_delete_node = _soft_delete_node_impl
InventoryRepository.mark_terminating_node = _mark_terminating_node_impl
InventoryRepository.clear_terminating_node = _clear_terminating_node_impl
InventoryRepository.set_state = _set_state_impl
InventoryRepository.mark_deprovision_failed_node = (
    _mark_deprovision_failed_node_impl
)
InventoryRepository.list_deprovision_failed_nodes = (
    _list_deprovision_failed_nodes_impl
)
InventoryRepository.clear_deprovision_failed = _clear_deprovision_failed_impl
