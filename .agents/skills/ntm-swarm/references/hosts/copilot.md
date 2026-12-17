Guide marker: artagon-ntm/hosts/copilot/v1.

For task preparation, message/commit composition and source handoffs, use the
[protocol CLI](../protocol-tools.md). Resolve the packaged front door and inspect
its request schemas. Keep native task completion evidence separate from the
tool's artifact and binding results.

Tags: `[live]` verified against an installed GitHub Copilot CLI release on macOS (Darwin); `[docs]` GitHub Copilot CLI documentation; `[code]` this plugin's scripts and references.

## 1. Version and sources

- Live `copilot --version` and `copilot --help` probes on macOS (Darwin), zsh. `[live]`
- Live read-only probes: `copilot --version`, `copilot --help`, `ntm-agent-mode.sh --verify cop`, `ntm_config.sh doctor-copilot`, `ntm-swarm.sh spawn --agents cop=1 --mode plan --dry-run`, `~/.copilot/config.json` (`trustedFolders`), and `~/.copilot/mcp-config.json` (`mcpServers`). `[live]`
- Plugin sources: mode launcher (`plugins/artagon-ntm-swarm/scripts/ntm-agent-mode.sh`), opt-in template installer (`plugins/artagon-ntm-swarm/scripts/ntm_config.sh` + `assets/ntm-agents/copilot.toml`), [event receipt](../event-receipt.md), [event protocol](../event-protocol.md), [Agent Mail guide](../agent-mail.md), [operations guide](../operations.md), [personas guide](../personas.md), and [host index](README.md). `[code]`

## 2. Lead: watch a round

When GitHub Copilot CLI acts as a swarm lead, run one watcher (`ntm-swarm.sh watch`) per round in a background shell session rather than polling Agent Mail in a turn loop:

1. Set an absolute round deadline before dispatch (for example `3600` s).
2. Run a single watcher (`--format lines` is default; a second watcher on the same round exits `75`):
   ```bash
   rtk proxy bash plugins/artagon-ntm-swarm/scripts/ntm-swarm.sh watch ROUND_DIR --lead LEAD --timeout 1800 \
     --only 'DONE,BLOCKED,NACK,CONTRACT,ISSUE,REPORT,INVALID,DIALOG,PANE,ACK-TIMEOUT'
   ```
   Keep `PANE` and `DIALOG` in `--only` so exited lanes and approval prompts surface immediately. `[code]`
3. Inspect background output periodically and act on `DONE`, `BLOCKED`, `DIALOG`, or `PANE` events.
4. Never poll `fetch_inbox_events` in a tight loop or start a second watcher to follow one lane (use `--only '*:<lane>'` instead). `[code]`

## 3. Lead: background builds and tests

- Run focused project-scoped `rtk` commands (`rtk bats`, `rtk pytest`, `rtk cargo test`) in the assigned checkout and check exit status explicitly.
- Do not hide stderr or nonzero exit codes behind pipes.

## 4. Notifications

- Surface only actionable swarm events to the user: approval `DIALOG` (`class=approval cli=copilot`), `BLOCKED`, `WATCH-TIMEOUT`, unexpected `PANE` exits, and round completion (`WATCH-END`). `[code]`
- Agent Mail (`agent-mail` MCP) is pull-only durable storage; leads receive worker packets via `ntm-swarm.sh watch` and wake idle workers via `ntm-swarm.sh send SESSION %N FILE --nonce NONCE`. `[code]`

## 5. Sub-agents

- Keep any native Copilot subagent or `task` delegation leaf-only: at most 4 concurrent read-only leaves, depth 1, one narrow question each, operating strictly inside the assigned worktree. `[code]`
- Children return evidence only to their parent lane and never send Agent Mail (`DONE`), touch Beads state, or modify file reservations. Verify every child claim before reporting. `[code]`

## 6. Agent Mail over MCP

- Global MCP config: `${COPILOT_HOME:-~/.copilot}/mcp-config.json` under top-level `mcpServers`. `[live]`
- Sync `agent-mail` (and any user-owned global MCP servers) into `~/.copilot/mcp-config.json` with `scripts/sync-mcp.sh --global`. Verify presence with `agent_mail.sh doctor --project "$PWD" --check-allow-rules copilot` (`copilot_mcp: "ok"`). `[code, live]`
- Workers send packets using the `agent-mail` MCP `send_message` tool with the exact arguments produced by `ntm-swarm compose-event`, never calling `fetch_inbox`, `fetch_inbox_events`, or `health_check`. `[code]`

## 7. Permissions and dialogs

NTM mode mapping in `scripts/ntm-agent-mode.sh` for key `cop` (`copilot` / `copilot-cli`): `[code, live]`

| NTM mode | Copilot CLI flag | Behavior |
| --- | --- | --- |
| `default` | *(none)* | Interactive manual approval mode |
| `plan` | `--plan` | Read-only planning mode prior to coding |
| `edits` | `--allow-tool write` | Allows workspace file writes without prompting; shell commands and unapproved MCP calls still ask |
| `auto` | `--assisted-approval` | Assisted automatic approval for safe workflow actions |
| `yolo` | `--yolo` | Bypasses tool and command confirmation prompts (`--allow-all` equivalent; gated by `--dry-run` + `--confirm PLAN`) |

