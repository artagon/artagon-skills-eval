---
name: ntm-swarm
description: 'Use when orchestrating or operating multi-model NTM swarms end-to-end via scripts/ntm-swarm.sh, composing or watching Agent Mail lifecycle packets and reports, handling screen-verified dialogs and pane recovery, or executing assigned worker tasks with economy leaf sub-agents. Do not use for first-time NTM host setup (ntm-setup), NTM config.toml or agent templates (ntm-config), general NTM installation diagnostics (ntm-doctor), or art-swarm, Herdr, HCOM, or CAO sessions.'
license: MIT
compatibility: 'Requires bash (>= 3.2), jq, git, openssl, ntm, tmux, am (>= 0.3.29), python3 (>= 3.10 for Stage-1 composable personas/snapshots), and the local agent-mail MCP server on loopback.'
metadata:
  owner: artagon
  version: "0.6.0"
  verified: "2026-11-22"
---

# NTM Agentic Swarms (`ntm-swarm`)

Skill marker: `artagon-ntm-swarm/ntm-swarm/v1`.

Operate and coordinate every Named Tmux Manager (NTM) agentic swarm exclusively through the **single unified front door `scripts/ntm-swarm.sh`** (backed by `scripts/lib/ntm_swarm.sh`, sourced `scripts/lib/ntm_coordinator.sh`, `scripts/lib/ntm_protocol.sh`, and `scripts/agent_mail.sh`) over Agent Mail. This skill unifies multi-round swarm coordination, single-verb pane lifecycle operations, Agent Mail event/report protocol, and task-bound worker execution with bounded economy leaf sub-agents.

Native `ntm` calls (`ntm status`, `ntm --robot-dialogs`, `ntm --robot-answer-dialog`, `ntm spawn`) stay strictly confined inside `scripts/lib/ntm_swarm.sh` (`ntm_swarm::_ntm`); never drive swarm panes with raw `tmux` or direct `ntm` commands outside an approved native-exception session.

## 1. Resolve the Front Door & Role Guides

Resolve `FRONT_DOOR` from the first existing path and report it:
1. `ntm-swarm` on `PATH` (symlink to `scripts/ntm-swarm.sh`; see [setup](references/setup.md)).
2. `scripts/ntm-swarm.sh` beside this physical `SKILL.md` or in the installed `artagon-ntm-swarm` plugin root.
3. `plugins/artagon-ntm-swarm/scripts/ntm-swarm.sh` in an `artagon-scripts` checkout.

If none resolves, stop and report `front door unavailable`. Read only the packaged guide for your active role and phase (resolved relative to this physical `SKILL.md`, including in linked worktrees):

| Role / Task | Packaged Guide(s) |
| --- | --- |
| Lead from Claude Code / Codex / Agy / Copilot | Host guide: [Claude Code](references/hosts/claude.md), [Codex](references/hosts/codex.md), [Agy](references/hosts/agy.md), or [Copilot](references/hosts/copilot.md); [host index](references/hosts/README.md) |
| Multi-round Lead Coordinator (`@high` effort + dual monitors) | [coordinator playbook](references/coordinator-playbook.md) |
| Pane lifecycle, multi-model spawn, worktrees, personas, recovery | [operations](references/operations.md), [personas](references/personas.md), [native worktrees](references/native-worktrees.md), [recovery](references/recovery.md) |
| Agent Mail packets, `protocol` tools, watcher receipts, `NACK` | [event protocol](references/event-protocol.md), [event receipt](references/event-receipt.md), [protocol tools](references/protocol-tools.md), [Agent Mail guide](references/agent-mail.md) |
| Swarm & Agent Mail stall or `os error 24` diagnostics | [swarm diagnostics](references/swarm-diagnostics.md) |
| Assigned Worker & bounded economy leaf children | [delegation](references/delegation.md), [code intelligence](references/code-intelligence.md), [worker recovery](references/worker-recovery.md), [worker resources](references/worker-resources.md) |

## 2. Provider Economy Leaf Sub-Agents & Lane Matrix (`effort = high` Always)

Swarm lane keys are `cc` (Claude Code), `cod` (Codex), `agy` (Antigravity pinned model), `agyx` (Antigravity explicit model from `agy models`), and `cop` (GitHub Copilot CLI via `agents/copilot.toml`). Kimi and Grok are not swarm lanes. Combine all lanes in **one** comma-separated `--agents` spec with optional `#REF(+REF)*` (`REF := [plugin:|user:|project:]ROLE`; built-in roles: `implementer`, `test-engineer`, `adversarial-reviewer`, `reviewer`, `qa-reviewer`, `researcher`, `planner`) or pass `--lanes-file FILE` (`ntm-personas/v1`; add `--allow-project-personas` when using `project:` refs or in-repo manifests/files). Repeating `--agents` overwrites earlier flags; repeating the same `key:model` is refused in `--agents` (use a count like `cod=2:gpt-6.2-sol@high`).

