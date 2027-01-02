"""Exercise the PromQL sent to KEDA without contacting a cluster."""

import shutil
import subprocess

import pytest
import yaml

from providers.k8s.k8s_adapter import _scaled_object_body
from providers.k8s.profile import VllmProfile


def test_scrape_guard_is_scoped_to_profiled_engines(monkeypatch):
    monkeypatch.setenv("K8S_NAMESPACE", "models")
    regular = _scaled_object_body("chat", "dep", {})
    profiled = _scaled_object_body("chat", "dep", {}, VllmProfile(version=1))
    gateway, engine = profiled["spec"]["triggers"]
    assert regular["spec"]["triggers"] == [gateway]
    assert "up{" not in gateway["metadata"]["query"]
    assert gateway["metadata"].get("ignoreNullValues", "true") == "true"
    assert (
        'up{namespace="models",inferia_instance="chat"}' in engine["metadata"]["query"]
    )
    assert engine["metadata"]["ignoreNullValues"] == "false"


@pytest.mark.skipif(not shutil.which("promtool"), reason="requires Prometheus promtool")
def test_missing_replica_telemetry_is_distinct_from_idle(tmp_path, monkeypatch):
    monkeypatch.setenv("K8S_NAMESPACE", "models")
    scaler = _scaled_object_body("chat", "dep", {}, VllmProfile(version=1))
    gateway, engine = scaler["spec"]["triggers"]
    series = []

    def feed(
        metric, pod, values, *, job="primary", instance="chat", namespace="models"
    ):
        labels = f'namespace="{namespace}",inferia_instance="{instance}",pod="{pod}",job="{job}"'
        series.append({"series": f"{metric}{{{labels}}}", "values": values})

    # One idle pod remains visible throughout. Unrelated failed targets and
    # a failed duplicate scrape must not suppress a healthy primary.
    feed("up", "one", "1+0x6")
    feed("up", "two", "1 0 0 1 1 1 1")
    feed("up", "three", "0+0x6", instance="other")
    feed("up", "four", "0+0x6", namespace="other")
    feed("vllm:num_requests_running", "one", "0+0x6")
    feed("vllm:num_requests_waiting", "one", "0+0x6")
    feed("vllm:num_requests_running", "two", "2 2 stale _ 3 0 1")
    feed("vllm:num_requests_waiting", "two", "1 1 stale _ 2 0 stale")

    # A second scrape catches requests on the other side of the queue.
    # At minute five its failed target still has old, high samples.
    feed("up", "two", "1 0 0 0 1 0 1", job="duplicate")
    feed("vllm:num_requests_running", "two", "0 9 9 9 4 9 stale", job="duplicate")
    feed("vllm:num_requests_waiting", "two", "3 9 9 9 1 9 1", job="duplicate")

    # Healthy, down with lingering samples, down, up without gauges,
    # recovered under load, idle, then two incomplete scrapes.
    checks = [
        {
            "expr": engine["metadata"]["query"],
            "eval_time": f"{minute}m",
            "exp_samples": []
            if demand is None
            else [{"labels": "{}", "value": demand}],
        }
        for minute, demand in enumerate([3, None, None, None, 5, 0, None])
    ]
    # At idle, KEDA treats an absent gateway series as zero. The engine's
    # measured zero can still trigger scale-in on a standalone GPU fleet.
    checks.append({
        "expr": gateway["metadata"]["query"], "eval_time": "5m", "exp_samples": [],
    })
    test = {"interval": "1m", "input_series": series, "promql_expr_test": checks}
    (tmp_path / "test.yml").write_text(yaml.safe_dump({"tests": [test]}))
    subprocess.run(["promtool", "test", "rules", "test.yml"], cwd=tmp_path, check=True)
