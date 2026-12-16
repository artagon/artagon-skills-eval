#!/usr/bin/env bash
# scripts/lib/ntm_swarm_state_record.sh: ownership-record subcommands of
# ntm_swarm_state.sh: init, set-status, verify-owner, bind, check-panes,
# check-empty-session, verify-composition, record-state, record-nonce,
# begin-stop, release-all, json-get, resolve, identities, mail-names,
# pane-mail-name, clear-mail-name.
#
# Each command keeps the state helper contract: its arguments, stdout, exit
# codes, record fields, and error texts. Source through ntm_swarm_state.sh;
# this file changes no shell option. Bash 3.2+ compatible.

if ! declare -F ntm_swarm_state::die >/dev/null 2>&1; then
  # shellcheck source=plugins/artagon-ntm-swarm/scripts/lib/ntm_swarm_state.sh
  source "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)/ntm_swarm_state.sh" || return 1
fi

# Exit code and payload of the last ntm_swarm_state::_verdict call.
_NTM_SWARM_STATE_CODE=""
_NTM_SWARM_STATE_PAYLOAD=""

# jq definitions used only by the record commands.
# shellcheck disable=SC2016  # jq source, not a shell expansion.
_NTM_SWARM_STATE_RECORD_JQ='
def get_or($k; $d): if type == "object" and has($k) then .[$k] else $d end;
def objects_only: if type == "object" then . else {} end;
def ownership_problem($agent):
  if $agent == null then "is not in the ownership record"
  elif ($agent.type | truthy) and .type != $agent.type then "changed type"
  elif ($agent.pane_started_at | type) != "string" or $agent.pane_started_at == ""
    or (.pane_started_at | type) != "string" or .pane_started_at == "" then "has no pane start time"
  elif $agent.pane_started_at != .pane_started_at then "is a different process generation"
  else null end;
def spec_key_types:
  {cc: ["claude", "cc"], cod: ["codex", "cod"], agy: ["agy", "antigravity"],
   agyx: ["agyx"], cop: ["copilot", "cop"]};
def pane_identity:
  if (.pane_started_at | type) == "string" and .pane_started_at != ""
  then [(.pane_id | pystr), .pane_started_at] | tojson else null end;
'

# ntm_swarm_state::_verdict INPUT PROGRAM [JQ_ARG...] — run PROGRAM (after the
# shared jq definitions, with -n so it reads INPUT through `input`). PROGRAM
# yields one "CODE<TAB>PAYLOAD" string; this sets _NTM_SWARM_STATE_CODE and
# _NTM_SWARM_STATE_PAYLOAD. Call it in the command's own shell, not in $(...).
ntm_swarm_state::_verdict() {
  local input="${1-}" program="${2-}" out
  shift 2 || ntm_swarm_state::die 1 "_verdict needs INPUT and PROGRAM"
  out="$(jq -n -r "$@" "${NTM_SWARM_STATE_JQ_LIB} ${_NTM_SWARM_STATE_RECORD_JQ} (${program}) + \".\"" \
    <<<"${input}")" || ntm_swarm_state::die 1 "cannot evaluate the ownership record"
  out="${out%.}"
  _NTM_SWARM_STATE_CODE="${out%%$'\t'*}"
  _NTM_SWARM_STATE_PAYLOAD="${out#*$'\t'}"
}

# ntm_swarm_state::_die_unless_ok — die with the last verdict unless its code is 0.
ntm_swarm_state::_die_unless_ok() {
  if [[ "${_NTM_SWARM_STATE_CODE}" != 0 ]]; then
    ntm_swarm_state::die "${_NTM_SWARM_STATE_CODE}" "${_NTM_SWARM_STATE_PAYLOAD}"
  fi
}

# ntm_swarm_state::_write_payload FILE — write the last verdict's payload
# (a record JSON) to FILE.
ntm_swarm_state::_write_payload() {
  printf '%s\n' "${_NTM_SWARM_STATE_PAYLOAD}" | ntm_swarm_state::write_record "${1-}" || exit "$?"
}

# ntm_swarm_state::_pgid_of PID — the process group of PID, or 0.
ntm_swarm_state::_pgid_of() {
  local pid="${1-}" pgid=""
  if [[ ! "${pid}" =~ ^[1-9][0-9]{0,9}$ ]]; then
    printf '0\n'
    return 0
  fi
  pgid="$(ps -o pgid= -p "${pid}" 2>/dev/null)" || pgid=""
  pgid="${pgid//[[:space:]]/}"
  if [[ ! "${pgid}" =~ ^[0-9]+$ ]]; then
    pgid=0
  fi
  printf '%s\n' "${pgid}"
}

# ntm_swarm_state::group_alive PGID — succeed when any process is in PGID.
ntm_swarm_state::group_alive() {
  local pgid="${1-}" groups line
  if [[ ! "${pgid}" =~ ^[1-9][0-9]{0,9}$ ]]; then
    return 1
  fi
  if kill -0 -- "-${pgid}" 2>/dev/null; then
    return 0
  fi
  # kill -0 also fails with EPERM for a group of another user's processes.
  groups="$(ps -A -o pgid= 2>/dev/null)" || return 1
  while IFS= read -r line; do
    if [[ "${line//[[:space:]]/}" == "${pgid}" ]]; then
      return 0
    fi
  done <<EOF
${groups}
EOF
  return 1
}

# ---------------------------------------------------------------------------
# Lifecycle
# ---------------------------------------------------------------------------

# Preserve an observation for every planned checkout, including failed native
# provisioning before any session exists. Never infer that a failed spawn left
# nothing behind; unknown paths and branches remain journaled.
ntm_swarm_state::cmd_workspace_observe() {
  local opt_file="" opt_phase="" workspace lane root key state generation observations='[]' rc=0
  ntm_swarm_state::parse_opts workspace-observe 'file! phase!' "$@"
  ntm_swarm_state::lock "${opt_file}" .lock
  workspace="$(ntm_workspace::load "${opt_file}")" || exit "$?"
  [[ "${workspace}" != null ]] || return 0
  while IFS= read -r lane; do
    root="$(printf '%s\n' "${lane}" | jq -r '.execution_root')"
    key="$(printf '%s\n' "${lane}" | jq -r '.native_key')"
    state=absent generation=''
    if [[ -e "${root}" || -L "${root}" ]]; then
      state=unknown
      if generation="$(ntm_workspace::verify_lane "${workspace}" "${lane}")"; then state=verified; fi
    fi
    observations="$(printf '%s\n' "${observations}" | jq -c --arg key "${key}" --arg state "${state}" \
      --arg generation "${generation}" '. + [{native_key:$key,state:$state,generation:$generation}]')" || exit 1
  done <<<"$(printf '%s\n' "${workspace}" | jq -c '.lanes[]')"
  if [[ "${opt_phase}" == bound ]] && ! printf '%s\n' "${observations}" | jq -e \
    'length > 0 and all(.[]; .state == "verified")' >/dev/null; then
    opt_phase=reconciliation_required
    rc=3
  fi
  printf '%s\n' "${workspace}" | jq --arg phase "${opt_phase}" --argjson observations "${observations}" \
    '.phase=$phase | .observations=$observations' \
    | ntm_swarm_state::write_record "$(ntm_workspace::file "${opt_file}")" || exit "$?"
  ntm_swarm_state::unlock "${opt_file}" .lock
  return "${rc}"
}

