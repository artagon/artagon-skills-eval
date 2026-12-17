#!/usr/bin/env bash
# Bash 3.2 protocol file operations. Cooperating writers use one finite project
# lock. Path checks detect observed changes; they are not descriptor isolation.
# READY is an atomic single-file manifest, not atomic directory publication.

ntm_protocol_files::fail() {
  local kind="$1" code="${2:-65}"
  printf '{"schema":"artagon-ntm-protocol-result/v1","status":"refused","error":{"class":"%s","field":"resources"}}\n' "${kind}"
  return "${code}"
}

# Backend diagnostics are private input. Only a closed, bounded refusal kind
# declared by the public result schema may select a regenerated public class.
ntm_protocol_files::phase_refusal() {
  local code="$1" error="${2:-${_ntm_protocol_files_work}/phase.err}" kind=input_invalid candidate size
  if [[ "${_ntm_protocol_files_phase_refusable:-0}" == 1 ]]; then
    size="$(wc -c <"${error}")" || size=0
    if ((size > 0 && size <= 4096)); then
      candidate="$(jq -er -s --slurpfile public "${NTM_PROTOCOL_SCHEMA_DIR}/ntm-protocol-result.schema.json" '
        select(length == 1) | .[0]
        | select(type == "object" and (keys|sort) == ["error","status"] and .status == "refused")
        | select((.error|type) == "object" and (.error|keys|sort) == ["kind","path"]
          and .error.path == "$" and (.error.kind|type) == "string"
          and (.error.kind|test("^[a-z][a-z0-9_]{0,63}$")))
        | .error.kind as $kind
        | select(($public|length) == 1 and any($public[0].oneOf[];
          (.properties.error.properties.class.enum? // []) | index($kind) != null))
        | $kind' "${error}" 2>/dev/null)" || candidate=''
      [[ -z "${candidate}" ]] || kind="${candidate}"
    fi
  fi
  ntm_protocol_files::fail "${kind}" "${code}"
}

ntm_protocol_files::path() {
  local root="$1" relative="$2" parent
  [[ "${root}" == /* && -n "${relative}" && "${relative}" != /* && "${relative}" != *\\* ]] || return 65
  case "/${relative}/" in */../* | */./* | *//*) return 65 ;; esac
  [[ ! "${relative}" =~ [[:cntrl:]] && "${relative}" != *\** && "${relative}" != *\?* && "${relative}" != *\[* && "${relative}" != *\]* ]] || return 65
  parent="${relative%/*}"
  [[ "${parent}" != "${relative}" ]] || parent=''
  ntm_config::chain "${root}${parent:+/${parent}}" >/dev/null 2>&1
}

ntm_protocol_files::parents() {
  local root="$1" relative="$2" part current="${1}" rest="$2"
  ntm_config::chain "${root}" >/dev/null 2>&1 || return 65
  [[ -n "${relative}" ]] || return 0
  case "/${relative}/" in */../* | */./* | *//*) return 65 ;; esac
  [[ "${relative}" != /* && "${relative}" != *\\* && ! "${relative}" =~ [[:cntrl:]] ]] || return 65
  while [[ -n "${rest}" ]]; do
    part="${rest%%/*}"
    if [[ "${rest}" == */* ]]; then rest="${rest#*/}"; else rest=""; fi
    [[ -n "${part}" && "${part}" != . && "${part}" != .. ]] || return 65
    current="${current}/${part}"
    [[ ! -L "${current}" ]] || return 65
    if [[ ! -e "${current}" ]]; then (umask 077 && mkdir -- "${current}") || return 65; fi
    [[ -d "${current}" ]] || return 65
  done
}

# Copy bounded regular bytes and compare the existing snapshot helper before
# and after. A concurrent uncooperative pathname swap is not excluded.
ntm_protocol_files::file() {
  local source="$1" destination="$2" limit="$3" before after size inode mode
  ntm_config::chain "${source%/*}" >/dev/null 2>&1 || return 65
  [[ -f "${source}" && ! -L "${source}" ]] || return 65
  size="$(wc -c <"${source}")" || return 65
  ((size <= limit)) || { ntm_protocol::refuse resource_limit; return 65; }
  ntm_config::snapshot "${source%/*}" "${source##*/}" 1 >/dev/null 2>&1 || return 65
  before="${NTM_CONFIG_SNAP_SHA}"; inode="${NTM_CONFIG_ST_INODE}"; mode="${NTM_CONFIG_SNAP_MODE}"
  (umask 077 && head -c "$((limit + 1))" -- "${source}" >"${destination}") || return 65
  size="$(wc -c <"${destination}")" || return 65
  ((size <= limit)) || { ntm_protocol::refuse resource_limit; return 65; }
  after="$(ntm_workspace::sha256 <"${destination}")" || return 65
  [[ "${after}" == "${before}" ]] || return 65
  ntm_config::chain "${source%/*}" >/dev/null 2>&1 || return 65
  ntm_config::snapshot "${source%/*}" "${source##*/}" 1 >/dev/null 2>&1 || return 65
  [[ "${NTM_CONFIG_SNAP_SHA}" == "${before}" && "${NTM_CONFIG_ST_INODE}" == "${inode}" && "${NTM_CONFIG_SNAP_MODE}" == "${mode}" ]] || return 65
  jq -nc --arg sha "${before}" --arg inode "${inode}" --argjson mode "${mode}" --argjson size "${size}" \
    '{kind:"file",sha256:$sha,inode:$inode,mode:$mode,size:$size}'
}

ntm_protocol_files::tree() {
  local absolute="$1" destination="$2" limit="$3" max="$4" json_only="$5"
  local entry relative metadata count=0 total=0 entries='[]' root_mode hash listing_code=0
  ntm_config::chain "${absolute}" >/dev/null 2>&1 || return 65
  ntm_config::lstat "${absolute}" || return 65
  root_mode="${NTM_CONFIG_ST_MODE}"
  mkdir -p -- "${destination}" || return 65
  # Bound the pathname stream as well as entry count and file bytes.
  if [[ "${json_only}" == 1 ]]; then
    find "${absolute}" -mindepth 1 -maxdepth 1 -name '*.json' -print0 \
      | head -c 1048577 >"${_ntm_protocol_files_work}/listing" || listing_code=$?
  else
    find "${absolute}" -mindepth 1 -print0 | head -c 1048577 >"${_ntm_protocol_files_work}/listing" || listing_code=$?
  fi
  (($(wc -c <"${_ntm_protocol_files_work}/listing") <= 1048576)) || { ntm_protocol::refuse resource_limit; return 65; }
  ((listing_code == 0)) || return 65
  while IFS= read -r -d '' entry; do
    count=$((count + 1)); ((count <= max)) || { ntm_protocol::refuse resource_limit; return 65; }
    relative="${entry#"${absolute}/"}"
    [[ ! -L "${entry}" ]] || return 65
    if [[ -d "${entry}" && "${json_only}" == 0 ]]; then
      ntm_config::chain "${entry}" >/dev/null 2>&1 || return 65
      ntm_config::lstat "${entry}" || return 65
      metadata="$(jq -nc --arg path "${relative}" --argjson mode "${NTM_CONFIG_ST_MODE}" '{path:$path,kind:"directory",mode:$mode}')" || return 65
    elif [[ -f "${entry}" ]]; then
      metadata="$(ntm_protocol_files::file "${entry}" "${_ntm_protocol_files_work}/capture" "$((limit - total))")" || return 65
      total=$((total + $(printf '%s\n' "${metadata}" | jq -r '.size')))
      if [[ "${json_only}" == 1 ]]; then cp -- "${_ntm_protocol_files_work}/capture" "${destination}/${relative}" || return 65; fi
      metadata="$(printf '%s\n' "${metadata}" | jq -c --arg path "${relative}" 'del(.inode) + {path:$path}')" || return 65
    else return 65; fi
    entries="$(printf '%s\n' "${entries}" | jq -c --argjson e "${metadata}" '. + [$e]')" || return 65
  done <"${_ntm_protocol_files_work}/listing"
  entries="$(printf '%s\n' "${entries}" | jq -cS 'sort_by(.path)')" || return 65
  hash="$(jq -ncS --argjson mode "${root_mode}" --argjson entries "${entries}" '{mode:$mode,entries:$entries}' | ntm_workspace::sha256)" || return 65
  jq -nc --arg sha "${hash}" --argjson mode "${root_mode}" --argjson size "${total}" --argjson entries "${entries}" \
    '{kind:"directory",mode:$mode,size:$size,sha256:$sha,entries:$entries}'
}

# Verify the materialized manifest and files. Publication uses this internal
# step under the held project lock before committing a collision claim.
ntm_protocol_files::operation_files() {
  local directory="$1" destination="$2" record path expected metadata ready="${_ntm_protocol_files_work}/ready-read.json"
  ntm_protocol_files::file "${directory}/READY" "${ready}" 1048576 >/dev/null || return 73
  jq -e 'type == "object" and (keys|sort) == ["family","files","input_sha256","schema"]
    and .schema == "artagon-ntm-protocol-operation-shell/v1"
    and (.family == "prepare" or .family == "compose" or .family == "handoff" or .family == "validate")
    and (.input_sha256|type) == "string" and (.input_sha256|test("^[0-9a-f]{64}$"))
    and (.files|type) == "array" and (.files|length) >= 3 and (.files|length) <= 100
    and ([.files[].path]|unique|length) == (.files|length)
    and all(.files[]; (keys|sort) == ["mode","path","sha256","size"] and .mode == 384
      and (.path|type) == "string" and (.path|length) > 0 and (.path|length) <= 512 and .path != "READY"
      and (.path|test("^/|/$|//|(^|/)\\.\\.?(/|$)|[\\\\*?\\[\\]\u0000-\u001f\u007f]")|not)
      and (.sha256|type) == "string" and (.sha256|test("^[0-9a-f]{64}$"))
      and (.size|type) == "number" and (.size|floor) == .size and .size >= 0 and .size <= 4194304)
    and ([.files[].path] | index("request.json") != null and index("artifact.json") != null and index("result.json") != null)' "${ready}" >/dev/null 2>&1 || return 73
  while IFS= read -r record; do
    path="$(printf '%s\n' "${record}" | jq -r '.path')" || return 73
    ntm_protocol_files::path "${directory}" "${path}" || return 73
    metadata="$(ntm_protocol_files::file "${directory}/${path}" "${_ntm_protocol_files_work}/retained-file" 4194304)" || return 73
    expected="$(printf '%s\n' "${record}" | jq -cS 'del(.path)')" || return 73
    [[ "$(printf '%s\n' "${metadata}" | jq -cS 'del(.kind,.inode)')" == "${expected}" ]] || return 73
    case "${path}" in artifact.json | result.json)
      [[ -z "${destination}" ]] || cp -- "${_ntm_protocol_files_work}/retained-file" "${destination}/${path}" || return 73 ;;
    esac
  done < <(jq -c '.files[]' "${ready}")
}

ntm_protocol_files::read_operation() {
  local directory="$1" destination="$2" project="$3" claim input artifact operation
  local result="${_ntm_protocol_files_work}/operation-result.json"
  local ready="${_ntm_protocol_files_work}/ready-read.json"
  ntm_protocol_files::operation_files "${directory}" "${destination}" || return 73
  if jq -e '.family == "compose"' "${ready}" >/dev/null; then
    ntm_protocol_files::file "${directory}/result.json" "${result}" 4194304 >/dev/null || return 73
    ntm_protocol_files::file "${directory}/artifact.json" "${_ntm_protocol_files_work}/operation-artifact.json" 4194304 >/dev/null || return 73
    if jq -e 'has("collision_key")' "${result}" >/dev/null \
      || jq -e '.data.kind == "event"' "${_ntm_protocol_files_work}/operation-artifact.json" >/dev/null; then
      [[ "${directory}" == "${project}/"* ]] || return 73
      operation="${directory#"${project}/"}"
      jq -e '.collision_key | select(type == "string" and length > 0 and length <= 512)' "${result}" >/dev/null || return 73
      claim="$(jq -r '.collision_key' "${result}" | ntm_workspace::sha256)" || return 73
      input="$(jq -er '.input_sha256' "${ready}")" || return 73
      artifact="$(jq -er '.files[] | select(.path == "artifact.json") | .sha256' "${ready}")" || return 73
      ntm_protocol_files::file "${project}/.ntm/protocol-retention/collisions/${claim}.json" \
        "${_ntm_protocol_files_work}/operation-claim.json" 4096 >/dev/null || return 73
      jq -e -s --arg operation "${operation}" --arg input "${input}" --arg artifact "${artifact}" '
        length == 1 and (.[0] | type == "object" and (keys|sort) == ["artifact_sha256","input_sha256","operation"]
          and .operation == $operation and .input_sha256 == $input and .artifact_sha256 == $artifact)' \
        "${_ntm_protocol_files_work}/operation-claim.json" >/dev/null 2>&1 || return 73
    fi
  fi
}

ntm_protocol_files::capture() {
  local spec="$1" destination="$2" root path kind optional limit max absolute metadata rc=0
  root="$(jq -r --arg root "$(printf '%s\n' "${spec}" | jq -r '.root')" '.roots[$root]' "${_ntm_protocol_files_work}/plan.json")" || return 65
  path="$(printf '%s\n' "${spec}" | jq -r '.path')"; kind="$(printf '%s\n' "${spec}" | jq -r '.kind')"
  optional="$(printf '%s\n' "${spec}" | jq -r '.optional')"; limit="$(printf '%s\n' "${spec}" | jq -r '.max_bytes')"
  max="$(printf '%s\n' "${spec}" | jq -r '.max_entries')"; absolute="${root}/${path}"
  ntm_protocol_files::path "${root}" "${path}" || rc=$?
  [[ "${rc}" == 0 || "${rc}" == 2 ]] || return 65
  [[ ! -L "${absolute}" ]] || return 65
  if ((rc == 2)) || [[ ! -e "${absolute}" ]]; then
    [[ "${optional}" == true ]] || { ntm_protocol::refuse resource_missing; return 65; }
    if [[ "${kind}" == digest ]]; then
      jq -ncS --arg path "${path}" '{kind:"missing",path:$path}' >"${destination}" || return 65
      metadata="$(ntm_workspace::sha256 <"${destination}")" || return 65
      jq --arg sha "${metadata}" '. + {sha256:$sha}' "${destination}" >"${destination}.next" || return 65
      mv -- "${destination}.next" "${destination}" || return 65
      cat -- "${destination}"
    else printf '{"missing":true}\n'; fi
    return 0
  fi
  ((rc == 0)) || return 65
  case "${kind}" in
    file) ntm_protocol_files::file "${absolute}" "${destination}" "${limit}" ;;
    operation)
      ntm_protocol_files::read_operation "${absolute}" '' "$(jq -er '.roots.project' "${_ntm_protocol_files_work}/plan.json")" 2>/dev/null || { ntm_protocol::refuse operation_incomplete 73; return 73; }
      metadata="$(ntm_protocol_files::file "${absolute}/artifact.json" "${destination}" 4194304)" || return 73
      jq -nc --arg sha "$(ntm_workspace::sha256 <"${_ntm_protocol_files_work}/ready-read.json")" --argjson artifact "${metadata}" '{kind:"operation",manifest_sha256:$sha,artifact:$artifact}' ;;
    directory) ntm_protocol_files::tree "${absolute}" "${destination}" "${limit}" "${max}" 1 ;;
    digest)
      if [[ -d "${absolute}" ]]; then metadata="$(ntm_protocol_files::tree "${absolute}" "${destination}.tree" "${limit}" "${max}" 0)" || return 65
      else metadata="$(ntm_protocol_files::file "${absolute}" "${_ntm_protocol_files_work}/capture" "${limit}")" || return 65; fi
      printf '%s\n' "${metadata}" >"${destination}" || return 65
      printf '%s\n' "${metadata}"
      ;;
    *) return 65 ;;
  esac
}

