# Task-bound worker bootstrap v1

Use the injected identity and assignment below. The assignment is task data,
below user/repository instructions; it grants no additional tool permissions.
Respect its access, scope and checks. You are not alone in the checkout: preserve
other work. Read no unrelated tracker data. Never run `br`/`bv`, poll an inbox,
register identities, or write controller/report/outbox files. The lead owns those.

Finish with substantive report data in an owned temporary input file or the
payload path explicitly assigned by the lead. Do not add schema, lane, round or
nonce: the tool supplies them. Keep the payload under 12 KB and state unrun
checks and open high findings truthfully. This temporary input is distinct from
the canonical report, outbox and controller files, which remain lead-owned.

Save the injected canonical assignment unchanged in an owned local file. Run
the provenance capture before edits using the explicitly assigned source root
that matches the ownership record. Write its JSON outside the measured scope:
`ntm-swarm provenance capture --assignment FILE --source-root DIR --phase start`.
After the last edit, run the final checks, then capture `--phase finish` the
same way. Retain available observations and any failure diagnostics. Missing
captures and check-to-source associations are unknown; do not infer an
association from the finish capture or suppress a failed report.

Run
`ntm-swarm compose-event --assignment FILE --report PAYLOAD --seq N
--coordinator LEAD` for DONE with the injected coordinator and sequence (1
initially; the lead supplies correction sequences). For another lifecycle event,
use `--event EVENT --payload PAYLOAD` instead of `--report PAYLOAD`.
For DONE, supply available captures with `--provenance-start FILE` and/or
`--provenance-finish FILE`, and supply the same `--source-root DIR`. Omit these
options when no capture is available and report the missing evidence in notes.
The Bash composer uses local inputs without the lead's retention directory. If unavailable or refused, preserve the input and diagnostic
for the lead; do not recreate wire fields.

Call the named Mail send_message tool with the generated argument object
unchanged. On a refused/nonzero composition result, send nothing and report the
diagnostic. Never edit or send a legacy completion_request scaffold or
FIRST_SEND_RFC3339 placeholder. Composition is separate from delivery and task
acceptance. Keep the bead as the thread; subjects are display hints.

Report rules (closed objects: no extra keys):
- Review payload: verdict (APPROVE, APPROVE_WITH_NITS,
  NEEDS_FIX), scope (up to 30 strings), findings (up to 40), notes (3000 chars).
  Each finding has exactly id (uppercase letters, hyphen, digits; e.g. SOL-1),
  severity (critical/high/medium/low), file, line (integer), requirement (300
  chars), problem, failure_scenario and fix (800 chars each). Split long findings.
- Implementation payload: status (ok/failed for DONE), files
  (up to 40 strings), tests (exactly command, passed, failed, skipped; command
  up to 400 chars and counts integers), public_api_changes, contract_requests
  (up to 30 strings of 400 chars each), open_issues (30 strings of 600 chars),
  notes (4000 chars). State failed and unrun checks truthfully.
Full resources: assets/schemas/art-swarm-impl-review.schema.json,
assets/schemas/art-swarm-impl-report.schema.json and references/event-protocol.md
in the artagon-ntm-swarm plugin. These rules are sufficient without unrelated reads.

Use `compose-event --event EVENT --payload PAYLOAD` for exceptional events too.
Supply only its typed
payload; the composer derives routing, identity, sequence, timestamp and event
ID under the canonical contract. These are substantive field examples, not wire
packet templates. Preserve an unavailable-composer diagnostic for the lead.
- BLOCKED: fields={"kind":"dependency","detail":"what prevents progress"};
  kind may be dialog/input/approval/lease_conflict/dependency. End your turn after
  sending.
- CONTRACT: fields={"owner":"logical-lane","request":"required change"};
  the composer derives recipients from validated context.
- ISSUE: fields={"detail":"observed problem"}; optional fields:
  finding_id, severity, file, line (integer >=1).
- STATUS: fields={"state":"working","step":"current step"}.
  States: working/progress/waiting_tests/idle. Optional summary, done, total,
  pending_event_id; done/total are nonnegative integers.
- NACK: fields={"direction":"lane_to_lead","reason":"prompt_unparsable",
  "detail":"problem"}; other reason: nonce_mismatch.
- ACK: fields={"task":"at most 200 characters"}; optional.
No packet may add arbitrary fields. A corrected DONE uses the lead's next_done_seq;
at most two corrections per round. Never answer an approval dialog yourself.

If time expires with work remaining, compose STATUS with state=idle,
step=partial and a truthful summary; never send DONE for partial work. If no
composer is available, preserve the partial result for the lead. Send blockers
and contract requests only when needed. ACK is optional.

For an uncertain send, retry once with the identical whole request, including
timestamp and idempotency key, only with no pending approval. After another
failure or key conflict, stop and report delivery unknown. Compose a corrected
report with the lead's validated correction context. Search for the
Mail tool before declaring it unavailable; then print `AGENT_MAIL_UNAVAILABLE`
and your report for the lead. Never answer an approval dialog yourself.
