from uuid import UUID
from datetime import datetime, timedelta, timezone
import grpc
import logging
from orchestration.v1 import compute_pool_pb2, compute_pool_pb2_grpc


def _get_adapter(provider: str):
    """Lazy proxy for ``adapter_engine.registry.get_adapter``.

    Imported on demand so loading this module does not trigger the
    full Pulumi/boto3 chain. The behaviour is identical — same return
    type, same ``ValueError`` semantics — at the cost of one extra
    import on the first call.
    """
    from orchestration.provisioning.engine.registry import (
        get_adapter,
    )
    return get_adapter(provider)


# Backwards-compat alias for any caller that imports the symbol directly.
get_adapter = _get_adapter

logger = logging.getLogger(__name__)


class ComputePoolManagerService(compute_pool_pb2_grpc.ComputePoolManagerServicer):
    def __init__(self, repo, deployment_repo=None, controller=None):
        self.repo = repo
        self.deployment_repo = deployment_repo
        self.controller = controller

    async def RegisterPool(self, request, context):
        # Determine pool type based on provider capabilities
        adapter = None
        capabilities = None
        try:
            adapter = get_adapter(request.provider)
            capabilities = adapter.get_capabilities()
        except ValueError:
            await context.abort(grpc.StatusCode.INVALID_ARGUMENT, "Unknown or disabled compute provider")
            return

        pool_type = (
            "cluster" if capabilities and capabilities.supports_cluster_mode else "job"
        )

        # Check if pool already exists (to prevent long provisioning for a duplicate)
        existing_pools = await self.repo.list_pools(owner_id=request.owner_id)
        for p in existing_pools:
            if p["pool_name"] == request.pool_name and p["owner_type"] == request.owner_type:
                await context.abort(
                    grpc.StatusCode.ALREADY_EXISTS,
                    f"Pool '{request.pool_name}' already exists for this owner.",
                )
                return

        region_constraint = (
            list(request.region_constraint) if request.region_constraint else []
        )
        gpu_count = request.gpu_count if hasattr(request, "gpu_count") and request.gpu_count > 0 else 1

        pool_data = {
            "pool_name": request.pool_name,
            "owner_type": request.owner_type,
            "owner_id": request.owner_id,
            "provider": request.provider,
            "pool_type": pool_type,
            "allowed_gpu_types": list(request.allowed_gpu_types),
            "max_cost_per_hour": request.max_cost_per_hour,
            "is_dedicated": request.is_dedicated,
            "provider_pool_id": request.provider_pool_id,
            "scheduling_policy": (
                request.scheduling_policy_json or '{"strategy":"best_fit"}'
            ),
            "region_constraint": region_constraint,
            "gpu_count": gpu_count,
        }

        if request.provider_credential_name:
            credential_exists = await self.repo.credential_exists(
                request.provider, request.provider_credential_name
            )
            if not credential_exists:
                await context.abort(
                    grpc.StatusCode.FAILED_PRECONDITION,
                    f"Credential '{request.provider_credential_name}' not found or inactive for provider '{request.provider}'",
                )
                return
            pool_data["provider_credential_name"] = request.provider_credential_name

        # is_active=True means 'exists/not deleted' in this system
        pool_data["is_active"] = True
        pool_data["lifecycle_state"] = "running"

        try:
            pool_id = await self.repo.create_pool(pool_data)
        except Exception as e:
            if "UniqueViolationError" in type(e).__name__:
                await context.abort(
                    grpc.StatusCode.ALREADY_EXISTS,
                    f"Pool '{request.pool_name}' already exists for this owner.",
                )
                return
            raise e

        # Creating a pool is metadata only. Deployment owns provisioning.
        return compute_pool_pb2.PoolResponse(
            pool_id=str(pool_id),
            pool_name=request.pool_name,
            provider=request.provider,
            is_active=True,
        )

    async def UpdatePool(self, request, context):
        await self.repo.update_pool(
            UUID(request.pool_id),
            {
                "allowed_gpu_types": list(request.allowed_gpu_types),
                "max_cost_per_hour": request.max_cost_per_hour,
                "is_dedicated": request.is_dedicated,
            },
        )

        return compute_pool_pb2.PoolResponse(pool_id=request.pool_id, is_active=True)

    async def GetPool(self, request, context):
        row = await self.repo.get(UUID(request.pool_id))
        if not row:
            await context.abort(
                grpc.StatusCode.NOT_FOUND, f"Pool '{request.pool_id}' not found"
            )
            return

        return compute_pool_pb2.PoolResponse(
            pool_id=str(row["id"]),
            pool_name=row["pool_name"],
            provider=row["provider"],
            pool_type=row.get("pool_type", "job"),
            is_active=row["is_active"],
            owner_type=row["owner_type"],
            owner_id=row["owner_id"],
            allowed_gpu_types=row["allowed_gpu_types"] or [],
            max_cost_per_hour=row["max_cost_per_hour"],
            is_dedicated=row["is_dedicated"],
            scheduling_policy_json=row["scheduling_policy"] or "",
            provider_pool_id=row["provider_pool_id"] or "",
            provider_credential_name=row["provider_credential_name"] or "",
            cluster_id=row.get("cluster_id") or "",
            created_at=row["created_at"].isoformat() if row["created_at"] else "",
            updated_at=row["updated_at"].isoformat() if row["updated_at"] else "",
            gpu_count=row.get("gpu_count") or 1,
        )

    async def DeletePool(self, request, context):
        pool_id = UUID(request.pool_id)

        # Final delete is only allowed after explicit stop -> terminated lifecycle.
        pool = await self.repo.get(pool_id)
        if not pool:
            await context.abort(
                grpc.StatusCode.NOT_FOUND, f"Pool '{request.pool_id}' not found"
            )
            return

        lifecycle_state = pool.get("lifecycle_state") or "running"
        if lifecycle_state != "terminated":
            await context.abort(
                grpc.StatusCode.FAILED_PRECONDITION,
                f"Pool '{request.pool_id}' is '{lifecycle_state}'. Stop it first.",
            )
            return

        # Cascade cleanup: Delete/Terminate deployments in this pool
        if self.deployment_repo:
            try:
                deployments = await self.deployment_repo.list(pool_id=pool_id)
                for dep in deployments:
                    dep_id = dep["deployment_id"]
                    if dep["state"] in ("STOPPED", "TERMINATED", "FAILED", "PENDING"):
                        await self.deployment_repo.delete(dep_id)
                    elif self.controller:
                        try:
                            await self.controller.request_delete(dep_id)
                        except Exception:
                            pass
            except Exception as e:
                logger.error(
                    f"Error during deployment cascade cleanup for pool {pool_id}: {e}"
                )

        # AWS branch: route EC2 tear-down through the provisioning
        # reconciler. Each node owns its OWN node-scoped Pulumi stack
        # (``inferia-<node_id>``); ``force_cancel_pool`` flips every live
        # provisioning job in the pool to 'cancelling' so the reconciler's
        # CancelHandler destroys each of those stacks (and, post Task 2.3,
        # purges the DB rows + sweeps any orphaned EC2). The previous
        # direct-adapter path keyed teardown on a pool-scoped stack
        # (``inferia-pool-<pool_id>``) that never existed — ``pulumi
        # destroy`` swallowed "no stack named" as success, so every node's
        # real EC2 LEAKED while the pool row flipped to deleted. This is
        # the SAME mechanism the REST ``DELETE /deployment/pool/{id}`` and
        # ``DELETE /nodes/{id}`` routes use.
        if pool.get("provider") == "aws":
            db_pool = getattr(self.repo, "db", None)
            if db_pool is not None:
                # Lazy import keeps test discovery cheap and avoids dragging
                # the reconciler graph into unrelated unit tests.
                from orchestration.state_machine.jobs.repository import (
                    ProvisioningJobRepository,
                )
                jobs_repo = ProvisioningJobRepository(db_pool)
                try:
                    flipped = await jobs_repo.force_cancel_pool(pool_id=pool_id)
                    logger.info(
                        "force_cancel_pool flipped %s node job(s) to "
                        "'cancelling' for pool %s",
                        flipped, pool_id,
                    )
                except Exception as e:
                    # Don't block the pool soft-delete on a teardown-queue
                    # error; the reconciler/orphan-sweep is the backstop.
                    logger.error(
                        "force_cancel_pool failed during AWS pool delete "
                        "for pool %s: %s",
                        pool_id, e,
                    )

                # Flag every live node 'terminating' (mirrors the REST
                # ``DELETE /deployment/pool/{id}`` path's step 3). Without
                # this, a node whose destroy fails TERMINALLY on the gRPC
                # pool-delete path is invisible to the periodic
                # TerminationReaper, whose stuck-node query keys off
                # ``metadata->>'terminating'='true'`` (+ no live cancelling
                # job). Best-effort + AWS-only, consistent with the branch
                # above: a flagging error must not block the pool soft-delete.
                try:
                    from orchestration.repositories.inventory_repo import (
                        InventoryRepository,
                    )
                    inv_repo = InventoryRepository(db_pool)
                    nodes = await self.repo.list_pool_inventory(pool_id)
                    for node in nodes or []:
                        node_id = node["node_id"]
                        await inv_repo.mark_terminating_node(node_id=node_id)
                    logger.info(
                        "flagged %s node(s) 'terminating' for AWS pool %s",
                        len(nodes or []), pool_id,
                    )
                except Exception as e:
                    logger.error(
                        "marking pool nodes 'terminating' failed during AWS "
                        "pool delete for pool %s: %s",
                        pool_id, e,
                    )
            else:
                logger.warning(
                    "AWS pool %s deleted without reconciler routing: repo "
                    "has no db handle; cannot guarantee EC2 teardown",
                    pool_id,
                )

            # Mark the pool NON-FINAL 'terminating' (NOT 'terminated'): the
            # per-node EC2 destroys are async, so the pool row must outlive
            # this RPC. The reconciler's PHASE-2 finalizer hard-deletes the
            # compute_pools row + every pool-scoped DB row once the LAST node
            # is purged (zero residue). Keying the finalizer off 'terminating'
            # is what distinguishes "delete in flight" from "delete finished".
            # MUST run before soft_delete_pool — set_pool_lifecycle_state
            # guards on is_active=TRUE, which the soft-delete clears.
            try:
                await self.repo.set_pool_lifecycle_state(pool_id, "terminating")
            except Exception as e:
                logger.error(
                    "set_pool_lifecycle_state('terminating') failed for AWS "
                    "pool %s: %s; finalizer may not hard-delete the pool row",
                    pool_id, e,
                )

        await self.repo.soft_delete_pool(pool_id)

        # Empty / already-drained AWS pool: finalize NOW. The reconciler's
        # PHASE-2 finalizer (``_teardown_node`` → ``finalize_pool_delete``)
        # only fires off a per-node teardown EVENT. A pool with ZERO live nodes
        # — empty/never-provisioned, or the gRPC two-step stop→delete where the
        # prior StopPool already purged every node — produces NO such event, so
        # that pool would be stuck soft-deleted 'terminating' forever (DB
        # residue: the pool row + the UNIQUE(pool_name, owner_type, owner_id)
        # never freed; NO EC2 leak — there are no live nodes). So when no node
        # remains, run the finalizer right here instead of waiting for a
        # teardown that will never come. Best-effort: a failure leaves the pool
        # soft-deleted and a later node teardown still finalizes it (finalize is
        # idempotent, so a double-fire is a harmless no-op). AWS-only: only the
        # branch above set lifecycle='terminating', which the finalizer keys
        # off. No EC2 sweep here — there are no live nodes to reclaim.
        if pool.get("provider") == "aws":
            try:
                remaining = await self.repo.count_live_inventory(pool_id)
                if remaining == 0:
                    deleted = await self.repo.finalize_pool_delete(pool_id)
                    if deleted:
                        logger.info(
                            "DeletePool: AWS pool %s had zero live nodes; "
                            "finalized (hard-deleted) immediately", pool_id,
                        )
            except Exception as e:
                logger.warning(
                    "DeletePool: empty-pool finalize for %s failed "
                    "(best-effort; a later node teardown will finalize): %s",
                    pool_id, e,
                )

        return compute_pool_pb2.poolEmpty()

    async def BindProviderResource(self, request, context):
        await self.repo.bind_provider_resource(
            UUID(request.pool_id),
            UUID(request.provider_resource_id),
            request.priority or 100,
        )
        return compute_pool_pb2.poolEmpty()

    async def UnbindProviderResource(self, request, context):
        await self.repo.unbind_provider_resource(
            UUID(request.pool_id),
            UUID(request.provider_resource_id),
        )
        return compute_pool_pb2.poolEmpty()

    async def ListPoolInventory(self, request, context):
        def utcnow_naive():
            return datetime.now(timezone.utc).replace(tzinfo=None)

        pool_id = UUID(request.pool_id)
        rows = await self.repo.list_pool_inventory(pool_id)

        # Cluster-based pools don't have heartbeat agents, skip staleness check
        pool = await self.repo.get(pool_id)
        is_cluster_pool = pool and pool.get("pool_type") == "cluster"

        now = utcnow_naive()
        filtered_nodes = []
        for r in rows:
            if not is_cluster_pool:
                check_time = r["last_heartbeat"] or r["created_at"]
                if check_time:
                    hb = check_time
                    if hb.tzinfo is not None:
                        hb = hb.replace(tzinfo=None)

                    if (now - hb) > timedelta(minutes=2):
                        continue

            if r["state"] == "terminated":
                continue

            filtered_nodes.append(
                compute_pool_pb2.InventoryNode(
                    node_id=str(r["node_id"]),
                    provider=r["provider"],
                    state=r["state"],
                    gpu_total=r["gpu_total"] or 0,
                    gpu_allocated=r["gpu_allocated"] or 0,
                    vcpu_total=r["vcpu_total"] or 0,
                    vcpu_allocated=r["vcpu_allocated"] or 0,
                    expose_url=r["expose_url"] or "",
                )
            )

        return compute_pool_pb2.ListPoolInventoryResponse(nodes=filtered_nodes)

    async def ListPools(self, request, context):
        rows = await self.repo.list_pools(owner_id=request.owner_id or None)

        return compute_pool_pb2.ListPoolsResponse(
            pools=[
                compute_pool_pb2.PoolResponse(
                    pool_id=str(row["id"]),
                    pool_name=row["pool_name"],
                    provider=row["provider"],
                    pool_type=row.get("pool_type", "job"),
                    is_active=row["is_active"],
                    owner_type=row["owner_type"],
                    owner_id=row["owner_id"],
                    allowed_gpu_types=row["allowed_gpu_types"] or [],
                    max_cost_per_hour=row["max_cost_per_hour"],
                    is_dedicated=row["is_dedicated"],
                    scheduling_policy_json=row["scheduling_policy"] or "",
                    provider_pool_id=row["provider_pool_id"] or "",
                    provider_credential_name=row["provider_credential_name"] or "",
                    cluster_id=row.get("cluster_id") or "",
                    created_at=row["created_at"].isoformat()
                    if row["created_at"]
                    else "",
                    updated_at=row["updated_at"].isoformat()
                    if row["updated_at"]
                    else "",
                    gpu_count=row.get("gpu_count") or 1,
                )
                for row in rows
            ]
        )
