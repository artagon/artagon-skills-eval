# Agent Mail MCP polling, identity, outbox, and fallback helper reference

Guide marker: `artagon-ntm/agent-mail-ref/v1`.

This reference defines the Agent Mail operational contract for `plugins/artagon-ntm` (`skills/agent-mail/SKILL.md`), `scripts/ntm-swarm.sh`, and `art-swarm` NTM runs. Pair it with the [REPORT and event protocol guide](event-protocol.md) (`artagon-ntm/event-protocol/v1`).

## 1. Hard constraints

1. **Store resets drop mail names**: after an Agent Mail store reset, every recorded mail name is gone; re-register (`register-agents --lead LEAD`) before sending or polling.
2. **Allow seconds per send**: a send can take several seconds; the helper waits up to `AGENT_MAIL_HELPER_TIMEOUT` (30 s) and the watcher polls every 20 s. Measure with `agent_mail.sh doctor --perf` instead of assuming a figure.
3. **Never call the MCP `health_check` tool**: The MCP `health_check` tool walks the entire archive and holds one of the server's few worker threads even after the client times out. Health and readiness checks (`agent_mail.sh doctor`, `scripts/ntm-swarm.sh`, `art-swarm doctor`, and orchestrator preflight) must **never** invoke `health_check`; use the lightweight HTTP `/healthz` endpoint (`bash HELPER doctor --project PROJECT`, where HELPER is the packaged `scripts/agent_mail.sh`) or `ensure_project` / `fetch_inbox_events(position_now=true)` instead.
4. **No secret leakage on argv or public output**: Never pass `AGENT_MAIL_SENDER_TOKEN` or bearer tokens on command-line arguments (`ps`-visible). Store any per-agent `sender_token` in a mode-`0600` private credentials file and pass it only via environment variable or stdin/header file.

## 2. MCP registration and non-interactive allow rules

`scripts/sync-mcp.sh` configures the `agent-mail` stdio wrapper (`scripts/mcp.sh -m agent-mail exec`) for every swarm lane CLI (Claude Code, Codex, Antigravity, GitHub Copilot CLI):

| CLI | Config path managed by `scripts/sync-mcp.sh` | Additional native management |
| --- | --- | --- |
| Claude Code (`cc`) | `~/.claude.json` (and project `.mcp.json`) | `claude mcp list` |
| OpenAI Codex (`cod`) | `~/.codex/config.toml` (`[mcp_servers.agent-mail]`) | `codex mcp list` |
| Google Antigravity (`agy` / `agyx`) | `~/.gemini/config/mcp_config.json` | `agy mcp list`, `agy mcp add`, `agy mcp enable` |
| GitHub Copilot CLI (`cop`) | `~/.copilot/mcp-config.json` (`mcpServers.agent-mail`) | `copilot --help` |

### Required Agent Mail MCP tools for allow rules (`UV-2`)

In `default`, `plan`, and `edits` modes, CLIs can prompt before calling an Agent Mail MCP tool unless allow rules are installed (`auto` and `yolo` do not prompt). Configure all required Agent Mail tools below for non-interactive operation:

1. `ensure_project`
2. `register_agent`
3. `macro_start_session`
4. `fetch_inbox_events`
5. `fetch_inbox`
6. `search_messages`
7. `send_message`
8. `reply_message`
9. `acknowledge_message`
10. `mark_message_read`
11. `file_reservation_paths`
12. `renew_file_reservations`
13. `release_file_reservations`

- **Claude Code** (`permissions.allow` in `.claude/settings.local.json` or `~/.claude/settings.json`):
  `mcp__agent-mail__ensure_project`, `mcp__agent-mail__register_agent`, `mcp__agent-mail__macro_start_session`, `mcp__agent-mail__fetch_inbox_events`, `mcp__agent-mail__fetch_inbox`, `mcp__agent-mail__search_messages`, `mcp__agent-mail__send_message`, `mcp__agent-mail__reply_message`, `mcp__agent-mail__acknowledge_message`, `mcp__agent-mail__mark_message_read`, `mcp__agent-mail__file_reservation_paths`, `mcp__agent-mail__renew_file_reservations`, `mcp__agent-mail__release_file_reservations`.
