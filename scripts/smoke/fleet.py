"""Exercise the real provider against four disposable kind workers."""

import argparse
import asyncio
import json
import os
from pathlib import Path
import secrets

from kubernetes import client, config

from providers.k8s.k8s_adapter import KubernetesAdapter
from providers.k8s.profile import load_profile

PROFILE = Path(__file__).resolve().parents[2] / "deploy/k8s/lab/profile.yaml"
NAMESPACE = "inferia-models"


class SimulatorApps(client.AppsV1Api):
    """Translate only the engine CLI at the boundary to Kubernetes."""

    def create_namespaced_stateful_set(self, namespace, body, **kwargs):
        engine = body.spec.template.spec.containers[0]
        args = engine.args
        events = json.loads(args[args.index("--kv-events-config") + 1])
        if (
            engine.image != load_profile(PROFILE).image
            or args[0] != "lab-model"
            or "--enable-prefix-caching" not in args
            or not events["enable_kv_cache_events"]
            or events["publisher"] != "zmq"
            or events["topic"] != "kv@$(POD_IP):8000@lab-model"
        ):
            raise ValueError("Expected the lab's vLLM cache event configuration")
        engine.args = [
            "--model",
            args[0],
            "--port",
            args[args.index("--port") + 1],
            "--mode",
            "echo",
            "--max-num-seqs",
            "16",
            "--enable-kvcache",
            "--block-size",
            "16",
            "--kv-cache-size",
            "2048",
            "--zmq-endpoint",
            events["endpoint"],
            "--zmq-topic",
            events["topic"],
            "--kv-event-flush-interval",
            "25ms",
            "--prefill-overhead",
            "15ms",
            "--prefill-time-per-token",
            "500us",
            "--inter-token-latency",
            "1ms",
        ]
        return super().create_namespaced_stateful_set(namespace, body, **kwargs)


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cluster")
    parser.add_argument("state", type=Path)
    parser.add_argument("--delete", action="store_true")
    args = parser.parse_args()
    kubeconfig = os.environ["KUBECONFIG"]
    _, active = config.list_kube_config_contexts(config_file=kubeconfig)
    if not args.cluster.startswith("inf-") or active["name"] != f"kind-{args.cluster}":
        parser.error("Expected an isolated fleet lab")
    os.environ.update(
        K8S_CONFIG_PATH=kubeconfig,
        K8S_CONTEXT=active["name"],
        K8S_NAMESPACE=NAMESPACE,
        K8S_SERVICE_TYPE="ClusterIP",
        KEDA_PROMETHEUS_ADDRESS="http://prometheus.inferia-models.svc.cluster.local:9090",
        INFERIA_K8S_PROFILE_FILE=str(PROFILE),
        INFERIA_MODEL_EGRESS="false",
    )
    provider = KubernetesAdapter()
    provider.apps = SimulatorApps(provider.core.api_client)
    if args.delete:
        name = args.state.read_text().strip()
        sts = provider.apps.read_namespaced_stateful_set(name, NAMESPACE)
        if sts.metadata.labels.get("pool_id") != "fleet-test":
            raise ValueError("Refusing to delete a non-lab deployment")
        await provider.deprovision_node(provider_instance_id=name)
        return
    nodes = await provider.discover_resources()
    if len(nodes) != 4 or any(node["gpu_count"] != 1 for node in nodes):
        raise RuntimeError("Expected four Ready hosts with one simulated GPU each")
    result = await provider.provision_node(
        provider_resource_id=nodes[0]["provider_resource_id"],
        pool_id="fleet-test",
        metadata={
            "engine": "vllm",
            "model_id": "lab-model",
            "api_key": secrets.token_hex(24),
            "ram_gb_allocated": 1,
            "vcpu_allocated": "100m",
            "gpu_allocated": 1,
            "autoscale": True,
            "autoscale_in_flight_per_replica": 2,
        },
    )
    name = result["provider_instance_id"]
    args.state.write_text(name)
    print(f"Discovered four GPUs. Provisioned {name}.", flush=True)
    print(await provider.wait_for_ready(provider_instance_id=name, timeout=150))


if __name__ == "__main__":
    asyncio.run(main())