ntm_protocol_files::plan_ok() {
  jq -e --arg project "$1" 'type == "object" and (keys|sort) == ["resources","roots"]
    and (.roots|keys|sort) == ["controller","mail","project"] and .roots.project == $project
    and all(.roots[]; type == "string" and startswith("/")) and (.resources|type) == "array" and (.resources|length) <= 128
    and ([.resources[].name]|unique|length) == (.resources|length)
    and all(.resources[]; (keys|sort) == ["kind","max_bytes","max_entries","name","optional","path","root"]
      and (.name|test("^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")) and (.root == "project" or .root == "controller" or .root == "mail")
      and (.kind == "file" or .kind == "operation" or .kind == "directory" or .kind == "digest")
      and (.path|type) == "string" and (.path|length) > 0 and (.path|length) <= 4096
      and (.path|test("^/|/$|//|(^|/)\\.\\.?(/|$)|[\\\\*?\\[\\]\u0000-\u001f\u007f]")|not)
      and (.optional|type) == "boolean"
      and (.max_bytes|type) == "number" and (.max_bytes|floor) == .max_bytes and .max_bytes > 0 and .max_bytes <= 67108864
      and (.max_entries|type) == "number" and (.max_entries|floor) == .max_entries and .max_entries > 0 and .max_entries <= 1000)' \
    "${_ntm_protocol_files_work}/plan.json" >/dev/null 2>&1 || return 70
  if [[ -f "${_ntm_protocol_files_work}/plan-accepted.json" ]]; then
    jq -e --slurpfile old "${_ntm_protocol_files_work}/plan-accepted.json" \
      '.roots == $old[0].roots and .resources[:($old[0].resources|length)] == $old[0].resources' \
      "${_ntm_protocol_files_work}/plan.json" >/dev/null 2>&1 || return 70
  fi
  cp -- "${_ntm_protocol_files_work}/plan.json" "${_ntm_protocol_files_work}/plan-accepted.json"
}

