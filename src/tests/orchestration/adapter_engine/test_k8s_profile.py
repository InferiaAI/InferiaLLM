"""Offline checks against actual SDK objects and the shipping manifests."""
import asyncio
import json
from pathlib import Path
import threading
from unittest.mock import AsyncMock

import pytest
import yaml
from kubernetes import client

from providers.k8s.profile import VllmProfile, load_profile
from .test_k8s_adapter import (
    _adapter, _container_of, _env_of, _scaled_object_of, _service, _vllm_metadata, _workload_of,
)


DEPLOY = Path(__file__).resolve().parents[4] / "deploy" / "k8s"
IMAGE = "local.example/vllm-lmcache@sha256:" + "a" * 64


@pytest.fixture
def adapter(monkeypatch):
    monkeypatch.setenv("INFERIA_K8S_PROFILE_FILE", str(DEPLOY / "vllm-profile.yaml"))
    monkeypatch.delenv("K8S_SERVICE_TYPE", raising=False)
    monkeypatch.delenv("K8S_NAMESPACE", raising=False)
    monkeypatch.setattr(
        "orchestration.models.model_deployment.preflight.fetch_native_max_len",
        AsyncMock(return_value=None),
    )
    instance = _adapter()
    instance.core.read_namespaced_service.return_value = _service(port=8000)
    return instance


def configure(tmp_path, monkeypatch, **overrides):
    path = tmp_path / "profile.yaml"
    path.write_text(yaml.safe_dump({"version": 1, **overrides}), encoding="utf-8")
    monkeypatch.setenv("INFERIA_K8S_PROFILE_FILE", str(path))


async def deploy(adapter, **overrides):
    return await adapter.provision_node(
        provider_resource_id="node-1", pool_id="pool-a",
        metadata=_vllm_metadata(**{"autoscale": True, "deployment_id": "dep-1", **overrides}),
    )


@pytest.mark.parametrize("value", [
    {"version": 2}, {"version": True}, {"version": 1, "auto_scale": 2},
    {"version": 1, "min_replicas": 5, "max_replicas": 3},
    {"version": 1, "min_replicas": 0}, {"version": 1, "max_replicas": "5"},
    {"version": 1, "max_unavailable": 1},
    {"version": 1, "min_replicas": 2, "max_unavailable": 2},
    {"version": 1, "min_replicas": 2, "max_unavailable": 0},
    {"version": 1, "min_replicas": 2, "max_unavailable": True},
    {"version": 1, "min_replicas": 2, "max_unavailable": "1"},
    {"version": 1, "model_cache_gib": 0}, {"version": 1, "model_cache_gib": "50Gi"},
    {"version": 1, "lmcache_cpu_gb": 4}, {"version": 1, "image": "image:latest"},
    {"version": 1, "gpu_resource": "memory"},
    {"version": 1, "device_group_ids": [0]},
    {"version": 1, "device_group_ids": [True]},
    {"version": 1, "device_group_ids": [44, 44]},
    {"version": 1, "device_group_ids": [1, 2, 3]},
    {"version": 1, "llm_d_kv_events": "true"},
    {"version": 1, "llm_d_kv_events": True, "image": IMAGE, "lmcache_cpu_gb": 1},
])
def test_invalid_cluster_policy(value):
    with pytest.raises(ValueError):
        VllmProfile.model_validate(value)


@pytest.mark.asyncio
async def test_fleet_limits_voluntary_evictions_and_removes_its_budget(adapter, monkeypatch):
    monkeypatch.setenv("K8S_NAMESPACE", "models")
    monkeypatch.setenv("INFERIA_K8S_PROFILE_FILE", str(DEPLOY / "fleet/profile.yaml"))
    result = await deploy(adapter, namespace="models")
    name = result["provider_instance_id"]
    create = adapter.policy.create_namespaced_pod_disruption_budget
    create.assert_called_once()
    assert create.call_args.kwargs["namespace"] == "models"
    with client.ApiClient() as sdk:
        budget = sdk.sanitize_for_serialization(create.call_args.kwargs["body"])
    assert budget["apiVersion"] == "policy/v1"
    assert budget["kind"] == "PodDisruptionBudget"
    assert budget["metadata"]["name"] == name
    assert budget["metadata"]["ownerReferences"] == [
        {"apiVersion": "v1", "kind": "Service", "name": name, "uid": "service-uid"},
    ]
    assert budget["spec"] == {
        "maxUnavailable": 1, "selector": {"matchLabels": {"inferia-instance": name}},
    }
    role = yaml.safe_load((DEPLOY / "orchestration-role.yaml").read_text())
    assert role["kind"] == "Role"
    assert [r for r in role["rules"] if "policy" in r["apiGroups"]] == [{
        "apiGroups": ["policy"], "resources": ["poddisruptionbudgets"], "verbs": ["create", "delete"],
    }]

    # Policy changes after provisioning must not leak the previous budget.
    monkeypatch.delenv("INFERIA_K8S_PROFILE_FILE")
    adapter.core.delete_namespaced_service.return_value = (
        adapter.core.create_namespaced_service.call_args.kwargs["body"]
    )
    delete = adapter.policy.delete_namespaced_pod_disruption_budget
    delete.side_effect = client.ApiException(status=404)  # already collected
    await adapter.deprovision_node(provider_instance_id=name)
    delete.assert_called_once_with(name=name, namespace="models")


