# Protocol tools

The lead uses these tools to prepare assignments, retain lifecycle messages and
commit drafts, create source handoffs, and validate artifacts. Workers use the
local Bash composer below. Supply task and result data; let the tools derive
protocol identity and wire fields.

## Worker messages

Save the injected canonical assignment unchanged in an owned local FILE. Use
the injected coordinator and sequence (initially 1; the lead supplies corrections):

Before edits, capture the explicitly assigned source root matching the ownership
record. After the last edit, run final checks and capture again. Keep the JSON
files outside the measured scope:

```text
FRONT_DOOR provenance capture --assignment FILE --source-root DIR --phase start
FRONT_DOOR provenance capture --assignment FILE --source-root DIR --phase finish
```

Redirect each capture to its own owned file. For DONE, add
`--provenance-start START` and/or `--provenance-finish FINISH` for available
captures and `--source-root DIR` for the same explicit root. Retain capture
failures and diagnostics; omit unavailable captures and report missing evidence.
An unavailable check-to-source association is unknown. Associate a check with
a fingerprint only when the worker or existing verifier supplied that association;
the finish capture alone does not establish it. Missing evidence must not hide
a failed or blocked task.

```text
FRONT_DOOR compose-event --assignment FILE --report PAYLOAD --seq N --coordinator LEAD
FRONT_DOOR compose-event --assignment FILE --event EVENT --payload PAYLOAD --seq N --coordinator LEAD
```

The first form composes DONE. The typed form supports ACK, STATUS, BLOCKED,
CONTRACT, ISSUE, DONE and NACK. Supply the event's substantive payload, as shown
in the worker bootstrap and [event protocol](event-protocol.md). The Bash/jq
composer uses the installed schema validator and worker-local files. Select an
existing validator with `NTM_PROTOCOL_VALIDATOR_BIN`; the legacy
`AGENT_MAIL_VALIDATOR_BIN` override takes precedence for worker composition.
It prints native Mail arguments without
sending or persisting state. Save those exact bytes before sending; retry an
uncertain send once unchanged. A refusal means send nothing and preserve the
input and diagnostic for the lead.

## Run the front door

Resolve the front door as `ntm-swarm` describes and run:

```text
FRONT_DOOR protocol FAMILY --request REQUEST.json [--output OPERATION_DIR]
```

`FAMILY` is `prepare`, `compose`, `handoff`, or `validate`.
Check `FRONT_DOOR protocol --help`;
if an older PATH copy lacks this verb, try the packaged front door. Resolve
bundled scripts and resources from this skill's physical directory. If the CLI
is unavailable, report the missing capability to the lead. Do not reconstruct
wire fields to work around it. Missing prerequisites require explicit setup;
a failed call does not authorize an installation.

All four families retain artifacts and tool metadata. For a no-write preview,
inspect help/schemas or use the applicable legacy pure composer; do not create a
retained operation or report `mutations=none` after doing so.

Retained operations use Bash 3.2+, jq and installed check-jsonschema 0.39.0. Use the validator on
PATH or select its existing executable with `NTM_PROTOCOL_VALIDATOR_BIN`.
NTM lifecycle and configuration commands retain their existing Bash/jq
prerequisites. The exact 0.39.0 pin applies to retained operations; worker
composition preserves the existing Agent Mail validator-version contract.
No protocol call installs dependencies.

Read the request schema for the selected family:
[prepare](../assets/schemas/ntm-protocol-prepare-request.schema.json),
[compose](../assets/schemas/ntm-protocol-compose-request.schema.json),
[handoff](../assets/schemas/ntm-protocol-handoff-request.schema.json), or
[validate](../assets/schemas/ntm-protocol-validate-request.schema.json).
The default operation directory is `scratch/ntm-protocol/OPERATION_ID` relative
to the physical Git/worktree root. A relative request FILE is resolved from the
invocation directory; `-` reads stdin. The file must remain inside the physical
project. Preparation, artifact, source and output references are project-relative.
Run retained operations from the controller's primary checkout as the lead;
workers receive the canonical
assignment as injected data and compose locally. Tools retain their own
operation/conflict metadata.
For a native worktree handoff, the existing controller journal identifies the
worker checkout. Source checks and owned-path hashes use that bound checkout;
the lead can retain the handoff before merging the worker commit. An unrecorded
external worktree does not supply a valid source binding and is refused.
That metadata lives under `.ntm/protocol-retention`; it is separate from
controller records and canonical Mail state. Do not edit or remove it to bypass
a busy, incomplete or conflicting operation.

