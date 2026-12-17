#!/usr/bin/env bash
# Config, robot-output, and small query commands for ntm_swarm_state.sh.
# Sourceable on Bash 3.2; the executable dispatcher owns shell options.

if ! declare -F ntm_swarm_state::_is_stage1_spec >/dev/null 2>&1; then
  ntm_swarm_state::_is_stage1_spec() {
    local rest="${1-}" item role_part
    [[ -n "${rest}" && "${rest}" == *#* ]] || return 1
    while :; do
      item="${rest%%,*}"
      if [[ "${item}" == *#* ]]; then
        role_part="${item#*#}"
        if [[ "${role_part}" == *+* || "${role_part}" == *:* ]]; then
          return 0
        fi
      fi
      [[ "${rest}" == *,* ]] || break
      rest="${rest#*,}"
    done
    return 1
  }
fi

if ! declare -F ntm_swarm_state::_require_personas_py >/dev/null 2>&1; then
  ntm_swarm_state::_require_personas_py() {
    local py_path="${NTM_SWARM_STATE_PERSONAS_PY:-}"
    if [[ -z "${py_path}" ]]; then
      local cfg_dir
      cfg_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)"
      py_path="${cfg_dir}/ntm_personas.py"
    fi
    if [[ ! -f "${py_path}" || -L "${py_path}" ]]; then
      ntm_swarm_state::die 1 "persona compiler helper is missing: ${py_path}"
    fi
    if ! command -v python3 >/dev/null 2>&1; then
      ntm_swarm_state::die 1 "Stage-1 persona composition requires python3 >= 3.10"
    fi
  }
fi

ntm_swarm_state::_config_help() {
  local command="${1}" arguments="${2-}"
  printf 'usage: ntm_swarm_state.sh %s [-h]%s\n\noptions:\n  -h, --help  show this help message and exit\n' \
    "$command" "${arguments:+ ${arguments}}"
}

# Parse only options belonging to this command. Values remain separate argv
# entries, including empty strings and values passed with --option=value.
ntm_swarm_state::_config_option() {
  local option="${1}" value="${2-}" has_value="${3-0}"
  if [[ "$has_value" != 1 ]]; then
    ntm_swarm_state::die 2 "argument ${option}: expected one argument"
  fi
  if [[ "$value" == -* && "$value" != - && ! "$value" =~ ^-([0-9]+|[0-9]*\.[0-9]+)$ ]]; then
    ntm_swarm_state::die 2 "argument ${option}: expected one argument"
  fi
  printf '%s' "$value"
}

ntm_swarm_state::cmd_agents_flags() {
  local spec="" lanes_file="" repo_root="${NTM_SWARM_REPO_ROOT:-${PWD}}" allow_proj=0 parsed="" option=""
  while [[ "$#" -gt 0 ]]; do
    option="${1}"
    case "$option" in
      -h | --help)
        ntm_swarm_state::_config_help agents-flags '[--spec SPEC] [--lanes-file FILE] [--repo-root DIR] [--allow-project-personas]'
        return 0
        ;;
      --spec)
        spec="$(ntm_swarm_state::_config_option "$option" "${2-}" "$(($# > 1))")" || return "$?"
        shift 2
        ;;
      --spec=*)
        spec="${option#*=}"
        shift
        ;;
      --lanes-file)
        lanes_file="$(ntm_swarm_state::_config_option "$option" "${2-}" "$(($# > 1))")" || return "$?"
        shift 2
        ;;
      --lanes-file=*)
        lanes_file="${option#*=}"
        shift
        ;;
      --repo-root)
        repo_root="$(ntm_swarm_state::_config_option "$option" "${2-}" "$(($# > 1))")" || return "$?"
        shift 2
        ;;
      --repo-root=*)
        repo_root="${option#*=}"
        shift
        ;;
      --allow-project-personas)
        allow_proj=1
        shift
        ;;
      *) ntm_swarm_state::die 2 "unrecognized argument: ${option}" ;;
    esac
  done
  if [[ -n "${lanes_file}" ]] || ntm_swarm_state::_is_stage1_spec "${spec}"; then
    ntm_swarm_state::_require_personas_py
    local -a py_args=(
      compile
      --output-mode flags
      --spec "${spec}"
      --lanes-file "${lanes_file}"
      --plugin-personas-dir "${NTM_SWARM_STATE_PERSONA_DIR}"
      --repo-root "${repo_root}"
    )
    if ((allow_proj == 1)) || [[ "${NTM_SWARM_ALLOW_PROJECT_PERSONAS:-0}" == "1" ]]; then
      py_args+=(--allow-project-personas)
    fi
    # RUNTIME_COMMAND_ALLOW: python3
    python3 -B "${NTM_SWARM_STATE_PERSONAS_PY}" "${py_args[@]}" || exit "$?"
    return 0
  fi
  parsed="$(jq -cn --arg spec "$spec" '
    def reject($message): error($message);
    ($spec | if . == "" then "cc=1,cod=1,agy=1" else . end
      | split(",") | map(gsub("^[\\s\u001c-\u001f]+|[\\s\u001c-\u001f]+$"; ""))) as $items
    | try (
        (reduce $items[] as $whole ([];
          # KEY=COUNT[:MODEL][#ROLE]: the role is a lane label, not an NTM flag.
          ($whole | index("#")) as $hash
          | (if $hash == null then $whole else $whole[:$hash] end) as $item
          | (if $hash == null then "" else $whole[$hash+1:] end) as $role
          | ($item | index("=")) as $eq
          | (if $eq == null then "" else $item[:$eq] end) as $key
          | if (["cc", "cod", "agy", "agyx", "cop"] | index($key)) == null then
              reject("agents spec entry must be KEY=COUNT[:MODEL] with KEY in cc, cod, agy, agyx, cop")
            else
              ($item[$eq+1:]) as $rest | ($rest | index(":")) as $colon
              | (if $colon == null then $rest else $rest[:$colon] end) as $count
              | (if $colon == null then "" else $rest[$colon+1:] end) as $model
              # A key may repeat with another model; the same pair twice may not.
              | if any(.[]; .key == $key and (.model | sub("@.*$"; "")) == ($model | sub("@.*$"; ""))) then
                  reject("agents spec repeats " + $key + (if $model == "" then "" else " with model " + $model end))
                elif ($count | test("\\A[0-9]+\\z") | not)
                   or ($count | sub("^0+"; "") | test("\\A[1-4]\\z") | not) then
                  reject("agents spec count for " + $key + " must be 1-4")
                elif $model != "" and $key == "agy" then reject("agy model is pinned by NTM; omit the model")
                elif $model != "" and ($model | test("\\A[A-Za-z0-9._@:-]{1,64}\\z") | not) then
                  reject("agents spec model for " + $key + " has invalid characters")
                elif $hash != null and $role == "none" then
                  reject("agents spec role none is reserved")
                elif $hash != null and ($role | test("\\A[a-z][a-z0-9-]{0,31}\\z") | not) then
                  reject("agents spec role for " + $key + " must match ^[a-z][a-z0-9-]{0,31}$")
                else . + [{key: $key, count: ($count | tonumber), model: $model, role: $role}] end
            end))
        | if any(group_by(.key)[];
            (any(.[]; .model == "") and any(.[]; .model != ""))
            and (([.[].role] | unique | length) > 1)) then
            reject("cannot mix default-model and explicit-model entries with different personas")
          else . end
      ) catch {error: .}
  ')" || ntm_swarm_state::die 1 "could not parse agents spec"
  if [[ "$(jq -r 'type' <<<"$parsed")" != array ]]; then
    ntm_swarm_state::die 1 "$(jq -r '.error' <<<"$parsed")"
  fi
  # A role must name a persona file, as agents_spec_entries requires.
  local role file
  while IFS= read -r role; do
    [[ -n "${role}" ]] || continue
    file="${NTM_SWARM_STATE_PERSONA_DIR}/${role}.md"
    if [[ ! -f "${file}" || -L "${file}" ]] || (($(LC_ALL=C wc -c <"${file}") > 4096)); then
      ntm_swarm_state::die 1 "agents spec role ${role} has no persona file (assets/personas/${role}.md, a regular file of at most 4096 bytes)"
    fi
  done < <(jq -r '.[].role' <<<"$parsed")
  jq -r '([.[].count] | add), (.[] | "--" + .key + "=" + (.count | tostring)
    + if .model == "" then "" else ":" + .model end)' <<<"$parsed"
}

