# <plugin-name>

<One sentence: what the plugin does, and which MCP servers back it.>

## Skills

| Skill | Use it to | Explicit-only | MCP tools used |
| --- | --- | --- | --- |
| `<skill>` | <purpose> | <yes/no> | `<server>`: <tool>, <tool> |

## Install

| Harness | Command |
| --- | --- |
| APM (any harness) | `apm install <org>/<repo>#<tag> --target claude,codex,copilot,antigravity` |
| Claude Code | `/plugin marketplace add <org>/<repo>`, then `/plugin install <plugin>@<marketplace>` |
| Codex | `codex plugin marketplace add <org>/<repo>`, then install it from the Plugins directory |
| Copilot CLI | `copilot plugin install <org>/<repo>:<path>` |
| Antigravity | `agy plugin import gemini` after the Gemini extension install, or copy `.agents/` |

## Configure MCP

| Harness | File it reads | Secret names | Sign-in | Trust step |
| --- | --- | --- | --- | --- |
| Claude Code | `.mcp.json` | `<VAR>` | `/mcp` | Approve the project server |
| Codex | `.codex/config.toml` | `bearer_token_env_var = "<VAR>"` | `codex mcp login <server>` | Trust the project |
| Copilot CLI | `.github/mcp.json` (no secret); user adds the secret with `copilot mcp add --header` into `~/.copilot/mcp-config.json` | `<VAR>` | — | Trust the folder |
| Copilot cloud agent | Settings → Copilot → MCP servers | `COPILOT_MCP_<NAME>` | No OAuth remote servers | Paste `docs/copilot-cloud-agent.json` |
| Antigravity | `.agents/mcp_config.json` (`serverUrl`) | `headers` | OAuth (DCR) or `google_credentials` | Trust the exact workspace folder; a linked worktree needs its own approval |

## Verify

1. `/skills` lists `<skill>`.
2. `/mcp` shows `<server>` as connected.
3. Run the harmless invocation: `<example>`. Expect `mutations=none`.

## Limits

<Each surface marked NOT_SUPPORTED or UNPROVEN, with the reason.>

## Security

- **Tools that write:** <list>. They need approval.
- **Data that leaves the machine:** <what, and where it goes>.
- **Scopes:** <OAuth scopes>.
- **Pins:** <server versions>, `apm.lock.yaml`, and `<commit>`.
