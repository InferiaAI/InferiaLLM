"""Site recipes are the sole authority for reviewed deployment settings."""

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from orchestration.models.model_deployment import deployment_server as ds
from orchestration.recipes import approved
from orchestration.repositories.pool_repo import ComputePoolRepository


@pytest.fixture
def plan():
    return {
        "id": "support",
        "name": "Support chat",
        "model": "org/release",
        "pool_id": str(uuid4()),
        "provider": "worker",
        "revision": "a" * 40,
        "engine": "vllm",
        "gpu_per_replica": 2,
        "hf_token_name": "local-only",
        "settings": {
            "max_model_len": 2048,
            "max_num_seqs": 32,
            "max_num_batched_tokens": 1024,
            "enable_prefix_caching": False,
        },
    }


@pytest.fixture
def site(monkeypatch, tmp_path, plan):
    path = tmp_path / "approved.json"
    path.write_text(json.dumps({"version": 1, "recipes": [plan]}))
    monkeypatch.setenv(approved.CATALOG_ENV, str(path))
    pool = {
        "provider": "worker",
        "owner_id": "company",
        "owner_type": "organization",
        "lifecycle_state": "running",
        "gpu_count": 2,
    }
    monkeypatch.setattr(ComputePoolRepository, "get", AsyncMock(return_value=pool))
    monkeypatch.setattr(
        "orchestration.models.model_deployment.hf_token_resolver._load_hf_config",
        AsyncMock(
            return_value={"tokens": [{"name": "local-only", "token": "test-token"}]}
        ),
    )
    preflight = AsyncMock(return_value=SimpleNamespace(ready=True))
    monkeypatch.setattr(ds, "deployment_preflight", preflight)
    dispatch = AsyncMock(return_value={"status": "accepted"})
    monkeypatch.setattr(ds, "_launch_deployment", dispatch)
    app = FastAPI()
    app.include_router(ds.router)
    app.state.pool = None
    with TestClient(
        app, headers={"x-organization-id": "company", "x-user-id": "operator"}
    ) as client:
        yield SimpleNamespace(
            client=client,
            path=path,
            pool=pool,
            dispatch=dispatch,
            preflight=preflight,
            query={"pool_id": plan["pool_id"]},
        )


def review(site):
    reply = site.client.get("/deployment/recipes", params=site.query)
    assert reply.status_code == 200, reply.text
    assert "local-only" not in reply.text
    (recipe,) = reply.json()["recipes"]
    return {
        **site.query,
        "recipe_id": recipe["id"],
        "digest": recipe["digest"],
        "model_name": "service-1",
    }


def test_dashboard_worker_alias_keeps_recipe_and_capacity_constraints(site):
    site.pool["provider"] = "on_prem"
    launch = review(site)
    assert site.client.post("/deployment/deploy-recipe", json=launch).status_code == 200
    site.pool["gpu_count"] = 1
    assert site.client.get("/deployment/recipes", params=site.query).json()["recipes"] == []


def test_review_and_launch_exact_settings(site, plan):
    launch = review(site)
    reply = site.client.post("/deployment/deploy-recipe", json=launch)
    assert reply.status_code == 200, reply.text
    assert site.preflight.await_args.args[0].revision == plan["revision"]
    req = site.dispatch.await_args.args[0]
    assert req.configuration["approved_recipe"]["digest"] == launch["digest"]
    assert req.configuration["revision"] == plan["revision"]
    assert req.configuration["enable_prefix_caching"] is False
    assert req.configuration["max_num_batched_tokens"] == 1024
    assert req.owner_id == "operator"
    assert req.configuration["env"] == {"HF_TOKEN": "test-token"}
    assert "test-token" not in str(ds._without_secrets(req.configuration))
    assert req.inference_model == "org/release"
    assert req.gpu_per_replica == 2


