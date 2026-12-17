# Per-Harness Installation, MCP Configuration & Verification (`artagon-qmd`)

`artagon-qmd` ships portable Agent Skills (`qmd-search`, `qmd-setup`, `qmd-troubleshoot`) and two strictly read-only custom agents (`qmd-researcher`, `qmd-troubleshooter`) for [`tobi/qmd`](https://github.com/tobi/qmd) v2.9.0+ with **zero** bundled MCP servers (`dependencies.mcp: []`), **zero** hooks, and **zero** automatic LaunchAgents. Live queries use either the shared local loopback Streamable HTTP MCP daemon (`http://127.0.0.1:8181/mcp`) or the local `qmd` CLI installed via `artagon/aitools/qmd`.

## 1. Install

### Prerequisite: Local `qmd` Runtime

Install the attested Homebrew bottle (bundles Homebrew Node `>=22`, `better-sqlite3`, `sqlite-vec`, Apple Silicon `mac-arm64-metal`, and the opt-in `qmd-setup` helper):

```bash
brew tap artagon/aitools
brew trust --formula artagon/aitools/qmd
HOMEBREW_VERIFY_ATTESTATIONS=1 brew install artagon/aitools/qmd
```

### Portable APM Consumer Staging (`targets: [agent-skills]`)

Running `apm install` inside `plugins/artagon-qmd` deploys **zero** skills because the source package declares `dependencies.apm: []` and `targets: [agent-skills]`. APM staging stays strictly skill-only (`includes: [skills]`). Stage from a consumer workspace targeting `agent-skills`, or load the native plugin directory directly:

```bash
(
  set -euo pipefail
  mkdir ./qmd-consumer
  cd ./qmd-consumer
  cat > apm.yml <<'YAML'
name: qmd-consumer
version: 0.1.0
targets:
  - agent-skills
dependencies:
  apm:
    - /path/to/plugins/artagon-qmd
  mcp: []
  lsp: []
YAML
  apm install --target agent-skills --only apm --no-trust-bin
  apm install --frozen --target agent-skills --only apm --no-trust-bin
  apm audit --ci
  for skill in qmd-search qmd-setup qmd-troubleshoot; do
    test -f ".agents/skills/${skill}/SKILL.md" || {
      printf 'missing deployed skill: .agents/skills/%s/SKILL.md\n' "${skill}" >&2
      exit 1
    }
  done
)
```

For an existing consumer workspace that already has an `apm.yml`, append `agent-skills` under `targets:` (if absent) and `/path/to/plugins/artagon-qmd` under `dependencies.apm:` instead of overwriting `apm.yml`.

### Per-Harness Skill & Plugin Installation

| Harness | APM Staging (`--target agent-skills`) | Native Marketplace / Plugin Install |
| --- | --- | --- |
| **Claude Code (`claude`)** | Stage `.agents/skills/<skill>/SKILL.md`, then symlink or copy into `.claude/skills/` | `/plugin marketplace add artagon/artagon-scripts`, then `/plugin install artagon-qmd@artagon-scripts` (or `/plugin install artagon-qmd --marketplace artagon/artagon-scripts` on Claude Code 2.1.275+) |
| **OpenAI Codex (`codex`)** | Discovers `.agents/skills/` directly from consumer staging | `codex plugin marketplace add artagon/artagon-scripts`, then install `artagon-qmd` (`.codex-plugin/plugin.json` + `agents/openai.yaml`) |
| **Antigravity (`agy`)** | Discovers `.agents/skills/` directly from consumer staging | `agy plugin link ./plugins/artagon-qmd` (`plugin.json` + `EXTENSION.md` + `agents/*.md`) |
| **GitHub Copilot CLI (`copilot`)** | Discovers `.agents/skills/` directly from consumer staging | `copilot plugin install artagon/artagon-scripts:plugins/artagon-qmd` (`.plugin/plugin.json` + `.copilot-plugin/plugin.json` -> `com.github.copilot/agents/`) |
| **GitHub Copilot cloud agent** | Discovers repository `.agents/skills/` or `.github/skills/` for Markdown guidance only | `NOT_SUPPORTED` for local loopback `qmd` MCP or host LaunchAgents (see Section 2 and Section 4) |
| **Kimi Code (`kimi`)** | No native APM `kimi` target; stage with `--target agent-skills` (`.agents/skills/`) and verify discovery separately | Load `.kimi-plugin/plugin.json` / `kimi.plugin.json` |

### Per-Harness Read-Only Agents, NTM Personas & CAO Profiles (`qmd-researcher`, `qmd-troubleshooter`)

Both agents are strictly read-only (`mutations=none`), carry zero bundled MCP transport stanzas, and are compiled from one canonical Pydantic-validated Jinja2 template (`agent-gen/agents.yaml`) via `tools/agent-gen` (`artagon-agent-gen`) into zero-collision per-harness directories, NTM personas, and CAO v2.5.4 profiles:

```bash
./tools/agent-gen/scripts/agent-gen.py compile plugins/artagon-qmd/agent-gen/agents.yaml -o plugins/artagon-qmd --sync-manifests
./tools/agent-gen/scripts/agent-gen.py check plugins/artagon-qmd/agent-gen/agents.yaml -o plugins/artagon-qmd --sync-manifests
```

| Harness / Orchestrator | Plugin Source Path | Discovery / Install | Invocation & Scope Notes |
| --- | --- | --- | --- |
| **Antigravity (`agy`)** | `agents/qmd-researcher.md`, `agents/qmd-troubleshooter.md` | Auto-discovered by `agy plugin link ./plugins/artagon-qmd` (via root `plugin.json`); or copy to `.agents/agents/` or `~/.gemini/config/agents/` | Minimal strict frontmatter (`name`, `description`, `model: inherit`); passes `agy plugin validate --strict` (`agents 2`) |
| **Claude Code (`claude`)** | `claude/agents/qmd-researcher.md`, `claude/agents/qmd-troubleshooter.md` | Auto-loaded via `.claude-plugin/plugin.json` `"agents"` array (replaces default root `agents/` scan so Claude never reads Antigravity or Copilot files) | YAML list `tools` + `disallowedTools: [Write, Edit, NotebookEdit]`, `model: inherit`, `effort: medium`, `maxTurns: 12`, preloaded `skills`; omits `permissionMode`, `mcpServers`, `hooks` (ignored in Claude plugin subagents) |
| **GitHub Copilot CLI & VS Code (`copilot`)** | `com.github.copilot/agents/qmd-researcher.agent.md`, `com.github.copilot/agents/qmd-troubleshooter.agent.md` | Auto-loaded via `.plugin/plugin.json` (Copilot CLI lookup priority #1) and `.copilot-plugin/plugin.json` (`"agents": "./com.github.copilot/agents/"`), or copy to `.github/agents/` / `~/.copilot/agents/` | Omits `target` (loads in both Copilot CLI and VS Code) and `mcp-servers`; least-privilege `qmd/<tool>` allowlist; `qmd-researcher` allows model delegation (`disable-model-invocation: false`), while `qmd-troubleshooter` is user-invoked (`disable-model-invocation: true`, `user-invocable: true`) |
| **OpenAI Codex (`codex`)** | `codex/agents/qmd-researcher.toml`, `codex/agents/qmd-troubleshooter.toml` | Codex plugins cannot bundle subagents; copy `codex/agents/*.toml` to `.codex/agents/` (project) or `~/.codex/agents/` (user). Skill sidecars stay in `skills/*/agents/openai.yaml` | `sandbox_mode = "read-only"`, `model_reasoning_effort = "medium"`, inherits session model and trusted `~/.codex/config.toml` `[mcp_servers.qmd]` |
| **Kimi Code (`kimi`)** | `claude/agents/qmd-researcher.md`, `claude/agents/qmd-troubleshooter.md` | Run `kimi --agent-file plugins/artagon-qmd/claude/agents/qmd-researcher.md` (or `qmd-troubleshooter.md`), or copy into `.kimi-code/agents/`, `~/.kimi-code/agents/`, or `.agents/agents/` | Directly compatible with Kimi Code's PascalCase tool names (`Read`, `Grep`, `Glob`, `Bash`, `mcp__qmd__*`) and `disallowedTools`; Kimi ignores Claude-only keys (`model`, `effort`, `maxTurns`, `skills`) |
| **NTM Personas (`ntm`)** | `assets/personas/qmd-researcher.md`, `assets/personas/qmd-troubleshooter.md`, `ntm/personas.toml` | Pass `--plugin-personas-dir plugins/artagon-qmd/assets/personas` to `scripts/lib/ntm_personas.py` (Stage-1 composable parts), or merge/load `ntm/personas.toml` (`swarm-qmd-researcher`, `swarm-qmd-troubleshooter`, `qmd-team` set) | Plain LF Markdown parts (`<= 4096` B, no YAML frontmatter, zero transport tokens passing `PROTOCOL_LINT_RE`); native TOML extends `swarm-member`; excluded from skill-only APM staging |
| **CAO Profiles (`cao`)** | `cao-profiles/qmd-researcher.md`, `cao-profiles/qmd-troubleshooter.md` | Copy to `.cao/agents/` or `${CAO_HOME_DIR:-~/.aws/cli-agent-orchestrator}/agent-store/`, or add `plugins/artagon-qmd/cao-profiles` to CAO `agents.extra_dirs` | CAO v2.5.4 `agent_profile.schema.json` compliant (`provider: claude_code`, `role: reviewer`, `permissionMode: plan`, `allowedTools` with `@qmd/*`, `claudeConfig.effort: medium`); CAO-only `send_message` callback lives in an isolated appendix separate from the shared role body |

> **Note:** The Homebrew formula helper `qmd-setup --install-skills` installs only the single upstream `qmd` skill (`pkgshare/skills/qmd`) bundled by `artagon/aitools/qmd`, not this 3-skill `artagon-qmd` plugin (`qmd-search`, `qmd-setup`, `qmd-troubleshoot`) or its custom agents. Install `artagon-qmd` via APM consumer staging or the native marketplace / plugin commands above.

## 2. Configure MCP

`artagon-qmd` keeps `dependencies.mcp: []` (required by the `artagon-scripts` `scripts/apm.sh` gate). Start one shared loopback HTTP daemon (`com.artagon.qmd-mcp` on macOS or `systemd --user` on Linux) listening strictly on `http://127.0.0.1:8181/mcp`, then wire each local harness either via the managed `artagon-scripts` controller or via the harness's native config file.

### Managed Multi-CLI Sync (`artagon-scripts`)

Add `qmd` once to `~/.config/artagon/mcp-extra-servers.json` (`chmod 0600`, preserving existing entries):

```json
{
  "mcpServers": {
    "qmd": {
      "type": "http",
      "url": "http://127.0.0.1:8181/mcp"
    }
  }
}
```

Preview and apply with the **repository root** `scripts/sync-mcp.sh` (never a plugin subpath copy), then verify:

```bash
scripts/sync-mcp.sh --global --add qmd --dry-run
scripts/sync-mcp.sh --global --add qmd
plugins/artagon-mcp-tooling/scripts/verify-mcp-configs.sh
```

### Per-Harness MCP Files, Secrets, Sign-In, & Trust Gates

| Harness | Config File It Reads | Transport Field & Allowlist | Secret Names & Sign-In | Trust / Approval Step |
| --- | --- | --- | --- | --- |
| **Claude Code** | Project `.mcp.json` or user `~/.claude.json` (`mcpServers`) | `"type": "http"`, `"url": "http://127.0.0.1:8181/mcp"` | None (local loopback; no OAuth or token) | Approve the project `.mcp.json` server when prompted (`claude -p` loads approved/trusted workspace servers without a prompt) |
| **OpenAI Codex** | Project `.codex/config.toml` or user `~/.codex/config.toml` (`[mcp_servers.qmd]`) | `url = "http://127.0.0.1:8181/mcp"`, `enabled_tools = ["query", "get", "multi_get", "status", "metadata"]` (also declared in `skills/qmd-search/agents/openai.yaml`) | None (local loopback) | Trust the project directory in Codex; untrusted projects ignore `.codex/config.toml` |
| **Antigravity (`agy`)** | Project `.agents/mcp_config.json` or user `~/.gemini/config/mcp_config.json` (`mcpServers`) | **`"serverUrl": "http://127.0.0.1:8181/mcp"`** (Antigravity rejects `url` and `httpUrl`) | None (local loopback) | **Antigravity trusts the exact workspace folder** (`trustedWorkspaces` in `~/.gemini/antigravity-cli/settings.json`), so **linked Git worktrees need their own separate folder approval** |
| **GitHub Copilot CLI** | Project `.mcp.json` / `.github/mcp.json` or user `~/.copilot/mcp-config.json` (`mcpServers`) | `"type": "http"`, `"url": "http://127.0.0.1:8181/mcp"`, `"tools": ["query", "get", "multi_get", "status", "metadata"]` | None (local loopback) | Trust the workspace folder (project MCP is skipped silently in untrusted folders; in `copilot -p`, use prior trust or scoped `GITHUB_COPILOT_PROMPT_MODE_WORKSPACE_MCP=true`, never globally) |
| **GitHub Copilot cloud agent** | Repository **Settings -> Copilot -> MCP servers** (UI only; no config file) | **`NOT_SUPPORTED`** for host `127.0.0.1:8181` loopback MCP | None — no `COPILOT_MCP_*` secret and **no `docs/copilot-cloud-agent.json` loopback paste applies** | Cannot reach a developer's host loopback interface from the GitHub-hosted cloud sandbox; do not paste loopback URLs into cloud agent settings |
| **Kimi Code** | Managed via root `scripts/sync-mcp.sh --global --add qmd` | `http://127.0.0.1:8181/mcp` | None (local loopback) | Approve the workspace when prompted (worktree trust inheritance: `unspecified`) |

### Per-Host Explicit-Only Invocation Controls (`qmd-setup`)

Portable `SKILL.md` frontmatter keeps only the six Agent Skills spec keys (`name`, `description`, `license`, `compatibility`, `metadata`, `allowed-tools`). Because `qmd-setup` guides mutating operations (package install, `index.yml`, LaunchAgents, MCP sync), explicit-only controls are applied per host:

- **OpenAI Codex:** Enforced in `skills/qmd-setup/agents/openai.yaml` (`policy.allow_implicit_invocation: false`). Invoke explicitly with `$qmd-setup`.
- **Claude Code:** Portable `SKILL.md` omits Claude-only keys for strict spec compatibility. Users who want Claude Code to block implicit invocation can add `disable-model-invocation: true` in a Claude-target copy or local override.
- **GitHub Copilot CLI:** Per-user `/skills` disable (a repository cannot enforce it).
- **Antigravity (`agy`):** Per-user `/skills disable` (a repository cannot enforce it).
- **Kimi Code:** Per-host implicit-invocation toggle is `unspecified`.
- **All hosts:** `qmd-setup` defaults strictly to read-only preflight (`qmd-doctor.sh`, `qmd status`, `qmd doctor`, `--dry-run`) and forbids mutating installs, config writes, or `launchctl` loads without explicit user approval.

## 3. Verify

1. Confirm `qmd-search`, `qmd-setup`, and `qmd-troubleshoot` appear in `/skills` for your harness, and verify the two read-only agents (`qmd-researcher`, `qmd-troubleshooter`) are discovered on your harness (for example, `agy plugin validate --strict plugins/artagon-qmd`, `claude plugin validate --strict plugins/artagon-qmd`, or `copilot --plugin-dir plugins/artagon-qmd plugin list --json`).
2. Confirm `/mcp` reports `qmd` connected (if running the loopback HTTP daemon) and run the read-only health script:
   ```bash
   plugins/artagon-qmd/skills/qmd-setup/scripts/qmd-doctor.sh --json
   ```
   Expect exit `0` when `qmd` is installed (exit `69` with install recovery when missing), `"mutations": "none"`, and `"health.status": "ok"` when the loopback daemon is active.
3. Run the harmless read-only invocations (all expect `mutations=none`):
   - `qmd-search` / `qmd-researcher`: `qmd-search list available collections and find notes about loopback HTTP setup without modifying the index`
   - `qmd-setup` (explicit `$qmd-setup` on Codex): `$qmd-setup audit qmd installation, GPU settings, and daemon readiness without changing any config`
   - `qmd-troubleshoot` / `qmd-troubleshooter`: `qmd-troubleshoot diagnose why com.artagon.qmd-refresh hung and check daemon health without mutating anything`

## 4. Limits

| Surface / Capability | Status | Reason |
| --- | --- | --- |
| **GitHub Copilot cloud agent** loopback `qmd` MCP | `NOT_SUPPORTED` | Cloud sandbox cannot reach host `http://127.0.0.1:8181/mcp`; no `docs/copilot-cloud-agent.json` loopback config applies because there is no cloud-hosted `qmd` endpoint |
| **`claude.ai` web / hosted sandboxes** without local shell or `qmd` | `NOT_SUPPORTED` | Hosted chat ignores local loopback MCP servers and cannot execute local `qmd` CLI; `qmd-search` and `qmd-researcher` stop and report missing server/CLI without inventing output |
| **OpenAI Codex plugin-bundled subagents** | `NOT_SUPPORTED` | Codex plugins support skills, hooks, MCP servers, and apps only; copy `codex/agents/*.toml` into `.codex/agents/` or `~/.codex/agents/` explicitly |
| **Kimi Code** skill discovery & explicit-invoke syntax | `UNPROVEN` / `unspecified` | No APM `kimi` target; user-skill path and explicit invocation syntax are `unspecified` in the harness matrix and require live Kimi verification; standalone agents load via `kimi --agent-file` or `.kimi-code/agents/` |
| **APM bundled MCP projection** (`dependencies.mcp`) | `NOT_SUPPORTED` (by policy) | Repository `scripts/apm.sh` enforces `dependencies.mcp: []` and skill-only `includes: [skills]`; managed `scripts/sync-mcp.sh` projects `qmd` instead |
| **macOS `launchd` TCC directories** | Blocked by OS | `qmd update` scans all `index.yml` collections unconditionally; `~/Documents`, `~/Desktop`, `~/Downloads`, and ancestors (`~`, `$HOME`, `/`) hang unattended `launchd` refreshes unless TCC access is granted or updates run interactively |
| **Oversized or empty Markdown files** | Skipped by design | `qmd` skips `.md` files larger than 10 MB or 0 bytes and truncates single result bodies at 262,144 chars |

## 5. Security

- **Tools that write:** **None** on the `qmd` MCP server — all five MCP tools (`query`, `get`, `multi_get`, `status`, `metadata`) are strictly read-only (`readOnlyHint: true`), and both custom agents (`qmd-researcher`, `qmd-troubleshooter`) enforce `mutations=none` (read-only sandbox / disallowed write tools). Mutating actions (`brew install`, `qmd-setup`, `qmd collection add`, `qmd update`, `qmd embed`, `qmd cleanup`, `qmd trust`, `launchctl`, `scripts/sync-mcp.sh`) run only via CLI with explicit user approval.
- **Data that leaves the machine:** **None during indexing, embedding, search, or MCP serving.** All three GGUF models (`embeddinggemma`/`Qwen3-Embedding`, `Qwen3-Reranker`, `qmd-query-expansion`) run locally. Network traffic occurs only on explicit `brew install` or `qmd pull` (downloading GGUF weights from HuggingFace or `HF_ENDPOINT`).
- **Loopback & DNS-rebinding protection:** `com.artagon.qmd-mcp` binds strictly to `127.0.0.1:8181`, and `qmd` rejects spoofed non-loopback `Origin`/`Host` headers with HTTP `403`. `qmd-doctor.sh` makes zero file writes and zero network calls except `GET http://127.0.0.1:<port>/health`.
- **Scopes & secrets:** Zero OAuth scopes, API keys, or bearer tokens are required or stored in plugin, agent, or MCP manifests. Keep secret/key/certificate directories out of `~/.config/qmd/index.yml`.
- **Pins:** Attested Homebrew bottle (`HOMEBREW_VERIFY_ATTESTATIONS=1 brew install artagon/aitools/qmd`), locked package metadata (`apm.lock.yaml`), and byte-exact skill inventory (`apm.exports.json`).