Folder trust and approval dialogs:
- Copilot stores trusted workspace roots in `${COPILOT_HOME:-~/.copilot}/config.json` under the `trustedFolders` array (note: Copilot prefixes `config.json` with `//` comment lines; `ntm-swarm.sh trust copilot` preserves those leading `//` lines on write). `[live, code]`
- Like Agy, Copilot checks the workspace directory (`NTM_SWARM_REPO_ROOT`, covering `.ntm/worktrees/<session>/copilot_<n>`). Run `ntm-swarm.sh trust copilot --dry-run` and `--confirm PLAN` before spawning if `local_trust` is not `trusted`. `[code]`
- Approval dialogs (`Yes, and approve ... for the rest of the running session`, `No, and tell Copilot what to do differently`, `Allow Copilot to ...`) are classified as `approval cli=copilot`. Never answer tool or command approvals programmatically; surface the pane to the user. `[live, code]`

## 8. Internal commands and NTM registration

- Opt-in NTM registration: install `~/.config/ntm/agents/copilot.toml` via:
  ```bash
  bash plugins/artagon-ntm-swarm/scripts/ntm_config.sh install-copilot --config ~/.config/ntm/config.toml --apply
  bash plugins/artagon-ntm-swarm/scripts/ntm_config.sh doctor-copilot --config ~/.config/ntm/config.toml
  ```
- Template launch command:
  `ntm-agent-mode exec cop copilot --no-auto-update{{if .Model}} --model {{shellQuote .Model}}{{end}}{{if .ReasoningEffort}} --reasoning-effort {{shellQuote .ReasoningEffort}}{{end}}` `[code, live]`
- Native worktree naming: when spawned with `--agents cop=1 --worktrees`, NTM names the pane `<session>__copilot_1`, creates checkout `.ntm/worktrees/<session>/copilot_1`, and binds branch `ntm/<session>/copilot_1`. `[live, code]`
- Context reuse between rounds: `ntm-swarm.sh context SESSION %N compact|clear` dispatches `/compact` or `/clear` through `send`'s safety guards. `[live, code]`
- Launch personas: Copilot has no `--append-system-prompt-file` CLI flag; `#ROLE` persona text and [copilot-worker.md](../../assets/prompts/hosts/copilot-worker.md) are delivered in `ntm-swarm.sh brief AGENT --coordinator LEAD --thread T --events`. Re-send `brief --events` after `recover` or `context clear`. `[live, code]`

## 9. Worker lane on this CLI

- Work strictly inside the assigned round worktree and edit only your owned files.
- Compose packets with `ntm-swarm compose-event` and send them through the `agent-mail` MCP `send_message` tool.
- Produce one inline `DONE` packet (`report: "inline"`, `report_json` under 12 KB) after assigned checks pass, or `STATUS` (`state=idle`, `step=partial`) if the time box expires first.

## 10. Known failure modes

| Symptom | Cause | Fix |
| --- | --- | --- |
| `ntm spawn does not support --cop` | `copilot.toml` is not installed in `~/.config/ntm/agents/` | Run `ntm_config.sh install-copilot --config ~/.config/ntm/config.toml --apply` |
| `copilot_mcp` reported as `missing` by `doctor` | `~/.copilot/mcp-config.json` lacks `agent-mail` | Run `scripts/sync-mcp.sh --global` to sync `agent-mail` to Copilot |
| New Copilot pane stops at folder-trust prompt | Repo root missing from `trustedFolders` in `~/.copilot/config.json` | Run `ntm-swarm.sh trust copilot --dry-run` then `--confirm PLAN` |
| Recovered or cleared Copilot lane loses `#ROLE` persona | Copilot has no launch-time system-prompt flag | Re-send `ntm-swarm.sh brief AGENT --coordinator LEAD --thread T --events` |

## 11. Unsupported or unverified

- Non-interactive per-tool allow-rule config in `~/.copilot/` for the required Agent Mail tools in `default`, `plan`, and `edits` modes is `unverified` (`allow_rules.copilot.status == "unverified"` in `agent_mail.sh doctor --check-allow-rules copilot`); use `--mode auto` / `--mode yolo` or approve `"Yes, and approve ... for the rest of the running session"` interactively.
- Copilot model catalog scraping in `agent_identity.sh` is not recorded (`AGENT_IDENTITY_CATALOG_CLIS` covers `claude-code`, `codex-cli`, `antigravity`, and `grok-cli`), and NTM does not support a `[models.copilot]` alias table; pass explicit dot-versioned model IDs via `--agents cop=1:<model>[@<effort>]` (for example `claude-sonnet-5.5`, `claude-opus-5.5`, `claude-haiku-5.5`, `gpt-6.1-sol`, `gpt-6-astra`, `gpt-6-luna`, `gemini-3.8-flash`, or `grok-4.7`, checked in `/model` or GitHub Copilot's supported-models documentation).