@pytest.mark.asyncio
@pytest.mark.parametrize("autoscale, limit", [(True, None), (False, 1)])
async def test_budget_is_opt_in_and_only_for_fleets(adapter, tmp_path, monkeypatch, autoscale, limit):
    configure(tmp_path, monkeypatch, min_replicas=2, max_unavailable=limit)
    result = await deploy(adapter, autoscale=autoscale)
    adapter.core.delete_namespaced_service.return_value = (
        adapter.core.create_namespaced_service.call_args.kwargs["body"]
    )
    await adapter.deprovision_node(provider_instance_id=result["provider_instance_id"])
    adapter.policy.create_namespaced_pod_disruption_budget.assert_not_called()
    adapter.policy.delete_namespaced_pod_disruption_budget.assert_not_called()


@pytest.mark.asyncio
async def test_budget_conflict_prevents_rollout_without_deleting_other_budget(adapter, tmp_path, monkeypatch):
    configure(tmp_path, monkeypatch, min_replicas=2, max_unavailable=1)
    adapter.policy.create_namespaced_pod_disruption_budget.side_effect = client.ApiException(status=409)
    with pytest.raises(client.ApiException):
        await deploy(adapter)
    adapter.apps.create_namespaced_stateful_set.assert_not_called()
    adapter.policy.delete_namespaced_pod_disruption_budget.assert_not_called()
    adapter.core.delete_namespaced_service.assert_called_once()


@pytest.mark.asyncio
async def test_budget_cleanup_failure_preserves_rollout_error_and_removes_owner(adapter, tmp_path, monkeypatch):
    configure(tmp_path, monkeypatch, min_replicas=2, max_unavailable=1)
    adapter.apps.create_namespaced_stateful_set.side_effect = RuntimeError("quota")
    adapter.policy.delete_namespaced_pod_disruption_budget.side_effect = client.ApiException(status=403)
    with pytest.raises(RuntimeError, match="quota"):
        await deploy(adapter)
    adapter.policy.delete_namespaced_pod_disruption_budget.assert_called_once()
    adapter.core.delete_namespaced_secret.assert_called_once()
    adapter.core.delete_namespaced_service.assert_called_once()


@pytest.mark.parametrize("change", [
    {"start": "24:01"}, {"end": "7:30"}, {"start": "12:60"},
    {"start": "02:00"}, {"replicas": 4}, {"replicas": 2}, {"replicas": True},
    {"timezone": "local"},
])
def test_invalid_warm_window(change):
    window = {"start": "22:15", "end": "02:00", "replicas": 3}
    with pytest.raises(ValueError):
        VllmProfile(version=1, min_replicas=2, warm_window_utc=window | change)


@pytest.mark.asyncio
async def test_warm_window_keeps_both_demand_triggers(adapter, tmp_path, monkeypatch):
    window = {"start": "22:15", "end": "02:00", "replicas": 3}
    configure(tmp_path, monkeypatch, warm_window_utc=window, max_replicas=5)
    await deploy(adapter, autoscale_max_replicas=4)
    spec = _scaled_object_of(adapter)["spec"]
    assert (spec["minReplicaCount"], spec["maxReplicaCount"]) == (1, 4)
    assert [t["type"] for t in spec["triggers"]] == ["prometheus", "prometheus", "cron"]
    assert spec["triggers"][2]["metadata"] == {
        "timezone": "UTC", "start": "15 22 * * *", "end": "0 2 * * *", "desiredReplicas": "3",
    }


@pytest.mark.asyncio
async def test_recipe_cannot_silently_cap_site_schedule(adapter, tmp_path, monkeypatch):
    configure(tmp_path, monkeypatch, warm_window_utc={"start": "08:00", "end": "13:30", "replicas": 3})
    with pytest.raises(ValueError, match="Scheduled warm replicas"):
        await deploy(adapter, autoscale_max_replicas=2)
    adapter.apps.create_namespaced_stateful_set.assert_not_called()


def test_unreadable_profile_is_not_ignored(tmp_path, monkeypatch):
    monkeypatch.setenv("INFERIA_K8S_PROFILE_FILE", str(tmp_path / "missing.yaml"))
    with pytest.raises(ValueError, match="Cannot read"):
        load_profile()


