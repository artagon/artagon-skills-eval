# Bounded recovery and cleanup

Guide marker: `artagon-ntm/recovery/v1`.

Commands were checked against NTM 1.36.0 on 2026-10-26: `--robot-interrupt`,
`--robot-restart-pane` with `--dry-run`, `--robot-dialogs`, and `kill --pane`
with `--no-hooks`.

Read [operations](operations.md) for the mandatory ownership record, fresh
identity guard, and terminal evidence; read [setup](setup.md) for harmless
preview and native invocation. A record with no matching current identity
blocks mutation. Do not adopt another lifecycle owner's targets.

For a swarm session, recover and clean up through the front door:
`scripts/ntm-swarm.sh recover SESSION --pane=%N` (one bounded attempt; exit 3
on an ownership or identity mismatch) and `scripts/ntm-swarm.sh cleanup
SESSION` (exit 3 when ownership cannot be proven). Do not release leases
before either command: each stops the old process first and then releases its
leases. When recovery or cleanup is refused or fails, keep the leases. Never
work around exit 3. The native
commands below apply only to a native exception session; the rules on
diagnosis, dialogs, and read-back apply to both.

## Inspect before recovery

Obtain scoped status and at most 80 fresh lines from the exact recorded pane.
Keep raw text private and ignored. Classify timeout, active work, provider exit,
auth prompt, approval prompt, rate limit, or identity mismatch;
`ntm --config CONFIG --robot-dialogs=SESSION --panes=%N` classifies an in-pane
dialog with its options. An idle shell is
not a ready provider. Do not read credentials or weaken approval controls to
resolve a stalled launch. Escalate unavailable authentication to the coordinator.
Never answer an auth, approval, or trust dialog on your own: send no keys and
do not use `--robot-answer-dialog` directly. Report the dialog and its pane to
the user. For front-door swarm sessions, [operations](operations.md) "Status and
dispatch" routes authorized folder-trust, non-interactive overlay (`--choice
dismiss`), and explicitly user-approved single-step dialogs (`--choice approve`
or `option-K`) exclusively through `scripts/ntm-swarm.sh answer` (`--dry-run`
then `--confirm PLAN`), keeping low-level `ntm` calls inside
`scripts/lib/ntm_swarm.sh`.

For inspect/preview requests, return diagnosis and the proposed action only.
No interrupt, restart, send, cleanup, or config restore is permitted in that
mode. Do not assume `ntm kill --dry-run` exists; cleanup preview is a skill-level
plan. Never start recovery because a harmless invocation omitted its target.

## One bounded recovery attempt

Require recovery authorization within the task, a matching record, and a fixed
overall deadline. Default to at most one restart attempt. Do not restart active
work merely because it has not printed output. A new attempt after failure
needs a new explicit decision, not an automatic retry loop.

The inspected robot surface supports exact pane selectors and previews:

```text
ntm --config CONFIG --robot-interrupt=SESSION --panes=%N --timeout=15s --dry-run
ntm --config CONFIG --robot-restart-pane=SESSION --panes=%N --dry-run
```

Choose only the needed action. Before any restart, inspect the exact dry-run
result: `launch_affinity` must be known and match the recorded provider. Verify
that the selected native restart path supports the exact recorded launcher
(resolved executable and arguments) under the selected configuration. A matching
provider label alone is insufficient. Missing, `unknown`, malformed, or mismatched
affinity, an unsupported launcher, or an unverifiable launch plan means `BLOCKED`
before any interrupt or restart. A custom agent such as agyx with unknown or mismatched affinity
must block without fallback to Claude or any other provider; do not override its
type or substitute a generic respawn command. The reported inert custom-agent
fixture actually restarted as Claude despite an `unknown` dry-run affinity;
pane ownership and a successful dry-run exit do not establish launcher safety.

The preview may return pane indices in `would_affect` and `launch_affinity`
keys even when the requested selector was a canonical `%N`. Resolve those
indices through fresh status to the recorded canonical pane before accepting
the preview. An index alone is not identity; sibling removal can renumber it.

Refresh identity and the validated launch plan again before removing
`--dry-run` for an authorized operation; changed evidence blocks execution.
Bound the invoking tool, because the
restart help does not promise that `--timeout` bounds restart itself. Do not
use native `respawn --panes` with canonical IDs unless current help verifies
that support; the authoring baseline describes integer indices there.
Avoid force, raw agent-argument overrides, model changes, automatic bead
assignment, and whole-session restart.

After action, immediately re-read status and fresh pane output. Verify the
actual provider and launcher still match the record; a mismatch is `BLOCKED`,
not a new provider identity to accept or retry. Preserve the
old process identity and append the receipt, new process generation, and time
to the same run record only when session/server/pane continuity is proven.
Apply the remaining finite budget to `agent_ready`, then a fresh nonce-bearing
request if a live retry was authorized. Do not resubmit the old task blindly:
check its durable result and partial edits first to prevent duplicate work.
Require a new terminal response for success. If readiness, identity, or response
proof fails, report `BLOCKED`, `ERROR`, or `TIMEOUT`; stop recovery.

## Exact cleanup

Preserve terminal evidence before cleanup. Enumerate the exact recorded targets
and all siblings with a fresh scoped read-back. Refuse unknown/user panes,
reused sessions, missing ownership, or changes since the preview. Missing
targets are `already absent`, not permission to select replacements.

The inspected native command accepts a canonical pane selector:

```text
ntm --config CONFIG kill SESSION --pane=%N --no-hooks
```

Run only after authorized cleanup and the fresh identity guard. Leave native
confirmation controls in place; do not pipe automatic answers. Whole-session
`ntm kill SESSION --no-hooks` is allowed only for an exact recorded disposable
session whose every current pane is owned, with no user/control or unknown
panes, and explicit scope to remove that session. Never use wildcards,
`--project`, all-session kills, server kills, broad tags, or inferred targets.
Native `kill --pane` refuses the last pane; it does not automatically remove
the session. If the target is the last pane, re-read every current pane and
apply the whole-session eligibility checks above before proposing or executing
whole-session removal. Without that ownership proof and explicit session scope,
report the target as refused and preserve it. Do not bypass the refusal with
raw tmux, force, or an automatic whole-session fallback.

Read back after cleanup: removed canonical targets must be absent and all
previously observed unrelated siblings must remain unchanged. If a matching
name reappears, treat it as a new unowned identity. Do not retry deletion.
For whole-session removal, prove the recorded session identity is absent and
previously observed unrelated sessions remain unchanged; a kill receipt alone
does not prove removal.
Report each removed, preserved, already-absent, or refused target and evidence.
Keep the ownership/evidence record until the coordinator accepts the result.
Do not delete shared scratch, update Beads, commit, or publish as cleanup.

NTM may write automatic session summaries under the working project's
`.ntm/summaries/` during cleanup, even without an explicit summary request.
Check for task-owned output and keep it private/ignored with the other raw
runtime evidence. Do not stage or publish it as plugin source. Preserve
unrelated summaries and redact any evidence selected for promotion.

Kimi configuration rollback is separate: use only the pinned `restore-kimi`
interface in [setup](setup.md), with its exact recorded backup, default preview,
and explicit apply scope. Session cleanup never implies configuration rollback.
