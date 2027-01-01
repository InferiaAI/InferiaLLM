# Sell inference to customers or distributors

The hosted plugin adds a customer portal, separate partner keys and prepaid usage. Keep the administration dashboard private. Customers use `/api/hosted/` on your public HTTPS domain.

## Price chat by token

Verify a chat request against the live deployment, including final usage in a streamed response. Copy the exact `model` value from that successful request. Create a serving key bound to the deployment UUID and store it in a server secret. The command takes only the variable name.

From the repository root, use the Python environment where you installed InferiaLLM and the hosted plugin from this checkout. The following example prepares a new file for review.

```sh
python scripts/hosted_offer.py \
  --deployment qwen3-chat --name "Qwen3 8B" \
  --key-env INFERIA_SERVING_QWEN_KEY \
  --context 8192 --max-output 1024 \
  --input-usd 0.50 --output-usd 1.50 \
  --country US --region us-east --channel both \
  --output hosted.yaml
```

- Choose `public` for customer accounts, `distributor` for partners or `both` for both groups. Registration can stay invite-only for employees. The public catalog shows all offers marked `public` even when registration is closed.
- Enter prices in US dollars per million tokens. The example charges $0.50 for input and $1.50 for output. The command preserves six decimal places and rejects finer rates.
- Use the engine’s configured context. The prompt, its formatting and the reply share 8,192 tokens. A reply limit of 1,024 leaves 7,168 for the prompt. The maximum hold is $0.005632. Using all 7,168 input and 1,024 output tokens costs $0.005120 and releases $0.000512.
- Set the actual serving country and region. Partners see these in the model feed.

The command checks the plugin schema offline. It never connects to a deployment, reads a serving key or changes a live catalog. Omit `--output` to preview the YAML. An existing file is never overwritten. For multiple deployments, combine the list entries in a separate review file and keep each model ID unique.

Keep the public chat name when changing engines. [Move a share of accounts to a new deployment](../../docs/operations/rollouts.md) and compare results before switching everyone.

## Price one result

First test the exact [model and format](../../docs/operations/model-support.md) privately. This example offers one short spoken reply for $0.01. Use a voice your model supports.

```sh
python scripts/hosted_offer.py \
  --deployment narrator --name "Narrator" --task speech \
  --key-env INFERIA_SERVING_NARRATOR --request-usd 0.01 \
  --voice alloy --max-characters 500 \
  --country US --region us-east --channel public
```

Change the task and its limits together. Use a unique deployment ID per offer. The operator chooses the voice, size and duration. A caller can request one result at a time.

| Task | Example limits | Customer supplies | Result |
| --- | --- | --- | --- |
| `ocr` | `--max-page-tokens 2048` | Multipart `file` (PNG or JPEG) | Text from one page |
| `rerank` | `--max-documents 8 --max-characters 1024` | `query`, `documents` and optional `top_n` | Sorted indices and scores |
| `speech` | `--voice alloy --max-characters 500` | `input` text | PCM WAV |
| `transcription` | `--seconds 30` | Multipart `file` | JSON text |
| `image` | `--size 512x512 --max-characters 512` | `prompt` | Base64 PNG or JPEG |
| `video` | `--size 1280x720 --seconds 4 --max-characters 512` | `prompt` | Base64 MP4 |
| `embedding` | `--max-characters 1024` | `input` text | One numeric vector |

For backends with retrievable video jobs, add `--async-jobs` to enable [recovery after a disconnect](../../docs/operations/video-jobs.md). The ordinary video route stays available.

Include `model` with every request. For [OCR and ranking](../../docs/operations/documents.md), allow up to 8 MiB including the page upload envelope (4,096 pixels per side) or 1 MiB of ranking JSON. Choose 16–4,096 output tokens per page. For ranking, choose a cap of 2–32 passages and at most 4,096 characters per query or passage. The combined configured maximum must fit 131,072 characters.

Other text requests allow 4,096 characters and 32 KiB of JSON. For transcription, send 16-bit PCM WAV at 8–48 kHz, mono or stereo, up to 60 seconds and 8 MiB including the request envelope. Image and video sides are capped at 2,048 pixels. Videos run 4–20 seconds. The gateway accepts inline results only. Response limits including encoding are 16 MiB for video, 8 MiB for image or speech, 1 MiB for embeddings and 256 KiB for transcription. Verify actual sizes with representative inputs.

For chat, you can [set a backup](../../docs/operations/rollouts.md#set-a-backup-for-chat) for customers, distributors or both. Leave this off until the second deployment has passed the same checks.

## Publish and verify

Follow the [distribution guide](../../docs/operations/distribution.md#prepare-the-service) to install the plugin, configure the catalog and credentials, run migrations and restart the service. For a first installation with standard Linux Compose, copy the reviewed catalog so the container user can read it. From your deployment directory run

```sh
test ! -e deploy/recipes/hosted.yaml && sudo install -o 10001 -m 0400 hosted.yaml deploy/recipes/hosted.yaml
```

The image runs as user 10001. Allow that user to traverse the mounted directory. Adjust ownership for rootless Docker or user namespace mapping. Keep the original private file for review. Update every web replica together.

Open **Distribution** to set registration and issue partner keys. Check `/api/hosted/catalog` for customer offers. With a funded key for each intended audience, check `GET /api/hosted/v1/models` for chat and `GET /api/hosted/v1/services` for fixed prices. Send a request using the portal example. Confirm the charge in **Traffic & charges** before sharing access. A [router listing](../../docs/operations/distribution.md#openrouter-handoff) requires separate approval.
