# ast-grep setup reference

Guide marker: `artagon-ast-grep/setup-ref/v1`.

Checked on 2026-11-03 with `ast-grep-valhalla` 0.51.1 (tap `artagon/aitools`),
the core `ast-grep` 0.50.0 keg, `uv`/`uvx`, Claude Code, and Codex.

## Install

| Need | Command |
| --- | --- |
| ast-grep with the Valhalla Java grammar | `brew install artagon/aitools/ast-grep-valhalla` |
| The core build instead | `brew install ast-grep` (stock Java grammar) |
| Switch the linked build | `brew unlink ast-grep && brew link ast-grep-valhalla` |
| `uvx` for the MCP server | `brew install uv` |

Both formulae install `ast-grep` and `sg`; they conflict, so one is linked.
`ast-grep-valhalla` builds the `tree-sitter-java-valhalla` grammar into the
binary, so `value class` and `value record` parse; the stock grammar turns
them into `ERROR` nodes.

## Doctor fields

`scripts/ast-grep-doctor.sh [PROJECT_ROOT]` (in this skill) prints:

| Field | Meaning |
| --- | --- |
| `active.path`, `active.version` | the `ast-grep` on `PATH` |
| `others` | `ast-grep` or `sg` on `PATH` from another installation (an `sg` beside the active binary is the same tool) |
| `active_keg` | the Homebrew keg the active binary resolves into, or null (for example a `cargo` install) |
| `shadowed_kegs` | installed ast-grep kegs other than `active_keg`, including one with the same version |
| `java_grammar` | `valhalla` when `value record P(int x) {}` parses without an `ERROR` node, `stock` otherwise |
| `sgconfig` | for `sgconfig.yml` or `sgconfig.yaml`: `{path, accepted, rules}` from `ast-grep scan --hint --inspect summary`, or `{accepted: false, error}` |
| `mcp.route` | `managed` (an `ast-grep-mcp-server` and an `mcp-proxy` both exist), `fallback` (`uvx` only), or `none` |
| `mcp.managed_server` | `MCP_AST_GREP_COMMAND` when executable, else `ast-grep-mcp-server` on `PATH`, or null |
| `mcp.proxy` | `MCP_PROXY_BIN` when executable, else `mcp-proxy` on `PATH`, or null |
| `mcp.uvx` | `present` or `missing` (the fallback runtime) |

Exit 0: the active binary runs. Exit 69: none runs (the JSON names the
install command). The doctor writes no file.

## MCP server: managed route

The Artagon MCP controller (`scripts/mcp.sh` in artagon-scripts, also shipped
in the `artagon-cli-mcp` plugin) already manages ast-grep. It runs
`ast-grep-mcp-server` (Rust port 0.1.3, `cargo install ast-grep-mcp-server`;
`MCP_AST_GREP_COMMAND` overrides the path) as one warm SSE daemon per
repository behind `mcp-proxy`, passes `--config` for a root `sgconfig.yml` or
`sgconfig.yaml`, claims a port in 10600-10699, and stops it after 1800 idle
seconds. Its tools and arguments match upstream (`dump_syntax_tree`,
`test_match_code_rule`, `find_code`, `find_code_by_rule`).

```bash
mcp.sh -q -m ast-grep attach --project "$ROOT"  # stdio bridge; starts the daemon, holds a lease
mcp.sh -m ast-grep status                      # route ready or not-ready
mcp.sh -m ast-grep doctor                      # read-only checks; passes while the daemon is idle
mcp.sh -m ast-grep emit                        # {"ast-grep": {"type": "sse", "url": ...}}
mcp.sh -m ast-grep reap-idle --now             # stop an idle daemon
```

Register the `attach` command as the client's stdio server: nothing else
starts the daemon. An `emit` URL refuses connections while the daemon is not
running. `sync-mcp.sh` does not render ast-grep; register it with the client's
own command. Use this route when the controller exists. Do not also register the upstream
server below: two servers with the same tools confuse tool choice.

## MCP server: upstream fallback

For a host without `ast-grep-mcp-server`, register upstream
`ast-grep/ast-grep-mcp`, pinned:

```bash
PIN=1e41164726d7ead57c8aa25f74946c4badba7f8a
SG="$(command -v ast-grep)"
ROOT="$(git rev-parse --show-toplevel)"
```

Claude Code (project scope; omit `--config` when the root has no `sgconfig.yml`):

```bash
claude mcp add ast-grep -s project -e AST_GREP_PATH="$SG" -- \
  uvx --from "git+https://github.com/ast-grep/ast-grep-mcp@$PIN" ast-grep-server \
  --config "$ROOT/sgconfig.yml"
```

Codex:

```bash
codex mcp add ast-grep --env AST_GREP_PATH="$SG" -- \
  uvx --from "git+https://github.com/ast-grep/ast-grep-mcp@$PIN" ast-grep-server \
  --config "$ROOT/sgconfig.yml"
```

Other CLIs: add the same command and environment to their MCP config. Each
command changes that CLI's configuration, so show it and get approval. Remove
with `claude mcp remove ast-grep -s project` or `codex mcp remove ast-grep`.

The first start downloads the server and a Python 3.13 runtime through `uv`;
later starts use the `uv` cache. A missing `--config` file stops the server.
