---
name: ast-grep-setup
description: "Install, diagnose, or configure ast-grep and its MCP server, including PATH shadowing, Valhalla grammar, sgconfig.yml, and languageGlobs. Use ast-grep-rules for lint-rule failures."
---

# ast-grep setup

Skill marker: `artagon-ast-grep/ast-grep-setup/v1`.

Read [the setup reference](references/setup.md) for install commands, the MCP
registration per CLI, and the doctor's fields.

## Check first

Run the packaged doctor: resolve `scripts/ast-grep-doctor.sh` relative
to this SKILL.md (`DOCTOR`), then `bash DOCTOR [PROJECT_ROOT]`. It prints one JSON object and changes nothing:
the active `ast-grep` and version, other copies on `PATH`, shadowed Homebrew
kegs, the Java grammar (`valhalla` or `stock`), whether `sgconfig.yml` loads
and how many rules it has, and the MCP route (`managed`, `fallback`, `none`). Exit 69: no working
`ast-grep`.

## Fixes

| Finding | Fix | Needs approval |
| --- | --- | --- |
| No `ast-grep` | `brew install artagon/aitools/ast-grep-valhalla` | yes |
| `java_grammar: stock` | the core formula is active; `brew unlink ast-grep && brew link ast-grep-valhalla` | yes |
| A shadowed core keg | harmless; remove with `brew uninstall ast-grep` if unwanted | yes |
| `sgconfig.yml` not accepted | read the error; fix the YAML; rerun the doctor | edit |
| A script not scanned | add its basename (not its path) to `languageGlobs`; confirm with `ast-grep scan --config sgconfig.yml --inspect entity FILE` | edit |
| MCP wanted | `mcp.route: managed`: use `mcp.sh -m ast-grep doctor`; `fallback`: the `uvx` route; `none`: `brew install uv` | yes |

The two formulae conflict (both install `ast-grep` and `sg`); only one can be
linked.

## MCP server

Optional. The CLI covers every MCP tool.

1. Managed route first: where the Artagon MCP controller (`mcp.sh`) exists,
   register the stdio command `mcp.sh -q -m ast-grep attach --project ROOT`.
   It starts the per-repository daemon on demand and holds a lease. The URL
   from `mcp.sh -m ast-grep emit` works only while the daemon runs (`mcp.sh -m
   ast-grep status`). Do not register a second server beside it.
2. Fallback, no `ast-grep-mcp-server`: register the pinned upstream server
   with the CLI's own command (reference); it downloads Python 3.13 through
   `uv` on first start.

Both change client configuration: show the command and get approval.

## Harmless invocation

Example: `ast-grep-setup check this repository's ast-grep`.

Run the doctor on the repository root. Report its JSON and `mutations=none`.

## Output contract

Return the doctor JSON, each finding with its fix and whether it needs
approval, and the exact commands run.
