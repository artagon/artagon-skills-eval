# Artagon Skills Eval

Keep these skills active in the operator CLI. Subject trials use isolated skill staging that excludes operator skills unless explicitly under test.

| Portable skill | Operator task |
| --- | --- |
| [harness-eval](skills/harness-eval/SKILL.md) | Check readiness, freeze a protocol, preview a schedule, and analyze a campaign. |
| [harness-eval-author](skills/harness-eval-author/SKILL.md) | Prepare protocol drafts, cassette fixtures, verifiers, and judge policies. |
| [harness-eval-trace](skills/harness-eval-trace/SKILL.md) | Query redacted campaign records and export OpenTelemetry spans. |

Use the installed `harness-eval` for campaign commands. Set its global `--repo-root` option to target an external checkout. Use `skill-eval` to generate and check evaluation suites, and `skill-lint` to validate skill directories and plugin manifests. Use `skillopt-runner` to check availability of the optional SkillOpt adapter. Run `harness-eval-nix-check --offline` for the standalone packaging self-check.

Four capture layers supply six DuckDB/Parquet tables. Query outcomes in `trials`, timing in `spans`, tool invocations in `tool_calls`, cassette matches in `mcp_calls`, workspace changes in `file_diffs`, and hook observations in `hook_events`. Join records by `trial_id`.

Use `auth_mode: "subscription"` by default. The `skill_eval` surface requires subscription auth for arms and judges. On the general surface, metered runs require explicit operator approval and a finite budget. Obtain explicit operator authorization before using `--allow-api-keys`, `--allow-live-mcp`, or `--allow-host-pin`. Keep credentials and tokens out of protocols, prompts, traces, and reports.