ntm_protocol_files::snapshots() {
  local verify="${1:-0}" spec name metadata old
  while IFS= read -r spec; do
    name="$(printf '%s\n' "${spec}" | jq -r '.name')" || return 65
    old="$(jq -c --arg name "${name}" '.[$name] // null' "${_ntm_protocol_files_work}/snapshots.json")" || return 65
    if [[ "${old}" != null && "${verify}" == 0 ]]; then
      [[ "$(printf '%s\n' "${old}" | jq -cS '.spec')" == "$(printf '%s\n' "${spec}" | jq -cS .)" ]] || return 65
      continue
    fi
    metadata="$(ntm_protocol_files::capture "${spec}" "${_ntm_protocol_files_work}/$([[ "${verify}" == 1 ]] && printf verify || printf resources)/${name}")" || return $?
    if [[ "${verify}" == 1 ]]; then
      [[ "$(printf '%s\n' "${metadata}" | jq -cS .)" == "$(printf '%s\n' "${old}" | jq -cS '.metadata')" ]] || return 65
    else
      jq --arg name "${name}" --argjson spec "${spec}" --argjson metadata "${metadata}" \
        '.[$name]={spec:$spec,metadata:$metadata}' "${_ntm_protocol_files_work}/snapshots.json" >"${_ntm_protocol_files_work}/snapshots.next" || return 65
      mv -- "${_ntm_protocol_files_work}/snapshots.next" "${_ntm_protocol_files_work}/snapshots.json" || return 65
    fi
  done < <(jq -c '.resources[]' "${_ntm_protocol_files_work}/plan.json")
}

