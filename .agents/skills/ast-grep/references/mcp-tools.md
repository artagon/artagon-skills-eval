# ast-grep MCP server reference

Guide marker: `artagon-ast-grep/mcp-ref/v1`.

Two servers expose the same four tools with the same arguments (checked with
`tools/list` on 2026-11-03):

| Server | Started by | Options |
| --- | --- | --- |
| `ast-grep-mcp-server` 0.1.3 (Rust port) | the Artagon MCP controller, one daemon per repository | `--config` only (or `AST_GREP_CONFIG`); it embeds its own grammars and parses `value record` without an `ERROR` node |
| upstream `ast-grep/ast-grep-mcp` (MIT, Python 3.13), pinned at commit `1e41164726d7ead57c8aa25f74946c4badba7f8a` | `uvx`, registered with the client's own command | `--config`, `AST_GREP_PATH` |

Both are opt-in; `ast-grep-setup` covers enabling them. Every tool runs the `ast-grep`
CLI, so each has a CLI equivalent you can run when the server is off.

## Tools

| Tool | Arguments | CLI it runs | Use it to |
| --- | --- | --- | --- |
| `dump_syntax_tree` | `code`, `language`, `format` = `cst` (default), `ast`, or `pattern` | `ast-grep run --pattern CODE --lang L --debug-query=FORMAT` | read node kinds (`cst`) or see how a pattern parses (`pattern`) |
| `test_match_code_rule` | `code`, `yaml` (needs `id`, `language`, `rule`) | `ast-grep scan --inline-rules YAML --json --stdin` | test a rule on a snippet; zero matches is an error that suggests `stopBy: end` |
| `find_code` | `project_folder` (absolute), `pattern`, `language` (optional), `max_results` (0 = all), `output_format` = `text` or `json` | `ast-grep run --pattern P [--lang L] --json=stream DIR` | one-node pattern search |
| `find_code_by_rule` | `project_folder` (absolute), `yaml`, `max_results`, `output_format` | `ast-grep scan --inline-rules YAML --json=stream DIR` | relational or composite rules (`inside`, `has`, `not`, `all`, `any`) |

Text output starts `Found N matches` (with `showing first M of N` when
`max_results` cut it) and prints `file:start-end` then the matched text.
Lines in text output are 1-based; `json` output keeps the 0-based
`range.start.line`.

## Languages

`bash c cpp csharp css elixir go haskell html java javascript json jsx kotlin
lua nix php python ruby rust scala solidity swift tsx typescript yaml`, plus
any `customLanguages` in the config file the server was started with.

## Server options

| Option | Effect |
| --- | --- |
| `--config PATH` or `AST_GREP_CONFIG` | the `sgconfig.yml` to use (the flag wins); a missing file stops the server |
| `AST_GREP_PATH` | the `ast-grep` command; may be a prefix such as `uv run ast-grep` |
| `--transport stdio\|sse`, `--port` (3101) | stdio for agent CLIs; SSE only when a client needs it |

The options above are the upstream server's. The managed Rust server takes
only `--config`, which the controller sets to the root `sgconfig.yml`; it does
not read `AST_GREP_PATH`. For the fallback, set `AST_GREP_PATH` to the absolute
Valhalla `ast-grep` so the server sees the same grammar as the CLI.

## Limits

- `project_folder` must be absolute; the tools do not read the client's
  working directory.
- The tools search and test only. Rewrites stay on the CLI with a preview
  (`--rewrite` without `--update-all`) and approval.
- Results carry the same evidence labels as the CLI: a match is `SUPPORTED`,
  zero matches is `PARTIAL`.
