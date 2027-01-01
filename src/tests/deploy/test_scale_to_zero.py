"""Offline invariants shared by the site overlay and the disposable kind test."""
import ast
import subprocess
from pathlib import Path

import yaml


SOURCE = Path(__file__).resolve().parents[3] / "deploy/k8s/scale-to-zero"


def read(filename):
    return yaml.safe_load((SOURCE / filename).read_text())


def test_request_host_targets_the_authenticated_engine_without_a_catch_all():
    service, alias, route = yaml.safe_load_all((SOURCE / "route.yaml").read_text())
    deployment = read("smoke/fixture.yaml")
    values = read("http-values.yaml")
    namespace = route["metadata"]["namespace"]
    assert namespace == deployment["metadata"]["namespace"] == "inferia-cold"
    assert namespace == values["interceptor"]["watchNamespace"] == values["operator"]["watchNamespace"]
    assert all(item["metadata"]["namespace"] == namespace for item in (service, alias))
    assert alias["spec"]["type"] == "ExternalName"
    assert alias["spec"]["externalName"] == "keda-add-ons-http-interceptor-proxy.keda.svc.cluster.local"
    host = f"{alias['metadata']['name']}.{namespace}.svc.cluster.local"
    assert route["apiVersion"] == "http.keda.sh/v1beta1"
    assert route["spec"]["rules"] == [{
        "hosts": [host],
        "paths": [{"value": "/v1/chat/completions"}, {"value": "/v1/models"}],
    }]
    target = route["spec"]["target"]
    assert target["service"] == service["metadata"]["name"] == deployment["metadata"]["name"]
    assert service["spec"]["type"] == "ClusterIP"
    assert service["spec"]["selector"] == deployment["spec"]["template"]["metadata"]["labels"]
    assert not service["spec"].get("publishNotReadyAddresses")
    assert target["port"] == service["spec"]["ports"][0]["port"] == 8000
    container, = deployment["spec"]["template"]["spec"]["containers"]
    assert container["readinessProbe"]["httpGet"] == {
        "path": "/health", "scheme": "HTTPS", "port": target["port"],
    }
    tls = values["interceptor"]["tls"]
    assert tls["enabled"] and not tls["skipVerify"] and tls["caDirs"]
    assert tls["port"] == alias["spec"]["ports"][0]["port"] == 8443
    assert values["interceptor"]["directPodRouting"] is False
    assert values["images"]["tag"] == "0.16.1"


def test_idle_wake_uses_external_push_and_bounded_waiting():
    route = list(yaml.safe_load_all((SOURCE / "route.yaml").read_text()))[-1]
    scaler = read("activate.yaml")
    assert scaler["apiVersion"] == "keda.sh/v1alpha1"
    assert route["metadata"]["namespace"] == scaler["metadata"]["namespace"]
    spec = scaler["spec"]
    assert spec["scaleTargetRef"] == {
        "apiVersion": "apps/v1", "kind": "Deployment", "name": "chat-engine",
    }
    assert spec["minReplicaCount"] == 0 < spec["maxReplicaCount"]
    assert spec["advanced"]["restoreToOriginalReplicaCount"] is True
    assert spec["triggers"] == [{
        "type": "external-push",
        "metadata": {
            "scalerAddress": "keda-add-ons-http-external-scaler.keda:9090",
            "interceptorRoute": route["metadata"]["name"],
        },
    }]
    assert route["spec"]["scalingMetric"]["concurrency"]["targetValue"] > 0
    assert route["spec"]["coldStart"] == {"maxPendingRequests": 8, "overflow": "Reject"}
    limits = {key: int(value.removesuffix("s")) for key, value in route["spec"]["timeouts"].items()}
    assert 0 < limits["readiness"] + limits["responseHeader"] <= limits["request"] < 60
    assert spec["cooldownPeriod"] > limits["request"]


def test_policy_excludes_plaintext_and_direct_gateway_access():
    proxy, backend = yaml.safe_load_all((SOURCE / "network.yaml").read_text())
    assert proxy["metadata"]["namespace"] == "keda"
    assert backend["metadata"]["namespace"] == "inferia-cold"
    web, admin = proxy["spec"]["ingress"]
    assert web["ports"] == [{"protocol": "TCP", "port": 8443}]
    assert web["from"] == [{
        "namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "inferia-system"}},
        "podSelector": {"matchLabels": {"app.kubernetes.io/name": "inferia-web"}},
    }]
    assert admin["ports"] == [{"protocol": "TCP", "port": 9090}]
    assert admin["from"][0]["podSelector"]["matchLabels"]["app.kubernetes.io/component"] == "scaler"
    only, = backend["spec"]["ingress"]
    assert only["ports"] == [{"protocol": "TCP", "port": 8000}]
    assert only["from"] == [{
        "namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "keda"}},
        "podSelector": proxy["spec"]["podSelector"],
    }]


def test_disposable_cluster_scripts_parse():
    subprocess.run(["bash", "-n", str(SOURCE / "smoke.sh")], check=True)
    for fixture in (SOURCE / "smoke").glob("*.py"):
        ast.parse(fixture.read_text())
