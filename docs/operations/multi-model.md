# Test several models together

Open **Multi-model** after each deployment works on its own. This screen tests a combination using the operator's current access. Each stage uses a normal inference request and counts toward usage.

| Mode | Choose | What happens |
| --- | --- | --- |
| Compare | Two different chat deployments | Both receive the same message in parallel. Review responses and timing side by side. |
| Draft and review | A writer and a second chat deployment | The reviewer receives the request and draft. Check the review before using it. |
| Voice agent | Speech recognition, a chat deployment and speech synthesis | Upload audio. Review the transcript and the model's answer, then play the reply. |

Use **New deployment → Connect endpoint** to register existing speech services. Choose a model for each operation supported by the upstream. A service that supports both operations can be selected twice. Use a short test recording of at most 24 MiB. Confirm that the synthesis model supports the chosen voice and output length.

The console rechecks availability before a test. It coordinates the individual calls in the browser. Closing the page cancels remaining work. Upstream calls already admitted may still finish. For an application, call the individual endpoints under your application's credentials. Saving a configuration does not publish a combined API endpoint.

**Save configuration** stores deployment IDs, name, shared instructions and generation settings in the active organization. Keep secrets and personal information out of the instructions. Test messages, recordings and answers are excluded from this record. The [logging policy](security.md#inference-privacy) and each upstream's own retention policy still apply.

Deployment list permission grants visibility. Create, update and delete permissions control the corresponding changes. A stale save is rejected if another operator edited the configuration. Reload and review their changes before saving. A deleted deployment must be replaced before running the combination again.

Older workflow diagrams were browser-local. The former link opens Multi-model. Recreate any combinations worth keeping, then clear the old `inferia.workflows` and `inferia.workflow.latency` entries on that browser according to site policy. They are never imported into the organization automatically.

The [preview](simulation.md#interactive-preview) includes **Compare echo routes**. Both aliases use one simulator, so the result checks routing. The automated `--check-preview` run also exercises transcription and synthesis with a local fixture. Real speech quality and end-to-end response times need real speech services.