Every flagship parent lane runs at **`high` effort** and delegates mechanical scans, doc lookups, `LINE#HASH` anchor extraction, and targeted test counts to **depth-1 economy leaf sub-agents at `high` effort** (max 4 concurrent leaves, parent-only return, never `low`, `medium`, or `flash_lite`):

| CLI Host | Flagship Parent Lanes (`@high`) | Economy Leaf Sub-Agent / Auxiliary (`@high`) | Exact Invocation (`effort = high` Always) |
| --- | --- | --- | --- |
| **Claude Code (`cc`)** | `claude-opus-5-5@high`, `claude-fable-5-2@high`, `claude-sonnet-5-5@high` | **Haiku 5.5 (`high`)** — `claude-haiku-5-5@high` | Native `Agent` tool with explicit `model: "haiku"` under `--effort high` (no parent forks, no `isolation: "worktree"`); auxiliary lane: `cc=1:claude-haiku-5-5@high` |
| **Codex (`cod`)** | `gpt-6.2-astra@high`, `gpt-6.2-sol@high` | **Terra 6.1 (`high`)** — `gpt-6.1-terra@high`; **Luna 6 (`high`)** — `gpt-6-luna@high` | Native child spawn (`fork_turns=none`, `model="gpt-6.1-terra"` or `"gpt-6-luna"`, `reasoning_effort="high"`); auxiliary lane: `cod=1:gpt-6.1-terra@high` |
| **Antigravity (`agy` / `agyx`)** | `gemini-4-neon-high`, `gemini-4-carbon-high`, `gemini-4-argon-high` | **Agy Hydrogen (`high`)** — `gemini-4-hydrogen-high`; **Flash (`high`)** — `gemini-3.8-flash-high` | Auxiliary lane: `agyx=1:gemini-4-hydrogen-high`; in-lane: `invoke_subagent(TypeName="research", Model="flash", Workspace="inherit")` (never `flash_lite`) |
| **Copilot (`cop`)** | `claude-opus-5.5@high`, `claude-sonnet-5.5@high`, `gpt-6.1-sol@high`, `gpt-6-astra@high` | **Haiku 5.5 (`high`)** — `claude-haiku-5.5@high`; **Luna 6 (`high`)** — `gpt-6-luna@high`; **Flash (`high`)** — `gemini-3.8-flash@high` | Auxiliary lane: `cop=1:claude-haiku-5.5@high` (`--reasoning-effort high --no-auto-update`, dotted IDs); depth-1 leaf `task` delegation inside assigned worktree |

## 3. End-to-End Lead Coordinator Sequence

1. **Preflight, Lead registration, & baseline.**
   - Run `FRONT_DOOR doctor` to check `ntm`, `tmux`, `jq`, `am`, provider folder trust, and Agent Mail `/healthz`.
   - Register the Coordinator via MCP `macro_start_session` (`reaper_exempt: true`; never print bearer or registration tokens).
   - For read-only review/planning swarms, capture the tree baseline: `FRONT_DOOR tree-capture "${SWARM_DIR}/baseline/tree-manifest.txt"`.
2. **Preview & spawn lanes, then link Agent Mail.**
   - Preview: `FRONT_DOOR spawn <swarm> --agents 'cc=1:claude-opus-5-5@high#adversarial-reviewer,cc=1:claude-fable-5-2@high#planner,cod=1:gpt-6.2-sol@high#reviewer,cod=1:gpt-6.2-astra@high#qa-reviewer' --mode yolo --dry-run [--show-personas]` (or `--lanes-file FILE [--allow-project-personas] --dry-run --show-personas`).
   - Confirm with `--confirm <PLAN>` in any mode (mandatory when any lane resolves to `yolo`, `--worktrees` is set, or project personas are used; without `--mode`, workers default to `yolo` and `#planner`-only keys default to `plan`; inspect `yolo_trust` and `persona_lanes` first, and run `FRONT_DOOR trust` if `folder_not_trusted` appears).
   - Link every pane to the Lead (7-day approved contact links, server-assigned `AdjectiveNoun` `mail_name`s): `FRONT_DOOR --session <swarm> register-agents --lead "${LEAD}"`.