# Snapshot capture has no stdout payload. Bound and retain its combined private
# diagnostics, then regenerate only the same closed public refusal as phases.
# The run subshell supplies pipefail; resource state is retained in private files.
ntm_protocol_files::snapshot_inputs() {
  local code=0
  _ntm_protocol_files_phase_refusable=0
  ntm_protocol_files::snapshots 2>&1 | head -c 4097 >"${_ntm_protocol_files_work}/capture.err" || code=$?
  ((code != 0)) || return 0
  _ntm_protocol_files_phase_refusable=1
  ntm_protocol_files::phase_refusal "${code}" "${_ntm_protocol_files_work}/capture.err"
}

ntm_protocol_files::phase() {
  local phase="$1" family="$2" project="$3" code=0 marker="${_ntm_protocol_files_work}/phase-timeout" fifo="${_ntm_protocol_files_work}/phase-wd.fifo" size
  _ntm_protocol_files_phase_refusable=0
  rm -f -- "${marker}" "${fifo}" || return 70
  mkfifo "${fifo}" || return 70
  exec 4<>"${fifo}"
  # Use the existing Agent Mail owned-child/watchdog pattern. No descendant
  # quiescence is inferred from waiting for this direct child.
  (
    exec 4>&- 3>&-
    trap - EXIT INT TERM HUP
    ulimit -f 8192 || exit 70
    ntm_protocol::backend "${phase}" "${family}" "${_ntm_protocol_files_work}" "${project}"
  ) >"${_ntm_protocol_files_work}/phase.out" 2>"${_ntm_protocol_files_work}/phase.err" </dev/null &
  _ntm_protocol_files_child=$!
  ntm_protocol_files::watchdog "${_ntm_protocol_files_child}" "${marker}" <&4 >/dev/null 2>&1 3>&- 4>&- &
  _ntm_protocol_files_timer=$!
  wait "${_ntm_protocol_files_child}" || code=$?
  printf 'done\n' >&4 2>/dev/null || :
  exec 4>&-
  kill -TERM "${_ntm_protocol_files_timer}" 2>/dev/null || :
  wait "${_ntm_protocol_files_timer}" 2>/dev/null || :
  rm -f -- "${fifo}"
  _ntm_protocol_files_child=''; _ntm_protocol_files_timer=''
  [[ ! -e "${marker}" ]] || return 70
  size=$(($(wc -c <"${_ntm_protocol_files_work}/phase.out") + $(wc -c <"${_ntm_protocol_files_work}/phase.err")))
  ((size <= 4194304)) || return 70
  _ntm_protocol_files_phase_refusable=1
  return "${code}"
}

