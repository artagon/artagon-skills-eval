Guide marker: artagon-ntm/hosts/agy/v1.

For task preparation, message/commit composition and source handoffs, use the
[protocol CLI](../protocol-tools.md). Resolve the packaged front door and inspect
its request schemas. Keep native task completion evidence separate from the
tool's artifact and binding results.

Tags: `[live]` verified against an installed Antigravity CLI release on macOS (Darwin); `[docs]` official `antigravity.google` documentation; `[code]` this plugin's scripts and references.

## 1. Version and sources

- Live `agy --version` and `agy --help` probes on macOS (Darwin), zsh, running `Gemini 4 Argon (High)`. `[live]`
- Live read-only probes: `agy --version`, `agy --help`, `agy plugin --help`, `agy mcp --help`, `agy agent --help`, `agy remote-control --help`, `agy acp --help`, `agy install --help`, `agy models`, `agy agent`, `agy mcp list`, `agy plugin list`, a background task probe (`sleep 2; echo "agy-bg-probe-done"` via `run_command` and `manage_task`), four `flash` research subagents via `invoke_subagent`, and `call_mcp_tool` against `agent-mail`. `[live]`
- Official documentation:
  - [Using the CLI](https://antigravity.google/docs/cli/using) and [CLI Reference](https://antigravity.google/docs/cli/reference)
  - [Modes](https://antigravity.google/docs/cli/modes) and [Permissions](https://antigravity.google/docs/permissions?tab=cli)
  - [Settings](https://antigravity.google/docs/settings?tab=cli) and [Settings Schema](https://antigravity.google/schemas/v1/settings.json)
  - [Sandbox](https://antigravity.google/docs/cli/sandbox), [Projects](https://antigravity.google/docs/cli/projects), and [Plugins](https://antigravity.google/docs/cli/plugins)
  - [Subagents](https://antigravity.google/docs/subagents?tab=cli) and [Agent Manager](https://antigravity.google/docs/cli/commands/agents)
  - [Hooks and Collaboration Tools](https://antigravity.google/docs/hooks) and [MCP CLI Configuration](https://antigravity.google/docs/mcp?tab=cli)
  - [Customization Discovery](https://antigravity.google/docs/customization-discovery) and [Troubleshooting](https://antigravity.google/docs/cli/troubleshooting)
- Plugin sources: mode launcher (source: `plugins/artagon-ntm-swarm/scripts/ntm-agent-mode.sh`), [event receipt](../event-receipt.md), [event protocol](../event-protocol.md), [Agent Mail guide](../agent-mail.md), [operations guide](../operations.md), [personas guide](../personas.md), and [host index](README.md). `[code]`

## 2. Lead: watch a round

Antigravity does not push each stdout line of a background process into an active turn automatically. Instead, run one watcher (`scripts/ntm-swarm.sh watch`) in the background with `run_command` and pair it with either a bounded `--timeout` wakeup or the `schedule` tool, reading new lines with `manage_task`. `[live, code]`

Limits and mechanics:
- `run_command` requires `CommandLine`, `toolSummary`, and `WaitMsBeforeAsync` (`500` to `10000` ms). When a command runs longer than `WaitMsBeforeAsync`, it moves to the background as `<conversation-id>/task-<N>` and writes output to `<appDataDir>/brain/<conversation-id>/.system_generated/tasks/task-<N>.log`. `[live]`
- `IsDaemon: true` marks a long-running support process that is not expected to exit on its own. `IsDaemon: false` (default) delivers a high-priority `<SYSTEM_MESSAGE>` automatically when the process terminates. `[live]`
- `manage_task(Action="status", TaskId="<conversation-id>/task-<N>")` returns current task state (`RUNNING` or `DONE`) and recent log lines; `read_file` on the task `.log` path reads full output ranges. `[live]`
- `schedule` arms a one-shot timer (`DurationSeconds`, optional `TimerCondition: "any" | "never" | "<sender-id>"`) or a 5-field cron (`CronExpression`, `MaxIterations`, `IsDaemon: false`, `ExactTiming: false`) that wakes the model with a high-priority notification after you end your turn. `[live]`

Procedure:
1. Set an absolute round deadline before dispatch (for example 3600 s).
2. Start one watcher per round (`--format lines` is default; a second watcher for the same round exits `75`):
   ```text
   run_command(
     CommandLine="rtk proxy bash plugins/artagon-ntm-swarm/scripts/ntm-swarm.sh watch ROUND_DIR --lead LEAD --timeout 1800 --only 'DONE,BLOCKED,NACK,CONTRACT,ISSUE,REPORT,INVALID,DIALOG,PANE,ACK-TIMEOUT'",
     toolSummary="Start round event watcher",
     WaitMsBeforeAsync=500,
     IsDaemon=true
   )
   ```
   Always include `PANE` and `DIALOG` in `--only` so crashed lanes and approval prompts surface immediately. `WATCH-END`, `WATCH-TIMEOUT`, and `: error`/`: warning` lines always pass. `[code]`
3. Arm a check-in with `schedule(DurationSeconds=45, TimerCondition="any", Prompt="Check watcher status with manage_task")` (or a recurring `CronExpression` with `MaxIterations` bounded to the round), then end your turn (call no more tools). `[live, code]`
4. On each wakeup, call `manage_task(Action="status", TaskId="<conversation-id>/task-<N>")` (and `read_file` on the task log if truncated) to drain new watcher lines and act on `DONE`, `BLOCKED`, `DIALOG`, or `PANE` events.
5. `WATCH-END` (exit `0`) means every expected lane reported `DONE`. `WATCH-TIMEOUT` (exit `6`) means the watcher deadline expired; inspect remaining time to the round deadline and re-arm one new watcher if time remains (add `--from-start` only if `lanes.txt` changed). `[code]`
6. Stop a running watcher or active schedule early with `manage_task(Action="kill", TaskId="<conversation-id>/task-<N>")`. `[live]`

Never:
- Never poll `fetch_inbox_events` in a prompt loop or run shell `sleep` as a timer. `[live, code]`
- Never start a second watcher to follow one lane; filter the single watcher with `--only '*:<lane>'`. `[code]`
- Never wire `.agents/hooks.json` (`PreInvocation`, `PostInvocation`, or `Stop`) to poll mail. Antigravity hooks run synchronously via `sh -c` and block every model or tool step. `[docs, code]`

## 3. Lead: background builds and tests

- Launch builds and test suites (`rtk make`, `rtk bats tests/<file>.bats`, `rtk pytest`, `rtk cargo test`) via `run_command` with `IsDaemon: false` and `WaitMsBeforeAsync: 500` (or up to `10000` ms for fast checks). `[live]`
- If the suite takes longer than `WaitMsBeforeAsync`, `run_command` returns the background `TaskId` (`<conversation-id>/task-<N>`) and log path `<appDataDir>/brain/<conversation-id>/.system_generated/tasks/task-<N>.log`. `[live]`
- Do not poll in a loop or run shell `sleep`. Continue other work or end your turn; when the command finishes, the runtime wakes your session with `<SYSTEM_MESSAGE>` (`sender=<conversation-id>/task-<N> priority=MESSAGE_PRIORITY_HIGH`). `[live]`
- Read the exit status and output via `manage_task(Action="status", TaskId=...)` or `read_file` on the task log file. List active tasks with `manage_task(Action="list")` and cancel hung runs with `manage_task(Action="kill", TaskId=...)`. `[live]`
- Avoid compound shell pipelines (`cmd | head`) that trigger user `unsandboxed(...)` deny rules; run one focused `rtk` command or inspect the task log with `read_file`. `[live]`

## 4. Notifications

To the user:
- Antigravity exposes no dedicated desktop push or terminal-bell tool in the model toolset. Notify the user with concise visible chat text, `ask_question` (structured multiple-choice prompts when blocking user input is required), or an artifact in `<appDataDir>/brain/<conversation-id>/` (`write_file` with `ArtifactMetadata`). `[live]`
- Surface only actionable swarm events to the user: approval `DIALOG` lines, `BLOCKED`, `WATCH-TIMEOUT`, unexpected `PANE` exits, and round completion (`WATCH-END`). `[code]`

From other agents and sessions:
- Native subagents (`invoke_subagent`), background tasks (`run_command`), and `schedule` timers deliver `<SYSTEM_MESSAGE>` notifications automatically at the start of an invocation and wake an idle turn without polling. `[live]`
- Agent Mail (`agent-mail` MCP) is pull-only durable storage with no server push or long-poll. The lead receives worker events through `ntm-swarm.sh watch`, and wakes an idle worker by sending a nonce-prefixed prompt to its tmux pane (`ntm-swarm.sh send SESSION %N FILE --nonce NONCE`). `[code]`

## 5. Sub-agents

- Native tools:
  - `invoke_subagent(TypeName, Role, Prompt, Model, Workspace)` spawns an asynchronous child agent with a clean context window (parent conversation history is not copied) and returns its `conversationId` and transcript path. `[live, docs]`
  - `define_subagent(Name, Description, SystemPrompt, EnableWriteTools, EnableMCPTools, EnableSubagentTools)` registers a session-scoped subagent type. `[live, docs]`
  - `manage_subagents(Action="list" | "kill" | "kill_all", ConversationIds=[...])` inspects or terminates children and their descendants. `[live, docs]`
  - Built-in `send_message(Recipient="<conversationId>", Message="...")` sends a follow-up message to a native subagent. `[live]`
- Choosing a cheaper model for mechanical runs:
  - `invoke_subagent` `Model` accepts only `"inherit"` (default), `"flash_lite"`, `"flash"`, or `"pro"` (custom `.agents/agents/<name>.md` frontmatter accepts `inherit`, `flash`, or `pro`). It does not accept arbitrary top-level `agy models` slugs. `[live, docs]`
  - Use `Model: "flash"` (or `"flash_lite"`) with `TypeName: "research"` (read-only sandbox, no network access) for bounded file searches, doc lookups, and mechanical checks. `[live]`
- Workspace and limits:
  - `Workspace` accepts `"inherit"` (default, parent workspace), `"branch"` (temporary isolated Git worktree deleted when the child is killed), or `"share"`. Always use `Workspace: "inherit"` inside NTM lanes; `branch` worktrees have no NTM file-lease mapping and are deleted on kill. `[docs, code]`
  - Antigravity documents a 10-level nesting ceiling, while NTM worker policy caps each lane at **at most 4 concurrent leaf children** (`1` narrow question each, depth `1`). `[docs, code]`
  - What a child can and cannot do: children inherit parent workspace scopes, command rules, and sandbox settings (approvals bubble to the parent UI). In NTM swarms, children are leaves: they return evidence only to their parent via `<SYSTEM_MESSAGE>`, and must never spawn descendants, poll or send Agent Mail (`DONE`), touch Beads state, or modify file leases. Always verify a child's claims and stop finished children with `manage_subagents` before sending `DONE`. `[live, docs, code]`

## 6. Agent Mail over MCP

- Exact tool invocation in Antigravity:
  - Eagerly loaded MCP tools register as `mcp_<serverName>_<toolName>`, whereas lazily loaded `agent-mail` tools **must** be invoked through `call_mcp_tool` with `ServerName: "agent-mail"` and `ToolName: "<tool>"` (for example `ToolName: "send_message"`). `[live]`
  - Read the tool schema at `<appDataDir>/mcp/agent-mail/<toolName>.json` (such as `send_message.json`) before your first call. `[live]`
  - **Critical distinction**: Never use Antigravity's built-in `send_message(Recipient, Message)` tool for Agent Mail. Built-in `send_message` only messages native subagents by `conversationId`. For Agent Mail, always call:
    ```text
    call_mcp_tool(
      ServerName="agent-mail",
      ToolName="send_message",
      Arguments={
        "project_key": "/abs/path/to/repo",
        "sender_name": "<AgentMailName>",
        "to": ["<LeadOrRecipientMailName>"],
        "subject": "[<swarm> r<round> <lane>] <EVENT>: <summary>",
        "body_md": "<ntm-swarm-event/v1 JSON string>",
        "thread_id": "<swarm>-r<round>-<lane>",
        "importance": "normal",
        "ack_required": false,
        "idempotency_key": "<event_id>"
      }
    )
    ```
- Reading the lead inbox without marking mail read:
  - Prefer the shell helper: `rtk proxy bash plugins/artagon-ntm-swarm/scripts/agent_mail.sh inbox --project "$PWD" --agent LEAD --unread --bodies --limit 50` (or `ntm-swarm.sh inbox LEAD`), which wraps non-mutating `am robot inbox`. `[code]`
  - The MCP `fetch_inbox` tool marks returned messages read by default unless `mark_read: false` is passed. If the lead inspects mail via MCP, use `fetch_inbox_events(project_key, agent_name, after=cursor, limit=50)` or pass `mark_read: false` to `fetch_inbox`. `[live, code]`
  - Workers never poll `fetch_inbox` or `fetch_inbox_events`, and no agent may call `health_check`. `[code]`

## 7. Permissions and dialogs

NTM mode mapping in `scripts/ntm-agent-mode.sh` (source: `plugins/artagon-ntm-swarm/scripts/ntm-agent-mode.sh`, lines 184-189): `[code, live]`

| NTM mode | Antigravity CLI flag | Behavior |
| --- | --- | --- |
| `default` | *(none)* | Uses `~/.gemini/antigravity-cli/settings.json` (`toolPermission` defaults to `request-review`) |
| `plan` | `--mode plan` | Read-only planning; blocks file edits; MCP `call_mcp_tool` `send_message` still works for inline `DONE` |
| `edits` | `--mode accept-edits` | Auto-approves workspace file edits; shell commands and unapproved MCP calls still prompt |
| `auto` | `--mode auto` | Automatic approval mode for standard workflow actions |
| `yolo` | `--dangerously-skip-permissions` | Bypasses confirmation prompts and auto-approves tool calls (NTM swarm default for non-`#planner` lanes) |

Note: `--permission-mode` is a Claude Code flag; Antigravity uses `--mode <accept-edits|auto|plan>`. `--sandbox` enables OS terminal sandboxing (`sandbox-exec` on macOS, `nsjail` on Linux). `[live, docs]`

Which actions still prompt and allow rules:
- Persistent rules live in `~/.gemini/antigravity-cli/settings.json` under `permissions.allow`, `permissions.ask`, and `permissions.deny` using `action(target)` grammar (`read_file`, `write_file`, `read_url`, `execute_url`, `command`, `unsandboxed`, `mcp(server/tool)`) with strict precedence **`deny > ask > allow`**. Explicit `deny` or `ask` rules apply even when tool permissions are relaxed. `[live, docs]`
- Outside-workspace file reads/writes prompt (`Allow agent to access files outside workspace`) when `allowNonWorkspaceAccess` is `false` unless the directory is passed via `--add-dir` or trusted. `[docs, code]`
- Non-interactive allow-rule syntax in `settings.json` for the required Agent Mail tools in `default`, `plan`, and `edits` modes remains marked `unverified` (`UV-2` in `agent_mail.sh doctor --check-allow-rules agy`); run swarm lanes in `yolo`/`auto` mode or approve `"Yes, and always allow"` on first interactive prompt. `[code]`

Dialogs and what a lead must never answer on the user's behalf:
- **Never** send keys or run `--robot-answer-dialog` for tool/command approvals (`DIALOG ... class=approval cli=agy`, `Run this command?`, `Allow access to this ...?`), outside-workspace access, hook reviews, or destructive confirmations. Surface the pane to the user. `[code]`
- Only two non-approval screens are handled through `ntm-swarm.sh` after `--dry-run` and user-approved `--confirm PLAN`:
  1. **Workspace folder trust** (`Accessing workspace:`): Unlike Claude and Codex (which check the main checkout), Antigravity checks the exact worktree directory against `trustedWorkspaces` in `~/.gemini/antigravity-cli/settings.json`, and NTM 1.36 does not classify Agy's trust screen as a dialog. Run `ntm-swarm.sh trust agy --dry-run` then `--confirm PLAN` before `spawn`. `[code]`
  2. **Post-turn feedback survey** (`How is Antigravity doing this session? (Optional)` with `[1] Good [2] Fine [3] Bad [0] Skip`): Appears after turns when `"showFeedbackSurvey": true` (default) in `settings.json` and blocks `ntm-swarm.sh send`. Dismiss via `ntm-swarm.sh answer SESSION %N --choice dismiss --dry-run` then `--confirm PLAN` (sends `0`), or set `"showFeedbackSurvey": false` in `~/.gemini/antigravity-cli/settings.json`. `[docs, code]`

## 8. Internal commands

CLI flags and subcommands (verify against `agy --help` in your installed release): `[live]`

| Command or flag | Swarm use |
| --- | --- |
| `agy --project <ID\|name>` | Bind to a registered project in normal work (do not assume cwd matches default project roots) |
| `agy --new-project --add-dir <ABS_PATH>` | Isolated verification without mutating existing project history |
| `agy --add-dir <DIR>` | Grant workspace access to an extra directory (such as a shared round worktree) |
| `agy -c` / `--continue`; `agy --conversation <ID>` | Resume the most recent cwd conversation or a specific conversation ID |
| `agy --model <ID>` / `agy models` | Select model (`gemini-4-neon-{low,medium,high,xhigh}`, `gemini-4-carbon-{low,medium,high}`, `gemini-4-argon-{low,medium,high}`, `gemini-4-hydrogen-{low,medium,high,xhigh}`, `gemini-pro-orchestrator{-neon,,-argon}`, `gemini-3.8-flash-{low,medium,high}`, `claude-opus-5-5-{low,medium,high}`, `claude-sonnet-5-5-{low,medium,high}`, `gpt-oss-120b-medium`) |
| `agy --effort <low\|medium\|high\|xhigh\|max>` | Set reasoning effort level at launch |
| `agy --settings <JSON_OR_FILE>` | Pass ephemeral session-only settings without writing `settings.json` |
| `agy -p <PROMPT> [--output-format text\|json\|stream-json]` | Headless single-turn execution (`--print-timeout`, `--json-schema`, `--disable-slash-commands`) |
| `agy mcp <list\|add\|remove\|enable\|disable>` | Inspect or manage `~/.gemini/config/mcp_config.json` servers |
| `agy plugin <list\|install\|enable\|disable\|validate\|link>` | Manage CLI plugins (`~/.gemini/config/plugins/`) |
| `agy agent` (`agy agents`) | List configured custom agents |

NTM `agy` versus `agyx` and personas:
- Built-in `--agy=N` uses NTM's pinned model (`Gemini 4 Argon (High)`) and rejects a `:MODEL` suffix (`agy model is pinned by NTM; omit the model`). Use `--agyx=N:MODEL_ID` (default configured in host `agents/agyx.toml`, for example `gemini-4-neon-high` or `gemini-4-neon-xhigh`) to select a model from `agy models`. `[code]`
- Because `agy` has no `--append-system-prompt-file` launch flag, NTM delivers `#ROLE` persona text and [agy-worker.md](../../assets/prompts/hosts/agy-worker.md) inside `ntm-swarm.sh brief AGENT --coordinator LEAD --thread T --events`. Always re-run `brief --events` after `recover`. `[code]`

Interactive slash commands:
- `/settings` (alias `/config`), `/permissions`, `/agents` (manage subagents; `K` kills selected child and descendants), `/compact` (compact context), `/clear` (alias `/new`), `/schedule`, `/plan`, `/tasks`, `/mcp`, `/skills`, `/plugin`, `/resume`, `/diff`, `/rewind`. `[docs]`
- `ntm-swarm.sh context SESSION %N compact|clear` exits `64` for `agy` (`context <action> has no known command for agy`). Between rounds, either keep the Agy pane or run `ntm-swarm.sh recover SESSION --pane=%N` followed by `register-agents --lead LEAD` and `brief --events`. `[code]`

## 9. Worker lane on this CLI

- Work strictly inside the assigned round worktree and edit only your owned files. Never edit the main checkout, another lane's files, or global configuration.
- Use `invoke_subagent` with `TypeName: "research"`, `Model: "flash"`, and `Workspace: "inherit"` for up to 4 leaf children (one narrow question each). Verify every child claim yourself and clean up children with `manage_subagents(Action="kill_all")` before reporting.
- Run assigned builds and tests via `run_command` (`IsDaemon: false`, `WaitMsBeforeAsync: 500`–`5000`), wait for the `<SYSTEM_MESSAGE>` completion notice, and inspect output with `manage_task(Action="status")`.
- Send packets only with `call_mcp_tool(ServerName="agent-mail", ToolName="send_message", Arguments={...})`—never with the built-in `send_message` subagent tool and never polling `fetch_inbox` or calling `health_check`.
- Produce one inline `DONE` packet (`report: "inline"`, `report_json` under 12 KB) and write no report, outbox, cursor, or state file on disk. If the time box expires first, send `STATUS` with `state=idle` and `step=partial`.

## 10. Known failure modes

| Symptom | Cause | Fix |
| --- | --- | --- |
| `send_message` fails with unknown recipient or messages a child instead of Lead | Worker called built-in `send_message` (`Recipient`, `Message`) instead of MCP | Use `call_mcp_tool` with `ServerName: "agent-mail"` and `ToolName: "send_message"` |
| `ntm-swarm.sh send` refuses pane with feedback survey | Post-turn survey (`[1] Good ... [0] Skip`) is active (`showFeedbackSurvey: true`) | Run `ntm-swarm.sh answer S %N --choice dismiss` (with `--dry-run` + `--confirm PLAN`) or set `"showFeedbackSurvey": false` in `~/.gemini/antigravity-cli/settings.json` |
| New Agy worktree pane stalls at launch | Exact worktree path is missing from `trustedWorkspaces` in `~/.gemini/antigravity-cli/settings.json` | Run `ntm-swarm.sh trust agy --dry-run` and `--confirm PLAN` for the worktree path before `spawn` |
| `--agy=1:gemini-4-argon-high` rejected by `ntm-swarm.sh` | Built-in `agy` template pins the model | Omit `:MODEL` on `agy` or use `agyx=1:gemini-4-argon-high` |
| `ntm-swarm.sh context S %N compact` exits `64` | Programmatic `/compact` and `/clear` are not mapped for `agy` | Keep the pane or run `ntm-swarm.sh recover S --pane=%N` + `register-agents` + `brief --events` |
| `run_command` fails with `Permission denied for unsandboxed(...)` | Command uses a shell pipe (`\|`) matching a user deny rule | Run a single `rtk` command without pipes and read output with `read_file` or `manage_task` |
| Recovered Agy lane loses its `#ROLE` persona and worker rules | `agy` has no launch-time system-prompt flag | Re-send `ntm-swarm.sh brief AGENT --coordinator LEAD --thread T --events` after recovery |
| Second watcher exits `75` | Another watcher still holds the round lock | Stop the existing watcher task with `manage_task(Action="kill", TaskId=...)` before re-arming |

## 11. Unsupported or unverified

- Non-interactive `permissions.allow` syntax in `~/.gemini/antigravity-cli/settings.json` for the required Agent Mail tools under `default`, `plan`, and `edits` modes is `unverified` (`UV-2` in `agent_mail.sh doctor --check-allow-rules agy`).
- Programmatic non-interactive dispatch of `/compact`, `/clear`, `/tasks`, and `/model` in an NTM tmux pane is `unverified` and unsupported by `ntm-swarm.sh context`.
- Native desktop push or terminal-bell notification tools for the agent are not exposed in the verified `agy` CLI toolset; terminal bell passthrough from Agy panes is `unverified`.
- Launch-time system-prompt injection (`--append-system-prompt-file`) is unsupported by `agy`; personas rely on `brief --events`.
- Native child `Workspace: "branch"` and `"share"` base-ref selection, dirty-tree copying, and NTM file-lease mapping are `unverified`; NTM lanes must use `Workspace: "inherit"`.
- Agy-specific environment variables for OpenTelemetry (`OTEL_*`), analytics opt-out (`DO_NOT_TRACK`), or child concurrency/depth caps are `unverified` (account telemetry is an account-level UI setting; `enableTelemetry` in `settings.json` is deprecated and stripped on save).
