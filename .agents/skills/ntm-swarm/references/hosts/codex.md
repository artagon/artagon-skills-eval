Guide marker: artagon-ntm/hosts/codex/v1.

For task preparation, message/commit composition and source handoffs, use the
[protocol CLI](../protocol-tools.md). Resolve the packaged front door and inspect
its request schemas. Keep command sessions and yielded code cells distinct;
protocol validation does not establish their terminal outcome.

## Version and sources

Checked 2026-11-05 (America/New_York): `codex-cli 0.166.0`.
Live read-only probes: `codex --version`, `codex --help`, `codex features list`,
`codex exec --help`, `codex exec resume --help`, `codex mcp --help`,
`codex queue --help`, and this session's exposed tools.
`unified_exec`, `unified_exec_tty`, and `multi_agent` were enabled; `hooks` was off.
Tool schemas and limits below describe this session, not every Codex deployment.

Official OpenAI documentation fetched on the check date:

- [CLI and slash commands](https://learn.chatgpt.com/docs/developer-commands).
- [Subagents](https://learn.chatgpt.com/docs/agent-configuration/subagents).
- [Configuration](https://learn.chatgpt.com/docs/config-file/config-reference).
- [Notifications](https://learn.chatgpt.com/docs/config-file/config-advanced#notifications).
- [Sandbox and approvals](https://learn.chatgpt.com/docs/agent-approvals-security).
- [MCP](https://learn.chatgpt.com/docs/extend/mcp).
- [Non-interactive mode](https://learn.chatgpt.com/docs/non-interactive-mode).
- [Hooks](https://learn.chatgpt.com/docs/hooks).

## Lead: watch a round

Run one watcher with `exec_command` through the session's native tool interface.
In this session, code mode exposes it as `tools.exec_command` in `functions.exec`:

```javascript
const r = await tools.exec_command({
  cmd: 'rtk proxy bash plugins/artagon-ntm-swarm/scripts/ntm-swarm.sh watch ROUND_DIR --lead NAME --timeout SECONDS',
  workdir: 'WORKTREE', tty: true, yield_time_ms: 1000, max_output_tokens: 6000
});
text(r);
```

Use real absolute worktree/round paths and the recorded lead name.
Set SECONDS from the remaining absolute round deadline before dispatch.
Keep the returned command `session_id`. Between work steps, drain new lines:

```javascript
text(await tools.write_stdin({
  session_id: commandSessionId, chars: '', yield_time_ms: 5000,
  max_output_tokens: 6000
}));
```

`session_id` means the command remains running; `exit_code` marks completion.
Read every returned line and inspect truncation; increase the output budget or
drain more frequently if needed. Truncated output is incomplete evidence.
Do not start another watcher while the first runs. `WATCH-END` exits 0;
`WATCH-TIMEOUT` exits 6; the repository watcher rejects duplicates with 75.
On WATCH-TIMEOUT, compare the clock with the fixed round deadline. If time
remains, confirm the old watcher exited and re-arm with the seconds left;
never renew the deadline automatically. At the deadline, record missing lanes
and close the round or ask the user to extend it.
See [event receipt](../event-receipt.md) for round handling.

`exec_command` yields after 250-30000 ms (default 10000); this is a return delay,
not a command lifetime. Empty `write_stdin` polls waited at least 5 s in this
session. No fixed command lifetime was verified. Keep reads below 60 s.
With a PTY, `write_stdin({session_id, chars:'\u0003', ...})` stopped a live probe.
`/stop` stops all background terminals, so use it only when that scope is intended.

A code-mode `cell_id` is different from a command `session_id`.
If `functions.exec` yields `Script running with cell ID ...`, use
`functions.wait({cell_id: ...})` for that cell, then inspect its command result.
Terminating a code cell does not establish that its subprocess stopped.
Await nested tool calls and emit their results; do not launch unawaited promises.
Do not make the model poll Agent Mail in its prompt, sleep-loop in the foreground,
or install hooks for event delivery. The watcher is the round's sole poller.

## Lead: background builds and tests

Use the same `exec_command` / `write_stdin` sequence for `rtk make`,
`rtk bats tests/FOCUSED.bats`, or `rtk cargo test` in the assigned worktree.
A short yield returns control while the process runs; shell `&` is unnecessary.
Save each command's session ID separately, drain its output, and collect its
exit code before reporting tests complete. No automatic command-completion
wake-up was established. `/ps` shows terminals and up to three recent non-empty
lines; use the tool result for full evidence. These UI behaviors are documented.

`codex exec` is an alternative non-interactive lane or lead host:

```bash
rtk proxy codex exec --disable hooks -C WORKTREE --sandbox workspace-write \
  -c 'approval_policy="never"' --json - < TASK.md
```

Choose `read-only` for a research lane. `never` rejects actions needing approval;
it does not widen the sandbox. In this version `exec --help` omits `-a`, so use
the supported `-c` override. Documentation says ordinary progress goes to stderr
and the final message to stdout; `--json` makes stdout a JSONL event stream.
`--output-schema FILE` constrains the final answer; it does not send Agent Mail.
`-o FILE` writes an extra artifact, so omit it for lean workers.
Resume a recorded batch thread with `codex exec resume SESSION_ID 'follow-up'`.
Use explicit IDs in concurrent swarms rather than global `--last` selection.
No model-backed `codex exec` job was launched during this research.

## Notifications

Documented: `notify = [PROGRAM, ...]` invokes an external notifier with one JSON
argument on `agent-turn-complete`; it is not a per-command completion event.
The payload can contain prompts and the final answer; keep it local and private.
`tui.notifications` enables terminal alerts or filters event types, including
`agent-turn-complete` and `approval-requested`. `tui.notification_method` accepts
`auto`, `osc9`, or `bel`; auto prefers OSC 9 and falls back to BEL.
`tui.notification_condition` accepts `unfocused` or `always`.
Desktop delivery depends on the terminal/notifier. No alert was triggered here.
These settings alert the operator; they do not deliver mail to the model.

Native child messages/results reached the parent during this research.
Agent Mail is durable storage with polling, not inter-session push or long-poll.
The NTM lead reads watcher output and sends lane wake-ups as pane prompts.
`codex queue --thread ID --message TEXT` queues to an existing Codex session;
`--resume` requests a resume, whose failure can warn while queue still succeeds.
This command was help-checked only; use the NTM pane/nonce path for swarm relays.

## Sub-agents

Use native delegation when the task or applicable instructions request it.
This session exposes `collaboration.spawn_agent`, `send_message`,
`followup_task`, `list_agents`, `wait_agent`, and `interrupt_agent`.
Give each child one bounded question, allowed paths, write policy, deadline,
and parent-only return. NTM leaves do not spawn descendants or send DONE.

For a mechanical child, request an available economy model such as `gpt-6-luna`
with a compatible effort. This session accepted three such research children.
With this tool, explicit `model` / `reasoning_effort` requires `fork_turns:'none'`
and a self-contained prompt; full-history forks inherit parent model and effort.
Wait for results and verify their sources before retaining claims.

Current docs configure `[agents] max_concurrent_threads_per_session`;
`max_threads` is a legacy alias. The cap excludes the primary thread.
Numeric default and `[agents] max_depth` were not confirmed. This session had
four total runtime slots including the parent; do not treat that as a CLI default.
Docs also support `default_subagent_model` and
`default_subagent_reasoning_effort`. Unset settings inherit the parent's;
a selected model without an explicit/configured effort uses its model default.
Custom agent model/effort settings can take precedence; inspect the active role.
Children inherit parent sandbox, approval policy, provider, and MCP servers.
A read-only instruction is not a separate read-only sandbox.

## Agent Mail over MCP

Use `mcp__agent_mail__send_message`; this session also exposed a duplicate
`mcp__mcp_agent_mail__send_message`. The actual inventory is authoritative.
In code mode, discover the callable and its schema before using it:

```javascript
const t = ALL_TOOLS.find(t =>
  t.name.endsWith('send_message') && t.name.includes('mail'));
if (!t) throw Error('AGENT_MAIL_UNAVAILABLE');
text(await tools[t.name](request));
```

Use assigned `project_key`, server-assigned sender/recipient names, thread, nonce,
and event ID. Native `collaboration.send_message` messages a child, not Agent Mail.
Keep the full request in memory. On timeout retry once unchanged, including
timestamp and idempotency key; a second failure means delivery unknown.

Only a lead peeks at its inbox. Prefer
`bash plugins/artagon-ntm-swarm/scripts/agent_mail.sh inbox --project PROJECT --agent NAME --bodies`.
The helper uses non-consuming `am robot inbox` (source: agent_mail.sh:883-886).
MCP `fetch_inbox` defaults to marking returned messages read; a direct
non-consuming read must explicitly set `mark_read:false`.
Lanes never poll inboxes. Never call the Agent Mail `health_check` tool.

## Permissions and dialogs

The mode launcher (source: `plugins/artagon-ntm-swarm/scripts/ntm-agent-mode.sh`, lines 180-183) maps:

| NTM mode | Codex flags |
| --- | --- |
| default / edits | `--sandbox workspace-write --ask-for-approval on-request` |
| plan | `--sandbox read-only --ask-for-approval on-request` |
| auto | `--approve-for-me` |
| yolo | `--dangerously-bypass-approvals-and-sandbox` |

`--sandbox` controls command access; `--ask-for-approval` accepts `on-request`
or `never` in installed help. Workspace writes can run under on-request;
out-of-workspace/protected-path writes or blocked networking can need approval.
`--approve-for-me` routes eligible requests through automatic review within a
workspace-write sandbox; denials remain possible. It is not full access.
Yolo help says no sandbox or confirmation prompts; OS, managed-policy,
authentication, and service restrictions still matter.
Do not promise that unrelated setup, OAuth, or server dialogs disappear.
Inactive child threads can surface approval overlays in the parent CLI.
Non-interactive child actions needing fresh approval fail back to the workflow.

Operator-managed per-tool Mail allow rules use
`[mcp_servers.agent-mail.tools.send_message]` with `approval_mode = "approve"`;
repeat for the required tools in [Agent Mail](../agent-mail.md#2-mcp-registration-and-non-interactive-allow-rules).
Current docs support the key; enforcement was not varied in this research.
Do not change permissions, hooks, trust, or MCP configuration during a lane.
Relay `DIALOG ... class=approval` to the user. Never answer a human approval,
`/approve`, trust prompt, persistent allow rule, or safety override for the user.

NTM adds `--disable hooks` unless its existing pane environment opts in
(ntm-agent-mode.sh:420-427). Keep that default. Local features reported hooks off;
the generic Hooks docs say enabled by default. Effective state wins here.
`--dangerously-bypass-hook-trust` runs enabled hooks without persisted review;
it does not disable hooks and is not an NTM event-delivery mechanism.

## Internal commands

Documented syntax useful to the operator:

- `/compact`: summarize context; use only at an idle round boundary.
- `/new`: fresh chat; re-brief ownership, nonce, paths, and unrun gates.
- `/status`: inspect model, permission settings, context/token usage.
- `/mcp`: inspect connected MCP servers/tools.
- `/review`: request a working-tree review; not a substitute for assigned gates.
- `/model`: choose available model and effort; do not silently change a lane.
- `/permissions`: inspect/change permission mode only with operator authority.
- `/ps`: list background terminals; `/stop`: stop all of them.
- `/subagents`: inspect/switch child threads; `/agents`: agent command center.
- `/resume`: session picker; `codex resume SESSION_ID` resumes explicitly.
- `/diff`: inspect current changes; `/plan`: enter planning mode.

Slash commands were checked against docs, not sent to an active swarm pane.

## Worker lane on this CLI

Stay in the assigned worktree and owned paths. Use a bounded native leaf for
one useful task when required; reconcile its result yourself. Launch only
assigned tests in background command sessions, then read completion and output.
Preserve unrelated edits. Do not create panes, watch/poll Mail, manage leases,
change global settings, commit, or publish. Send one inline DONE after checks.
Use the supplied schema, identity, round and nonce. Partial time-box work sends
STATUS state=idle step=partial instead. See [protocol](../event-protocol.md).

## Known failure modes

- Watcher appears silent: its process is running but output was not drained.
  Read that command's session ID between steps; do not create another poller.
- `cell_id` used as `session_id`: wrong tool domain. Resume the code cell first.
- Exit status missing: command still runs. Read again before reporting success.
- Mail tool missing: search `ALL_TOOLS` before using AGENT_MAIL_UNAVAILABLE.
- DONE sent through native child messaging: wrong recipient system. Use MCP Mail.
- `/hooks` or approval dialog stalls a lane: relay to the operator; never bypass.
- Child limit hit: collect/reuse finished work within the exposed slot budget;
  do not invent a higher max_depth or launch extra panes.

## Unsupported or unverified

No server push, timer wake-up from Agent Mail, or hook-based swarm receipt is
established. No fixed background-command lifetime, numeric CLI concurrency default,
or max_depth support was confirmed. Desktop/BEL delivery, all permission-mode
prompt combinations, effective billed child model, custom agent-file compatibility
with this installed release, and a real `codex exec` swarm were not live-tested.
Source/helper observations are evidence of repository intent, not live sandbox proof.
