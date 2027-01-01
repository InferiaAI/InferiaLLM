# Check answers before moving traffic

Use this check when each prompt has one verifiable answer. It can catch a model that is faster but loses an order number, adds an unexpected field or changes a number into text.

## Prepare the cases

Create a private UTF-8 file named `cases.jsonl`. Use one JSON object per line, with a unique `prompt` and either `text` or `json`. Here are two examples.

```jsonl
{"prompt":"What is 12 times 8? Reply only with the number.","text":"96"}
{"prompt":"Extract the order number and status from 'Order 437 shipped'. Return only JSON with a numeric order and a lowercase status.","json":{"order":437,"status":"shipped"}}
```

- Text ignores whitespace at the two ends. Capitalization, punctuation and internal spaces must match.
- JSON requires an object or array. Key order and number formatting may vary. Values, types and array order must match. Extra fields, duplicate keys, prose or Markdown around the JSON fail the case. Include the required format in the prompt. The expected answer stays on the test client.
- Use synthetic examples that reflect the actual work. Review the expected answers before testing. The file allows up to 1,000 cases and 8 MiB. Keep open-ended responses and subjective quality in a separate human review.

### Require a JSON object during generation

By default the model follows the prompt alone. If your application requests JSON mode, use the same setting in the case.

```jsonl
{"prompt":"Extract order 437 shipped. Return only a JSON object with numeric order and lowercase status.","json":{"order":437,"status":"shipped"},"response_format":{"type":"json_object"}}
```

Use this option only with object answers on deployments that support JSON mode. The private chat gateway forwards it to vLLM and OpenAI-compatible endpoints. The direct Anthropic and Cohere adapters omit it. Verify support on both deployments before comparing. The check sends the same setting to each model, still compares every value and never retries without the setting. Changing this option changes the suite identifier.

## Run the check

Use the [site check](site.md) first. Set `INFERIA_API_KEY` to a temporary key scoped to the candidate. For a comparison, set `INFERIA_BASELINE_KEY` to a separate key scoped to the current deployment on the same private site. From the repository root in the installed Python environment, run

```sh
python -m scripts.benchmarks.quality --authorize-test \
  --origin https://inference.example.internal --cases cases.jsonl \
  --candidate support-b --baseline support-a \
  --max-tokens 128 --min-quality 1 > quality.json
```

Omit `--baseline` to test one deployment. Use `--ca-file` for a private certificate authority. Revoke the keys afterward.

Each case sends one real, nonstreaming chat request per deployment, candidate first. Allow quota for both. The client requests temperature zero and uses a 60-second deadline per request by default. Use `--timeout` to change it. Repeat the test on the intended hardware to check consistency. The report omits prompts, replies and credentials. Check the site's logging policy separately.

## Read the result

| Exit | Meaning |
| --- | --- |
| 0 | The candidate reached the required fraction correct and retained every answer the baseline got right. |
| 1 | Review the one-based `failed_lines` in the original file. Any new miss in `regressions` fails the comparison even if the total score improved. |
| 2 | No usable score. Check the input, credentials, response format and timeout. The client stops on a failed request or truncated reply and never retries. |

If both deployments pass the same three of six cases, both score `0.5` and there are no regressions. A target of `1` still fails. Replay the missed lines privately in Sandbox. A correct number with added commentary fails a number-only case, just as a JSON object inside a code block fails a raw JSON case. If a server wraps JSON in Markdown, check the same request directly against the private engine and review its chat template. Rerun both the structured cases and the general suite after a change.

Keep the report with the exact deployment and recipe revisions. Use `quality_suite` and each deployment's `quality_score` in the [recipe comparison](tuning.md). The suite identifier covers the file bytes, scoring version and token limit. Repeat the [load test](load-testing.md) separately before [moving accounts](rollouts.md).
