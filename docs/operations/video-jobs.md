# Resume a video request

Use jobs when a video takes longer than a client connection. The customer can disconnect, return with the same account and retrieve the result without paying twice.

## Operator setup

1. Connect a video backend that accepts a job, returns an ID and lets every serving replica retrieve the same completed MP4 for at least an hour. Check that repeated downloads return identical bytes. Sites with one-shot backends should use the ordinary generation route.
2. Upgrade the [hosted plugin](../../plugins/hosted/README.md), run `inferiallm migrate` and publish a video offer with `--async-jobs`. Keep the offer, scoped serving key and internal signing key stable while jobs are open. All web replicas must use the same catalog, database, keys and job limits.
3. On the customer origin allow only the required [hosted paths](distribution.md#prepare-the-service), including GET and POST on `/api/hosted/v1/videos/jobs`. Disable caching and redact credentials and query strings in access logs. The private inference routes stay internal.
4. Test a retry, a disconnected client and a failed generation. Verify the result and charge before accepting traffic.

## Customer example

Open **Models & pricing → Use a service**, choose the video model and expand **Resume a video after disconnecting**. The example below uses a published model called `clips`. Save one unique request ID per video. Keep it unchanged on retries, including when the first response was lost.

```sh
jobs=https://inference.example.org/api/hosted/v1/videos/jobs
curl --fail-with-body "$jobs" \
  -H "Authorization: Bearer $INFERIA_API_KEY" \
  -H "Idempotency-Key: ${VIDEO_REQUEST_ID:?Set a unique request ID}" \
  -H 'Content-Type: application/json' \
  -d '{"model":"clips","prompt":"A red sailboat"}'
```

Set `VIDEO_JOB_ID` to the returned `id`. Repeat this read while the job is in progress. Follow the response's `Retry-After` header.

```sh
curl --fail-with-body --dump-header /dev/stderr --get "$jobs" \
  -H "Authorization: Bearer $INFERIA_API_KEY" \
  --data-urlencode "id=${VIDEO_JOB_ID:?Set the returned job ID}"
```

| Response | What to do |
| --- | --- |
| 202, queued or processing | Wait and check again. The listed price is held. |
| 200, completed | Decode `data[0].b64_json` and save the MP4 immediately. Retrieval settles the original price once. |
| 200, failed or expired | The uncompleted request releases its hold. Check account activity before starting another job. |
| 409 | Check whether the request ID was already used with different input. Follow `Retry-After` if present. |
| 429 or temporary 503 | Back off and retry with the same ID. |
| 410 | The completed file is no longer available. A previous charge remains settled. |

## Limits and failure handling

The retrieval window ends one hour after submission. The provider stores the video. PostgreSQL stores the job state, a private handle and checksums, without a prompt or video file. A gateway restart after the handle was saved allows another replica to continue. If the provider accepted work and the gateway crashed before saving the handle, the job cannot be recovered. The gateway avoids resubmission and releases abandoned holds on expiry. A provider may still consume GPU time. Use provider quotas and rate limits at the edge.

Set `INFERIA_HOSTED_VIDEO_ACCOUNT_LIMIT` (1–1,024, default 4) and `INFERIA_HOSTED_VIDEO_GLOBAL_LIMIT` (1–100,000, default 128) to bound outstanding jobs across all web processes sharing the database. A request in dispatch counts toward both limits. Each service call also uses a process concurrency slot. Allow 120 seconds for submission and 30 seconds for a status lookup. The expiry task runs at startup and every minute. Let it settle active jobs. Drain work before maintenance and verify holds in **Distribution** afterward.