@pytest.mark.parametrize("task", [
    "embedding", "rerank", "audio_generation", "image_generation", "video_generation",
])
def test_reviewed_task_reaches_runtime(site, plan, task):
    plan["model_type"] = task
    if task in ("image_generation", "video_generation"):
        plan.update(engine="inferia-diffusion", source="release")
        del plan["hf_token_name"], plan["settings"]
    site.path.write_text(json.dumps({"version": 1, "recipes": [plan]}))
    reply = site.client.post("/deployment/deploy-recipe", json=review(site))
    assert reply.status_code == 200, reply.text
    req = site.dispatch.await_args.args[0]
    assert req.model_type == req.configuration["config"]["model_type"] == task
    checked = site.preflight.await_args.args[0]
    assert checked.model_type == task
    assert checked.revision == (plan["revision"] if plan["engine"] == "vllm" else None)


def test_review_is_scoped_and_does_not_accept_runtime_overrides(site, plan):
    launch = review(site)
    foreign = {"x-organization-id": "another"}
    assert (
        site.client.get(
            "/deployment/recipes", params=site.query, headers=foreign
        ).status_code
        == 404
    )
    assert (
        site.client.post(
            "/deployment/deploy-recipe", json=launch, headers=foreign
        ).status_code
        == 404
    )
    for extra in (
        {"engine": "other"},
        {"model_name": "-test"},
        {"configuration": {}},
        {"org_id": "company"},
    ):
        assert (
            site.client.post(
                "/deployment/deploy-recipe", json=launch | extra
            ).status_code
            == 422
        )
    raw = {
        "model_name": "service-1",
        "model_version": "1",
        "replicas": 1,
        "gpu_per_replica": 1,
        **site.query,
    }
    assert site.client.post("/deployment/deploy", json=raw).status_code == 409
    site.dispatch.assert_not_awaited()


def test_capacity_and_recipe_changes_require_another_review(site, plan):
    launch = review(site)
    site.pool["gpu_count"] = 1
    assert site.client.get("/deployment/recipes", params=site.query).json() == {
        "recipes": []
    }
    assert site.client.post("/deployment/deploy-recipe", json=launch).status_code == 409
    site.pool["gpu_count"] = 2
    plan["settings"]["max_num_seqs"] += 1
    site.path.write_text(json.dumps({"version": 1, "recipes": [plan]}))
    assert site.client.post("/deployment/deploy-recipe", json=launch).status_code == 409
    assert review(site)["digest"] != launch["digest"]
    site.preflight.assert_not_awaited()
    site.dispatch.assert_not_awaited()


def test_invalid_catalog_never_falls_back(site, plan):
    launch = review(site)
    for invalid in (
        '{"recipes":[],"recipes":[],"version":1}',
        "bad",
        json.dumps({"version": 1, "recipes": [plan, plan]}),
    ):
        site.path.write_text(invalid)
        assert (
            site.client.get("/deployment/recipes", params=site.query).status_code == 503
        )
        assert (
            site.client.post("/deployment/deploy-recipe", json=launch).status_code
            == 503
        )
    site.dispatch.assert_not_awaited()


@pytest.mark.parametrize(
    "change",
    [
        {"settings": {"env": {"HF_TOKEN": "forbidden"}}},
        {"settings": {"trust_remote_code": True}},
        {"model_type": "video_generation"},
        {"model_type": "image_generation"},
        {"model_type": "embedding", "settings": {"enable_prefix_caching": True}},
        {"model_type": "rerank", "settings": {"enable_prefix_caching": True}},
        {"settings": {"max_num_seqs": 3, "max_num_batched_tokens": 2}},
        {"model": "../escape"},
        {"revision": "main"},
        {"revision": "wrong"},
        {"source": "release"},
        {"gpu_per_replica": True},
        {"autoscaling": {"max_replicas": 51}},
        {"autoscaling": {"missing": 1}},
    ],
)
def test_reject_unreviewable_inputs(plan, change):
    with pytest.raises(ValueError):
        approved.ApprovedRecipe.model_validate(plan | change)


def test_preflight_failure_blocks_provisioning(site):
    site.preflight.return_value = SimpleNamespace(
        ready=False, checks=[SimpleNamespace(passed=False, message="Invalid context")]
    )
    assert (
        site.client.post("/deployment/deploy-recipe", json=review(site)).status_code
        == 422
    )
    site.dispatch.assert_not_awaited()


