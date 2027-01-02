"""Offline checks for the engine and gateway Prometheus manifests."""

import re
import runpy
import shutil
import subprocess
from functools import partial
from pathlib import Path

import prometheus_client
import pytest
import yaml

ROOT = Path(__file__).resolve().parents[3]
K8S = ROOT / "deploy/k8s"


def load_manifest(filename):
    monitor, rules = yaml.safe_load_all((K8S / filename).read_text())
    assert monitor["kind"] == "PodMonitor"
    assert rules["kind"] == "PrometheusRule"
    alerts = [rule for group in rules["spec"]["groups"] for rule in group["rules"] if "alert" in rule]
    expressions = {rule["alert"]: rule["expr"] for rule in alerts}
    assert len(expressions) == len(alerts)
    for rule in alerts:
        assert rule["for"] and rule["annotations"]["description"]
    return monitor["spec"], expressions


@pytest.mark.skipif(not shutil.which("promtool"), reason="requires Prometheus promtool")
def test_lab_scrapes_the_same_replicas_as_the_engine_monitor(tmp_path):
    monitor, _ = load_manifest("monitoring.yaml")
    (endpoint,) = monitor["podMetricsEndpoints"]
    manifests = yaml.safe_load_all((K8S / "lab/metrics.yaml").read_text())
    config = next(m for m in manifests if m["kind"] == "ConfigMap")
    raw = config["data"]["prometheus.yml"]
    (tmp_path / "prometheus.yml").write_text(raw)
    subprocess.run(["promtool", "check", "config", "prometheus.yml"], cwd=tmp_path, check=True)
    (job,) = yaml.safe_load(raw)["scrape_configs"]
    (discovery,) = job["kubernetes_sd_configs"]
    assert discovery["role"] == "pod" and discovery["namespaces"]["own_namespace"]
    (selector,) = discovery["selectors"]
    for key, value in monitor["selector"]["matchLabels"].items():
        assert f"{key}={value}" in selector["label"].split(",")
    port, *labels = job["relabel_configs"]
    assert port["action"] == "keep" and port["regex"] == endpoint["port"]
    assert {label["target_label"] for label in labels} == {"namespace", "pod", "inferia_instance"}


def test_gateway_monitor_matches_private_web_pods():
    monitor, rules = load_manifest("gateway-monitoring.yaml")
    pod = yaml.safe_load((K8S / "control-plane/web.yaml").read_text())["spec"][
        "template"
    ]
    assert (
        monitor["selector"]["matchLabels"].items() <= pod["metadata"]["labels"].items()
    )
    (endpoint,) = monitor["podMetricsEndpoints"]
    (container,) = pod["spec"]["containers"]
    assert endpoint["port"] in {port["name"] for port in container["ports"]}
    assert endpoint["path"] == "/inf/metrics"
    (gateway,) = endpoint["relabelings"]
    selector = f'{gateway["targetLabel"]}="{gateway["replacement"]}"'
    assert all(selector in expr for expr in rules.values())


def test_gateway_rules_match_live_metric_names_labels_and_bucket(monkeypatch):
    # Isolate the real collectors from other tests and the global registry.
    registry = prometheus_client.CollectorRegistry()
    for name in ("Counter", "Gauge", "Histogram"):
        constructor = getattr(prometheus_client, name)
        monkeypatch.setattr(
            prometheus_client, name, partial(constructor, registry=registry)
        )
    metrics = runpy.run_path(str(ROOT / "src/inference/core/metrics.py"))
    # Both calls count toward availability. Only the successful stream
    # contributes to the two-second first-token bucket.
    for status in (200, 503):
        metrics["observe_request"](
            deployment_id="dep",
            org_id="org",
            model="test",
            request_type="llm",
            status_code=status,
            duration_seconds_value=3,
            ttft_ms=2000,
        )
    metrics["queued"].labels(deployment="dep").set(1)
    _, rules = load_manifest("gateway-monitoring.yaml")
    selectors = re.findall(r"(inferia_[a-z_]+)\{([^}]+)\}", "\n".join(rules.values()))
    assert {name for name, _ in selectors} == {
        "inferia_inference_requests_total",
        "inferia_inference_ttft_seconds_bucket",
        "inferia_inference_ttft_seconds_count",
        "inferia_upstream_queued_requests",
    }
    samples = [s for family in registry.collect() for s in family.samples]
    for name, selector in selectors:
        filters = re.findall(r'(\w+)=~"([^"]+)"', selector)
        assert any(
            s.name == name
            and s.labels.get("deployment") == "dep"
            and s.value == 1
            and all(
                re.fullmatch(pattern, s.labels.get(label, ""))
                for label, pattern in filters
            )
            for s in samples
        ), (name, selector)


