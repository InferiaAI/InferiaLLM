"""Exercise authenticated media routes through ASGI, including upstream wire formats."""

import base64
import json
import io
import wave
from pathlib import Path
from importlib import import_module
from unittest.mock import AsyncMock

import httpx
import pytest

from inference.app import app
from inference.config import settings
from inference.core.request_logger import RequestLogger
from inference.core.service import GatewayService

pytestmark = pytest.mark.asyncio

PNG = b"\x89PNG\r\n\x1a\nimage"
MP4 = b"\x00\x00\x00\x18ftypmp42movie"
IMAGE = base64.b64encode(PNG).decode()
VIDEO = base64.b64encode(MP4).decode()
CREATE = "/v1/videos/generations"
REQUEST = {"model": "cinema", "prompt": "Waves", "size": "1280x720", "seconds": 8}


@pytest.fixture
def provider(monkeypatch):
    deployment = {
        "id": "dep-media",
        "engine": "openai",
        "endpoint": "https://media.test/v1",
        "inference_model": "studio/model",
        "configuration": {"api_key": "upstream-token"},
    }
    requests, responses, tasks = [], [], []

    async def resolve(api_key, model, model_type="inference", sandbox=False):
        tasks.append(model_type)
        return {
            "deployment": deployment,
            "org_id": "org",
            "user_id_context": f"apikey:{api_key}",
            "log_payloads": True,
        }

    def handle(request):
        requests.append(request)
        return responses.pop(0)

    client = httpx.AsyncClient(transport=httpx.MockTransport(handle))
    monkeypatch.setattr(settings, "external_proxy_url", None)
    monkeypatch.setattr(settings, "envoy_url", None)
    monkeypatch.setattr(GatewayService, "resolve_context", resolve)
    monkeypatch.setattr(RequestLogger, "log", AsyncMock())
    monkeypatch.setattr("inference.core.pipeline.api_gateway_client.check_quota", AsyncMock())
    monkeypatch.setattr("inference.core.service.check_resolved_host", AsyncMock())
    monkeypatch.setattr("inference.core.service.http_client.get_client", lambda **kwargs: client)
    return deployment, requests, responses, tasks


async def request(method, path, key="key-1", **kwargs):
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://gateway"
    ) as client:
        return await client.request(
            method, path, headers={"Authorization": f"Bearer {key}"}, **kwargs
        )


async def poll(handle, model="cinema", key="key-1"):
    return await request("GET", f"/v1/videos/{handle}", key=key, params={"model": model})


@pytest.mark.parametrize("engine", ["openai", "vllm-omni"])
async def test_native_video_job_through_content_download(provider, engine):
    deployment, sent, replies, tasks = provider
    deployment["engine"] = engine
    replies.extend(
        [
            httpx.Response(202, json={"id": "video_12", "status": "queued"}),
            httpx.Response(200, json={"id": "video_12", "status": "in_progress"}),
            httpx.Response(200, json={"id": "video_12", "status": "completed"}),
            httpx.Response(200, content=MP4, headers={"content-type": "video/mp4"}),
        ]
    )
    response = await request(
        "POST",
        CREATE,
        json={
            **REQUEST,
            "input_reference": f"data:image/png;base64,{IMAGE}",
        },
    )
    assert response.status_code == 200
    handle = response.json()["id"]
    assert handle != "video_12"
    assert "multipart/form-data; boundary=" in sent[0].headers["content-type"]
    assert b'name="model"\r\n\r\nstudio/model' in sent[0].content
    assert b'name="seconds"\r\n\r\n8' in sent[0].content
    assert b'name="input_reference"; filename="input.png"' in sent[0].content
    assert PNG in sent[0].content

    # The next requests must be rejected locally without making any provider call.
    assert (await poll(handle, key="key-2")).status_code == 404
    assert (await poll(handle, model="another")).status_code == 404
    assert (await poll("video_12")).status_code == 404
    deployment["id"] = "other"
    assert (await poll(handle)).status_code == 404
    deployment["id"] = "dep-media"
    assert len(sent) == 1
    assert (await poll(handle)).json() == {"status": "in_progress", "id": handle}
    assert (await poll(handle)).json() == {"status": "completed", "data": [{"b64_json": VIDEO}]}
    assert [(r.method, r.url.path) for r in sent] == [
        ("POST", "/v1/videos"),
        ("GET", "/v1/videos/video_12"),
        ("GET", "/v1/videos/video_12"),
        ("GET", "/v1/videos/video_12/content"),
    ]
    assert all(r.headers["authorization"] == "Bearer upstream-token" for r in sent)
    assert set(tasks) == {"video_generation"}


