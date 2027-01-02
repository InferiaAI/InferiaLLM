from kubernetes import client, config
from kubernetes.utils.quantity import parse_quantity
from providers.k8s.profile import VllmProfile, load_profile
from orchestration import recipes
from orchestration.models.model_deployment.vllm_settings import (
    NON_CHAT_TASKS, revision_from, settings_for_dispatch,
)
from orchestration.provisioning.engine.base import (
    ProviderAdapter,
    AdapterType,
    PricingModel,
    ProviderCapabilities,
)
from typing import List, Dict, Optional
from dataclasses import replace
import asyncio
import functools
import json
import math
import os
import queue
import re
import shlex
import threading
import uuid
import logging
import time


async def _run_sync(func, *args, **kwargs):
    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(None, functools.partial(func, *args, **kwargs))

logger = logging.getLogger(__name__)

_DEFAULT_CACHE_SIZE = "50Gi"
_MODEL_VOLUME_NAME = "models"
_MIN_READY_ANNOTATION = "inferia.ai/min-ready-replicas"
_MAX_UNAVAILABLE_ANNOTATION = "inferia.ai/max-unavailable"
_MODEL_LOAD_SECONDS = 1800
_STARTUP_PERIOD = 10
_KV_EVENTS_PORT = 5556

_LOG_QUEUE_LIMIT = 2000
_LOG_BATCH_LIMIT = 500
_LOG_POLL_SECONDS = 0.1


def _close_quietly(response) -> None:
    if response is None:
        return
    for close in (response.close, response.release_conn):
        try:
            close()
        except Exception:
            pass

_KEDA_GROUP = "keda.sh"
_KEDA_VERSION = "v1alpha1"
_KEDA_PLURAL = "scaledobjects"

_DEFAULT_MAX_REPLICAS = 3
_DEFAULT_IN_FLIGHT_PER_REPLICA = 3
# A gate, not a goal: no scaling happens until P95 is past it.
_DEFAULT_P95_TARGET_SECONDS = 10
_DEFAULT_MIN_SAMPLES = 2
_METRIC_WINDOW = "2m"
# Overrides a Kubernetes default of 300s, which holds replicas long after
# the load that caused them has gone.
_SCALE_DOWN_STABILISATION_SECONDS = 30

# Ollama drops a model from memory 5 minutes after the last request, so the
# next one reloads from disk: 14.9s cold against 0.34s resident on qwen2:0.5b.
_DEFAULT_KEEP_ALIVE = "-1"


# Real `vllm serve` flags (checked against v0.22.1): an unknown one stops it starting.
_VLLM_VALUE_FLAGS = (
    "tensor_parallel_size", "pipeline_parallel_size",
    "dtype", "max_model_len", "max_num_seqs", "gpu_memory_utilization",
    "quantization", "kv_cache_dtype", "max_num_batched_tokens",
)
_VLLM_SWITCH_FLAGS = ("enforce_eager", "trust_remote_code")


def _ollama_startup(model_id: str, keep_alive: str):
    """Fetch the model, then load it before admitting the first request."""
    safe = shlex.quote(model_id)
    script = (
        "rm -f /tmp/inferia-ollama-loaded || exit 1; "
        "ollama serve & server=$!; "
        "until ollama list >/dev/null 2>&1; do kill -0 $server || exit 1; sleep 1; done; "
        f"ollama pull {safe} || exit 1; "
        f'ollama run {safe} "" </dev/null >/dev/null || exit 1; '
        ": > /tmp/inferia-ollama-loaded || exit 1; "
        'wait "$server"'
    )
    env = [client.V1EnvVar(name="OLLAMA_KEEP_ALIVE", value=keep_alive)]
    return ["/bin/sh", "-c"], [script], env


def _validate_event_publisher(
    model: str, port: int, image: str, expected_image: str, recipe_env: Dict,
) -> None:
    if not 1 <= port <= 65535 or port == _KV_EVENTS_PORT:
        raise ValueError("Choose a valid HTTP port other than the llm-d event port 5556")
    # Kubelet expands $(NAME) in args even without a shell. Only the
    # Downward API field may expand, and @ delimits the topic fields.
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*(?:/[A-Za-z0-9][A-Za-z0-9_.-]*)?", model):
        raise ValueError("llm-d events require a plain model ID or organization/model")
    if image != expected_image:
        raise ValueError("llm-d events require the operator's vLLM image")
    if "POD_IP" in recipe_env:
        raise ValueError("llm-d events reserve POD_IP for the downward API")


def _validate_model_env(env: Optional[Dict]) -> None:
    """Keep selection of runtime libraries, visible devices and mirror with the site."""
    supplied = env if env is not None else {}
    if not isinstance(supplied, dict) or set(supplied) - {"HF_TOKEN", "HF_ENDPOINT"}:
        raise ValueError("The cluster profile reserves the runtime environment for the operator")
    if "HF_ENDPOINT" in supplied:
        from orchestration.config import settings as site

        mirror = (site.model_mirror_base or "").rstrip("/")
        if not mirror or supplied["HF_ENDPOINT"] != mirror + "/hf":
            raise ValueError("The cluster profile requires the configured site mirror")


def _vllm_args(model_id: str, port: int, settings: Optional[Dict] = None):
    """Args only: the image's entrypoint is already `vllm serve`."""
    args = [
        model_id,
        "--served-model-name", model_id,
        "--host", "0.0.0.0",
        "--port", str(port),
    ]
    settings = settings or {}
    if settings.get("model_type") in ("embedding", "rerank"):
        args.extend(["--runner", "pooling"])
    if revision := revision_from(settings):
        for flag in ("--revision", "--tokenizer-revision", "--code-revision"):
            args.extend([flag, revision])
    for key in _VLLM_VALUE_FLAGS:
        if settings.get(key) is not None:
            args += ["--" + key.replace("_", "-"), str(settings[key])]
    for key in _VLLM_SWITCH_FLAGS:
        if settings.get(key) is True:
            args.append("--" + key.replace("_", "-"))
    prefix_caching = settings.get("enable_prefix_caching")
    if isinstance(prefix_caching, bool):
        args.append("--enable-prefix-caching" if prefix_caching else "--no-enable-prefix-caching")
    return args


def _scaler_query(deployment_id: str, p95_target: int, min_samples: int) -> str:
    """The Prometheus query KEDA scales on.

    Three terms multiplied, not three triggers: KEDA takes the MAXIMUM across
    triggers, so a second trigger could only raise the replica count and never
    hold it down. A guard has to gate the value inside one query.

    This trigger only requires a gateway scrape. The opt-in vLLM profile
    adds an independent demand trigger using engine metrics.
    """
    d = json.dumps(deployment_id)
    return (
        f'sum(inferia_upstream_in_flight_requests{{deployment={d}}})'
        " * (scalar(histogram_quantile(0.95, sum by (le) (rate("
        f'inferia_inference_duration_seconds_bucket{{deployment={d}}}'
        f"[{_METRIC_WINDOW}])))) > bool {p95_target})"
        f' * (scalar(sum(increase(inferia_inference_requests_total{{deployment={d}}}'
        f"[{_METRIC_WINDOW}]))) > bool {min_samples})"
    )


