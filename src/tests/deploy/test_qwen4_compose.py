"""Check the opt-in Qwen4 stack without pulling an image or using a GPU."""

import json
import os
from pathlib import Path
import re
import shutil
import subprocess

import pytest


ROOT = Path(__file__).resolve().parents[3]


@pytest.mark.parametrize("hosts", [None, "", "one.internal,two.internal"])
def test_qwen4_compose(tmp_path, hosts):
    env = {k: os.environ[k] for k in ("HOME", "PATH") if k in os.environ}
    if not shutil.which("docker") or subprocess.run(
        ["docker", "compose", "version"], env=env, capture_output=True
    ).returncode:
        pytest.skip("Docker Compose CLI unavailable")

    settings = tmp_path / "compose.env"
    settings.write_text(
        "POSTGRES_PASSWORD=test-only\nINFERIA_HF_TOKEN=private\n"
        + (f"UPSTREAM_ALLOWED_INTERNAL_HOSTS={hosts}\n" if hosts is not None else "")
    )
    env["INFERIA_ENV_FILE"] = str(settings)
    rendered = subprocess.check_output(
        [
            "docker", "compose", "--env-file", str(settings),
            "-f", "docker-compose.yml", "-f", "deploy/compose.qwen4.yaml",
            "config", "--format", "json",
        ],
        cwd=ROOT,
        env=env,
    )
    services = json.loads(rendered)["services"]
    app, engine = services["app"], services["qwen4"]
    assert app["environment"]["UPSTREAM_ALLOWED_INTERNAL_HOSTS"] == (
        f"{hosts},qwen4" if hosts else "qwen4"
    )
    assert set(app["networks"]) == {"inferia-net", "qwen4-net"}
    assert set(engine["networks"]) == {"qwen4-net"}
    assert all("qwen4-net" not in services[name]["networks"] for name in ("postgres", "redis"))
    assert not engine.get("ports") and not engine.get("privileged")
    assert set(engine["environment"]) == {"VLLM_USE_RUST_FRONTEND", "VLLM_ENGINE_READY_TIMEOUT_S"}
    (cache,) = engine["volumes"]
    assert (cache["type"], cache["source"]) == ("volume", "qwen4-cache")
    (device,) = engine["deploy"]["resources"]["reservations"]["devices"]
    assert device["driver"] == "nvidia" and device["count"] == 1
    assert "gpu" in device["capabilities"]

    assert re.fullmatch(r"vllm/vllm-openai:v\d+\.\d+\.\d+@sha256:[0-9a-f]{64}", engine["image"])
    args = engine["command"]
    assert args[0] == "Qwen/Qwen4-35B-A3B"
    assert "--language-model-only" in args
    for flag in ("--revision", "--code-revision", "--tokenizer-revision"):
        assert args[args.index(flag) + 1] == "c93e56b88723044caa5fb44d752795e41f7a0cc8"
    assert args[args.index("--served-model-name") + 1] == "qwen4-35b-a3b"
    assert args[args.index("--port") + 1] == "8000"
    kwargs = json.loads(args[args.index("--default-chat-template-kwargs") + 1])
    assert kwargs["reasoning_effort"] == "off"
    probe = engine["healthcheck"]["test"][-1]
    assert "http://127.0.0.1:8000/v1/models" in probe and "qwen4-35b-a3b" in probe