@pytest.mark.parametrize("worker", [True, False])
async def test_diffusion_uses_authenticated_worker_path_or_direct_container(provider, worker):
    deployment, sent, replies, _ = provider
    deployment["engine"] = "inferia-diffusion"
    if worker:
        deployment.update(pool_id="pool", inference_token="pool-token")
    replies.extend(
        [
            httpx.Response(200, json={"data": [{"id": "job-1", "status": "pending"}]}),
            httpx.Response(200, json={"status": "completed", "output": VIDEO}),
        ]
    )
    response = await request("POST", "/v1/videos/extensions", json={**REQUEST, "video": VIDEO})
    result = await poll(response.json()["id"])
    assert result.json() == {"status": "completed", "data": [{"b64_json": VIDEO}]}
    prefix = "" if worker else "/generate"
    assert [r.url.path for r in sent] == [
        prefix + "/v1/videos/extensions",
        prefix + "/v1/videos/job-1",
    ]
    assert json.loads(sent[0].content)["video"] == VIDEO
    if worker:
        assert all(r.headers["authorization"] == "Bearer pool-token" for r in sent)
        assert all(r.headers["X-Inferia-Deployment-Id"] == "dep-media" for r in sent)


@pytest.mark.parametrize(
    "response, status",
    [
        (httpx.Response(404, text="internal job information"), 404),
        (httpx.Response(200, json={"id": "different", "status": "completed"}), 502),
        (httpx.Response(200, json={"status": "failed", "error": "internal job information"}), 200),
        (httpx.Response(307, headers={"location": "https://other.test"}), 502),
    ],
)
async def test_terminal_status_is_not_hidden_or_retried(provider, response, status):
    _, sent, replies, _ = provider
    replies.extend([httpx.Response(200, json={"id": "one", "status": "queued"}), response])
    created = await request("POST", CREATE, json=REQUEST)
    result = await poll(created.json()["id"])
    assert result.status_code == status and len(sent) == 2
    assert "internal job information" not in result.text
    if status == 200:
        assert result.json()["status"] == "failed"


async def test_image_provider_receives_only_supported_fields_and_alias(provider):
    deployment, sent, replies, tasks = provider
    deployment["engine"] = "vllm-omni"
    output = {"data": [{"b64_json": IMAGE}], "model": "studio/model"}
    replies.append(httpx.Response(200, json=output))
    options = {
        "model": "art",
        "prompt": "sky",
        "size": "1024x1024",
        "num_inference_steps": 8,
        "true_cfg_scale": 2.5,
        "seed": 10,
    }
    result = await request(
        "POST", "/v1/images/generations", json={**options, "output_path": "ignored"}
    )
    assert result.json() == {**output, "model": "art"}
    assert json.loads(sent[0].content) == {**options, "model": "studio/model"}
    assert tasks == ["image_generation"]


async def test_image_edit_uploads_raster_bytes(provider):
    _, sent, replies, _ = provider
    replies.append(httpx.Response(200, json={"data": [{"b64_json": IMAGE}]}))
    result = await request(
        "POST",
        "/v1/images/edits",
        json={
            "model": "art",
            "prompt": "sky",
            "image": f"data:image/png;base64,{IMAGE}",
        },
    )
    assert result.status_code == 200
    assert sent[0].url.path == "/v1/images/edits"
    assert b'name="image"; filename="input.png"' in sent[0].content and PNG in sent[0].content


