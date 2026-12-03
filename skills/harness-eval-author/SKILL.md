---
name: harness-eval-author
description: Use when drafting harness-eval-protocol/v1 manifests, designing single-factor comparisons, preparing deterministic verifiers and MCP replay fixtures, or checking vendor-blind judge policies.
---

# Author a harness evaluation

1. Choose one experimental factor. Start from the [paired protocol](references/paired-protocol.json), which varies Codex effort while holding the task, verifier, harness, pin policy, and subscription auth constant.
2. Set each arm's `auth.auth_mode` to `subscription`. The `skill_eval` surface accepts subscription auth only. For general campaigns, obtain explicit operator approval before adding a metered arm and give its auth configuration a finite budget.
3. Omit the draft model to resolve it at freeze time. Omit effort to use the available default, or set effort when it defines the comparison. Check the resolved identifier against the harness capability's `banned_model_regex` before a live run. See [protocol fields and freeze checks](references/protocol-schema.md).
4. Give each task a deterministic verifier. Express `verifier_cmd` as an argument array. Use a repository-relative path for a verifier file or fixture.
5. Use replay cassettes for repeatable MCP inputs. Use a judge for a subjective outcome only after checking vendor separation. See [cassette and judge rules](references/cassette-and-judge.md).
6. Run `harness-eval --output json --repo-root TARGET preflight --manifest protocol.json` against the intended repository. Inspect the exit code and redacted reason. Preflight can check credential availability without dispatching subject trials.

Report the draft path, the factor under test, the validation command and its result. Obtain explicit operator authorization before passing `--allow-api-keys`, `--allow-live-mcp`, or `--allow-host-pin`. Keep credentials and token values out of fixtures and reports.

Skill marker: `artagon-skills-eval/harness-eval-author/v1`.
