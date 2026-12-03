# Protocol fields and freeze checks

The [paired draft](paired-protocol.json) is a complete JSON input for the standalone CLI. Both arms resolve the same harness default and vary only effort. From the plugin root, preview it without a live trial:

```sh
harness-eval --output json run --manifest skills/harness-eval-author/references/paired-protocol.json --campaign preview --dry-run
```

| Field | Use |
| --- | --- |
| `schema_version`, `campaign_id`, `seed` | Use `harness-eval-protocol/v1`, a stable identifier, and a nonnegative integer seed. |
| `budget.max_wall_seconds` | Bound campaign duration. Metered auth also needs its own finite budget. |
| `arms` | Supply unique arm IDs, harness names, and nested auth objects. Use `pin_mode: "nix"` for Nix pins. |
| `arms[].mcp_servers` | Key each server by its name. Use `transport: "cassette_replay"` and a relative `cassette_path` for replay. |
| `tasks` | Supply unique task IDs and prompts. Use a deterministic argv verifier or verifier path. |
| `surface` | Use `general` or `skill_eval`. The latter requires subscription auth, including judges. |
| `repetitions`, `execution_mode` | Configure paired block repetitions and the execution backend. Defaults are one repetition and headless execution. |

## Resolve model and effort

Omit the draft model when using the harness default. Freeze uses the configured harness default or provider catalog to resolve the arm. Use an explicit effort when the experiment requires one. With no configured effort the runtime can retain the CLI default. If the model cannot resolve, inspect the overlay and correct the draft before running.

Use `harness-eval --output json --repo-root TARGET freeze --manifest protocol.json --out FROZEN.json` to save the resolved arms and their provenance. Compare each resolved model with its harness capability's `banned_model_regex`. Treat a match as a reason to stop. This review matters because the standalone freeze command currently does not call the capability validator.

Use `harness-eval --output json schema export` to inspect the packaged JSON Schema documents. The packaged protocol schema and CLI differ on arm auth and MCP server shape in this release. Validate the draft with the standalone CLI as well.