def _engine_demand_query(name: str, namespace: str) -> str:
    """Running plus queued work, even before a single completion is observed.

    Count each engine once if two scrape jobs observe the same pod. Leave
    missing series empty so KEDA can distinguish lost telemetry from idle GPUs.
    """
    labels = f'namespace={json.dumps(namespace)},inferia_instance={json.dumps(name)}'
    running = f"vllm:num_requests_running{{{labels}}}"
    waiting = f"vllm:num_requests_waiting{{{labels}}}"
    targets = f"up{{{labels}}}"
    # Sum a single scrape's pair before taking the maximum. Otherwise a
    # request moving from queued to running can be counted twice. Exclude
    # lingering samples from failed targets before combining scrapers.
    live = f"unless on (pod, job, instance, prometheus, prometheus_replica) ({targets} == 0)"
    demand = f"max by (pod, engine) (({running} + {waiting}) {live})"
    observed = f"group by (pod, engine) (({running} or {waiting}) {live})"
    # Missing an engine's pair or a whole discovered pod must prevent an
    # unsafe scale-in. A healthy second scrape of that pod still suffices.
    return (
        f"sum({demand}) unless on () "
        f"(({observed} unless {demand}) or ({targets} unless on (pod) {demand}))"
    )


def _scaled_object_body(
    name: str, deployment_id: str, metadata: Optional[Dict],
    profile: Optional[VllmProfile] = None,
) -> Dict:
    """A KEDA ScaledObject targeting the engine's StatefulSet."""
    md = metadata or {}

    def target(key, default, limit):
        value = md.get("autoscale_" + key, default)
        if isinstance(value, str) and value.isdecimal():
            value = int(value)
        if type(value) is not int or not 1 <= value <= limit:
            raise ValueError(f"autoscale_{key} must be an integer in [1, {limit}]")
        return value

    minimum = profile.min_replicas if profile else 1
    maximum = profile.max_replicas if profile else 50
    default_max = maximum if profile else _DEFAULT_MAX_REPLICAS
    max_replicas = target("max_replicas", default_max, maximum)
    if max_replicas < minimum:
        raise ValueError("autoscale_max_replicas is below the operator minimum")
    window = profile.warm_window_utc if profile else None
    if window and window.replicas > max_replicas:
        raise ValueError("Scheduled warm replicas exceed autoscale_max_replicas")
    per_replica = target("in_flight_per_replica", _DEFAULT_IN_FLIGHT_PER_REPLICA, 100)
    p95_target = target("p95_seconds", _DEFAULT_P95_TARGET_SECONDS, 300)
    min_samples = target("min_samples", _DEFAULT_MIN_SAMPLES, 1000)
    prom = os.environ.get("KEDA_PROMETHEUS_ADDRESS") or "http://prometheus.monitoring.svc.cluster.local:9090"
    if md.get("prometheus_address") and md["prometheus_address"] != prom:
        raise ValueError("Only the operator can set KEDA_PROMETHEUS_ADDRESS")

    body = {
        "apiVersion": f"{_KEDA_GROUP}/{_KEDA_VERSION}",
        "kind": "ScaledObject",
        "metadata": {"name": name, "labels": {"inferia-instance": name}},
        "spec": {
            "scaleTargetRef": {"kind": "StatefulSet", "name": name},
            "minReplicaCount": minimum,
            "maxReplicaCount": max_replicas,
            "advanced": {
                "horizontalPodAutoscalerConfig": {
                    "behavior": {
                        "scaleDown": {
                            "stabilizationWindowSeconds": (
                                profile.scale_down_seconds if profile
                                else _SCALE_DOWN_STABILISATION_SECONDS
                            ),
                        },
                        "scaleUp": {"stabilizationWindowSeconds": 0},
                    },
                },
            },
            "triggers": [
                {
                    "type": "prometheus",
                    "metadata": {
                        "serverAddress": prom,
                        # Per replica, not total: the HPA divides the query
                        # result by the current replica count.
                        "threshold": str(per_replica),
                        "query": _scaler_query(
                            deployment_id, p95_target, min_samples,
                        ),
                    },
                }
            ],
        },
    }
    if profile:
        body["spec"]["triggers"].append({
            "type": "prometheus",
            "metricType": "AverageValue",
            "metadata": {
                "serverAddress": prom,
                "query": _engine_demand_query(name, _namespace()),
                "threshold": str(per_replica),
                "ignoreNullValues": "false",
            },
        })
        if window:
            body["spec"]["triggers"].append(window.trigger())
    return body


def _probes(
    engine: str, port: int, model_id: Optional[str],
    health_path: Optional[str], load_seconds: int,
):
    """Startup, readiness and liveness probes for one engine.

    Three, because they answer different questions and want different budgets.

    Startup checks the engine under the controller's model load budget.
    Kubernetes runs neither of the others until it passes, so the slow check
    cannot interfere with the fast one.

    Readiness asks only whether the process accepts connections. It must not
    mean "is idle": a replica added under load that answers "busy" is removed
    from the Service for being under load, which is what the autoscaler just
    added it to handle. Backpressure belongs to the router, not the kubelet.

    Liveness restarts the pod, and a restart costs a full model load, so it is
    the most forgiving of the three.

    Every probe sets timeout_seconds. The default is 1, which an exec probe
    cannot meet on a busy node: the kubelet spawns a process through the
    container runtime, and that overhead sits on top of the command itself.
    """
    if health_path:
        def _action():
            return {
                "http_get": client.V1HTTPGetAction(path=health_path, port=port),
            }
    else:
        def _action():
            return {"tcp_socket": client.V1TCPSocketAction(port=port)}

    # Ollama opens its port before the model exists, so a port check would
    # pass with nothing served. Nothing else tells us the model arrived.
    startup_action = _action()
    if engine == "ollama" and model_id:
        safe = shlex.quote(model_id)
        startup_action = {"_exec": client.V1ExecAction(
            command=["/bin/sh", "-c", f"test -f /tmp/inferia-ollama-loaded && ollama show {safe} >/dev/null 2>&1"],
        )}

    startup = client.V1Probe(
        initial_delay_seconds=_STARTUP_PERIOD, period_seconds=_STARTUP_PERIOD,
        timeout_seconds=5, failure_threshold=load_seconds // _STARTUP_PERIOD,
        **startup_action,
    )
    readiness = client.V1Probe(
        period_seconds=10, timeout_seconds=5, failure_threshold=3, **_action(),
    )
    liveness = client.V1Probe(
        period_seconds=30, timeout_seconds=10, failure_threshold=5, **_action(),
    )
    return startup, readiness, liveness


def _engine_port(metadata: Optional[Dict], recipe: Optional[recipes.ResolvedRecipe] = None) -> int:
    """The port to expose, with deployment configuration winning."""
    md = metadata or {}
    if md.get("port"):
        return int(md["port"])
    return (recipe or _recipe_for(md)).port