# ntm_swarm_state::sha256_file FILE — print the SHA-256 hex digest of FILE.
ntm_swarm_state::sha256_file() {
  local digest
  [[ -f "${1-}" && -r "${1-}" ]] || return 1
  if command -v shasum >/dev/null 2>&1; then
    digest="$(shasum -a 256 <"$1")" || return 1
  else
    digest="$(sha256sum <"$1")" || return 1
  fi
  printf '%s\n' "${digest%% *}"
}

# agents-entries --spec SPEC: the validated spec as a JSON array of
# {key, count, model, role, persona_sha256}; role is the entry's #ROLE or "",
# and persona_sha256 the digest of assets/personas/ROLE.md ("" without a role).
ntm_swarm_state::cmd_agents_entries() {
  local spec="" lanes_file="" repo_root="${NTM_SWARM_REPO_ROOT:-${PWD}}" allow_proj=0 option=""
  while [[ "$#" -gt 0 ]]; do
    option="${1}"
    case "$option" in
      -h | --help)
        ntm_swarm_state::_config_help agents-entries '[--spec SPEC] [--lanes-file FILE] [--repo-root DIR] [--allow-project-personas]'
        return 0
        ;;
      --spec)
        spec="$(ntm_swarm_state::_config_option "$option" "${2-}" "$(($# > 1))")" || return "$?"
        shift 2
        ;;
      --spec=*)
        spec="${option#*=}"
        shift
        ;;
      --lanes-file)
        lanes_file="$(ntm_swarm_state::_config_option "$option" "${2-}" "$(($# > 1))")" || return "$?"
        shift 2
        ;;
      --lanes-file=*)
        lanes_file="${option#*=}"
        shift
        ;;
      --repo-root)
        repo_root="$(ntm_swarm_state::_config_option "$option" "${2-}" "$(($# > 1))")" || return "$?"
        shift 2
        ;;
      --repo-root=*)
        repo_root="${option#*=}"
        shift
        ;;
      --allow-project-personas)
        allow_proj=1
        shift
        ;;
      *) ntm_swarm_state::die 2 "unrecognized argument: ${option}" ;;
    esac
  done
  if [[ -n "${lanes_file}" ]] || ntm_swarm_state::_is_stage1_spec "${spec}"; then
    ntm_swarm_state::_require_personas_py
    local -a py_args=(
      compile
      --output-mode entries
      --spec "${spec}"
      --lanes-file "${lanes_file}"
      --plugin-personas-dir "${NTM_SWARM_STATE_PERSONA_DIR}"
      --repo-root "${repo_root}"
    )
    if ((allow_proj == 1)) || [[ "${NTM_SWARM_ALLOW_PROJECT_PERSONAS:-0}" == "1" ]]; then
      py_args+=(--allow-project-personas)
    fi
    # RUNTIME_COMMAND_ALLOW: python3
    python3 -B "${NTM_SWARM_STATE_PERSONAS_PY}" "${py_args[@]}" || exit "$?"
    return 0
  fi
  ntm_swarm_state::agents_entries_json "${spec}"
}

ntm_swarm_state::cmd_compile_personas() {
  local opt_spec="" opt_lanes_file="" opt_repo_root="${NTM_SWARM_REPO_ROOT:-${PWD}}"
  local opt_session="" opt_project_name="" opt_allow_project_personas="" opt_snapshot_base=""
  ntm_swarm_state::parse_opts compile-personas \
    "spec lanes-file repo-root session project-name allow-project-personas+ snapshot-base" "$@"
  ntm_swarm_state::_require_personas_py
  local -a py_args=(
    compile
    --output-mode full
    --spec "${opt_spec}"
    --lanes-file "${opt_lanes_file}"
    --plugin-personas-dir "${NTM_SWARM_STATE_PERSONA_DIR}"
    --repo-root "${opt_repo_root}"
    --session "${opt_session}"
    --project-name "${opt_project_name}"
    --snapshot-base "${opt_snapshot_base}"
  )
  if [[ -n "${opt_allow_project_personas}" || "${NTM_SWARM_ALLOW_PROJECT_PERSONAS:-0}" == "1" ]]; then
    py_args+=(--allow-project-personas)
  fi
  # RUNTIME_COMMAND_ALLOW: python3
  python3 -B "${NTM_SWARM_STATE_PERSONAS_PY}" "${py_args[@]}" || exit "$?"
}

