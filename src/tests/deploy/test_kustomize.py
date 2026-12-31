"""Render locally. No kubeconfig, cluster or runtime credentials are needed."""
import re
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml


SOURCE = Path(__file__).resolve().parents[3] / "deploy/k8s/control-plane"
KUBECTL = shutil.which("kubectl")
pytestmark = pytest.mark.skipif(not KUBECTL, reason="requires kubectl with Kustomize")


def render(path):
    result = subprocess.run(
        [KUBECTL, "kustomize", str(path)], capture_output=True, text=True, check=True,
        env={"KUBECONFIG": "/dev/null"}, timeout=15,
    )
    return list(yaml.safe_load_all(result.stdout))


def resource(resources, kind, name):
    return next(item for item in resources if item["kind"] == kind and item["metadata"]["name"] == name)


def test_custom_ports_flow_through_services_and_clients(tmp_path):
    site = shutil.copytree(SOURCE, tmp_path / "site")
    config = site / "kustomization.yaml"
    text = config.read_text()
    for before, after in (("APP_PORT=8000", "APP_PORT=8100"), ("HTTP_PORT=8080", "HTTP_PORT=8090"),
                          ("GRPC_PORT=50051", "GRPC_PORT=50151")):
        text = text.replace(before, after)
    config.write_text(text)
    resources = render(site)
    expected = {"inferia-web": {"web": 8100}, "inferia-orchestration": {"http": 8090, "grpc": 50151}}
    for name, ports in expected.items():
        svc = resource(resources, "Service", name)["spec"]
        assert svc["type"] == "ClusterIP"
        assert {p["targetPort"]: p["port"] for p in svc["ports"]} == ports
        pod = resource(resources, "Deployment", name)["spec"]["template"]
        assert svc["selector"].items() <= pod["metadata"]["labels"].items()
        process, = pod["spec"]["containers"]
        assert {p["name"]: p["containerPort"] for p in process["ports"]} == ports
        for probe in ("livenessProbe", "readinessProbe", "startupProbe"):
            assert process[probe]["httpGet"]["port"] in ports
    web = resource(resources, "Deployment", "inferia-web")["spec"]["template"]["spec"]["containers"][0]
    settings = resource(resources, "ConfigMap", web["envFrom"][0]["configMapRef"]["name"])["data"]

    def expand(value):
        return re.sub(r"\$\((\w+)\)", lambda m: settings[m[1]], value)

    assert expand(web["args"][web["args"].index("--port") + 1]) == "8100"
    urls = {v["name"]: expand(v["value"]) for v in web["env"] if "value" in v}
    assert urls["ORCHESTRATION_URL"] == "http://inferia-orchestration:8090"
    assert urls["ORCHESTRATION_GRPC_ADDR"] == "inferia-orchestration:50151"
    assert urls["API_GATEWAY_URL"] == "http://127.0.0.1:8100/api"
    assert urls["INFERENCE_URL"] == "http://127.0.0.1:8100/inf"


def test_separate_controller_and_migration():
    resources = render(SOURCE)
    assert all(r["kind"] not in {"Job", "Secret", "Ingress", "ClusterRoleBinding"} for r in resources)
    orchestration = resource(resources, "Deployment", "inferia-orchestration")["spec"]
    assert orchestration["replicas"] == 1
    assert orchestration["strategy"]["type"] == "Recreate"
    web = resource(resources, "Deployment", "inferia-web")["spec"]
    hpa = resource(resources, "HorizontalPodAutoscaler", "inferia-web")["spec"]
    assert hpa["scaleTargetRef"]["name"] == "inferia-web"
    assert "replicas" not in web
    assert hpa["minReplicas"] >= 2
    assert resource(resources, "PodDisruptionBudget", "inferia-web")["spec"]["selector"] == web["selector"]
    job = yaml.safe_load((SOURCE / "migrate.yaml").read_text())
    for component in (web, orchestration, job["spec"]):
        spec = component["template"]["spec"]
        assert spec["automountServiceAccountToken"] is False
        assert spec["securityContext"]["runAsNonRoot"]
        process, = spec["containers"]
        assert process["securityContext"]["readOnlyRootFilesystem"]
        assert process["securityContext"]["capabilities"]["drop"] == ["ALL"]
    assert job["spec"]["template"]["spec"]["containers"][0]["command"] == ["inferiallm", "migrate"]
    process = web["template"]["spec"]["containers"][0]
    assert process["command"] == ["uvicorn"]
    env = {v["name"]: v for v in process["env"]}
    assert env["INFERIA_BOOTSTRAP_MODE"]["value"] == "verify"
    assert "SUPERADMIN_PASSWORD" not in env
    assert "SUPERADMIN_EMAIL" in env
    assert process["livenessProbe"]["httpGet"]["path"] == "/livez"
    assert process["readinessProbe"]["httpGet"]["path"] == "/servingz"
    controller = orchestration["template"]["spec"]["containers"][0]
    assert controller["command"] == ["inferiallm", "start", "orchestration"]
    assert controller["readinessProbe"]["httpGet"]["path"] == "/health"


def test_web_drain_hook_uses_pod_scratch_and_reserves_shutdown_time():
    web = resource(render(SOURCE), "Deployment", "inferia-web")
    pod = web["spec"]["template"]["spec"]
    container, = pod["containers"]
    marker = next(item["value"] for item in container["env"]
                  if item["name"] == "INFERIA_MAINTENANCE_FILE")
    mount = next(m for m in container["volumeMounts"] if Path(marker).parent == Path(m["mountPath"]))
    volume = next(v for v in pod["volumes"] if v["name"] == mount["name"])
    assert "emptyDir" in volume and not mount.get("readOnly")
    lifecycle = container["lifecycle"]
    before = lifecycle["preStop"]["exec"]["command"]
    after = lifecycle["postStart"]["exec"]["command"]
    assert 'touch "$INFERIA_MAINTENANCE_FILE"' in before[-1]
    assert 'rm -f -- "$INFERIA_MAINTENANCE_FILE"' in after[-1]
    delay = int(re.search(r"sleep (\d+)", before[-1])[1])
    args = container["args"]
    drain = int(args[args.index("--timeout-graceful-shutdown") + 1])
    assert delay > 0 and pod["terminationGracePeriodSeconds"] > delay + drain
