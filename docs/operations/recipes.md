# Approve a model for a pool

A recipe connects a specific pool to a model release and its serving settings. The infrastructure team owns the catalog. A model operator selects an approved entry, reviews it, names the deployment and tests it. A customer or distributor gets a published model name and a scoped key. Neither needs access to the controller.

For a first walkthrough, the [private lab](simulation.md#interactive-preview) sets up a pool, an echo service and its recipe. On a real installation the list starts empty. That prevents an installation from downloading arbitrary weights or committing GPUs before the site owner selects a model.

## Prepare one entry

1. [Attach compute](enterprise.md#3-connect-capacity-once). Open **New deployment → Deploy a recipe**, select the pool and copy its ID. Use the provider ID from the [pool API](../../src/orchestration/API.md), including the site's own ID for a named worker group.
2. Choose a release. Record the model repository, exact revision, license, serving image digest, expected traffic, quality checks and latency limits. Restrict each pool to the hardware on which the release was tested. A pool's declared GPU count cannot establish memory fit or current availability.
3. Upgrade workers to the build from this checkout before using pinned releases. Older workers may ignore the revision. Keep the adapter and image versions fixed across validation and production.
4. Make a private candidate file. Replace the example IDs and values below. This example illustrates the format and carries no performance claim.

```json
{
  "version": 1,
  "recipes": [{
    "id": "support-01",
    "name": "Support chat",
    "pool_id": "126f75c2-692b-4b30-b4b4-82370c751ebb",
    "provider": "worker",
    "source": "weights",
    "model": "example/support",
    "revision": "0123456789abcdef0123456789abcdef01234567",
    "model_type": "inference",
    "engine": "vllm",
    "gpu_per_replica": 1,
    "settings": {
      "max_model_len": 4096,
      "max_num_seqs": 32,
      "max_num_batched_tokens": 4096,
      "gpu_memory_utilization": 0.85,
      "enable_prefix_caching": true
    }
  }]
}
```

| Source | What the approval controls |
| --- | --- |
| `weights` | vLLM on compatible workers and Kubernetes. Requires a full 40-character lowercase model commit. The worker passes the same revision for model, tokenizer and code. Preserve the default precision until the target GPUs have been tested. Use `hf_token_name` for an active named credential, never the credential itself. |
| `endpoint` | A [managed service](control-plane.md#4-admit-traffic). Its operator controls the runtime, release, available capacity and scaling. Validate the upstream release independently. The adapter checks the served model ID. |
| `release` | An adapter-specific release, such as a separately managed image or video runtime. The revision is a site label. Verify the actual weights and container digest through that runtime before use. No vLLM weight pin is implied. |

Only use a runtime the selected adapter implements. Check the [Kubernetes example](kubernetes.md#3-turn-on-queue-aware-autoscaling) for optional scaling targets. A machine image ID is required for EC2 vLLM provisioning. The recipe file accepts typed settings. It cannot set arbitrary commands or environment variables. Network controls and the serving image remain site responsibilities.

## Test and publish

Run these checks in an installed InferiaLLM environment. Use a staging pool with the same hardware and repeat the checks after choosing the production pool. The pool ID is part of the digest.

```sh
python -m orchestration.recipes.approved candidates.json
```

This prints each pool, recipe ID and digest after validating the file structure. Compare candidate settings under the same [benchmark conditions](tuning.md). Use each printed digest for the benchmark label. The comparator can prepare a proposal from the measured winner. Keep the raw results with the change request. Review any evidence text because it is visible to operators and can also be supplied manually.

For **Compose**, validate the reviewed file, then replace `deploy/recipes/approved.json` atomically on the host. The directory is mounted read-only at `/etc/inferia/recipes`. For **Kubernetes**, follow the [site configuration procedure](control-plane.md). For a standalone install, set `INFERIA_DEPLOYMENT_RECIPES_FILE` on the controller to the absolute file path. Give its service account read access only. Restrict writes to the infrastructure team. A digest detects changes after review. Anyone with write access to this file can approve a different recipe.

When the variable is configured, raw pool launches and in-place updates are refused. The controller reads the catalog for review, checks the organization and pool, and verifies the digest again before placement. An invalid or missing file blocks new launches. A removed recipe prevents restarting its stopped deployments. Existing running deployments continue to serve. Before enabling enforcement on a legacy system, replace old deployments using reviewed recipes. The old pool API remains available on unconfigured installations. A separately registered external endpoint has its own network controls.

## Roll out and recover

Open **Deployments → New deployment**, choose the pool and recipe, review the details, then enter a unique name. After it reaches **Running**, verify a known prompt, a streamed response and usage. Check the recipe identifier under deployment settings. Test a small share of traffic, compare error and latency targets, then increase traffic in steps.

Keep the previous recipe and deployment available throughout the change. To roll back, return traffic to the previous deployment, confirm usage and balances, then drain the new version. Retire the old approval only after the rollback window has closed.