@pytest.mark.asyncio
async def test_engine_demand_scope_matches_podmonitor_and_inference_pool(adapter, monkeypatch):
    monkeypatch.setenv("K8S_NAMESPACE", "models")
    monkeypatch.setenv("KEDA_PROMETHEUS_ADDRESS", "https://metrics.svc")
    result = await deploy(adapter, namespace="models", autoscale_in_flight_per_replica=7)
    pod = _workload_of(adapter).spec.template.spec
    assert pod.termination_grace_period_seconds == 120
    engine = pod.containers[0]
    assert engine.lifecycle.pre_stop._exec.command == ["/bin/sleep", "5"]
    assert engine.args[engine.args.index("--shutdown-timeout") + 1] == "90"
    name = result["provider_instance_id"]
    labels = _workload_of(adapter).spec.template.metadata.labels
    monitor, rules = yaml.safe_load_all((DEPLOY / "monitoring.yaml").read_text())
    assert monitor["spec"]["selector"]["matchLabels"].items() <= labels.items()
    endpoint = monitor["spec"]["podMetricsEndpoints"][0]
    assert endpoint["relabelings"][0]["targetLabel"] == "inferia_instance"
    assert endpoint["port"] == _container_of(adapter).ports[0].name
    assert rules["kind"] == "PrometheusRule"
    pool = yaml.safe_load((DEPLOY / "inference-pool.yaml").read_text().replace(
        "REPLACE_WITH_WORKLOAD", name,
    ))
    assert pool["spec"]["selector"]["matchLabels"].items() <= labels.items()
    assert pool["spec"]["targetPorts"][0]["number"] == _container_of(adapter).ports[0].container_port
    spec = _scaled_object_of(adapter)["spec"]
    gateway, engine = spec["triggers"]
    assert 'deployment="dep-1"' in gateway["metadata"]["query"]
    assert engine["metricType"] == "AverageValue"
    config = engine["metadata"]
    assert config["serverAddress"] == "https://metrics.svc"
    assert config["ignoreNullValues"] == "false"
    assert config["threshold"] == "7"
    for state in ("waiting", "running"):
        assert f'vllm:num_requests_{state}{{namespace="models",inferia_instance="{name}"}}' in config["query"]
    subscription = await adapter.get_log_streaming_info(provider_instance_id=name)
    assert subscription["subscription"]["namespace"] == "models"


@pytest.mark.asyncio
@pytest.mark.parametrize("hardware, selector", [
    ("fleet", {"inferia.ai/fleet": "chat"}),
    ("amd", {"inferia.ai/fleet": "instinct", "kubernetes.io/arch": "amd64", "kubernetes.io/os": "linux"}),
])
async def test_fleet_example_fits_namespace_at_peak(adapter, monkeypatch, hardware, selector):
    from orchestration.models.model_deployment.direct_provision import _build_metadata
    from orchestration.recipes.approved import read_catalog
    from orchestration.repositories.model_deployment_repo import _with_engine_key

    fleet = DEPLOY / hardware
    monkeypatch.setenv("INFERIA_K8S_PROFILE_FILE", str(fleet / "profile.yaml"))
    quota = yaml.safe_load((fleet / "quota.yaml").read_text())["spec"]["hard"]
    recipe, = read_catalog(DEPLOY / "fleet" / "recipe.json").recipes
    metadata = _build_metadata({
        "deployment_id": "dep-1", "engine": recipe.engine, "inference_model": recipe.model,
        "gpu_per_replica": recipe.gpu_per_replica, "auto_replica_enabled": True,
        "configuration": _with_engine_key({
            "revision": recipe.revision, "model_cache_size": "1Gi",
            **recipe.settings.model_dump(exclude_none=True), **recipe.autoscaling.as_configuration(),
        }),
    })
    result = await adapter.provision_node(
        provider_resource_id="node-1", pool_id=str(recipe.pool_id), metadata=metadata,
    )
    assert _env_of(adapter)["VLLM_API_KEY"] == metadata["api_key"]
    workload = _workload_of(adapter).spec
    container = _container_of(adapter)
    spec = _scaled_object_of(adapter)["spec"]
    assert result["vcpu_total"] == int(container.resources.requests["cpu"]) == 2
    assert workload.replicas == spec["minReplicaCount"] == 4
    assert workload.template.spec.node_selector == selector
    assert container.args[0] == recipe.model
    assert container.args.count(recipe.revision) == 3
    if hardware == "amd":
        assert container.resources.limits["memory"] == "32Gi"
        assert quota["requests.nvidia.com/gpu"] == "0"
    assert "--enable-prefix-caching" in container.args
    assert container.args[container.args.index("--max-model-len") + 1] == "8192"
    assert [t["metadata"]["threshold"] for t in spec["triggers"]] == ["8", "8"]
    peak = spec["maxReplicaCount"]
    assert peak == 24 == int(quota["persistentvolumeclaims"])
    gpu = load_profile().gpu_resource
    assert peak * int(container.resources.requests[gpu]) == int(quota[f"requests.{gpu}"])
    storage = workload.volume_claim_templates[0].spec.resources.requests["storage"]
    assert storage == "50Gi"
    assert quota["requests.storage"] == f"{peak * 50}Gi"