3. **Prepare assignments/briefs, reserve edit scopes, & dispatch.**
   - For structured task rounds, use `FRONT_DOOR protocol prepare|compose|handoff|validate --request FILE` ([protocol tools](references/protocol-tools.md)) or `FRONT_DOOR brief AGENT --coordinator "${LEAD}" --thread T --events [--assignment FILE]`, and lease edited paths via `FRONT_DOOR reserve AGENT PATH...`.
   - Extract deterministic edit anchors with `FRONT_DOOR hashline-anchor <file> <start> <end>`, and dispatch single lanes via `FRONT_DOOR send SESSION %N PROMPT_FILE --nonce HEX` or multi-lane rounds via:
     `FRONT_DOOR dispatch-round --session <full-session> --swarm <swarm> --round <N> --lead "${LEAD}" --round-dir "${SWARM_DIR}/r<N>" --effort high --lanes "opus:claude-opus:%0@high,fable:claude-fable:%1@high,sol:codex-sol:%2@high,astra:codex-astra:%3@high"`.
4. **Run dual live background monitors (`<lane>%#` + `effort=high`).**
   - **Round Events & Heartbeat Watcher:** `FRONT_DOOR watch-round --round-dir "${SWARM_DIR}/r<N>" --lead "${LEAD}" --swarm <swarm> --interval 10 --heartbeat 25 --timeout 2400` (or single-watcher `FRONT_DOOR watch ROUND_DIR --lead "${LEAD}"`). One watcher polls per round (a second exits 75).
   - **Persistent Swarm Status Dashboard:** `FRONT_DOOR status-monitor --session <swarm> --swarm-dir "${SWARM_DIR}" --lanes "..." --interval 12` (add `--auto-answer-dialogs` **only** with explicit user authorization).
5. **Screen-verified dialogs & mid-round recovery.**
   - Use `FRONT_DOOR answer-dialogs --session <swarm>` or single-pane `FRONT_DOOR answer SESSION %N --choice option-K|approve|decline|dismiss --dry-run` -> `--confirm PLAN`.
   - Recover exited/invalidated panes with `FRONT_DOOR recover <full-session> --pane=%K` and re-run `register-agents --lead "${LEAD}"`. In managed rounds (`dispatch-round`), `lanes.txt` and `lanes-meta.tsv` are SHA-256 integrity-pinned by coordinator-private `policy.env` (`watch-round` fails closed with exit `6` on `lanes_tampered`, `lanes_meta_tampered`, or `coord_policy_missing`); do not hand-edit `lanes.txt` mid-round — re-run `FRONT_DOOR dispatch-round` to mint updated pinned tables, or pass `--allow-unmanaged-round` explicitly only for manual/unmanaged rounds.
6. **Round convergence & clean teardown.**
   - Validate `<slug>.json` / sentinel reports, run `FRONT_DOOR tree-verify` on read-only rounds, record `r<N>/LEDGER.json`, compact idle panes (`FRONT_DOOR context <full-session> %K compact`), and iterate until `0` Critical / `0` High remain.
   - Touch `${SWARM_DIR}/STOP_STATUS_MONITOR`, then run `FRONT_DOOR cleanup <full-session>` (stops owned panes, then releases leases).

## 4. Front-Door Verb Reference (`scripts/ntm-swarm.sh`)