def test_missing_demand_alert_checks_both_vllm_scaler_gauges():
    monitor, rules = load_manifest("monitoring.yaml")
    (endpoint,) = monitor["podMetricsEndpoints"]
    (relabel,) = endpoint["relabelings"]
    assert relabel["sourceLabels"] == ["__meta_kubernetes_pod_label_inferia_instance"]
    assert relabel["targetLabel"] == "inferia_instance"
    missing = rules["InferiaVllmDemandMetricsMissing"]
    assert "unless on (cluster, namespace, pod, inferia_instance)" in missing
    assert set(re.findall(r"vllm:[a-z_]+", missing)) == {
        "vllm:num_requests_running",
        "vllm:num_requests_waiting",
    }
    assert set(re.findall(r"vllm:[a-z_]+", "\n".join(rules.values()))) == {
        "vllm:num_requests_running",
        "vllm:num_requests_waiting",
        "vllm:time_to_first_token_seconds_bucket",
        "vllm:time_to_first_token_seconds_count",
        "vllm:inter_token_latency_seconds_bucket",
        "vllm:inter_token_latency_seconds_count",
    }


def test_placement_rules_use_live_kubernetes_state_in_the_serving_namespace():
    _, rules = load_manifest("monitoring.yaml")
    gap = rules["InferiaReplicaShortfall"]
    assert re.findall(r"kube_\w+", gap) == [
        "kube_statefulset_replicas",
        "kube_statefulset_status_replicas_ready",
    ]
    assert (
        gap.count('namespace="inferia-models",statefulset=~"inferia-worker-[0-9a-f]+"')
        == 2
    )
    assert gap.count("max by (cluster, namespace, statefulset)") == 2
    blocked = rules["InferiaPodUnschedulable"]
    assert (
        'kube_pod_status_unschedulable{namespace="inferia-models",pod=~"inferia-worker-[0-9a-f]+-[0-9]+"}'
        in blocked
    )
    assert "max by (cluster, namespace, pod)" in blocked


@pytest.mark.skipif(not shutil.which("promtool"), reason="requires Prometheus promtool")
def test_partial_scale_out_and_recovery_with_prometheus(tmp_path):
    """Three desired but only one serving. A second scrape must not double the gap."""
    _, manifest = yaml.safe_load_all((K8S / "monitoring.yaml").read_text())
    spec = manifest["spec"]
    (group,) = [g for g in spec["groups"] if g["name"] == "inferia.placement"]
    (tmp_path / "rules.yml").write_text(yaml.safe_dump(spec))
    workload = "inferia-worker-7b0afb"
    base = {"cluster": "east", "namespace": "inferia-models"}
    series = []

    def feed(metric, labels, values):
        selectors = ",".join(f'{key}="{value}"' for key, value in labels.items())
        series.append({"series": f"{metric}{{{selectors}}}", "values": values})

    for labels in [base, dict(base, namespace="unrelated")]:
        for job in ("first", "second"):
            target = dict(labels, job=job, statefulset=workload)
            feed("kube_statefulset_replicas", target, "3+0x16")
            feed("kube_statefulset_status_replicas_ready", target, "1+0x15 3")
            feed(
                "kube_pod_status_unschedulable",
                dict(labels, job=job, pod=workload + "-1"),
                "1+0x15 0",
            )
    checks = []
    for rule, label, value, delay in [
        (group["rules"][0], {"statefulset": workload}, "2", 15),
        (group["rules"][1], {"pod": workload + "-1"}, "1", 5),
    ]:
        summary = rule["annotations"]["summary"].replace("{{ $value }}", value)
        for key, text in (base | label).items():
            summary = summary.replace("{{ $labels." + key + " }}", text)
        firing = {
            "exp_labels": base | label | {"severity": "warning"},
            "exp_annotations": dict(rule["annotations"], summary=summary),
        }
        for minute in (delay - 1, delay, 16):
            checks.append(
                {
                    "eval_time": f"{minute}m",
                    "alertname": rule["alert"],
                    "exp_alerts": [firing] if minute == delay else [],
                }
            )
    test = {
        "rule_files": ["rules.yml"],
        "evaluation_interval": "1m",
        "tests": [
            {"interval": "1m", "input_series": series, "alert_rule_test": checks}
        ],
    }
    (tmp_path / "test.yml").write_text(yaml.safe_dump(test))
    subprocess.run(["promtool", "test", "rules", "test.yml"], cwd=tmp_path, check=True)