def _namespace() -> str:
    """Where engine workloads run: the operator's K8S_NAMESPACE, never the request's."""
    return os.environ.get("K8S_NAMESPACE") or "default"


# The engine images the dashboard offers, any tag. Anything else needs the
# operator's K8S_ALLOWED_IMAGES.
_PLATFORM_REPOSITORIES = frozenset({
    "vllm/vllm-openai", "vllm/vllm-omni", "ollama/ollama", "michaelf34/infinity",
    "ghcr.io/huggingface/text-embeddings-inference",
    "pytorch/pytorch",
})


def _repository(image: str) -> str:
    """*image* without tag or digest, with Docker Hub's implicit prefixes
    dropped: ollama/ollama and docker.io/ollama/ollama are the same image."""
    name = image.split("@", 1)[0]
    head, _, last = name.rpartition("/")
    if ":" in last:  # a tag; a registry port sits in head
        last = last.split(":", 1)[0]
    name = f"{head}/{last}" if head else last
    for implicit in ("docker.io/", "index.docker.io/", "library/"):
        if name.startswith(implicit):
            name = name[len(implicit):]
    return name


def _check_image(image: str, recipe_image: Optional[str]) -> None:
    """A deployment may run its engine's recipe image, a platform engine image,
    or one the operator lists in K8S_ALLOWED_IMAGES: an exact image, a
    repository (any tag), or a prefix ending in "/" (a registry or org)."""
    repository = _repository(image)
    if image == recipe_image or repository in _PLATFORM_REPOSITORIES:
        return
    for entry in (e.strip() for e in os.environ.get("K8S_ALLOWED_IMAGES", "").split(",")):
        if not entry:
            continue
        if entry.endswith("/") and image.startswith(entry):
            return
        pinned = "@" in entry or ":" in entry.rsplit("/", 1)[-1]
        if entry == image or (not pinned and _repository(entry) == repository):
            return
    raise ValueError(
        f"image {image!r} is not allowed on this cluster; the operator can add it "
        f"to K8S_ALLOWED_IMAGES"
    )


def _custom_commands_allowed() -> bool:
    """A deployment's own container command runs anything the image holds,
    so it needs the operator's K8S_ALLOW_CUSTOM_COMMANDS."""
    return os.environ.get("K8S_ALLOW_CUSTOM_COMMANDS", "").strip().lower() in ("1", "true", "yes")


def _nodeport_host() -> str:
    """Require stable operator DNS, including Docker DNS for local kind."""
    host = os.getenv("K8S_NODEPORT_HOST", "").lower()
    if (
        not host or len(host) > 253
        or any(
            not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label)
            for label in host.split(".")
        )
        or re.fullmatch(r"(?:[0-9]+|0x[0-9a-f]+)", host.rsplit(".", 1)[-1])
        or host in {"localhost", "metadata", "metadata.goog", "metadata.google.internal",
                    "instance-data", "instance-data.ec2.internal"}
        or host.endswith(".localhost")
    ):
        raise ValueError("NodePort requires K8S_NODEPORT_HOST set to a stable DNS name without a port")
    return host


def _recipe_for(metadata: Optional[Dict]) -> recipes.ResolvedRecipe:
    md = metadata or {}
    return recipes.resolve(
        md.get("engine"), recipes.profile_for(md.get("gpu_allocated", 0)),
    )


# An engine image is tens of gigabytes: a first pull outlasts any readiness
# budget worth setting, so it gets its own.
_IMAGE_PULL_TIMEOUT_SECONDS = 2700

# Not started, nothing wrong: pulling the image or attaching the volume.
# Kubernetes offers no more specific status than this.
_PULL_WAITING_REASONS = {"ContainerCreating", "PodInitializing"}

# Pulls that will not succeed on their own, so waiting out the budget only
# delays the report.
_PULL_FAILED_REASONS = {
    "ErrImagePull",
    "ImagePullBackOff",
    "InvalidImageName",
    "ImageInspectError",
    "RegistryUnavailable",
}

# A crash on startup repeats on every restart, so waiting only delays the report.
_CRASHED_REASONS = {"CrashLoopBackOff"}


def _last_exit(status) -> str:
    """Exit code and last log line of the container's previous run."""
    try:
        term = status.last_state.terminated
        lines = [line for line in (term.message or "").splitlines() if line.strip()]
        last = lines[-1].strip()[:300] if lines else ""
        return f"exit code {term.exit_code}" + (f": {last}" if last else "")
    except Exception:
        return "CrashLoopBackOff"


