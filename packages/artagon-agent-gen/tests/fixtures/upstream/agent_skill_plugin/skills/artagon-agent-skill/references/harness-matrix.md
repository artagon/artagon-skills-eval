# Harness matrix (verified 2026-11-05)

Contents: 1 skill discovery · 2 collisions · 3 trust gates · 4 MCP config
locations · 5 plugin formats · 6 per-surface limits.

Re-check a row against its source before you rely on it in a release.
Write `unspecified` for a value that this table does not give.

## 1. Skill discovery

| Harness | Project skills | User skills | Explicit invoke | APM target → skill path |
| --- | --- | --- | --- | --- |
| Claude Code | `.claude/skills/` (also nested and parent directories up to the repository root) | `~/.claude/skills/` | `/name` | `claude` → `.claude/skills/` |
| Codex CLI / IDE / app | `.agents/skills/`, in each directory from CWD up to the repository root | `~/.agents/skills/`; admin `/etc/codex/skills` | `$name`, `/skills` | `codex` → `.agents/skills/` |
| GitHub Copilot (cloud agent, code review, CLI, VS Code, JetBrains) | `.github/skills/`, `.claude/skills/`, `.agents/skills/` | `~/.copilot/skills/`, `~/.agents/skills/` | `/skills` (CLI) | `copilot` → `.agents/skills/` |
| Antigravity CLI / IDE (`agy`) | `.agents/skills/` | Under `~/.gemini/`; the path differs by release. Check it with `/skills`. | `/name` | `antigravity` (explicit-only target) → `.agents/skills/` |
| Gemini CLI (enterprise tiers only) | `.gemini/skills/` or `.agents/skills/` | `~/.gemini/skills/` or `~/.agents/skills/` | Agent-driven; asks for consent on each activation | `gemini` → `.agents/skills/` |
| Kimi | No APM `kimi` target. Use `agent-skills`, then prove discovery separately. | unspecified | unspecified | `agent-skills` → `.agents/skills/` |
| Claude API | Upload to `/v1/skills`. 30 MB uncompressed, 20 skills per request. | — | `container` parameter | n/a |
| OpenAI API (hosted shell) | Upload. 50 MB zip, 500 files, 25 MB per file, exactly one `SKILL.md`. | — | `skill_reference` | n/a |

Google retired Gemini CLI for free, AI Pro and Ultra users on 2026-06-18.
Antigravity CLI (`agy`) replaced it, and `agy plugin import gemini`
imports old extensions. Enterprise Gemini CLI still runs. Target both only
when enterprise users remain.

Two physical copies cover the main harnesses:

- `.agents/skills/` for Codex, Copilot, Antigravity, Gemini, Cursor and
  OpenCode.
- `.claude/skills/` for Claude Code.

`agent-skills` is an explicit-only APM meta-target. The `all` target does
not include it.

## 2. Collisions

- Copilot reads both `.claude/skills/` and `.agents/skills/`, so the same
  skill can show up twice.
- Codex does not merge skills with the same name. Both show up.
- Copilot CLI plugins use first-found-wins. A project skill with the same
  name silently hides a plugin skill.

## 3. Trust gates

These gates explain a skill or server that loads on one machine and not on
another. Put the trust step in the install docs.

- **Claude Code:** project `.mcp.json` servers need approval for each
  server. A cloned repository cannot approve its own servers until the
  workspace is trusted. In `claude -p` they load without a prompt.
- **Codex:** a project `.codex/config.toml` (MCP, `[skills.bundled]`,
  plugins) is read only for trusted projects.
- **Copilot CLI:** project MCP is skipped silently in untrusted folders. In
  `copilot -p` it needs prior trust or
  `GITHUB_COPILOT_PROMPT_MODE_WORKSPACE_MCP=true`. Never set that variable
  globally.
- **Gemini CLI:** workspace skills load only in trusted folders, and each
  activation asks for consent.
- **Antigravity CLI (`agy`):** folder trust is recorded in
  `~/.gemini/antigravity-cli/settings.json` (Agy 1.4). Agy checks the
  exact workspace folder, so a linked git worktree needs its own approval.
  Claude and Codex check the main checkout, so a worktree inherits their
  trust. Source: artagon-scripts `ntm_swarm::_trust_store` and
  `_trust_root`.

## 4. MCP config locations