# Resolve the saved checkout and revalidate it for guard/recovery callers.
ntm_swarm_state::cmd_workspace_root() {
  local opt_file="" opt_pane="" workspace lane
  ntm_swarm_state::parse_opts workspace-root 'file! pane!' "$@"
  workspace="$(ntm_workspace::load "${opt_file}")" || exit "$?"
  if [[ "${workspace}" == null ]]; then jq -r '.project_root' "${opt_file}"; return; fi
  lane="$(printf '%s\n' "${workspace}" | jq -ce --arg pane "${opt_pane}" \
    '[.lanes[] | select(.pane_id == $pane)] | select(length == 1) | .[0]')" \
    || ntm_swarm_state::die 3 'pane has no unique saved execution root'
  ntm_workspace::verify_lane "${workspace}" "${lane}" >/dev/null || exit "$?"
  printf '%s\n' "${lane}" | jq -r '.execution_root'
}

ntm_swarm_state::cmd_workspace_guard() {
  local opt_file="" opt_identifier="" opt_path="" opt_table="" workspace agent pane root lane_root
  ntm_swarm_state::parse_opts workspace-guard 'file! identifier! path! table' "$@"
  workspace="$(ntm_workspace::load "${opt_file}")" || exit "$?"
  [[ "${workspace}" != null ]] || return 0
  agent="$(ntm_swarm_state::resolve_agent "${opt_file}" "${opt_identifier}" "${opt_table}")" || exit "$?"
  pane="$(printf '%s\n' "${agent}" | jq -er '.pane_id')" || exit 3
  lane_root="$(ntm_swarm_state::cmd_workspace_root --file "${opt_file}" --pane "${pane}")" || exit "$?"
  root="$(printf '%s\n' "${workspace}" | jq -r '.project_root')" || exit 3
  ntm_workspace::safe_path "${root}" "${opt_path}" || exit "$?"
  ntm_workspace::safe_path "${lane_root}" "${opt_path}"
}

ntm_swarm_state::cmd_workspace_launch() {
  local opt_file="" opt_pane="" opt_digest="" workspace
  ntm_swarm_state::parse_opts workspace-launch 'file! pane! digest!' "$@"
  [[ "${opt_digest}" =~ ^[0-9a-f]{64}$ ]] || exit 3
  ntm_swarm_state::lock "${opt_file}" .lock
  workspace="$(ntm_workspace::load "${opt_file}")" || exit "$?"
  printf '%s\n' "${workspace}" | jq --arg pane "${opt_pane}" --arg digest "${opt_digest}" \
    '(.lanes[] | select(.pane_id == $pane)).launch_sha256=$digest' \
    | ntm_swarm_state::write_record "$(ntm_workspace::file "${opt_file}")" || exit "$?"
  ntm_swarm_state::unlock "${opt_file}" .lock
}

# Journal before restart; unknown external outcomes cannot be replayed blindly.
# Completion only changes the named pane generation, never its execution root.
ntm_swarm_state::cmd_workspace_recovery() {
  local opt_file="" opt_pane="" opt_action="" workspace status phase key
  ntm_swarm_state::parse_opts workspace-recovery 'file! pane! action!' "$@"
  ntm_swarm_state::lock "${opt_file}" .lock
  workspace="$(ntm_workspace::load "${opt_file}")" || exit "$?"
  phase="$(printf '%s\n' "${workspace}" | jq -r '.phase')"
  case "${opt_action}" in
    begin)
      [[ "${phase}" == bound ]] || ntm_swarm_state::die 3 'prior workspace outcome needs reconciliation'
      # The controller has no attempt/generation-bound child lifecycle proof
      # yet. Neither a boolean nor parent exit establishes writer quiescence.
      ntm_swarm_state::die 3 'native recovery requires independent writer/child reconciliation; panes, work and leases retained'
      ;;
    complete)
      [[ "${phase}" == recovering ]] || exit 3
      printf '%s\n' "${workspace}" | jq -e --arg pane "${opt_pane}" '.recovery.pane_id == $pane' >/dev/null || exit 3
      status="$(ntm_swarm_state::read_json_stdin)" || exit 3
      printf '%s\n' "${status}" | jq -e --arg pane "${opt_pane}" \
        '[.panes[] | select(.pane_id == $pane and .type != "user")] | length == 1' >/dev/null \
        || ntm_swarm_state::die 3 'recovered pane is absent or ambiguous; retain recovery state'
      key="$(printf '%s\n' "${workspace}" | jq -er --arg pane "${opt_pane}" \
        '[.lanes[] | select(.pane_id == $pane)] | select(length == 1) | .[0].native_key')" || exit 3
      workspace="$(printf '%s\n' "${workspace}" | jq -c --arg pane "${opt_pane}" \
        '.lanes |= map(if .pane_id == $pane then del(.pane_id,.pane_started_at) else . end)')" || exit 1
      workspace="$(ntm_workspace::observe "${opt_file}" "${status}" "${workspace}")" || exit "$?"
      printf '%s\n' "${workspace}" | jq -e --arg key "${key}" --arg pane "${opt_pane}" \
        '.lanes[] | select(.native_key == $key) | .pane_id == $pane' >/dev/null || exit 3
      workspace="$(printf '%s\n' "${workspace}" | jq -c '.phase="bound" | .recovery=null')" || exit 1
      ;;
    *) ntm_swarm_state::die 3 'unknown workspace recovery action' ;;
  esac
  printf '%s\n' "${workspace}" | ntm_swarm_state::write_record "$(ntm_workspace::file "${opt_file}")" || exit "$?"
  ntm_swarm_state::unlock "${opt_file}" .lock
}