- **OpenAI Codex** (`~/.codex/config.toml` or `.codex/config.toml`):
  `[mcp_servers.agent-mail.tools.<tool>] approval_mode = "approve"` for each required tool listed above.
- **Agy**: Non-interactive allow-rule keys in `default`, `plan`, and `edits` modes remain unverified (`UV-2`) until live-tested; use `auto` mode or approve the initial tool prompt with "always allow" in the pane.
- Check configured allow rules with:
  ```bash
  bash plugins/artagon-ntm-swarm/scripts/agent_mail.sh doctor --project "$PWD" --check-allow-rules claude codex agy
  ```

## 3. Server-assigned identity and registration

Agent Mail requires valid adjective+noun agent names (`GreenCastle`, `BlueLake`, `StormyOriole`) and rejects synthetic role strings (`claude-opus`, `lead`).

1. When calling `register_agent`, `macro_start_session`, `scripts/ntm-swarm.sh register-agents`, or `agent_mail.sh register`, **omit `name`** (or pass an existing validated adjective+noun name) so the server assigns `mail_name`.
2. Record `lead.mail_name` and each `worker.mail_name` in the session/run ownership record (`ownership.json` or `record.json`).
3. `scripts/ntm-swarm.sh brief` and round prompts inject the mapping (`lane -> mail_name`, `lead -> mail_name`). Logical lane IDs (`claude-opus`, `codex-terra`, `agy-argon`) appear in the JSON packet's `"lane"` field and subject prefix `[<swarm> r<round> <lane>]`, while Agent Mail `sender_name` and `to` always use the recorded adjective+noun `mail_name`s.

## 4. Who polls: the round watcher (lean profile), with MCP polling as a fallback

**Lean profile (default):** one watcher process polls for the whole round (`ntm-swarm.sh watch`, which runs `agent_mail.sh watch`), and the lead reads its lines with its CLI's own tool (Claude Monitor, a Codex background command, an Agy background task; see the [event receipt guide](event-receipt.md)). Lanes send packets and never poll. Items 1 and 2 below describe the full profile and the fallback when no watcher process can run.

`fetch_inbox_events` is a non-blocking poll RPC that returns immediately; Agent Mail provides **no server push and no long-poll**, and a background shell subprocess cannot invoke the host agent's in-session MCP tools.

1. **Orchestrator agent MCP polling (primary when the orchestrator has a scheduler/timer wakeup or active turn loop)**:
   - Poll `fetch_inbox_events(project_key, agent_name=<LEAD_MAIL_NAME>, after=<stored_cursor>, limit=50)` at a stated interval (**default every 20 s**, configurable 15–30 s) via the host CLI's scheduler/timer wakeup (e.g. `/schedule`) and between orchestrator work steps.
   - On each poll tick:
     1. Poll `fetch_inbox_events` and resolve each new delivery event's body **by `message_id`**.
     2. Validate `<ROUND_DIR>/<slug>.json` (and in Pattern B `plan` mode, atomically materialize validated `fields.report_json`).
     3. Run the NTM active-bottom-modal dialog check (`ntm --robot-dialogs` + `ntm --robot-tail --fresh`) for pending lanes, because a TUI-modal-blocked pane cannot send mail.
   - While polling MCP directly, the orchestrator makes **zero `am` CLI calls** and does not start a duplicate `agent_mail.sh watch` loop.
2. **Worker lane MCP polling (full profile only; lean lanes never poll)**:
   - Full-profile worker lanes poll `fetch_inbox_events` between work steps using MCP tools directly and send `ACK`, `STATUS`, `BLOCKED`, `CONTRACT`, `ISSUE`, `DONE`, and `NACK` packets via MCP `send_message`.
3. **Shell `Monitor` or `MCP_UNAVAILABLE` fallback**:
   - When monitoring from a background shell `Monitor` subprocess, an orchestrator CLI without a non-blocking timer wakeup, or a session where MCP is `MCP_UNAVAILABLE`, run the packaged helper:
     ```bash
     bash plugins/artagon-ntm-swarm/scripts/agent_mail.sh watch <ROUND_DIR> \
       --project "$PWD" --agent <LEAD_MAIL_NAME> --round <N> --session <SESSION> --interval 20
     ```

