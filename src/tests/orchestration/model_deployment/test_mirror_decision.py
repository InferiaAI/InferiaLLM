from unittest.mock import AsyncMock

import pytest
from orchestration.models.model_cache import deps as cache_deps
from orchestration.models.model_deployment.mirror_decision import (
    derive_cache_key, choose_fetch_source, apply_mirror_to_spec,
    resolve_and_apply_mirror, blocking_uncached_model,
)


@pytest.mark.asyncio
@pytest.mark.parametrize("worker", [True, False])
@pytest.mark.parametrize("cached", [None, "b" * 40, "a" * 40])
async def test_only_the_pinned_commit_can_supply_an_offline_deployment(monkeypatch, worker, cached):
    monkeypatch.setattr(cache_deps, "egress_allowed", lambda: False)
    sha = "a" * 40
    spec = {"config": {"revision": sha}} if worker else {"revision": sha}
    repo = AsyncMock()
    repo.get_by_key.return_value = {
        "status": "cached", "commit_sha": cached,
        "file_meta": {"config.json": {}, "model.safetensors": {}},
    }
    request = dict(recipe="vllm", artifact_uri="hf://org/m", cache_repo=repo)
    assert derive_cache_key("vllm", "hf://org/m", sha) == ("hf", "org/m", sha)
    blocked = await blocking_uncached_model(**request, revision=sha)
    assert blocked == (None if cached == sha else "org/m")
    await resolve_and_apply_mirror(spec, **request, mirror_base="https://cp")
    assert ("HF_ENDPOINT" in spec.get("env", {})) is (cached == sha)
    assert repo.get_by_key.await_count == 2
    for call in repo.get_by_key.await_args_list:
        assert call.kwargs == {"source": "hf", "model_id": "org/m", "revision": sha}


@pytest.mark.asyncio
@pytest.mark.parametrize("files, blocked", [
    ('{"config.json": {}, "pytorch_model.bin": {}}', None),
    ({"config.json": {}, "model-00001-of-00002.safetensors": {}}, "org/m"),
    ({"config.json": {}, "model.gguf": {}}, "org/m"),
    ("[]", "org/m"),
    (None, "org/m"),
])
async def test_offline_pinned_weights_need_a_complete_manifest(monkeypatch, files, blocked):
    monkeypatch.setattr(cache_deps, "egress_allowed", lambda: False)
    repo = AsyncMock()
    sha = "a" * 40
    repo.get_by_key.return_value = {"status": "cached", "commit_sha": sha, "file_meta": files}
    assert await blocking_uncached_model(
        recipe="vllm", artifact_uri="hf://org/m", cache_repo=repo, revision=sha
    ) == blocked


def test_derive_cache_key_hf():
    assert derive_cache_key("vllm", "hf://Qwen/Qwen3-0.6B") == ("hf", "Qwen/Qwen3-0.6B", "main")
    assert derive_cache_key("tei", "Qwen/Qwen3-0.6B") == ("hf", "Qwen/Qwen3-0.6B", "main")


def test_derive_cache_key_ollama():
    assert derive_cache_key("ollama", "hf://gemma3:4b") == ("ollama", "gemma3", "4b")
    assert derive_cache_key("ollama", "gemma3") == ("ollama", "gemma3", "latest")
    assert derive_cache_key("ollama", "ns/m:tag") == ("ollama", "ns/m", "tag")


@pytest.mark.parametrize("status,expected", [
    ("cached", "mirror"), ("downloading", "mirror"), ("pending", "mirror"),
    ("error", "origin"), (None, "origin"),
])
def test_choose_fetch_source(status, expected):
    row = {"status": status} if status else None
    assert choose_fetch_source(row) == expected


def test_apply_mirror_hf_sets_endpoint():
    spec = {"recipe": "vllm", "model": {"artifact_uri": "hf://org/m"}, "env": {}}
    apply_mirror_to_spec(spec, recipe="vllm", mirror_base="https://cp.example/")
    assert spec["env"]["HF_ENDPOINT"] == "https://cp.example/hf"
    assert spec["model"]["artifact_uri"] == "hf://org/m"  # unchanged


def test_apply_mirror_ollama_rewrites_ref():
    spec = {"recipe": "ollama", "model": {"artifact_uri": "hf://gemma3:4b"}, "env": {}}
    apply_mirror_to_spec(spec, recipe="ollama", mirror_base="https://cp.example")
    # http:// scheme so the worker's validateArtifactURI accepts it; stripScheme
    # drops it before `ollama pull`.
    assert spec["model"]["artifact_uri"] == "http://cp.example/library/gemma3:4b"
    # The bare served name is passed so the worker re-tags after pull.
    assert spec["env"]["INFERIA_OLLAMA_SERVED_NAME"] == "gemma3:4b"
    spec2 = {"recipe": "ollama", "model": {"artifact_uri": "ns/m:tag"}, "env": {}}
    apply_mirror_to_spec(spec2, recipe="ollama", mirror_base="https://cp.example")
    assert spec2["model"]["artifact_uri"] == "http://cp.example/ns/m:tag"


