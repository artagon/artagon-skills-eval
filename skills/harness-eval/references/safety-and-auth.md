# Authentication and isolation

Use `"auth": {"auth_mode": "subscription"}` for each arm. The `skill_eval` surface requires subscription credentials for every arm and judge. On the general surface, a metered arm needs explicit operator authorization, an `api_key_ref`, and a finite budget inside `auth`. A positive `max_cost_usd` or `max_tokens` is one way to cap spend.

1. Run `harness-eval --output json auth` to inspect billing policy. Use `harness-eval --output json auth check --manifest protocol.json` to check the credentials referenced by the draft. Report only the outcome and redacted reason.
2. If exit 4 reports metered contamination, remove the metered configuration from the subscription environment. Keep metered credentials separate from subscription stores. Obtain explicit operator authorization before passing `--allow-api-keys`, `--allow-live-mcp`, or `--allow-host-pin`.
3. Keep fixture instructions, hooks, and credentials out of the subject workspace unless the trial explicitly requires them. The operator skills belong in the operator CLI. Treat a failed isolation canary as a failed trial boundary.
4. Keep credential and token values out of manifests, prompts, logs, and reports. Preserve redacted diagnostics when investigating a failed run.