@pytest.mark.skipif(not shutil.which("promtool"), reason="requires Prometheus promtool")
def test_fleet_metrics_and_partial_demand_with_prometheus(tmp_path):
    from providers.k8s.k8s_adapter import _engine_demand_query

    _, manifest = yaml.safe_load_all((K8S / "monitoring.yaml").read_text())
    (tmp_path / "rules.yml").write_text(yaml.safe_dump(manifest["spec"]))
    labels = 'namespace="models",inferia_instance="chat",model_name="qwen"'
    series = []

    def add(metric, pod, values, extra=""):
        series.append({
            "series": f'{metric}{{{labels},pod="{pod}"{extra}}}',
            "values": values,
        })

    # The second pod loses its waiting gauge, then recovers. A second scrape
    # of the first pod must never inflate its contribution to KEDA.
    add("vllm:num_requests_running", "one", "2+0x7")
    add("vllm:num_requests_running", "one", "2+0x7", ',job="duplicate"')
    add("vllm:num_requests_waiting", "one", "1+0x7")
    add("vllm:num_requests_running", "two", "3+0x7")
    add("vllm:num_requests_waiting", "two", "4+0x5 stale 4")
    for pod, hits, queries in [("one", 10, 10), ("two", 0, 30)]:
        add("vllm:prefix_cache_hits_total", pod, f"0+{hits}x7")
        add("vllm:prefix_cache_queries_total", pod, f"0+{queries}x7")
        add("vllm:generation_tokens_total", pod, "0+60x7")
    add("vllm:kv_cache_usage_perc", "one", "0.5+0x7")
    add("vllm:kv_cache_usage_perc", "two", "0.75+0x7")
    for le in ("1", "+Inf"):
        add("vllm:request_queue_time_seconds_bucket", "one", "0+10x7", f',le="{le}"')

    query = _engine_demand_query("chat", "models")
    checks = [
        {"expr": query, "eval_time": time, "exp_samples": expected}
        for time, expected in [
            ("5m", [{"labels": "{}", "value": 10}]),
            ("6m", []),
            ("7m", [{"labels": "{}", "value": 10}]),
        ]
    ]
    for name, value in [
        ("prefix_cache_hit_ratio:rate5m", 0.25),
        ("generation_tokens:rate5m", 2),
        ("kv_cache_usage_ratio:max", 0.75),
        ("request_queue_time_seconds:p95_5m", 0.95),
    ]:
        metric = "inferia_model:" + name
        checks.append({
            "expr": metric,
            "eval_time": "5m",
            "exp_samples": [{"labels": f"{metric}{{{labels}}}", "value": value}],
        })
    test = {
        "rule_files": ["rules.yml"],
        "evaluation_interval": "1m",
        "tests": [{"interval": "1m", "input_series": series, "promql_expr_test": checks}],
    }
    (tmp_path / "test.yml").write_text(yaml.safe_dump(test))
    subprocess.run(["promtool", "test", "rules", "test.yml"], cwd=tmp_path, check=True)
