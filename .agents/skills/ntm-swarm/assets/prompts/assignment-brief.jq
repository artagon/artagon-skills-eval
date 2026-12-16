# Pure renderer. Arguments and files are supplied by ntm_swarm::_assignment_brief.
# Keep the validation corpus aligned with assets/schemas/ntm-assignment.schema.json.
def require($ok; $message): if $ok then . else error("assignment: " + $message) end;
def exact($fields):
  if type == "object" then (keys | sort) == ($fields | sort) else false end;
def text($max):
  if type == "string" then length > 0 and length <= $max else false end;
def token: text(128) and test("^[A-Za-z0-9][A-Za-z0-9._-]*\\z");
def path:
  if text(512) then
    (startswith("/") | not) and (contains("\\") | not)
    and (test("[\u0000-\u001f]") | not)
    and (rtrimstr("/") | split("/") | all(. != "" and . != "." and . != ".."))
  else false end;
def strings($max; predicate):
  if type == "array" then length <= $max and all(.[]; predicate) else false end;
def request($a; $event; $fields):
  ($a.swarm + ":r" + ($a.round | tostring) + ":" + $a.lane + ":" + $a.nonce + ":" + $event + ":1") as $id
  | {
      project_key: $project, sender_name: $mail, to: [$lead],
      thread_id: $a.bead.id, subject: (("[" + $a.swarm + " r" + ($a.round | tostring) + " " + $a.lane + "] " + $event + ": " + $a.bead.id)[0:80]),
      body_md: ({schema: "ntm-swarm-event/v1", event_id: $id, event: $event,
        swarm: $a.swarm, round: $a.round, lane: $a.lane, nonce: $a.nonce,
        seq: 1, ts: "FIRST_SEND_RFC3339", fields: $fields} | tojson),
      idempotency_key: $id, importance: "normal", ack_required: false
    };

($assignment | require(length == 1; "expected one JSON document") | .[0])
| require(exact(["schema", "session", "run_id", "pane_id", "pane_started_at", "mail_name", "swarm", "round", "lane", "nonce", "bead", "source", "access", "scope", "checks", "task", "report"]); "unexpected or missing fields")
| require(.schema == "artagon-ntm-assignment/v1"; "unsupported schema")
| require(all(.session, .run_id, .swarm, .lane; token); "invalid session/run/swarm/lane")
| require((.round | type) == "number" and .round >= 1 and .round == (.round | floor); "round must be a positive integer")
| require((.nonce | type) == "string" and (.nonce | test("^[0-9a-f]{32}\\z")); "invalid nonce")
| require((.pane_id | type) == "string" and (.pane_id | test("^%[0-9]+\\z")); "invalid pane")
| require((.pane_started_at | text(100)); "invalid pane generation")
| require((.mail_name | type) == "string" and (.mail_name | test("^[A-Za-z][A-Za-z0-9_-]{0,63}\\z")); "invalid Mail name")
| require((.bead | exact(["id", "title", "updated_at"])); "invalid bead fields")
| require((.bead.id | text(128)) and (.bead.id | test("^[A-Za-z0-9][A-Za-z0-9._:-]*\\z"))
    and (.bead.title | text(300)) and (.bead.updated_at | text(100)); "invalid bead metadata")
| require((.source | exact(["revision", "snapshot_sha256"])); "invalid source fields")
| require((.source.revision | type) == "string" and (.source.revision | test("^([0-9a-f]{40}|[0-9a-f]{64})\\z"))
    and (.source.snapshot_sha256 | type) == "string" and (.source.snapshot_sha256 | test("^[0-9a-f]{64}\\z")); "invalid source digest")
| require(.access == "read-only" or .access == "edit"; "invalid access")
| require((.scope | strings(30; path)) and (.scope | length) > 0; "invalid scope")
| require((.checks | strings(20; text(400))) and (.task | text(8000)); "invalid checks/task")
| require((.report | exact(["schema", "path"])); "invalid report fields")
| require((.report.path | path) and (.report.path | endswith(".json"))
    and (.report.schema == "art-swarm-impl-report/v1" or .report.schema == "art-swarm-impl-review/v1"); "invalid report contract")
| . as $a
| ($record[0].agents | to_entries | map(.value | select(.pane_id == $pane))) as $workers
| require(($record | length) == 1 and ($workers | length) == 1; "worker identity is ambiguous")
| require($record[0].status == "running" and $workers[0].present == true;
    "worker binding is inactive")
| require(.session == $record[0].session and .run_id == $record[0].run_id
    and .pane_id == $pane and .mail_name == $mail and .mail_name == $workers[0].mail_name
    and .pane_started_at == $workers[0].pane_started_at; "worker identity is stale")
| require($thread == "" or $thread == .bead.id; "thread must equal the bead ID")
| (if .report.schema == "art-swarm-impl-review/v1" then
    {schema: .report.schema, lane, round, nonce, verdict: "NEEDS_FIX", scope,
      findings: [], notes: "UNRUN: replace this scaffold with observed results."}
   else
    {schema: .report.schema, lane, round, nonce, status: "failed", files: [],
      tests: {command: "UNRUN", passed: 0, failed: 0, skipped: 0},
      public_api_changes: [], contract_requests: [],
      open_issues: ["UNRUN: assigned work has not been verified."], notes: "UNRUN"}
   end) as $report
| {
    assignment: $a,
    completion_request: request($a; "DONE";
      ({report: $a.report.path, schema: $report.schema, report_json: $report}
       + if $report | has("verdict") then {verdict: $report.verdict} else {status: $report.status} end)),
    partial_request: request($a; "STATUS";
      {state: "idle", step: "partial", summary: "Replace with remaining work and the next required action."})
  }