ntm_swarm_state::cmd_publish_personas() {
  local opt_compiled_file="" opt_run_id="" opt_session="" opt_binding_dir=""
  ntm_swarm_state::parse_opts publish-personas \
    "compiled-file! run-id session binding-dir" "$@"
  ntm_swarm_state::_require_personas_py
  local -a py_args=(
    publish
    --compiled-file "${opt_compiled_file}"
    --run-id "${opt_run_id}"
    --session "${opt_session}"
    --binding-dir "${opt_binding_dir}"
  )
  # RUNTIME_COMMAND_ALLOW: python3
  python3 -B "${NTM_SWARM_STATE_PERSONAS_PY}" "${py_args[@]}" || exit "$?"
}

ntm_swarm_state::cmd_verify_personas() {
  local opt_snapshot_root="" opt_generation="" opt_repo_root="${NTM_SWARM_REPO_ROOT:-${PWD}}"
  ntm_swarm_state::parse_opts verify-personas \
    "snapshot-root! generation! repo-root" "$@"
  ntm_swarm_state::_require_personas_py
  # RUNTIME_COMMAND_ALLOW: python3
  python3 -B "${NTM_SWARM_STATE_PERSONAS_PY}" verify \
    --snapshot-root "${opt_snapshot_root}" \
    --generation "${opt_generation}" \
    --repo-root "${opt_repo_root}" || exit "$?"
}

ntm_swarm_state::cmd_resolve_snapshot_root() {
  local opt_snapshot_base="" opt_repo_root="${NTM_SWARM_REPO_ROOT:-${PWD}}"
  ntm_swarm_state::parse_opts resolve-snapshot-root \
    "snapshot-base repo-root" "$@"
  ntm_swarm_state::_require_personas_py
  # RUNTIME_COMMAND_ALLOW: python3
  python3 -B "${NTM_SWARM_STATE_PERSONAS_PY}" resolve-snapshot-root \
    --snapshot-base "${opt_snapshot_base}" \
    --repo-root "${opt_repo_root}" || exit "$?"
}

# ntm_swarm_state::agents_entries_json SPEC — print the agents-entries array.
ntm_swarm_state::agents_entries_json() {
  local entries line key count model role digest out='[]'
  entries="$(ntm_swarm_state::agents_spec_entries "${1-}")" || exit "$?"
  while IFS= read -r line; do
    # Split by hand: read with a tab IFS would merge an empty model field.
    key="${line%%$'\t'*}" line="${line#*$'\t'}"
    count="${line%%$'\t'*}" line="${line#*$'\t'}"
    model="${line%%$'\t'*}" role="${line#*$'\t'}"
    [[ -n "${key}" ]] || continue
    digest=""
    if [[ -n "${role}" ]]; then
      digest="$(ntm_swarm_state::sha256_file "${NTM_SWARM_STATE_PERSONA_DIR}/${role}.md")" \
        || ntm_swarm_state::die 1 "cannot read persona ${role}"
    fi
    out="$(jq -c --arg k "${key}" --argjson c "${count}" --arg m "${model}" --arg r "${role}" --arg d "${digest}" \
      '. + [{key: $k, count: $c, model: $m, role: $r, persona_sha256: $d}]' <<<"${out}")"
  done <<EOF
${entries}
EOF
  printf '%s\n' "${out}"
}

# Reject extra JSON documents as json.load does, and never echo parser input.
ntm_swarm_state::_config_read_json() {
  local message="${1}" payload=""
  payload="$(jq -cs 'if length == 1 then .[0] else error("one document required") end' 2>/dev/null)" \
    || ntm_swarm_state::die 1 "$message"
  printf '%s\n' "$payload"
}

ntm_swarm_state::cmd_robot_ok() {
  local payload=""
  if [[ "${1-}" == -h || "${1-}" == --help ]]; then
    ntm_swarm_state::_config_help robot-ok
    return 0
  fi
  [[ "$#" -eq 0 ]] || ntm_swarm_state::die 2 "unrecognized argument: ${1}"
  payload="$(ntm_swarm_state::_config_read_json 'ntm robot output is not valid JSON')" || return "$?"
  if ! jq -e 'type == "object" and .success == true' >/dev/null <<<"$payload"; then
    ntm_swarm_state::die 1 "ntm robot command reported failure: $(jq -r '
      if type != "object" or (has("error") | not) then ""
      else .error | if . == null then "None" elif . == false then "False" elif . == true then "True"
        elif type == "string" then . else tostring end end
    ' <<<"$payload")"
  fi
}

