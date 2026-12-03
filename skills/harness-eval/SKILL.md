---
name: harness-eval
description: Use when checking subscription readiness, freezing protocols, previewing paired ABBA schedules, running multi-CLI campaigns, or analyzing campaign outcomes across Claude, Codex, Antigravity, and Copilot.
---

# Run a harness evaluation

Use the installed `harness-eval` command. In the standalone source checkout, prefix it with `uv run --frozen`. Keep the operator skills in the operator CLI. Stage one in a subject workspace only when the arm explicitly evaluates that skill.

## Preview a campaign

1. Set the target with the global `--repo-root` option. For example, `harness-eval --output json --repo-root TARGET preflight --manifest protocol.json` reads the target repository's draft. Inspect `exit_code` and the failure's `reason_code`. Preflight with a manifest checks credential readiness. Add `--run-canaries` when isolation checks are requested.
2. Preview the schedule with `harness-eval --output json --repo-root TARGET run --manifest protocol.json --campaign CAMPAIGN_DIR --dry-run`. A dry run returns the schedule before subject dispatch. A preview does not require a saved frozen manifest.
3. To save the resolved arms for a subsequent run, use `harness-eval --output json --repo-root TARGET freeze --manifest protocol.json --out FROZEN.json`. The output file records the resolved model, effort, provenance, and manifest digest.
4. For an authorized live campaign, supply the frozen file to `run --frozen` and omit `--dry-run`. Inspect progress with `status --campaign CAMPAIGN_DIR`. The `analyze` command writes `summary.json`.

Use [the CLI workflow](references/cli-workflow.md) for envelope fields, paired scoring, and exit codes. Use [the auth reference](references/safety-and-auth.md) when a billing or isolation check fails.

For a new protocol or cassette, select `harness-eval-author`. For SQL queries and OpenTelemetry export, select `harness-eval-trace`.

Skill marker: `artagon-skills-eval/harness-eval/v1`.
