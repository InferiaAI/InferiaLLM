"""Check offline fleet arithmetic and CLI errors with hypothetical measurements."""
import json
from pathlib import Path
import subprocess
import sys

import pytest


SCRIPT = Path(__file__).resolve().parents[3] / "scripts" / "capacity.py"
TOKEN_INPUTS = {"prefill_tps": 2000, "decode_tps": 1000, "prompt_tokens": 200, "output_tokens": 100}


def run(*, valid=True, **changes):
    settings = dict(
        requests=1_000_000, period_seconds=86_400, peak_factor=2, target_utilization="0.8",
        success_slo="0.999", gateway_rps=100, gateway_inflight=32, mean_latency_seconds=2,
        cell_rps=80, failed_cells=1, db_budget=72, bytes_per_request=1024, retention_days=30,
    )
    settings.update(changes)
    cmd = [sys.executable, "-I", str(SCRIPT)]
    for key, value in settings.items():
        cmd.extend(["--" + key.replace("_", "-"), str(value)])
    result = subprocess.run(cmd, text=True, capture_output=True, timeout=5)
    if valid:
        assert result.returncode == 0, result.stderr
        return json.loads(result.stdout)
    assert result.returncode == 2
    assert "error:" in result.stderr and "Traceback" not in result.stderr


@pytest.mark.parametrize("requests,cells,web,replicas,db,gib", [
    (1_000_000, 2, 2, 6, 40, 28.61),
    (1_000_000_000, 363, 5, 16, 64, 28610.229),
])
def test_daily_examples(requests, cells, web, replicas, db, gib):
    result = run(requests=requests, **TOKEN_INPUTS)
    assert result["average_rps"] == pytest.approx(requests / 86_400)
    assert result["peak_rps"] == pytest.approx(requests / 43_200)
    assert result["allowed_failed_requests_per_period"] == requests // 1000
    assert result["effective_gateway_rps"] == 16
    assert result["replica_rps"] == 5
    assert result["surviving_cells_required"] == cells - 1
    assert result["provisioned_cells"] == cells
    assert result["web_processes_per_cell"] == web
    assert result["total_web_processes"] == web * cells
    assert result["model_replicas_per_cell"] == replicas
    assert result["total_gpus"] == replicas * cells
    assert result["db_connections_per_cell_with_surge"] == db
    assert result["retained_bytes"] == requests * 30 * 1024
    assert result["retained_gib"] == gib


def test_measured_mix_and_database_limit_at_exact_boundary():
    # 40 connections allow two active web processes, one surge and 16 fixed.
    result = run(requests=240, period_seconds=10, peak_factor=1, target_utilization="0.75",
                 db_budget=40, replica_rps=8, gpus_per_replica=2, failed_cells=2)
    assert result["effective_cell_rps"] == 32
    assert result["provisioned_cells"] == 3
    assert result["web_processes_per_cell"] == 2
    assert result["total_gpus"] == 24
    assert result["allowed_failed_requests_per_period"] == 0
    assert "peak_prefill_tokens_per_second" not in result


def test_gateway_cpu_limit_and_fractional_duration():
    result = run(requests=101, period_seconds=10, peak_factor=1, target_utilization=1,
                 gateway_rps=10, mean_latency_seconds="0.2", replica_rps=10, failed_cells=0)
    assert result["effective_gateway_rps"] == 10
    assert result["total_web_processes"] == 2
    assert result["total_gpus"] == 2
    assert result["peak_write_bytes_per_second"] == 10343


@pytest.mark.parametrize("invalid", [
    {}, {"prefill_tps": 5}, {"replica_rps": 5, **TOKEN_INPUTS},
    {"replica_rps": 5, "prompt_tokens": 200}, {"replica_rps": 0},
    {"replica_rps": 1, "db_budget": 31}, {"replica_rps": 1, "peak_factor": "0.9"},
    {"replica_rps": 1, "target_utilization": "NaN"}, {"replica_rps": 1, "success_slo": "1.1"},
    {"replica_rps": 1, "period_seconds": 0}, {"replica_rps": 1, "failed_cells": -1},
])
def test_refuses_incomplete_or_impossible_budgets(invalid):
    run(valid=False, **invalid)
