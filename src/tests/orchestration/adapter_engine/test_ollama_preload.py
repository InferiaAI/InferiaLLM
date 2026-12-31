"""Run the generated shell and probe together, without a GPU or cluster."""
import os
import subprocess

import pytest

from providers.k8s.k8s_adapter import _ollama_startup, _probes


@pytest.mark.parametrize("failure", ["pull", "run", ""])
def test_ollama_requires_successful_load(tmp_path, failure):
    model = "qwen2:0.5b"
    command, args, _ = _ollama_startup(model, "-1")
    startup, _, _ = _probes("ollama", 11434, model, None, 1800)
    marker = tmp_path / "loaded"
    marker.touch()  # A marker from a previous run must not pass the probe.
    cli = tmp_path / "ollama"
    cli.write_text(
        """#!/bin/sh
echo "$1" >> calls
if [ "$1" = "$FAIL" ]; then exit 1; fi
if [ "$1" = run ]; then
    [ "$#" -eq 3 ] && [ "$2" = qwen2:0.5b ] && [ -z "$3" ] || exit 1
fi
"""
    )
    cli.chmod(0o700)

    def invoke(argv):
        return subprocess.run(
            [a.replace("/tmp/inferia-ollama-loaded", str(marker)) for a in argv],
            cwd=tmp_path,
            env=dict(os.environ, PATH=f"{tmp_path}:{os.environ['PATH']}", FAIL=failure),
            timeout=5,
            check=False,
        ).returncode

    assert invoke(command + args) == int(bool(failure))
    assert (invoke(startup._exec.command) == 0) == (not failure)
    calls = (tmp_path / "calls").read_text().splitlines()
    assert ("run" in calls) == (failure != "pull")
    assert ("show" in calls) == (not failure)
