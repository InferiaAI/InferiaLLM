# Inference gateway

The gateway checks access to a deployment and forwards the request to its worker or upstream service. Use `http://localhost:8000/inf/v1` for local testing in unified mode. In production use the private HTTPS address and a deployment-scoped bearer key. Keep the [hosted portal and customer keys](../../docs/operations/distribution.md) separate.

For each request send the **deployment name** in `model`. InferiaLLM resolves the model identifier used by the engine. Check [model support](../../docs/operations/model-support.md) before registering a service. An engine can implement a subset of the operations below.

## Text, documents and embeddings

| Method and path relative to the base | Request | Response |
| --- | --- | --- |
| `GET /models` | Bearer token | Visible models |
| `POST /chat/completions` | JSON with `model`, `messages` and optional `stream` | Chat choices or server-sent events ending in `[DONE]` |
| `POST /messages` | Anthropic-compatible messages. Use a bearer token or `x-api-key`. | Converted messages or stream |
| `POST /ocr` | JSON with `model`, `image` (base64 PNG or JPEG) and optional `max_tokens` | `text`, `truncated` and `usage` |
| `POST /rerank` | JSON with `model`, `query`, `documents` and optional `top_n` | `results` with zero-based `index` and `relevance_score` |
| `POST /embeddings` | JSON with `model` and `input` | Vectors in `data` |

[Read a PDF or rank passages](../../docs/operations/documents.md). OCR takes one inline image up to 8 MiB and 4,096 pixels per side. The default is 2,048 output tokens, configurable from 1 to 4,096. Check `truncated` before using the text. Output stops at 16,384 characters. Ranking accepts a query up to 4,096 characters and 1–100 passages of at most 8,192 characters each, 131,072 across all passages. By default it returns every score.

For a file question, use a compatible chat deployment. This example sends a local image inline. Set `INFERIA_BASE` to the private base URL including `/inf/v1`.

```python
import base64
import os
from pathlib import Path
import httpx

image = base64.b64encode(Path("sample.png").read_bytes()).decode("ascii")
response = httpx.post(
    os.environ["INFERIA_BASE"] + "/chat/completions",
    headers={"Authorization": "Bearer " + os.environ["INFERIA_API_KEY"]},
    json={"model": "inspection", "messages": [{"role": "user", "content": [
        {"type": "text", "text": "Describe this part."},
        {"type": "image_url", "image_url": {"url": "data:image/png;base64," + image}},
    ]}]},
    timeout=60,
)
response.raise_for_status()
print(response.json()["choices"][0]["message"]["content"])
```

Inline files are removed from the gateway's chat logging payload. Verify retention separately on the upstream server. See [file types and limits](../../docs/operations/model-support.md#ask-about-a-file).

## Audio

Transcription accepts one multipart recording with a maximum request size of 25 MiB. Speech accepts JSON up to 64 KiB and 4,096 input characters. Choose a voice supported by the deployed model.

```sh
curl --fail "$INFERIA_BASE/audio/transcriptions" \
  -H "Authorization: Bearer $INFERIA_API_KEY" \
  -F model=transcriber -F file=@sample.wav

curl --fail "$INFERIA_BASE/audio/speech" \
  -H "Authorization: Bearer $INFERIA_API_KEY" \
  -H 'Content-Type: application/json' \
  -d '{"model":"narrator","input":"Ready.","voice":"alloy","response_format":"wav"}' \
  --output reply.wav
```

## Images and video

Use JSON with a maximum request size of 24 MiB. Send local files inline as base64, up to 16 MiB per file. Choose a resolution and duration your model supports. All paths use POST except job status.

| Path | Fields in addition to `model` |
| --- | --- |
| `/images/generations` | `prompt`, optional `size`, `n` from 1 to 4, `response_format` |
| `/images/edits` | `image`, `prompt`, optional `mask` |
| `/images/variations` | `image` |
| `/videos/generations` | `prompt`, optional `input_reference`, `size`, `seconds` from 4 to 20 |
| `/videos/edits` | `video`, optional `prompt` |
| `/videos/extensions` | `video`, `prompt` |
| `GET /videos/{id}?model=<deployment>` | The same credential and deployment as the original request |

OpenAI-compatible and Omni video services receive a single generation at `/v1/videos`. The gateway retrieves status and completed content from the same origin. Video editing, extensions and multiple outputs require a compatible diffusion service.

A completed result contains a `data` list with inline `b64_json`, an image `url` or a `video_url`. A queued video has a signed `id`. [Poll that job](../../docs/operations/model-support.md#track-a-video) instead of submitting another request. Reject unexpected content types and sizes before decoding. Avoid loading an untrusted external link automatically.

## Operations

Keep the [routing and concurrency limits](../../docs/operations/gateway-routing.md) consistent across replicas. On 429, honor `Retry-After`. On a timeout, check job status or usage before reissuing a request. A live gateway alone cannot prove model readiness. [Check a deployed model](../../docs/operations/site.md) and test each media operation with an actual input before opening access.