class KubernetesAdapter(ProviderAdapter):
    """
    Kubernetes Adapter
    - Discovery: node capacity
    - Provisioning: create pod
    - Deprovisioning: delete pod
    """

    DISPLAY_NAME = "Kubernetes"
    DESCRIPTION = "Schedule a model in the configured cluster."
    POOL_MODE = "direct"
    CREDENTIAL_MODE = "none"
    ADAPTER_TYPE = AdapterType.ON_PREM

    CAPABILITIES = ProviderCapabilities(
        supports_log_streaming=False,  # Native K8s log streaming
        supports_confidential_compute=False,
        supports_spot_instances=False,
        supports_multi_gpu=True,
        is_ephemeral=False,  # On-prem nodes are managed by cluster admin
        requires_readiness_poll=True,
        readiness_timeout_seconds=_MODEL_LOAD_SECONDS,
        polling_interval_seconds=5,
        requires_sidecar=False,
        supports_direct_provisioning=True,
        pricing_model=PricingModel.FIXED,  # On-prem typically has fixed costs
        features={
            "native_k8s": True,
            "pinned_weights": True,
            "recipe_engines": ["vllm", "ollama"],
            "external_scaling": True,
            "pod_based": True,
            "persistent_volumes": True,
            "namespace_isolation": True,
        },
    )

    @staticmethod
    def _model_load_timeout() -> int:
        raw = os.environ.get("K8S_MODEL_LOAD_TIMEOUT_SECONDS") or str(_MODEL_LOAD_SECONDS)
        if not raw.isdecimal() or len(raw) > 5 or not 60 <= int(raw) <= 21600 or int(raw) % _STARTUP_PERIOD:
            raise ValueError("K8S_MODEL_LOAD_TIMEOUT_SECONDS must be a multiple of 10 from 60 to 21600")
        return int(raw)

    @classmethod
    def get_capabilities(cls) -> ProviderCapabilities:
        features = cls.CAPABILITIES.features
        profile = load_profile()
        if profile and profile.uses_rocm:
            features = {**features, "recipe_engines": ["vllm"]}
        return replace(cls.CAPABILITIES, readiness_timeout_seconds=cls._model_load_timeout(), features=features)

    def __init__(self):
        # An explicit cluster selection must fail closed if invalid. Never
        # retry a named context against another cluster's service account.
        path = os.environ.get("K8S_CONFIG_PATH")
        context = os.environ.get("K8S_CONTEXT")
        if path or context or os.environ.get("KUBECONFIG"):
            api = config.new_client_from_config(
                config_file=path, context=context, persist_config=False,
            )
        elif os.environ.get("KUBERNETES_SERVICE_HOST"):
            config.load_incluster_config()
            api = client.ApiClient()
        else:
            api = config.new_client_from_config(persist_config=False)

        self.core = client.CoreV1Api(api)
        self.apps = client.AppsV1Api(api)
        self.policy = client.PolicyV1Api(api)
        self.custom = client.CustomObjectsApi(api)

    # -----------------------------------------------------
    # DISCOVER RESOURCES
    # -----------------------------------------------------
    async def discover_resources(self) -> List[Dict]:
        """
        Discover available node capacity.
        """
        profile = load_profile()
        try:
            nodes = (await _run_sync(self.core.list_node)).items

            resources = []

            for node in nodes:
                if not node.status or (node.spec and node.spec.unschedulable):
                    continue
                if profile and not any(
                    condition.type == "Ready" and condition.status == "True"
                    for condition in node.status.conditions or ()
                ):
                    continue
                if profile and not profile.node_selector.items() <= (node.metadata.labels or {}).items():
                    continue
                capacity = node.status.allocatable or ({} if profile else node.status.capacity or {})
                cpu = int(parse_quantity(capacity.get("cpu", "0")))
                memory = int(parse_quantity(capacity.get("memory", "0")) / (1024 ** 3))
                # Match provisioning even on a mixed cluster with no site profile.
                resource = profile.gpu_resource if profile else "nvidia.com/gpu"
                gpu = int(capacity.get(resource, 0))
                gpu_type = resource.split(".", 1)[0] if gpu else None
                if profile and not gpu:
                    continue

                resources.append(
                    {
                        "provider": "k8s",
                        "provider_resource_id": f"k8s-node-{node.metadata.name}",
                        "gpu_type": gpu_type,
                        "gpu_count": gpu,
                        "gpu_memory_gb": None,
                        "vcpu": cpu,
                        "ram_gb": memory,
                        "region": "local",
                        "pricing_model": self.CAPABILITIES.pricing_model.value,
                        "price_per_hour": 0.0,
                        "metadata": {
                            "node": node.metadata.name,
                        },
                    }
                )

            return resources

        except Exception:
            logger.exception("Kubernetes resource discovery error")
            return []

    # -----------------------------------------------------
    # PROVISION NODE (CREATE POD)
    # -----------------------------------------------------
    async def provision_node(
        self,
        *,
        provider_resource_id: str,
        pool_id: str,
        region: Optional[str] = None,
        use_spot: bool = False,
        metadata: Optional[Dict] = None,
        provider_credential_name: Optional[str] = None,
    ) -> Dict:
        """
        Provision a compute node by creating a Kubernetes pod.
        """
        pod_name = f"inferia-worker-{uuid.uuid4().hex[:16]}"
        namespace = _namespace()
        md = metadata or {}
        _engine = str(md.get("engine") or "").lower()
        _model = md.get("model_id")
        profile = load_profile()
        if _engine != "vllm":
            if profile and profile.uses_rocm and md.get("gpu_allocated"):
                raise ValueError("The AMD GPU profile supports vLLM only")
            profile = None
        runtime = md.get("config")
        if profile and isinstance(runtime, dict) and runtime.get("model_type") in NON_CHAT_TASKS:
            # Keep placement and scaling policy. Pooling and speech encoders
            # cannot publish or transfer the chat profile's prefix cache.
            profile = profile.model_copy(update={"llm_d_kv_events": False, "lmcache_cpu_gb": 0})
        scaled_object = None
        if md.get("autoscale"):
            scaled_object = _scaled_object_body(
                pod_name, str(md.get("deployment_id") or pod_name), md, profile,
            )
        asked = md.get("namespace")
        if asked and str(asked) != namespace:
            raise ValueError(
                f"namespace {asked!r} is not allowed; deployments run in {namespace!r}"
            )
        # Kubernetes "command" REPLACES the image entrypoint, so "cmd" maps to
        # args instead: ollama/ollama is ENTRYPOINT /bin/ollama + CMD ["serve"],
        # and passing ["serve"] as command execs a binary named "serve".
        def _as_list(v):
            if v is None:
                return None
            return v if isinstance(v, list) else [v]

        args = _as_list(md.get("cmd"))
        command = _as_list(md.get("command"))
        if _engine == "vllm" and revision_from(md):
            if args is not None or command is not None or not _model:
                raise ValueError("a pinned vLLM revision requires a model ID and the standard entrypoint")
            _model = str(_model).removeprefix("hf://")

        # Extract resource requirements from metadata
        gpu_allocated = md.get("gpu_allocated", 0)
        if profile:
            if type(gpu_allocated) is not int or gpu_allocated < 1:
                raise ValueError("vLLM requires a positive GPU allocation")
            if not isinstance(_model, str) or not _model.strip() or _model.startswith("-"):
                raise ValueError("the vLLM profile requires a model ID")
            if args is not None or command is not None:
                raise ValueError("the vLLM profile requires the standard entrypoint")
        rocm = profile is not None and profile.uses_rocm
        recipe = recipes.resolve("vllm", "rocm") if rocm else _recipe_for(metadata)
        image = md.get("image")
        if profile and (profile.image or rocm):
            selected = profile.image or recipe.image
            if image and image != selected:
                raise ValueError("the deployment image differs from the vLLM profile")
            image = selected
        elif image:
            _check_image(str(image), recipe.image)
        if profile and not (image or recipe.image):
            raise ValueError("the vLLM profile requires an image")
        image = image or recipe.image
        if not image:
            raise ValueError("Choose a recipe with an engine image for this cluster")
        if profile:
            profile.check_image(image)
        # A broad image allowance must not convey permission to receive a
        # named HF credential or custom recipe secrets. Only the exact
        # operator-selected image may receive these values.
        if (
            (md.get("env") or set(recipe.env) - {"LD_LIBRARY_PATH"})
            and image != recipe.image
            and not (profile and image == profile.image)
            and image not in {
                entry.strip() for entry in os.getenv("K8S_ALLOWED_IMAGES", "").split(",")
                if "@" in entry or ":" in entry.rsplit("/", 1)[-1]
            }
        ):
            raise ValueError("Custom environment requires an exact image in K8S_ALLOWED_IMAGES")
        ram_gb_allocated = md.get("ram_gb_allocated") or recipe.memory_gb or 1
        if profile and profile.lmcache_cpu_gb:
            # Each rank can allocate its own offload buffer.
            ram_gb_allocated = int(ram_gb_allocated) + profile.lmcache_cpu_gb * gpu_allocated

        # Preserve the recipe's CPU request. Inventory records whole cores only.
        cpu_request = str(md.get("vcpu_allocated") or recipe.cpu_request or "500m")
        vcpu_allocated = math.ceil(parse_quantity(cpu_request))
        memory = f"{ram_gb_allocated}Gi"

        resource_requests = {"cpu": cpu_request, "memory": memory}

        # Memory keeps its ceiling: an OOM kill is contained, a node running
        # out of memory is not. CPU gets one only where the CPU is the
        # accelerator - see the recipe file for why.
        resource_limits = {"memory": memory}
        if not recipe.cpu_burstable:
            resource_limits["cpu"] = cpu_request

        if gpu_allocated > 0:
            accelerator = profile.gpu_resource if profile else "nvidia.com/gpu"
            # ResourceQuota meters requests.<resource> across all pods, including
            # new replicas created directly by the StatefulSet controller.
            resource_requests[accelerator] = resource_limits[accelerator] = str(gpu_allocated)

        port = _engine_port(metadata, recipe)
        kv_events = profile is not None and profile.llm_d_kv_events
        if kv_events or rocm:
            _validate_model_env(md.get("env"))
        if kv_events:
            _validate_event_publisher(
                _model, port, image, profile.image or recipe.image, recipe.env,
            )
        labels = {
            "inferia": "worker",
            "pool_id": str(pool_id),
            # Nothing addresses a pod by name; everything selects on this.
            "inferia-instance": pod_name,
        }

        if profile:
            labels["inferia-engine"] = "vllm"
        env_values = dict(recipe.env)
        drain_vllm = False
        if _engine == "ollama" and _model:
            keep_alive = str(
                (metadata or {}).get("keep_alive") or _DEFAULT_KEEP_ALIVE
            )
            command, args, extra = _ollama_startup(_model, keep_alive)
            env_values.update({e.name: e.value for e in extra})
        elif _engine == "vllm" and _model and args is None and command is None:
            settings = await settings_for_dispatch(
                metadata, _model, (md.get("env") or {}).get("HF_TOKEN"),
            )
            if profile:
                profile.configure_parallelism(settings, md, gpu_allocated)
            if kv_events:
                if settings.get("enable_prefix_caching") is False:
                    raise ValueError("llm-d events require prefix caching")
                settings["enable_prefix_caching"] = True
            args = _vllm_args(_model, port, settings)
            if kv_events:
                labels["inferia-kv-events"] = "llm-d"
                args.extend(["--kv-events-config", json.dumps({
                    "enable_kv_cache_events": True,
                    "publisher": "zmq",
                    "endpoint": f"tcp://*:{_KV_EVENTS_PORT}",
                    "topic": f"kv@$(POD_IP):{port}@{_model}",
                })])
            # Limit the flag to the verified upstream image and entrypoint.
            # Older engines, custom commands and private images may reject it.
            drain_vllm = (
                _repository(image) == ("vllm/vllm-openai-rocm" if rocm else "vllm/vllm-openai")
                and image.partition("@")[0].endswith(":v0.22.1")
                and ("@" not in image or image == recipe.image)
            )
            if drain_vllm:
                args.extend(["--shutdown-timeout", "90"])
            if profile and profile.lmcache_cpu_gb:
                args.extend(["--kv-transfer-config", json.dumps({
                    "kv_connector": "LMCacheConnectorV1", "kv_role": "kv_both",
                })])
                env_values.update({
                    "LMCACHE_LOCAL_CPU": "True",
                    "LMCACHE_MAX_LOCAL_CPU_SIZE": str(profile.lmcache_cpu_gb),
                })
        elif (args is not None or command is not None) and not _custom_commands_allowed():
            # Ollama's own start-up replaces whatever the dashboard sent.
            raise ValueError(
                "a custom container command is not allowed on this cluster; the "
                "operator can set K8S_ALLOW_CUSTOM_COMMANDS=true"
            )

        # Last, so the deployment's values win.
        config_env = md.get("env")
        if isinstance(config_env, dict):
            if profile and any(str(k).startswith("LMCACHE_") for k in config_env):
                raise ValueError("LMCache is configured by the operator")
            env_values.update({str(k): str(v) for k, v in config_env.items()})
        if _engine in {"vllm", "vllm-omni"}:
            # The same per-deployment credential used by provider_auth. Never
            # put the platform's privileged INTERNAL_API_KEY in a model pod.
            key = md.get("api_key")
            if not isinstance(key, str) or not key or not all("!" <= c <= "~" for c in key):
                raise ValueError("vLLM requires a valid deployment API key")
            if "VLLM_API_KEY" in env_values or any(
                str(arg).split("=", 1)[0].replace("_", "-") == "--api-key"
                for arg in (command or []) + (args or [])
            ):
                raise ValueError("Only the deployment API key can configure vLLM authentication")
            env_values["VLLM_API_KEY"] = key
        # Custom environment names can also carry credentials. Keep every
        # value out of StatefulSet and Pod specs instead of guessing by name.
        secret_name = f"{pod_name}-env"
        env = [
            client.V1EnvVar(name=k, value_from=client.V1EnvVarSource(
                secret_key_ref=client.V1SecretKeySelector(name=secret_name, key=k),
            )) for k in sorted(env_values)
        ]
        ports = [client.V1ContainerPort(container_port=port, name="http")]
        if kv_events:
            env.append(client.V1EnvVar(
                name="POD_IP",
                value_from=client.V1EnvVarSource(field_ref=client.V1ObjectFieldSelector(
                    api_version="v1", field_path="status.podIP",
                )),
            ))
            # Subscribers discover pods individually. The Service stays HTTP-only.
            ports.append(client.V1ContainerPort(
                container_port=_KV_EVENTS_PORT, name="kv-events", protocol="TCP",
            ))

        startup, readiness, liveness = _probes(
            _engine, port, _model, recipe.health_path or ("/health" if profile else None),
            self._model_load_timeout(),
        )

        container = client.V1Container(
            name="worker",
            image=image,
            # Explicit, because Kubernetes otherwise infers it from the tag:
            # a `latest` tag means Always, and Always fails the container when
            # the registry cannot be reached even if the image is on the node.
            image_pull_policy=recipe.image_pull_policy,
            command=command,
            args=args,
            env=env or None,
            ports=ports,
            resources=client.V1ResourceRequirements(
                requests=resource_requests,
                limits=resource_limits,
            ),
            startup_probe=startup,
            readiness_probe=readiness,
            liveness_probe=liveness,
            # A crash keeps the tail of its logs, so wait_for_ready can say why.
            termination_message_policy="FallbackToLogsOnError",
        )

        # A template, not one shared claim: ReadWriteOnce binds to a single
        # node, so replicas placed anywhere else could not start.
        model_dir = recipe.model_dir
        claim_templates = None
        if model_dir:
            size = str(md.get("model_cache_size") or _DEFAULT_CACHE_SIZE)
            if profile and profile.model_cache_gib is not None:
                size = f"{profile.model_cache_gib}Gi"
            claim_templates = [
                client.V1PersistentVolumeClaim(
                    metadata=client.V1ObjectMeta(
                        name=_MODEL_VOLUME_NAME, labels=labels,
                    ),
                    spec=client.V1PersistentVolumeClaimSpec(
                        access_modes=["ReadWriteOnce"],
                        storage_class_name=profile.storage_class if profile else None,
                        resources=client.V1VolumeResourceRequirements(
                            requests={"storage": size},
                        ),
                    ),
                )
            ]
            container.volume_mounts = [
                client.V1VolumeMount(
                    name=_MODEL_VOLUME_NAME, mount_path=model_dir,
                )
            ]

        pod = client.V1PodSpec(containers=[container], automount_service_account_token=False)
        if drain_vllm or profile:
            pod.termination_grace_period_seconds = 120
        if drain_vllm:
            # Give endpoint removal a head start before SIGTERM. Both the hook
            # and vLLM's drain consume the pod's termination grace period.
            container.lifecycle = client.V1Lifecycle(
                pre_stop=client.V1LifecycleHandler(
                    _exec=client.V1ExecAction(command=["/bin/sleep", "5"]),
                ),
            )
        elif profile:
            # Private images may be distroless. Ask kubelet to wait while
            # endpoint pickers drop the retiring pod without invoking a shell.
            container.lifecycle = client.V1Lifecycle(
                pre_stop=client.V1LifecycleHandler(sleep=client.V1SleepAction(seconds=5))
            )
        if profile:
            pod.node_selector = profile.node_selector or None
            if profile.device_group_ids:
                pod.security_context = client.V1PodSecurityContext(
                    supplemental_groups=profile.device_group_ids,
                )
            pod.topology_spread_constraints = [client.V1TopologySpreadConstraint(
                max_skew=1,
                topology_key="kubernetes.io/hostname",
                when_unsatisfiable="ScheduleAnyway",
                label_selector=client.V1LabelSelector(match_labels={"inferia-instance": pod_name}),
            )]
            container.security_context = client.V1SecurityContext(
                allow_privilege_escalation=False,
                capabilities=client.V1Capabilities(drop=["ALL"]),
            )
            # Parallel ranks share memory within the pod. The tmpfs counts
            # towards the pod memory limit. Avoid host IPC.
            if gpu_allocated > 1:
                pod.volumes = [client.V1Volume(
                    name="shm", empty_dir=client.V1EmptyDirVolumeSource(
                        medium="Memory", size_limit="2Gi",
                    ),
                )]
                container.volume_mounts = [
                    *(container.volume_mounts or []),
                    client.V1VolumeMount(name="shm", mount_path="/dev/shm"),
                ]

        # Preserve the rollout floor independently of KEDA changing the
        # desired count and the operator updating the profile on disk.
        minimum = scaled_object["spec"]["minReplicaCount"] if scaled_object else 1
        workload = client.V1StatefulSet(
            api_version="apps/v1", kind="StatefulSet",
            metadata=client.V1ObjectMeta(
                name=pod_name, labels=labels,
                annotations={_MIN_READY_ANNOTATION: str(minimum)} if profile else None,
            ),
            spec=client.V1StatefulSetSpec(
                replicas=minimum,
                service_name=pod_name,
                selector=client.V1LabelSelector(
                    match_labels={"inferia-instance": pod_name},
                ),
                template=client.V1PodTemplateSpec(
                    metadata=client.V1ObjectMeta(labels=labels),
                    # Engines never call the Kubernetes API, so they get no token for it.
                    spec=pod,
                ),
                volume_claim_templates=claim_templates,
                # Reuse caches on scale-in. Also collect claims if an
                # interrupted create races the explicit rollback sweep.
                persistent_volume_claim_retention_policy=(
                    client.V1StatefulSetPersistentVolumeClaimRetentionPolicy(
                        when_scaled="Retain", when_deleted="Delete",
                    ) if claim_templates else None
                ),
                # The default waits for each ordinal in turn, which here
                # would serialise one model load per replica.
                pod_management_policy="Parallel",
            ),
        )

        # A cluster-internal address only resolves for a control plane inside
        # the cluster, so this is an operator setting rather than a per-model
        # one; a deployment can't choose, say, a public LoadBalancer.
        service_type = str(os.environ.get("K8S_SERVICE_TYPE") or "ClusterIP")
        asked_type = md.get("service_type")
        if asked_type and str(asked_type) != service_type:
            raise ValueError(
                f"service type {asked_type!r} is not allowed; this cluster uses "
                f"{service_type!r} (K8S_SERVICE_TYPE)"
            )
        if service_type == "NodePort":
            _nodeport_host()  # Fail before creating a Service or allocating GPUs.
        elif service_type != "ClusterIP":
            raise ValueError("K8S_SERVICE_TYPE must be ClusterIP or NodePort")
        # Fixed deployments always start a single replica, regardless of the
        # site's autoscaling floor. An eviction budget applies only to fleets.
        max_unavailable = profile.max_unavailable if scaled_object and profile else None
        service = client.V1Service(
            api_version="v1", kind="Service",
            metadata=client.V1ObjectMeta(
                name=pod_name, labels=labels,
                annotations={_MAX_UNAVAILABLE_ANNOTATION: str(max_unavailable)}
                if max_unavailable is not None else None,
            ),
            spec=client.V1ServiceSpec(
                selector={"inferia-instance": pod_name},
                ports=[client.V1ServicePort(port=port, target_port=port, name="http")],
                type=service_type,
            ),
        )

        # First, so a failure below rolls back an empty Service rather than
        # a running workload.
        created = await _run_sync(
            self.core.create_namespaced_service,
            namespace=namespace, body=service,
        )

        rollback = [(self.core.delete_namespaced_service, pod_name)]
        try:
            # Cancelling _run_sync cannot stop an in-flight API write. Attach
            # dependents to this exact Service so Kubernetes can collect even
            # a late create after rollback, without deleting by name on conflict.
            if not created.metadata.uid:
                raise RuntimeError("Kubernetes Service creation returned no UID")
            owner = client.V1OwnerReference(
                api_version="v1", kind="Service", name=pod_name, uid=created.metadata.uid,
            )
            workload.metadata.owner_references = [owner]
            if scaled_object:
                scaled_object["metadata"]["ownerReferences"] = [owner]
            if max_unavailable is not None:
                budget = client.V1PodDisruptionBudget(
                    api_version="policy/v1", kind="PodDisruptionBudget",
                    metadata=client.V1ObjectMeta(
                        name=pod_name, labels=labels, owner_references=[owner],
                    ),
                    spec=client.V1PodDisruptionBudgetSpec(
                        max_unavailable=max_unavailable,
                        selector=workload.spec.selector,
                    ),
                )
                await _run_sync(
                    self.policy.create_namespaced_pod_disruption_budget,
                    namespace=namespace, body=budget,
                )
                rollback.append((self.policy.delete_namespaced_pod_disruption_budget, pod_name))
            if env_values:
                secret = client.V1Secret(
                    metadata=client.V1ObjectMeta(
                        name=secret_name, labels=labels, owner_references=[owner],
                    ),
                    type="Opaque", immutable=True, string_data=env_values,
                )
                try:
                    await _run_sync(
                        self.core.create_namespaced_secret, namespace=namespace, body=secret,
                    )
                except Exception:
                    # Admission error bodies can echo the submitted object.
                    raise RuntimeError("Kubernetes engine Secret creation failed") from None
                rollback.append((self.core.delete_namespaced_secret, secret_name))
            await _run_sync(
                self.apps.create_namespaced_stateful_set,
                namespace=namespace, body=workload,
            )
        except (Exception, asyncio.CancelledError):
            for delete, name in reversed(rollback):
                try:
                    await self._delete_quietly(delete, name, namespace)
                except Exception:
                    logger.exception("Kubernetes rollback incomplete for %s", name)
            raise

        # Until provision_node returns, the caller has no instance id for
        # compensating deletion. A failed Service read must not strand GPUs.
        try:
            expose_url = await self._resolve_url(pod_name, namespace)
            if scaled_object:
                await self._create_scaled_object(
                    pod_name, namespace, scaled_object, required=profile is not None,
                )
        except (Exception, asyncio.CancelledError):
            try:
                await self.deprovision_node(provider_instance_id=pod_name)
            except Exception:
                logger.exception("k8s: rollback incomplete for %s", pod_name)
            raise

        return {
            "provider": "k8s",
            "provider_instance_id": pod_name,
            "instance_type": provider_resource_id,
            "hostname": pod_name,
            "expose_url": expose_url,
            "gpu_total": gpu_allocated,
            "vcpu_total": vcpu_allocated,
            "ram_gb_total": ram_gb_allocated,
            "node_class": "fixed",
            "metadata": {
                "namespace": namespace,
                "pool_id": str(pool_id),
                "image": image,
                "port": port,
            },
        }

    # -----------------------------------------------------
    # HELPERS
    # -----------------------------------------------------
    async def _resolve_url(self, name: str, namespace: str) -> str:
        """The address to reach this workload on, read back from the Service.

        Store only a stable name. A node selected by IP at deployment time
        becomes stale as soon as that node is replaced or renumbered.
        """
        svc = await _run_sync(
            self.core.read_namespaced_service, name=name, namespace=namespace,
        )
        spec_port = svc.spec.ports[0]

        if svc.spec.type == "ClusterIP":
            return f"http://{name}.{namespace}.svc.cluster.local:{spec_port.port}"
        if svc.spec.type != "NodePort":
            raise RuntimeError(f"unsupported Kubernetes service type for {name}")
        node_port = spec_port.node_port
        if type(node_port) is not int or not 1 <= node_port <= 65535:
            raise RuntimeError(f"no valid NodePort allocated for service {name}")
        return f"http://{_nodeport_host()}:{node_port}"

    async def _create_scaled_object(
        self, name: str, namespace: str, body: Dict, *, required: bool,
    ) -> None:
        """Hand the workload to KEDA.

        Existing installs keep best-effort autoscaling. The operator-managed
        vLLM profile requires successful creation when autoscaling is requested.
        """
        try:
            await _run_sync(
                self.custom.create_namespaced_custom_object,
                group=_KEDA_GROUP,
                version=_KEDA_VERSION,
                namespace=namespace,
                plural=_KEDA_PLURAL,
                body=body,
            )
        except Exception:
            if required:
                raise
            logger.exception(
                "k8s: could not create a ScaledObject for %s; the deployment "
                "will run without autoscaling", name,
            )

    async def _delete_scaled_object(self, name: str, namespace: str) -> None:
        """Remove it whether or not one was created.

        A ScaledObject left behind keeps KEDA reconciling a workload that no
        longer exists, and deprovision cannot tell whether autoscaling was on.
        """
        try:
            await _run_sync(
                self.custom.delete_namespaced_custom_object,
                group=_KEDA_GROUP,
                version=_KEDA_VERSION,
                namespace=namespace,
                plural=_KEDA_PLURAL,
                name=name,
            )
        except client.exceptions.ApiException as e:
            # 404 is the usual case: autoscaling was off, or KEDA is absent.
            if e.status != 404:
                raise

    async def _delete_quietly(self, fn, name: str, namespace: str):
        """Delete and swallow a 404. Used on rollback and deprovision, where a
        missing object is the outcome we wanted."""
        try:
            return await _run_sync(fn, name=name, namespace=namespace)
        except client.exceptions.ApiException as e:
            if e.status != 404:
                raise

    async def _pod_name_for(self, provider_instance_id: str, namespace: str):
        """Resolve a pod behind the workload. Selected by label rather than
        by name, so it still returns one once there is more than one replica."""
        pods = await _run_sync(
            self.core.list_namespaced_pod,
            namespace=namespace,
            label_selector=f"inferia-instance={provider_instance_id}",
        )
        if not pods.items:
            return None
        return pods.items[0].metadata.name

    # -----------------------------------------------------
    # WAIT FOR READY
    # -----------------------------------------------------
    async def wait_for_ready(
        self,
        *,
        provider_instance_id: str,
        timeout: Optional[int] = None,
        provider_credential_name: Optional[str] = None,
    ) -> str:
        """Wait until the StatefulSet meets its initial readiness floor.

        Returns the Service address, which is what the router connects to.
        Readiness comes from the container probe, so a replica counted here has
        an open port rather than merely a scheduled pod.

        ``timeout`` covers loading the model, not pulling the image: that is
        excluded and capped separately.
        """
        import asyncio

        if timeout is None:
            timeout = self._model_load_timeout()
        start = time.time()
        poll_interval = self.CAPABILITIES.polling_interval_seconds
        namespace = _namespace()
        pulling_seconds = 0.0
        last_poll = start
        minimum = 1

        while True:
            try:
                sts = await _run_sync(
                    self.apps.read_namespaced_stateful_set,
                    name=provider_instance_id, namespace=namespace,
                )

                annotations = sts.metadata.annotations or {}
                minimum = max(1, int(annotations.get(_MIN_READY_ANNOTATION, 1)))
                if (sts.status.ready_replicas or 0) >= minimum:
                    return await self._resolve_url(
                        provider_instance_id, namespace,
                    )

            except client.exceptions.ApiException as e:
                if e.status == 404:
                    logger.warning(
                        "k8s: statefulset %s not found yet, waiting",
                        provider_instance_id,
                    )
                else:
                    raise
            except Exception as e:
                logger.warning("k8s: error checking statefulset status: %s", e)

            now = time.time()
            state, detail = await self._start_state(
                provider_instance_id, namespace,
            )
            if state == "failed":
                raise RuntimeError(
                    f"StatefulSet {provider_instance_id} cannot pull its "
                    f"image: {detail}"
                )
            if state == "crashed":
                raise RuntimeError(
                    f"StatefulSet {provider_instance_id} keeps exiting on "
                    f"start: {detail}"
                )
            if state == "pulling":
                pulling_seconds += now - last_poll
                if pulling_seconds > _IMAGE_PULL_TIMEOUT_SECONDS:
                    raise RuntimeError(
                        f"StatefulSet {provider_instance_id} had not started "
                        f"its container after {_IMAGE_PULL_TIMEOUT_SECONDS}s "
                        f"(image pull or volume)"
                    )
            last_poll = now

            if now - start - pulling_seconds > timeout:
                reason = "no ready replica" if minimum == 1 else f"fewer than {minimum} ready replicas"
                raise RuntimeError(
                    f"StatefulSet {provider_instance_id} had {reason} within {timeout}s"
                )

            await asyncio.sleep(poll_interval)

    async def _start_state(self, name: str, namespace: str):
        """Return any startup failure before accounting for pending pulls.

        An unreadable pod returns "running", which is the old behaviour.
        """
        try:
            pods = await _run_sync(
                self.core.list_namespaced_pod,
                namespace=namespace,
                label_selector=f"inferia-instance={name}",
            )
        except Exception:
            return "running", ""

        pulling = False
        for pod in pods.items:
            statuses = pod.status.container_statuses
            if not statuses:
                continue
            status = statuses[0]
            waiting = status.state.waiting if status.state else None
            if not waiting:
                continue
            reason = waiting.reason
            if reason in _PULL_FAILED_REASONS:
                return "failed", f"{reason}: {waiting.message or ''}".strip(": ")
            if reason in _CRASHED_REASONS:
                return "crashed", _last_exit(status)
            pulling |= reason in _PULL_WAITING_REASONS
        return ("pulling" if pulling else "running"), ""

    # -----------------------------------------------------
    # DEPROVISION NODE
    # -----------------------------------------------------
    async def deprovision_node(
        self,
        *,
        provider_instance_id: str,
        provider_credential_name: Optional[str] = None,
    ) -> None:
        """Delete the scaler, workload, Service, budget, Secret and model volumes.

        All are removed even if one is already gone, so a partially created
        node leaves nothing behind.
        """
        namespace = _namespace()
        # A KEDA RBAC error must never block GPU release. Report the first
        # failed step after attempting the independent cleanups.
        failure = None
        for delete in (
            self._delete_scaled_object,
            functools.partial(self._delete_quietly, self.apps.delete_namespaced_stateful_set),
            self._delete_service,
            self._delete_env,
            self._delete_claims,
        ):
            try:
                await delete(provider_instance_id, namespace)
            except Exception as exc:
                logger.exception("Kubernetes deprovision error for %s", provider_instance_id)
                failure = failure or exc
        if failure:
            raise failure

    async def _delete_service(self, name: str, namespace: str) -> None:
        # Use the original Service, even if the operator has since changed
        # profiles. Its UID owner reference also covers late or lost responses.
        service = await self._delete_quietly(self.core.delete_namespaced_service, name, namespace)
        if service and service.metadata and _MAX_UNAVAILABLE_ANNOTATION in (service.metadata.annotations or {}):
            await self._delete_quietly(
                self.policy.delete_namespaced_pod_disruption_budget, name, namespace,
            )

    async def _delete_env(self, name: str, namespace: str) -> None:
        await self._delete_quietly(self.core.delete_namespaced_secret, f"{name}-env", namespace)

    async def _delete_claims(self, name: str, namespace: str) -> None:
        # StatefulSet deletion leaves per-ordinal claims behind.
        await _run_sync(
            self.core.delete_collection_namespaced_persistent_volume_claim,
            namespace=namespace,
            label_selector=f"inferia-instance={name}",
        )

    # -----------------------------------------------------
    # LOGS
    # -----------------------------------------------------
    async def get_logs(
        self,
        *,
        provider_instance_id: str,
        provider_credential_name: Optional[str] = None,
    ) -> Dict:
        """Fetch logs from the pod behind the StatefulSet.

        provider_instance_id names the StatefulSet, not a pod, so the pod is
        resolved through its label.
        """
        namespace = _namespace()
        try:
            pod_name = await self._pod_name_for(provider_instance_id, namespace)
            if not pod_name:
                return {"logs": [f"No pod yet for {provider_instance_id}"]}

            logs = await _run_sync(
                self.core.read_namespaced_pod_log,
                name=pod_name, namespace=namespace, tail_lines=100,
            )
            return {"logs": logs.split("\n")}
        except Exception as e:
            logger.exception("Kubernetes get_logs error")
            return {"logs": [f"Error fetching logs: {str(e)}"]}

    async def get_log_streaming_info(
        self,
        *,
        provider_instance_id: str,
        provider_credential_name: Optional[str] = None,
    ) -> Dict:
        """Point the dashboard at the control plane's log socket.

        The instance is named rather than the pod: a StatefulSet replaces its
        pod, so the name is resolved when the socket opens and again on a
        reconnect. The /api prefix belongs to the dashboard's toWsUrl.
        """
        return {
            "ws_url": "/v1/deployment/ws",
            "provider": "k8s",
            "subscription": {
                "type": "subscribe_logs",
                "provider": "k8s",
                "instance": provider_instance_id,
                "namespace": _namespace(),
            },
            "supported": True,
        }

    async def stream_logs(
        self,
        *,
        instance: str,
        namespace: str = "default",
        tail_lines: int = 200,
    ):
        """Yield log lines from the instance's pod until the caller stops.

        The client's follow stream blocks, so one dedicated thread opens it and
        reads it, handing lines over through a queue the caller drains in
        batches. Nothing here touches the shared executor or schedules work on
        the event loop per line, so a stream cannot starve the rest of the
        service however long it runs.
        """
        if namespace != _namespace():
            raise ValueError("log stream namespace must match K8S_NAMESPACE")
        pod = await self._pod_name_for(instance, namespace)
        if not pod:
            raise RuntimeError(f"no pod found for {instance} in {namespace}")

        lines: queue.Queue = queue.Queue(maxsize=_LOG_QUEUE_LIMIT)
        ended = threading.Event()
        holder: Dict = {}

        def pump():
            response = None
            try:
                # Not _run_sync: that shares asyncio's default executor with
                # every other Kubernetes call, and a follow stream would hold
                # one of those threads for its whole lifetime.
                response = self.core.read_namespaced_pod_log(
                    name=pod,
                    namespace=namespace,
                    follow=True,
                    tail_lines=tail_lines,
                    _preload_content=False,
                )
                holder["response"] = response
                for chunk in response.stream():
                    for line in chunk.decode("utf-8", "replace").splitlines():
                        try:
                            lines.put_nowait(line)
                        except queue.Full:
                            # A slow reader loses lines, not the stream.
                            pass
            except Exception:
                pass
            finally:
                _close_quietly(response)
                ended.set()

        worker = threading.Thread(
            target=pump, name=f"k8s-logs-{pod}", daemon=True
        )
        worker.start()

        try:
            while True:
                batch = []
                while len(batch) < _LOG_BATCH_LIMIT:
                    try:
                        batch.append(lines.get_nowait())
                    except queue.Empty:
                        break
                for line in batch:
                    yield line
                if ended.is_set() and lines.empty():
                    return
                if not batch:
                    await asyncio.sleep(_LOG_POLL_SECONDS)
        finally:
            # Closing unblocks a reader waiting on the next chunk, but it
            # blocks on a socket that reader is inside, so it cannot run on
            # the event loop: doing that deadlocks the whole service.
            threading.Thread(
                target=_close_quietly,
                args=(holder.get("response"),),
                daemon=True,
            ).start()