| Harness | Project file | User file | Top-level key | Remote field | Secrets and env |
| --- | --- | --- | --- | --- | --- |
| Claude Code | `.mcp.json` | `~/.claude.json` | `mcpServers` | `url` + `type: http` | `${VAR}` and `${VAR:-default}` in `command`, `args`, `env`, `url`, `headers`. `headersHelper` for short-lived tokens. OAuth through `/mcp` or `claude mcp login`. |
| Codex | `.codex/config.toml` (trusted projects only) | `~/.codex/config.toml` | `[mcp_servers.<name>]` (TOML) | `url` (Streamable HTTP) | `env_vars`, `bearer_token_env_var`, `env_http_headers`, `http_headers_helper`. `auth = "oauth"` is the default. |
| Copilot CLI | `.mcp.json` or `.github/mcp.json`, from CWD up to the repository root | `~/.copilot/mcp-config.json` | `mcpServers` | `url` + `type: http` | `env` and `headers` are literal maps, and `${VAR}` interpolation is not documented. Keep the secret out of the project file: name it (for example `LINEAR_API_KEY`), and have each user add it to their user config with `copilot mcp add --header "Authorization: Bearer <token>"` or `--env KEY=VALUE`. |
| VS Code (Copilot agent mode) | `.vscode/mcp.json` | user `settings.json` | `servers` | `url` | `inputs`, `envFile` |
| Copilot cloud agent | Repository **Settings → Copilot → MCP servers** (UI only) | — | `mcpServers` | `url` + `type: http` | `COPILOT_MCP_*` secrets. `tools` is required. No OAuth remote servers, and tools only (no resources or prompts). |
| Antigravity CLI / IDE / 2.0 | `.agents/mcp_config.json` | `~/.gemini/config/mcp_config.json` | `mcpServers` | **`serverUrl`** (rejects `url` and `httpUrl`) | `headers`. `authProviderType: google_credentials`. OAuth with DCR. |
| Gemini CLI (enterprise) | `.gemini/settings.json` | `~/.gemini/settings.json` | `mcpServers` | `url` / `httpUrl` | `env`, `headers`. `settings.json` wins over an extension. |

Copilot code review uses a tool only when the tool sets
`annotations.readOnlyHint: true`.

## 5. Plugin formats

| Harness | Manifest | MCP in the plugin | Skills | Root variable | User secrets |
| --- | --- | --- | --- | --- | --- |
| Claude Code | `.claude-plugin/plugin.json` (only `name` is required) | `.mcp.json` at the plugin root, inline `mcpServers`, or a `.mcpb` bundle | `skills/` | `${CLAUDE_PLUGIN_ROOT}`. `${CLAUDE_PLUGIN_DATA}` for installed dependencies. | `userConfig` with `sensitive: true` (keychain) → `${user_config.KEY}` |
| Codex | Root `plugin.json` (Agent Plugins, preferred) or `.codex-plugin/plugin.json` (compatibility) | Root `mcp.json`. Auth goes under `extensions["com.openai"].auth`. | `skills/` | `${PLUGIN_ROOT}` | OAuth (`provided`, `dcr`, `cimd`) or `api_key`. No secret in the package. |
| Copilot CLI | `.plugin/plugin.json`, `plugin.json`, `.github/plugin/plugin.json`, `.claude-plugin/plugin.json` (checked in that order) | `mcpServers`: a path (such as `.mcp.json`) or inline | `skills/` | `${PLUGIN_ROOT}` | `copilot mcp` config for each user |
| Gemini CLI extension / Antigravity plugin | `gemini-extension.json` | Inline `mcpServers` | `skills/` | `${extensionPath}`, `${workspacePath}` | `settings[]` with `envVar` + `sensitive` (keychain). An extension does not inherit the shell environment. |
| Agent Plugins v1.0.0 (vendor-neutral) | Root `plugin.json` with `$schema` + `name` | Root `mcp.json` (`$schema` + `mcpServers` only) | `skills/` | `${PLUGIN_ROOT}`, `${PLUGIN_DATA}` (only in `args`, `env` values and `cwd`) | None. Secrets are forbidden, and auth is managed by the client. |

MCP precedence differs between harnesses:

- In Copilot CLI, a plugin's server definition wins over the user's, and
  the last definition wins.
- In Gemini CLI, `settings.json` wins over the extension.
- In Claude Code, the order is local > project > user > plugin > claude.ai
  connectors, and fields are not merged.

The Agent Plugins spec is governed by maintainers from Amazon, Cursor,
Microsoft, OpenAI and Vercel. A secondary source lists ChatGPT, Codex,
Cursor, Copilot, Kiro and VS Code as compatible clients, but not Claude
Code. Keep `.claude-plugin/plugin.json` next to it.

In APM 0.29.0, `apm pack --format agent-plugin` writes Agent Plugins v1:
`plugin.json`, `mcp.json`, `apm.lock.yaml` and `skills/`.

## 6. Limits for each surface

| Limit | Value |
| --- | --- |
| Claude plugin | 5,000 files and 200 MB. A top-level `bin/` blocks install on claude.ai and Cowork. A `CLAUDE.md` at the plugin root is not loaded. |
| claude.ai chat | Ignores a plugin's local (stdio or `.mcpb`) MCP server. A remote `http` server with a fixed URL becomes a connector on the plugin's Connectors tab. The user must add it or connect to it. |
| Claude Code MCP output | Warns above 10k tokens and caps at 25k by default (`MAX_MCP_OUTPUT_TOKENS`). Tool search is on by default. |
| Claude Code startup timeout | `MCP_TIMEOUT`. For each server, `timeout` in ms. |
| Codex MCP timeouts | `startup_timeout_sec` (default 10), `tool_timeout_sec` (default 60) |