def test_apply_mirror_infinity_recipe():
    spec = {"recipe": "infinity", "model": {"artifact_uri": "hf://org/m"}, "env": {}}
    apply_mirror_to_spec(spec, recipe="infinity", mirror_base="https://cp")
    assert spec["env"]["HF_ENDPOINT"] == "https://cp/hf"


def test_apply_mirror_path_suffixed_base_single_port():
    """When INFERIA_MODEL_MIRROR_BASE carries a path (e.g. https://h.example/api
    in single-port mode), HF_ENDPOINT must keep the full base+/hf, but the
    ollama registry host must be the origin (h.example) — NOT h.example/api —
    so that `ollama pull` hits /v2 at root, not /v2/api/..."""
    # HF branch: base+/hf preserved (no change expected)
    spec_hf = {"recipe": "vllm", "model": {"artifact_uri": "hf://org/m"}, "env": {}}
    apply_mirror_to_spec(spec_hf, recipe="vllm", mirror_base="https://h.example/api")
    assert spec_hf["env"]["HF_ENDPOINT"] == "https://h.example/api/hf"

    # Ollama branch: artifact_uri host must be h.example (origin netloc), no /api
    spec_ol = {"recipe": "ollama", "model": {"artifact_uri": "gemma3:4b"}, "env": {}}
    apply_mirror_to_spec(spec_ol, recipe="ollama", mirror_base="https://h.example/api")
    uri = spec_ol["model"]["artifact_uri"]
    # host component must not include the /api path segment
    assert "h.example/api" not in uri, f"path leaked into ollama host: {uri!r}"
    assert uri.startswith("http://h.example/"), f"wrong host in ollama uri: {uri!r}"
    assert "library/gemma3:4b" in uri, f"model ref missing: {uri!r}"
    assert spec_ol["env"]["INFERIA_OLLAMA_SERVED_NAME"] == "gemma3:4b"

    # Bare base (no path): existing behaviour must be unchanged
    spec_bare = {"recipe": "ollama", "model": {"artifact_uri": "gemma3:4b"}, "env": {}}
    apply_mirror_to_spec(spec_bare, recipe="ollama", mirror_base="https://cp.example")
    assert spec_bare["model"]["artifact_uri"] == "http://cp.example/library/gemma3:4b"


class _FakeRepo:
    def __init__(self, row): self._row = row
    async def get_by_key(self, *, source, model_id, revision): return self._row


class _ErrorRepo:
    async def get_by_key(self, *, source, model_id, revision):
        raise ConnectionError("db down")


@pytest.mark.asyncio
async def test_resolve_applies_when_cached():
    spec = {"recipe": "vllm", "model": {"artifact_uri": "hf://org/m"}, "env": {}}
    await resolve_and_apply_mirror(spec, recipe="vllm", artifact_uri="hf://org/m",
                                   mirror_base="https://cp", cache_repo=_FakeRepo({"status": "cached"}))
    assert spec["env"]["HF_ENDPOINT"] == "https://cp/hf"


@pytest.mark.asyncio
async def test_resolve_skips_when_error():
    spec = {"recipe": "vllm", "model": {"artifact_uri": "hf://org/m"}, "env": {}}
    await resolve_and_apply_mirror(spec, recipe="vllm", artifact_uri="hf://org/m",
                                   mirror_base="https://cp", cache_repo=_FakeRepo({"status": "error"}))
    assert "HF_ENDPOINT" not in spec["env"]


@pytest.mark.asyncio
async def test_resolve_noop_when_base_blank():
    spec = {"recipe": "vllm", "model": {"artifact_uri": "hf://org/m"}, "env": {}}
    await resolve_and_apply_mirror(spec, recipe="vllm", artifact_uri="hf://org/m",
                                   mirror_base="", cache_repo=_FakeRepo({"status": "cached"}))
    assert "HF_ENDPOINT" not in spec["env"]


@pytest.mark.asyncio
async def test_resolve_noop_when_cache_repo_none():
    spec = {"recipe": "vllm", "model": {"artifact_uri": "hf://org/m"}, "env": {}}
    await resolve_and_apply_mirror(spec, recipe="vllm", artifact_uri="hf://org/m",
                                   mirror_base="https://cp", cache_repo=None)
    assert "HF_ENDPOINT" not in spec.get("env", {})