ntm_swarm_state::cmd_robot_idle() {
  local pane="" pane_index="" started_at="" option="" payload="" problem=""
  local pane_given=0 index_given=0
  while [[ "$#" -gt 0 ]]; do
    option="${1}"
    case "$option" in
      -h | --help)
        ntm_swarm_state::_config_help robot-idle '--pane PANE --pane-index PANE_INDEX [--started-at STARTED_AT]'
        return 0
        ;;
      --pane | --pane-index | --started-at)
        [[ "$#" -gt 1 ]] || ntm_swarm_state::die 2 "argument ${option}: expected one argument"
        ntm_swarm_state::_config_option "$option" "${2}" 1 >/dev/null || return "$?"
        case "$option" in
          --pane)
            pane="${2}"
            pane_given=1
            ;;
          --pane-index)
            pane_index="${2}"
            index_given=1
            ;;
          --started-at) started_at="${2}" ;;
        esac
        shift 2
        ;;
      --pane=*)
        pane="${option#*=}"
        pane_given=1
        shift
        ;;
      --pane-index=*)
        pane_index="${option#*=}"
        index_given=1
        shift
        ;;
      --started-at=*)
        started_at="${option#*=}"
        shift
        ;;
      *) ntm_swarm_state::die 2 "unrecognized argument: ${option}" ;;
    esac
  done
  [[ "$pane_given" == 1 && "$index_given" == 1 ]] \
    || ntm_swarm_state::die 2 'the following arguments are required: --pane, --pane-index'
  payload="$(ntm_swarm_state::_config_read_json 'ntm robot status output is not valid JSON')" || return "$?"
  problem="$(jq -r --arg pane "$pane" --arg index "$pane_index" --arg started "$started_at" '
    if type != "object" then "ntm robot status did not confirm the pane is safe to dispatch"
    elif .success != true then "ntm robot status did not confirm the pane is safe to dispatch"
    elif (.query | type) != "object" or .query.selectors_requested != [$pane] then
      "ntm robot status did not answer for pane " + $pane
    elif (.panes | type) != "object" then
      "ntm robot status did not return exactly one entry for pane " + $pane
    elif (.panes | length) != 1 then
      "ntm robot status did not return exactly one entry for pane " + $pane
    elif (.panes | has($index) | not) then
      "ntm robot status entry for pane " + $pane + " did not match recorded pane index " + $index
    elif (.panes[$index] | type) != "object" then "ntm robot status entry for pane " + $pane + " is malformed"
    elif $started != "" and .panes[$index].pane_started_at != $started then
      "pane " + $pane + " is a different pane generation than the recorded one"
    elif .panes[$index].safe_to_dispatch != true then "pane " + $pane + " is not safe to dispatch"
    else "" end
  ' <<<"$payload")" || ntm_swarm_state::die 1 'could not read ntm robot status'
  [[ -z "$problem" ]] || ntm_swarm_state::die 1 "$problem"
  return 0
}

ntm_swarm_state::cmd_slots() {
  local file="" file_given=0 record=""
  while [[ "$#" -gt 0 ]]; do
    case "${1}" in
      -h | --help)
        ntm_swarm_state::_config_help slots '--file FILE'
        return 0
        ;;
      --file)
        [[ "$#" -gt 1 ]] || ntm_swarm_state::die 2 'argument --file: expected one argument'
        ntm_swarm_state::_config_option --file "${2}" 1 >/dev/null || return "$?"
        file="${2}"
        file_given=1
        shift 2
        ;;
      --file=*)
        file="${1#*=}"
        file_given=1
        shift
        ;;
      *) ntm_swarm_state::die 2 "unrecognized argument: ${1}" ;;
    esac
  done
  [[ "$file_given" == 1 ]] || ntm_swarm_state::die 2 'the following arguments are required: --file'
  record="$(ntm_swarm_state::load_record "$file")" || return "$?"
  jq -r '
    def present: . != null and . != false and . != 0 and . != "" and . != [] and . != {};
    (.agents | if type == "object" then [.[]] else [] end)
    | sort_by([(.pane_index // 0), (.slot // "")]) | .[] | select(.present | present) | .slot
  ' <<<"$record"
}

ntm_swarm_state::cmd_default_identities() {
  local table="" session="" option="" records=""
  while [[ "$#" -gt 0 ]]; do
    option="${1}"
    case "$option" in
      -h | --help)
        ntm_swarm_state::_config_help default-identities '[--table TABLE] [--session SESSION]'
        return 0
        ;;
      --table | --session)
        [[ "$#" -gt 1 ]] || ntm_swarm_state::die 2 "argument ${option}: expected one argument"
        ntm_swarm_state::_config_option "$option" "${2}" 1 >/dev/null || return "$?"
        case "$option" in --table) table="${2}" ;; --session) session="${2}" ;; esac
        shift 2
        ;;
      --table=*)
        table="${option#*=}"
        shift
        ;;
      --session=*)
        session="${option#*=}"
        shift
        ;;
      *) ntm_swarm_state::die 2 "unrecognized argument: ${option}" ;;
    esac
  done
  records="$(jq -cn --arg table "$table" --arg session "$session" '
    def slug: gsub("[^A-Za-z0-9._-]"; "-") | gsub("-{2,}"; "-");
    reduce ($table | splits("\r\n|[\n\r\u000b\u000c\u001c-\u001e\u0085\u2028\u2029]")
      | split("\t") | select(length == 4 and .[0] == "cli")) as $row
      ([]; ([.[].cli] | index($row[1])) as $existing
        | {cli: $row[1], model: $row[2], role: $row[3]} as $record
        | if $existing == null then . + [$record] else .[$existing] = $record end)
    | map(. as $r | ("agent://" + .cli + "/" + .model + "/" + .role) as $urn
      | . + {urn: $urn, slug: ([$r.cli, $r.model, $r.role] | map(slug) | join("--")),
          model_source: "default", pane_id: "", mail_name: "", session: $session,
          task_description: ("[" + $urn + "] Swarm participant")})
  ')" || ntm_swarm_state::die 1 'could not read identity table'
  [[ "$records" != '[]' ]] || ntm_swarm_state::die 1 'identity table is empty'
  jq -S -a --indent 2 '.' <<<"$records"
}

