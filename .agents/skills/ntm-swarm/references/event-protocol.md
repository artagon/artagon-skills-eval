# NTM swarm REPORT protocol and `ntm-swarm-event/v1` lifecycle event reference

Guide marker: `artagon-ntm/event-protocol/v1`.

This reference encodes the round-based REPORT protocol and the `ntm-swarm-event/v1` Agent Mail lifecycle event contract for `plugins/artagon-ntm-swarm` (`skills/ntm-swarm/SKILL.md`). Pair it with the [Agent Mail guide](agent-mail.md) (`artagon-ntm/agent-mail-ref/v1`).

## 0. Lean profile (default)

The lean profile keeps the `ntm-swarm-event/v1` wire format and cuts what a
worker must produce to **one artifact: its `DONE` packet**.

| Item | Lean profile | Older full profile |
| --- | --- | --- |
| Report | Inline in `DONE` as `fields.report_json` (Pattern B) in every permission mode; the watcher validates and writes `<ROUND_DIR>/<slug>.json` | Worker writes and validates the file (Pattern A) |
| Terminal line | None; `DONE` carries the nonce and outcome | `ART-SWARM-DONE nonce=... status=...` |
| `ACK` | Optional; any valid packet from the lane counts as its ACK | Required within 90 s |
| `STATUS` | Only before a step longer than 10 minutes | At milestones, at most once a minute |
| Outbox, cursor, processed-events files | None in workers; resend the same request once with the same `event_id` (the server's `idempotency_key`) on an uncertain send, then report delivery unknown | Durable files under `~/.local/state/art-swarm/am-state/` |
| Lead baseline | Base commit SHA in the round task; diffs from `git diff <base>` | `base<N>/` snapshots and diff files |

`BLOCKED`, `CONTRACT`, `ISSUE`, and `NACK` keep their full rules. The watcher
accepts both profiles.

Lane-side rules that the first live lean round showed are needed:

- **Name the mail tool.** `brief --events` lists the exact `send_message` tool
  for each CLI (Codex code mode hides MCP tools behind a tool search). A lane
  that cannot find it prints its report JSON after a first line
  `AGENT_MAIL_UNAVAILABLE`; the lead copies it from the pane or the CLI
  transcript, validates it, and writes `<slug>.json` itself.
- **Mail is not an edit.** A plan-mode or read-only lane sends its packets
  directly. Claude in plan mode otherwise ends its turn with a plan-approval
  prompt (the watcher reports it as `DIALOG ... class=modal_cue`); the lead
  never approves it to unblock mail, and reads the report from the plan file
  under `~/.claude/plans/` instead.
- **State the limits.** The worker brief gives the schema's field limits
  (`requirement` 300, `problem`, `failure_scenario`, and `fix` 800 each), and
  the watcher's `REPORT-INVALID ... path=... kind=...` line names the first
  violation for the correction.
- **Partial is not DONE.** A lane out of time sends `STATUS state=idle,
  step=partial`; the lead extends the lane or ends it.

### 0.1 Round handoff, context compaction, and lane reuse

The lead's context fills with watcher lines, report bodies, and diagnostics,
round after round, and a reused lane keeps the previous round's nonces and
findings. The protocol keeps state on disk so either context can shrink
without losing anything:

1. **State lives in files, not in contexts.** The validated reports
   (`r<N>/<slug>.json`) and the round ledger `<swarm>/LEDGER.json` (written by
   the lead with `jq` at round close: verdicts, finding IDs, severities,
   dispositions, base commit) are the record. Nothing a lane must remember
   survives only in its conversation.
2. **Compact only at a boundary.** The lead compacts after `WATCH-END` and the
   ledger write, never while a watcher runs or a correction is pending. A lane
   is compacted or cleared with `ntm-swarm.sh context SESSION %N compact|clear`
   only while idle between rounds.
3. **Reuse lanes; choose per lane.** keep (same work continues), compact (long
   useful history), clear (new role or task; re-brief), or restart (no known
   command or a wedged pane; a model or mode change needs a new swarm). See the operations guide, "Close a
   round, reuse the lanes".
4. **Hand off in the task.** Round N+1's task starts with a handoff block: the
   ledger path, the findings this lane owns and their IDs, the base commit, the
   paths changed since round N, and the unrun gates. A cleared or compacted
   lane needs nothing else; workers write no handoff file.
5. **New round, new nonce.** A reused lane gets a fresh nonce and round number;
   the watcher refuses any late packet from the earlier round as
   `EVENT-INVALID ... assignment_mismatch`. Naming, worktrees, and cleanup are in the
[operations guide](operations.md); how each CLI receives events is in the
[event receipt guide](event-receipt.md). Rationale and sources:
`docs/ntm-swarm-protocol-research.md` in artagon-scripts.

## 1. Roles

- **Orchestrator (`Lead`)**: One session that owns the plan, writes every round task file and per-lane prompt, assigns single-writer file ownership, polls `fetch_inbox_events` (or runs the shell `Monitor` fallback watcher), answers or relays approval dialogs, runs the full test suites and validation gates, and commits. The orchestrator never edits a file owned by a worker lane during an active round.
- **Lanes**: One CLI pane per lane (for example `claude-opus`, `claude-fable`, `codex-sol`, `codex-terra`, `codex-astra`, `agy-argon`), spawned via `scripts/ntm-swarm.sh spawn` (`agyx` included) or `art-swarm swarm spawn`, each bound to a canonical tmux pane `%N`, a logical lane ID, and a server-assigned adjective+noun Agent Mail `mail_name`.

## 2. Round model and directory layout

Rounds progress through:

`design -> adversarial review of the designs -> implement -> adversarial review -> fixes -> confirmation review`

repeating `review -> fixes` until zero `critical` or `high` findings remain.

Each round lives in `<scratch>/<swarm>/r<N>/`:

- `<ROUND_DIR>/PLAN.md`, `DECISION.md`, `FIXES.md`, `REVIEW.md`, or `TASK.md`: shared round task file, cross-lane contracts, and single-owner file table.
- `<ROUND_DIR>/lanes.txt`: 4-column lane manifest ending with barrier line `END`.
- `<ROUND_DIR>/<slug>.json`: per-lane report or review JSON file (`opus.json`, `fable.json`, `sol.json`, `terra.json`, `astra.json`, `argon.json`), plus any archived rejected attempts `<ROUND_DIR>/<slug>.json.rejected-<seq>`.
- `<ROUND_DIR>/<slug>-tmp/`: optional per-lane scratch directory.
- Full profile only: `<scratch>/<swarm>/base<N>/`, `r<N>-code.diff`, and `r<N>-docs.diff`, pre-round baseline snapshots and diffs. The lean profile names the base commit in the handoff block and reviewers run `git diff` themselves.

## 3. Shared files and packaged prompt templates

Packaged under `assets/prompts/`:

1. **`BRIEF.md` (`assets/prompts/BRIEF.md.tmpl`)**: Binding rules shared by every lane in every round (literal file scope, no git mutations, fakes-only tests, approval behavior, plain JSON without Markdown escapes `\_` or `\*`, no Python shells or `python -c` one-liners, and time-box handling).
2. **Round task file (`TASK.md` / `FIXES.md` / `REVIEW.md`)**: Decisions, cross-lane function/schema contracts, and a strict file-ownership table (one owner per file per round; any lane may read any file and must record cross-owner needs under `contract_requests`).
3. **Per-lane prompt (`assets/prompts/{round-review,round-rca,round-impl}.md.tmpl` and `assets/prompts/event-protocol-brief.md`)**: Role and round number, files to read in order, owned files, exact task, focused test command, report path, schema (`art-swarm-impl-report/v1` or `art-swarm-impl-review/v1`), canonical `lane` ID, `round` integer, 32-hex `nonce`, Agent Mail `mail_name`s and thread `<swarm>-r<round>-<lane>` (lean profile: no terminal line; the `DONE` packet is the end of the lane's work).

## 4. Nonce, 4-column `lanes.txt`, report schemas, and `ART-SWARM-DONE`

### Nonce and 4-column `lanes.txt`

- **Nonce**: 32 lowercase hex characters (`openssl rand -hex 16`), unique per lane per round. Render it into the lane prompt and dispatch with `send SESSION %N FILE --nonce <nonce>`, so the pane prefix, `lanes.txt`, and every packet share one value. A correction prompt in the same round passes the same nonce; the next round gets a new one.
- **Four-column `lanes.txt` format**:
  ```text
  # round=15 schema=report session=artagon-scripts--swarm
  opus:claude-opus   %1 87c424b2168a8d9f451b324b409b3cb4 1793229000
  fable:claude-fable %2 837bbcf7b2fed27df226ea7d3ce13874 1793229002
  sol:codex-sol      %3 c41a8e2f7b9d3065e1a4f8c2b7d09e35 1793229004
  terra:codex-terra  %4 01f500cc8ced4266c1120d849ebad553 1793229005
  astra:codex-astra  %5 8d3b6f1e0a9c47d2b5e8f3a1c6d40b97 1793229007
  argon:agy-argon    %6 d40d73a34bfb949ed4fd3dbc8f0012c0 1793229009
  END
  ```
  - **Field 1 (`<name>`)**: `<slug>:<canonical_lane>` (e.g. `argon:agy-argon` -> file `<ROUND_DIR>/argon.json`, JSON `"lane": "agy-argon"`), or a single token `<token>` mapped via the standard slug table (`opus -> claude-opus`, `fable -> claude-fable`, `sol -> codex-sol`, `terra -> codex-terra`, `astra -> codex-astra`, `argon -> agy-argon`) or canonical suffix.
  - **Field 2 (`<pane>`)**: Canonical tmux pane ID `%N`.
  - **Field 3 (`<nonce>`)**: 32-hex nonce for that lane and round.
  - **Field 4 (`<dispatch_ts>`)**: Integer epoch seconds recorded when the round prompt was dispatched to that lane.
  - **Field 5 (`<session>`, optional)**: The lane's NTM session, for a round whose lanes span sessions. A row's session overrides `# session=S`; both watchers take the header value for a row without one.
  - **Field 6 (`<mail_name>`, optional)**: The lane's Agent Mail name. `scripts/ntm-swarm.sh watch` uses it to find the plain `DONE <bead> <mail_name>` subject and the report `<prefix>-<mail_name>.md`.
  - **Row options (optional, after the positional fields)**: `KEY=VALUE` words; any other key exits 64.
    - `report=PATH`: the lane's report file, relative to `ROUND_DIR` or absolute, never with `..`. A `.json` path replaces `<slug>.json` for every JSON check. A `.md` or `.txt` path is a **sentinel report**: its first non-blank line holds the lane's nonce and it is complete when its last non-blank line is `END <nonce>`; a `verdict: X` line (any case, Markdown emphasis allowed) is reported. The watcher reads it and never writes it, and a `DONE` packet's `report_json` never replaces it.
    - `done=pane`: the sentinel report also needs the lane's own pane line `DONE <nonce>` (see below).
    - `mail=none`: the lane sends no Agent Mail. It gets no `ACK-TIMEOUT`, and it completes on its report (with `report=`) or, without `report=`, on its own pane line `DONE <nonce>`. Only a line that says exactly that, in the prompt area while the pane is not working, counts, so a prompt that tells the lane to reply `DONE <nonce>` never completes it.
    - Example: `sol:codex-sol %31 <nonce> 1793229004 demo--r8 report=review/sol.md mail=none`.
  - **Legacy 3-column compatibility**: If a row has only 3 fields (`<name> <pane> <nonce>`), `agent_mail.sh watch` prints `WATCH-WARN <lane> reason=legacy_three_field_lanes_no_dispatch_ts` once and skips **only** the `mtime >= dispatch_ts` freshness check for that row, while still enforcing all schema, `lane`, `round`, `nonce`, terminal status, and `END` barrier checks.
  - **`END` barrier**: `WATCH-END` is never emitted until the literal line `END` is present in `lanes.txt`.

### Report schemas (`assets/schemas/`)

1. **Implementation report (`assets/schemas/art-swarm-impl-report.schema.json`, `"schema": "art-swarm-impl-report/v1"`)**:
   - Required fields: `schema`, `lane`, `round`, `nonce`, `status` (`"ok" | "partial" | "failed"`), `files`, `tests` (`{command, passed, failed, skipped}`), `public_api_changes`, `contract_requests`, `open_issues`, `notes`.
2. **Review report (`assets/schemas/art-swarm-impl-review.schema.json`, `"schema": "art-swarm-impl-review/v1"`)**:
   - Required fields: `schema`, `lane`, `round`, `nonce`, `verdict` (`"APPROVE" | "APPROVE_WITH_NITS" | "NEEDS_FIX"`), `scope`, `findings` (`[{id, severity, file, line, requirement, problem, failure_scenario, fix}]`), `notes`.
3. Validate on disk with:
   ```bash
   rtk proxy uvx --offline check-jsonschema --schemafile <schema> <report>
   ```
4. **Terminal done line (full profile only)**: the lean profile drops it, because
   `DONE` already carries the nonce and outcome. A full-profile lane prints:
   ```text
   ART-SWARM-DONE nonce=<32_hex_nonce> status=ok|failed
   ```

## 5. Review confinement (Pattern A) and `plan`-mode report materialization with fresh-only replay and `.rejected-<seq>` replacement (Pattern B)

### Pattern A: `edits` mode + full working-tree manifest (tracked and untracked files)

- Lanes launch in `edits` mode so they can write `<ROUND_DIR>/<slug>.json` directly.
- Because `BRIEF.md` rules and Agent Mail `file_reservation_paths` are advisory and `git diff` alone misses untracked files, the orchestrator records a pre-round manifest of **both tracked and non-ignored untracked files** (`git status --porcelain=v1 -uall` + SHA-256 digests of all tracked and untracked files outside `<ROUND_DIR>/`, or a `base<N>/` snapshot) before dispatch, and verifies after `WATCH-END` that zero tracked or untracked files outside `<ROUND_DIR>/<slug>.json` were created, modified, or deleted.

### Pattern B: `plan` mode + in-memory `fields.report_json`, fresh-only replay, and `.rejected-<seq>` replacement

- Lanes launch in `plan` mode (`claude --permission-mode plan`, `codex --sandbox read-only --ask-for-approval on-request`, `agy --mode plan`), where the CLI/sandbox blocks all filesystem writes.
- A `plan`-mode worker writes **zero files** on disk (`stored_cursor`, `processed_event_ids`, and composed outbox packet stay in-memory). It constructs its report JSON object in memory and sends `DONE` (`seq: 1` initially; `seq: 2`, `3`, ... after a `lead_to_lane` `NACK`) via MCP `send_message` with `fields.report: "<ROUND_DIR>/<slug>.json"` and `fields.report_json: <report_object>` (`<= 256 KiB`).
- When the orchestrator or `agent_mail.sh watch` receives `DONE` carrying `fields.report_json`:
  1. If `DONE.seq < max_done_seq[lane]`, ignore the packet as a delayed stale revision (`DONE-STALE-SEQ`).
  2. Validate `fields.report_json` (`<= 256 KiB`, strict JSON, schema conformance, matching canonical `lane`, `round`, `nonce`, and terminal `status` in `ok|failed` or `verdict`). If invalid, record `max_done_seq[lane] = DONE.seq` and send `lead_to_lane` `NACK` (`reason: "report_invalid"`, `detail` naming the watcher's `path` and `kind`, `rejected_done_seq: DONE.seq`, `next_done_seq: DONE.seq + 1`) with `scripts/agent_mail.sh event NACK --agent <lead> ...`, so the record lands in the lead's outbox where the running watcher reopens the lane, then wake the lane with a short pane prompt (`send ... --nonce <lane nonce>`).
  3. Once `fields.report_json` is validated:
     - **Missing file**: If `<ROUND_DIR>/<slug>.json` does not exist on disk, atomically materialize it (`umask 077`, temp file + rename in `<ROUND_DIR>/`).
     - **Fresh-only replay**: An existing byte-identical `<ROUND_DIR>/<slug>.json` on disk counts as an idempotent replay (skipping rewrite and archiving) **only when the existing file is fresh (`mtime >= dispatch_ts` on 4-field rows)** and passes all Layer-1 checks for `DONE.seq`.
     - **Stale, invalid, partial, wrong-nonce, or lower-`seq` replacement**: If `<ROUND_DIR>/<slug>.json` exists on disk and is **stale (`mtime < dispatch_ts`, even when byte-identical to `fields.report_json`)**, invalid, partial (`status: "partial"`), wrong-nonce, or from an older `DONE` attempt (`seq < DONE.seq`), the reader **preserves the rejected file as `<ROUND_DIR>/<slug>.json.rejected-<seq>`** (where `<seq>` is the rejected attempt's sequence number, e.g. `1` when replaced by `DONE` `seq: 2`, or the lowest unused integer `>= 1`) and then **atomically materializes** the validated `fields.report_json` to `<ROUND_DIR>/<slug>.json` with a fresh `mtime >= dispatch_ts` before emitting `REPORT <lane>`.

## 6. Orchestrator MCP polling and fallback watcher (`scripts/agent_mail.sh watch`)

- **Round watcher (lean default)**: `ntm-swarm.sh watch` (below) polls once for the round and the lead reads its lines with its CLI's own tool.
- **Orchestrator agent MCP polling (fallback when no watcher can run)**: Polls `fetch_inbox_events` at a stated interval (default 20 s; no push, no long-poll), resolves message bodies by `message_id`, validates/materializes `<ROUND_DIR>/<slug>.json`, and checks pending panes with `ntm --robot-dialogs` and `ntm --robot-tail --fresh`.
- **Shell `Monitor` / `am` fallback watcher**:
  ```bash
  bash plugins/artagon-ntm-swarm/scripts/agent_mail.sh watch <ROUND_DIR> \
    --project "$PWD" --agent <LEAD_MAIL_NAME> --round <N> (--session <S> | --no-panes) \
    [--interval 20] [--timeout SEC] [--cursor-file F] [--from-start] [--once] [--require-am]
  ```
  - Requires `--round N` (or `# round=N` in `lanes.txt`) and `--session S` (or `# session=S` in `lanes.txt`, or a session in every row) unless `--no-panes` is passed; exits 64 (`usage`) when missing.
  - A round whose every row is `mail=none` never touches Agent Mail (`WATCH-INFO mail reason=all_lanes_mail_none`); an Agent Mail failure prints `WATCH-WARN mail reason=am_failed` once and `WATCH-INFO mail reason=am_recovered` when it works again. Packets of another swarm or another round are skipped silently.
  - One watcher per round: the watcher holds `watch.lock` (a symlink to `PID:START`, so a reused pid is never mistaken for the holder) in the round's state directory, and a second watcher of the same round (also a `--once` run) exits 75, because two watchers share one cursor and each would drop the other's events. A lock whose process is gone is taken over. To follow one lane, filter one watcher: `ntm-swarm.sh watch ROUND_DIR --lead NAME --only '*:<lane>'`.
  - Reads events with `am inbox-events`, which calls the authenticated HTTP API. The helper loads the bearer token from `AGENT_MAIL_BEARER_TOKEN`, `HTTP_BEARER_TOKEN`, `AGENT_MAIL_TOKEN`, or the owner-only `config.env`, and sets it only in that child's environment, never on argv. A `--once` run or a poll that fails prints `WATCH-WARN mail reason=am_failed`.
  - Emits one line per state transition:
    - `EVENT <lane> <EVENT> seq=<seq> id=<event_id>`
    - `PARTIAL <lane> digest=<sha256>` (when `"status": "partial"`; lane stays pending)
    - `REPORT <lane> <json_summary>` (only when fresh `mtime >= dispatch_ts`, schema-valid, matching `lane`/`round`/`nonce`, and terminal `status` in `ok|failed` or `verdict`)
    - `REPORT-STALE <lane> mtime=<m> dispatch_ts=<d>`
    - `REPORT-INVALID <lane> reason=<reason> [seq=<seq>] [path=<json_path> kind=<rule>]` (the path and rule name the first schema error, for example `path=$.findings[5].problem kind=too_long`, so the NACK can say what to fix; without the validator, `reason=validator_unavailable kept=<slug>.json.unverified`)
    - `REPORT-REOPENED <lane> next_done_seq=<n>` (a lead_to_lane `NACK` in the lead's outbox reopened a lane already counted done)
    - `REPORT-INTERIM <lane> reason=changing|pane_working|awaiting_pane_done` (a complete-looking sentinel report that does not count yet: it changed within the last settle period, default one `--interval` or `AGENT_MAIL_SENTINEL_SETTLE`; its pane is working; or `done=pane` and no pane `DONE <nonce>` line yet), `REPORT-STARTED <lane>` (a sentinel report holds the nonce but not yet `END <nonce>`), `REPORT-PENDING <lane> reason=pane_done_report_incomplete|pane_done_without_report` (the pane said `DONE <nonce>` before the report was complete), and `REPORT <lane> {"format":"sentinel","bytes":N[,"verdict":V]}` or `REPORT <lane> {"source":"pane","reply":"DONE"}` (a `mail=none` lane without `report=`)
    - `WATCH-WARN <lane> reason=legacy_three_field_lanes_no_dispatch_ts`
    - `PANE <lane> <state> <pane>` when a pending lane's pane changes state: `working`, `idle`, `rate-limited`, `error`, `exited` (the pane is back at a shell: its CLI quit or never started), or `gone` (tmux lists no such pane in the lane's session). States come from one fresh `ntm --robot-tail` (`observation_state`) and one `tmux list-panes -a` per tick; an unreadable state prints nothing, so silence never looks like a change.
    - `DIALOG <lane> <pane> class=<class>` from NTM's `--robot-dialogs` class, else from the prompt area of a fresh tail (the last 12 non-blank lines): `feedback_survey`, `trust_screen`, `approval cli=claude|codex|agy` (each CLI's own approval question, taken from the CLI binaries, together with an option row such as `❯ 1. Yes`, `› 1. Yes, proceed`, or `❯ Yes, allow tool call`; a question quoted in a report has no option row), or `modal_cue`. Text is ignored while the pane is working (NTM says `working`, or `esc to interrupt` / `Working (` shows in the last three lines), so a question or error a tool printed is never an open dialog. Never sends keys. `DIALOG-CLEARED <lane> <pane>` follows when a readable pane shows no dialog, and a later dialog prints again.
    - `ACK-TIMEOUT <lane> [<event_id>]` (the first form only when the pane shows no working cue: a lane still working on its prompt is not overdue; never for a `mail=none` lane)
    - `CURSOR-RECOVERED reconciled=<n>` or `CURSOR-GAP ...`
    - `WATCH-END <lanes>` (exit 0, **only** when `END` is in `lanes.txt` and every listed lane has emitted a terminal `REPORT`)
    - `WATCH-TIMEOUT done=<k>/<total> missing=<comma_lanes>` (exit 6 when `--timeout` expires first)

- **Continuous operator view (`scripts/ntm-swarm.sh watch`)**:
  ```bash
  bash FRONT_DOOR watch <ROUND_DIR> --lead <LEAD_MAIL_NAME> [--bead ID] \
    [--report-dir DIR --report-prefix PREFIX] [--mail-after ID] \
    [--interval 30] [--heartbeat 300] [--timeout 7200] [--once]
  ```
  - `FRONT_DOOR` is the packaged `scripts/ntm-swarm.sh` (the ntm-swarm skill resolves it; in this repository `plugins/artagon-ntm-swarm/scripts/ntm-swarm.sh`). Run it from the project root, under a shell `Monitor`, from the first dispatch of a round until it ends. Set `NTM_SWARM_SCRATCH_DIR` to a private directory outside the checkout when the default `scratch/ntm-swarm` is not ignored.
  - Prints a lane table when a lane's state, report, or done flag changes and at each heartbeat, and prints each new message as `HH:MM:SSZ  <sender>: <subject>`. Lane events are mail, so their subjects appear here.
  - An event lane whose `DONE` subject (`[<swarm> r<round> <lane>] DONE`) has arrived shows `DONE?`; it counts as done only when `<ROUND_DIR>/<slug>.json` names the lane and its nonce (the lines watcher validates and writes that file). A legacy bead lane is done on the plain subject `DONE <bead> <mail_name>`. Run the lines watcher for verification; the table is a view.
  - Keeps its message cursor in `<ROUND_DIR>/.watch-cursor`, so a restart misses nothing. A failed read keeps the last value, so it cannot look like a change.
  - Lane states are `working`, `idle`, `unknown`, `RATE-LIMITED`, `DIALOG:<class>`, `PANE-GONE`, and `STATUS-ERROR`. `working` can be wrong for an idle Agy pane, and `idle` can be a short gap between steps. Judge completion by the done flag, and read a fresh tail before acting on `idle`.
  - Ends with `WATCH-END <lanes>` (exit 0) or `WATCH-TIMEOUT done=<k>/<total>` (exit 6). Uses native read-only `--robot-is-working` and `--robot-dialogs`, because a session spawned for an `agyx` lane has no ownership record.

## 7. Dispatch and relays

- Dispatch prompts with `scripts/ntm-swarm.sh send SESSION %N PROMPT_FILE --nonce <assigned nonce>` (the nonce from the lane's current `lanes.txt` row, also for corrections, NACK wake-ups, and contract relays; only a new round gets a new nonce) (or, only in a user-approved native exception session, `ntm --config CONFIG send SESSION --pane=%N --file=PROMPT_FILE --no-cass --no-cass-check --no-hooks`), **never** while a dialog is open on the target pane.
- Confirm the prompt appears in the pane after dispatch. A missing echo is "delivery unknown", not proof of non-delivery: check for a packet or a nonce-bearing reply first, and re-send (once, same nonce) only when the pane shows the prompt was never submitted (for example, it still sits unsent in the input box) or the user decides.
- Cross-lane `CONTRACT` requests from reports or Agent Mail are relayed to the owning lane as a short `relay-*.md` prompt or `CONTRACT` mail packet.
- A lane waiting on a background terminal whose process has already exited is interrupted (`Escape`) and given the result; overlapping full test suites started by worker lanes are stopped and run once by the orchestrator.

## 8. Approvals and verification gates

- Read-only commands (searches, `--help`, file reads, `check-jsonschema`, and the lane's own focused tests) are approved once (`1`), never "don't ask again" (which mutates permission config files).
- Use maintained packaged protocol entrypoints when their optional runtime is
  needed. Python shells, `python -c` one-liners and ad-hoc scripts do not replace
  those tools or authorize work outside the assignment.
- Any action that writes outside the lane's assigned files, modifies user config, trusts a folder or hook, or performs an external write goes to the user.
- **Verification gates**: Lanes run only their focused test files (using fakes/stubs only). The orchestrator runs the full `pytest` suite, the full Bats suites (serially when required), strict OpenSpec validation (`rtk openspec validate <change> --strict`), and `pre-commit` on the commit set.

## 9. Unified `ntm-swarm-event/v1` lifecycle event protocol (`assets/schemas/ntm-swarm-event.schema.json`)

Workers use `compose-event` with their injected canonical assignment for all
seven lifecycle events. The lead uses retained [protocol tools](protocol-tools.md)
for preparation and artifact validation. Supply substantive typed payloads;
preserve the generated native send arguments on retry. The contracts below document the wire format
for compatibility and diagnosis; agents do not reconstruct it as their normal
workflow. Composition, sending and receiver acceptance are separate operations.

Task-bound completions use `ntm-swarm compose-event --assignment FILE --report PAYLOAD --seq N --coordinator LEAD`. For another event, replace `--report PAYLOAD` with `--event EVENT --payload PAYLOAD`. Save the injected canonical assignment unchanged in an owned local file and use the injected coordinator and sequence. Supply only substantive fields; the Bash composer adds reserved identity, validates the report and closed envelope, and returns exact MCP send arguments. The input file is limited to 1 MiB before parsing; the completed compact report remains limited to 256 KiB. It uses worker-local inputs without the lead's retention directory. Do not edit serialized body_md or timestamp placeholders. Retain the generated request unchanged for one uncertain-delivery retry. Composition does not send messages, mutate Beads, or persist helper/outbox state; the controller still verifies source/evidence before acceptance.

- **Thread**: `thread_id = "<swarm>-r<round>-<lane>"` for per-lane events (`ACK`, `STATUS`, `BLOCKED`, `DONE`, `NACK`), and `thread_id = "<swarm>-r<round>-<lane>"` with `to: ["<owner_mail_name>", "<lead_mail_name>"]` for cross-lane `CONTRACT` and `ISSUE`.
- **Subject**: `"[<swarm> r<round> <lane>] <EVENT>: <short summary>"` (`<= 80` characters). Readers also accept legacy subjects from `assets/prompts/agent-mail-protocol.md` (`ACK`, `ISSUE`, `BLOCKER` -> `BLOCKED`, `DONE`, `FAILED` -> `DONE` with `status: "failed"`).
- **Envelope (`additionalProperties: false`)**:
  ```json
  {
    "schema": "ntm-swarm-event/v1",
    "event_id": "art-swarm-goal:r15:agy-argon:d40d73a34bfb949ed4fd3dbc8f0012c0:DONE:1",
    "event": "ACK | STATUS | BLOCKED | CONTRACT | ISSUE | DONE | NACK",
    "swarm": "art-swarm-goal",
    "round": 15,
    "lane": "agy-argon",
    "nonce": "d40d73a34bfb949ed4fd3dbc8f0012c0",
    "seq": 1,
    "ts": "2026-10-28T21:00:00Z",
    "fields": {}
  }
  ```
- **Deterministic `event_id` format**:
  - When `event != "NACK"`: `"<swarm>:r<round>:<lane>:<nonce>:<event>:<seq>"`
  - When `event == "NACK"`: `"<swarm>:r<round>:<lane>:<nonce>:NACK:<direction>:<seq>"` where `<direction>` is `"lane_to_lead"` or `"lead_to_lane"` (matching `fields.direction`, so bidirectional `NACK`s on the same thread never collide).
- **Incrementing `seq` and highest-`seq` `DONE` rule**:
  - One rule everywhere: `seq` (`integer >= 1`) counts per `(swarm, round, lane, event[, direction])`, from 1, once per new or corrected packet. A retry of an uncertain send resends the identical request once (same body, `ts`, and `idempotency_key`), never a new `seq`. An identical retry replays the first receipt; `IDEMPOTENCY_KEY_CONFLICT` means a different request holds the key and is not a receipt. After a second failure or a conflict, the worker stops and reports `delivery unknown` in its pane.
  - A lane's initial `DONE` has `seq: 1` (`...:DONE:1`); after a `lead_to_lane` `NACK` (`rejected_done_seq: 1`, `next_done_seq: 2`), the lane's corrected `DONE` has `seq: 2` (`...:DONE:2`).
  - Every reader tracks `max_done_seq[lane]` per `(swarm, round, lane)` and keeps the **highest-`seq` `DONE`**, ignoring delayed lower-`seq` `DONE` packets (`DONE-STALE-SEQ`).

### Per-event `fields` contract (`additionalProperties: false` per event)

| `event` | Direction | `importance` | `ack_required` | Required `fields` | Optional `fields` | Semantics & timing |
| --- | --- | --- | --- | --- | --- | --- |
| `ACK` | lane -> `Lead` | `normal` | `false` | `task` (`string <= 200`) | `files_reserved` (`string[]`) | Optional in the lean profile: any valid packet from the lane counts as its ACK. When sent, `seq` starts at `1`, after reading `BRIEF.md` and the round task, verifying the nonce, and reserving owned files. |
| `STATUS` | lane -> `Lead` | `normal` | `false` | `state` (`"working" \| "progress" \| "waiting_tests" \| "idle"`), `step` (`string`) | `done` (`int`), `total` (`int`), `summary` (`string`), `pending_event_id` (`string`) | `seq` increments (`1, 2, ...`) per send. Lean profile: only before a step longer than 10 minutes, or `state: idle, step: partial` when the time box ends. Full profile: milestone heartbeat at step changes (at most 1/min), or reminder referencing an unacknowledged `pending_event_id`. |
| `BLOCKED` | lane -> `Lead` (or peer) | `urgent` | `true` | `kind` (`"dialog" \| "input" \| "approval" \| "lease_conflict" \| "dependency"`), `detail` (`string`) | `owner` (`string`) | `seq` increments (`1, 2, ...`) per send. Non-modal blocker (a TUI-modal-blocked pane cannot send mail; orchestrator/watcher detects `DIALOG` via NTM). |
| `CONTRACT` | lane -> owner + `Lead` | `high` | `true` | `owner` (`string`), `request` (`string`) | `symbol` (`string`), `files` (`string[]`) | `seq` increments (`1, 2, ...`) per send. Cross-lane signature or behavior request across file-ownership boundaries. |
| `ISSUE` | reviewer -> owner + `Lead` | `high` | `false` | `detail` (`string`) | `finding_id` (`string`), `severity` (`"critical" \| "high" \| "medium" \| "low"`), `file` (`string`), `line` (`int`) | `seq` increments (`1, 2, ...`) per send. Early finding notification during a review round. |
| `DONE` | lane -> `Lead` | `normal` | `false` | `report` (`string`), `schema` (`"art-swarm-impl-report/v1" \| "art-swarm-impl-review/v1"`), and either `status` (`"ok" \| "failed"`) or `verdict` (`"APPROVE" \| "APPROVE_WITH_NITS" \| "NEEDS_FIX"`) | `tests` (`{passed, failed, skipped}`), `files_touched` (`string[]`), `summary` (`string`), `report_json` (`object <= 256 KiB` for `plan` mode) | `seq` increments (`1, 2, ...`) per lane per round for each `DONE` send (`seq: 1` initially; `seq: 2`, `3` after `lead_to_lane` `NACK`). Sent **only after** the report validates on disk (or in-memory as `fields.report_json` in `plan` mode) with matching `nonce`, `round`, `lane`, and terminal `status` in `ok\|failed` or `verdict`, and after assigned tests finish. |
| `NACK` | lane -> `Lead` **or** `Lead` -> lane | `high` | `false` (`lane_to_lead`) / `true` (`lead_to_lane`) | `direction` (`"lane_to_lead" \| "lead_to_lane"`), `reason` (`"prompt_unparsable" \| "nonce_mismatch"` for `lane_to_lead`; `"report_missing" \| "report_invalid" \| "nonce_mismatch" \| "contract_rejected"` for `lead_to_lane`), `detail` (`string`) | `report` (`string`), `rejected_done_seq` (`int >= 1`), `next_done_seq` (`int >= 2`), `retry_budget_remaining` (`int 0..2`) | `event_id` includes `<direction>` (`...:NACK:lane_to_lead:<seq>` vs `...:NACK:lead_to_lane:<seq>`), and `seq` increments (`1, 2, ...`) per direction per lane per round. `lead_to_lane` `NACK` is capped at 2 retries per lane per round. |

### Timeouts and escalation

1. **First-packet deadline (`90 s`)**: If no packet from the lane (`ACK`, `STATUS`, `BLOCKED`, `CONTRACT`, `ISSUE`, `DONE`, or `lane_to_lead` `NACK`) arrives within 90 s of prompt dispatch, and the pane shows no working cue (`esc to interrupt`, `esc to cancel`, `Thinking...`, `Working (`, `Calling MCP tool`), the watcher emits `ACK-TIMEOUT <lane>`; a working pane is checked again on the next tick. On `ACK-TIMEOUT` the lead reads a fresh tail: a `DIALOG` goes to the user or the trust flow, a prompt the pane shows was never submitted is re-sent once with the same nonce (a missing echo alone is delivery unknown), and an idle pane that did the work but sent nothing is asked once for its `DONE`.
2. **Unacknowledged `ack_required: true` events (`120 s`)**: When a persisted `BLOCKED`, `CONTRACT`, or `lead_to_lane` `NACK` remains unacknowledged after 120 s, the monitor emits `ACK-TIMEOUT <lane> <event_id>` and any mail reminder uses a new `STATUS` packet (`seq + 1`) with `fields.pending_event_id: "<event_id>"` (creating a new delivery event without duplicating the original `event_id`). After 2 `lead_to_lane` `NACK` retries, the orchestrator marks the lane `report_failed`.