@pytest.mark.asyncio
async def test_resolve_swallows_lookup_error():
    spec = {"recipe": "vllm", "model": {"artifact_uri": "hf://org/m"}, "env": {}}
    await resolve_and_apply_mirror(spec, recipe="vllm", artifact_uri="hf://org/m",
                                   mirror_base="https://cp", cache_repo=_ErrorRepo())
    assert "HF_ENDPOINT" not in spec.get("env", {})


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", ["aws", "gcp", "azure"])
async def test_resolve_noop_for_cloud_provider(provider):
    """Public-cloud providers fetch from origin directly — the mirror must NOT
    be injected even when the model is cached and a mirror_base is configured."""
    spec = {"recipe": "vllm", "model": {"artifact_uri": "hf://org/m"}, "env": {}}
    await resolve_and_apply_mirror(spec, recipe="vllm", artifact_uri="hf://org/m",
                                   mirror_base="https://cp",
                                   cache_repo=_FakeRepo({"status": "cached"}),
                                   provider=provider)
    assert "HF_ENDPOINT" not in spec["env"]


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", ["nosana", "akash", "worker", "on_prem", "k8s"])
async def test_resolve_applies_for_non_cloud_provider(provider):
    """DePIN / self-hosted providers keep the cache-first mirror."""
    spec = {"recipe": "vllm", "model": {"artifact_uri": "hf://org/m"}, "env": {}}
    await resolve_and_apply_mirror(spec, recipe="vllm", artifact_uri="hf://org/m",
                                   mirror_base="https://cp",
                                   cache_repo=_FakeRepo({"status": "cached"}),
                                   provider=provider)
    assert spec["env"]["HF_ENDPOINT"] == "https://cp/hf"


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", [None, "", "unknown-provider"])
async def test_resolve_applies_when_provider_unknown_or_none(provider):
    """Unknown / unset provider must not bypass the mirror (backward compatible:
    callers that don't pass a provider keep the prior cache-first behaviour)."""
    spec = {"recipe": "vllm", "model": {"artifact_uri": "hf://org/m"}, "env": {}}
    await resolve_and_apply_mirror(spec, recipe="vllm", artifact_uri="hf://org/m",
                                   mirror_base="https://cp",
                                   cache_repo=_FakeRepo({"status": "cached"}),
                                   provider=provider)
    assert spec["env"]["HF_ENDPOINT"] == "https://cp/hf"


_KEY = "k" * 32


@pytest.fixture
def _internal_key(monkeypatch):
    monkeypatch.setattr("orchestration.config.settings.internal_api_key", _KEY)


@pytest.mark.parametrize("recipe", ["vllm", "tei", "infinity", "inferia-diffusion"])
def test_apply_mirror_gives_hf_engines_their_pools_token(_internal_key, recipe):
    """huggingface_hub sends HF_TOKEN as the bearer to HF_ENDPOINT."""
    from common import mirror_token

    spec = {"model": {"artifact_uri": "hf://org/m"}, "env": {}}
    apply_mirror_to_spec(spec, recipe=recipe, mirror_base="https://cp", pool_id="pool-7")
    assert mirror_token.verify(spec["env"]["HF_TOKEN"], _KEY) == "pool-7"


def test_apply_mirror_gives_ollama_no_token(_internal_key):
    spec = {"model": {"artifact_uri": "ollama://gemma3:4b"}}
    apply_mirror_to_spec(spec, recipe="ollama", mirror_base="https://cp", pool_id="pool-7")
    assert "HF_TOKEN" not in spec.get("env", {})


def test_apply_mirror_without_a_pool_or_key_sets_no_token(monkeypatch):
    monkeypatch.setattr("orchestration.config.settings.internal_api_key", "")
    for pool_id in (None, "pool-7"):
        spec = {"model": {"artifact_uri": "hf://org/m"}, "env": {}}
        apply_mirror_to_spec(spec, recipe="vllm", mirror_base="https://cp", pool_id=pool_id)
        assert "HF_TOKEN" not in spec["env"]


@pytest.mark.asyncio
async def test_resolve_passes_the_pool_through(_internal_key):
    from common import mirror_token

    spec = {"recipe": "vllm", "model": {"artifact_uri": "hf://org/m"}, "env": {}}
    await resolve_and_apply_mirror(spec, recipe="vllm", artifact_uri="hf://org/m",
                                   mirror_base="https://cp", cache_repo=_FakeRepo({"status": "cached"}),
                                   pool_id="pool-7")
    assert mirror_token.verify(spec["env"]["HF_TOKEN"], _KEY) == "pool-7"
