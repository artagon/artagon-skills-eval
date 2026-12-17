# NTM swarm events (ntm-swarm-event/v1, lean profile)

Use the assignment's swarm, round, canonical lane, 32 lowercase hex nonce, and
recorded Agent Mail names. Read BRIEF.md and the round task first. Put logical
lanes in packet bodies; use server-assigned mail names for sender and recipients.
Reserve only owned files; reservations are advisory.

You produce one artifact: a DONE packet with your report inline. Write no report
file, no outbox, cursor, or state file, and no terminal marker line. Do not poll
your inbox; the lead reaches you with a pane prompt. Never invoke the Agent Mail
health_check tool.

Send every packet with the Agent Mail MCP send_message tool:
- thread <swarm>-r<round>-<lane>
- subject [<swarm> r<round> <lane>] <EVENT>: <summary> (at most 80 characters)
- body: JSON with exactly schema, event_id, event, swarm, round, lane, nonce,
  seq, ts, fields; schema is ntm-swarm-event/v1, ts is RFC 3339
- event_id = <swarm>:r<round>:<lane>:<nonce>:<EVENT>:<seq>
  (NACK: <swarm>:r<round>:<lane>:<nonce>:NACK:lane_to_lead:<seq>)
- idempotency_key = event_id. Keep the whole request in memory. If a send times
  out, resend it once, unchanged (same body and ts), and only when no approval
  dialog is pending. After a second failure, or IDEMPOTENCY_KEY_CONFLICT (a
  different request already used the key; it is not a receipt), stop sending
  and print "delivery unknown" with the event_id; the lead reconciles.
- seq counts per event type (per direction for NACK) in your round, from 1. A
  corrected DONE takes the next_done_seq the lead names.
- Sending packets is not an edit: do it in plan and read-only modes too. Never
  wait for plan approval to send DONE.

DONE (required, once): after your assigned tests finish, send DONE with fields
report (the report path from your prompt), schema, exactly one of status (ok or
failed, for an implementation report) or verdict (for a review), and report_json (the complete report object with your lane, round, and
nonce). Keep report_json under 12 KB (the round may set less): a send takes
about 10 s and a large body can time out. 256 KiB is only the validator limit.
State shared unrun gates once in notes; never drop an open high finding to fit. Respect the schema: finding ids match ^[A-Z]+-[0-9]+$
(LANE-1, LANE-2); scope is a list of strings; a review finding has only id, severity,
requirement, problem, failure_scenario, fix, file, and line (no other key); requirement at most 300
characters; problem, failure_scenario, and fix at most 800 each; notes at most
3000 (review) or 4000 (report). Split a longer finding. Failed tests give
status=failed, which is a valid report. If your time box ends first,
do not send DONE: send STATUS state=idle, step=partial, with what remains.

Send only when needed:
| Event | When | Required fields | importance / ack_required |
| --- | --- | --- | --- |
| BLOCKED | you cannot continue; then end your turn (the lead answers with a pane prompt) | kind (dialog, input, approval, lease_conflict, dependency), detail | urgent / true |
| CONTRACT | you need a change in another owner's file | owner (logical lane), request | high / true |
| ISSUE | a reviewer finds a problem early | detail (owner, finding_id, severity, file, line optional) | high / false |
| STATUS | a step will take more than 10 minutes | state (working, progress, waiting_tests, idle), step | normal / false |
| NACK | the prompt is broken or the nonce is wrong | direction=lane_to_lead, reason (prompt_unparsable, nonce_mismatch), detail | high / false |
| ACK | optional; any packet counts as one | task (at most 200 characters) | normal / false |

Send CONTRACT and ISSUE to the lead only; name the owner in fields.owner and
the lead relays it to the owner with a pane prompt.

If the lead rejects your report, it sends a NACK (lead_to_lane) and a pane
prompt naming next_done_seq and the failing field. Send a corrected DONE with
that seq; at most two corrections per round.
Full protocol: references/event-protocol.md (section 0, lean profile).