@pytest.mark.parametrize(
    "path, options",
    [
        (CREATE, {"input_reference": "https://other.test/image"}),
        (CREATE, {"input_reference": f"data:image/jpeg;base64,{IMAGE}"}),
        (CREATE, {"seconds": 9999}),
        (CREATE, {"size": "9999x9999"}),
        (CREATE, {"n": True}),
        (CREATE, {"n": 2}),
        (CREATE, {"prompt": " "}),
        ("/v1/images/edits", {}),
        ("/v1/images/variations", {"image": VIDEO}),
        ("/v1/audio/speech", {"input": ["text"]}),
        ("/v1/audio/speech", {"input": "text", "voice": "https://other.test/sample"}),
    ],
)
async def test_invalid_media_requests_are_rejected_before_forwarding(provider, path, options):
    _, sent, _, _ = provider
    response = await request("POST", path, json={**REQUEST, **options})
    assert response.status_code == 400 and not sent


async def test_upload_limits_apply_to_chunked_bodies(provider, monkeypatch):
    _, sent, _, tasks = provider
    monkeypatch.setattr(import_module("inference.app"), "MAX_AUDIO_BYTES", 1024)

    async def stream():
        yield b"--x\r\nContent-Disposition: form-data; name=file; filename=clip.wav\r\n\r\n"
        for _ in range(4):
            yield b"x" * 20000

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://gateway"
    ) as client:
        for path, mime in [
            ("audio/transcriptions", "multipart/form-data; boundary=x"),
            ("audio/speech", "application/json"),
        ]:
            response = await client.post(
                "/v1/" + path,
                content=stream(),
                headers={"Authorization": "Bearer test", "Content-Type": mime},
            )
            assert response.status_code == 413
    assert not sent and not tasks


