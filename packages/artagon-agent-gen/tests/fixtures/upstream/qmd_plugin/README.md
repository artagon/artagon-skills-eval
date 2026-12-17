# `artagon-qmd`

Portable Agent Skills for [`tobi/qmd`](https://github.com/tobi/qmd) (`@tobilu/qmd` v2.9.0+, MIT) backed by the local `qmd` CLI and optional shared loopback Streamable HTTP MCP server (`http://127.0.0.1:8181/mcp`).

## Skills

| Skill | Use it to | Explicit-only | MCP tools used |
| --- | --- | --- | --- |
| [`qmd-search`](skills/qmd-search/SKILL.md) | Search local Markdown wikis, notes, Obsidian vaults, and docs with BM25, structured `intent:`/`lex:`/`vec:`/`hyde:` hybrid queries, `qmd get`/`multi-get`, and YAML `qmd.metadata` `--filter` ASTs | no | `qmd` (optional; falls back to CLI): `query`, `get`, `multi_get`, `status`, `metadata` |
| [`qmd-setup`](skills/qmd-setup/SKILL.md) | Install `artagon/aitools/qmd`, choose model profiles (`default` vs `qwen3`), size `QMD_EMBED_PARALLELISM`, audit macOS TCC paths, and wire shared loopback HTTP MCP + refresh LaunchAgents | yes in Codex (`$qmd-setup` via `agents/openai.yaml`; portable `SKILL.md` stays spec-clean — see [`docs/install-harnesses.md`](docs/install-harnesses.md) for Claude/Copilot/Agy pinning) | none (uses `scripts/qmd-doctor.sh` + local CLI) |
| [`qmd-troubleshoot`](skills/qmd-troubleshoot/SKILL.md) | Diagnose `UntrustedTapError`, `CI` LLM disables, macOS `launchd` TCC hangs, `libggml-metal` SIGABRT 134, Bun `vec0` failures, HTTP `403`, singular `collection` MCP bugs, and vector/frontmatter drift | no (read-only first reads; explicit approval before any mutation) | none (uses `qmd-doctor.sh` + read-only host checks) |

## Agents, NTM Personas & CAO Profiles

Two strictly read-only (`mutations=none`) custom agents are authored once in the canonical [`agent-gen/agents.yaml`](agent-gen/agents.yaml) template (Pydantic v2 schema + strict Jinja2 role body) and compiled across all harnesses, NTM personas, and CAO v2.5.4 profiles with zero bundled MCP servers or write permissions:

| Agent | Role & Backing Skill | Generated Surfaces |
| --- | --- | --- |
| `qmd-researcher` | Isolated read-only Markdown knowledge-base research (`intent:`/`lex:`/`vec:`/`hyde:` hybrid queries, plural MCP `collections`, `#docid` + line citations, `SUPPORTED`/`PARTIAL` grading; backed by `qmd-search`) | Antigravity: `agents/qmd-researcher.md` · Claude Code & Kimi Code: `claude/agents/qmd-researcher.md` · Copilot CLI & VS Code: `com.github.copilot/agents/qmd-researcher.agent.md` · Codex: `codex/agents/qmd-researcher.toml` · NTM: `assets/personas/qmd-researcher.md` + `ntm/personas.toml` · CAO: `cao-profiles/qmd-researcher.md` |
| `qmd-troubleshooter` | Strictly read-only triage and setup preflight auditor (`qmd-doctor.sh --json`, `qmd doctor`/`status`, `127.0.0.1:8181/health`, `launchctl print`, TCC + RAM-tier audits, `--dry-run` previews; backed by `qmd-troubleshoot` + read-only `qmd-setup`) | Antigravity: `agents/qmd-troubleshooter.md` · Claude Code & Kimi Code: `claude/agents/qmd-troubleshooter.md` · Copilot CLI & VS Code: `com.github.copilot/agents/qmd-troubleshooter.agent.md` · Codex: `codex/agents/qmd-troubleshooter.toml` · NTM: `assets/personas/qmd-troubleshooter.md` + `ntm/personas.toml` · CAO: `cao-profiles/qmd-troubleshooter.md` |

Regenerate or drift-check all multi-harness agent files, NTM personas, CAO profiles, and selective plugin manifests from the single canonical template:

```bash
./tools/agent-gen/scripts/agent-gen.py compile plugins/artagon-qmd/agent-gen/agents.yaml -o plugins/artagon-qmd --sync-manifests
./tools/agent-gen/scripts/agent-gen.py check plugins/artagon-qmd/agent-gen/agents.yaml -o plugins/artagon-qmd --sync-manifests
```

Per-harness agent loading, standalone copy paths (Codex, Kimi, NTM, CAO), and invocation syntax: [`docs/install-harnesses.md`](docs/install-harnesses.md).

## Install

Install the attested Homebrew bottle (bundles Homebrew Node `>=22`, `better-sqlite3`, `sqlite-vec`, Apple Silicon `mac-arm64-metal`, and the opt-in `qmd-setup` helper):

```bash
brew tap artagon/aitools
brew trust --formula artagon/aitools/qmd
HOMEBREW_VERIFY_ATTESTATIONS=1 brew install artagon/aitools/qmd
```

Optional guided setup helper (preview first with `--dry-run`):

```bash
qmd-setup --model-profile qwen3 --pull --install-launchagents --install-skills --doctor --dry-run
```

| Harness | Command |
| --- | --- |
| APM (consumer workspace) | Declare `targets: [agent-skills]` and `plugins/artagon-qmd` in consumer `apm.yml`, then run `apm install --target agent-skills --only apm --no-trust-bin && apm install --frozen --target agent-skills --only apm --no-trust-bin && apm audit --ci` |
| Claude Code | `/plugin install artagon-qmd --marketplace artagon/artagon-scripts` (or `/plugin marketplace add artagon/artagon-scripts`, then `/plugin install artagon-qmd@artagon-scripts`) |
| OpenAI Codex | `codex plugin marketplace add artagon/artagon-scripts`, then install `artagon-qmd` (or discover `.agents/skills/` from APM staging) |
| Antigravity (`agy`) | `agy plugin link ./plugins/artagon-qmd` (or discover `.agents/skills/` from APM staging) |
| GitHub Copilot CLI | `copilot plugin install artagon/artagon-scripts:plugins/artagon-qmd` (reads `.plugin/plugin.json` -> `com.github.copilot/agents/`; or discover `.agents/skills/` from APM staging) |
| Kimi Code | Stage via APM `--target agent-skills` (`.agents/skills/`), load `kimi.plugin.json`, or run `kimi --agent-file plugins/artagon-qmd/claude/agents/<name>.md` |

Full per-harness setup, trust gates, and invocation controls: [`docs/install-harnesses.md`](docs/install-harnesses.md) (mirrored portably at [`skills/qmd-setup/references/install-harnesses.md`](skills/qmd-setup/references/install-harnesses.md)).

## Configure MCP

Installing or loading this plugin registers **no** MCP servers (`dependencies.mcp: []`), **no** hooks, and **no** LaunchAgents, and **never** mutates host or repository configuration files.

| Harness | File it reads | Secret names | Sign-in | Trust step |
| --- | --- | --- | --- | --- |
| Claude Code | `.mcp.json` / `~/.claude.json` (`url` + `type: "http"`) | none | none | Approve project server |
| OpenAI Codex | `.codex/config.toml` / `~/.codex/config.toml` (`[mcp_servers.qmd]`) | none | none | Trust the project |
| Antigravity (`agy`) | `.agents/mcp_config.json` / `~/.gemini/config/mcp_config.json` (**`serverUrl`**) | none | none | Trust the exact workspace folder; linked Git worktrees need separate approval |
| GitHub Copilot CLI | `.github/mcp.json` / `~/.copilot/mcp-config.json` (`url` + `type: "http"`) | none | none | Trust the folder |
| GitHub Copilot cloud agent | Settings -> Copilot -> MCP servers (UI only) | none (`NOT_SUPPORTED`) | none | Host `127.0.0.1:8181` loopback MCP is `NOT_SUPPORTED`; no `copilot-cloud-agent.json` loopback paste applies |
| Kimi Code | Managed via root `scripts/sync-mcp.sh --global --add qmd` | none | none | Approve workspace (`unspecified` for worktree inheritance) |

## Verify

1. `/skills` lists `qmd-search`, `qmd-setup`, and `qmd-troubleshoot`.
2. Run the read-only health report (writes zero files; exits `0` when `qmd` is installed, `69` when missing):
   ```bash
   plugins/artagon-qmd/skills/qmd-setup/scripts/qmd-doctor.sh --json
   ```
3. Confirm `/mcp` shows `qmd` connected (if running `com.artagon.qmd-mcp`), and run a harmless invocation such as `qmd-search list available collections and find notes about loopback HTTP setup without modifying the index` expecting `mutations=none`.

## Limits

- **GitHub Copilot cloud agent & `claude.ai` web:** Local loopback `http://127.0.0.1:8181/mcp` and local `qmd` CLI are `NOT_SUPPORTED` (`qmd-search` reports unavailability and routes to `qmd-setup` instead of inventing output).
- **Kimi Code:** No native APM `kimi` target; discovery and explicit-invoke syntax are `UNPROVEN` / `unspecified` offline.
- **macOS `launchd` TCC:** `~/Documents`, `~/Desktop`, `~/Downloads`, and ancestors (`~`, `$HOME`, `/`) block unattended `launchd` refreshes (audited by `qmd-doctor.sh`).

## Security

- **Tools that write:** None on the `qmd` MCP server (all five tools are `readOnlyHint: true`). All mutating CLI/setup/sync commands require explicit user approval.
- **Data that leaves the machine:** Zero query or document egress (all GGUF models run locally; network is used only for explicit `brew install` or `qmd pull`).
- **Scopes:** None (loopback HTTP `127.0.0.1:8181` with DNS-rebinding `Origin`/`Host` HTTP `403` guard).
- **Pins:** Attested `artagon/aitools/qmd` Homebrew bottle, `apm.lock.yaml`, and byte-exact `apm.exports.json`.

## Evaluation Suites & Offline Verification

Each skill ships `artagon/skill-evals/v2` canonical suites (`evals/evals.json`, `evals/trigger-evals.json`) and generated Waza/SkillOpt artifacts (`evals/eval.yaml`, `evals/tasks/*.yaml`, `evals/trigger_tests.yaml`, `evals/tasks.skillopt.json`).

```bash
./tools/agent-gen/scripts/agent-gen.py check plugins/artagon-qmd/agent-gen/agents.yaml -o plugins/artagon-qmd --sync-manifests
python3 -B plugins/artagon-agent-skill/skills/artagon-agent-skill/scripts/lint_skill.py --plugin-dir plugins/artagon-qmd --strict --upload
python3 -B scripts/generate-skill-evals.py --plugin artagon-qmd --check
shellcheck --enable=all plugins/artagon-qmd/skills/qmd-setup/scripts/qmd-doctor.sh
bats --tap plugins/artagon-qmd/tests/qmd_doctor.bats
pytest -q plugins/artagon-qmd/tests/test_package.py
ast-grep scan --config sgconfig.yml plugins/artagon-qmd
```

## License

MIT License (see [`LICENSE`](LICENSE) and [`NOTICE`](NOTICE)).
