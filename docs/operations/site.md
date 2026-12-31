# Check a private site

Run this check from the operator network during [site acceptance](enterprise.md). Use the repository root and an Inferia Python environment. Supply a temporary, deployment-scoped key through `INFERIA_API_KEY` in your secret manager or shell environment. Budget for **two authenticated requests** of up to 64 output tokens each.

```sh
python -m scripts.smoke.site --origin https://inference.example.internal --model support-chat
```

With the [development environment](../../CONTRIBUTING.md) installed, you can also run `SMOKE_ORIGIN=https://inference.example.internal SMOKE_MODEL=support-chat make smoke-site`. Keep the key in the environment. This checks an existing deployment on any provider, including AWS. It never creates or removes machines.

Use the private web origin without a path. Verify that its DNS and network route belong to the intended site. The probe rejects public IP literals, URL credentials, query strings and fragments. It verifies HTTPS, ignores proxy settings and refuses redirects. For an internal CA, add `--ca-file /path/to/site-ca.pem`. HTTP is limited to loopback. For the [local simulator](simulation.md), use `--origin http://127.0.0.1:8000 --model lab-model --echo` with the preview's actual port and a matching inference key.

The probe checks `/livez`, `/servingz` and `/readyz`, then requires an anonymous chat request to return 401 or 403. It checks for nonempty text in a normal reply and streamed deltas followed by `[DONE]`. The optional `--echo` mode also checks the exact returned text. The default deadline is 60 seconds across all requests. Set `--timeout` to a positive number of seconds up to 600.

Exit code 0 means every check passed. The JSON report gives elapsed milliseconds per step and `ttft_ms` for the first streamed text. Exit code 1 identifies a failed step. The report omits credentials, prompts and replies. Check usage for both calls, revoke the temporary key, then [measure capacity on the target hardware](tuning.md).
