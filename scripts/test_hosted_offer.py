"""Offline operator command and hosted plugin catalog compatibility."""
import stat
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from inferia_hosted.offer import Offer
from scripts.hosted_offer import main

ARGS = [
    "--deployment", "qwen3-chat", "--name", "Qwen3 8B",
    "--key-env", "INFERIA_SERVING_QWEN_KEY",
    "--context", "8192", "--max-output", "1024",
    "--input-usd", "0.50", "--output-usd", "1.50",
    "--country", "US", "--region", "us-east", "--channel", "both",
]


def test_offline_command_needs_no_gateway_configuration(tmp_path, monkeypatch):
    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.delenv("INFERIA_SERVING_QWEN_KEY", raising=False)
    result = subprocess.run(
        [sys.executable, str(Path(__file__).with_name("hosted_offer.py")), *ARGS],
        cwd=tmp_path, capture_output=True, check=True, text=True,
    )
    assert not result.stderr
    [entry] = yaml.safe_load(result.stdout)
    offer = Offer.model_validate(entry)
    assert offer.id == "qwen3-chat" and offer.name == "Qwen3 8B"
    assert offer.shared_context
    assert (offer.max_input_tokens, offer.max_output_tokens) == (8192, 1024)
    assert (offer.input_micros_per_million, offer.output_micros_per_million) == (500000, 1500000)
    assert offer.charge(7168, 1024) == 5120
    assert offer.charge(offer.max_input_tokens, 1024) == 5632
    assert offer.price("prompt")["cost_usd"] == "0.000000500000"


@pytest.mark.parametrize("channel, public, distributor", [
    ("public", True, False), ("distributor", False, True), ("both", True, True),
])
def test_generated_catalog_loads_in_plugin(tmp_path, monkeypatch, channel, public, distributor):
    from inferia_hosted import proxy

    path = tmp_path / "offer.yaml"
    monkeypatch.setenv("INFERIA_HOSTED_MODELS_FILE", str(path))
    monkeypatch.setenv("INFERIA_SERVING_QWEN_KEY", "test-only-value")
    args = ARGS.copy()
    args[-1] = channel
    args[args.index("--input-usd") + 1] = "0.000001"
    main([*args, "--output", str(path)])

    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert "test-only-value" not in path.read_text()
    assert proxy.Offer is Offer
    model = proxy.load_models()["qwen3-chat"]
    assert (model.public, model.distributor) == (public, distributor)
    assert model.input_micros_per_million == 1


@pytest.mark.parametrize("option, invalid", [
    ("--key-env", "test-only-value"),
    ("--key-env", "INFERIA_SERVING_MODEL_KEY=test-only-value"),
    ("--key-env", "DATABASE_URL"),
    ("--input-usd", "-1"),
    ("--input-usd", "NaN"),
    ("--input-usd", "0.0000001"),
    ("--output-usd", "10000.000001"),
    ("--channel", "unspecified"),
    ("--country", "USA"),
    ("--region", "  "),
    ("--max-output", "0"),
    ("--context", "1024"),
    ("--deployment", "invalid id"),
])
def test_rejects_invalid_settings_before_writing(option, invalid, tmp_path, capsys):
    args = ARGS.copy()
    args[args.index(option) + 1] = invalid
    path = tmp_path / "offer.yaml"
    with pytest.raises(SystemExit) as failure:
        main([*args, "--output", str(path)])
    assert failure.value.code == 2
    captured = capsys.readouterr()
    assert not path.exists() and not captured.out
    assert "test-only-value" not in captured.err


def test_audience_has_no_default(capsys):
    with pytest.raises(SystemExit):
        main(ARGS[:-2])
    assert "--channel" in capsys.readouterr().err


def test_existing_catalog_and_symlinks_are_never_replaced(tmp_path):
    live = tmp_path / "live.yaml"
    live.write_text("untouched")
    link = tmp_path / "link"
    link.symlink_to(live)
    for path in (live, link):
        with pytest.raises(SystemExit):
            main([*ARGS, "--output", str(path)])
    assert live.read_text() == "untouched"