@pytest.mark.asyncio
@pytest.mark.parametrize("resource", ["amd.com/gpu", "amd.com/cpx_nps1"])
async def test_amd_uses_pinned_rocm_and_plugin_devices(adapter, tmp_path, monkeypatch, resource):
    configure(tmp_path, monkeypatch, gpu_resource=resource, device_group_ids=[44, 109])
    await deploy(adapter, gpu_allocated=2, env={"HF_TOKEN": "private"})
    pod = _workload_of(adapter).spec.template.spec
    engine = _container_of(adapter)
    assert engine.image == (
        "docker.io/vllm/vllm-openai-rocm:v0.22.1@sha256:"
        "368b2992c776ad653e40e9e00d38aa51cf1e9a16558b05d07c42818abd9ec031"
    )
    assert engine.resources.requests[resource] == engine.resources.limits[resource] == "2"
    assert "nvidia.com/gpu" not in engine.resources.requests | engine.resources.limits
    assert _env_of(adapter) == {"VLLM_API_KEY": "dep_test_token", "HF_TOKEN": "private"}
    assert engine.args[engine.args.index("--tensor-parallel-size") + 1] == "2"
    assert engine.args[engine.args.index("--shutdown-timeout") + 1] == "90"
    assert engine.lifecycle.pre_stop._exec.command == ["/bin/sleep", "5"]
    assert pod.automount_service_account_token is False and not pod.host_ipc
    assert pod.security_context.supplemental_groups == [44, 109]
    assert not engine.security_context.allow_privilege_escalation
    assert engine.security_context.capabilities.drop == ["ALL"]
    assert all(volume.host_path is None for volume in pod.volumes)


@pytest.mark.asyncio
@pytest.mark.parametrize("overrides", [
    {"engine": "ollama"}, {"image": IMAGE}, {"env": {"LD_LIBRARY_PATH": "/usr/local/cuda"}},
    {"env": {"HIP_VISIBLE_DEVICES": "0,1"}}, {"env": {"ROCR_VISIBLE_DEVICES": "all"}},
])
async def test_amd_site_limits_runtime_to_approved_settings(adapter, monkeypatch, overrides):
    monkeypatch.setenv("INFERIA_K8S_PROFILE_FILE", str(DEPLOY / "amd" / "profile.yaml"))
    monkeypatch.setenv("K8S_ALLOWED_IMAGES", IMAGE)
    with pytest.raises(ValueError):
        await deploy(adapter, **overrides)
    adapter.core.create_namespaced_service.assert_not_called()
    adapter.core.create_namespaced_secret.assert_not_called()
    adapter.apps.create_namespaced_stateful_set.assert_not_called()


@pytest.mark.parametrize("resource, image", [
    ("nvidia.com/gpu", "docker.io/vllm/vllm-openai-rocm:v0.22.1"),
    ("amd.com/gpu", "vllm/vllm-openai"),
])
def test_incompatible_gpu_image_rejected_offline(resource, image):
    with pytest.raises(ValueError, match="ROCm"):
        VllmProfile(version=1, gpu_resource=resource, image=image + "@sha256:" + "b" * 64)


@pytest.mark.asyncio
async def test_amd_mirror_keeps_image_library_path_and_custom_port(adapter, monkeypatch, tmp_path):
    configure(tmp_path, monkeypatch, gpu_resource="amd.com/gpu", image=IMAGE)
    await deploy(adapter, port=9000)
    engine = _container_of(adapter)
    assert engine.image == IMAGE and engine.ports[0].container_port == 9000
    assert "LD_LIBRARY_PATH" not in _env_of(adapter)
    assert "--shutdown-timeout" not in engine.args


@pytest.mark.asyncio
async def test_amd_discovery_ignores_missing_devices_and_unhealthy_hosts(adapter, monkeypatch):
    monkeypatch.setenv("INFERIA_K8S_PROFILE_FILE", str(DEPLOY / "amd" / "profile.yaml"))
    labels = load_profile().node_selector

    def node(name, ready="True", count="8"):
        return client.V1Node(
            metadata=client.V1ObjectMeta(name=name, labels=labels),
            status=client.V1NodeStatus(
                conditions=[client.V1NodeCondition(type="Ready", status=ready)] if ready else [],
                allocatable={"nvidia.com/gpu": "4", "amd.com/gpu": count} if count else {},
                capacity={"amd.com/gpu": "8"},
            ),
        )

    adapter.core.list_node.return_value = client.V1NodeList(
        items=[node("missing", count="0"), node("down", "False"), node("lost", "Unknown"),
               node("booting", None), node("empty", count=None), node("up")],
    )
    resource, = await adapter.discover_resources()
    assert resource["metadata"]["node"] == "up"
    assert (resource["gpu_type"], resource["gpu_count"]) == ("amd", 8)
    monkeypatch.delenv("INFERIA_K8S_PROFILE_FILE")
    adapter.core.list_node.return_value = client.V1NodeList(items=[node("mixed")])
    resource, = await adapter.discover_resources()
    assert (resource["gpu_type"], resource["gpu_count"]) == ("nvidia", 4)