ntm_swarm_state::cmd_private_dir() {
  local path="" path_given=0 metadata="" owner="" mode=""
  while [[ "$#" -gt 0 ]]; do
    case "${1}" in
      -h | --help)
        ntm_swarm_state::_config_help private-dir '--path PATH'
        return 0
        ;;
      --path)
        [[ "$#" -gt 1 ]] || ntm_swarm_state::die 2 'argument --path: expected one argument'
        ntm_swarm_state::_config_option --path "${2}" 1 >/dev/null || return "$?"
        path="${2}"
        path_given=1
        shift 2
        ;;
      --path=*)
        path="${1#*=}"
        path_given=1
        shift
        ;;
      *) ntm_swarm_state::die 2 "unrecognized argument: ${1}" ;;
    esac
  done
  [[ "$path_given" == 1 ]] || ntm_swarm_state::die 2 'the following arguments are required: --path'
  [[ ! -L "$path" && -d "$path" ]] || ntm_swarm_state::die 1 'scratch path must be a real directory'
  if metadata="$(stat -f '%u %Lp' -- "$path" 2>/dev/null)"; then
    :
  elif metadata="$(stat -c '%u %a' -- "$path" 2>/dev/null)"; then
    :
  else
    ntm_swarm_state::die 1 'could not inspect scratch directory'
  fi
  owner="${metadata%% *}"
  mode="${metadata#* }"
  [[ "$owner" == "$UID" ]] || ntm_swarm_state::die 1 'scratch directory is not owned by the current user'
  [[ "$mode" =~ ^[0-7]+$ ]] || ntm_swarm_state::die 1 'could not inspect scratch directory permissions'
  if (((8#${mode} & 077) != 0)); then
    ntm_swarm_state::die 1 "scratch directory ${path} is accessible to group/other (mode ${mode}); chmod 700 it or choose another directory"
  fi
}

ntm_swarm_state::cmd_new_nonce() {
  local nonce=""
  if [[ "${1-}" == -h || "${1-}" == --help ]]; then
    ntm_swarm_state::_config_help new-nonce
    return 0
  fi
  [[ "$#" -eq 0 ]] || ntm_swarm_state::die 2 "unrecognized argument: ${1}"
  nonce="$(LC_ALL=C od -An -N16 -tx1 /dev/urandom 2>/dev/null | tr -d '[:space:]')" \
    || ntm_swarm_state::die 1 'could not generate a nonce'
  [[ "$nonce" =~ ^[0-9a-f]{32}$ ]] || ntm_swarm_state::die 1 'could not generate a nonce'
  printf '%s\n' "$nonce"
}

ntm_swarm_state::_config_pane_delay() {
  local delay="" number="" status=0
  # float() accepts Unicode decimal digits and surrounding Unicode whitespace.
  # Normalize decimal blocks to ASCII before the portable awk numeric check.
  number="$(jq -nr --arg raw "${NTM_SWARM_PANE_INIT_DELAY_MS-15000}" '
    [48,1632,1776,1984,2406,2534,2662,2790,2918,3046,3174,3302,3430,3558,
     3664,3792,3872,4160,4240,6112,6160,6470,6608,6784,6800,6992,7088,7232,
     7248,42528,43216,43264,43472,43504,43600,44016,65296,66720,68912,68928,
     69734,69872,69942,70096,70384,70736,70864,71248,71360,71376,71386,71472,
     71904,72016,72688,72784,73040,73120,73184,73552,90416,92768,92864,93008,
     93552,118000,120782,120792,120802,120812,120822,123200,123632,124144,
     124401,125264,130032] as $starts
    | $raw | explode | map(. as $c
        | (first($starts[] | select($c >= . and $c < . + 10)) // -1) as $start
        | if $start < 0 then $c else 48 + $c - $start end)
    | implode | gsub("^\\s+|\\s+$"; "")
  ')" || ntm_swarm_state::die 64 'NTM_SWARM_PANE_INIT_DELAY_MS must be a positive number'
  delay="$(NTM_SWARM_CONFIG_NUMBER="$number" LC_ALL=C awk '
    BEGIN {
      raw = ENVIRON["NTM_SWARM_CONFIG_NUMBER"]
      sub(/^[[:space:]]+/, "", raw); sub(/[[:space:]]+$/, "", raw)
      if (raw ~ /(^_|_$|[^0-9]_|_[^0-9])/) exit 10
      gsub(/_/, "", raw)
      if (raw !~ /^[+-]?([0-9]+([.][0-9]*)?|[.][0-9]+)([eE][+-]?[0-9]+)?$/) exit 10
      value = raw + 0
      if (value <= 0 || value == value / 2) exit 10
      if (value > 120000 || value != int(value)) exit 11
      printf "%.0f", value
    }
  ')" || status="$?"
  case "$status" in
    0) printf '%s\n' "$delay" ;;
    11) ntm_swarm_state::die 64 'NTM_SWARM_PANE_INIT_DELAY_MS must be an integer from 1 to 120000' ;;
    *) ntm_swarm_state::die 64 'NTM_SWARM_PANE_INIT_DELAY_MS must be a positive number' ;;
  esac
}