async def test_response_limit_applies_without_content_length(provider, monkeypatch):
    _, _, replies, _ = provider
    monkeypatch.setattr(settings, "upstream_max_response_bytes", 12)

    class Stream(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b"0123456789"
            yield b"0123456789"

    replies.append(httpx.Response(200, stream=Stream()))
    response = await request("POST", "/v1/audio/speech", json={"model": "voice", "input": "hello"})
    assert response.status_code == 502


@pytest.mark.parametrize("engine,task", [("vllm", "transcriptions"), ("vllm-omni", "speech")])
async def test_worker_audio_uses_the_right_task_and_identity(provider, engine, task):
    deployment, sent, replies, _ = provider
    deployment.update(engine=engine, pool_id="pool", inference_token="pool-token")
    speech = {
        "json": {"model": "voice", "input": "hello", "voice": "alloy", "ref_audio": "ignored"}
    }
    audio = {"files": {"file": ("clip.wav", b"RIFF", "audio/wav")}, "data": {"model": "voice"}}
    if task == "speech":
        replies.append(httpx.Response(200, content=b"RIFF", headers={"content-type": "audio/wav"}))
    else:
        replies.append(httpx.Response(200, json={"model": "studio/model", "text": "hello"}))
    for action, options in (("transcriptions", audio), ("speech", speech)):
        result = await request("POST", f"/v1/audio/{action}", **options)
        if action != task:
            assert result.status_code == 400
        elif task == "speech":
            assert result.content == b"RIFF"
        else:
            assert result.json() == {"model": "voice", "text": "hello"}
    assert len(sent) == 1
    assert sent[0].headers["authorization"] == "Bearer pool-token"
    assert sent[0].headers["X-Inferia-Deployment-Id"] == "dep-media"
    assert b"studio/model" in sent[0].content and b"ref_audio" not in sent[0].content


@pytest.mark.parametrize(
    "item",
    [
        {"url": "data:text/html;base64,Zm9v"},
        {"url": "http://insecure.test/image.png"},
        {"url": "https://user:password@media.test/test.png"},
        {"b64_json": ["this is not media"]},
    ],
)
async def test_image_result_rejects_unsafe_or_invalid_links(provider, item):
    _, _, replies, _ = provider
    replies.append(httpx.Response(200, json={"data": [item]}))
    result = await request(
        "POST", "/v1/images/generations", json={"model": "art", "prompt": "tree"}
    )
    assert result.status_code == 502


async def test_job_expiry_and_key_rotation_block_polling(provider, monkeypatch):
    _, sent, replies, _ = provider
    replies.append(httpx.Response(200, json={"id": "video", "status": "queued"}))
    monkeypatch.setattr(settings, "api_gateway_internal_key", "A" * 32)
    created = await request("POST", CREATE, json=REQUEST)
    handle = created.json()["id"]
    monkeypatch.setattr(settings, "api_gateway_internal_key", "B" * 32)
    assert (await poll(handle)).status_code == 404
    monkeypatch.setattr(settings, "api_gateway_internal_key", "A" * 32)
    with monkeypatch.context() as scoped:
        scoped.setattr("inference.core.handlers.video.time.time", lambda: 100)
        replies.append(httpx.Response(200, json={"id": "expired", "status": "queued"}))
        expired = await request("POST", CREATE, json=REQUEST)
    assert (await poll(expired.json()["id"])).status_code == 404
    assert len(sent) == 2


async def test_provider_backpressure_preserves_retry_delay(provider):
    _, _, replies, _ = provider
    replies.append(httpx.Response(429, headers={"Retry-After": "5"}, text="private"))
    result = await request("POST", CREATE, json=REQUEST)
    assert result.status_code == 429
    assert result.headers["retry-after"] == "5"
    assert "private" not in result.text


async def test_media_deadline_includes_a_slow_response_body(provider, monkeypatch):
    import asyncio

    _, _, replies, _ = provider
    monkeypatch.setattr(settings, "upstream_video_timeout_seconds", 0.02)

    class Stream(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b"{"
            await asyncio.sleep(0.2)
            yield b"}"

    replies.append(httpx.Response(200, stream=Stream()))
    result = await request("POST", CREATE, json=REQUEST)
    assert result.status_code == 504


CHAT = "/v1/chat/completions"
PIXEL = (
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
)
PICTURE = {"type": "image_url", "image_url": {"url": "data:image/png;base64," + PIXEL}}


def _sound(seconds=1):
    output = io.BytesIO()
    with wave.open(output, "wb") as wav:
        wav.setparams((1, 2, 8000, 0, "NONE", ""))
        wav.writeframes(bytes(seconds * 16000))
    return {
        "type": "input_audio",
        "input_audio": {
            "format": "wav",
            "data": base64.b64encode(output.getvalue()).decode(),
        },
    }


def _chat(*parts):
    return {
        "model": "vision",
        "messages": [
            {"role": "user", "content": [{"type": "text", "text": "Describe."}, *parts]},
        ],
    }


async def test_inline_chat_media_reaches_only_the_model(provider, monkeypatch):
    deployment, sent, replies, _ = provider
    deployment.update(engine="vllm", pool_id="pool", inference_token="private")
    video = (Path(__file__).resolve().parents[3] / "scripts/smoke/black.mp4").read_bytes()
    clip = {
        "type": "video_url",
        "video_url": {"url": "data:video/mp4;base64," + base64.b64encode(video).decode()},
    }
    sound = _sound()
    body = _chat(PICTURE, clip, sound)
    hook = AsyncMock()
    monkeypatch.setattr("common.extensions.before_request", hook)
    replies.append(httpx.Response(200, json={"choices": [], "model": "studio/model"}))
    result = await request("POST", CHAT, json=body)
    assert result.status_code == 200 and result.json()["model"] == "vision"
    assert sent[0].url.path == CHAT
    assert json.loads(sent[0].content) == {**body, "model": "studio/model"}
    for recorded in (
        RequestLogger.log.await_args.kwargs["request_payload"],
        hook.await_args.kwargs["body"],
    ):
        assert recorded["messages"][0]["content"] == [
            {"type": "text", "text": "Describe."},
            {"type": "image_url"},
            {"type": "video_url"},
            {"type": "input_audio"},
        ]


async def test_chat_media_is_omitted_from_stream_token_estimation(provider, monkeypatch):
    from inference.core.handlers.completion import drain_stream_accounting
    from inference.core.stream_processor import StreamProcessor

    _, sent, replies, _ = provider
    seen = []
    monkeypatch.setattr(
        StreamProcessor, "estimate_prompt_tokens", lambda messages, _: seen.append(messages) or 3
    )

    class Chunks(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b'data: {"choices":[{"delta":{"content":"A pixel."}}]}\n\ndata: [DONE]\n\n'

    replies.append(httpx.Response(200, stream=Chunks()))
    result = await request("POST", CHAT, json={**_chat(PICTURE), "stream": True})
    await drain_stream_accounting()
    assert "A pixel." in result.text
    assert PIXEL in sent[0].content.decode()
    assert seen and PIXEL not in json.dumps(seen)
    assert PIXEL not in str(RequestLogger.log.await_args)


async def test_chat_tool_calls_and_results_are_preserved(provider):
    _, sent, replies, _ = provider
    body = {
        "model": "tools",
        "messages": [
            {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {
                        "id": "call",
                        "type": "function",
                        "function": {"name": "weather", "arguments": "{}"},
                    }
                ],
            },
            {"role": "tool", "tool_call_id": "call", "content": "rain"},
        ],
        "tools": [{"type": "function", "function": {"name": "weather"}}],
    }
    replies.append(httpx.Response(200, json={"choices": []}))
    result = await request("POST", CHAT, json=body)
    assert result.status_code == 200
    assert json.loads(sent[0].content) == {**body, "model": "studio/model"}


@pytest.mark.parametrize(
    "body",
    [
        _chat({"type": "image_url", "image_url": {"url": "https://image.test/photo.png"}}),
        _chat({"type": "video_url", "video_url": {"url": "file:///sample.mp4"}}),
        _chat({"type": "input_audio", "input_audio": {"format": "wav", "data": "invalid!"}}),
        _chat({"type": "input_audio", "input_audio": {"format": "mp3", "data": PIXEL}}),
        _chat({"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + PIXEL}}),
        _chat({"type": "video_url", "video_url": {"url": "data:video/mp4;base64," + VIDEO}}),
        _chat({"type": "text", "text": "x", "image_url": {"url": "https://image.test/photo.png"}}),
        _chat(*([PICTURE] * 5)),
        _chat(_sound(61)),
        {**_chat(PICTURE), "extra_body": {"media_io_kwargs": {"image": {}}}},
        {**_chat(), "messages": [{"role": "assistant", "content": [PICTURE]}]},
        {
            **_chat(),
            "messages": [{"role": "user", "content": "x", "images": ["https://image.test/"]}],
        },
    ],
    ids=[
        "remote",
        "file-url",
        "bad-base64",
        "mp3",
        "mime-mismatch",
        "short-video",
        "mixed-part",
        "count",
        "duration",
        "override",
        "role",
        "alternate-format",
    ],
)
async def test_invalid_chat_content_is_rejected(provider, body):
    _, sent, _, _ = provider
    response = await request("POST", CHAT, json=body)
    assert response.status_code == 400
    assert sent == []


async def test_combined_decoded_chat_attachment_limit(provider, monkeypatch):
    _, sent, _, _ = provider
    monkeypatch.setattr("inference.core.handlers.chat_media.MAX_BYTES", 100)
    result = await request("POST", CHAT, json=_chat(PICTURE, PICTURE))
    assert result.status_code == 413
    assert not sent


async def test_media_header_validators_reject_oversized_or_truncated_files():
    from common.media import validate_image, validate_mp4

    png = base64.b64decode(PIXEL)
    assert validate_image(png) == "image/png"
    with pytest.raises(ValueError):
        validate_image(png, max_dimension=0)
    with pytest.raises(ValueError):
        validate_image(png[:-1])
    video = (Path(__file__).resolve().parents[3] / "scripts/smoke/black.mp4").read_bytes()
    validate_mp4(video)
    for kwargs in [{"max_dimension": 1}, {"max_seconds": 0}]:
        with pytest.raises(ValueError):
            validate_mp4(video, **kwargs)
    with pytest.raises(ValueError):
        validate_mp4(video[:-20])


@pytest.mark.parametrize("body", [[], {"model": [], "input": "a"}, {"model": "e", "input": True}])
async def test_malformed_embedding_request_stops_before_dispatch(provider, body):
    _, sent, _, tasks = provider
    assert (await request("POST", "/v1/embeddings", json=body)).status_code == 400
    assert not sent and not tasks
