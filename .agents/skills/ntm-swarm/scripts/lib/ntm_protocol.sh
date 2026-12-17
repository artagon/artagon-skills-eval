#!/usr/bin/env bash
# Shared Bash 3.2/jq protocol handlers. File operations use the existing shell
# helpers through ntm_protocol_files.sh; generation never sends or dispatches.

if [[ "${NTM_PROTOCOL_LIB_LOADED:-}" == 1 ]] && declare -F ntm_protocol::main >/dev/null 2>&1; then
  return 0
fi

_ntm_protocol_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)" || return 1
readonly NTM_PROTOCOL_LIB_DIR="${_ntm_protocol_dir}"
readonly NTM_PROTOCOL_SCHEMA_DIR="${NTM_PROTOCOL_LIB_DIR%/scripts/lib}/assets/schemas"
readonly NTM_PROTOCOL_LIB_LOADED=1
unset _ntm_protocol_dir

ntm_protocol::refuse() {
  local kind="${1:-invalid_input}" code="${2:-65}"
  printf '{"status":"refused","error":{"kind":"%s","path":"$"}}\n' "${kind}" >&2
  return "${code}"
}

# A selected installed console script is trusted code. Clear import overrides
# before its interpreter starts; this path never resolves or installs packages.
ntm_protocol::validator_exec() (
  local validator="$1" python_variable
  shift
  for python_variable in "${!PYTHON@}"; do
    [[ "${python_variable}" == PYTHON* ]] || continue
    unset "${python_variable}" 2>/dev/null || return 69
  done
  unset __PYVENV_LAUNCHER__ 2>/dev/null || return 69
  # RUNTIME_COMMAND_ALLOW: check-jsonschema
  PYTHONNOUSERSITE=1 PYTHONSAFEPATH=1 PYTHONDONTWRITEBYTECODE=1 "${validator}" "$@"
)

