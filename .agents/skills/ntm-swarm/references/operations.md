# Owned NTM operations

Guide marker: `artagon-ntm/operations/v1`.

In every command below, CONFIG is the resolved absolute configuration path.
NTM 1.33.0 robot commands failed on a relative path during verification.
Commands were checked against NTM 1.36.0 on 2026-10-26; that check does not
cover the later `approval inspect` verb.

Read [setup](setup.md) for native invocation, provider differences, path
resolution, and the harmless inspect/preview contract. For inter-agent Agent
Mail messaging, file reservations, `ntm-swarm-event/v1` lifecycle events
(`ACK`, `STATUS`, `BLOCKED`, `CONTRACT`, `ISSUE`, `DONE`, `NACK`), and the
4-column `lanes.txt` fallback round REPORT watcher (`scripts/agent_mail.sh
watch`), use the `ntm-swarm` skill (`artagon-ntm/agent-mail/v1`) and read
[Agent Mail](agent-mail.md) and [event protocol](event-protocol.md). Use NTM as lifecycle
owner; do not substitute ACPX, CAO, or a new session engine. Keep coordinator,
reviewer, implementation worker, and smoke runs distinct. Beads remains with
the coordinator. Skills do not grant edit, commit, or publication permission.

## Front door first

Every agentic swarm runs through the front door `scripts/ntm-swarm.sh`
(resolved as the `ntm-swarm` skill describes) with Agent Mail as its message
plane: `doctor`, `spawn --dry-run`, `spawn`, `register-agents --lead LEAD`,
`brief AGENT --coordinator LEAD --events`, `reserve`, `send`, `watch`,
`release`, `cleanup`. The front door writes and checks the ownership record,
binds panes, adds the nonce, and holds file leases; a native call beside it
would bypass them. Lanes are `cc`, `cod`, `agy`, `agyx`
(`agyx=N:MODEL` takes an ID from `agy models`), and `cop` (GitHub Copilot CLI
via `agents/copilot.toml`). A key may repeat with
different models, so one session holds several models of one CLI
(`cod=1:gpt-6-luna,cod=1:gpt-6.2-astra`). Kimi and Grok lanes are not part of NTM
swarms. The rest of this guide describes what the front door does and the
native commands for the exception below.

### Multiple-model spawning

Use one quoted `--agents 'KEY=N[:MODEL][#ROLE],...'` argument. Repeat a key
inside that list to choose different models of the same CLI. Each entry accepts
1-4 panes; the count applies to that entry, not the whole provider or swarm.

For example, this preview selects two models each for Claude, Codex, and Agy:

```bash
rtk ntm-swarm spawn model-preview --mode default --dry-run \
  --agents 'cc=1:claude-opus-5-5,cc=1:claude-sonnet-5-5,cod=1:gpt-6.2-sol,cod=1:gpt-6.1-terra,agyx=1:gemini-4-neon-high,agyx=1:gemini-4-hydrogen-xhigh'
```

Here `ntm-swarm` is the resolved front door. Substitute its absolute path if
the PATH link is absent. The explicit `--mode default` preserves native
approval behavior in this example. `--dry-run` creates no panes and does not
prove that a provider will accept a model. Follow the normal spawn workflow
for an authorized launch; do not infer launch permission from a preview request.

| Input | Current behavior | Correction |
| --- | --- | --- |
| `--agents 'cod=1:gpt-6.2-sol,cod=1:gpt-6.1-terra'` | Both entries survive and become separate native `--cod` flags | Use this form |
| `--agents cod=1:gpt-6.2-sol --agents cod=1:gpt-6.1-terra` | Only the last `--agents` value survives | Combine them into one list |
| `agy=1:gemini-4-hydrogen-xhigh` | Refused: native `agy` is pinned | Use registered `agyx=1:gemini-4-hydrogen-xhigh` |
| `cod=1:gpt-6.2-sol@high,cod=1:gpt-6.2-sol@xhigh` | Refused as the same key/model, despite different `@effort` | Use separately owned sessions when different efforts are required |
| `cod=1:gpt-6.2-sol,cod=1:gpt-6.2-sol` | Refused as a duplicate | Use `cod=2:gpt-6.2-sol` for identical lanes |