# Compare kinds, file bytes, and link targets, just like _tree_manifest. Ignore
# metadata so unchanged trees (including hidden files) retain their identities.
ntm_swarm_state::_config_trees_equal() {
  local src="${1}" dst="${2}" entry="" other="" src_count=0 dst_count=0
  local src_link="" dst_link=""
  [[ -d "$dst" && ! -L "$dst" ]] || return 1
  for entry in "$src"/.[!.]* "$src"/..?* "$src"/*; do
    [[ -e "$entry" || -L "$entry" ]] || continue
    src_count=$((src_count + 1))
    other="${dst}/${entry##*/}"
    if [[ -L "$entry" ]]; then
      [[ -L "$other" ]] || return 1
      src_link="$(readlink -- "$entry" 2>/dev/null && printf '.')" || return 1
      dst_link="$(readlink -- "$other" 2>/dev/null && printf '.')" || return 1
      [[ "$src_link" == "$dst_link" ]] || return 1
    elif [[ -d "$entry" ]]; then
      ntm_swarm_state::_config_trees_equal "$entry" "$other" || return 1
    elif [[ -f "$entry" ]]; then
      [[ ! -L "$other" && -f "$other" ]] || return 1
      cmp -s -- "$entry" "$other" || return 1
    else
      return 1
    fi
  done
  for entry in "$dst"/.[!.]* "$dst"/..?* "$dst"/*; do
    [[ -e "$entry" || -L "$entry" ]] || continue
    dst_count=$((dst_count + 1))
  done
  [[ "$src_count" -eq "$dst_count" ]]
}

ntm_swarm_state::_config_sync_agents() (
  trap - EXIT
  local src="${1}" dst="${2}" staging="" cleanup_command=""
  if [[ ! -d "$src" ]]; then
    if [[ -L "$dst" || -f "$dst" ]]; then
      rm -f -- "$dst" 2>/dev/null || ntm_swarm_state::die 1 'failed to remove stale NTM agent definitions'
    elif [[ -d "$dst" ]]; then
      rm -rf -- "${dst:?}" 2>/dev/null || ntm_swarm_state::die 1 'failed to remove stale NTM agent definitions'
    fi
    return 0
  fi
  if ntm_swarm_state::_config_trees_equal "$src" "$dst"; then
    return 0
  fi
  staging="$(mktemp -d "${dst%/*}/.agents.XXXXXXXX" 2>/dev/null)" \
    || ntm_swarm_state::die 1 'failed to stage NTM agent definitions'
  printf -v cleanup_command 'rm -rf -- %q 2>/dev/null' "$staging"
  # Freeze the quoted staging path before Bash 3.2 unwinds local variables.
  # shellcheck disable=SC2064
  trap "$cleanup_command" EXIT
  if ! cp -PRp -- "${src}/." "${staging}/agents" 2>/dev/null; then
    ntm_swarm_state::die 1 "failed to copy NTM agent definitions from ${src}"
  fi
  if [[ -L "$dst" || -e "$dst" ]]; then
    mv -- "$dst" "${staging}/retired" 2>/dev/null \
      || ntm_swarm_state::die 1 'failed to retire NTM agent definitions'
  fi
  if ! mv -- "${staging}/agents" "$dst" 2>/dev/null; then
    if [[ -e "${staging}/retired" || -L "${staging}/retired" ]]; then
      mv -- "${staging}/retired" "$dst" 2>/dev/null || ntm_swarm_state::eprint 'could not restore NTM agent definitions'
    fi
    ntm_swarm_state::die 1 'failed to publish NTM agent definitions'
  fi
)

# All matches deliberately start in column zero: those are the locations the
# Python line editor changes. A missing pacing section is left absent.
ntm_swarm_state::_config_edit_lines() {
  local base="${1}" projects_line="${2}" delay="${3}" warnings="${4}" last_byte="" final_newline=0
  last_byte="$(tail -c 1 -- "$base" 2>/dev/null && printf '.')" \
    || ntm_swarm_state::die 1 'could not read base NTM config'
  if [[ "$last_byte" == $'\n.' ]]; then final_newline=1; fi
  NTM_SWARM_CONFIG_PROJECTS="$projects_line" NTM_SWARM_CONFIG_DELAY="$delay" \
    NTM_SWARM_CONFIG_WARNINGS="$warnings" NTM_SWARM_CONFIG_FINAL_NEWLINE="$final_newline" awk '
    function trim_end(text) { sub(/[[:space:]]+$/, "", text); return text }
    function find_header(text, section,    pattern, matched) {
      pattern = "(^|\n)\\[" section "\\][[:space:]]*(#[^\n]*)?(\n|$)"
      if (!match(text, pattern)) return 0
      header_end = RSTART + RLENGTH - 1
      matched = substr(text, RSTART, RLENGTH)
      # The final newline implements the Python regex end-of-line anchor,
      # except when its greedy whitespace match reaches the end of the file.
      if (substr(matched, length(matched), 1) == "\n" &&
          (header_end < length(text) || matched ~ /#[^\n]*\n$/)) header_end--
      return 1
    }
    function set_key(text, section, key, value, create,    pattern, start, end, body, tail, key_start, key_end) {
      if (!find_header(text, section)) {
        if (!create) {
          print "warning: NTM config has no [" section "] section; " key " left unchanged" > ENVIRON["NTM_SWARM_CONFIG_WARNINGS"]
          return text
        }
        return trim_end(text) "\n\n[" section "]\n" key " = " value "\n"
      }
      start = header_end
      tail = substr(text, start+1)
      end = length(text)
      if (match(tail, /(^|\n)\[/)) end = start + RSTART - 1 + (substr(tail, RSTART, 1) == "\n")
      body = substr(text, start+1, end-start)
      pattern = "(^|\n)" key "[[:space:]]*=[[:space:]]*[^[:space:]#]+"
      if (match(body, pattern)) {
        key_start = RSTART + (substr(body, RSTART, 1) == "\n")
        key_end = RSTART + RLENGTH
        body = substr(body, 1, key_start-1) key " = " value substr(body, key_end)
      } else body = trim_end(body) "\n" key " = " value "\n"
      return substr(text, 1, start) body substr(text, end+1)
    }
    { content = content $0 "\n" }
    END {
      if (ENVIRON["NTM_SWARM_CONFIG_FINAL_NEWLINE"] == "0" && length(content)) content = substr(content, 1, length(content)-1)
      # Path.read_text uses universal newlines before the Python editor runs.
      gsub(/\r\n/, "\n", content); gsub(/\r/, "\n", content)
      projects = ENVIRON["NTM_SWARM_CONFIG_PROJECTS"]
      if (match(content, /(^|\n)projects_base[[:space:]]*=[^\n]*/)) {
        key_start = RSTART + (substr(content, RSTART, 1) == "\n")
        key_end = RSTART + RLENGTH
        content = substr(content, 1, key_start-1) projects substr(content, key_end)
      } else content = projects "\n" content
      content = set_key(content, "spawn_pacing", "enabled", "false", 0)
      content = set_key(content, "tmux", "pane_init_delay_ms", ENVIRON["NTM_SWARM_CONFIG_DELAY"], 1)
      content = set_key(content, "agent_mail", "enabled", "false", 1)
      printf "%s", content
    }
  ' "$base"
}