ntm_protocol::schema_valid() {
  local input="$1" schema="$2" validator version
  validator="${NTM_PROTOCOL_VALIDATOR_BIN:-}"
  if [[ -z "${validator}" ]]; then
    validator="$(command -v check-jsonschema)" || validator=""
  fi
  if [[ "${validator}" != /* || ! -f "${validator}" || ! -x "${validator}" ]]; then
    ntm_protocol::refuse dependency_unavailable 69
    return 69
  fi
  version="$(ntm_protocol::validator_exec "${validator}" --version 2>/dev/null)" || version=""
  if [[ "${version}" != 'check-jsonschema, version 0.39.0' ]]; then
    ntm_protocol::refuse dependency_unavailable 69
    return 69
  fi
  ntm_protocol::validator_exec "${validator}" --schemafile "${NTM_PROTOCOL_SCHEMA_DIR}/${schema}" \
    "${input}" --output-format json >"${_ntm_protocol_work}/validator.json" 2>&1 \
    || { ntm_protocol::refuse schema_invalid 65; return 65; }
}

ntm_protocol::main() {
  local family="${1:-}" request="" output="" arg
  shift || true
  case "${family}" in
    prepare | compose | handoff | validate) ;;
    help | --help | -h | '')
      printf '%s\n' \
        'Usage: ntm-swarm protocol <prepare|compose|handoff|validate> --request FILE|- [--output PROJECT_RELATIVE_DIR]' \
        'Closed JSON contracts: assets/schemas/ntm-protocol-<family>-request.schema.json' \
        'Requires Bash 3.2+, jq, SHA-256 tools and the existing installed check-jsonschema 0.39.0 validator (NTM_PROTOCOL_VALIDATOR_BIN may select it).' \
        'Default output: scratch/ntm-protocol/<operation_id>. Operations never send, dispatch, commit, or update Beads.' \
        'Project/source/output paths use the discovered project root; a relative --request FILE starts at the invocation directory.' \
        'Session comes from request/context; global --session is unsupported for protocol.' \
        'Keep operation_id, request and output unchanged for retry. Changed input needs a new operation_id.'
      return 0 ;;
    *) ntm_protocol::refuse unknown_family 64; return 64 ;;
  esac
  while (($# > 0)); do
    arg="$1"
    [[ $# -ge 2 ]] || { ntm_protocol::refuse usage 64; return 64; }
    case "${arg}" in
      --request) [[ -z "${request}" ]] || return 64; request="$2" ;;
      --output) [[ -z "${output}" ]] || return 64; output="$2" ;;
      *) ntm_protocol::refuse usage 64; return 64 ;;
    esac
    shift 2
  done
  [[ -n "${request}" ]] || { ntm_protocol::refuse usage 64; return 64; }
  local invocation_root project_root
  invocation_root="$(pwd -P)" || return 65
  # shellcheck source=plugins/artagon-ntm-swarm/scripts/lib/project_base.sh
  source "${NTM_PROTOCOL_LIB_DIR}/project_base.sh" || return 69
  project_root="$(project_base::root "${invocation_root}")" || return 65
  case "${request}" in
    - | /*) ;;
    *) request="${invocation_root}/${request}" ;;
  esac
  # shellcheck source=plugins/artagon-ntm-swarm/scripts/lib/ntm_protocol_files.sh
  source "${NTM_PROTOCOL_LIB_DIR}/ntm_protocol_files.sh" || return 69
  ntm_protocol_files::run "${family}" "${project_root}" "${request}" "${output}"
}

# Only fixed backend phases are callable. All reads below consume guarded private
# snapshots, except fixed Git metadata reads and trusted package resources.
ntm_protocol::init_backend() {
  _ntm_protocol_work="$1"
  _ntm_protocol_project="$2"
  # Project selection is explicit, independent of inherited Git locator vars.
  unset GIT_DIR GIT_WORK_TREE GIT_INDEX_FILE GIT_COMMON_DIR GIT_OBJECT_DIRECTORY GIT_ALTERNATE_OBJECT_DIRECTORIES
  cd -- "${_ntm_protocol_project}" || return 65
  # shellcheck source=plugins/artagon-ntm-swarm/scripts/lib/ntm_swarm.sh
  source "${NTM_PROTOCOL_LIB_DIR}/ntm_swarm.sh" || return 69
  command -v jq >/dev/null 2>&1 || return 69
}

ntm_protocol::roots() {
  jq -nc --arg project "${_ntm_protocol_project}" --arg controller "${NTM_SWARM_SCRATCH_DIR}" \
    --arg mail "${XDG_STATE_HOME:-${HOME}/.local/state}/art-swarm/am-state" \
    '{project:$project,controller:$controller,mail:$mail}'
}

ntm_protocol::resource() {
  local name="$1" kind="$2" root="$3" path="$4" optional="${5:-false}"
  local max_bytes=1048576 max_entries=256
  if [[ "${kind}" == digest ]]; then
    max_bytes=67108864
    max_entries=1000
  fi
  jq -nc --arg name "${name}" --arg kind "${kind}" --arg root "${root}" --arg path "${path}" \
    --argjson optional "${optional}" --argjson max_bytes "${max_bytes}" --argjson max_entries "${max_entries}" \
    '{name:$name,kind:$kind,root:$root,path:$path,optional:$optional,max_bytes:$max_bytes,max_entries:$max_entries}'
}

ntm_protocol::add_resource() {
  local spec="$1"
  jq --argjson spec "${spec}" '
    if any(.resources[]; .name == $spec.name) then
      if any(.resources[]; . == $spec) then . else error("resource_conflict") end
    else .resources += [$spec] end' "${_ntm_protocol_work}/plan.json" \
    >"${_ntm_protocol_work}/plan.next.json" || return 65
  mv -- "${_ntm_protocol_work}/plan.next.json" "${_ntm_protocol_work}/plan.json"
}

ntm_protocol::record_resources() {
  local session
  session="$(ntm_swarm::canonical_session "$1")" || return 65
  [[ "${session}" == "$1" ]] || { ntm_protocol::refuse session_not_canonical; return 65; }
  ntm_protocol::add_resource "$(ntm_protocol::resource record.json file controller "sessions/${session}/ownership.json")" || return
  ntm_protocol::add_resource "$(ntm_protocol::resource record.json.workspaces.json file controller "sessions/${session}/ownership.json.workspaces.json" true)"
}

ntm_protocol::plan() {
  local family="$1" session reference
  ntm_protocol::schema_valid "${_ntm_protocol_work}/request.json" "ntm-protocol-${family}-request.schema.json" || return
  jq -nc --argjson roots "$(ntm_protocol::roots)" '{roots:$roots,resources:[]}' >"${_ntm_protocol_work}/plan.json" || return
  if [[ "${family}" == prepare ]]; then
    session="$(jq -r '.session' "${_ntm_protocol_work}/request.json")" || return
    ntm_protocol::record_resources "${session}" || return
    jq -e '([.agents[].agent] | length) == ([.agents[].agent] | unique | length)' \
      "${_ntm_protocol_work}/request.json" >/dev/null || { ntm_protocol::refuse duplicate_agent; return 65; }
  else
    reference="$(jq -r 'if has("preparation") then .preparation else .artifact end' "${_ntm_protocol_work}/request.json")" || return
    ntm_protocol::add_resource "$(ntm_protocol::resource preparation operation project "${reference}")" || return
    if [[ "${family}" == compose ]] && jq -e 'has("sequence_basis")' "${_ntm_protocol_work}/request.json" >/dev/null; then
      reference="$(jq -r '.sequence_basis' "${_ntm_protocol_work}/request.json")"
      ntm_protocol::add_resource "$(ntm_protocol::resource sequence-basis operation project "${reference}")" || return
    fi
  fi
}

# Reuse the recorded native workspace authority. Check its candidate is within
# the existing project read root before verify_lane reads checkout resources.
ntm_protocol::worker_source_root() {
  local pane="$1" workspace candidate verified prefix=""
  workspace="$(ntm_workspace::load "${_ntm_protocol_work}/resources/record.json")" || return 65
  if [[ "${workspace}" == null ]]; then
    candidate="$(jq -er '.project_root' "${_ntm_protocol_work}/resources/record.json")" || return 65
  else
    candidate="$(printf '%s\n' "${workspace}" | jq -er --arg pane "${pane}" '
      select(.phase == "bound") | [.lanes[] | select(.pane_id == $pane)]
      | select(length == 1) | .[0].execution_root')" || return 65
  fi
  if [[ "${candidate}" == "${_ntm_protocol_project}" ]]; then
    prefix=""
  elif [[ "${candidate}" == "${_ntm_protocol_project}/.ntm/worktrees/"* ]]; then
    prefix="${candidate#"${_ntm_protocol_project}/"}"
    ntm_workspace::safe_path "${_ntm_protocol_project}" "${prefix}" || return 65
  else
    ntm_protocol::refuse unsupported_execution_root
    return 65
  fi
  verified="$(ntm_swarm::_state workspace-root --file "${_ntm_protocol_work}/resources/record.json" --pane "${pane}")" || return 65
  [[ "${verified}" == "${candidate}" ]] || return 65
  jq -nc --arg root "${verified}" --arg prefix "${prefix}" '{root:$root,prefix:$prefix}'
}

ntm_protocol::expand() {
  local family="$1" session agent project_hash outbox i=0 j path worker source_root prefix resource_path
  if [[ "${family}" == prepare ]]; then
    session="$(jq -r '.session' "${_ntm_protocol_work}/request.json")" || return
    jq '.agents' "${_ntm_protocol_work}/request.json" >"${_ntm_protocol_work}/workers.json" || return
  else
    ntm_protocol::schema_valid "${_ntm_protocol_work}/resources/preparation" ntm-protocol-artifact.schema.json || return
    if [[ "${family}" != validate ]]; then
    jq -e '.family == "prepare"' "${_ntm_protocol_work}/resources/preparation" >/dev/null \
      || { ntm_protocol::refuse preparation_required; return 65; }
    fi
    session="$(jq -r '.context.session' "${_ntm_protocol_work}/resources/preparation")" || return
    ntm_protocol::record_resources "${session}" || return
    if [[ "${family}" == validate ]]; then
      jq '.context.workers' "${_ntm_protocol_work}/resources/preparation" >"${_ntm_protocol_work}/workers.json" || return
    else
      agent="$(jq -r '.agent' "${_ntm_protocol_work}/request.json")" || return
      jq -ce --arg agent "${agent}" '[.context.workers[] | select(.agent == $agent)] | select(length == 1)' \
        "${_ntm_protocol_work}/resources/preparation" >"${_ntm_protocol_work}/workers.json" \
        || { ntm_protocol::refuse agent_not_prepared; return 65; }
    fi
  fi
  # Non-prepare calls first snapshot the retained preparation, then controller
  # and journal. The I/O driver performs one fixed second expansion after that.
  [[ -f "${_ntm_protocol_work}/resources/record.json" ]] || return 0
  printf '%s\n' '{"status":"verified","workers":{}}' >"${_ntm_protocol_work}/source-roots.json" || return
  if [[ "${family}" != prepare ]]; then
    ntm_protocol::select_context "${family}" || return
  fi
  while IFS= read -r worker; do
    agent="$(printf '%s\n' "${worker}" | jq -r '.agent')" || return
    if [[ "${family}" == prepare ]]; then
      worker="$(ntm_swarm::_state resolve --file "${_ntm_protocol_work}/resources/record.json" --identifier "${agent}" --field record)" || return 65
    fi
    if ! source_root="$(ntm_protocol::worker_source_root "$(printf '%s\n' "${worker}" | jq -r '.pane_id')")"; then
      if [[ "${family}" == validate ]]; then
        printf '%s\n' '{"status":"unavailable","workers":{}}' >"${_ntm_protocol_work}/source-roots.json"
        return
      fi
      return 65
    fi
    jq --arg agent "${agent}" --argjson root "${source_root}" '.workers[$agent]=$root' "${_ntm_protocol_work}/source-roots.json" \
      >"${_ntm_protocol_work}/source-roots.next.json" || return
    mv "${_ntm_protocol_work}/source-roots.next.json" "${_ntm_protocol_work}/source-roots.json" || return
    prefix="$(printf '%s\n' "${source_root}" | jq -r '.prefix')" || return
    j=0
    while IFS= read -r path; do
      resource_path="${prefix:+${prefix}/}${path}"
      ntm_protocol::add_resource "$(ntm_protocol::resource "scope-${i}-${j}.json" digest project "${resource_path}" true)" || return
      j=$((j + 1))
    done < <(jq -r --arg agent "${agent}" '.[] | select(.agent == $agent) | .scope[]' "${_ntm_protocol_work}/workers.json")
    i=$((i + 1))
  done < <(jq -c '.[]' "${_ntm_protocol_work}/workers.json")
  if [[ "${family}" == handoff ]] || { [[ "${family}" == validate ]] && jq -e '.family == "handoff"' "${_ntm_protocol_work}/resources/preparation" >/dev/null; }; then
    prefix="$(jq -r --arg agent "$(jq -r '.[0].agent' "${_ntm_protocol_work}/workers.json")" '.workers[$agent].prefix' "${_ntm_protocol_work}/source-roots.json")" || return
    i=0
    while IFS= read -r path; do
      ntm_protocol::add_resource "$(ntm_protocol::resource "owned-${i}.json" digest project "${prefix:+${prefix}/}${path}" true)" || return
      i=$((i + 1))
    done < <(if [[ "${family}" == handoff ]]; then jq -r '.owned_paths[]' "${_ntm_protocol_work}/request.json"; else jq -r '.data.owned_paths[].path' "${_ntm_protocol_work}/resources/preparation"; fi)
  fi
  if [[ "${family}" == compose ]] && jq -e '.kind == "event"' "${_ntm_protocol_work}/request.json" >/dev/null; then
    project_hash="$(printf '%s' "${NTM_SWARM_PROJECT_NAME}" | ntm_workspace::sha256)" || return
    outbox="$(jq -r --arg ph "${project_hash:0:16}" \
      '.[0] | $ph + "/" + .mail_name + "/" + .swarm + "-r" + (.round|tostring) + "/outbox"' "${_ntm_protocol_work}/workers.json")" || return
    ntm_protocol::add_resource "$(ntm_protocol::resource outbox directory mail "${outbox}" true)"
  fi
}

ntm_protocol::source_manifest() {
  local index="$1" j=0 path item result='[]'
  while IFS= read -r path; do
    item="$(jq -ce --arg path "${path}" '{path:$path,kind:(.kind // "file"),mode:(.mode // null),sha256:.sha256} | select(.sha256 | test("^[0-9a-f]{64}$"))' \
      "${_ntm_protocol_work}/resources/scope-${index}-${j}.json")" || return 65
    result="$(printf '%s\n' "${result}" | jq -c --argjson item "${item}" '. + [$item]')" || return
    j=$((j + 1))
  done
  printf '%s\n' "${result}"
}

ntm_protocol::binding_ok() {
  local context="$1" workerfile="$2" session workspace
  workspace="$(ntm_workspace::load "${_ntm_protocol_work}/resources/record.json")" || return 65
  if [[ "${workspace}" != null ]]; then
    printf '%s\n' "${workspace}" | jq -e '.phase == "bound"' >/dev/null || return 65
  fi
  session="$(jq -r '.session' "${context}")" || return
  ntm_swarm::_state verify-owner --file "${_ntm_protocol_work}/resources/record.json" \
    --project-root "${NTM_SWARM_REPO_ROOT}" --session "${session}" >/dev/null 2>&1 || return 65
  jq -e --slurpfile c "${context}" --slurpfile w "${workerfile}" '
    . as $r | $c[0] as $c | .status == "running" and .session == $c.session and .run_id == $c.run_id
    and .project_key == $c.project_key
    and all($w[0][]; . as $w | [$r.agents[] | select(.slot == $w.agent)] as $a
      | ($a|length) == 1 and $a[0].present == true and $a[0].pane_id == $w.pane_id
        and $a[0].pane_started_at == $w.pane_started_at and $a[0].mail_name == $w.mail_name)' \
    "${_ntm_protocol_work}/resources/record.json" >/dev/null
}

# Cross-object agreement is distinct from checking each object's schema.
ntm_protocol::artifact_consistent() {
  jq -e '
    .context as $c
    | if .family == "prepare" then
        (.data.lanes|length) == ($c.workers|length)
        and all(.data.lanes[]; . as $l | .publication.assignment as $a
          | [$c.workers[] | select(.agent == $l.agent)] as $w
          | ($w|length) == 1 and $a.session == $c.session and $a.run_id == $c.run_id
            and ($a|{pane_id,pane_started_at,mail_name,lane,nonce,bead,source,scope,swarm,round})
             == ($w[0]|{pane_id,pane_started_at,mail_name,lane,nonce,bead,source,scope,swarm,round})
            and .publication.completion_request.project_key == $c.project_key
            and .publication.completion_request.sender_name == $w[0].mail_name
            and .publication.completion_request.to == [$c.coordinator]
            and .publication.completion_request.thread_id == $w[0].bead.id)
      elif .family == "compose" and .data.kind == "event" then
        .data.request as $r | ($r.body_md|fromjson) as $p | $c.workers[0] as $w
        | ($c.workers|length) == 1 and $r.project_key == $c.project_key and $r.thread_id == $w.bead.id
          and $r.idempotency_key == $p.event_id and $p.swarm == $w.swarm and $p.round == $w.round
          and $p.lane == $w.lane and $p.nonce == $w.nonce
          and (if $p.event == "DONE" then $p.fields.report_json as $report
            | $report.lane == $p.lane and $report.round == $p.round and $report.nonce == $p.nonce
              and $report.schema == $p.fields.schema else true end)
          and (if $p.event == "NACK" and $p.fields.direction == "lead_to_lane" then
            $r.sender_name == $c.coordinator and $r.to == [$w.mail_name]
          else $r.sender_name == $w.mail_name and $r.to == [$c.coordinator] end)
      elif .family == "compose" and .data.kind == "commit" then
        (.data.message | split("\n") | map(select(test("^Beads-Task:")))) == ["Beads-Task: "+$c.workers[0].bead.id]
      else true end' "$1" >/dev/null 2>&1
}

ntm_protocol::handoff_source_ok() {
  local artifact="$1" path expected actual i=0 base head source_root agent
  agent="$(jq -r '.context.workers[0].agent' "${artifact}")" || return
  source_root="$(jq -er --arg agent "${agent}" 'select(.status == "verified") | .workers[$agent].root' "${_ntm_protocol_work}/source-roots.json")" || return
  base="$(jq -r '.data.base' "${artifact}")" || return
  head="$(jq -r '.data.head' "${artifact}")" || return
  [[ "$(git --no-optional-locks -C "${source_root}" rev-parse HEAD)" == "${head}" ]] || return 1
  git --no-optional-locks -C "${source_root}" merge-base --is-ancestor "${base}" "${head}" 2>/dev/null || return
  while IFS= read -r path; do
    expected="$(jq -c --arg path "${path}" '.data.owned_paths[] | select(.path == $path)' "${artifact}")" || return
    actual="$(jq -c --arg path "${path}" '{path:$path,kind:(.kind // "file"),mode:(.mode // null),sha256:.sha256}' \
      "${_ntm_protocol_work}/resources/owned-${i}.json")" || return
    [[ "${actual}" == "${expected}" ]] || return 1
    i=$((i + 1))
  done < <(jq -r '.data.owned_paths[].path' "${artifact}")
}

ntm_protocol::nested_event_valid() {
  local artifact="$1"
  jq -ce '.data.request.body_md | fromjson' "${artifact}" >"${_ntm_protocol_work}/validation-packet.json" 2>/dev/null || return 65
  ntm_protocol::schema_valid "${_ntm_protocol_work}/validation-packet.json" ntm-swarm-event.schema.json || return
  jq -e '(.data.request_json|fromjson) == .data.request' "${artifact}" >/dev/null 2>&1 || return 65
  if jq -e '.event == "DONE"' "${_ntm_protocol_work}/validation-packet.json" >/dev/null; then
    jq '.fields.report_json' "${_ntm_protocol_work}/validation-packet.json" >"${_ntm_protocol_work}/validation-report.json" || return
    case "$(jq -r '.fields.schema' "${_ntm_protocol_work}/validation-packet.json")" in
      art-swarm-impl-report/v1) ntm_protocol::schema_valid "${_ntm_protocol_work}/validation-report.json" art-swarm-impl-report.schema.json ;;
      art-swarm-impl-review/v1) ntm_protocol::schema_valid "${_ntm_protocol_work}/validation-report.json" art-swarm-impl-review.schema.json ;;
      *) return 65 ;;
    esac
  fi
}

ntm_protocol::proof() {
  local family="$1" schema=pass identity=pass source=pass dispatch=unknown i=0 worker actual expected
  local context="${_ntm_protocol_work}/context.json" workers="${_ntm_protocol_work}/workers.json" artifact="${_ntm_protocol_work}/artifact.json"
  [[ "${family}" != validate ]] || artifact="${_ntm_protocol_work}/resources/preparation"
  ntm_protocol::binding_ok "${context}" "${workers}" || identity=fail
  ntm_protocol::artifact_consistent "${artifact}" || identity=fail
  if jq -e '.family == "compose" and .data.kind == "event"' "${artifact}" >/dev/null; then
    ntm_protocol::nested_event_valid "${artifact}" >/dev/null 2>&1 || schema=fail
  fi
  if [[ -f "${_ntm_protocol_work}/source-roots.json" ]] && jq -e '.status == "unavailable"' "${_ntm_protocol_work}/source-roots.json" >/dev/null; then
    source=unknown
  else
  while IFS= read -r worker; do
    actual="$(printf '%s\n' "${worker}" | jq -r '.scope[]' | ntm_protocol::source_manifest "${i}")" || source=fail
    expected="$(printf '%s\n' "${worker}" | jq -c '.source_manifest')" || source=fail
    [[ "${actual}" == "${expected}" ]] || source=fail
    i=$((i + 1))
  done < <(jq -c '.[]' "${workers}")
  fi
  if jq -e '.family == "handoff"' "${artifact}" >/dev/null; then
    if [[ "${source}" != unknown ]]; then
      if ntm_protocol::handoff_source_ok "${artifact}"; then source=pass; else source=fail; fi
    fi
  fi
  if [[ "${identity}" == pass ]]; then
    if jq -e --slurpfile w "${workers}" '. as $r | all($w[0][]; . as $w | any($r.agents[]; .slot == $w.agent and .last_nonce == $w.nonce))' \
      "${_ntm_protocol_work}/resources/record.json" >/dev/null; then dispatch=pass; else dispatch=fail; fi
  fi
  jq -nc --arg schema "${schema}" --arg identity "${identity}" --arg source "${source}" --arg dispatch "${dispatch}" \
    '{schema:$schema,identity:$identity,source:$source,dispatch:$dispatch}'
}

ntm_protocol::result() {
  local family="$1" proof="$2" files="${3:-[]}" collision_key="${4:-}" collision_sha="${5:-}"
  jq -nc --arg family "${family}" --argjson proof "${proof}" --argjson files "${files}" \
    --arg key "${collision_key}" --arg digest "${collision_sha}" '
    {schema:"artagon-ntm-protocol-result/v1",family:$family,proof:$proof,files:$files}
    + (if $key != "" then {collision_key:$key,collision_request_sha256:$digest} else {} end)' >"${_ntm_protocol_work}/result.json"
}

ntm_protocol::prepare() {
  local session round coordinator revision run_id worker spec assignment publication nonce agent pane mail digest manifest context source_root
  local i=0 files='[]' lanes='[]' workers='[]' output prompt_rel assignment_rel task_payload
  session="$(jq -r '.session' "${_ntm_protocol_work}/request.json")" || return
  round="$(jq -r '.round' "${_ntm_protocol_work}/request.json")" || return
  coordinator="$(jq -r '.coordinator' "${_ntm_protocol_work}/request.json")" || return
  output="$(jq -r '.output' "${_ntm_protocol_work}/operation.json")" || return
  run_id="$(jq -er '.run_id' "${_ntm_protocol_work}/resources/record.json")" || return
  while IFS= read -r spec; do
    agent="$(printf '%s\n' "${spec}" | jq -r '.agent')" || return
    source_root="$(jq -er --arg agent "${agent}" '.workers[$agent].root' "${_ntm_protocol_work}/source-roots.json")" || return 65
    revision="$(git --no-optional-locks -C "${source_root}" rev-parse --verify HEAD)" \
      || { ntm_protocol::refuse source_unavailable; return 65; }
    worker="$(ntm_swarm::_state resolve --file "${_ntm_protocol_work}/resources/record.json" --identifier "${agent}" --field record 2>/dev/null)" \
      || { ntm_protocol::refuse recorded_identity_unavailable; return 65; }
    [[ "$(printf '%s\n' "${worker}" | jq -r '.slot')" == "${agent}" ]] \
      || { ntm_protocol::refuse exact_slot_required; return 65; }
    nonce="$(LC_ALL=C od -An -N16 -tx1 /dev/urandom | tr -d ' \n')" || return
    manifest="$(printf '%s\n' "${spec}" | jq -r '.scope[]' | ntm_protocol::source_manifest "${i}")" || return
    digest="$(printf '%s\n' "${manifest}" | jq -cS . | ntm_workspace::sha256)" || return
    assignment="$(jq -nc --argjson spec "${spec}" --argjson worker "${worker}" --arg session "${session}" \
      --arg run "${run_id}" --arg nonce "${nonce}" --arg revision "${revision}" --arg digest "${digest}" --argjson round "${round}" '
      $spec + {schema:"artagon-ntm-assignment/v1",session:$session,run_id:$run,pane_id:$worker.pane_id,
      pane_started_at:$worker.pane_started_at,mail_name:$worker.mail_name,swarm:$session,round:$round,lane:$worker.slot,
      nonce:$nonce,source:{revision:$revision,snapshot_sha256:$digest}} | del(.agent)')" || return
    assignment_rel="lanes/${agent}/assignment.json"
    prompt_rel="lanes/${agent}/prompt.md"
    mkdir -p -- "${_ntm_protocol_work}/lanes/${agent}" || return
    printf '%s\n' "${assignment}" >"${_ntm_protocol_work}/${assignment_rel}" || return
    pane="$(printf '%s\n' "${worker}" | jq -r '.pane_id')" || return
    mail="$(printf '%s\n' "${worker}" | jq -r '.mail_name')" || return
    publication="$(ntm_swarm::_assignment_brief "${_ntm_protocol_work}/${assignment_rel}" \
      "${_ntm_protocol_work}/resources/record.json" "${pane}" "${mail}" "${coordinator}" '')" \
      || { ntm_protocol::refuse recorded_binding_invalid; return 65; }
    task_payload="$(jq -nc --argjson publication "${publication}" --arg coordinator "${coordinator}" \
      --arg source_root "${source_root}" \
      '{assignment:$publication.assignment,coordinator:$coordinator,initial_seq:1,source_root:$source_root}')" || return
    {
      cat -- "${NTM_SWARM_ASSIGNMENT_BRIEF}" || return
      # shellcheck disable=SC2016 # Literal Markdown code delimiters.
      printf '\n## Local assignment for Bash composition\n\n'
      # shellcheck disable=SC2016 # Literal Markdown code delimiters.
      printf 'Copy the assignment object below unchanged into an owned local assignment.json file. Use the separate source_root as the explicit source root for provenance. Compose substantive data with `ntm-swarm compose-event --assignment assignment.json --event EVENT --payload PAYLOAD.json --seq SEQ --coordinator NAME`. Use the injected coordinator and initial_seq; the lead supplies later event/correction sequences. Existing DONE `--report PAYLOAD.json` is also supported. The pure Bash composer derives the wire fields; it needs no lead retention path or optional protocol runtime. Retain its exact output for an uncertain-delivery retry.\n\n```json\n%s\n```\n' "${task_payload}"
    } >"${_ntm_protocol_work}/${prompt_rel}" || return
    context="$(jq -nc --argjson a "${assignment}" --argjson manifest "${manifest}" --arg agent "${agent}" \
      '$a | {agent:$agent,pane_id,pane_started_at,mail_name,lane,nonce,bead,source,scope,swarm,round,source_manifest:$manifest}')" || return
    workers="$(printf '%s\n' "${workers}" | jq -c --argjson w "${context}" '. + [$w]')" || return
    lanes="$(printf '%s\n' "${lanes}" | jq -c --arg agent "${agent}" --argjson p "${publication}" --arg prompt "${prompt_rel}" \
      --arg assignment "${assignment_rel}" --arg root "${_ntm_protocol_project}" --arg output "${output}" '
      . + [{agent:$agent,publication:$p,prompt:$prompt,assignment:$assignment,
      dispatch_argv:["ntm-swarm","send",$p.assignment.session,$p.assignment.pane_id,($root+"/"+$output+"/"+$prompt),"--nonce",$p.assignment.nonce]}]')" || return
    files="$(printf '%s\n' "${files}" | jq -c --arg a "${assignment_rel}" --arg p "${prompt_rel}" '. + [$a,$p]')" || return
    i=$((i + 1))
  done < <(jq -c '.agents[]' "${_ntm_protocol_work}/request.json")
  jq -nc --arg key "${NTM_SWARM_PROJECT_NAME}" --arg session "${session}" --arg run "${run_id}" --argjson workers "${workers}" \
    --arg coordinator "${coordinator}" '{project_key:$key,session:$session,run_id:$run,coordinator:$coordinator,workers:$workers}' >"${_ntm_protocol_work}/context.json" || return
  printf '%s\n' "${workers}" >"${_ntm_protocol_work}/workers.json" || return
  ntm_protocol::binding_ok "${_ntm_protocol_work}/context.json" "${_ntm_protocol_work}/workers.json" \
    || { ntm_protocol::refuse recorded_binding_invalid; return 65; }
  jq -nc --slurpfile c "${_ntm_protocol_work}/context.json" --argjson lanes "${lanes}" --arg coordinator "${coordinator}" --argjson round "${round}" \
    '{schema:"artagon-ntm-protocol-artifact/v1",family:"prepare",phase:"prospective",context:$c[0],
      data:{round:$round,coordinator:$coordinator,lanes:$lanes}}' >"${_ntm_protocol_work}/artifact.json" || return
  ntm_protocol::result prepare "$(ntm_protocol::proof prepare)" "${files}"
}

ntm_protocol::select_context() {
  local family="$1"
  jq '.context' "${_ntm_protocol_work}/resources/preparation" >"${_ntm_protocol_work}/context.json" || return
  if [[ "${family}" != validate ]]; then
    ntm_protocol::artifact_consistent "${_ntm_protocol_work}/resources/preparation" \
      || { ntm_protocol::refuse inconsistent_preparation; return 65; }
    jq --slurpfile w "${_ntm_protocol_work}/workers.json" '.workers = $w[0]' "${_ntm_protocol_work}/context.json" \
      >"${_ntm_protocol_work}/context.next.json" || return
    mv -- "${_ntm_protocol_work}/context.next.json" "${_ntm_protocol_work}/context.json" || return
    ntm_protocol::binding_ok "${_ntm_protocol_work}/context.json" "${_ntm_protocol_work}/workers.json" \
      || { ntm_protocol::refuse stale_recorded_identity; return 65; }
  fi
}

ntm_protocol::sequence() {
  local event="$1" publication="$2" payload="$3" prefix max=0 seq record candidate pending=0 basis next
  local previous_event direction="" previous_direction previous_seq
  prefix="$(jq -r --arg event "${event}" '.assignment | .swarm+":r"+(.round|tostring)+":"+.lane+":"+.nonce+":"+$event+":"' "${publication}")" || return
  if [[ "${event}" == NACK ]]; then
    direction="$(jq -r '.direction' "${payload}")" || return
    prefix+="${direction}:"
    if [[ "${direction}" == lead_to_lane ]]; then
      jq -e 'has("rejected_done_seq") or has("next_done_seq") or has("retry_budget_remaining")' "${payload}" >/dev/null \
        && { ntm_protocol::refuse protected_correction_fields; return 65; }
      [[ -f "${_ntm_protocol_work}/resources/sequence-basis" ]] \
        || { ntm_protocol::refuse correction_lineage_required; return 65; }
    fi
  fi
  for record in "${_ntm_protocol_work}/resources/outbox"/*.json; do
    [[ -f "${record}" ]] || continue
    jq -e 'type == "object" and (.id|type) == "string" and (.seq|type) == "number" and .seq >= 1 and .seq == (.seq|floor)
      and (.status == "pending" or .status == "delivered")' "${record}" >/dev/null \
      || { ntm_protocol::refuse ambiguous_sequence_state; return 65; }
    candidate="$(jq -r --arg prefix "${prefix}" 'if .id|startswith($prefix) then .seq else 0 end' "${record}")" || return
    if ((candidate > 0)); then
      [[ "$(jq -r '.status' "${record}")" != pending ]] || pending=1
      ((candidate <= max)) || max="${candidate}"
    fi
  done
  ((pending == 0)) || { ntm_protocol::refuse pending_sequence_conflict; return 65; }
  seq=$((max + 1))
  if [[ -f "${_ntm_protocol_work}/resources/sequence-basis" ]]; then
    basis="${_ntm_protocol_work}/resources/sequence-basis"
    ntm_protocol::schema_valid "${basis}" ntm-protocol-artifact.schema.json || return
    jq -e --slurpfile p "${publication}" '.family == "compose" and .data.kind == "event"
      and .context.session == $p[0].assignment.session and .context.run_id == $p[0].assignment.run_id
      and .context.workers[0].nonce == $p[0].assignment.nonce
      and .context.workers[0].agent == $p[0].assignment.lane
      and .context.workers[0].pane_id == $p[0].assignment.pane_id
      and .context.workers[0].pane_started_at == $p[0].assignment.pane_started_at' "${basis}" >/dev/null \
      || { ntm_protocol::refuse sequence_basis_mismatch; return 65; }
    if ! ntm_protocol::artifact_consistent "${basis}" || ! ntm_protocol::nested_event_valid "${basis}"; then
      ntm_protocol::refuse sequence_basis_mismatch
      return 65
    fi
    previous_event="$(jq -r '.data.request.body_md|fromjson|.event' "${basis}")" || return
    previous_direction="$(jq -r '.data.request.body_md|fromjson|.fields.direction // ""' "${basis}")" || return
    previous_seq="$(jq -r '.data.request.body_md|fromjson|.seq' "${basis}")" || return
    if [[ "${event}" == NACK && "${direction}" == lead_to_lane ]]; then
      [[ "${previous_event}" == DONE ]] || { ntm_protocol::refuse correction_lineage_invalid; return 65; }
      ((previous_seq < 3)) || { ntm_protocol::refuse correction_budget_exhausted; return 65; }
      # A retained correction chain supplies this prospective direction-local
      # sequence; it neither reserves controller state nor proves rejection.
      seq="${previous_seq}"
      ((seq > max)) || { ntm_protocol::refuse sequence_basis_stale; return 65; }
      jq --argjson rejected "${previous_seq}" --slurpfile p "${publication}" '
        . + {report:$p[0].assignment.report.path,rejected_done_seq:$rejected,next_done_seq:($rejected+1),retry_budget_remaining:(2-$rejected)}' \
        "${payload}" >"${_ntm_protocol_work}/payload.next.json" || return
      mv -- "${_ntm_protocol_work}/payload.next.json" "${payload}" || return
      printf '%s\n' "${seq}"
      return 0
    fi
    if [[ "${event}" == DONE && "${previous_event}" == NACK && "${previous_direction}" == lead_to_lane ]]; then
      next="$(jq -er '.data.request.body_md|fromjson|.fields |
        select(.next_done_seq == .rejected_done_seq+1 and .next_done_seq <= 3
          and .retry_budget_remaining == 3-.next_done_seq) | .next_done_seq' "${basis}")" \
        || { ntm_protocol::refuse correction_lineage_invalid; return 65; }
    elif [[ "${event}" != DONE && "${event}" == "${previous_event}" ]]; then
      [[ "${event}" != NACK || "${direction}" == "${previous_direction}" ]] \
        || { ntm_protocol::refuse sequence_basis_mismatch; return 65; }
      next=$((previous_seq + 1))
    else
      ntm_protocol::refuse sequence_basis_mismatch
      return 65
    fi
    if [[ ! "${next}" =~ ^[1-9][0-9]*$ ]] || ((next <= max)); then
      ntm_protocol::refuse sequence_basis_stale
      return 65
    fi
    seq="${next}"
  elif [[ "${event}" == DONE ]] && ((seq != 1)); then
    ntm_protocol::refuse correction_lineage_required
    return 65
  fi
  printf '%s\n' "${seq}"
}

ntm_protocol::compose() {
  local kind agent publication event seq request data subject body task
  ntm_protocol::select_context compose || return
  kind="$(jq -r '.kind' "${_ntm_protocol_work}/request.json")" || return
  agent="$(jq -r '.agent' "${_ntm_protocol_work}/request.json")" || return
  if [[ "${kind}" == commit ]]; then
    subject="$(jq -r '.subject' "${_ntm_protocol_work}/request.json")" || return
    body="$(jq -r '.body // ""' "${_ntm_protocol_work}/request.json")" || return
    task="$(jq -r '.workers[0].bead.id' "${_ntm_protocol_work}/context.json")" || return
    if [[ "${subject}" == *$'\n'* || "${subject}" == *$'\r'* ]] \
      || jq -e '(.subject + "\n" + (.body // "")) | test("(^|[[:space:]])Beads-Task[[:space:]]*:";"i")' \
        "${_ntm_protocol_work}/request.json" >/dev/null; then
      ntm_protocol::refuse conflicting_commit_text; return 65
    fi
    printf '%s\n\n%s%sBeads-Task: %s\n' "${subject}" "${body}" "${body:+$'\n\n'}" "${task}" >"${_ntm_protocol_work}/commit-message.txt" || return
    data="$(jq -nc --rawfile message "${_ntm_protocol_work}/commit-message.txt" '{kind:"commit",message:$message}')" || return
  else
    event="$(jq -r '.event' "${_ntm_protocol_work}/request.json")" || return
    jq '.payload' "${_ntm_protocol_work}/request.json" >"${_ntm_protocol_work}/payload.json" || return
    jq -ce --arg agent "${agent}" '.data.lanes[] | select(.agent == $agent) | .publication' \
      "${_ntm_protocol_work}/resources/preparation" >"${_ntm_protocol_work}/publication.json" || return
    publication="${_ntm_protocol_work}/publication.json"
    seq="$(ntm_protocol::sequence "${event}" "${publication}" "${_ntm_protocol_work}/payload.json")" || return
    local validator="${NTM_PROTOCOL_VALIDATOR_BIN:-}"
    [[ -n "${validator}" ]] || validator="$(command -v check-jsonschema)" || return 69
    request="$(AGENT_MAIL_VALIDATOR_BIN="${validator}" bash "${NTM_SWARM_AGENT_MAIL}" compose-typed --event "${event}" \
      --payload "${_ntm_protocol_work}/payload.json" --seq "${seq}" <"${publication}")" || return
    printf '%s\n' "${request}" >"${_ntm_protocol_work}/request-arguments.json" || return
    data="$(jq -nc --argjson request "${request}" --rawfile exact "${_ntm_protocol_work}/request-arguments.json" \
      '{kind:"event",request:$request,request_json:$exact}')" || return
  fi
  jq -nc --slurpfile c "${_ntm_protocol_work}/context.json" --argjson data "${data}" \
    '{schema:"artagon-ntm-protocol-artifact/v1",family:"compose",phase:"prospective",context:$c[0],data:$data}' \
    >"${_ntm_protocol_work}/artifact.json" || return
  if [[ "${kind}" == commit ]]; then
    ntm_protocol::result compose "$(ntm_protocol::proof compose)" '["commit-message.txt"]'
  else
    ntm_protocol::result compose "$(ntm_protocol::proof compose)" '["request-arguments.json"]' \
      "$(jq -r '.idempotency_key' "${_ntm_protocol_work}/request-arguments.json")" \
      "$(ntm_workspace::sha256 <"${_ntm_protocol_work}/request-arguments.json")"
  fi
}

ntm_protocol::handoff() {
  local base head path i=0 entry paths='[]' data baseline=unchanged actual expected source_root
  ntm_protocol::select_context handoff || return
  jq -e --slurpfile w "${_ntm_protocol_work}/workers.json" 'all(.owned_paths[]; . as $p |
    any($w[0][0].scope[]; . as $scope | $p == $scope or ($p|startswith($scope+"/"))))' \
    "${_ntm_protocol_work}/request.json" >/dev/null \
    || { ntm_protocol::refuse owned_path_outside_task; return 65; }
  base="$(jq -r '.base' "${_ntm_protocol_work}/request.json")" || return
  head="$(jq -r '.head' "${_ntm_protocol_work}/request.json")" || return
  source_root="$(jq -er --arg agent "$(jq -r '.[0].agent' "${_ntm_protocol_work}/workers.json")" '.workers[$agent].root' "${_ntm_protocol_work}/source-roots.json")" || return 65
  [[ "${base}" == "$(jq -r '.workers[0].source.revision' "${_ntm_protocol_work}/context.json")" ]] \
    || { ntm_protocol::refuse assignment_base_mismatch; return 65; }
  if [[ "${source_root}" == "${_ntm_protocol_project}" && "$(git --no-optional-locks -C "${source_root}" rev-parse HEAD)" != "${head}" ]]; then
    ntm_protocol::refuse unsupported_worker_execution_root
    return 65
  fi
  git --no-optional-locks -C "${source_root}" cat-file -e "${base}^{commit}" 2>/dev/null \
    && git --no-optional-locks -C "${source_root}" cat-file -e "${head}^{commit}" 2>/dev/null \
    && git --no-optional-locks -C "${source_root}" merge-base --is-ancestor "${base}" "${head}" 2>/dev/null \
    && [[ "$(git --no-optional-locks -C "${source_root}" rev-parse HEAD)" == "${head}" ]] \
    || { ntm_protocol::refuse source_commit_mismatch; return 65; }
  while IFS= read -r path; do
    entry="$(jq -ce --arg path "${path}" '{path:$path,kind:(.kind // "file"),mode:(.mode // null),sha256:.sha256} | select(.sha256|test("^[0-9a-f]{64}$"))' \
      "${_ntm_protocol_work}/resources/owned-${i}.json")" || return 65
    paths="$(printf '%s\n' "${paths}" | jq -c --argjson e "${entry}" '. + [$e]')" || return
    i=$((i + 1))
  done < <(jq -r '.owned_paths[]' "${_ntm_protocol_work}/request.json")
  actual="$(jq -r '.[0].scope[]' "${_ntm_protocol_work}/workers.json" | ntm_protocol::source_manifest 0)" || return
  expected="$(jq -c '.[0].source_manifest' "${_ntm_protocol_work}/workers.json")" || return
  [[ "${actual}" == "${expected}" ]] || baseline=changed
  data="$(jq -c --argjson paths "${paths}" --arg baseline "${baseline}" '{base,head,owned_paths:$paths,reported_checks:.checks,reported_reviews:.reviews,
    integration_target,process_state:(.process_state // "unknown"),acceptance:"unknown",execution_evidence:"reported_only",
    source_capture:"working_tree_snapshot",assignment_source:$baseline}' \
    "${_ntm_protocol_work}/request.json")" || return
  jq -nc --slurpfile c "${_ntm_protocol_work}/context.json" --argjson data "${data}" \
    '{schema:"artagon-ntm-protocol-artifact/v1",family:"handoff",phase:"prospective",context:$c[0],data:$data}' \
    >"${_ntm_protocol_work}/artifact.json" || return
  jq -r '"Task: " + .context.workers[0].bead.id + "\nSource: " + .data.base + " -> " + .data.head
    + "\nTarget: " + .data.integration_target + "\nChecks and reviews: reported only\nAcceptance: unknown\nProcess state: " + .data.process_state' \
    "${_ntm_protocol_work}/artifact.json" >"${_ntm_protocol_work}/handoff.md" || return
  ntm_protocol::result handoff "$(ntm_protocol::proof handoff)" '["handoff.md"]'
}

ntm_protocol::validate() {
  local proof
  ntm_protocol::select_context validate || return
  proof="$(ntm_protocol::proof validate)" || return
  proof="$(printf '%s\n' "${proof}" | jq -c --slurpfile r "${_ntm_protocol_work}/request.json" \
    'with_entries(if (.key as $k | $r[0].dimensions | index($k)) == null then .value="not_checked" else . end)')" || return
  jq -nc --slurpfile c "${_ntm_protocol_work}/context.json" --argjson proof "${proof}" \
    '{schema:"artagon-ntm-protocol-artifact/v1",family:"validate",phase:"prospective",context:$c[0],data:{proof:$proof}}' \
    >"${_ntm_protocol_work}/artifact.json" || return
  ntm_protocol::result validate "${proof}"
}

ntm_protocol::backend() {
  local phase="$1" family="$2" work="$3" project="$4"
  case "${phase}" in plan | expand | build | recheck) ;; *) return 64 ;; esac
  case "${family}" in prepare | compose | handoff | validate) ;; *) return 64 ;; esac
  ntm_protocol::init_backend "${work}" "${project}" || return
  case "${phase}" in
    plan) ntm_protocol::plan "${family}" ;;
    expand) ntm_protocol::expand "${family}" ;;
    build)
      "ntm_protocol::${family}" || return
      ntm_protocol::schema_valid "${work}/artifact.json" ntm-protocol-artifact.schema.json || return
      ntm_protocol::schema_valid "${work}/result.json" ntm-protocol-result.schema.json
      ;;
    recheck)
      jq '.context' "${work}/artifact.json" >"${work}/context.json" || return
      jq '.context.workers' "${work}/artifact.json" >"${work}/workers.json" || return
      ntm_protocol::result "${family}" "$(ntm_protocol::proof "${family}")"
      ;;
  esac
}

if [[ "${BASH_SOURCE[0]}" == "$0" ]]; then
  set -euo pipefail
  if [[ "${1:-}" == backend && $# == 5 ]]; then
    shift
    ntm_protocol::backend "$@"
  else
    ntm_protocol::main "$@"
  fi
fi