## 5. Inbox reading: cursor ordering, body lookup by `message_id`, per-recipient deduplication, and `CURSOR-GAP` recovery

### Per-recipient state paths (`(project_hash, recipient_mail_name, swarm, round)`)

- Every consumer with writable state keys its cursor and processed-events log by **`(project_hash, recipient_mail_name, swarm, round)`**, where `project_hash` is the 16-hex SHA-256 prefix of the canonical `project_key` path:
  - `${XDG_STATE_HOME:-~/.local/state}/art-swarm/am-state/<project_hash>/<recipient_mail_name>/<swarm>-r<round>/cursor`
  - `${XDG_STATE_HOME:-~/.local/state}/art-swarm/am-state/<project_hash>/<recipient_mail_name>/<swarm>-r<round>/processed-events`
- Files are updated atomically (temp file + rename inside mode-`0700` directories).
- **Read-only `plan`-mode workers**: Because a `plan`-mode worker's sandbox forbids all filesystem writes (including `XDG_STATE_HOME`), a `plan`-mode worker polling MCP between steps keeps its `stored_cursor` and `processed_event_ids` set **in-memory** for the round.
- **Multi-recipient delivery (`CONTRACT`, `ISSUE`; full profile only, since lean workers send both to the lead, which relays them by pane prompt)**: Because `owner_mail_name` and `lead_mail_name` maintain separate `<recipient_mail_name>` `processed-events` logs, a packet addressed to `to: [owner_mail_name, lead_mail_name]` sharing one `event_id` is processed once by the owner and once by the lead, while replays to either recipient are suppressed.

### Normal poll cycle (cursor ordering + body lookup by `message_id`)

1. Call `fetch_inbox_events(project_key, agent_name, after=stored_cursor, limit=50)` (repeating with `next_cursor` while `has_more == true`) to obtain ordered delivery events (`{ cursor, message_id, thread_id, sender, created_ts }`).
2. For each delivery event's `message_id`, fetch its full body **by `message_id`**:
   - **Never** depend on `fetch_inbox` pagination (which `fetch_inbox` does not offer).
   - **Never** depend on a `search_messages` query string format (so both `ntm-swarm-event/v1` lifecycle packets and general messages are retrieved identically by `message_id`).
   - Lookup order by `message_id`:
     1. MCP `read_resource` (`resource://message/<message_id>?project=<project_key>`) or `am mail view <message_id> --json`, or
     2. Match `id == event.message_id` from a bounded `fetch_inbox(project_key, agent_name, mark_read=false, include_bodies=true, since_ts=..., limit=100)` peek.
   - **Fallback when a body is no longer retrievable (`CURSOR-GAP`)**: If any `event.message_id` in the delivery batch cannot be resolved to its body by `message_id`, the reader **never silently skips**: it records and emits a durable gap event:
     ```text
     CURSOR-GAP reason=body_unavailable message_id=<id> cursor=<c>
     ```
     and halts automatic round acceptance for the affected lane until the orchestrator re-verifies the lane's thread and on-disk report.
3. Deduplicate each resolved message by its `event_id` (or `message_op_id` for general messages) against the recipient's `(project_hash, recipient_mail_name, swarm, round)` `processed-events` log, process unseen events in cursor order, and persist `stored_cursor = next_cursor` **only after** every event in the batch is durably processed (or recorded as a `CURSOR-GAP`).

### Recovery on `CURSOR_EXPIRED`, `CURSOR_AHEAD`, or missing cursor