# init: create the record in state "spawning" and print its run id. A record
# may be replaced only when stopped, or spawn_failed without mail identities.
ntm_swarm_state::cmd_init() {
  local opt_file="" opt_session="" opt_project_root="" opt_project_key=""
  local opt_purpose="remediation" opt_agents_spec="${NTM_SWARM_STATE_DEFAULT_AGENTS_SPEC}"
  local opt_expected_panes="" opt_owner_pid=0 opt_workspace_plan='null'
  local opt_entries_json="" opt_persona_generation="" opt_persona_snapshot_root="" opt_lanes_file=""
  local expected owner_pid previous spec pgid run_id random now entries_json workspace_digest=''
  ntm_swarm_state::parse_opts init \
    "file! session! project-root! project-key! purpose agents-spec expected-panes! owner-pid workspace-plan entries-json persona-generation persona-snapshot-root lanes-file" "$@"
  expected="$(ntm_swarm_state::parse_int expected-panes "${opt_expected_panes}")" || exit "$?"
  owner_pid="$(ntm_swarm_state::parse_int owner-pid "${opt_owner_pid}")" || exit "$?"
  ntm_swarm_state::validate_session "${opt_session}"
  if [[ -n "${opt_persona_generation}" && ! "${opt_persona_generation}" =~ ^[0-9a-f]{64}$ ]]; then
    ntm_swarm_state::die 1 "invalid persona-generation digest"
  fi
  if [[ "${opt_workspace_plan}" != null ]]; then
    printf '%s\n' "${opt_workspace_plan}" | jq -e --arg session "${opt_session}" --arg root "${opt_project_root}" \
      '.schema == "ntm-swarm-workspaces/v1" and .mode == "native" and .session == $session
       and .project_root == $root and .project_key == $root and (.base_sha | test("^[0-9a-f]{40,64}$"))' >/dev/null \
      || ntm_swarm_state::die 3 'invalid workspace plan'
    workspace_digest="$(printf '%s\n' "${opt_workspace_plan}" | ntm_workspace::plan_digest)" || exit "$?"
  fi
  ntm_swarm_state::lock "${opt_file}" .lifecycle
  ntm_swarm_state::lock "${opt_file}" .lock
  if [[ -e "${opt_file}" ]]; then
    ntm_swarm_state::load_record_var "${opt_file}"
    previous="${_NTM_SWARM_STATE_RECORD}"
    # shellcheck disable=SC2016  # jq program, not a shell expansion.
    ntm_swarm_state::_verdict "${previous}" '
      input
      | .status as $s
      | if .workspace_mode == "native" then
          "3\tnative workspace journal already exists; reconcile it without replacing retained state"
        elif (["stopped", "spawn_failed"] | any(.[]; . == $s) | not) then
          "3\tsession \($session) has an ownership record in state \($s | pystr); run cleanup first"
        elif $s != "stopped" and ([agents_of[] | objects_only | select(.mail_name | truthy)] | length) > 0 then
          "3\tsession \($session) has unreleased agents; run cleanup first"
        else "0\t" end' --arg session "${opt_session}"
    ntm_swarm_state::_die_unless_ok
  fi
  # Clear any stale per-pane launch-env cache from a prior stopped/failed run.
  ntm_swarm_state::_parent "${opt_file}"
  if [[ -d "${_NTM_SWARM_STATE_PARENT}/launch-env" && ! -L "${_NTM_SWARM_STATE_PARENT}/launch-env" ]]; then
    rm -rf -- "${_NTM_SWARM_STATE_PARENT}/launch-env"
  fi
  if [[ -n "${opt_entries_json}" ]]; then
    printf '%s\n' "${opt_entries_json}" | jq -e 'type == "array"' >/dev/null 2>&1 \
      || ntm_swarm_state::die 1 "entries-json must be a JSON array"
    entries_json="${opt_entries_json}"
    spec="${opt_agents_spec}"
  else
    spec="$(ntm_swarm_state::canonical_agents_spec "${opt_agents_spec}")" || exit "$?"
    # Each entry's role and persona digest, so bind gives every pane its role.
    entries_json="$(ntm_swarm_state::agents_entries_json "${opt_agents_spec}")" || exit "$?"
  fi
  pgid="$(ntm_swarm_state::_pgid_of "${owner_pid}")"
  random="$(ntm_swarm_state::random_hex 4)" || ntm_swarm_state::die 1 "cannot read random bytes"
  run_id="run-$(date +%s)-${random}"
  ntm_swarm_state::now_var
  now="${_NTM_SWARM_STATE_NOW}"
  # shellcheck disable=SC2016  # jq program, not a shell expansion.
  jq -n --arg schema "${NTM_SWARM_STATE_SCHEMA}" --arg run_id "${run_id}" --arg session "${opt_session}" \
    --arg project_root "${opt_project_root}" --arg project_key "${opt_project_key}" \
    --arg purpose "${opt_purpose}" --arg spec "${spec}" --argjson expected "${expected}" \
    --argjson pid "${owner_pid}" --argjson pgid "${pgid}" --arg now "${now}" --argjson entries "${entries_json}" \
    --argjson workspace "${opt_workspace_plan}" --arg workspace_digest "${workspace_digest}" \
    --arg persona_gen "${opt_persona_generation}" --arg persona_root "${opt_persona_snapshot_root}" \
    --arg lanes_file "${opt_lanes_file}" '
    {schema: $schema, run_id: $run_id, session: $session, project_root: $project_root,
     project_key: $project_key, purpose: $purpose, lifecycle_owner: "ntm-swarm",
     agents_spec: $spec, agents_entries: $entries, expected_panes: $expected, spawner_pid: $pid, spawner_pgid: $pgid,
     created_at: $now, status: "spawning", agents: {}}
     + (if $persona_gen == "" then {} else {persona_generation: $persona_gen, persona_snapshot_root: $persona_root} end)
     + (if $lanes_file == "" then {} else {lanes_file: $lanes_file} end)
     + (if $workspace == null then {} else {workspace_mode:"native",workspace_plan_sha256:$workspace_digest} end)' \
    | ntm_swarm_state::write_record "${opt_file}" || exit "$?"
  if [[ "${opt_workspace_plan}" != null ]]; then
    printf '%s\n' "${opt_workspace_plan}" | jq --arg run "${run_id}" --arg now "${now}" \
      '. + {run_id:$run,phase:"provisioning",created_at:$now,observations:[],writers:"unreconciled"}' \
      | ntm_swarm_state::write_record "$(ntm_workspace::file "${opt_file}")" || exit "$?"
  fi
  ntm_swarm_state::unlock "${opt_file}" .lock
  ntm_swarm_state::unlock "${opt_file}" .lifecycle
  printf '%s\n' "${run_id}"
}