def test_catalog_hides_unsupported_engines_only_on_amd(adapter, monkeypatch, tmp_path):
    from orchestration.recipes import approved

    entry, = approved.read_catalog(DEPLOY / "fleet" / "recipe.json").recipes
    catalog = tmp_path / "approved.json"
    catalog.write_text(json.dumps({"version": 1, "recipes": [
        entry.model_dump(mode="json"),
        {"id": "local", "name": "Local", "model": "qwen3:8b", "revision": "8b",
         "engine": "ollama", "source": "release", "gpu_per_replica": 1,
         "provider": "k8s", "pool_id": str(entry.pool_id)},
    ]}))
    monkeypatch.setenv(approved.CATALOG_ENV, str(catalog))
    args = (entry.pool_id, {"provider": "k8s"}, type(adapter))
    monkeypatch.setenv("INFERIA_K8S_PROFILE_FILE", str(DEPLOY / "amd" / "profile.yaml"))
    assert approved.for_pool(*args) == [entry]
    monkeypatch.delenv("INFERIA_K8S_PROFILE_FILE")
    assert len(approved.for_pool(*args)) == 2


@pytest.mark.asyncio
async def test_shared_gpu_quota_matches_every_keda_replica(adapter, monkeypatch):
    monkeypatch.setenv("K8S_NAMESPACE", "models")
    quota = yaml.safe_load((DEPLOY / "gpu-quota.yaml").read_text())
    assert quota["kind"] == "ResourceQuota"
    gpu = load_profile().gpu_resource
    budget = int(quota["spec"]["hard"][f"requests.{gpu}"])
    peak = 0
    for deployment in ("one", "two"):
        await deploy(adapter, deployment_id=deployment, namespace="models", gpu_allocated=1)
        assert adapter.apps.create_namespaced_stateful_set.call_args.kwargs["namespace"] == "models"
        resource = _container_of(adapter).resources
        assert resource.requests[gpu] == resource.limits[gpu] == "1"
        peak += int(resource.requests[gpu]) * _scaled_object_of(adapter)["spec"]["maxReplicaCount"]
    # The shared quota matters even when both workloads individually fit.
    assert 0 < budget < peak
    role = yaml.safe_load((DEPLOY / "orchestration-role.yaml").read_text())
    assert all(not {"*", "resourcequotas"}.intersection(rule["resources"]) for rule in role["rules"])


@pytest.mark.asyncio
async def test_private_image_drains_without_requiring_sleep_binary(adapter, monkeypatch, tmp_path):
    configure(tmp_path, monkeypatch, image=IMAGE)
    await deploy(adapter)
    engine = _container_of(adapter)
    assert engine.lifecycle.pre_stop.sleep.seconds == 5
    assert engine.lifecycle.pre_stop._exec is None
    assert "--shutdown-timeout" not in engine.args