def test_scaling_targets_match_review(plan):
    recipe = approved.ApprovedRecipe.model_validate(
        plan
        | {"provider": "cluster", "autoscaling": {"max_replicas": 4, "p95_seconds": 2}}
    )
    assert recipe.public()["settings"]["autoscale_max_replicas"] == 4
    assert recipe.public()["settings"]["autoscale_p95_seconds"] == 2


def test_named_credentials_cannot_fall_back_to_site_token(site, monkeypatch):
    monkeypatch.setattr(
        "orchestration.models.model_deployment.hf_token_resolver._load_hf_config",
        AsyncMock(return_value={"token": "legacy"}),
    )
    monkeypatch.setenv("INFERIA_HF_TOKEN", "different")
    reply = site.client.post("/deployment/deploy-recipe", json=review(site))
    assert reply.status_code == 409
    site.preflight.assert_not_awaited()
    site.dispatch.assert_not_awaited()


def test_adapter_must_support_the_reviewed_pin(site, monkeypatch):
    adapter = SimpleNamespace(
        get_capabilities=lambda: SimpleNamespace(features={}), POOL_MODE="direct"
    )
    monkeypatch.setattr(ds, "adapter_class", lambda _: adapter)
    assert site.client.get("/deployment/recipes", params=site.query).json() == {
        "recipes": []
    }


@pytest.mark.asyncio
async def test_external_ranking_requires_a_compatible_service():
    req = ds.DeployModelRequest(
        model_name="documents", model_version="1", replicas=1, gpu_per_replica=0,
        workload_type="external", model_type="rerank", engine="openai",
        endpoint="https://rank.example.org/v1", inference_model="org/model",
    )
    repo = AsyncMock()
    for change in ({"endpoint": None}, {"engine": "ollama"}, {"endpoint": "https://token@host"}):
        with pytest.raises(ds.HTTPException) as exc:
            await ds._create_external_deployment(req.model_copy(update=change), repo)
        assert exc.value.status_code == 422
    repo.create.assert_not_awaited()
    await ds._create_external_deployment(req, repo)
    assert repo.create.await_args.kwargs["model_type"] == "rerank"
    assert repo.create.await_args.kwargs["endpoint"] == req.endpoint


@pytest.mark.asyncio
async def test_external_api_keys_require_transport_security():
    req = ds.DeployModelRequest(
        model_name="voice",
        model_version="1",
        replicas=1,
        gpu_per_replica=0,
        workload_type="external",
        endpoint="http://example.com",
        configuration={"api_key": "private"},
    )
    repo = AsyncMock()
    with pytest.raises(ds.HTTPException) as exc:
        await ds._create_external_deployment(req, repo)
    assert exc.value.status_code == 422
    repo.create.assert_not_awaited()


def test_proposal_requires_matching_results_and_exact_candidate_settings(
    plan, tmp_path
):
    from scripts.benchmarks.compare import compare, propose
    from scripts.benchmarks.test_compare import fixture

    models = approved.Catalog.model_validate(
        {
            "version": 1,
            "recipes": [
                plan,
                plan | {"id": "second", "settings": {"max_num_seqs": 128}},
            ],
        }
    )
    files = []
    for i, recipe in enumerate(models.recipes):
        for seed in range(3):
            result = fixture(recipe.digest, seed, duration=10 + i)
            result.update(model_id=recipe.model, model_revision=recipe.revision)
            path = tmp_path / f"{i}-{seed}.json"
            path.write_text(json.dumps(result))
            files.append(path)
    report = compare(
        files,
        dict(slo_ttft_ms=400, slo_e2el_ms=4000, max_error_rate=0.01, min_quality=0.9),
    )
    proposal = approved.Catalog.model_validate(propose(report, models))
    assert len(proposal.recipes) == 1
    assert proposal.recipes[0].settings == models.recipes[0].settings
    assert "49.5 requests/s/GPU" in proposal.recipes[0].evidence
    assert propose(report | {"winner": None}, models) is None
    models.recipes[0].settings.max_num_seqs = 48
    with pytest.raises(ValueError, match="candidate digest"):
        propose(report, models)