# set-status: set status (and status_at); --only-from lists the statuses the
# record may be in (exit 3 otherwise).
ntm_swarm_state::cmd_set_status() {
  local opt_file="" opt_status="" opt_only_from="" record now
  ntm_swarm_state::parse_opts set-status "file! status! only-from" "$@"
  ntm_swarm_state::lock "${opt_file}" .lock
  ntm_swarm_state::load_record_var "${opt_file}"
  record="${_NTM_SWARM_STATE_RECORD}"
  ntm_swarm_state::now_var
  now="${_NTM_SWARM_STATE_NOW}"
  # shellcheck disable=SC2016  # jq program, not a shell expansion.
  ntm_swarm_state::_verdict "${record}" '
    input
    | ($only | split(",") | map(select(length > 0))) as $allowed
    | .status as $s
    | if ($allowed | length) > 0 and (any($allowed[]; . == $s) | not) then
        "3\tstatus is \($s | pystr), expected one of \($allowed | join(", "))"
      else "0\t" + (.status = $status | .status_at = $now | tojson) end' \
    --arg status "${opt_status}" --arg only "${opt_only_from}" --arg now "${now}"
  ntm_swarm_state::_die_unless_ok
  ntm_swarm_state::_write_payload "${opt_file}"
  ntm_swarm_state::unlock "${opt_file}" .lock
}

# verify-owner: print the status of a record that belongs to this project
# root and session (exact strings); exit 3 otherwise.
ntm_swarm_state::cmd_verify_owner() {
  local opt_file="" opt_project_root="" opt_session="" record
  ntm_swarm_state::parse_opts verify-owner "file! project-root! session!" "$@"
  ntm_swarm_state::load_record_var "${opt_file}"
  record="${_NTM_SWARM_STATE_RECORD}"
  # shellcheck disable=SC2016  # jq program, not a shell expansion.
  ntm_swarm_state::_verdict "${record}" '
    input
    | if .project_root != $root then "3\townership record belongs to a different project root"
      elif .session != $session then "3\townership record belongs to a different session"
      else "0\t" + (if has("status") then .status | pystr else "unknown" end) end' \
    --arg root "${opt_project_root}" --arg session "${opt_session}"
  ntm_swarm_state::_die_unless_ok
  printf '%s\n' "${_NTM_SWARM_STATE_PAYLOAD}"
}

# record-state: print "RUN_ID STATUS" so cleanup can snapshot the run.
ntm_swarm_state::cmd_record_state() {
  local opt_file="" record
  ntm_swarm_state::parse_opts record-state "file!" "$@"
  ntm_swarm_state::load_record_var "${opt_file}"
  record="${_NTM_SWARM_STATE_RECORD}"
  ntm_swarm_state::_verdict "${record}" '
    input
    | "0\t" + (if has("run_id") then .run_id | pystr else "" end)
      + " " + (if has("status") then .status | pystr else "" end)'
  printf '%s\n' "${_NTM_SWARM_STATE_PAYLOAD}"
}

# begin-stop: mark the record "stopping" under the lifecycle lock, only when
# it is still the snapshotted run and status and no spawn of it is alive.
ntm_swarm_state::cmd_begin_stop() {
  local opt_file="" opt_run_id="" opt_expect_status="" record now pid pgid spawner=""
  ntm_swarm_state::parse_opts begin-stop "file! run-id! expect-status!" "$@"
  ntm_swarm_state::lock "${opt_file}" .lifecycle
  ntm_swarm_state::lock "${opt_file}" .lock
  ntm_swarm_state::load_record_var "${opt_file}"
  record="${_NTM_SWARM_STATE_RECORD}"
  # shellcheck disable=SC2016  # jq program, not a shell expansion.
  ntm_swarm_state::_verdict "${record}" '
    def proc_id: if type == "number" and . == floor and . > 0 then tostring else "0" end;
    input
    | if .run_id != $run_id or .status != $expect then
        "3\townership record changed during cleanup (now run \(.run_id | pystr) in state \(.status | pystr)); refusing; rerun cleanup"
      elif .status == "spawning" then "0\t" + (.spawner_pid | proc_id) + " " + (.spawner_pgid | proc_id)
      else "0\t0 0" end' \
    --arg run_id "${opt_run_id}" --arg expect "${opt_expect_status}"
  ntm_swarm_state::_die_unless_ok
  pid="${_NTM_SWARM_STATE_PAYLOAD%% *}"
  pgid="${_NTM_SWARM_STATE_PAYLOAD#* }"
  if ntm_swarm_state::pid_alive "${pid}"; then
    spawner="pid ${pid}"
  elif ntm_swarm_state::group_alive "${pgid}"; then
    spawner="process group ${pgid}"
  fi
  if [[ -n "${spawner}" ]]; then
    ntm_swarm_state::die 3 "a spawn of this session (${spawner}) is still running; rerun cleanup after it ends"
  fi
  ntm_swarm_state::now_var
  now="${_NTM_SWARM_STATE_NOW}"
  # shellcheck disable=SC2016  # jq program, not a shell expansion.
  ntm_swarm_state::_verdict "${record}" 'input | "0\t" + (.status = "stopping" | .status_at = $now | tojson)' \
    --arg now "${now}"
  ntm_swarm_state::_write_payload "${opt_file}"
  ntm_swarm_state::unlock "${opt_file}" .lock
  ntm_swarm_state::unlock "${opt_file}" .lifecycle
}

# release-all: release every recorded identity's leases, then write
# "stopped" or "lease_release_failed". The record must be "stopping". The
# Agent Mail work (lifecycle lock, transport, final status) is the mail
# domain's ntm_swarm_state::am_release_all; it re-checks the status locked.
ntm_swarm_state::cmd_release_all() {
  local opt_file="" record
  ntm_swarm_state::parse_opts release-all "file!" "$@"
  ntm_swarm_state::load_record_var "${opt_file}"
  record="${_NTM_SWARM_STATE_RECORD}"
  ntm_swarm_state::_verdict "${record}" '
    input
    | if .status != "stopping" then
        "3\trecord is \(.status | pystr), not stopping; refusing release-all"
      else "0\t" end'
  ntm_swarm_state::_die_unless_ok
  if ! declare -F ntm_swarm_state::am_release_all >/dev/null 2>&1; then
    ntm_swarm_state::die 1 "Agent Mail functions are unavailable (ntm_swarm_state_mail.sh is missing)"
  fi
  ntm_swarm_state::am_release_all --file "${opt_file}"
}

# ---------------------------------------------------------------------------
# Binding and pane proofs
# ---------------------------------------------------------------------------