@pytest.mark.asyncio
async def test_placement_and_parallelism(adapter, monkeypatch, tmp_path):
    configure(
        tmp_path, monkeypatch, min_replicas=2, max_replicas=5, scale_down_seconds=240,
        gpu_resource="example.com/accelerator", node_selector={"team": "ml"},
        storage_class="fast",
    )
    await deploy(adapter, gpu_allocated=2)
    spec = _scaled_object_of(adapter)["spec"]
    workload = _workload_of(adapter).spec
    assert workload.replicas == spec["minReplicaCount"] == 2
    assert workload.pod_management_policy == "Parallel"
    assert spec["maxReplicaCount"] == 5
    behavior = spec["advanced"]["horizontalPodAutoscalerConfig"]["behavior"]
    assert behavior["scaleDown"]["stabilizationWindowSeconds"] == 240
    assert workload.volume_claim_templates[0].spec.storage_class_name == "fast"
    pod = workload.template.spec
    assert pod.node_selector == {"team": "ml"}
    assert pod.automount_service_account_token is False
    assert pod.volumes[0].empty_dir.medium == "Memory"
    assert pod.topology_spread_constraints[0].label_selector == workload.selector
    container = pod.containers[0]
    assert container.resources.requests["example.com/accelerator"] == "2"
    assert container.resources.limits["example.com/accelerator"] == "2"
    assert container.args[container.args.index("--tensor-parallel-size") + 1] == "2"
    assert container.readiness_probe.http_get.path == "/health"
    assert container.security_context.allow_privilege_escalation is False
    assert "--kv-transfer-config" not in container.args
    assert "--kv-events-config" not in container.args
    assert [entry.name for entry in container.ports] == ["http"]
    assert "POD_IP" not in _env_of(adapter)
    assert {mount.mount_path for mount in container.volume_mounts} == {
        "/dev/shm", "/root/.cache/huggingface",
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("task", ["rerank", "embedding", "audio_generation"])
@pytest.mark.parametrize("cache", [{"image": IMAGE, "lmcache_cpu_gb": 4}, {"llm_d_kv_events": True}])
async def test_non_chat_tasks_keep_placement_without_chat_cache(adapter, monkeypatch, tmp_path, task, cache):
    configure(tmp_path, monkeypatch, node_selector={"rack": "a"}, **cache)
    await deploy(adapter, config={"model_type": task})
    pod = _workload_of(adapter).spec.template
    assert pod.spec.node_selector == {"rack": "a"}
    assert "inferia-kv-events" not in pod.metadata.labels
    assert "LMCACHE_LOCAL_CPU" not in _env_of(adapter)
    container = _container_of(adapter)
    assert container.resources.requests["memory"] == "8Gi"
    assert "--kv-events-config" not in container.args and "--kv-transfer-config" not in container.args
    assert "--no-enable-prefix-caching" in container.args


@pytest.mark.asyncio
async def test_lmcache_offload_charges_cpu_memory_per_gpu(adapter, monkeypatch, tmp_path):
    configure(tmp_path, monkeypatch, image=IMAGE, lmcache_cpu_gb=4)
    result = await deploy(adapter, gpu_allocated=2, autoscale=False)
    assert _scaled_object_of(adapter) is None
    container = _container_of(adapter)
    assert container.image == IMAGE
    assert result["ram_gb_total"] == 16
    assert container.resources.requests["memory"] == container.resources.limits["memory"] == "16Gi"
    args = container.args
    assert json.loads(args[args.index("--kv-transfer-config") + 1]) == {
        "kv_connector": "LMCacheConnectorV1", "kv_role": "kv_both",
    }
    env = _env_of(adapter)
    assert env["LMCACHE_LOCAL_CPU"] == "True"
    assert env["LMCACHE_MAX_LOCAL_CPU_SIZE"] == "4"


@pytest.mark.asyncio
@pytest.mark.parametrize("autoscale", [True, False])
async def test_llm_d_events_identify_each_pod_without_exposing_a_service(
    adapter, monkeypatch, tmp_path, autoscale,
):
    from orchestration.config import settings

    configure(tmp_path, monkeypatch, llm_d_kv_events=True)
    monkeypatch.setattr(settings, "model_mirror_base", "https://mirror.example/")
    adapter.core.read_namespaced_service.return_value = _service(port=8210)
    result = await deploy(
        adapter, autoscale=autoscale, model_id="hf://Qwen/Qwen3-4B", port=8210,
        revision="a" * 40, env={"HF_TOKEN": "private", "HF_ENDPOINT": "https://mirror.example/hf"},
    )
    pod = _workload_of(adapter).spec.template
    container, = pod.spec.containers
    args = container.args
    assert args.count("--enable-prefix-caching") == 1
    assert args[args.index("--served-model-name") + 1] == "Qwen/Qwen3-4B"
    assert json.loads(args[args.index("--kv-events-config") + 1]) == {
        "enable_kv_cache_events": True,
        "publisher": "zmq",
        "endpoint": "tcp://*:5556",
        "topic": "kv@$(POD_IP):8210@Qwen/Qwen3-4B",
    }
    ip, = [v for v in container.env if v.name == "POD_IP"]
    assert ip.value is None and ip.value_from.field_ref.field_path == "status.podIP"
    assert all(v.value_from.secret_key_ref for v in container.env if v.name != "POD_IP")
    secret = adapter.core.create_namespaced_secret.call_args.kwargs["body"]
    assert "POD_IP" not in secret.string_data
    assert secret.string_data["HF_TOKEN"] == "private"
    http, events = container.ports
    assert (events.name, events.protocol, events.container_port) == ("kv-events", "TCP", 5556)
    service = adapter.core.create_namespaced_service.call_args.kwargs["body"]
    published, = service.spec.ports
    assert published.port == published.target_port == http.container_port == 8210
    assert result["expose_url"].endswith(":8210")

    policy = yaml.safe_load((DEPLOY / "llm-d-events-network.yaml").read_text().replace(
        "REPLACE_WITH_WORKLOAD", result["provider_instance_id"],
    ))["spec"]
    assert policy["podSelector"]["matchLabels"].items() <= pod.metadata.labels.items()
    rule, = policy["ingress"]
    peer, = rule["from"]
    assert peer["namespaceSelector"]["matchLabels"] and peer["podSelector"]["matchLabels"]
    assert rule["ports"] == [{"protocol": "TCP", "port": events.container_port}]


@pytest.mark.asyncio
@pytest.mark.parametrize("overrides", [
    {"port": "5556"}, {"port": 65536},
    {"enable_prefix_caching": False}, {"config": {"enable_prefix_caching": "false"}},
    {"model_id": "org/name@other"}, {"model_id": "org/$(VLLM_API_KEY)"},
    {"model_id": "org/name\n"}, {"env": {"POD_IP": "other"}},
    {"env": {"VLLM_DP_SIZE": "4"}}, {"env": {"HF_ENDPOINT": "https://other.invalid"}},
    {"image": "vllm/vllm-openai:latest"},
])
async def test_llm_d_rejects_conflicts_before_provisioning(adapter, tmp_path, monkeypatch, overrides):
    configure(tmp_path, monkeypatch, llm_d_kv_events=True)
    with pytest.raises(ValueError):
        await deploy(adapter, **overrides)
    adapter.core.create_namespaced_service.assert_not_called()
    adapter.core.create_namespaced_secret.assert_not_called()
    adapter.apps.create_namespaced_stateful_set.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("overrides", [
    {"autoscale_max_replicas": 4}, {"autoscale_in_flight_per_replica": 0},
    {"autoscale_min_samples": 0.5}, {"prometheus_address": "http://not-configured"},
    {"config": {"tensor_parallel_size": 2}}, {"gpu_allocated": -1},
    {"env": {"LMCACHE_CONFIG_FILE": "settings"}}, {"model_id": "--help"},
    {"command": []}, {"cmd": ["--help"]},
])
async def test_rejected_before_any_cluster_writes(adapter, overrides):
    with pytest.raises(ValueError):
        await deploy(adapter, **overrides)
    adapter.core.create_namespaced_service.assert_not_called()
    adapter.apps.create_namespaced_stateful_set.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["service", "keda"])