1. **Capture the recovery high-water mark first**: Call `hw = fetch_inbox_events(project_key, agent_name, position_now=true)` (`position_now=true` returns no events, only the durable cursor bounds; omit `after`, because the server rejects `position_now` combined with `after`. The `am` 0.3.29 CLI cannot make this call: `am inbox-events --position-now`, like `am inbox-events` without `--after`, sends `"after": null`, which the server rejects. The fallback `scripts/agent_mail.sh` therefore always passes `--after` and reads the bounds from one page at `--after 0 --limit 1`) and record `high_water_cursor = hw.tail_cursor` (or `hw.next_cursor`) and `oldest_available = hw.oldest_available_cursor`.
2. **Replay retained delivery events through `high_water_cursor`**:
   - If `stored_cursor` is present and `stored_cursor + 1 >= oldest_available` and `stored_cursor <= high_water_cursor` (or on `--from-start` when `oldest_available <= 1`), page `fetch_inbox_events(project_key, agent_name, after=..., limit=100)` forward through `high_water_cursor` and fetch each event's body by `message_id`.
   - If every event's body up through `high_water_cursor` is retrieved by `message_id`, process unseen events in cursor order, append their `event_id` / `message_op_id` to `processed-events`, set `stored_cursor = high_water_cursor`, and emit `CURSOR-RECOVERED reconciled=<n>`.
   - If `stored_cursor + 1 < oldest_available`, `stored_cursor > high_water_cursor`, or any event body in the recovery range is no longer retrievable by `message_id`, emit a durable `CURSOR-GAP prev_cursor=<stored_cursor> oldest_available=<oldest_available> high_water=<high_water_cursor>` event (never silently skipping) before advancing `stored_cursor = high_water_cursor`.

## 6. Outbox recording, crash reconciliation, `event_id`, `seq`, and `message_op_id`

Lean-profile workers keep no outbox: a retry resends the identical request once with `idempotency_key` = `event_id`, then the worker reports `delivery unknown` in its pane. The outbox below is kept by `agent_mail.sh` callers: the lead (whose `lead_to_lane` `NACK` records the watcher reads) and fallback senders.

1. **Deterministic lifecycle `event_id` and incrementing `seq`**:
   - For `ACK`, `STATUS`, `BLOCKED`, `CONTRACT`, `ISSUE`, and `DONE`:
     `"event_id": "<swarm>:r<round>:<lane>:<nonce>:<event>:<seq>"`
   - For `NACK` (which is bidirectional on thread `<swarm>-r<round>-<lane>`): **`event_id` includes the sender direction (`lane_to_lead` or `lead_to_lane`)** so both directions never collide:
     `"event_id": "<swarm>:r<round>:<lane>:<nonce>:NACK:<direction>:<seq>"`
   - **`seq` (`integer >= 1`) counts per event type (per direction for `NACK`) in the lane's round, once per new or corrected packet; a retry resends the identical request and keeps its `seq`.** A corrected `DONE` after a `lead_to_lane` `NACK` is a new event with a new `seq` (`2`, `3`) and `event_id`, and every reader keeps the **highest-`seq` `DONE`**.
2. **Canonical wire `message_op_id` for general messages**:
   - `agent_mail.sh send`, `scripts/ntm-swarm.sh mail`, and `art-swarm message send` derive:
     `message_op_id = "<project_hash>:<sender_mail_name>:<op_id_sha256>"`
   - Passed as `idempotency_key` on MCP/HTTP and appended as `<!-- ntm-mail-op-id: <message_op_id> -->` in the message body on all transports.
3. **What the caller records in the outbox before each send**:
   - Before invoking MCP `send_message`, HTTP JSON-RPC, or `am mail send`, the caller constructs the complete request record:
     ```json
     {
       "id": "<event_id_or_message_op_id>",
       "project_key": "/abs/path/to/project",
       "sender_name": "GreenCastle",
       "to": ["BlueLake"],
       "subject": "[art-swarm-goal r15 agy-argon] DONE: round 15 complete",
       "thread_id": "art-swarm-goal-r15-agy-argon",
       "importance": "normal",
       "ack_required": false,
       "seq": 1,
       "ts": "2026-10-28T21:00:00Z",
       "body_md": "{...}"
     }
     ```
   - **Callers with writable state (`agent_mail.sh`, `scripts/ntm-swarm.sh`, `art-swarm`, the orchestrator, and full-profile workers; lean-profile workers keep no outbox in any mode)**: Persist that JSON record atomically to `${XDG_STATE_HOME:-~/.local/state}/art-swarm/am-state/<project_hash>/<sender_mail_name>/<swarm>-r<round>/outbox/<id_sha256>.json` (and in `art-swarm`, `ops/<request_key_sha256>.json` under the run lock) **before** sending, and update it to `delivered` with the returned `message_id` after the send succeeds.
   - **Lean-profile workers (every mode) and full-profile `plan`-mode workers**: Hold the composed request record (`event_id`, `seq`, `ts`, `body_md`, `fields.report_json`) **in-memory** (writing zero files to disk).
