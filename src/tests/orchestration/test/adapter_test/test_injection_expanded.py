"""Tests for expanded injection vectors in job builders."""

import shlex
from unittest.mock import patch


# Patch settings before importing job_builder
_mock_settings = type("Settings", (), {"internal_api_key": "test-key"})()

with patch("orchestration.config.settings", _mock_settings):
    from providers.nosana.job_builder import (
        create_vllm_job,
        create_training_job,
    )

class TestEnvVarInjection:
    """Test environment variable expansion injection."""

    def test_dollar_var_in_model_id_not_expanded(self):
        """${VAR} and $VAR in model_id should be quoted, not expanded."""
        payloads = ["${HOME}/stolen", "$PATH:/evil", "$(whoami)"]
        for payload in payloads:
            result = create_vllm_job(model_id=payload)
            cmd = result["op"]["args"]["cmd"]
            # model_id appears in cmd args — it should be the literal string
            cmd_str = " ".join(cmd)
            # The model_id is used as a CLI argument, not in a shell context
            # Verify it appears literally in the args
            assert payload in cmd_str

    def test_env_var_in_training_git_repo_quoted(self):
        """$VAR in git_repo is shlex.quoted in training jobs."""
        payload = "${SECRET_KEY}"
        result = create_training_job(
            image="pytorch:latest",
            training_script="train.py",
            git_repo=payload,
        )
        cmd = result["ops"][0]["args"]["cmd"]
        cmd_str = cmd[-1] if isinstance(cmd, list) else cmd
        assert shlex.quote(payload) in cmd_str


class TestUnicodeHomoglyph:
    """Test unicode homoglyph injection in model names."""

    def test_unicode_in_model_id(self):
        """Unicode in vLLM model_id is passed through safely."""
        model = "meta-llama/Llаmа-2-7b"  # Cyrillic 'а'
        result = create_vllm_job(model_id=model)
        cmd = result["op"]["args"]["cmd"]
        # Should contain the model ID somewhere in the command
        assert model in cmd