| Verb | `scripts/ntm-swarm.sh` | Refusal / Contract to Respect |
| --- | --- | --- |
| doctor | `doctor [SESSION] [--lead NAME] [--fix]` | exit 1: missing tool or remaining finding; `--fix` applies safe mail registration/link fixes only ([swarm diagnostics](references/swarm-diagnostics.md)) |
| trust | `trust [claude\|codex\|agy\|copilot...] --dry-run`, then `--confirm PLAN` | exit 3: refused root; 4: malformed/untrusted store; 9: stale plan; 75: concurrent change |
| passthrough | `passthrough status` or `passthrough on\|all\|off [--persist] --dry-run` -> `--confirm PLAN` | exit 4: no tmux server or symlinked config; 9: stale plan; 64: usage |
| spawn | `spawn LABEL (--agents SPEC \| --lanes-file FILE) [--allow-project-personas] [--mode MODE] [--worktrees] [--dry-run [--show-personas] \| --confirm PLAN]` | exit 64: bad spec/manifest/trust or missing confirmation; 9: stale plan; 3: session already exists (`healthy; reuse it` vs `cleanup`) |
| register | `register-agents --lead LEAD` | Agent Mail unreachable: stop, never invent `mail_name`s; run each round and after `recover` |
| brief | `brief AGENT --coordinator NAME --thread T [--events] [--assignment FILE]` | prints identity, pinned persona role (`## Your role: <role>` in both plain and `--events`), protocol, and host worker block |
| protocol | `protocol prepare\|compose\|handoff\|validate --request FILE\|- [--output DIR]` | pure retained artifact preparation/validation; no hidden dispatch, Mail, Git, or Beads mutation |
| compose-event | `compose-event --assignment FILE (--report PAYLOAD \| --event EVENT --payload PAYLOAD) --seq N --coordinator NAME` | pure Bash worker packet composer for all 7 events; exit 69 when offline validator unavailable |
| provenance | `provenance capture --assignment FILE --source-root DIR --phase start\|finish` | captures pre/post worker source state outside measured scope |
| worker-resources | `worker-resources ROOT PROFILE parent\|leaf ROLE [DOMAIN...]` | deterministic committed-tree resource inventory; `readiness_proven=false`, zero network/NTM side effects |
| reserve | `reserve AGENT PATH...`, `renew AGENT`, `release AGENT` | exclusive 900 s file leases; exit 7 on lease conflict |
| status | `status [SESSION]` | read-only; `.pane_view[]` includes live `pane_started_at`, `cli_running`, `pane_alive`, and warnings `cli_not_running`, `pane_gone`, `spawn_interrupted` |
| tail | `tail SESSION %N [LINES]` | exit 3: ownership/identity mismatch; read-only pane tail (default 80 lines) |
| watch | `watch ROUND_DIR --lead NAME [--only KIND[:LANE]] [--until KIND[:LANE]]` | exit 64: bad usage/row; 6: `WATCH-TIMEOUT`; 75: second watcher on same round |
| send | `send SESSION %N PROMPT_FILE` plus `--nonce HEX` (`--dry-run` previews) | exit 3: ownership/identity; 4: trust/approval/classified dialog open; 1: pane not idle; 64: bad nonce |
| context | `context SESSION %N compact\|clear` | sends CLI's `/compact` or `/clear` (`/new` on Codex) with `send` guards; exit 64 if unsupported |
| answer | `answer SESSION %N --choice option-K\|approve\|decline\|dismiss --dry-run` -> `--confirm PLAN` | exit 3: ownership or wrong folder; 4: refused class, "trust all"/"allow all", out-of-bounds option, or live permission screen overriding stale `trust_prompt`; 6: unknown outcome (pane held); 9: stale plan; 75: locked |
| approval inspect | `approval inspect SESSION %N` | sanitized JSON (`state: possible\|none\|unknown`, `request_verified: false`); never answers; exit 3 ownership, 1 stale/missing fresh metadata |
| wait | `wait SESSION %N [TIMEOUT]` | return is not task completion; always verify post-send `DONE` packet or sentinel report holding `nonce` |
| recover | `recover SESSION --pane=%N` | one bounded restart attempt; exit 3 on ownership/identity mismatch; preserves `.applying`/`.hold` safety |
| cleanup | `cleanup SESSION` | stops owned panes first, then releases leases; exit 3 when ownership cannot be proven |
| coordinator | `dispatch-round`, `watch-round`, `status-monitor`, `answer-dialogs`, `tree-capture`, `tree-verify`, `hashline-anchor` | unified multi-round coordinator commands (`effort=high` mandatory; canonical `<lane>%#` names; exit 3 on ownership, generation, or tree drift; exit 6 in `watch-round` on `coord_policy_missing`, `lanes_tampered`, `lanes_meta_tampered`, or invalid `policy.env` unless `--allow-unmanaged-round` is explicitly passed for manual rounds) |

Never work around exit 3.

## 5. Agent Mail & Event Protocol Rules (`scripts/agent_mail.sh` + MCP `agent-mail`)

