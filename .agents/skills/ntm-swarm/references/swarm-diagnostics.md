# NTM Swarm & Agent Mail Diagnostics

Guide marker: `artagon-ntm-swarm/swarm-diagnostics/v1`.

Diagnose why an NTM swarm lane or Agent Mail stalls before changing state. Apply only safe fixes (`register-agents --lead LEAD` via `doctor SESSION --lead LEAD --fix`); report every approval-gated fix with its exact command and wait for user authorization. Never answer a dialog, restart a pane, edit trust/permission files, or archive the Agent Mail store without approval, and never call the MCP `health_check` tool.

## Procedure

1. Run `FRONT_DOOR doctor` (`scripts/ntm-swarm.sh doctor`) to verify `ntm`, `tmux`, `jq`, `am`, provider CLIs, folder trust, Agent Mail (`/healthz`, round trip, store size, Claude/Codex allow rules, Agy/Copilot MCP configs), skill front matter, and tmux `allow-passthrough`.
2. For a live session, run `FRONT_DOOR doctor SESSION --lead LEAD` to inspect per-lane mail bindings, contact links, open trust/permission dialogs, exited shells, interrupted spawns, and stale Claude settings (`doctor: LEVEL WHERE: MESSAGE [fix, safe|approval: COMMAND]`).
3. Apply safe fixes only when authorized by `FRONT_DOOR doctor SESSION --lead LEAD --fix`, then re-run `doctor` to verify. For NTM `config.toml` or custom agent template (`agents/kimi.toml`, `agents/copilot.toml`) checks, run the bundled `bash scripts/ntm_config.sh doctor --config CONFIG` or `doctor-copilot` beside this skill (see [setup](setup.md)).

## Common Swarm & Agent Mail Symptoms

| Symptom | Check | Fix | Kind |
| --- | --- | --- | --- |
| Only the last model appears after repeating `--agents` | Inspect command flags | Combine all entries in one comma-separated `--agents` list | preview only |
| `agy model is pinned by NTM; omit the model` | `agy models` | Use `agyx=N:MODEL` with an advertised ID; do not override `agy` | preview only |
| `agents spec repeats` for same model at different `@effort` | Compare `key:model` pairs | Use a count (`cod=2:gpt-6.2-sol@high`) or separate owned sessions | preview only |
| Lane first send times out or shows only `"Contact request from NAME"` | `FRONT_DOOR doctor SESSION --lead LEAD` | `FRONT_DOOR register-agents --lead LEAD` (7-day approved link; run each round and after `recover`) | safe |
| Every Claude/Codex `send_message` stops at an approval prompt | `FRONT_DOOR doctor` (allow rules) | Pre-approve the required `agent-mail` MCP tools (or run Claude review lanes in `default`/`yolo` rather than `plan`), then `recover` panes | approval |
| Pane waits at a folder-trust screen (`class=trust_screen`) | `FRONT_DOOR doctor SESSION` | `FRONT_DOOR trust PROVIDER --dry-run` then `--confirm PLAN`, or user-approved `FRONT_DOOR answer` | approval |
| Pane waits at a permission prompt (`DIALOG ... class=approval`) | `FRONT_DOOR approval inspect SESSION %N` + `tail` | User answers in pane or authorizes one `FRONT_DOOR answer SESSION %N --choice approve` (`--dry-run` -> `--confirm PLAN`) | approval |
| `PANE <lane> exited|gone` or `cli_not_running` / `pane_gone` | `FRONT_DOOR status SESSION` + `tail` | `FRONT_DOOR recover SESSION --pane=%N`, then `register-agents --lead LEAD` | approval |
| Second watcher exits 75 | `pgrep -fl 'agent_mail.sh watch'` | Keep one watcher per round; filter with `--only '*:<lane>'` | none |
| `"Too many open files (os error 24)"` in `~/.local/state/mcp/agent-mail.log` | `bash scripts/agent_mail.sh doctor --project DIR --perf` | Restart via `scripts/mcp.sh -m agent-mail restart` so launcher raises `ulimit -n` to `MCP_AGENT_MAIL_NOFILE` (default 8192), then reconcile `delivery unknown` events | approval |
