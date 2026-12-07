# Campaign commands and results

The examples assume that `TARGET` contains a valid `protocol.json`. Replace `TARGET`, `FROZEN.json`, and `CAMPAIGN_DIR` with your paths. Resolve relative manifest paths from the target repository. Pass an absolute output path when saving a frozen file for use from another directory.

```sh
harness-eval --output json --repo-root TARGET preflight --manifest protocol.json
harness-eval --output json --repo-root TARGET run --manifest protocol.json --campaign CAMPAIGN_DIR --dry-run
harness-eval --output json --repo-root TARGET freeze --manifest protocol.json --out FROZEN.json
```

Read `ok`, `command`, and `exit_code` in the `harness-eval-envelope/v1` response. A successful command returns its result in `data`. On failure, inspect the redacted diagnostic and `reason_code`. Retain stderr when redirecting stdout. Interpret file writes from the command and its destination options.

## Analyze paired trials

1. Confirm that the frozen manifest and campaign refer to the same comparison. A paired ABBA schedule compares baseline and treatment on matched tasks.
2. Use `harness-eval --output json status --campaign CAMPAIGN_DIR` for a read-only progress check.
3. Use `harness-eval --output json analyze --campaign CAMPAIGN_DIR` when ready to write the summary. Intention-to-treat scoring accounts for scheduled failures and missing outcomes. Inspect paired lift and uncertainty, cassette-miss sensitivity, and whole-block quota censoring before interpreting the result.
4. Exit 7 with reason `quota_censored` means the quota-censored block fraction exceeds the analysis limit (20% by default). Preserve the partial campaign. Wait for subscription quota to reset before retrying.

| Exit | Operator action |
| --- | --- |
| 2 or 64 | Inspect the protocol validation or command usage diagnostic. |
| 3 | Check the requested credential or unlock the isolated store. |
| 4 | Inspect metered configuration and billing policy before retrying. |
| 5 | Stop and inspect the isolation or integrity failure. |
| 6 | Inspect verifier and cassette diagnostics. |
| 8 | Check the configured multiplexer and its readiness. |
| 69 | Identify the unavailable adapter or service in the diagnostic. |

Use `harness-eval-nix-check` for the workspace packaging self-check. Use `skill-eval generate --check --repo-root TARGET` to check generated skill suites in a consumer checkout without changing them.