ntm_protocol_files::watchdog() {
  local child="$1" marker="$2" line='' rc=0 start="${SECONDS}"
  trap - EXIT
  trap 'exit 0' TERM INT HUP
  IFS= read -r -t 60 line || rc=$?
  if [[ "${line}" == done || "${rc}" == 0 ]]; then
    return 0
  fi
  if ((rc <= 128 && SECONDS - start < 59)); then
    return 0
  fi
  if ! kill -0 "${child}" 2>/dev/null; then
    return 0
  fi
  : >"${marker}"
  kill -TERM "${child}" 2>/dev/null || return 0
  sleep 1
  kill -KILL "${child}" 2>/dev/null || :
}

ntm_protocol_files::cleanup() {
  local code=$?
  if [[ -n "${_ntm_protocol_files_owner_pid:-}" && -n "${BASHPID:-}" && "${BASHPID}" != "${_ntm_protocol_files_owner_pid}" ]]; then
    return 0
  fi
  trap - EXIT
  if [[ -n "${_ntm_protocol_files_child:-}" ]]; then
    kill -TERM "${_ntm_protocol_files_child}" 2>/dev/null || :
    kill -KILL "${_ntm_protocol_files_child}" 2>/dev/null || :
    wait "${_ntm_protocol_files_child}" 2>/dev/null || :
  fi
  if [[ -n "${_ntm_protocol_files_timer:-}" ]]; then
    kill -TERM "${_ntm_protocol_files_timer}" 2>/dev/null || :
    wait "${_ntm_protocol_files_timer}" 2>/dev/null || :
  fi
  exec 4>&- 2>/dev/null || :
  if [[ "${_ntm_protocol_files_waiting_lock:-0}" == 1 && "${code}" != 0 ]]; then
    ntm_protocol_files::fail operation_busy 73 || :
    code=73
  fi
  if declare -F ntm_swarm_state::release_held_locks >/dev/null 2>&1; then
    ntm_swarm_state::release_held_locks || :
  fi
  [[ -z "${_ntm_protocol_files_work:-}" ]] || rm -rf -- "${_ntm_protocol_files_work}"
  exit "${code}"
}