`#ROLE` also does not distinguish duplicate key/model pairs. Do not work around
the check with two aliases for one model or alternate effort punctuation; role
matching strips `@effort` too. Identify individual lanes by their recorded
slot or canonical `%N`, since a provider name alone becomes ambiguous.

Native NTM accepts repeated provider flags such as `--cc=1:opus --cc=1:sonnet`.
The front door constructs those flags from the single list. This does not make
repeated front-door `--agents` options additive, and it is not a reason to
bypass front-door ownership.

Checked on 2026-11-13 with NTM 1.38.0 and the repository's Bash/jq parser:
mixed-provider model lists passed parser and front-door previews; repeated
`--agents` dropped earlier entries; pinned `agy` and duplicate `@effort` pairs
were refused. These are parser/preview observations, not live model-response
or native skill-invocation evidence. Recheck current help and provider catalogs
when choosing models; model choices do not change approval settings globally.

## Naming, worktrees, and cleanup

One swarm, one front-door session. Names are derived, never invented per run:

| Thing | Convention | Example |
| --- | --- | --- |
| Swarm | short kebab-case task name | `trust-fix` |
| Session | `<project-slug>--<swarm>` (the front door's `spawn LABEL`) | `artagon-scripts--trust-fix` |
| Lane | `<cli>-<model-short>`, unique in the swarm | `codex-luna`, `claude-opus`, `agy-flash`, `agy-argon` |
| Slot | assigned by the front door (`codex_1`, `codex_2`, ...) | `codex_2` |
| Mail thread | `<swarm>-r<round>-<lane>` | `trust-fix-r2-codex-luna` |
| Round directory | `<scratch>/<swarm>/r<round>/`, where `<scratch>` is the git-ignored `scratch/ntm-swarm` | `scratch/ntm-swarm/trust-fix/r2/` |
| Native worktree | `<project>/.ntm/worktrees/<full-session>/<native-agent>` | `.ntm/worktrees/artagon-scripts--trust-fix/cod_1` |
| Native branch | `ntm/<full-session>/<native-agent>` from the pinned base | `ntm/artagon-scripts--trust-fix/cod_1` |

Isolation: review and plan-mode lanes share the main checkout read-only.
Implementation lanes share it too when the round's single-owner file table and
Agent Mail leases keep them apart. Give a lane its own worktree only when its
files overlap another edit lane's, or when it needs its own build or test
state. Opt in through `spawn LABEL --worktrees --dry-run`, then confirm that
plan through the front door. Do not manually allocate a checkout for a managed
native lane or reinterpret legacy `.ntm/wt/` paths as owned native workspaces.
Native keys (`cod_1`, `cc_1`) differ from front-door slots and model labels.

Read [native worktree prerequisites and limits](native-worktrees.md) first.
The committed-input mode requires reviewed source; project policy and a
manifest of regular committed skill/input resources are optional. It excludes only
classified non-input runtime state; unknown ignored source/configuration and
symlinked workspace paths remain refused. Committed resource links follow the
bounded resolution rules in that guide. It performs no cache/skill hydration. The native startup
barrier is pinned to the source-reviewed NTM 1.38.0 commit in that guide, not the
older general command checks above. Policy presence is not enforcement proof.

Native workspace recovery, cleanup and lease release currently refuse because
independent child/writer quiescence proof is not implemented. Preserve panes,
leases, branches, journals and results; do not bypass that refusal with native
cleanup or manual Git operations. These are checkpoint limits, not completed
lifecycle support.

### Close a round, reuse the lanes

A round ends; the swarm does not. Closing a round keeps the panes, mail names,
ownership record, and any worktree a later round needs, because a respawn costs
a CLI launch, registration, MCP start-up, and a full re-brief.

1. Stop the round's watcher once it prints `WATCH-END` (or after the lead
   accepts a timeout).
2. Write the round ledger with `jq` from the validated reports:
   `<scratch>/<swarm>/LEDGER.json`, one entry per round with each lane's
   verdict or status, finding IDs and severities, the dispositions (fixed in
   round N, accepted by the user, open), and the base commit. Lanes write nothing.
