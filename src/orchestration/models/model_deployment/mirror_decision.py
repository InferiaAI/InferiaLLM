"""Per-deploy decision: fetch the model from the CP mirror or from origin.

The control plane owns the cache state and pre-warms on every deploy, so at
load-spec build time it knows whether it has the model (cached) or is fetching
it (downloading/pending). In those cases it points the worker at its mirror;
otherwise (error/absent) the worker pulls from origin.
"""
from __future__ import annotations

from urllib.parse import urlparse

from orchestration.messaging.uri_validation import validate_hf_revision
from orchestration.models.model_cache import deps as cache_deps
from orchestration.models.model_cache.repo import manifest_files
from orchestration.models.model_deployment.artifacts import HF_RECIPES, transformer_snapshot_error
from orchestration.models.model_deployment.vllm_settings import VLLM_ENGINES, revision_from

_MIRROR_STATES = ("cached", "downloading", "pending")
# Recipes whose weights come through the CP cache; anything else loads its own.
MIRRORED_RECIPES = HF_RECIPES + ("ollama",)


def derive_cache_key(recipe: str, artifact_uri: str, revision: str | None = None) -> tuple[str, str, str]:
    """Map (recipe, artifact_uri) -> (source, model_id, revision) — the SAME
    natural key the deploy pre-warm uses (deployment_server.deploy_model).

    The recipe is normalised here so every caller agrees on the key; an engine
    sent as ``Ollama`` otherwise fell through to the ``hf`` branch below.
    """
    recipe = (recipe or "").lower()
    raw = str(artifact_uri).split("://", 1)[-1]  # strip any scheme
    if recipe == "ollama":
        name, _, tag = raw.partition(":")
        return ("ollama", name, tag or "latest")
    return ("hf", raw, "main" if revision is None else validate_hf_revision(revision))


def choose_fetch_source(cache_row: dict | None) -> str:
    """'mirror' if the CP has the model or is fetching it; else 'origin'."""
    if cache_row and cache_row.get("status") in _MIRROR_STATES:
        return "mirror"
    return "origin"


def apply_mirror_to_spec(
    spec: dict, *, recipe: str, mirror_base: str, pool_id=None,
) -> None:
    """Inject mirror coordinates into a load spec (mutates in place).

    HF engines: set env HF_ENDPOINT=<base>/hf so huggingface_hub (inside the
    vLLM/TEI container) pulls through the CP. Ollama: rewrite artifact_uri to a
    host-prefixed ref so `ollama pull` hits the CP /v2 registry mirror.
    """
    recipe = (recipe or "").lower()
    base = mirror_base.rstrip("/")
    if recipe in HF_RECIPES:
        env = spec.setdefault("env", {})
        env["HF_ENDPOINT"] = base + "/hf"
        # huggingface_hub sends HF_TOKEN as the bearer to HF_ENDPOINT; the
        # mirror wants this pool's token. The CP fetches from HF with its own
        # token, so the engine needs no HF credential of its own here.
        from orchestration.config import settings

        if pool_id and settings.internal_api_key:
            from common import mirror_token

            env["HF_TOKEN"] = mirror_token.make(str(pool_id), settings.internal_api_key)
    elif recipe == "ollama":
        parsed = urlparse(base)
        host = parsed.netloc or base.split("://", 1)[-1].split("/", 1)[0]
        raw = str(spec["model"]["artifact_uri"]).split("://", 1)[-1]
        ref = f"{host}/{raw}" if "/" in raw else f"{host}/library/{raw}"
        # Keep an http:// scheme: the worker's validateArtifactURI only accepts
        # known schemes (s3/gs/hf/http/https/oci) and rejects a bare ref;
        # stripScheme() removes it again before `ollama pull`, leaving the bare
        # host/name:tag ollama needs (it derives the registry from the host).
        spec["model"]["artifact_uri"] = f"http://{ref}"
        # ollama serves the model under the pulled (host-prefixed) ref, but
        # inference sends the bare model id. Pass the bare name so the worker
        # re-tags (ollama cp) the pulled mirror ref to it -> inference resolves.
        spec.setdefault("env", {})["INFERIA_OLLAMA_SERVED_NAME"] = raw


async def blocking_uncached_model(
    *, recipe: str, artifact_uri: str | None, cache_repo, cache_paths=None,
    revision: str | None = None,
) -> str | None:
    """The model id a no-egress deploy cannot load, or None if it can.

    The status test is the same ``choose_fetch_source`` the load spec uses, so
    the gate never refuses what the mirror would have served. A row can read
    ``cached`` after eviction removed its files, so a settled row is also
    checked against the disk.
    """
    if cache_deps.egress_allowed():
        return None
    if not artifact_uri or (recipe or "").lower() not in MIRRORED_RECIPES:
        return None
    source, model_id, revision = derive_cache_key(recipe, str(artifact_uri), revision)
    if cache_repo is None:
        return model_id if source == "hf" and revision != "main" else None
    row = await cache_repo.get_by_key(
        source=source, model_id=model_id, revision=revision,
    )
    if choose_fetch_source(row) != "mirror":
        return model_id
    # Offline Hugging Face requests use the recorded commit and file manifest.
    if source == "hf" and row.get("status") == "cached":
        commit = row.get("commit_sha")
        if not commit or (revision != "main" and commit != revision):
            return model_id
        if revision != "main" and recipe.lower() == "vllm":
            if transformer_snapshot_error(manifest_files(row)):
                return model_id
    # A download in flight has not written its files yet.
    if (
        cache_paths is not None
        and row.get("status") == "cached"
        and not cache_paths.files_present(source, model_id, revision)
    ):
        return model_id
    return None


async def resolve_and_apply_mirror(
    spec: dict, *, recipe: str, artifact_uri: str, mirror_base: str, cache_repo,
    provider: str | None = None, pool_id=None,
) -> None:
    """Look up the CP cache row and inject mirror coords iff the CP has/IS-getting
    the model. No-op when mirror_base is blank (dormant), cache_repo is None, or
    ``provider`` is a public-cloud provider that fetches weights from origin
    directly (its VMs reach huggingface.co, so routing through the CP mirror is
    pointless and may be unreachable when the CP sits behind a tunnel)."""
    if not mirror_base or cache_repo is None:
        return
    # Public-cloud providers (aws/gcp/azure) pull from origin directly — never
    # inject the CP mirror for them. Lazy import: registry pulls in every
    # provider adapter, so importing it at module load would be heavy and risk
    # an import cycle through the deployment modules that import this one.
    # With no egress those same VMs cannot reach origin either, so the
    # mirror is the only source and the preference is ignored.
    if provider is not None and cache_deps.egress_allowed():
        from orchestration.provisioning.engine.registry import (
            provider_prefers_origin_model_fetch,
        )
        if provider_prefers_origin_model_fetch(provider):
            return
    # Direct Kubernetes metadata carries the revision at top level. Worker
    # load specs place it in config. Both must address the same cache row.
    pin = revision_from(spec) if (recipe or "").lower() in VLLM_ENGINES else None
    source, model_id, revision = derive_cache_key(recipe, artifact_uri, pin)
    try:
        row = await cache_repo.get_by_key(source=source, model_id=model_id, revision=revision)
    except Exception:
        row = None  # cache lookup failure -> behave as 'origin' (never block deploy)
    if pin and row and row.get("status") == "cached" and row.get("commit_sha") != pin:
        return
    if choose_fetch_source(row) == "mirror":
        apply_mirror_to_spec(spec, recipe=recipe, mirror_base=mirror_base, pool_id=pool_id)
