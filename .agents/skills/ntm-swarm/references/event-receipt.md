# Receiving swarm events in each CLI

Guide marker: `artagon-ntm/event-receipt/v1`.

Agent Mail `fetch_inbox_events` is poll-only: no push and no long-poll. Do not
make a model poll it in its prompt. One watcher process polls, and each CLI
reads the watcher's output with a built-in tool. Pair this guide with the
[REPORT and event protocol guide](event-protocol.md).

Do not install hooks for swarm events. A hook runs on every tool call or model
call and can slow the whole CLI; the tools below need no configuration.

## The watcher

`scripts/ntm-swarm.sh watch ROUND_DIR --lead NAME` (default `--format lines`)
prints one line per change and ends with `WATCH-END` (exit 0) or `WATCH-TIMEOUT`
(exit 6). It does the polling once for the whole round. Besides events and
reports it prints `PANE <lane> <state> <pane>` on each pane change (an `idle` or
`exited` lane without a report needs a look) and `DIALOG ... class=approval
cli=...` when a lane waits on a Claude, Codex, or Agy approval, which only the
user answers. One watcher per round: a second exits 75. To follow one lane,
filter that watcher with `--only '*:<lane>'`; never start a second one.

## Lead

| CLI | Use | How lines arrive |
| --- | --- | --- |
| [Claude Code](hosts/claude.md) | Use the host guide's watcher tool and re-arm procedure; it records the verified runtime limits and fallback. | See the host guide's "Lead: watch a round" section |
| [Codex CLI](hosts/codex.md) | Use the host guide's background command and output-resume procedure. | See the host guide's "Lead: watch a round" section |
| [Antigravity CLI](hosts/agy.md) | Use the host guide's background task and scheduled check-in procedure where supported. | See the host guide's "Lead: watch a round" section |

Set an absolute round deadline before dispatch. Follow the host guide when
choosing `--timeout`: it may cover the remaining round or a bounded slice.
A host tool's own deadline is not the round deadline. Before re-arming,
check that the previous watcher exited; never run two. Re-arm a slice only
while time remains; this never extends the round deadline. When the round
deadline or correction limit is reached, record missing lanes and close the
round or ask the user to extend it.

Between checks the lead does other work; it never sleeps in the foreground.

## Workers

Workers do not watch. The lead reaches a worker with a pane prompt:
`scripts/ntm-swarm.sh send SESSION %N FILE --nonce NONCE` types a short
correction, `NACK` wake-up, or contract relay into the pane. NONCE is the one
in the lane's current `lanes.txt` row; without `--nonce`, `send` makes and
records a new nonce that no longer matches the round. It is synchronous and
visible, and the worker reads it at its next turn. Mail stays the durable
record; the pane prompt is the wake-up.

`brief --events` also appends the lane's host worker block when it is present.
The [host index](hosts/README.md) maps each CLI to its guide and worker block.

## Not used

Hooks (Claude `asyncRewake`/Stop, Codex async/Stop, Agy PreInvocation/Stop)
could inject events mid-turn, but they run on every tool or model call. Use
them only if the user asks for them explicitly.

## Sources

Claude Code: https://code.claude.com/docs/en/tools-reference#monitor-tool.
Codex: https://learn.chatgpt.com/docs/hooks (background hooks, not used here).
Antigravity: https://antigravity.google/docs/hooks (tool list: `run_command`,
`manage_task`, `schedule`). Checked 2026-11-02.