3. For shared-checkout sessions, release the round's leases (`release AGENT`) for lanes whose files change
   owner in the next round, and only for a lane whose `DONE` (or `STATUS
   state=idle step=partial`) arrived for this round. Idle is not proof: a pane
   can idle between steps. After an accepted timeout, stop the old worker with
   `recover SESSION --pane=%N` (or `cleanup`) before you release or reassign
   its files, so it cannot keep editing files that now have a new owner.
   This sequence does not apply to native workspaces: their recovery, release
   and cleanup refuse pending independent child/writer reconciliation. A DONE,
   idle pane or parent exit alone does not establish that evidence.
4. Check that the next round needs the same model, permission mode, and
   worktree for the lane. keep, compact, and clear change only the
   conversation; `recover` restarts the same saved launch. None of them
   changes a model, a mode, or a worktree. For shared-checkout sessions, end
   the swarm and spawn a new one with the new spec (one session holds one spec).
   Native workspace sessions retain their state: recovery, cleanup and lease
   release remain unavailable pending independent writer/child reconciliation;
   see [native workspace limits](native-worktrees.md). Then decide
   each compatible lane's context for the next round:
   - **keep**: the next round continues the same work (a fix round after its
     own review). Send the new prompt as is.
   - **compact**: a long session with useful history. Run
     `context SESSION %N compact` (Claude, Codex) and wait for the pane to idle.
   - **clear**: a new task or role. Run `context SESSION %N clear` (Claude
     `/clear`, Codex `/new`), then re-brief with `brief --events`.
   - **restart (shared checkout only)**: a CLI with no known command (Agy) or a wedged or confused
     pane: `recover SESSION --pane=%N` (same model and mode), then
     `register-agents --lead LEAD` (a relaunched pane gets a new slot and mail name) and
     a full `brief --events`.
   Compact or clear only at a round boundary, never while a lane works.
5. Start the next round in `r<N+1>/` with a fresh nonce per lane and a handoff
   block at the top of its task: the ledger path, the findings each lane owns,
   the base commit, the changed paths since the last round, and the unrun
   gates. The task carries state forward, so a cleared lane needs nothing else.

### End the swarm

For native workspace sessions, stop here and retain results: the front door
currently refuses cleanup/recovery/release until independent writer/child proof
is supported. No merge or removal interface is exposed. Never call native blanket
`worktrees clean`, force-remove checkouts, or delete branches to work around it.

For shared-checkout sessions, when the swarm ends or the user abandons it:

1. Read the result: every lane's `DONE` report is in the round directory and
   the ledger is written.
2. `cleanup SESSION`: it stops the owned panes first and then releases their
   leases, so no live worker loses a lease. Release leases by hand only for a
   lane you keep running.
3. Preserve any legacy or independently managed worktrees and branches for their
   owner's explicit reconciliation; this procedure does not establish ownership
   or authorize their merge/removal.
4. Delete round garbage only after accepted results and reconciliation: `*.json.rejected-*`, `*.json.unverified`,
   `<slug>-tmp/`, watcher cursors, and probe files. Keep the round tasks, the
   final reports, and the ledger until the change is committed, then delete
   the swarm directory.

Record the base commit SHA in the round task instead of copying `base<N>/`
snapshots; review diffs come from `git diff <base>`.

## Native exception

The front door covers several models per agent key and NTM 1.36-1.38's false
"busy" verdict for idle Agy, Kimi, and Codex prompts (`send` checks for a
settled screen at the input prompt). Never bypass an ownership, identity, or
dialog refusal (exit 3, or a reported dialog). Native commands are allowed only
for a request the front door cannot express, with the user's approval: run it
as a separate native session under its own ownership record from this guide,
register its panes in Agent Mail, and operate and clean up that session only
with native commands. Never run the front door's `cleanup` on it, and never add
its panes to the front door's record. Judge completion by the lane's `DONE`
report or a nonce reply, not by `wait`.

## Record identity before action

The front door keeps this record for its own sessions under its scratch
directory (`ownership.json`); never edit it by hand. Keep a record as below
yourself only for a native exception session.