1. **One watcher polls; lanes never poll.** `fetch_inbox_events` is non-blocking (no server push). Only `watch` / `watch-round` polls; workers send via MCP `send_message` and never read inboxes.
2. **Never call MCP `health_check`.** It walks the full archive and blocks server worker threads; use HTTP `/healthz` (`bash scripts/agent_mail.sh doctor --project DIR`) or `fetch_inbox_events(position_now=true)`.
3. **Server-assigned `AdjectiveNoun` `mail_name`s vs `<lane>%#` display names.** Omit `name` on registration so Agent Mail assigns `GreenCastle` etc. for wire `sender_name`/`to`, while logs, status tables, and event streams carry `<lane>%#` (`claude-opus%0`) + `effort=high` and JSON `"lane"` carries `<lane>`.
4. **Cursor ordering, `CURSOR-GAP`, and per-recipient state.** Poll `fetch_inbox_events(after=stored_cursor, limit=50)` and fetch bodies by `message_id` (`mark_read: false`), never relying on `fetch_inbox` pagination or `search_messages`. Watcher state lives under `${XDG_STATE_HOME:-~/.local/state}/art-swarm/am-state/<project_hash>/<recipient_mail_name>/<swarm>-r<round>/`.
5. **Idempotent retries, `seq`, direction-scoped `NACK`, & fresh-only replay.**
   - Non-`NACK` `event_id`: `<swarm>:r<round>:<lane>:<nonce>:<event>:<seq>`; `NACK` adds `<direction>` (`lane_to_lead` or `lead_to_lane`).
   - Resend an uncertain `send_message` at most once with identical bytes and `idempotency_key = event_id`; on `IDEMPOTENCY_KEY_CONFLICT` or second failure, stop and report `delivery unknown`.
   - Materialized `<ROUND_DIR>/<slug>.json` replays count only when `mtime >= dispatch_ts`; stale/invalid/lower-`seq` files are preserved as `.rejected-<seq>` and replaced.
6. **Sentinel `mail=none` lanes & pre-approved MCP tools.** Lanes with `report=PATH mail=none` in `lanes.txt` complete via nonce header + `END <nonce>` footer without `ACK-TIMEOUT`. Pre-approve the required `agent-mail` MCP tools (`ensure_project`, `register_agent`, `macro_start_session`, `fetch_inbox_events`, `fetch_inbox`, `search_messages`, `send_message`, `reply_message`, `acknowledge_message`, `mark_message_read`, `file_reservation_paths`, `renew_file_reservations`, `release_file_reservations`).

## 6. Assigned Worker Contract (Worker Mode)

When operating inside an assigned worker lane:
1. Obey the injected canonical assignment's task, attempt, source root, file scope, checks, and report schema; missing identity or contradictory source is `BLOCKED`.
2. Never mutate `.beads/`, poll Agent Mail, advance cursors, manage leases, run repo-wide test suites, or spawn extra NTM panes. Run only targeted checks (`bash -n`, `shellcheck`, `bats SUITE --filter` verified with `bats --count`, or owned single-file suites).
3. Include one bounded **depth-1 native economy leaf child** ([delegation](references/delegation.md)) for mechanical retrieval/scans and reconcile its result in the parent; children never call Agent Mail or spawn grandchildren.
4. Capture `FRONT_DOOR provenance capture --assignment FILE --source-root DIR --phase start` before edits and `--phase finish` after final checks (outside measured scope).
5. Save the injected canonical assignment locally, compose the final packet via `FRONT_DOOR compose-event --assignment FILE --report PAYLOAD --seq N --coordinator LEAD`, and send the returned exact `send_message` arguments once (if `send_message` is unavailable, print `AGENT_MAIL_UNAVAILABLE` plus the report JSON as the final output).

## 7. Dialog & Ownership Rules

- Select canonical `%N` targets from `FRONT_DOOR status`, re-reading status immediately before any mutation; never hand-edit `ownership.json`.
- Never send raw keys or call `ntm --robot-dialogs` / `ntm --robot-answer-dialog` directly. Inspect cues with `FRONT_DOOR approval inspect SESSION %N` and `FRONT_DOOR tail SESSION %N`. Route non-interactive overlay dismissals (`--choice dismiss`), user-authorized folder-trust prompts (`--choice option-K`), and explicitly user-approved single-step prompts (`--choice approve` or `option-K`) exclusively through `FRONT_DOOR answer` (`--dry-run` -> `--confirm PLAN`); one approval never covers the next dialog, and `"trust all"` / `"allow all"` / `"always allow"` options are always refused.

## Harmless invocation

Example: `ntm-swarm preview a 4-lane high-effort review swarm (opus, fable, sol, astra) with dual monitors; do not spawn or send`.

Treat `inspect` and `preview` as read-only skill modes: resolve `FRONT_DOOR`, report skill marker `artagon-ntm-swarm/ntm-swarm/v1` and linked guide markers, outline the `--agents` spec, economy leaf mapping, and monitor commands, and perform zero session, Mail, network, or model mutations (`mutations=none`).

## Output contract

Return the active role (`lead`, `ops`, `mail`, or `worker`), resolved `FRONT_DOOR`, session and `mail_name` bindings, per-pane status/identity (`pane_id`, canonical `<lane>%#`, `effort`, `mail_name`, `pane_state`, `ACK`, `DONE`, nonce/seq), monitor or receipt paths, provenance/tree-integrity verification, convergence counts where applicable, and skill marker `artagon-ntm-swarm/ntm-swarm/v1` (`mutations=none` on previews and read-only rounds).
