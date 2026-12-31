"""Sandbox options must reach the model without forwarding unrelated fields."""

import pytest

from inference.core.providers.engines.image import InferaDiffusionImageAdapter
from inference.core.providers.engines.video import InferaDiffusionVideoAdapter


@pytest.mark.parametrize(
    ("adapter", "fields"),
    [
        (
            InferaDiffusionImageAdapter(),
            {"image": "abc", "negative_prompt": "text", "seed": 0},
        ),
        (
            InferaDiffusionVideoAdapter(),
            {"video": "abc", "seconds": 5, "strength": 0.5},
        ),
    ],
)
def test_media_edit_settings(adapter, fields):
    parameters = {"model": "example", "prompt": "blue sky", **fields}
    assert adapter.transform_request({**parameters, "unrelated": 1}) == parameters