For example, after preparing `round-1` for the recorded selector `cod_1`, save
this substantive commit request as `commit.json` in the selected project:

```json
{
  "schema": "artagon-ntm-protocol-compose-request/v1",
  "operation_id": "commit-1",
  "preparation": "scratch/ntm-protocol/round-1",
  "agent": "cod_1",
  "kind": "commit",
  "subject": "feat(example): record the result"
}
```

Run `FRONT_DOOR protocol compose --request commit.json`. The draft derives its
Beads-Task trailer from the prepared task. To inspect the retained artifact,
use the validate request schema with its operation directory as `artifact` and
select `schema`, `identity`, `source` and/or `dispatch` as needed. Do not copy
the example's preparation reference or selector into a different context.

## Limits

Requests are limited to 1 MiB and depth 32; each array or object has at most
1,000 entries. Assignments retain
their 64 KiB limit and completed compact reports their 256 KiB limit.
Each helper phase has a 60-second deadline and 4 MiB
captured-output bound; artifacts and results are each capped at 4 MiB. Resource
capture allows at most 128 resources with plan limits capped at 1,000 entries
and 64 MiB per resource. Source digests allow 1,000 entries and
64 MiB; record and artifact captures keep their smaller domain limits. A retained operation
has at most 100 published files, each at most 4 MiB. A refusal does not
authorize splitting or changing a retained operation to bypass its contract.

## Use the result

| Family | Supply | Keep |
| --- | --- | --- |
| prepare | Selected session/lanes, round, coordinator and substantive task data | Retained preparation reference, assignment/prompt artifacts and dispatch arguments |
| compose | Preparation reference, selected agent and typed event data; or commit subject/body | Exact native Mail arguments or the task-bound commit draft |
| handoff | Preparation reference, source commits, owned paths, reported checks/reviews and target | Closed artifact and brief with observed and reported evidence distinguished |
| validate | Known artifact reference and requested checks | Separate schema, recorded-identity, source and recorded-dispatch results |

Preparation is prospective. Dispatch the returned prompt through the existing
front door only when authorized. Composition does not send Mail or commit;
perform those actions separately within the task's permissions. A handoff does
not accept work or close its Bead.

Treat `generated`, `retained`, `validated`, and `refused` as different outcomes.
Refusals return an allowlisted error class and field location. Known domain
reasons remain actionable; malformed or unknown backend diagnostics use a
fixed generic refusal. Raw backend output is never forwarded.

Check each proof dimension: `pass`, `fail`, `unknown`, or `not_checked`. Schema
validity is separate from current identity, source and dispatch agreement.
Neither a matching record nor a generated artifact proves delivery, acceptance,
runtime readiness, caller authentication or process quiescence.

## Retry without changing the request

Keep the operation ID, inputs, output location and returned artifacts. An
unchanged retry returns the retained bytes. Changed input under the same
operation is a conflict; stop and reconcile it. Incomplete or busy operations
do not authorize deleting state, taking over locks or regenerating identities.

For retained event composition, the collision claim is committed only after
materialized files and READY verify. Reading that operation also requires its
matching claim. A failure before claim publication leaves that operation
incomplete; a fresh operation may compose the event if no claim was committed.
Preserve incomplete state and report it to the lead.

For Mail, send the generated argument object unchanged through the assignment's
actual `send_message` tool. Follow the Agent Mail bounded retry rule: one
identical retry after an uncertain result, with no approval pending; then report
`delivery unknown` after another failure or an idempotency conflict. A new or
corrected event needs its own operation and validated sequence context. Never
edit `body_md`, timestamps, nonce, routing or event IDs by hand.

Use `sequence_basis` to reference the prior operation when required. A corrected
DONE references the corresponding lead-to-lane NACK; that NACK derives its
correction controls from the rejected DONE. Keep the two-correction budget;
do not supply raw sequence or correction-count overrides.

Worker `compose-event` accepts the canonical assignment produced by preparation
or an existing assignment. It does not create a retained operation or replace
the lead's artifact validation.
