"""Check the disposable fleet from the perspective of a streaming API client."""

import argparse
from contextlib import ExitStack, contextmanager
from itertools import product
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
from tempfile import TemporaryDirectory, TemporaryFile
import time

import httpx
from kubernetes import client, config

from scripts.smoke import lab
from scripts.smoke.fleet import NAMESPACE, PROFILE, load_profile


def wait_for(test, description, timeout=120):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if test():
            return
        time.sleep(1)
    raise TimeoutError(description)


@contextmanager
def forward(target, local_port, upstream):
    url = f"http://127.0.0.1:{local_port}"
    # kubectl logs every connection. An unread pipe eventually stalls traffic.
    with (
        TemporaryFile() as log,
        lab.service(
            [
                "kubectl",
                "-n",
                NAMESPACE,
                "port-forward",
                "--address",
                "127.0.0.1",
                target,
                f"{local_port}:{upstream}",
            ],
            stdout=log,
            stderr=subprocess.STDOUT,
        ) as process,
    ):
        # A successful curl alone could reach a different process on a busy port.
        lab.wait_for(process, lambda: b"\n" in os.pread(log.fileno(), 4096, 0))
        if not os.pread(log.fileno(), 4096, 0).startswith(
            f"Forwarding from 127.0.0.1:{local_port} ".encode()
        ):
            raise RuntimeError(f"Could not forward {target} to {local_port}")
        lab.wait_for(
            process,
            lambda: (
                httpx.get(
                    url + ("/health" if upstream == 8000 else "/v1/models"),
                    timeout=4,
                    trust_env=False,
                ).status_code
                == 200
            ),
        )
        yield url


def start_load(stack, origin, key, rate, seconds, *options):
    output = stack.enter_context(TemporaryFile(mode="w+"))
    process = stack.enter_context(
        lab.service(
            [
                sys.executable,
                "-m",
                "scripts.smoke.fleet_load",
                "--model",
                "lab-model",
                "--url",
                origin + "/v1/chat/completions",
                "--rps",
                str(rate),
                "--seconds",
                str(seconds),
                "--p99-ms",
                "2000",
                *options,
            ],
            env={"PATH": os.environ["PATH"], "INFERIA_API_KEY": key},
            stdout=output,
        )
    )
    return process, output, time.monotonic() + seconds + 45


def result(process, output, deadline):
    process.wait(timeout=max(0, deadline - time.monotonic()))
    output.seek(0)
    if process.returncode not in (0, 1):
        raise RuntimeError("Load generator failed")
    row = json.load(output)
    print(json.dumps(row), flush=True)
    if bool(process.returncode) == row["passed"]:
        raise RuntimeError("Inconsistent generator exit status")
    return row


def collect(jobs):
    # Keep every client's evidence even if the first one misses its target.
    rows = [result(*job) for job in jobs]
    if len(rows) > 1:
        print(
            "Load totals",
            {
                k: sum(r[k] for r in rows)
                for k in ("scheduled", "attempted", "dropped", "success")
            },
            flush=True,
        )
    return rows


def met_targets(rows, crash=None):
    return all(row["passed"] or expected_interruptions(row, crash) for row in rows)