@pytest.mark.parametrize("task,limits", [
    ("image", ["--size", "1024x1024", "--max-characters", "512"]),
    ("video", ["--size", "1280x720", "--max-characters", "512", "--seconds", "4"]),
    ("transcription", ["--seconds", "30"]),
    ("speech", ["--voice", "alloy", "--max-characters", "1024"]),
    ("embedding", ["--max-characters", "500"]),
    ("ocr", ["--max-page-tokens", "2048"]),
    ("rerank", ["--max-characters", "2048", "--max-documents", "20"]),
])
def test_fixed_price_catalog_roundtrip(task, limits, capsys):
    from inferia_hosted.offer import ServiceOffer

    args = ARGS[:6] + ARGS[-6:] + ["--task", task, "--request-usd", "0.010001"]
    main(args + limits)
    [config] = yaml.safe_load(capsys.readouterr().out)
    service = ServiceOffer.model_validate(config)
    assert service.request_micros == 10001 and service.task == task
    assert "service_key_env" not in service.listing()
    for invalid in [args, args + limits + ["--context", "1024"], args + limits + ["--request-usd", "0"]]:
        with pytest.raises(SystemExit):
            main(invalid)


@pytest.mark.parametrize("duration", ["1", "3", "21"])
def test_offers_reject_video_duration_outside_gateway_range(duration):
    with pytest.raises(SystemExit):
        main(ARGS[:6] + ARGS[-6:] + ["--task", "video", "--request-usd", "1",
            "--size", "1280x720", "--max-characters", "256", "--seconds", duration])


@pytest.mark.parametrize("limits", [
    ["ocr", "--max-page-tokens", "4097"],
    ["ocr", "--max-page-tokens", "15"],
    ["ocr", "--max-page-tokens", "256", "--max-documents", "2"],
    ["rerank", "--max-documents", "33", "--max-characters", "256"],
    ["rerank", "--max-documents", "32", "--max-characters", "4096"],
])
def test_document_offers_require_bounded_inputs(limits):
    with pytest.raises(SystemExit):
        main(ARGS[:6] + ARGS[-6:] + ["--request-usd", "1", "--task", *limits])


def test_chat_release_and_promotion_keep_the_public_name(capsys):
    alias = ["--public-id", "support"]
    candidate = ["--candidate", "qwen3-next", "--candidate-percent", "5",
                 "--candidate-key-env", "INFERIA_SERVING_NEXT", "--candidate-channel", "public"]
    main(ARGS + alias + candidate)
    offer = Offer.model_validate(yaml.safe_load(capsys.readouterr().out)[0])
    assert (offer.id, offer.deployment, offer.candidate.percent) == ("support", "qwen3-chat", 5)
    for extra in (candidate[:2], ["--async-jobs"], candidate + ["--candidate-percent", "0"]):
        with pytest.raises(SystemExit):
            main(ARGS + alias + extra)
    main(ARGS + alias + ["--deployment", "qwen3-next", "--key-env", "INFERIA_SERVING_NEXT"])
    promoted = Offer.model_validate(yaml.safe_load(capsys.readouterr().out)[0])
    assert promoted.id == offer.id and promoted.deployment == "qwen3-next" and promoted.candidate is None


def test_async_video_offer_is_explicit(capsys):
    args = ARGS[:6] + ARGS[-6:] + ["--request-usd", "1", "--size", "1280x720", "--max-characters", "256"]
    main(args + ["--task", "video", "--seconds", "8", "--async-jobs"])
    assert yaml.safe_load(capsys.readouterr().out)[0]["async_jobs"] is True
    with pytest.raises(SystemExit):
        main(args + ["--task", "image", "--async-jobs"])


def test_backup_requires_a_separate_deployment_key_and_published_audience(capsys):
    fallback = ["--fallback", "chat-b", "--fallback-key-env", "INFERIA_SERVING_BACKUP",
                "--fallback-channel", "distributor"]
    main(ARGS + fallback)
    offer = Offer.model_validate(yaml.safe_load(capsys.readouterr().out)[0])
    assert offer.fallback.deployment == "chat-b"
    assert offer.fallback.allows("distributor") and not offer.fallback.allows("customer")
    for args in (
        ARGS + fallback[:-2], ARGS + fallback + ["--fallback", "qwen3-chat"],
        ARGS + fallback + ["--fallback-key-env", "INFERIA_SERVING_QWEN_KEY"],
        ARGS[:-1] + ["public"] + fallback,
        ARGS[:6] + ARGS[-6:] + ["--task", "ocr", "--request-usd", "1", "--max-page-tokens", "16"] + fallback,
    ):
        with pytest.raises(SystemExit):
            main(args)