# bind: map the panes of `ntm status --json` (stdin) to agent slots, keeping a
# slot (and its mail identity) for a pane with the same id and start time;
# print the number of present agents.
ntm_swarm_state::cmd_bind() {
  local opt_file="" opt_table="" status table record workdir root count workspace
  ntm_swarm_state::parse_opts bind "file! table" "$@"
  status="$(ntm_swarm_state::read_json_stdin)" \
    || ntm_swarm_state::die 1 "ntm status output is not valid JSON"
  table="$(ntm_swarm_state::table_json "${opt_table}")" || exit "$?"
  ntm_swarm_state::lock "${opt_file}" .lock
  ntm_swarm_state::load_record_var "${opt_file}"
  record="${_NTM_SWARM_STATE_RECORD}"
  # shellcheck disable=SC2016  # jq program, not a shell expansion.
  ntm_swarm_state::_verdict "${record}"$'\n'"${status}" '
    input as $rec | input as $status
    | if ($status | type) != "object" then "1\tntm status output is not valid JSON"
      elif ($status.session | truthy) and $status.session != $rec.session then
        "3\tntm status is for a different session"
      elif ($status.working_directory | type) != "string" or $status.working_directory == "" then
        "3\tntm status did not report the session working directory; refusing to bind"
      else "0\t" + $status.working_directory end'
  ntm_swarm_state::_die_unless_ok
  workdir="${_NTM_SWARM_STATE_PAYLOAD}"
  ntm_swarm_state::now_var
  root="$(ntm_swarm_state::json_raw "${record}" \
    'if (.project_root | type) == "string" then .project_root else "" end')" \
    || ntm_swarm_state::die 1 "cannot read the record project root"
  if ! ntm_swarm_state::same_realpath "${workdir}" "${root}"; then
    ntm_swarm_state::die 3 "NTM session runs outside this project root; refusing to bind"
  fi
  workspace="$(ntm_workspace::observe "${opt_file}" "${status}")" \
    || ntm_swarm_state::die 3 'per-pane workspace proof failed; retaining journal and checkouts'
  # shellcheck disable=SC2016  # jq program, not a shell expansion.
  ntm_swarm_state::_verdict "${record}"$'\n'"${status}" '
    input as $rec | input as $status
    | ($rec | agents_of) as $old
    | ($status | get_or("panes"; []) | if type == "array" then . else [] end
       | map(select(type == "object" and (.pane_id | truthy)))
       | sort_by([get_or("window_index"; 0), get_or("index"; 0)])) as $panes
    | (reduce ($old | to_entries[]) as $e ({};
        ($e.value | objects_only) as $prev
        | ($prev | if (.pane_id | truthy) then pane_identity else null end) as $key
        | if $key == null or has($key) then . else .[$key] = {slot: $e.key, prev: $prev} end
      )) as $by_identity
    # Slots a live pane keeps; the others can pass their role to a fresh slot.
    | [$panes[] | pane_identity | select(. != null) | $by_identity[.] | select(. != null) | .slot] as $matched_slots
    | ($rec.agents_entries // [] | if type == "array" then . else [] end) as $entries
    | spec_key_types as $key_types
    | reduce $panes[] as $pane (
        {agents: {}, reserved: ($old | with_entries(.value = true)), used: {}, inherited: {}};
        ($pane.type | if truthy then pystr else "unknown" end) as $ptype
        | if $ptype == "user" then .
          else
            ($pane | pane_identity) as $identity
            | (if $identity == null then null else $by_identity[$identity] end) as $matched
            | . as $st
            | (if $matched != null and ($st.used[$matched.slot] | not) then
                 {slot: $matched.slot, prev: $matched.prev, fresh: false}
               else
                 {slot: first(range(1; infinite) | "\($ptype)_\(.)"
                              | select(($st.reserved[.] | not) and ($st.used[.] | not))),
                  prev: {}, fresh: true}
               end) as $pick
            | (if $pick.fresh then .reserved[$pick.slot] = true else . end)
            | .used[$pick.slot] = true
            | ($ptype | table_normalize($table)) as $cli
            | (if ($pane.variant | truthy) then {model: ($pane.variant | pystr), source: "requested"}
               # Built-in agy reports a stale context_model. Use the identity
               # table default so its model also stays stable across relaunches.
               elif $ptype != "agy" and ($pane.context_model | truthy) then
                 {model: ($pane.context_model | pystr), source: "ntm-reported"}
               else {model: ($table.clis[$cli][0] // "default"), source: "default"} end) as $ms
            # A fresh slot that replaces a pane of the same type and model (a
            # relaunched pane) inherits the role and persona of that slot.
            | (if $pick.fresh then
                 first($old | to_entries[] | . as $e
                   | select(($st.used[$e.key] | not) and (any($matched_slots[]; . == $e.key) | not)
                       and ($st.inherited[$e.key] | not))
                   | select((.value | objects_only | .type) == $ptype
                       and (.value | objects_only | .model) == $ms.model
                       and ((.value | objects_only | .role) | truthy))) // null
               else null end) as $heir
            | (if $heir != null then .inherited[$heir.key] = true else . end)
            # Otherwise the spec entry for this pane type and model gives the role.
            | ($ms.model | sub("@.*$"; "")) as $base_model
            | ([$entries[] | select(.key as $k | any($key_types[$k][]?; . == $ptype))]) as $by_type
            | (first($by_type[] | select(.model != "" and (.model == $ms.model or (.model | sub("@.*$"; "")) == $base_model)))
               // first($by_type[] | select(.model == ""))
               // (if ($by_type | length) == 1 and $ms.source != "requested" then $by_type[0] else null end)) as $entry
            | (if ($pick.prev.role | truthy) then
                 {role: $pick.prev.role,
                  persona_sha256: ($pick.prev.persona_sha256 // ""),
                  persona_generation: ($pick.prev.persona_generation // ""),
                  persona_refs: ($pick.prev.persona_refs // []),
                  persona_delivery: ($pick.prev.persona_delivery // "brief")}
               elif $heir != null then
                 {role: $heir.value.role,
                  persona_sha256: ($heir.value.persona_sha256 // ""),
                  persona_generation: ($heir.value.persona_generation // ""),
                  persona_refs: ($heir.value.persona_refs // []),
                  persona_delivery: ($heir.value.persona_delivery // "brief")}
               elif $entry != null and ($entry.role | truthy) then
                 {role: $entry.role,
                  persona_sha256: ($entry.persona_sha256 // ""),
                  persona_generation: ($entry.persona_generation // ($rec.persona_generation // "")),
                  persona_refs: ($entry.persona_refs // ["plugin:" + $entry.role]),
                  persona_delivery: ($entry.persona_delivery // (if ($cli | IN("claude-code", "codex-cli")) then "launch+brief" else "brief" end))}
               else
                 {role: ($table.clis[$cli][1] // "participant"),
                  persona_sha256: "",
                  persona_generation: "",
                  persona_refs: [],
                  persona_delivery: "brief"}
               end)
              as $persona
            | $persona.role as $role
            | encode_identity($cli; $ms.model; $role) as $id
            | .agents[$pick.slot] = (($pick.prev + {
                  slot: $pick.slot, type: $ptype, cli: $cli, model: $ms.model,
                  model_source: $ms.source, role: $role, urn: $id.urn, slug: $id.slug,
                  persona_sha256: $persona.persona_sha256,
                  persona_generation: $persona.persona_generation,
                  persona_refs: $persona.persona_refs,
                  persona_delivery: $persona.persona_delivery,
                  pane_id: $pane.pane_id, pane_index: ($pane | get_or("index"; 0)),
                  pane_started_at: ($pane | get_or("pane_started_at"; "")),
                  title: ($pane | get_or("title"; "")), present: true})
                | if has("mail_name") then . else .mail_name = "" end)
          end)
    | . as $st
    | ([$st.agents[] | select(.pane_id | truthy) | .pane_id]) as $live
    | (reduce ($old | to_entries[]) as $e ($st.agents;
        if $st.used[$e.key] then .
        else
          (($e.value | objects_only) + {present: false}
           | if has("pane_id") and (.pane_id as $p | any($live[]; . == $p)) then
               .retired_pane_id = .pane_id | del(.pane_id)
             else . end) as $gone
          | .[$e.key] = $gone
        end)) as $agents
    | "0\t" + ([$agents[] | select(.present | truthy)] | length | tostring)
      + "\t" + ($rec + {agents: $agents, bound_at: $now} | tojson)' \
    --argjson table "${table}" --arg now "${_NTM_SWARM_STATE_NOW}"
  ntm_swarm_state::_die_unless_ok
  count="${_NTM_SWARM_STATE_PAYLOAD%%$'\t'*}"
  _NTM_SWARM_STATE_PAYLOAD="${_NTM_SWARM_STATE_PAYLOAD#*$'\t'}"
  ntm_swarm_state::_write_payload "${opt_file}"
  if [[ "${workspace}" != null ]]; then
    printf '%s\n' "${workspace}" | ntm_swarm_state::write_record "$(ntm_workspace::file "${opt_file}")" || exit "$?"
  fi
  ntm_swarm_state::unlock "${opt_file}" .lock
  printf '%s\n' "${count}"
}

# check-panes: prove every live pane (stdin: ntm status) is a recorded pane of
# the same type and start time; print the proven pane ids, comma-separated.
ntm_swarm_state::cmd_check_panes() {
  local opt_file="" opt_session="" opt_project_root="" record status workdir missing
  ntm_swarm_state::parse_opts check-panes "file! session project-root" "$@"
  ntm_swarm_state::load_record_var "${opt_file}"
  record="${_NTM_SWARM_STATE_RECORD}"
  status="$(ntm_swarm_state::read_json_stdin)" \
    || ntm_swarm_state::die 1 "ntm status output is not valid JSON"
  ntm_workspace::observe "${opt_file}" "${status}" >/dev/null \
    || ntm_swarm_state::die 3 'per-pane workspace proof failed'
  # shellcheck disable=SC2016  # jq program, not a shell expansion.
  ntm_swarm_state::_verdict "${status}" '
    input
    | if type != "object" then "1\tntm status output is not valid JSON"
      elif $session != "" and .session != $session then "3\tntm status is for a different session"
      elif (.working_directory | type) != "string" then "0\tNOT-A-STRING"
      else "0\t." + .working_directory end' --arg session "${opt_session}"
  ntm_swarm_state::_die_unless_ok
  if [[ -n "${opt_project_root}" ]]; then
    workdir="${_NTM_SWARM_STATE_PAYLOAD}"
    if [[ "${workdir}" != .* ]] || ! ntm_swarm_state::same_realpath "${workdir#.}" "${opt_project_root}"; then
      ntm_swarm_state::die 3 "NTM session working directory does not match the project root"
    fi
  fi
  # shellcheck disable=SC2016  # jq program, not a shell expansion.
  ntm_swarm_state::_verdict "${record}"$'\n'"${status}" '
    input as $rec | input as $status
    | [$rec | agents_of[] | objects_only | select(.pane_id | truthy) | [.pane_id, .]] as $recorded
    | [$status | get_or("panes"; []) | if type == "array" then .[] else empty end
       | select(type == "object")] as $live
    | if ($recorded | length) == 0 then
        "3\townership record has no bound panes; cannot prove the live session is ours"
      elif ($live | length) == 0 then "3\tlive session reports no panes; refusing"
      else
        first(($live[] | . as $pane
               | ($pane.pane_id) as $id
               | ([$recorded[] | select(.[0] == $id)] | last | if . == null then null else .[1] end) as $agent
               | ($pane | ownership_problem($agent))
               | select(. != null)
               | "3\tlive pane \($id | pystr) \(.); refusing"),
              ([$live[] | .pane_id] as $ids
               | ([$recorded[] | .[0]] | unique | map(select(. as $r | any($ids[]; . == $r) | not))
                  | map(pystr) | join(", ")) as $missing
               | "0\t\($missing)\t\($ids | map(pystr) | join(","))"))
      end'
  ntm_swarm_state::_die_unless_ok
  missing="${_NTM_SWARM_STATE_PAYLOAD%%$'\t'*}"
  if [[ -n "${missing}" ]]; then
    ntm_swarm_state::eprint "warning: recorded panes not live: ${missing}"
  fi
  printf '%s\n' "${_NTM_SWARM_STATE_PAYLOAD#*$'\t'}"
}

# check-empty-session: exit 0 only when a partial or spawn_orphaned record
# without panes matches a live session that reports no panes; else exit 4.
ntm_swarm_state::cmd_check_empty_session() {
  local opt_file="" opt_session="" opt_project_root="" record status
  ntm_swarm_state::parse_opts check-empty-session "file! session! project-root!" "$@"
  ntm_swarm_state::load_record_var "${opt_file}"
  record="${_NTM_SWARM_STATE_RECORD}"
  # shellcheck disable=SC2016  # jq program, not a shell expansion.
  ntm_swarm_state::_verdict "${record}" '
    input
    | if .session != $session or .project_root != $root then "4\t"
      elif (.status | IN("partial", "spawn_orphaned") | not) then "4\t"
      elif any(agents_of[] | objects_only; .pane_id | truthy) then "4\t"
      else "0\t" end' --arg session "${opt_session}" --arg root "${opt_project_root}"
  if [[ "${_NTM_SWARM_STATE_CODE}" != 0 ]]; then
    return 4
  fi
  status="$(ntm_swarm_state::read_json_stdin)" || return 4
  # shellcheck disable=SC2016  # jq program, not a shell expansion.
  ntm_swarm_state::_verdict "${status}" '
    input
    | if type != "object" or .session != $session then "4\t"
      elif (.working_directory | type) != "string" then "4\t"
      elif (.panes | type) != "array" or (.panes | length) > 0 then "4\t"
      else "0\t" + .working_directory end' --arg session "${opt_session}"
  if [[ "${_NTM_SWARM_STATE_CODE}" != 0 ]] \
    || ! ntm_swarm_state::same_realpath "${_NTM_SWARM_STATE_PAYLOAD}" "${opt_project_root}"; then
    return 4
  fi
  return 0
}

# verify-composition: require the present panes to match the agents spec
# (--spec, else the record's agents_entries / agents_spec) exactly, count per type.
ntm_swarm_state::cmd_verify_composition() {
  local opt_file="" opt_spec="" record spec entries=""
  ntm_swarm_state::parse_opts verify-composition "file! spec" "$@"
  ntm_swarm_state::load_record_var "${opt_file}"
  record="${_NTM_SWARM_STATE_RECORD}"
  spec="${opt_spec}"
  if [[ -z "${spec}" ]]; then
    entries="$(jq -r 'if (.agents_entries | type) == "array" and (.agents_entries | length) > 0 then
        (.agents_entries[] | "\(.key)\t\(.count)\t\(.model // "")\t\(.role // "")")
      else "" end' <<<"${record}" 2>/dev/null)" || entries=""
  fi
  if [[ -z "${entries}" ]]; then
    if [[ -z "${spec}" ]]; then
      spec="$(ntm_swarm_state::json_raw "${record}" \
        'if (.agents_spec | type) == "string" then .agents_spec else "" end')" \
        || ntm_swarm_state::die 1 "cannot read the record agents spec"
    fi
    entries="$(ntm_swarm_state::agents_spec_entries "${spec}")" || exit "$?"
  fi
  # shellcheck disable=SC2016  # jq program, not a shell expansion.
  ntm_swarm_state::_verdict "${record}" '
    input
    | [$entries | split("\n")[] | select(length > 0) | split("\t") | [.[0], (.[1] | tonumber)]] as $rows
    # A key repeated with several models counts once, with its counts summed,
    # in first-seen order (as the Python helper does).
    | (reduce $rows[] as [$k, $c] ([]; if any(.[]; .[0] == $k)
        then map(if .[0] == $k then [.[0], .[1] + $c] else . end) else . + [[$k, $c]] end)) as $expected
    | spec_key_types as $types
    | [agents_of[] | objects_only | select(.present | truthy)] as $present
    | [$expected[] as [$key, $count]
       | ([$present[] | select(.type as $t | any($types[$key][]; . == $t))] | length) as $found
       | select($found != $count)
       | "\($key): expected \($count), bound \($found)"] as $problems
    | [$expected[] | $types[.[0]][]] as $allowed
    | ([$present[] | select(.type as $t | any($allowed[]; . == $t) | not) | .type | pystr] | unique) as $extra
    | ($problems + (if ($extra | length) > 0 then ["unexpected pane types: \($extra | join(", "))"] else [] end)) as $all
    | if ($all | length) > 0 then "1\tbound panes do not match the agents spec (\($all | join("; ")))"
      else "0\t" end' --arg entries "${entries}"
  ntm_swarm_state::_die_unless_ok
}

# ---------------------------------------------------------------------------
# Identity queries and per-pane updates
# ---------------------------------------------------------------------------

# resolve: print one field of the agent an identifier names (default: the
# whole record as JSON). --quiet-missing exits 4 silently for an unknown id.
ntm_swarm_state::cmd_resolve() {
  local opt_file="" opt_table="" opt_identifier="" opt_field=record opt_quiet_missing=""
  local record table=null out code agent rec_snap_root=""
  ntm_swarm_state::parse_opts resolve "file! table identifier! field quiet-missing+" "$@"
  case "${opt_field}" in
    record | pane_id | pane_index | pane_started_at | mail_name | urn | slug | slot | role | persona_sha256 | persona_generation | persona_snapshot_root | persona_refs | persona_delivery) ;;
    *)
      ntm_swarm_state::usage_error "argument --field: invalid choice: '${opt_field}' (choose from 'record', 'pane_id', 'pane_index', 'pane_started_at', 'mail_name', 'urn', 'slug', 'slot', 'role', 'persona_sha256', 'persona_generation', 'persona_snapshot_root', 'persona_refs', 'persona_delivery')"
      ;;
  esac
  ntm_swarm_state::load_record_var "${opt_file}"
  record="${_NTM_SWARM_STATE_RECORD}"
  rec_snap_root="$(jq -r '.persona_snapshot_root // empty' <<<"${record}" 2>/dev/null)" || rec_snap_root=""
  if [[ -n "${opt_table}" ]]; then
    table="$(ntm_swarm_state::table_json "${opt_table}")" || exit "$?"
  fi
  out="$(ntm_swarm_state::_resolve_raw "${record}" "${opt_identifier}" "${table}")" \
    || ntm_swarm_state::die 1 "cannot resolve the agent identifier"
  code="${out%%$'\n'*}"
  if [[ "${code}" == 4 && -n "${opt_quiet_missing}" ]]; then
    return 4
  fi
  if [[ "${code}" != 0 ]]; then
    ntm_swarm_state::die "${code}" "${out#*$'\n'}"
  fi
  agent="${out#*$'\n'}"
  # Validate non-empty persona digests before returning record or field (OPUS-R2-06).
  if ! jq -e '
    ((.persona_sha256 // "") | (. == "" or test("^[0-9a-f]{64}$")))
    and ((.persona_generation // "") | (. == "" or test("^[0-9a-f]{64}$")))
  ' <<<"${agent}" >/dev/null 2>&1; then
    ntm_swarm_state::die 1 "ownership record holds a malformed persona digest"
  fi
  if [[ "${opt_field}" == record ]]; then
    printf '%s\n' "${agent}" | jq -S -a --indent 2 --arg sroot "${rec_snap_root}" \
      'if ($sroot != "" and (has("persona_snapshot_root") | not) and (.persona_generation // "") != "") then
         . + {persona_snapshot_root: $sroot}
       else . end' || ntm_swarm_state::die 1 "cannot print the agent record"
    return 0
  fi
  # shellcheck disable=SC2016  # jq program, not a shell expansion.
  ntm_swarm_state::_verdict "${agent}" '
    input
    | if $field == "mail_name" then
        if (.mail_name | truthy) then "0\t" + (.mail_name | pystr)
        else "4\tagent \(.slot | pystr) has no Agent Mail identity; run register-agents" end
      elif $field == "persona_snapshot_root" then
        ((.persona_snapshot_root // $sroot) | tostring) as $v
        | if $v == "" then "4\tagent \(.slot | pystr) has no persona_snapshot_root"
          else "0\t" + $v end
      elif $field == "persona_refs" then
        "0\t" + ((.persona_refs // []) | tojson)
      elif .[$field] == null or .[$field] == "" then "4\tagent \(.slot | pystr) has no \($field)"
      else "0\t" + (.[$field] | pystr) end' --arg field "${opt_field}" --arg sroot "${rec_snap_root}"
  ntm_swarm_state::_die_unless_ok
  printf '%s\n' "${_NTM_SWARM_STATE_PAYLOAD}"
}

# identities: print every agent record as a JSON array sorted by pane index
# and slot.
ntm_swarm_state::cmd_identities() {
  local opt_file="" record
  ntm_swarm_state::parse_opts identities "file!" "$@"
  ntm_swarm_state::load_record_var "${opt_file}"
  record="${_NTM_SWARM_STATE_RECORD}"
  printf '%s\n' "${record}" | jq -S -a --indent 2 "${NTM_SWARM_STATE_JQ_LIB} ${_NTM_SWARM_STATE_RECORD_JQ}"'
    [agents_of[] | select(type == "object")]
    | sort_by([get_or("pane_index"; 0), get_or("slot"; "")])' \
    || ntm_swarm_state::die 1 "cannot print the agent identities"
}

# mail-names: print each recorded Agent Mail name once, sorted.
ntm_swarm_state::cmd_mail_names() {
  local opt_file="" record
  ntm_swarm_state::parse_opts mail-names "file!" "$@"
  ntm_swarm_state::load_record_var "${opt_file}"
  record="${_NTM_SWARM_STATE_RECORD}"
  printf '%s\n' "${record}" | jq -r "${NTM_SWARM_STATE_JQ_LIB}"'
    [agents_of[] | select(type == "object") | .mail_name | select(truthy)] | unique | .[] | pystr' \
    || ntm_swarm_state::die 1 "cannot list the mail names"
}

# pane-mail-name: print the mail name recorded for a pane ("" when none);
# exit 3 for a pane the record does not have.
ntm_swarm_state::cmd_pane_mail_name() {
  local opt_file="" opt_pane="" record
  ntm_swarm_state::parse_opts pane-mail-name "file! pane!" "$@"
  ntm_swarm_state::load_record_var "${opt_file}"
  record="${_NTM_SWARM_STATE_RECORD}"
  # shellcheck disable=SC2016  # jq program, not a shell expansion.
  ntm_swarm_state::_verdict "${record}" '
    input
    | [agents_of[] | select(type == "object" and .pane_id == $pane)] as $matches
    | if ($matches | length) == 0 then "3\tpane is not in the ownership record for this session"
      else "0\t" + ($matches[0].mail_name | if truthy then pystr else "" end) end' --arg pane "${opt_pane}"
  ntm_swarm_state::_die_unless_ok
  printf '%s\n' "${_NTM_SWARM_STATE_PAYLOAD}"
}

# ntm_swarm_state::_update_pane_agents FILE PANE JQ_UPDATE [JQ_ARG...] — apply
# JQ_UPDATE to every agent bound to PANE under the record lock and write the
# record (also when no agent matches, as the Python helper does).
ntm_swarm_state::_update_pane_agents() {
  local file="$1" pane="$2" update="$3" record
  shift 3
  ntm_swarm_state::lock "${file}" .lock
  ntm_swarm_state::load_record_var "${file}"
  record="${_NTM_SWARM_STATE_RECORD}"
  ntm_swarm_state::now_var
  # shellcheck disable=SC2016  # jq program, not a shell expansion.
  ntm_swarm_state::_verdict "${record}" "
    input
    | if (.agents | type) == \"object\" then
        .agents |= map_values(if type == \"object\" and .pane_id == \$pane then ${update} else . end)
      else . end
    | \"0\\t\" + tojson" --arg pane "${pane}" --arg now "${_NTM_SWARM_STATE_NOW}" "$@"
  ntm_swarm_state::_write_payload "${file}"
  ntm_swarm_state::unlock "${file}" .lock
}

# clear-mail-name: forget the mail name of the agents bound to a pane.
ntm_swarm_state::cmd_clear_mail_name() {
  local opt_file="" opt_pane=""
  ntm_swarm_state::parse_opts clear-mail-name "file! pane!" "$@"
  # shellcheck disable=SC2016  # jq program, not a shell expansion.
  ntm_swarm_state::_update_pane_agents "${opt_file}" "${opt_pane}" \
    '.mail_name = "" | .mail_name_cleared_at = $now'
}

# record-nonce: remember the last nonce sent to a pane.
ntm_swarm_state::cmd_record_nonce() {
  local opt_file="" opt_pane="" opt_nonce=""
  ntm_swarm_state::parse_opts record-nonce "file! pane! nonce!" "$@"
  # shellcheck disable=SC2016  # jq program, not a shell expansion.
  ntm_swarm_state::_update_pane_agents "${opt_file}" "${opt_pane}" \
    '.last_nonce = $nonce | .last_sent_at = $now' --arg nonce "${opt_nonce}"
}

# json-get: print one top-level key of the JSON object on stdin (strings raw,
# other values as Python json.dumps; "" when absent or not an object).
ntm_swarm_state::cmd_json_get() {
  local opt_key="" payload out
  ntm_swarm_state::parse_opts json-get "key!" "$@"
  payload="$(ntm_swarm_state::read_json_stdin)" || ntm_swarm_state::die 1 "input is not valid JSON"
  # shellcheck disable=SC2016  # jq program, not a shell expansion.
  out="$(printf '%s\n' "${payload}" | jq -r --arg key "${opt_key}" "${NTM_SWARM_STATE_JQ_LIB}"'
    (if type == "object" and has($key) then .[$key] else "" end)
    | (if type == "string" then . else pydumps end) + "."')" \
    || ntm_swarm_state::die 1 "input is not valid JSON"
  printf '%s\n' "${out%.}"
}
