# Bundling MCP servers with skills

Contents: 1 the model · 2 declare once in APM · 3 per-harness projection ·
4 design rules · 5 MCP Apps (interactive UI) · 6 artagon-scripts
specifics.

## 1. The model

The skill carries the workflow: the sequence of tools, the decision points,
and the checks. The MCP server carries live data, authentication,
authorization and controlled side effects. A skill that depends on a server
must say so in three places:

- `compatibility` (for humans and for strict validators)
- the body (state what to do when the server is absent)
- `agents/openai.yaml` → `dependencies.tools[]` (Codex)

```yaml
# agents/openai.yaml (Codex sidecar)
policy:
  allow_implicit_invocation: false   # side-effecting skill
dependencies:
  tools:
    - type: mcp
      value: identity-kms
      description: Key generation and JWKS publication
      transport: streamable_http
      url: https://kms.internal.example.com/mcp
```

## 2. Declare once in APM

Declare each server once, under `dependencies.mcp` in `apm.yml`.
`apm install` writes the native config for each harness.

```yaml
dependencies:
  mcp:
    # Registry reference (resolved from api.mcp.github.com), pinned, with an allowlist
    - name: io.github.github/github-mcp-server
      version: "1.4.0"
      transport: stdio
      tools: ["repos", "issues"]
    # Self-defined remote server: the most portable choice
    - name: identity-kms
      registry: false
      transport: streamable-http
      url: "https://kms.internal.example.com/mcp"
      headers:
        Authorization: "Bearer ${IDENTITY_KMS_TOKEN}"
      tools: ["list_keys", "generate_key", "publish_jwks"]
    # Self-defined stdio server: needs a runtime on every machine
    - name: jwks-lint
      registry: false
      transport: stdio
      command: uvx
      args: ["jwks-lint-mcp==0.4.2"]
```

The entry fields are `name`, `registry`, `transport` (`stdio`, `http`,
`sse` or `streamable-http`), `command` (one binary, no whitespace),
`args`, `url` (http or https only), `env` (stdio only), `headers` (remote
only; CR and LF are rejected), `tools` (default `["*"]`) and `version`.

Add a server from the CLI. Use single quotes so that the shell does not
expand `${…}`:

```bash
apm install --mcp identity-kms --transport streamable-http \
  --url https://kms.internal.example.com/mcp \
  --header 'Authorization=Bearer ${IDENTITY_KMS_TOKEN}'
apm install --mcp filesystem -- npx -y @modelcontextprotocol/server-filesystem@2026.10.1 /workspace
```

Rules:

- APM never shell-expands `${VAR}`. A harness that supports substitution
  gets a native reference, such as `${env:NAME}` for Cursor or a secret
  input for VS Code. A harness with only literal values gets the value.
  Inspect each generated file before you commit it.
- Without `targets:` in the manifest, MCP ownership in the lockfile depends
  on the machine. Pin `targets`.
- `devDependencies.mcp` never reaches consumers.
- A self-defined server from a transitive package needs
  `--trust-transitive-mcp`. Never use that flag in CI.
- `-g` writes the user-scope configs and `~/.apm/apm.yml`.
- APM does not sandbox MCP servers. It does not analyze them for malware.

## 3. Projection for each harness

| Harness | APM writes | Condition |
| --- | --- | --- |
| Claude Code | `.mcp.json` (`-g`: `~/.claude.json`) | — |
| Copilot CLI | `.github/mcp.json` (`-g`: `~/.copilot/mcp-config.json`) | — |
| VS Code | `.vscode/mcp.json` (`servers` key) | Workspace only |
| Codex | `.codex/config.toml` | Only if `.codex/` exists |
| Gemini CLI | `.gemini/settings.json` | Only if `.gemini/` exists |
| Antigravity | `.agents/mcp_config.json` | Only if `.agents/` exists. Whether it writes `serverUrl` is unverified: inspect the file. |
| Cursor | `.cursor/mcp.json` | Only if `.cursor/` exists |
| Copilot cloud agent | Nothing | UI only. Document it, and ship the JSON in `docs/`. |

