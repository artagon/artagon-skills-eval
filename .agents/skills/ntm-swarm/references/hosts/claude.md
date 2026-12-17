# Claude Code host guide

Guide marker: artagon-ntm/hosts/claude/v1.

For task preparation, message/commit composition and source handoffs, use the
[protocol CLI](../protocol-tools.md). Resolve the packaged front door and read
the selected request schema. Monitor and background
commands below collect execution results; they do not replace protocol validation.

Tags: [live] seen in a Claude Code session on 2026-11-05; [docs] a code.claude.com page;
[code] this plugin's code; [lead] the lead's field notes, not re-run for this guide.

## 1. Version and sources

- Claude Code 2.1.318 (`claude --version`), macOS (Darwin 25.6), zsh. Checked 2026-11-05.
- Live checks: tool schemas of Monitor, TaskStop, PushNotification, SendMessage, ListAgents,
  CronCreate, EnterWorktree, Agent, and the Agent Mail MCP tools; `claude --help`; a
  `run_in_background` probe (`sleep 2; echo done`); four Haiku sub-agents.
- Docs (read through the Claude Code docs MCP, 2026-11-05), all under https://code.claude.com/docs/en/:
  `tools-reference` (#monitor-tool, #background-commands, #time-limit-for-background-commands,
  #timeout-and-output-limits), `interactive-mode` (#how-backgrounding-works), `sub-agents`,
  `worktrees`, `permissions` (#permission-modes, #mcp), `permission-modes`, `settings`
  (#settings-precedence), `cli-reference`, `commands`, `cross-session-messaging`,
  `terminal-config` (#configure-tmux), `settings-reference` (#preferrednotifchannel),
  `hooks` (#notification), `scheduled-tasks` (#limitations), `headless`.
- Plugin code: `scripts/ntm-swarm.sh` (watch usage, lines 62-85), `scripts/lib/ntm_swarm.sh`
  (`_watch_line_matches`, doctor), `scripts/agent_mail.sh` (`cmd_inbox`, validator),
  `scripts/ntm-agent-mode.sh` (mode flags), `references/agent-mail.md`, `references/event-receipt.md`.

## 2. Lead: watch a round

Run the watcher with the **Monitor** tool. Each stdout line of the command becomes a chat
notification while you keep working. [live, docs tools-reference#monitor-tool]

Limits:
- `timeout_ms` defaults to 300000 (5 min). A value above 1800000 is capped to 30 min. Under
  `-p` the cap is 10 min. [live schema, docs]
- At the deadline the monitor is killed and you get one notice with the event count. It does
  not re-arm itself. [live, docs]
- Lines that arrive within 200 ms come as one notification. Only stdout is an event; stderr
  goes to the output file. [live schema]
- A monitor that emits too many events is stopped automatically. The threshold is not
  documented. [live schema]
- Monitor uses the Bash permission rules. In auto mode, allow rules that name Monitor are set
  aside and the classifier reviews the command. [docs]

Procedure:
1. Before dispatch, set an absolute round deadline (for example 60 minutes from now).
2. Arm one Monitor (`description` appears in every notification):
   ```
   Monitor(description="<swarm> r<N> events", timeout_ms=1800000, command=
     "bash plugins/artagon-ntm-swarm/scripts/ntm-swarm.sh watch ROUND_DIR --lead LEAD --timeout 1780
      --only 'DONE,BLOCKED,NACK,CONTRACT,ISSUE,REPORT,INVALID,DIALOG,PANE,ACK-TIMEOUT'")
   ```
   - `--timeout` is the Monitor limit minus 20 s, or the time left to the round deadline if
     that is less. Always pass it: the watcher default is 7200 s. [code ntm-swarm.sh:62]
   - `--only` keeps replayed old mail out of the chat. A KIND matches the first word of a
     line, a `-KIND` suffix of it (`INVALID` matches `REPORT-INVALID`), or the event name of
     an `EVENT` line. `WATCH-END`, `WATCH-TIMEOUT`, and `: error`/`: warning` lines always
     pass. [code ntm_swarm.sh `_watch_line_matches`, `_watch_many`]
   - Keep `PANE` and `DIALOG` in the filter. A filter with only success kinds is silent when
     a lane crashes or waits on a dialog.
3. `WATCH-END` (exit 0): the round is complete. `WATCH-TIMEOUT` (exit 6) means only this
   slice ended. Compare the clock with the absolute round deadline from step 1:
   - Time is left: this was a slice timeout. Arm one new Monitor with `--timeout` set to the
     smaller of 1780 and the seconds left (step 4).
   - The deadline has passed: record the missing lanes, then close the round or ask the user
     to extend it.
4. On the Monitor expiry notice, or a slice `WATCH-TIMEOUT`: confirm the watcher exited (the
   Monitor kills it at expiry). Arm one new Monitor for the time left. Add `--from-start` only
   when `lanes.txt` changed. A 60-minute round therefore takes two or three Monitor slices.
   [lead]
5. One watcher per round: a second exits 75. To follow one lane, filter with `--only '*:<lane>'`.
   [code]
6. Stop a watch early with TaskStop and the monitor's task id. [live schema]
7. After `claude --resume` or `--continue`, re-arm: resume does not restart background Bash
   commands or monitors. [docs scheduled-tasks#limitations]

Never:
- Do not poll Agent Mail in the prompt (`fetch_inbox_events` loops, `sleep` loops). Agent Mail
  has no push and no long-poll. [code references/agent-mail.md section 4]
- Do not use hooks (Stop, asyncRewake, Notification) to inject events. They run on every call.
  [code references/event-receipt.md]
- Do not poll with CronCreate, `/loop`, or ScheduleWakeup. Cron fires only while the session
  is idle, and a recurring job can run up to half its period late. [live CronCreate schema]
- Do not run an unbounded watcher with Bash `run_in_background`: you get one notice at exit,
  not one per line. Do not end a Monitor pipeline with `head`: it cannot flush. [live schema]

## 3. Lead: background builds and tests

- Use Bash with `run_in_background: true`. The call returns a task id and an output file path
  at once. One `<task-notification>` arrives at exit with the status and exit code. Read the
  output file with Read; it ends with `[exited with code N]`. [live probe]
- Do not poll the output file or sleep while you wait. Do other work. [live]
- Pattern: `make test >"$SCRATCH/test.log" 2>&1` in the background; on the notice, read the
  tail of the log. Use the same form for `bats tests/...` and `cargo test`.
- Foreground Bash waits 2 min by default (`BASH_DEFAULT_TIMEOUT_MS`), 10 min at most
  (`BASH_MAX_TIMEOUT_MS`). At its timeout a foreground command moves to the background
  instead of stopping, unless it starts with `sleep`. [docs tools-reference]
- Background commands have no time limit in an interactive terminal session (an NTM pane).
  Unattended sessions (`-p`, Agent SDK, CI, cloud) give 30 min, or the `timeout` you pass up
  to 2 h; `-p` with a text prompt gives 10 min. Requires v2.1.288 or later. [docs]
- Background tasks stop when Claude Code exits. Output over 5 GB stops a task.
  `CLAUDE_CODE_DISABLE_BACKGROUND_TASKS=1` turns background tasks off. [docs interactive-mode]
- List with `/tasks`; stop with TaskStop (task id) or `x` in `/tasks`. Ctrl+B moves a running
  foreground Bash call to the background (press it twice inside tmux). [docs]
- Give cheap verification (eval re-runs, test suites) to a Haiku sub-agent with exact
  commands and a fixed report format (section 5). [lead]

## 4. Notifications

To the user:
- **PushNotification** sends a desktop notification, and a phone push when Remote Control is
  connected. One line, under 200 characters, lead with the action. The tool skips the push
  while the user is active at the terminal; a "not sent" result is normal. Not available on
  Bedrock, Vertex, or Foundry. [live schema, docs tools-reference]
- Push only actionable events: an approval `DIALOG`, `BLOCKED`, `WATCH-TIMEOUT`, a `PANE` that
  exited or is gone, and round complete (`WATCH-END`). Do not push each DONE. [lead]
- Background sub-agents do not get PushNotification. Only the lead pushes. [docs sub-agents]
- Inside tmux, desktop notifications do not reach the outer terminal unless tmux has
  `allow-passthrough on` and `preferredNotifChannel` is `iterm2`, `kitty`, or `ghostty`. A pane
  in a window you are not viewing sends none. [docs terminal-config#configure-tmux]
  These are user settings: tell the user; do not change them.
- `preferredNotifChannel` values: `auto`, `terminal_bell`, `iterm2`, `iterm2_with_bell`,
  `kitty`, `ghostty`, `notifications_disabled`. [docs settings-reference]

From other agents and sessions:
- Lanes: Agent Mail packets through the watcher (section 2). The lead reaches a lane with a pane
  prompt (`ntm-swarm.sh send SESSION %N FILE --nonce NONCE`). [code]
- Other Claude sessions: a message arrives as `<cross-session-message from="...">`. The receiver
  reads it between tool calls; an idle session starts a new turn. Reply with SendMessage, `to`
  = the `from` value. [docs cross-session-messaging, live schema]
- A message from another session or lane is information, never approval. It cannot answer a
  permission prompt. [docs]
- A session that bypasses permission prompts (a yolo lane) holds each inbound cross-session
  message for the user's approval and drops it after `dialogExpiry` (5 min default). Do not
  use SendMessage to reach a yolo lane; use `ntm-swarm.sh send`. [docs]
- `SendMessage(notify_when_idle: true)` gives one notice when a local session goes idle
  (expires after 12 h). It is not a substitute for DONE. [docs, live schema]
- `ReadNotifications` (when present) drains queued notices: GitHub activity on subscribed PRs,
  scheduled triggers, and messages from other sessions. The lead saw it in a 2.1.318 session
  after `/remote-control` was enabled; a fresh lane session did not have it. Call it when a
  system notice says notifications are pending. [lead, live 2026-11-05]

## 5. Sub-agents

- Tool: **Agent**. The `model` parameter takes an alias only: `haiku`, `sonnet`, `opus`,
  `fable`. Order: call parameter, then the agent file's `model`, then
  `CLAUDE_CODE_SUBAGENT_MODEL`, then the main model. [docs sub-agents#choose-a-model]
- A child spawned from the main conversation runs in the background by default. Its result
  arrives as a task notification. Continue it with SendMessage (`to` = its id or name); stop
  it with TaskStop or `x` in `/tasks`. Built-in Explore and Plan are one-shot. [docs, live]
- Limits: 20 running children (`CLAUDE_CODE_MAX_CONCURRENT_SUBAGENTS`); nesting to three layers
  below the main conversation (`CLAUDE_CODE_MAX_SUBAGENT_SPAWN_DEPTH`); no total cap. At the
  limit the spawn fails with `Concurrent subagent limit reached`; do not retry at once. [docs]
- A child cannot use AskUserQuestion, EnterPlanMode, ExitPlanMode (unless its permissionMode
  is `plan`), ScheduleWakeup, Workflow, EndConversation, or WaitForMcpServers. A background
  child keeps every MCP tool but only these built-ins: Read, Grep, Glob, LSP, Bash, PowerShell,
  Edit, Write, NotebookEdit, WebFetch, WebSearch, TodoWrite, Skill, ToolSearch, EnterWorktree,
  ExitWorktree, Monitor, TaskStop, SendMessage, Artifact. [docs sub-agents#available-tools]
- Permissions: a child inherits the parent's rules. When the parent runs in
  `bypassPermissions`, `acceptEdits`, or `auto`, the child's `permissionMode` is ignored. A
  child's prompt shows in the main session. No agent message counts as approval. [docs]
- `isolation: "worktree"` makes a temporary worktree under `.claude/worktrees/`, branched from
  the default branch (not your HEAD) unless `worktree.baseRef` is `"head"`. It is removed when
  the child makes no change. Do not use it for lane edits. [docs worktrees]
- `subagent_type: "fork"` inherits the whole conversation, tools, and model; a `model` override
  is ignored; a fork cannot fork again. [docs, live schema]
- Mechanical-run recipe: `Agent(model="haiku", subagent_type="general-purpose", prompt=...)`.
  Give one narrow question, the exact commands and working directory, "do not edit files or
  settings", and a fixed report format (for example one line per fact:
  `FACT | SOURCE | QUOTE`, then `NOT FOUND`). Check each claim yourself before you keep it.

## 6. Agent Mail over MCP

- Tool names: `mcp__agent-mail__<tool>`. Some hosts also register a second server,
  `mcp__mcp-agent-mail__<tool>` (both were present in this session). Use the name the brief
  gives; allow rules must name the same server. [live]
- MCP tools load on demand. Before the first call, run ToolSearch with
  `select:mcp__agent-mail__send_message`; a call before the schema loads fails. [live]
- Send: `send_message(project_key, sender_name, to, subject, body_md, thread_id, importance,
  ack_required, idempotency_key)`. [live schema]
- Read the lead inbox without marking mail read:
  `bash plugins/artagon-ntm-swarm/scripts/agent_mail.sh inbox --project "$PWD" --agent LEAD
  [--unread] [--bodies] [--limit N] [--since TS]`. It wraps `am robot inbox`, which never marks
  mail read (am 0.3.29). [code agent_mail.sh:867-896]
- MCP `fetch_inbox` marks returned mail read by default. It accepts `mark_read: false` for a
  peek, but prefer the helper. [live schema]
- Never call `health_check`. Lanes never poll. [code event-protocol-brief.md]
- `ntm-swarm.sh send` refuses a busy pane, and lanes do not poll mail. Mail the decision first,
  then send the pane prompt when the lane is idle. [lead]

## 7. Permissions and dialogs

NTM mode to Claude flag [code ntm-agent-mode.sh:175-179]:

| NTM mode | Claude flag |
| --- | --- |
| default | none (Claude `default`, labeled Manual) |
| plan | `--permission-mode plan` |
| edits | `--permission-mode acceptEdits` |
| auto | `--permission-mode auto` |
| yolo | `--dangerously-skip-permissions` (= `bypassPermissions`) |

`claude --help` (2.1.318) lists `acceptEdits`, `auto`, `bypassPermissions`, `manual`, `dontAsk`,
`plan`; `manual` is an alias of `default`. NTM does not map `dontAsk`. [live, docs]

What still prompts:
- `bypassPermissions`: explicit `ask` rules and recognized `rm`/`rmdir` critical-path removals.
  [docs permission-modes]
- `default`, `plan`, `acceptEdits`: each MCP tool call without an allow rule.
- `plan`: Claude asks before every Agent Mail send, even with the allow rule, so a plan-mode
  lane's DONE waits for the user. [code ntm_swarm.sh:484 doctor warning; not in the docs]
- `auto`: a classifier reviews shell and network actions; broad allow rules are set aside.
- First launch in a folder: the trust dialog (use `ntm-swarm.sh trust`, with user approval).

Allow rules for Agent Mail go in the project's `.claude/settings.local.json` under
`permissions.allow`: the 13 tools in `references/agent-mail.md` section 2, or
`mcp__agent-mail__*` (an allow glob is valid only after a literal `mcp__<server>__` prefix).
An `mcp__` rule with parentheses is skipped. [docs permissions#mcp] Precedence, highest first:
managed, `--settings`, `.claude/settings.local.json`, `.claude/settings.json`,
`~/.claude/settings.json`. `defaultMode` `auto` or `bypassPermissions` is ignored in project or
local settings. [docs settings] A pane started before a rule changed does not see it: recover
the pane. [code doctor] Check with
`bash plugins/artagon-ntm-swarm/scripts/agent_mail.sh doctor --project "$PWD" --check-allow-rules claude`.

A lead must never answer for the user: a lane approval `DIALOG`, a folder-trust dialog (only
`ntm-swarm.sh answer` after the user authorizes it), a held cross-session message, or an
AskUserQuestion. Do not edit settings or allow rules without the user's approval.

## 8. Internal commands

| Command | Use in a swarm |
| --- | --- |
| `/compact [instructions]` | Summarize context; between rounds the lead runs `ntm-swarm.sh context S %N compact` |
| `/clear [name]` (aliases `/reset`, `/new`) | Empty context for a new task or role; `ntm-swarm.sh context S %N clear` |
| `/context [all]` | Show what fills the context window |
| `/tasks` | List and stop background tasks, monitors, and sub-agents; runs at once, mid-turn |
| `/status`, `/usage` (`/cost`) | Session status and usage; run at once, mid-turn |
| `/mcp` | MCP server status; check that `agent-mail` is connected |
| `/model`, `/effort [level]` | Change model or effort for the session |
| `/resume`; `claude -r <id or name>`; `claude -c` | Resume a session; monitors are not restarted |
| `/permissions` | View allow rules (changing them is the user's call) |
| `/btw [question]` | Side question, not added to the history |
| `/rewind` | Roll code and conversation back to a checkpoint |
| `/export [file]` | Save the transcript |
| `/doctor` | Setup checkup; proposes fixes the user confirms |

Keys: Shift+Tab cycles permission modes; Ctrl+B backgrounds a running Bash call (twice inside
tmux); Ctrl+X Ctrl+K stops background sub-agents. [docs commands, interactive-mode]
`ntm-swarm.sh context` sends `/compact` or `/clear` only to an idle pane. [code ntm-swarm.sh:89]

## 9. Worker lane on this CLI

- Work only in the round worktree, and edit only owned files. Do not call EnterWorktree, and
  do not give a child `isolation: "worktree"` for lane edits.
- Load `mcp__agent-mail__send_message` with ToolSearch early, so the DONE send does not fail.
- Use Haiku sub-agents for mechanical work: one narrow question each, within the round's cap.
  Check each claim before it goes into the report.
- Run tests with Bash `run_in_background` and a log file. Wait for the task notification, read
  the log tail, then send DONE. Do not sleep or poll.
- Do not arm Monitor, CronCreate, or ScheduleWakeup for mail, and do not send PushNotification.
  The lead watches and notifies.
- Send one DONE. If the time box ends first, send STATUS `state=idle`, `step=partial`.

## 10. Known failure modes

| Symptom | Cause | Fix |
| --- | --- | --- |
| The watch ends at 30 min without `WATCH-END` | Monitor cap | Re-arm one watcher with the time left (section 2) |
| A new watcher exits 75 | A watcher for the round still runs | TaskStop the old monitor, then re-arm |
| Old mail floods the chat after a re-arm | Replay from the cursor or `--from-start` | Pass `--only` with the kinds you act on |
| The Monitor stops with "too many events" | Filter too wide | Tighten `--only` and re-arm |
| `REPORT-INVALID ... reason=validator_unavailable`, a `*.unverified` file | `uvx --offline check-jsonschema` is not cached | Ask the user to warm the uv cache; the watcher re-checks kept reports when the validator works (agent_mail.sh:2220) |
| A lane never sends DONE; its pane shows a permission prompt | `send_message` prompts (plan mode or no allow rule) | The user answers; add allow rules, then recover the pane |
| A lane ignores a new allow rule | Settings changed after the pane started | `ntm-swarm.sh recover`, then `register-agents --lead` |
| SendMessage to a lane session has no effect | The yolo lane holds it; dropped after 5 min | Use `ntm-swarm.sh send` |
| Monitors and background tests are gone | Session resumed or exited | Re-arm and re-run |
| No desktop notification from a tmux pane | No tmux passthrough | Tell the user (section 4) |
| MCP call fails with an input-validation error | Tool schema not loaded | ToolSearch `select:<tool>` first |
| A zsh loop over `$row` sees one word | zsh does not split unquoted variables | Use `${=row}` or an array [lead] |
| `git apply` rejects a saved diff | A filtered (`rtk`) `git diff` is not a valid patch | `rtk proxy git diff` [lead] |
| A compound Bash command is denied | A permission hook refuses the form | Split it into simple `rtk` commands [live] |

## 11. Unsupported or unverified

- `ReadNotifications`: not in a fresh 2.1.318 lane's tool list or the docs, but present in the
  lead's 2.1.318 session after `/remote-control` was enabled. Which setting adds it is
  unverified; treat it as optional (section 4).
- Whether `/compact` or `/clear` stops a running monitor or background task: not documented,
  not tested.
- The Monitor "too many events" threshold: not documented.
- Plan mode asking before each Agent Mail send: from the plugin doctor and the lead's notes; the
  docs do not state it.
- `--append-system-prompt-file` is not in the `claude --help` option list (2.1.318), but the
  `--bare` text names `--append-system-prompt[-file]`, and this lane's persona text did reach
  its system prompt. [live]
- Desktop notification delivery from an NTM tmux pane: not tested.
- Agent teams and MCP channels (`--channels`, research preview): NTM does not use them.