def client_rates(total, gateways):
    # Keep the generator's event loops independent of the gateway count.
    # Give each gateway two clients at normal fleet rates. Odd rates must
    # still add up exactly, without silently rounding the offered load down.
    per_gateway = total // gateways
    if per_gateway <= 10:
        return [per_gateway]
    return [per_gateway // 2, per_gateway - per_gateway // 2]


def expected_interruptions(row, crash):
    """Allow only broken streams arriving around an intentional process stop."""
    if (
        crash is None
        or not row["errors"]
        or set(row["errors"]) - {"stream_error", "http_502"}
    ):
        return False
    start, end = crash
    failures = row["failures_by_second"]
    # Buckets are one second wide. Include streams started just before the stop.
    return (
        bool(failures)
        and row["success"] >= 0.99 * row["scheduled"]
        and row["ttft_ms"]["p99"] <= row["p99_limit_ms"]
        and all(start - 2 <= row["started_unix"] + int(s) <= end + 2 for s in failures)
    )


def stop_engine(api, name):
    """Stop one simulator inside its own kind worker. Leave the pod in place."""
    pod = next(p for p in ready(api, name) if p.metadata.name == name + "-1")
    node = pod.spec.node_name
    current = config.list_kube_config_contexts()[1]["name"].removeprefix("kind-")
    status = pod.status.container_statuses[0]
    cid = status.container_id.removeprefix("containerd://")
    if not (
        re.fullmatch(r"inf-[0-9a-f]{16}", current)
        and re.fullmatch(current + r"-worker[2-4]?", node)
        and api.read_node(node).metadata.labels.get("inferia.ai/lab") == "gpu"
        and pod.metadata.labels.get("pool_id") == "fleet-test"
        and len(pod.spec.containers) == 1
        and pod.spec.containers[0].image == load_profile(PROFILE).image
        and status.name == pod.spec.containers[0].name
        and re.fullmatch("[0-9a-f]{64}", cid)
    ):
        raise RuntimeError("Refusing to stop a container outside the dedicated lab")
    print(f"Stopping one simulator on {node}", flush=True)
    start = time.time()
    subprocess.run(
        ["docker", "exec", node, "crictl", "stop", "--timeout=0", cid],
        timeout=10,
        check=True,
        stdout=subprocess.DEVNULL,
    )
    end = time.time()
    wait_for(
        lambda: any(
            p.metadata.uid == pod.metadata.uid
            and p.status.container_statuses[0].restart_count > status.restart_count
            for p in ready(api, name)
        ),
        "Simulator did not restart",
        75,
    )
    print(f"Simulator ready again after {time.time() - start:.1f}s", flush=True)
    return start, end


def load(*args):
    with ExitStack() as stack:
        row = result(*start_load(stack, *args))
        if not row["passed"]:
            raise RuntimeError("Missed streams or latency target")
        return row


def pods(api, name):
    return api.list_namespaced_pod(
        NAMESPACE, label_selector=f"inferia-instance={name}"
    ).items


def ready(api, name):
    return [
        p
        for p in pods(api, name)
        if not p.metadata.deletion_timestamp
        and any(
            c.type == "Ready" and c.status == "True" for c in p.status.conditions or ()
        )
    ]


def eviction(api, pod, *, check=False):
    body = client.V1Eviction(
        metadata=client.V1ObjectMeta(name=pod.metadata.name, namespace=NAMESPACE),
        delete_options=client.V1DeleteOptions(
            preconditions=client.V1Preconditions(uid=pod.metadata.uid)
        ),
    )
    api.create_namespaced_pod_eviction(
        pod.metadata.name, NAMESPACE, body, dry_run="All" if check else None
    )


def verify_quota(api, image):
    probe = {
        "apiVersion": "v1",
        "kind": "Pod",
        "metadata": {"name": "quota-test"},
        "spec": {
            "automountServiceAccountToken": False,
            "containers": [
                {
                    "name": "probe",
                    "image": image,
                    "resources": {"limits": {"nvidia.com/gpu": "1"}},
                }
            ],
        },
    }
    try:
        api.create_namespaced_pod(NAMESPACE, probe, dry_run="All")
    except client.ApiException as exc:
        if exc.status != 403 or "exceeded quota: inferia-gpu-budget" not in exc.body:
            raise
    else:
        raise RuntimeError("A fifth GPU would have exceeded the namespace budget")
    print("Fifth GPU rejected by quota.", flush=True)


def maintenance(api, name):
    # Only evict the simulated engine. Leave the scheduler, storage, monitoring
    # and control plane in place even if they share the test node.
    workers = sorted(ready(api, name), key=lambda p: p.metadata.name)
    if len({p.spec.node_name for p in workers}) != 4:
        raise RuntimeError("Expected four separate workers")
    first, second = workers[:2]
    verify_quota(api, first.spec.containers[0].image)
    node = first.spec.node_name
    if api.read_node(node).metadata.labels.get("inferia.ai/lab") != "gpu":
        raise RuntimeError("Refusing to cordon a non-lab node")
    print("Four Ready replicas. Draining", node, flush=True)
    api.patch_node(node, {"spec": {"unschedulable": True}})
    try:
        eviction(api, first)
        wait_for(lambda: len(ready(api, name)) == 3, "First pod did not drain", 20)
        try:
            eviction(api, second, check=True)
        except client.ApiException as exc:
            if exc.status != 429 or "disruption budget" not in exc.body.lower():
                raise
        else:
            raise RuntimeError("A second voluntary eviction was allowed")
        print("Concurrent eviction correctly rejected.", flush=True)
        time.sleep(8)
    finally:
        api.patch_node(node, {"spec": {"unschedulable": False}})
    wait_for(
        lambda: any(
            p.metadata.name == first.metadata.name
            and p.metadata.uid != first.metadata.uid
            for p in ready(api, name)
        ),
        "Replacement failed to become ready",
        75,
    )
    print("Replacement ready.", flush=True)


def check_metrics_loss(api, name):
    """Keep the idle fleet warm beyond the profile's 30 second scale-in delay."""
    apps = client.AppsV1Api(api.api_client)
    scaling = client.AutoscalingV2Api(api.api_client)

    def monitor(replicas):
        apps.patch_namespaced_deployment_scale(
            "prometheus", NAMESPACE, {"spec": {"replicas": replicas}}
        )

    def missing():
        hpa = scaling.read_namespaced_horizontal_pod_autoscaler(
            "keda-hpa-" + name, NAMESPACE
        )
        return any(
            c.type == "ScalingActive" and c.status == "False"
            for c in hpa.status.conditions or ()
        )

    print("Stopping lab monitoring after load.", flush=True)
    try:
        monitor(0)
        wait_for(missing, "Autoscaler did not detect missing metrics", 60)
        until = time.monotonic() + 45
        while time.monotonic() < until:
            if len(ready(api, name)) != 4:
                raise RuntimeError("Lost capacity while telemetry was missing")
            time.sleep(2)
    finally:
        monitor(1)
    print("Four replicas stayed ready through monitoring loss.", flush=True)


def exercise(api, name, args, origins, key_path):
    # Bypass the picker only for seeding. Each first follow-up must be routed
    # using the KV events alone. An even random choice would miss about half.
    for ordinal in range(2):
        with forward(f"pod/{name}-{ordinal}", lab.ports()[0], 8000) as url:
            row = load(
                url, "", 24, 2, "--prefixes", "48", "--prefix-offset", str(48 * ordinal)
            )
            if row["cached_tokens"]:
                raise RuntimeError("Expected a cold replica")
    time.sleep(1)
    key = key_path.read_text().strip()
    hot = load(origins[0] + "/inf", key, 12, 8, "--prefixes", "96")
    cold = load(origins[0] + "/inf", key, 12, 8, "--pattern", "cold")
    if cold["cached_tokens"] or hot["cache_hit_pct"] < 80:
        raise RuntimeError(
            "Expected at least 80% cached prompt tokens and no cold hits"
        )
    with ExitStack() as stack:
        jobs = []
        for rate, origin in product(client_rates(args.rps, len(origins)), origins):
            # Offset clients within one arrival period. Synchronized bursts
            # otherwise alias with the simulator's periodic metric samples.
            jobs.append(
                start_load(
                    stack,
                    origin + "/inf",
                    key,
                    rate,
                    args.seconds,
                    "--pattern",
                    "mixed",
                    "--prefixes",
                    "16",
                )
            )
            time.sleep(1 / args.rps)
        wait_for(lambda: len(ready(api, name)) == 4, "No scale-out", 90)
        maintenance(api, name)
        crash = None
        if args.crash:
            time.sleep(5)
            crash = stop_engine(api, name)
            time.sleep(10)
        if any(process.poll() is not None for process, _, _ in jobs):
            raise RuntimeError("Load ended before the replacement recovered")
        load_rows = collect(jobs)
        reports = [hot, cold, *load_rows]
    if args.crash:
        check_metrics_loss(api, name)
    wait_for(
        lambda: len(ready(api, name)) == len(pods(api, name)) == 2, "No scale-in", 150
    )
    return (
        sum(r["success"] for r in reports),
        sum(r["prompt_tokens"] + r["completion_tokens"] for r in reports),
        sum(r["attempted"] - r["success"] for r in reports),
        met_targets(load_rows, crash),
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("name")
    parser.add_argument("--seconds", type=int, default=150)
    parser.add_argument("--rps", type=int, default=80)
    parser.add_argument(
        "--crash", action="store_true", help="also stop a simulator without draining"
    )
    args = parser.parse_args()
    if not 120 <= args.seconds <= 3600 or not 4 <= args.rps <= 2000 or args.rps % 4:
        parser.error(
            "Choose 120–3600 seconds and a multiple of 4 from 4 to 2000 requests/s"
        )
    _, current = config.list_kube_config_contexts()
    if not re.fullmatch("kind-inf-[0-9a-f]{16}", current["name"]):
        parser.error("Use the dedicated fleet lab")
    config.load_kube_config()
    api = client.CoreV1Api()
    floor = ready(api, args.name)
    if len(floor) != 2 or any(
        p.metadata.labels.get("pool_id") != "fleet-test" for p in floor
    ):
        parser.error("Expected a fresh fleet with two ready replicas")
    with forward("svc/fleet-epp", 58180, 8081), TemporaryDirectory() as directory:
        settings = argparse.Namespace(
            phases="5x2",
            p99_ms=2000,
            preview=False,
            check_preview=False,
            port=0,
        )
        lab.run(
            Path(directory).resolve(),
            settings,
            gateways=4,
            exercise=lambda origins, key: exercise(api, args.name, args, origins, key),
            extra_requests=2 * (args.rps * args.seconds + 192),
        )
    print("Verified KV routing, scaling, eviction protection and accounting.")


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, signal.default_int_handler)
    main()