For marketplace distribution, generate the plugin manifests
(harness-matrix §5). One Claude-format plugin (`.claude-plugin/plugin.json`
+ `.mcp.json`) also loads in Copilot CLI. Add Agent Plugins `plugin.json`
+ `mcp.json` for Codex, Cursor, Kiro and VS Code. Add
`gemini-extension.json` for Gemini and Antigravity. Keep `name` and
`version` equal in all manifests.

## 4. Design rules

1. **Prefer a remote Streamable HTTP server with OAuth.** Nothing is
   installed on the client, no secret sits in config, and only a remote
   fixed-URL server reaches claude.ai chat. On Antigravity, the field is
   `serverUrl`.
2. **Pin a stdio server.** Use `uvx pkg==x.y.z`, `npx -y pkg@x.y.z`, or a
   hashed binary. Install dependencies into `${CLAUDE_PLUGIN_DATA}` or
   `${PLUGIN_DATA}`, never into the plugin root. Name the runtime in
   `compatibility`.
3. **Allowlist tools everywhere:**
   - APM and Copilot: `tools:`
   - Codex: `enabled_tools`, then `disabled_tools`
   - Gemini: `excludeTools`
   - Copilot cloud agent: name tools, not `"*"`
4. **Annotate tools.** Every tool gets a `title`, and either
   `readOnlyHint: true` or `destructiveHint: true`. Copilot code review
   and Anthropic's directory require the hints.
5. **Refer to tools by capability.** Qualified names differ between
   harnesses (Claude plugin tools appear as
   `mcp__plugin_<plugin>_<server>__<tool>`).
6. **Keep output small.** Paginate and filter on the server. Claude Code
   caps tool output at 25k tokens by default.
7. **Return recoverable errors.** Return an error code, a sentence that
   says what failed and why, and the next safe action. Do not return only
   an HTTP status.
8. **A per-account URL is not portable.** Agent Plugins v1 needs a fixed
   URL and has no user config. Use Claude `userConfig`, Gemini `settings`,
   or APM `${VAR}`, and document the rest.
9. **Plan the missing-server path.** The skill stops and reports which
   server is missing and how to install it. It never invents tool output.

## 5. MCP Apps (interactive UI)

- MCP Apps (`io.modelcontextprotocol/ui`, spec `2026-01-26`, stable) render
  a `ui://` resource (`text/html;profile=mcp-app`) in a sandboxed iframe.
  Claude web, desktop, mobile and Cowork render them, and so do ChatGPT and
  VS Code.
- In a Claude plugin, UI reaches chat only through a **remote** server in
  `.mcp.json`. The Claude Code terminal does not render UI. Treat
  Code-tab rendering as unsupported.
- Keep the background transparent and declare `color-scheme`. Set
  `prefersBorder: false`, and never hardcode colors.
- In this repository, the full guide is
  `docs/Building Claude Plugins with Interactive UX_ A Builder's Guide to MCP Apps (October 2026).md`.

## 6. artagon-scripts specifics

- The repository controller owns the managed services. Clients use
  `http://127.0.0.1:8090/servers/<name>/mcp` through the shared proxy, and
  `scripts/sync-mcp.sh` writes the client stanzas. Never hand-write a
  transport stanza for a managed service. Add a backend to the controller
  instead, and let sync project it.
- Loopback `http://` URLs are acceptable for local proxy servers. Any
  other host must use `https://`.
- Existing plugin manifests (for example
  `plugins/artagon-mcp-tooling/gemini-extension.json`) use `httpUrl`.
  Antigravity rejects `httpUrl` in `mcp_config.json`, so test the
  `agy plugin import gemini` conversion before you claim Antigravity MCP
  support.
- The repository APM manifests keep `dependencies.mcp: []`. The front door
  `scripts/apm.sh` checks that packed bundles carry no MCP server
  declarations. A plugin that adds `dependencies.mcp` needs an approved
  change to that gate first.