Use ignored scratch approved for the run, private to the operator. If no
project scratch directory is supplied, create a private temporary directory
with a random `artagon-ntm-` prefix using the host's secure temporary directory
facility. Resolve its physical path, keep directory mode 0700 and
`ownership.json` mode 0600, and report that path to the coordinator. Retain it
through verification and handoff; temporary storage is not durable across
machine cleanup or restart. A resumed run requires the retained record.

Persist an ownership record before an operational mutation. Include:

- Random run ID, absolute canonical project path, purpose, lifecycle owner
  `ntm`, and the responsible coordinator/agent identity.
- Exact session name, tmux session ID and creation time, plus tmux server
  identity/epoch so recycled IDs cannot match a prior server.
- Canonical `%N` pane IDs, window mapping, role (`user`, `reviewer`, `worker`,
  or `smoke`), provider, observed process identity/start information, creation
  time, and the creation receipt that established ownership.
- Exact provider launcher (resolved executable and arguments) from the selected
  configuration and launch receipt, without secret values. If it cannot be
  verified without exposing credentials, block restart rather than recording them.
- Record creation/update times, authorized operation/scope, deadline, and
  sanitized evidence paths. Record prompt nonce and send time on dispatch.

For a new spawn, persist the random run ID, exact unused session name, project,
owner, requested roles, and creation intent before launching. Pane IDs do not
exist yet: mark them pending, then bind the actual newly created identities
immediately from the launch receipt and fresh status. Do not send, recover, or
clean up until that binding is persisted. If partial creation cannot be matched
unambiguously to the intent, stop and report orphan candidates without adopting
them. Never create a record retroactively to justify touching an existing pane.

Refresh `ntm status SESSION --json` immediately before each action and compare
with the record. Obtain missing server/session/process identity through scoped
read-only tmux metadata; if the installed interface cannot prove identity, stop.
Compare project, session identity/creation, server epoch, canonical pane,
provider, role, and process generation. A title, index, current directory, or
session name alone is insufficient. Resolve human selectors to exactly one
recorded `%N`; reject ambiguous, unrecorded, reused, or user/control targets
without dispatch. Do not silently choose the first match or use broad type
filters. This package's automated workflow excludes user panes.

The read-back is a guard, not an atomic lock. If topology or process identity
changes between preview and action, refresh and abort on a mismatch. Never
retry against a newly reused name. Only an authorized restart can advance the
record's process generation, with linked before/after evidence.

## Spawn

For a swarm, preview every mode through the front door:
`spawn LABEL --agents SPEC [--mode MODE] --dry-run`. If any lane resolves to
`yolo`, replace `--dry-run` with `--confirm PLAN` using the printed token.
For shared-checkout spawns with no `yolo` lanes, repeat the command without
`--dry-run` or `--confirm`. With `--worktrees`, every mode requires the
preview's `--confirm PLAN`. After launch, run `register-agents --lead LEAD`.
The native commands below are for an exception session only.

Resolve the selected config and absolute working project. Verify requested
providers using [setup](setup.md); omit models unless explicitly requested.
Select a unique unused session name and persist creation intent. Native
`spawn --help` supplies `--safety`, `--no-user`, `--no-hooks`,
`--no-cass-context`, and `--no-recovery` in the authoring baseline. The native
robot surface provides `--spawn-dir` to make the working project explicit.

For built-in providers, render a preview from the verified robot interface:

```text
ntm --config CONFIG --robot-spawn=SESSION --spawn-dir=PROJECT --spawn-cc=1 --spawn-cod=1 --spawn-agy=1 --spawn-no-user --spawn-safety --dry-run
```

Select only the requested providers; this example is not a default fan-out.
Do not assume a `--spawn-agyx` robot flag. Use the dynamically registered native
`ntm --config CONFIG spawn SESSION --agyx=1:MODEL --safety --no-user` interface
only after confirming how that selected config maps SESSION to the exact
project. If the mapping cannot be established without changing unrelated
config, report the missing capability. Do not pass a supposed `--dir` flag.