4. **How a crash or timeout between record and send is reconciled**:
   - If a caller crashes, times out, or receives an uncertain transport outcome after recording/composing a request and before recording a delivery receipt, reconciliation on retry/recovery is: **resend the exact recorded request (`to`, `subject`, `thread_id`, `importance`, `ack_required`, `body_md` with its original `ts`) using the same `event_id` (or `message_op_id`), and the reader de-duplicates**.
   - On MCP/HTTP, passing the same `idempotency_key` with the identical recorded arguments replays the original receipt if the pre-crash send had already committed, or commits it once if it had not; on both MCP and `am` fallback, every reader de-duplicates by `event_id` / `message_op_id` against its `(project_hash, recipient_mail_name, swarm, round)` `processed-events` log.
   - If a `plan`-mode worker process itself crashes and restarts within the same round/nonce, it inspects its thread (`fetch_inbox_events` or `summarize_thread` / inbox peek) before sending so it resumes above any already-delivered `seq`.

## 7. Packaged fallback helper and watcher CLI (`plugins/artagon-ntm-swarm/scripts/agent_mail.sh`)

Bundled into `plugins/artagon-ntm-swarm/skills/ntm-swarm/scripts/agent_mail.sh` (mode `0755`):

```bash
# 1. Register or update an agent identity (omits --name unless valid AdjectiveNoun)
bash plugins/artagon-ntm-swarm/scripts/agent_mail.sh register \
  --project "$PWD" --program claude-code --model claude-opus-5-5 [--name BlueLake] [--task "orchestrator"]

# 2. Validate, record in outbox, and send (or --compose-only preview) an ntm-swarm-event/v1 packet
bash plugins/artagon-ntm-swarm/scripts/agent_mail.sh event DONE \
  --project "$PWD" --agent GreenCastle --swarm art-swarm-goal --round 15 \
  --lane agy-argon --nonce d40d73a34bfb949ed4fd3dbc8f0012c0 --to BlueLake \
  --report scratch/art-swarm-goal/r15/argon.json [--seq 1] [--compose-only]

# 3. Send an idempotent general message with canonical wire message_op_id
bash plugins/artagon-ntm-swarm/scripts/agent_mail.sh send \
  --project "$PWD" --agent BlueLake --to GreenCastle \
  --subject "[art-swarm-goal r15] contract note" --body-file note.md --op-id note-1

# 4. Read inbox non-destructively (mark_read: false, deduplicated by event_id / message_op_id)
bash plugins/artagon-ntm-swarm/scripts/agent_mail.sh inbox \
  --project "$PWD" --agent BlueLake --unread --bodies --limit 50

# 5. Acknowledge a message by message_id
bash plugins/artagon-ntm-swarm/scripts/agent_mail.sh ack \
  --project "$PWD" --agent BlueLake 1042

# 6. Shell Monitor / am fallback round watcher over 4-column lanes.txt
bash plugins/artagon-ntm-swarm/scripts/agent_mail.sh watch scratch/art-swarm-goal/r15 \
  --project "$PWD" --agent BlueLake --round 15 --session artagon-scripts--swarm \
  --interval 20 --timeout 2700

# 7. Check am CLI (>= 0.3.29), lightweight /healthz (never health_check), project, and MCP allow rules
bash plugins/artagon-ntm-swarm/scripts/agent_mail.sh doctor \
  --project "$PWD" --check-allow-rules claude codex agy
```

### Exit codes for `agent_mail.sh`

| Exit code | Meaning |
| --- | --- |
| `0` | Success (`WATCH-END` when watching a round) |
| `6` | `WATCH-TIMEOUT` (`--timeout` expired before `END` and all listed lanes emitted a terminal `REPORT`) |
| `64` | Usage error (missing required flag such as `--round`, `--op-id`, or missing `--session` without `--no-panes`) |
| `65` | Validation failure (invalid event payload, schema mismatch, nonce/round/lane mismatch, or non-terminal `DONE` report) |
| `69` | Dependency or service unavailable (`am` missing/too old, `/healthz` unhealthy, or missing allow rules) |
| `75` | Helper watchdog timeout (`AGENT_MAIL_HELPER_TIMEOUT`, default 30 s), or `watch` found another live watcher holding the round lock |
