"""Exercise workflow publication order without Docker or registry credentials."""

from pathlib import Path
import shutil
import subprocess

import pytest


SCRIPT = (
    Path(__file__).resolve().parents[3] / ".github/actions/build-release/publish.sh"
)
pytestmark = pytest.mark.skipif(
    not shutil.which("bash") or not shutil.which("jq"), reason="requires bash and jq"
)


def run(tmp_path, tags, fail=""):
    docker = tmp_path / "docker"
    docker.write_text("""#!/bin/sh
echo "$1 $2" >> "$LOG"
if [ "$1" = push ] && [ "$FAIL" = worker ]; then exit 1; fi
if [ "$1" = buildx ]; then printf '{"digest":"sha256:%064d"}' 0; fi
""")
    docker.chmod(0o700)
    log = tmp_path / "events"
    summary = tmp_path / "summary"
    result = subprocess.run(
        ["bash", str(SCRIPT)],
        env={
            "REGISTRY_IMAGE": "registry.example.com/app",
            "TAGS": tags,
            "GITHUB_STEP_SUMMARY": str(summary),
            "PATH": f"{tmp_path}:/usr/bin:/bin:{Path(shutil.which('jq')).parent}",
            "FAIL": fail,
            "LOG": str(log),
        },
        check=False,
    )
    return result.returncode, log, summary


def test_pair_and_digests(tmp_path):
    code, _, summary = run(tmp_path, "registry.example.com/app:1.2.3")
    assert code == 0
    worker, console = summary.read_text().splitlines()
    assert "registry.example.com/app-worker:1.2.3@sha256:" in worker
    assert "registry.example.com/app:1.2.3@sha256:" in console


def test_validate_entire_tag_set_before_publishing(tmp_path):
    code, log, _ = run(
        tmp_path, "registry.example.com/app:ok\nother.example.com/app:no"
    )
    assert code != 0 and not log.exists()


def test_failed_worker_push_stops_console(tmp_path):
    code, log, summary = run(tmp_path, "registry.example.com/app:ok", fail="worker")
    assert code != 0 and "inferia-local" not in log.read_text()
    assert not summary.exists()