async def test_incomplete_provisioning_rolls_back_workload_and_volume(adapter, failure):
    if failure == "service":
        adapter.core.read_namespaced_service.side_effect = RuntimeError("read failed")
    else:
        adapter.custom.create_namespaced_custom_object.side_effect = RuntimeError("create failed")
        adapter.custom.delete_namespaced_custom_object.side_effect = client.ApiException(status=403)
    with pytest.raises(RuntimeError, match="failed"):
        await deploy(adapter)
    name = _workload_of(adapter).metadata.name
    adapter.apps.delete_namespaced_stateful_set.assert_called_once_with(name=name, namespace="default")
    adapter.core.delete_namespaced_service.assert_called_once_with(name=name, namespace="default")
    adapter.core.delete_collection_namespaced_persistent_volume_claim.assert_called_once_with(
        namespace="default", label_selector=f"inferia-instance={name}",
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("step", ["budget", "workload", "scaler"])
async def test_cancelled_create_can_finish_after_the_service_is_gone(adapter, step, tmp_path, monkeypatch):
    """Cancel the controller while its Kubernetes SDK thread is still creating."""
    submitted, completed = asyncio.Event(), asyncio.Event()
    release = threading.Event()
    loop = asyncio.get_running_loop()
    accepted = []

    def slow_create(**kwargs):
        loop.call_soon_threadsafe(submitted.set)
        if release.wait(5):
            accepted.append(kwargs["body"])
        loop.call_soon_threadsafe(completed.set)

    configure(tmp_path, monkeypatch, min_replicas=2, max_unavailable=1)
    create = {
        "budget": adapter.policy.create_namespaced_pod_disruption_budget,
        "workload": adapter.apps.create_namespaced_stateful_set,
        "scaler": adapter.custom.create_namespaced_custom_object,
    }
    create[step].side_effect = slow_create
    task = asyncio.create_task(deploy(adapter))
    try:
        await asyncio.wait_for(submitted.wait(), 3)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        name = adapter.core.create_namespaced_service.call_args.kwargs["body"].metadata.name
        adapter.core.delete_namespaced_service.assert_called_once_with(name=name, namespace="default")
        assert not accepted
    finally:
        release.set()
    await asyncio.wait_for(completed.wait(), 3)
    with client.ApiClient() as sdk:
        late = sdk.sanitize_for_serialization(accepted[0])
    # A new Service with the same name must not keep this late object alive.
    assert late["metadata"]["ownerReferences"] == [{
        "apiVersion": "v1", "kind": "Service", "name": name, "uid": "service-uid",
    }]


@pytest.mark.asyncio
async def test_lost_workload_response_retains_caches_only_until_deletion(adapter):
    adapter.apps.create_namespaced_stateful_set.side_effect = TimeoutError("lost response")
    with pytest.raises(TimeoutError):
        await deploy(adapter)
    workload = _workload_of(adapter)
    adapter.core.delete_namespaced_service.assert_called_once_with(
        name=workload.metadata.name, namespace="default",
    )
    assert workload.metadata.owner_references[0].uid == "service-uid"
    assert workload.spec.volume_claim_templates
    policy = workload.spec.persistent_volume_claim_retention_policy
    assert policy.when_scaled == "Retain"
    assert policy.when_deleted == "Delete"


@pytest.mark.asyncio
async def test_missing_service_uid_aborts_before_workload_creation(adapter):
    adapter.core.create_namespaced_service.return_value.metadata.uid = None
    with pytest.raises(RuntimeError, match="UID"):
        await deploy(adapter)
    adapter.core.delete_namespaced_service.assert_called_once()
    adapter.core.create_namespaced_secret.assert_not_called()
    adapter.apps.create_namespaced_stateful_set.assert_not_called()
    adapter.custom.create_namespaced_custom_object.assert_not_called()


@pytest.mark.asyncio
async def test_profile_discovery_uses_allocatable_devices_and_operator_selector(adapter, monkeypatch, tmp_path):
    configure(tmp_path, monkeypatch, gpu_resource="example.com/accelerator", node_selector={"team": "a"})

    def node(team, cordoned=False):
        return client.V1Node(
            metadata=client.V1ObjectMeta(name=f"node-{team}", labels={"team": team}),
            spec=client.V1NodeSpec(unschedulable=cordoned),
            status=client.V1NodeStatus(
                conditions=[client.V1NodeCondition(type="Ready", status="True")],
                allocatable={"example.com/accelerator": "2", "cpu": "5500m", "memory": "16Gi"},
                capacity={"example.com/accelerator": "4"},
            ),
        )

    adapter.core.list_node.return_value = client.V1NodeList(
        items=[node("b"), node("a", cordoned=True), node("a")],
    )
    resource, = await adapter.discover_resources()
    assert resource["metadata"]["node"] == "node-a"
    assert (resource["gpu_count"], resource["vcpu"], resource["ram_gb"]) == (2, 5, 16)


def test_explicit_context_does_not_fall_back_to_another_cluster(monkeypatch):
    from unittest.mock import patch
    from providers.k8s.k8s_adapter import KubernetesAdapter

    monkeypatch.setenv("K8S_CONFIG_PATH", "/configs/kube.yaml")
    monkeypatch.setenv("K8S_CONTEXT", "datacenter-2")
    with patch("providers.k8s.k8s_adapter.config") as config:
        config.new_client_from_config.side_effect = ValueError("unknown context")
        with pytest.raises(ValueError, match="unknown context"):
            KubernetesAdapter()
        config.new_client_from_config.assert_called_once_with(
            config_file="/configs/kube.yaml", context="datacenter-2", persist_config=False,
        )
        config.load_incluster_config.assert_not_called()


@pytest.mark.asyncio
async def test_pinned_image_and_exact_allowlist_are_enforced(adapter, tmp_path, monkeypatch):
    other_digest = IMAGE.replace("a" * 64, "b" * 64)
    monkeypatch.setenv("K8S_ALLOWED_IMAGES", IMAGE)
    with pytest.raises(ValueError, match="K8S_ALLOWED_IMAGES"):
        await deploy(adapter, image=other_digest)
    configure(tmp_path, monkeypatch, image=IMAGE)
    with pytest.raises(ValueError, match="deployment image differs"):
        await deploy(adapter, image="vllm/vllm-openai:latest")
    adapter.core.create_namespaced_service.assert_not_called()


@pytest.mark.asyncio
async def test_non_profile_path_still_uses_gateway_metrics_only(adapter, monkeypatch):
    monkeypatch.delenv("INFERIA_K8S_PROFILE_FILE")
    await deploy(adapter, deployment_id='a-"quoted"')
    trigger, = _scaled_object_of(adapter)["spec"]["triggers"]
    assert 'deployment=' + json.dumps('a-"quoted"') in trigger["metadata"]["query"]
    assert _container_of(adapter).readiness_probe.tcp_socket is not None


@pytest.mark.asyncio
async def test_wait_for_ready_honors_original_floor_and_checks_other_pods(adapter, monkeypatch, tmp_path):
    from .test_k8s_adapter import _pod_waiting

    configure(tmp_path, monkeypatch, min_replicas=2)
    await deploy(adapter)
    workload = _workload_of(adapter)
    configure(tmp_path, monkeypatch, min_replicas=1)
    workload.status = client.V1StatefulSetStatus(replicas=2, ready_replicas=1)
    adapter.apps.read_namespaced_stateful_set.return_value = workload
    pods = _pod_waiting("ContainerCreating")
    pods.items += _pod_waiting("ErrImagePull", "absent").items
    adapter.core.list_namespaced_pod.return_value = pods
    with pytest.raises(RuntimeError, match="ErrImagePull"):
        await adapter.wait_for_ready(provider_instance_id=workload.metadata.name, timeout=0)
    workload.status.ready_replicas = 2
    assert await adapter.wait_for_ready(provider_instance_id=workload.metadata.name)


@pytest.mark.asyncio
async def test_engine_network_and_secret_role_match_workload(adapter):
    await deploy(adapter, gpu_allocated=1)
    role = yaml.safe_load((DEPLOY / "orchestration-role.yaml").read_text())
    assert [
        set(rule["verbs"]) for rule in role["rules"] if "secrets" in rule["resources"]
    ] == [{"create", "delete"}]
    policy = yaml.safe_load((DEPLOY / "engine-network.yaml").read_text())["spec"]
    workload = _workload_of(adapter).spec.template
    assert policy["podSelector"]["matchLabels"].items() <= workload.metadata.labels.items()
    ingress, = policy["ingress"]
    assert ingress["ports"] == [{"port": _container_of(adapter).ports[0].name, "protocol": "TCP"}]
    assert all(peer["namespaceSelector"] and peer["podSelector"] for peer in ingress["from"])