For a skill-level preview, returning an argument plan is sufficient; no NTM
spawn is required. Before a real launch, check effective hooks/context behavior
without dumping sensitive values and disable unrelated automatic work within
the verified command surface. Do not enable auto-assignment or auto-restart.
Bound launch execution with the calling tool's deadline. Persist resulting
identities, then perform the finite readiness check below. Missing readiness
leaves the provider failed; it is not repaired by a successful pane creation.

## Status and dispatch

Use scoped `ntm status SESSION --json` for state. Do not default to all-session
snapshots or unbounded watches. Return only selected project's recorded targets.
Raw pane text stays in private ignored scratch; promote only sanitized evidence.
For a continuous view of one round, use the front door's bounded
`scripts/ntm-swarm.sh watch` (see the event protocol guide). It scopes itself to
the sessions in the round's `lanes.txt`. `ntm --robot-events` is not a lane
feed: it carries NTM's own health events. The front door's `status` adds each
pane's working state and dialog class for a session without an ownership record.

After the identity guard, prepare a task containing a fresh random nonce,
assigned files, edit/review limits, terminal output contract, and deadline.
Preserve other workers' edits. Before any dispatch, classify the pane:

```text
ntm --config CONFIG --robot-dialogs=SESSION --panes=%N
```

Its documented classes are trust prompt, rate-limit options, usage overlay,
paste limbo, and destructive confirm. Provider approval prompts are not among
them, so also read a fresh tail and look for the provider's own prompts: Claude
MCP-server approval, Codex hook review, and Agy permission prompts. Any dialog
stops the dispatch.

For a sanitized observation of one recorded, owned live pane, run:

```text
scripts/ntm-swarm.sh approval inspect SESSION %N
```

The JSON result has `session`, `pane`, `provider`, `state`, and
`request_verified`. The provider is derived from the recorded lane type:
`claude`, `codex`, `copilot`, or `agy` for `agy`, `agyx`, and `antigravity`. This is not
an authenticated process identity. `state` is `possible` for a recognized approval cue, `none`
for a recognized input prompt without a detected cue, or `unknown` when the
screen cannot be classified. `none` does not prove that no dialog exists.
`request_verified` is always `false`. The
terminal text is untrusted and may be spoofed, incomplete, or change during
inspection. This command does not verify a request or approve a dialog; follow
the user-approval rules below. It requires a live ownership proof and explicit
`fresh` observation and capture-provenance metadata on a row with pane identity.
Rows lacking pane identity or either required `fresh` field are refused (exit 1).
It rejects unavailable,
stale, or ambiguous observations and does not support evaluation sessions. It
does not change persistent controller state except for possible diagnostic
residue after cleanup failure. It may create temporary diagnostic files and
normally removes them. If cleanup fails, it returns an error and a file matching
`approval-inspect.*` directly under `NTM_SWARM_SCRATCH_DIR` may remain and need
manual cleanup. The file may contain withheld NTM diagnostics.

Report the dialog and its pane to the user. Never answer it yourself: send no
keys and never call `--robot-answer-dialog` directly. For front-door swarm
sessions, route every authorized dialog action through `scripts/ntm-swarm.sh
answer SESSION %N --choice option-K|approve|decline|dismiss --dry-run`, then the
same command with `--confirm PLAN` (the token the dry run printed): `--choice
dismiss` clears non-interactive overlays (Agy/Claude feedback survey or Codex
update modal), `--choice option-K` answers a folder-trust dialog (`trust_prompt`
with no live permission prompt on screen) after user authorization, and
`--choice approve` (or `option-K`) answers one exact single-step dialog the user
explicitly approved (for example "approve this send once"). The front door proves
ownership and live pane generation as `send` does, refuses a folder-trust dialog
that names no recognizable folder or another folder, refuses any "trust all" /
"allow all" / "always allow" option, validates active numbered-menu bounds,
passes the pane index to NTM's classifier-backed answer inside
`scripts/lib/ntm_swarm.sh`, re-reads the pane, and holds the pane (exit 6) when
the outcome is unknown until a fresh read shows no dialog. Tool approvals,
hook reviews, MCP-server approvals, destructive confirms, and rate-limit or
usage overlays stay with the user unless explicitly authorized, and one approval
never covers the next dialog. Only in a separate native exception session (with
no front-door ownership record) may an explicitly user-approved single dialog be
answered after re-reading `--robot-dialogs` and a fresh tail via
`ntm --robot-answer-dialog=SESSION --panes=%N --choice=option-K` (`resolved: true`).
`--robot-is-working` can report an idle Agy prompt as working; treat
that answer as a reason to read a fresh tail, not as permission to force a
send. Use one canonical target per receipt:

```text
ntm --config CONFIG send SESSION --pane=%N --file=PROMPT --no-cass --no-cass-check --no-hooks --dry-run
```

Preview without dispatch. For authorized delivery, remove only `--dry-run`
after a new identity read-back. `PROMPT` is an exact approved, non-secret file;
do not attach unrelated context. Omitted selectors broadcast by default, so
never omit `--pane`. Do not use `--all`, `--broadcast`, type routing, or
`--include-user`. Record a delivery receipt and timestamp. Submission or echoed
input proves neither provider acceptance nor completion.

When a retry may be needed, record the nonce and a durable operation ID first,
put the nonce line at the top of `PROMPT`, and use the idempotent form. Preview
without the operation ID, then send with it after a new identity read-back:

```text
ntm --config CONFIG --robot-send=SESSION --pane=%N --msg-file=PROMPT --no-cass --dry-run
ntm --config CONFIG --robot-send=SESSION --pane=%N --msg-file=PROMPT --no-cass --op-id=OPID
ntm --config CONFIG --robot-send-receipt=OPID
```

`--no-cass` keeps CASS context out of the prompt, as in the native send. The
help does not say whether `--robot-send` runs command hooks, and CM memory
rules can be added when the config's `[memory] send_injection` is on; where
either matters, use the native send. An identical retry with the same `OPID`
replays the recorded outcome. After a lost reply, query the receipt first and
then, after at least 5 seconds, read a fresh tail. If the nonce appears after
the send time, the prompt was delivered; wait for it. A recorded success means
delivered. An absent receipt or a recorded failure does not prove that nothing
was typed: report the delivery state as unknown, with the receipt and tail
evidence, and leave the decision to resend to the user. Never resend on your
own, under the same or a new `OPID`.

## Finite wait and terminal proof

Use canonical selectors through the robot interface; native `wait --pane` is
integer-only in the inspected build. Example for one owned pane:

```text
ntm --config CONFIG --robot-wait=SESSION --panes=%N --wait-until=complete --timeout=30s --poll=2s --wait-exit-on-error
ntm --config CONFIG --robot-tail=SESSION --panes=%N --lines=80 --fresh
```

For launch/restart readiness, use the verified `--wait-until=agent_ready`
condition instead. `spawn --verify-boot` reported failure for agyx
panes that were at their prompt; confirm such a result with a fresh tail
before reporting the provider as failed. Fix an overall deadline before the
first wait; repeated 30-second slices must consume that same budget, never
reset it. After each slice run `--robot-dialogs` for the pane and read a fresh
tail for the provider approval prompts listed above: a robot wait can report
`complete` while the pane waits on an approval dialog, and that is `BLOCKED`,
not completion. Bound the tool
call too. A requested longer budget may use finite slices with progress reports.
On timeout, provider error, auth/approval prompt, malformed JSON, or tool
failure, stop and record the distinct cause and last sanitized observation.
Do not interpret an exit code using another subcommand's contract: inspect
the robot result and process exit together.

Require a response produced after this run's send time, attributable to the
selected pane/provider, containing the fresh nonce and the requested terminal
result. Pair it with a terminal/complete state and bounded fresh read-back.
Distinguish the provider's answer from an echoed prompt and old scrollback.
Idle, healthy, ready, a zero process exit, or a submission receipt alone cannot
prove successful work. A post-send transition requirement may miss a very fast
response; inspect fresh terminal evidence rather than retrying the prompt.
Report `COMPLETE`, `TIMEOUT`, `ERROR`, or `BLOCKED` with evidence; follow
[recovery](recovery.md) only when an authorized recovery is needed.
