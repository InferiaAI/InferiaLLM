# Choose a model and check it before launch

Start with the job a customer needs. A model that can describe a video may have no way to generate one. Give each deployment a clear name, test it privately and publish only the operations it passes.

## Match the request to the deployment

Use **Deployments → New deployment** to launch an [approved recipe](recipes.md) on your pool or **Connect endpoint** for an existing service. Supply its private base URL, upstream model name and separate credential. Applications use the InferiaLLM deployment name and a scoped key. The paths below are relative to `/inf/v1`.

| Job | Deployment type | Private request | Check in the response |
| --- | --- | --- | --- |
| Chat or ask about a file | Chat and vision | `POST /chat/completions` | Correct answer, stream ends and final token counts match |
| [Read text from a scan](documents.md) | Chat and vision | `POST /ocr` | Text matches the page and `truncated` is false |
| [Rank passages](documents.md) | Document reranking | `POST /rerank` | Best match appears first with the correct input index |
| Search by meaning | Embeddings | `POST /embeddings` | Vector length matches your index |
| Turn speech into text | Audio | `POST /audio/transcriptions` | Names, numbers and language match the recording |
| Read text aloud | Audio | `POST /audio/speech` | Play the whole reply and confirm voice and format |
| Create an image | Image generation | `POST /images/generations` | Decode it and check dimensions |
| Create a clip | Video generation | `POST /videos/generations` | Play the completed file and check duration |

Use **Sandbox** for an individual request. Try [Multi-model](multi-model.md) for a voice agent. It makes three calls in sequence for a recording, a reply and spoken output. It does not provide a live telephone session. Image edits and variations and video edits and extensions require a compatible backend. Test them independently of generation.

### Ask about a file

Use a chat model trained for the input. In Sandbox attach a PNG, JPEG, WAV or MP4 and ask a question whose answer depends on the file. The browser keeps this exchange out of saved chat. With the API, use a user message with text plus inline `image_url` or `video_url` data URLs, or `input_audio` with base64 `data` and `format` set to `wav`. Remote links are rejected. A question about a file is private to the operator API. The customer chat contract accepts text only.

The API allows four files totaling 16 MiB after decoding and a 24 MiB JSON envelope. The browser accepts one. Keep images and video within 4,096 pixels per side and clips within 60 seconds. Use standalone MP4 and 16-bit PCM WAV, mono or stereo at 8–48 kHz. Container checks inspect headers. Run decoders in isolated runtimes with CPU, memory, time and network limits. Confirm the engine’s own media and context limits.

### Track a video

A service can return a result immediately or a job with an `id`. Poll `GET /inf/v1/videos/{id}?model=<deployment-name>` with the original credential. Use the ID exactly as returned. Stop on completion or failure. Respect `Retry-After`. Never submit a second paid generation to check progress.

For customer keys, use the [resumable video service](video-jobs.md) with a separate public ID and one-hour retrieval window.

Allow existing jobs to finish before upgrading from raw provider IDs. Handles expire after 24 hours and are scoped to the caller and deployment. Use the same private `INTERNAL_API_KEY` on all replicas. Drain jobs before rotating keys. The provider must make job status and content available from the same base URL. Use one backend or a shared job store with reliable routing. The gateway does not persist generated files.

## Choose the source

| What you have | How to deploy it |
| --- | --- |
| A complete Hugging Face checkpoint | Use `source: weights` with vLLM and the full 40-character commit. Choose `inference`, `embedding`, `rerank` or `audio_generation` for supported chat, vision, search or transcription models. Test on the chosen GPU. |
| Speech synthesis, image or video weights | On [GPU workers](../../apps/worker/README.md), configure a reviewed `INFERIA_IMAGE_VLLM_OMNI` by digest. Use `source: release`, `engine: vllm-omni` and `audio_generation`, `image_generation` or `video_generation`. Confirm the [image startup command](https://docs.vllm.ai/projects/vllm-omni/en/stable/getting_started/installation/gpu/) and test the specific model. A release label does not pin weights. |
| A custom runtime, converted model or existing cluster | Start it under site control. Connect a compatible endpoint. Check authentication, paths, supported fields and the exact model ID. The site owns upgrades, health, scaling and recovery of that server. |

For a transformer snapshot, include the root `config.json`, tokenizer and all weight shards from the same revision. Prefer safetensors. Layout checks can recognize `.bin` and `.pt` but cannot establish origin, safety or engine support. An adapter alone needs a base model. The pinned repository launcher cannot pick an arbitrary GGUF file. Use an approved runtime release such as an Ollama tag or attach a server that already loads the format. Treat ONNX, TensorRT plans, custom code and model-specific quantization as separate runtime qualifications.

## Decide whether to sell it

1. Test a good request, an unsupported input, an expired key, an overloaded server and a failed backend. Compare usage with actual results.
2. Measure chat time to first token and output speed. For audio measure elapsed time per second of audio. For images and video measure time to a usable result at the advertised resolution and duration. Include queueing, timeouts, failure rates and cost per successful result.
3. Repeat at peak demand and during loss of a worker. [Size capacity](capacity.md) from the slowest acceptable mix. Test both warm and cold starts and document the rollback.
4. [Publish prices](../../plugins/hosted/README.md) and test a customer and a partner key separately. Charge by token for chat or [per result](../../plugins/hosted/README.md#price-one-result) for OCR, ranking, embeddings, transcription, speech, images and video. For videos that can take over two minutes, enable [resumable jobs](video-jobs.md) only after verifying that the backend can serve the same file for the full retrieval window.
