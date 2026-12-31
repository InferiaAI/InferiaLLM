"""Legacy Nosana engine defaults must resolve to a pinned image for the job."""

import re

import pytest

from providers.nosana.job_builder import (
    build_job_definition,
    create_localai_job,
    create_tei_job,
)


@pytest.mark.parametrize(
    "builder,gpu,tag",
    [
        (create_tei_job, False, "ghcr.io/huggingface/text-embeddings-inference:cpu-1.10.1"),
        (create_tei_job, True, "ghcr.io/huggingface/text-embeddings-inference:cuda-1.10.1"),
        (create_localai_job, False, "docker.io/localai/localai:v5.3.1"),
        (create_localai_job, True, "docker.io/localai/localai:v5.3.1-gpu-nvidia-cuda-12"),
    ],
)
def test_engine_defaults_use_a_release_digest_for_the_requested_hardware(builder, gpu, tag):
    args = builder("org/model", gpu=gpu)["op"]["args"]
    assert args["gpu"] is gpu
    assert re.fullmatch(re.escape(tag) + r"@sha256:[0-9a-f]{64}", args["image"])
    if builder is create_tei_job:
        job = build_job_definition("tei", "org/model", gpu=gpu)
        assert job["ops"][0]["args"]["image"] == args["image"]


def test_operator_engine_images_are_preserved():
    image = "registry.example/engine@sha256:" + "1" * 64
    assert build_job_definition("tei", "org/model", image=image)["ops"][0]["args"]["image"] == image
    assert create_localai_job("org/model", image=image)["op"]["args"]["image"] == image