ntm_protocol_files::run() (
  set -euo pipefail
  local family="$1" project="$2" request="$3" output="${4:-}" op input_sha artifact_sha record file meta files='[]' retained=0 code=0 lower root_value claim='' claim_path='' claim_stage parent ready
  _ntm_protocol_files_child=''; _ntm_protocol_files_timer=''; _ntm_protocol_files_waiting_lock=0
  _ntm_protocol_files_work="$(mktemp -d "${TMPDIR:-/tmp}/ntm-protocol.XXXXXX")" || return 70
  _ntm_protocol_files_work="$(cd "${_ntm_protocol_files_work}" && pwd -P)" || return 70
  chmod 700 "${_ntm_protocol_files_work}" || return 70
  _ntm_protocol_files_owner_pid="${BASHPID:-}"
  trap 'ntm_protocol_files::cleanup' EXIT
  trap 'exit 130' INT
  trap 'exit 143' TERM
  trap 'exit 129' HUP
  ntm_protocol::init_backend "${_ntm_protocol_files_work}" "${project}" || return 69
  # shellcheck source=plugins/artagon-ntm-swarm/scripts/lib/ntm_swarm_state.sh
  source "${NTM_PROTOCOL_LIB_DIR}/ntm_swarm_state.sh" || return 69
  # shellcheck source=plugins/artagon-ntm-swarm/scripts/ntm_config.sh
  source "${NTM_PROTOCOL_LIB_DIR%/lib}/ntm_config.sh" || return 69
  ntm_config::init || return 69
  mkdir "${_ntm_protocol_files_work}/resources" "${_ntm_protocol_files_work}/verify" || return 70
  printf '{}\n' >"${_ntm_protocol_files_work}/snapshots.json"
  if [[ "${request}" == - ]]; then head -c 1048577 >"${_ntm_protocol_files_work}/raw.json" || return 65
  else
    [[ "${request}" == "${project}/"* ]] || { ntm_protocol_files::fail path_scope; return 65; }
    ntm_protocol_files::path "${project}" "${request#"${project}/"}" \
      || { ntm_protocol_files::fail path_scope; return 65; }
    ntm_protocol_files::file "${request}" "${_ntm_protocol_files_work}/raw.json" 1048576 >/dev/null 2>&1 || { ntm_protocol_files::fail input_invalid; return 65; }
  fi
  (($(wc -c <"${_ntm_protocol_files_work}/raw.json") <= 1048576)) || { ntm_protocol_files::fail input_limit; return 65; }
  jq -ceS -s 'select(length == 1 and (.[0]|type) == "object") | .[0]
    | select(all(paths; length <= 32)) | select(all(..|arrays;length <= 1000)) | select(all(..|objects;length <= 1000))' \
    "${_ntm_protocol_files_work}/raw.json" >"${_ntm_protocol_files_work}/request.json" 2>/dev/null || { ntm_protocol_files::fail invalid_json; return 65; }
  op="$(jq -er '.operation_id | select(type == "string" and test("^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$"))' "${_ntm_protocol_files_work}/request.json")" || { ntm_protocol_files::fail invalid_request; return 65; }
  output="${output:-scratch/ntm-protocol/${op}}"
  lower="$(printf '%s' "${output}" | LC_ALL=C tr '[:upper:]' '[:lower:]')"
  case "/${lower}/" in */.git/* | */.beads/* | */.ntm/protocol-retention/*) ntm_protocol_files::fail path_scope; return 65 ;; esac
  # A missing output parent is permitted, but traversal and symlinks are not.
  code=0; ntm_protocol_files::path "${project}" "${output}" || code=$?
  [[ "${code}" == 0 || "${code}" == 2 ]] || { ntm_protocol_files::fail path_scope; return 65; }
  jq -nc --arg output "${output}" '{output:$output}' >"${_ntm_protocol_files_work}/operation.json"
  ntm_protocol_files::phase plan "${family}" "${project}" || { code=$?; ntm_protocol_files::phase_refusal "${code}"; return "${code}"; }
  ntm_protocol_files::plan_ok "${project}" || { ntm_protocol_files::fail backend_contract 70; return 70; }
  while IFS= read -r root_value; do
    lower="$(printf '%s\n' "${project}/${output}" | LC_ALL=C tr '[:upper:]' '[:lower:]')"
    root_value="$(printf '%s' "${root_value}" | LC_ALL=C tr '[:upper:]' '[:lower:]')"
    [[ "${lower}" != "${root_value}" && "${lower}" != "${root_value}/"* ]] || { ntm_protocol_files::fail path_scope; return 65; }
  done < <(jq -r '.roots.controller,.roots.mail' "${_ntm_protocol_files_work}/plan.json")
  ntm_protocol_files::parents "${project}" .ntm/protocol-retention || { ntm_protocol_files::fail path_scope; return 65; }
  _ntm_protocol_files_waiting_lock=1
  NTM_SWARM_STATE_LOCK_WAIT=5 ntm_swarm_state::lock "${project}/.ntm/protocol-retention/protocol" .lock \
    2>"${_ntm_protocol_files_work}/lock.err" || { _ntm_protocol_files_waiting_lock=0; ntm_protocol_files::fail operation_busy 73; return 73; }
  _ntm_protocol_files_waiting_lock=0
  input_sha="$(jq -ncS --arg family "${family}" --arg project "${project}" --arg output "${output}" --slurpfile r "${_ntm_protocol_files_work}/request.json" \
    '{family:$family,project:$project,output:$output,request:$r[0]}' | ntm_workspace::sha256)" || return 70
  if [[ -e "${project}/${output}" || -L "${project}/${output}" ]]; then
    ntm_protocol_files::read_operation "${project}/${output}" "${_ntm_protocol_files_work}" "${project}" 2>/dev/null || { ntm_protocol_files::fail operation_incomplete 73; return 73; }
    jq -e --arg family "${family}" --arg sha "${input_sha}" '.family == $family and .input_sha256 == $sha' "${_ntm_protocol_files_work}/ready-read.json" >/dev/null \
      || { ntm_protocol_files::fail operation_conflict 73; return 73; }
    cp "${_ntm_protocol_files_work}/result.json" "${_ntm_protocol_files_work}/retained-result.json" || return 70
    retained=1
  fi
  ntm_protocol_files::snapshot_inputs || return $?
  ntm_protocol_files::phase expand "${family}" "${project}" || { code=$?; ntm_protocol_files::phase_refusal "${code}"; return "${code}"; }
  ntm_protocol_files::plan_ok "${project}" || return 70
  ntm_protocol_files::snapshot_inputs || return $?
  if [[ "${family}" != prepare ]]; then
    ntm_protocol_files::phase expand "${family}" "${project}" || { code=$?; ntm_protocol_files::phase_refusal "${code}"; return "${code}"; }
    ntm_protocol_files::plan_ok "${project}" || return 70
    ntm_protocol_files::snapshot_inputs || return $?
  fi
  if ((retained)); then ntm_protocol_files::phase recheck "${family}" "${project}" || { code=$?; ntm_protocol_files::phase_refusal "${code}"; return "${code}"; }
  else ntm_protocol_files::phase build "${family}" "${project}" || { code=$?; ntm_protocol_files::phase_refusal "${code}"; return "${code}"; }; fi
  ntm_protocol_files::snapshots 1 >/dev/null 2>&1 || { ntm_protocol_files::fail source_changed; return 65; }
  artifact_sha="$(ntm_workspace::sha256 <"${_ntm_protocol_files_work}/artifact.json")" || return 70
  record="${_ntm_protocol_files_work}/result.json"; ((retained == 0)) || record="${_ntm_protocol_files_work}/retained-result.json"
  if jq -e 'has("collision_key")' "${record}" >/dev/null; then
    claim="$(jq -r '.collision_key' "${record}" | ntm_workspace::sha256)" || return 70
    claim_path="${project}/.ntm/protocol-retention/collisions/${claim}.json"
    ntm_protocol_files::parents "${project}" .ntm/protocol-retention/collisions 2>/dev/null || { ntm_protocol_files::fail path_scope 65; return 65; }
    jq -nc --arg operation "${output}" --arg input "${input_sha}" --arg artifact "${artifact_sha}" \
      '{operation:$operation,input_sha256:$input,artifact_sha256:$artifact}' >"${_ntm_protocol_files_work}/claim.json"
    if [[ -e "${claim_path}" || -L "${claim_path}" ]]; then
      ntm_protocol_files::file "${claim_path}" "${_ntm_protocol_files_work}/claim-read.json" 4096 >/dev/null 2>&1 || { ntm_protocol_files::fail operation_integrity 73; return 73; }
      [[ "${retained}" == 1 && "$(jq -cS . "${_ntm_protocol_files_work}/claim.json")" == "$(jq -cS . "${_ntm_protocol_files_work}/claim-read.json")" ]] \
        || { ntm_protocol_files::fail operation_conflict 73; return 73; }
    elif ((retained)); then ntm_protocol_files::fail operation_integrity 73; return 73; fi
  fi
  if ((retained == 0)); then
    parent="${output%/*}"; [[ "${parent}" != "${output}" ]] || parent=''
    ntm_protocol_files::parents "${project}" "${parent}" 2>/dev/null || { ntm_protocol_files::fail path_scope 65; return 65; }
    (umask 077 && mkdir -- "${project}/${output}") 2>/dev/null || { ntm_protocol_files::fail operation_conflict 73; return 73; }
    while IFS= read -r file; do
      ntm_protocol_files::path "${_ntm_protocol_files_work}" "${file}" 2>/dev/null || { ntm_protocol_files::fail path_scope 65; return 65; }
      [[ "${file}" != */* ]] || ntm_protocol_files::parents "${project}/${output}" "${file%/*}" 2>/dev/null || { ntm_protocol_files::fail path_scope 65; return 65; }
      ntm_config::exclusive "${project}/${output}/${file}" "${_ntm_protocol_files_work}/${file}" 384 2>/dev/null || { ntm_protocol_files::fail operation_incomplete 73; return 73; }
      meta="$(ntm_protocol_files::file "${project}/${output}/${file}" "${_ntm_protocol_files_work}/published-check" 4194304 2>/dev/null)" || { ntm_protocol_files::fail operation_incomplete 73; return 73; }
      files="$(printf '%s\n' "${files}" | jq -c --arg file "${file}" --argjson meta "${meta}" '. + [($meta | del(.kind,.inode) | .path=$file)]' 2>/dev/null)" || { ntm_protocol_files::fail operation_incomplete 70; return 70; }
    done < <(jq -r '.files + ["request.json","artifact.json","result.json"] | unique[]' "${_ntm_protocol_files_work}/result.json")
    local self_pid
    ntm_swarm_state::_self_pid
    self_pid="${_NTM_SWARM_STATE_SELF_PID}"
    ready="${project}/${output}/.ready-${self_pid}-${RANDOM}${RANDOM}"
    jq -nc --arg family "${family}" --arg sha "${input_sha}" --argjson files "${files}" \
      '{schema:"artagon-ntm-protocol-operation-shell/v1",family:$family,input_sha256:$sha,files:$files}' \
      2>/dev/null | ntm_swarm_state::write_record "${ready}" 2>/dev/null || { ntm_protocol_files::fail operation_incomplete 73; return 73; }
    [[ ! -e "${project}/${output}/READY" && ! -L "${project}/${output}/READY" ]] || { ntm_protocol_files::fail operation_incomplete 73; return 73; }
    ln -- "${ready}" "${project}/${output}/READY" 2>/dev/null || { ntm_protocol_files::fail operation_incomplete 73; return 73; }
    rm -f -- "${ready}" 2>/dev/null || { ntm_protocol_files::fail operation_incomplete 73; return 73; }
    ntm_protocol_files::operation_files "${project}/${output}" '' >/dev/null 2>&1 || { ntm_protocol_files::fail operation_incomplete 73; return 73; }
    if [[ -n "${claim_path}" ]]; then
      # The private complete file and its committed name share a filesystem.
      # A failed link leaves no claim; a failed unlink may leave nlink=2, which
      # the existing snapshot contract explicitly permits.
      claim_stage="${project}/.ntm/protocol-retention/collisions/.claim-${self_pid}-${RANDOM}${RANDOM}"
      ntm_config::exclusive "${claim_stage}" "${_ntm_protocol_files_work}/claim.json" 384 2>/dev/null || { ntm_protocol_files::fail operation_incomplete 73; return 73; }
      ntm_protocol_files::file "${claim_stage}" "${_ntm_protocol_files_work}/claim-publish-check" 4096 >/dev/null 2>&1 || { ntm_protocol_files::fail operation_incomplete 73; return 73; }
      cmp -s "${_ntm_protocol_files_work}/claim.json" "${_ntm_protocol_files_work}/claim-publish-check" 2>/dev/null || { ntm_protocol_files::fail operation_incomplete 73; return 73; }
      [[ ! -e "${claim_path}" && ! -L "${claim_path}" ]] || { ntm_protocol_files::fail operation_incomplete 73; return 73; }
      ln -- "${claim_stage}" "${claim_path}" 2>/dev/null || { ntm_protocol_files::fail operation_incomplete 73; return 73; }
      rm -f -- "${claim_stage}" 2>/dev/null || { ntm_protocol_files::fail operation_incomplete 73; return 73; }
    fi
    ntm_protocol_files::read_operation "${project}/${output}" '' "${project}" >/dev/null 2>&1 || { ntm_protocol_files::fail operation_incomplete 73; return 73; }
  fi
  jq -nc --slurpfile r "${_ntm_protocol_files_work}/result.json" --slurpfile a "${_ntm_protocol_files_work}/artifact.json" \
    --rawfile exact "${_ntm_protocol_files_work}/artifact.json" --arg sha "${artifact_sha}" --arg operation "${output}" --arg family "${family}" --argjson retained "${retained}" '
    $r[0] + {schema:"artagon-ntm-protocol-result/v1",status:(if $retained == 1 then "retained" elif $family == "validate" then "validated" else "generated" end),
      operation:$operation,artifact:$a[0],artifact_json:$exact,artifact_sha256:$sha}'
)