# NTM checks TOML syntax. Independently check that the edits occur in their
# actual sections; strings and comments must not impersonate section headers.
ntm_swarm_state::_config_validate_edits() {
  local candidate="${1}" projects_line="${2}" delay="${3}" status=0
  NTM_SWARM_CONFIG_PROJECTS="$projects_line" NTM_SWARM_CONFIG_DELAY="$delay" awk '
    function trim(text) { sub(/^[[:space:]]+/, "", text); sub(/[[:space:]]+$/, "", text); return text }
    function hex_number(text,    i, n, digit) {
      n = 0
      for (i = 1; i <= length(text); i++) {
        digit = index("0123456789abcdef", tolower(substr(text, i, 1))) - 1
        if (digit < 0) return -1
        n = n * 16 + digit
      }
      return n
    }
    # Only ASCII escapes can spell the protected ASCII key names. NTM checks
    # the complete TOML grammar, including every other quoted key and value.
    function decode_key(text,    q, i, c, size, number, decoded) {
      text = trim(text); q = substr(text, 1, 1)
      if (q == sprintf("%c", 39) && substr(text, length(text), 1) == q) return substr(text, 2, length(text)-2)
      if (q != "\"" || substr(text, length(text), 1) != q) return text
      text = substr(text, 2, length(text)-2); decoded = ""
      for (i = 1; i <= length(text); i++) {
        c = substr(text, i, 1)
        if (c == "\\") {
          c = substr(text, ++i, 1)
          if (c == "u" || c == "U") {
            size = (c == "u" ? 4 : 8); number = hex_number(substr(text, i+1, size))
            if (number < 0 || number > 127) return ""
            c = sprintf("%c", number); i += size
          } else return ""
        }
        decoded = decoded c
      }
      return decoded
    }
    function separator(text, wanted,    i, c, q) {
      q = ""
      for (i = 1; i <= length(text); i++) {
        c = substr(text, i, 1)
        if (q != "") {
          if (q == "\"" && c == "\\") i++
          else if (c == q) q = ""
        } else if (c == "\"" || c == sprintf("%c", 39)) q = c
        else if (c == wanted) return i
      }
      return 0
    }
    function inline_field_false(field,    eq) {
      eq = separator(field, "=")
      return eq && decode_key(substr(field, 1, eq-1)) == "enabled" && trim(substr(field, eq+1)) == "false"
    }
    function inline_enabled_false(text,    i, c, q, depth, start) {
      q = ""; depth = 1; start = 2
      for (i = 2; i <= length(text); i++) {
        c = substr(text, i, 1)
        if (q != "") {
          if (q == "\"" && c == "\\") i++
          else if (c == q) q = ""
        } else if (c == "\"" || c == sprintf("%c", 39)) q = c
        else if (c == "{" || c == "[") depth++
        else if (c == "}" || c == "]") {
          depth--
          if (depth == 0) return inline_field_false(substr(text, start, i-start))
        } else if (c == "," && depth == 1) {
          if (inline_field_false(substr(text, start, i-start))) return 1
          start = i+1
        }
      }
      return 0
    }
    function scan_strings(line,    i, c, q, triple) {
      q = ""
      for (i = 1; i <= length(line); i++) {
        c = substr(line, i, 1); triple = substr(line, i, 3)
        if (multiline != "") {
          if (multiline == "\"\"\"" && c == "\\") { i++; continue }
          if (triple == multiline) { multiline = ""; i += 2 }
        } else if (q != "") {
          if (q == "\"" && c == "\\") i++
          else if (c == q) q = ""
        } else if (c == "#") return
        else if (c == "\"" || c == sprintf("%c", 39)) {
          if (triple == c c c) { multiline = triple; i += 2 } else q = c
        }
      }
    }
    {
      line = $0
      if (multiline == "") {
        if (line ~ /^[[:space:]]*\[/) {
          section = "other"
          header = line
          sub(/^[[:space:]]*\[/, "", header); sub(/\][[:space:]]*(#.*)?$/, "", header)
          dot = separator(header, ".")
          if (decode_key(dot ? substr(header, 1, dot-1) : header) == "spawn_pacing") pacing_seen = 1
          if (decode_key(header) == "spawn_pacing") section = "pacing"
          if (line ~ /^[[:space:]]*\[tmux\][[:space:]]*(#.*)?$/) section = "tmux"
          if (line ~ /^[[:space:]]*\[agent_mail\][[:space:]]*(#.*)?$/) section = "mail"
        }
        if (section == "" && line == ENVIRON["NTM_SWARM_CONFIG_PROJECTS"]) projects_ok = 1
        eq = separator(line, "=")
        if (eq) {
          key = trim(substr(line, 1, eq-1)); value = trim(substr(line, eq+1))
          dot = separator(key, ".")
          if (section == "pacing" && decode_key(key) == "enabled") pacing_ok = (value ~ /^false[[:space:]]*(#.*)?$/)
          if (section == "" && decode_key(dot ? substr(key, 1, dot-1) : key) == "spawn_pacing") {
            if (dot) {
              pacing_seen = 1
              if (decode_key(substr(key, dot+1)) == "enabled") pacing_ok = (value ~ /^false[[:space:]]*(#.*)?$/)
            } else if (value ~ /^\{/) { pacing_seen = 1; pacing_ok = inline_enabled_false(value) }
          }
        }
        if (section == "mail" && line ~ /^enabled[[:space:]]*=[[:space:]]*false[[:space:]]*(#.*)?$/) mail_ok = 1
        pattern = "^pane_init_delay_ms[[:space:]]*=[[:space:]]*" ENVIRON["NTM_SWARM_CONFIG_DELAY"] "[[:space:]]*(#.*)?$"
        if (section == "tmux" && line ~ pattern) tmux_ok = 1
      }
      scan_strings(line)
    }
    END {
      if (!projects_ok) exit 10
      if (pacing_seen && !pacing_ok) exit 11
      if (!mail_ok) exit 12
      if (!tmux_ok) exit 13
    }
  ' "$candidate" || status="$?"
  case "$status" in
    0) return 0 ;;
    10) ntm_swarm_state::die 1 'edited NTM config has an unexpected top-level projects_base' ;;
    11) ntm_swarm_state::die 1 'edited NTM config still enables spawn pacing' ;;
    12) ntm_swarm_state::die 1 'edited NTM config still enables NTM Agent Mail integration' ;;
    13) ntm_swarm_state::die 1 'edited NTM config does not set [tmux] pane_init_delay_ms' ;;
    *) ntm_swarm_state::die 1 'could not validate edited NTM config' ;;
  esac
}

# Rename the destination itself, including a symlink to a directory. GNU mv
# uses -T; BSD mv uses -h. Plain mv would write into a linked directory.
ntm_swarm_state::_config_replace() {
  local source="${1}" destination="${2}"
  if mv -fT -- "$source" "$destination" 2>/dev/null; then return 0; fi
  mv -fh -- "$source" "$destination" 2>/dev/null
}

ntm_swarm_state::_config_cleanup() {
  local status="${1}" out="${2}" work="${3}" published="${4}" previous="${5}" owner_pid="${6:-}"
  if [[ -n "$owner_pid" && -n "${BASHPID:-}" && "${BASHPID}" != "$owner_pid" ]]; then
    return 0
  fi
  if [[ "$status" -ne 0 && "$published" == 1 ]]; then
    if [[ "$previous" == 1 ]]; then
      ntm_swarm_state::_config_replace "${work}/previous" "$out" || ntm_swarm_state::eprint 'could not restore previous NTM config'
    else
      rm -f -- "$out" 2>/dev/null || ntm_swarm_state::eprint 'could not remove rejected NTM config'
    fi
  fi
  if [[ -n "$work" ]]; then rm -rf -- "${work:?}" 2>/dev/null; fi
  ntm_swarm_state::unlock "$out" '.lock'
}

# Bash 3.2 unwinds function locals before some EXIT traps. Freeze the state in
# shell-quoted trap arguments instead of referring to locals from the trap.
ntm_swarm_state::_config_install_cleanup() {
  local cleanup_command="" owner_pid=""
  if ((BASH_VERSINFO[0] >= 4)) && [[ -n "${BASHPID:-}" ]]; then
    owner_pid="${BASHPID}"
  fi
  printf -v cleanup_command 'ntm_swarm_state::_config_cleanup "$?" %q %q %q %q %q' "$@" "$owner_pid"
  # Freeze shell-quoted arguments intentionally; $? remains in the trap text.
  # shellcheck disable=SC2064
  trap "$cleanup_command" EXIT
}

ntm_swarm_state::cmd_edit_config() (
  local base="" out="" projects_base="" agents_src="" option="" value="" parent=""
  local base_given=0 out_given=0 projects_given=0 agents_given=0
  local work="" delay="" projects_line="" warning="" published=0 previous=0 ntm_status=0
  while [[ "$#" -gt 0 ]]; do
    option="${1}"
    case "$option" in
      -h | --help)
        ntm_swarm_state::_config_help edit-config '--base BASE --out OUT --projects-base PROJECTS_BASE [--agents-src AGENTS_SRC]'
        return 0
        ;;
      --base | --out | --projects-base | --agents-src)
        [[ "$#" -gt 1 ]] || ntm_swarm_state::die 2 "argument ${option}: expected one argument"
        ntm_swarm_state::_config_option "$option" "${2}" 1 >/dev/null || return "$?"
        value="${2}"
        shift 2
        ;;
      --base=* | --out=* | --projects-base=* | --agents-src=*)
        value="${option#*=}"
        option="${option%%=*}"
        shift
        ;;
      *) ntm_swarm_state::die 2 "unrecognized argument: ${option}" ;;
    esac
    case "$option" in
      --base)
        base="$value"
        base_given=1
        ;;
      --out)
        out="$value"
        out_given=1
        ;;
      --projects-base)
        projects_base="$value"
        projects_given=1
        ;;
      --agents-src)
        agents_src="$value"
        agents_given=1
        ;;
    esac
  done
  [[ "$base_given" == 1 && "$out_given" == 1 && "$projects_given" == 1 ]] \
    || ntm_swarm_state::die 2 'the following arguments are required: --base, --out, --projects-base'
  [[ "$out" == */* ]] || out="./${out}"
  parent="${out%/*}"
  [[ -n "$parent" ]] || parent=/
  umask 077
  ntm_swarm_state::lock "$out" '.lock' || return "$?"
  ntm_swarm_state::_config_install_cleanup "$out" "$work" "$published" "$previous"
  if [[ "$agents_given" == 1 ]]; then
    ntm_swarm_state::_config_sync_agents "$agents_src" "${parent}/agents" || return "$?"
  fi
  delay="$(ntm_swarm_state::_config_pane_delay)" || return "$?"
  projects_line="$(jq -nr --arg value "$projects_base" '
    def hex4:
      . as $n | [4096,256,16,1] | map(($n / . | floor) % 16)
      | map("0123456789ABCDEF"[.:(.+1)]) | join("");
    $value | explode | map(
      if . == 92 then "\\\\" elif . == 34 then "\\\""
      elif . == 8 then "\\b" elif . == 9 then "\\t" elif . == 10 then "\\n"
      elif . == 12 then "\\f" elif . == 13 then "\\r"
      elif . < 32 or . == 127 then "\\u" + hex4 else [.] | implode end)
    | join("") | "\"" + . + "\""
  ')" \
    || ntm_swarm_state::die 1 'could not encode projects_base'
  projects_line="projects_base = ${projects_line}"
  work="$(mktemp -d "${parent}/.config.XXXXXXXX" 2>/dev/null)" || ntm_swarm_state::die 1 'could not stage NTM config'
  ntm_swarm_state::_config_install_cleanup "$out" "$work" "$published" "$previous"
  ntm_swarm_state::_config_edit_lines "$base" "$projects_line" "$delay" "${work}/warnings" \
    >"${work}/candidate" 2>"${work}/edit.stderr" || ntm_swarm_state::die 1 'could not edit base NTM config'
  if [[ -f "${work}/warnings" ]]; then
    while IFS= read -r warning; do ntm_swarm_state::eprint "$warning"; done <"${work}/warnings"
  fi
  ntm_swarm_state::_config_validate_edits "${work}/candidate" "$projects_line" "$delay" || return "$?"
  chmod 600 "${work}/candidate" 2>/dev/null || ntm_swarm_state::die 1 'could not secure NTM config'
  if [[ -d "$out" && ! -L "$out" ]]; then ntm_swarm_state::die 1 'NTM config output is a directory'; fi
  if [[ -e "$out" || -L "$out" ]]; then
    cp -Pp -- "$out" "${work}/previous" 2>/dev/null || ntm_swarm_state::die 1 'could not retain previous NTM config'
    previous=1
  fi
  ntm_swarm_state::_config_replace "${work}/candidate" "$out" || ntm_swarm_state::die 1 'could not publish NTM config'
  published=1
  ntm_swarm_state::_config_install_cleanup "$out" "$work" "$published" "$previous"
  # NTM may exit zero even when its config loader reports failure. Its stderr
  # is private and is never relayed, since config errors can contain secrets.
  (
    trap - EXIT
    unset AGENT_MAIL_BEARER_TOKEN HTTP_BEARER_TOKEN AGENT_MAIL_TOKEN AGENT_MAIL_SENDER_TOKEN
    ntm --config "$out" spawn --help
  ) >"${work}/ntm.stdout" 2>"${work}/ntm.stderr" || ntm_status="$?"
  if [[ "$ntm_status" -ne 0 ]] || LC_ALL=C awk '
    index($0, "config load failed") { found = 1 } END { exit !found }
  ' "${work}/ntm.stderr"; then
    ntm_swarm_state::die 1 'edited NTM config failed read-only NTM validation'
  fi
  return 0
)
