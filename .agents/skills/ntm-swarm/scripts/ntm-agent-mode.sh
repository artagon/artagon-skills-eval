#!/usr/bin/env bash
# scripts/ntm-agent-mode.sh: select the permission-mode launch flags of one
# agent CLI from NTM_AGENT_MODE.
#
# NTM agent command templates launch each CLI through it, for example
#   ~/.local/bin/ntm-agent-mode exec cc claude --model opus
# which runs `claude <mode flags> --model opus` in place of this process.
# `ntm spawn --pane-env NTM_AGENT_MODE=plan` prepends the assignment to the
# launch command, so the variable reaches this process but not a $(...) in
# the template. On an invalid mode it prints an error and the CLI never
# starts, so no pane runs with fewer restrictions than requested.
# Without `exec` it prints the flags, one per line. The CLI versions, flags,
# and model IDs are recorded by scripts/agent-identity.sh catalog.
# Bash 3.2+ compatible.

set -euo pipefail

readonly EX_USAGE=64
readonly EX_UNSUPPORTED=8
readonly NTM_AGENT_MODE_MODES='default plan edits auto yolo'
readonly NTM_AGENT_MODE_TYPES='cc cod agy agyx cop grok kimi'
# --verify checks these agent types when none is named.
readonly NTM_AGENT_MODE_VERIFY_DEFAULT='cc cod agy grok'
# A persona role names assets/personas/<role>.md of this plugin, or a pinned
# content-addressed snapshot entry ROLE@<64-hex> under NTM_AGENT_PERSONA_ROOT.
readonly NTM_AGENT_PERSONA_ROLE_RE='^[a-z][a-z0-9-]{0,31}$'
readonly NTM_AGENT_PERSONA_SNAP_RE='^[a-z][a-z0-9-]{0,31}@[0-9a-f]{64}$'
readonly NTM_AGENT_PERSONA_MAX_BYTES=4096
readonly NTM_AGENT_SNAPSHOT_MAX_BYTES=16384
_NTM_AGENT_RESOLVED_SHA=""
_NTM_AGENT_PERSONA_FLAGS=()

# Follow a PATH link (~/.local/bin/ntm-agent-mode) to the real script, so the
# plugin's assets resolve next to it. Bash 3.2 has no `readlink -f`.
_ntm_agent_mode_path="${BASH_SOURCE[0]}"
while [[ -L "${_ntm_agent_mode_path}" ]]; do
  _ntm_agent_mode_link="$(readlink "${_ntm_agent_mode_path}")"
  case "${_ntm_agent_mode_link}" in
    /*) _ntm_agent_mode_path="${_ntm_agent_mode_link}" ;;
    *) _ntm_agent_mode_path="$(dirname "${_ntm_agent_mode_path}")/${_ntm_agent_mode_link}" ;;
  esac
done
_ntm_agent_mode_dir="$(cd "$(dirname "${_ntm_agent_mode_path}")" && pwd -P)" || exit 1
_ntm_agent_mode_root="$(cd "${_ntm_agent_mode_dir}/.." && pwd -P)" || exit 1
_ntm_agent_eval_helper="${_ntm_agent_mode_dir}/lib/ntm_swarm_eval.py"
if [[ ! -f "${_ntm_agent_eval_helper}" ]]; then
  for _ntm_cand in \
    "${_ntm_agent_mode_dir}/../../artagon-ntm-swarm/scripts/lib/ntm_swarm_eval.py" \
    "${_ntm_agent_mode_dir}/../../../../artagon-ntm-swarm/scripts/lib/ntm_swarm_eval.py"; do
    if [[ -f "${_ntm_cand}" && ! -L "${_ntm_cand}" ]]; then
      _ntm_agent_eval_helper="$(cd "$(dirname "${_ntm_cand}")" && pwd -P)/${_ntm_cand##*/}"
      break
    fi
  done
fi
readonly NTM_AGENT_EVAL_HELPER="${_ntm_agent_eval_helper}"
readonly NTM_AGENT_PERSONA_EXPLICIT="${NTM_AGENT_PERSONA_DIR:+1}"
readonly NTM_AGENT_PERSONA_DIR="${NTM_AGENT_PERSONA_DIR:-${_ntm_agent_mode_root}/assets/personas}"
_ntm_sibling_persona_dir=""
for _ntm_cand in \
  "${_ntm_agent_mode_dir}/../../artagon-ntm-swarm/assets/personas" \
  "${_ntm_agent_mode_dir}/../../../../artagon-ntm-swarm/assets/personas"; do
  if [[ -d "${_ntm_cand}" && ! -L "${_ntm_cand}" ]]; then
    _ntm_sibling_persona_dir="$(cd "${_ntm_cand}" && pwd -P)" || _ntm_sibling_persona_dir=""
    [[ -n "${_ntm_sibling_persona_dir}" ]] && break
  fi
done
readonly NTM_AGENT_SIBLING_PERSONA_DIR="${_ntm_sibling_persona_dir}"
unset _ntm_agent_mode_path _ntm_agent_mode_link _ntm_agent_mode_dir _ntm_agent_mode_root _ntm_agent_eval_helper _ntm_sibling_persona_dir _ntm_cand

usage() {
  cat <<EOF
Usage:
  ntm-agent-mode.sh [--mode SPEC] exec AGENT CLI [ARG...]
                                           run CLI with the mode flags first
  ntm-agent-mode.sh [--mode SPEC] AGENT    print the launch flags, one per line
  ntm-agent-mode.sh --check [--mode SPEC]  validate SPEC; exit 0 when valid
  ntm-agent-mode.sh --table AGENT          print "MODE<TAB>FLAG FLAG..." for supported modes
  ntm-agent-mode.sh --verify [AGENT...]    check that each installed CLI's --help
                                           still lists every flag and value used
                                           here (default: ${NTM_AGENT_MODE_VERIFY_DEFAULT})

SPEC comes from --mode or NTM_AGENT_MODE; empty means default.
  SPEC  = MODE | KEY:MODE[+KEY:MODE...]
  MODE  = ${NTM_AGENT_MODE_MODES// / | }
  KEY   = ${NTM_AGENT_MODE_TYPES// / | } | all   (aliases: claude codex antigravity copilot km)
  AGENT = ${NTM_AGENT_MODE_TYPES// / | }         (same aliases)

A map entry for the exact agent wins, then agy for agyx, then all, then default.
Example: NTM_AGENT_MODE='cc:plan+cod:edits+all:auto'

Modes:
  default  each CLI's normal interactive mode (the previous NTM templates)
  plan     read-only planning (Codex: read-only sandbox)
  edits    file edits run without asking; commands still ask
           (Codex: workspace-write sandbox; Copilot: --allow-tool write; Kimi: unsupported, exit 8)
  auto     the CLI's automatic approval mode (Codex: --approve-for-me; Copilot: --assisted-approval)
  yolo     skip every permission check (no sandbox for Codex)

Personas: exec also reads NTM_AGENT_PERSONA, which gives a lane its role.
  PERSONA = ROLE[@HEX64] | ENTRY[+ENTRY...]
  ENTRY   = KEY[/MODEL]:(ROLE[@HEX64] | none)   (KEY may be all)
  ROLE names assets/personas/ROLE.md of this plugin (lowercase, digits, "-"),
  or ROLE@HEX64 resolves <NTM_AGENT_PERSONA_ROOT>/<NTM_AGENT_PERSONA_GENERATION>/lanes/<HEX64>.md;
  'none' is a reserved sentinel for explicit role-less sibling lanes.
MODEL is matched against the CLI's --model, --model=, or -m argument, so two
lanes of one key can have different roles. Matching order: KEY/MODEL, KEY,
agy for agyx (with, then without, the model), all. Claude gets
--append-system-prompt-file FILE, Codex -c developer_instructions=TEXT; Agy,
Copilot, Grok, and Kimi get no launch persona (the lead's brief carries the role).
A malformed entry, an unmatched model-scoped key, a conflicting Codex config
override, or an invalid/tampered persona file exits 64 before the CLI starts.

Env-sourced yolo requires NTM_AGENT_MODE_CONFIRMED with exactly 64 lowercase hex
digits of the confirmed plan hash, without the sha256: prefix. Unconfirmed yolo
exits 64 before printing flags or starting a CLI. Explicit --mode yolo (or a map
selecting yolo) opts in here; swarm launchers require preview + plan confirmation.
EOF
}

ntm_agent_mode::err() {
  printf 'ntm-agent-mode: error: %s\n' "$*" >&2
}

# ntm_agent_mode::agent_key — print the NTM key for an agent type or CLI name.
ntm_agent_mode::agent_key() {
  case "${1:-}" in
    cc | claude) printf 'cc\n' ;;
    cod | codex) printf 'cod\n' ;;
    agy | antigravity) printf 'agy\n' ;;
    agyx) printf 'agyx\n' ;;
    cop | copilot | copilot-cli) printf 'cop\n' ;;
    grok) printf 'grok\n' ;;
    kimi | km) printf 'kimi\n' ;;
    *) return 1 ;;
  esac
}

ntm_agent_mode::is_mode() {
  case " ${NTM_AGENT_MODE_MODES} " in
    *" ${1:-} "*) [[ -n "${1:-}" ]] ;;
    *) return 1 ;;
  esac
}

# ntm_agent_mode::resolve — print the mode SPEC selects for agent KEY.
# Every entry is validated, also the entries for other agents.
ntm_agent_mode::resolve() {
  local spec="$1" key="$2"
  local family="${key}" entry entry_key entry_mode exact="" from_family="" from_all="" seen=" "
  local -a entries=()
  if [[ "${key}" == agyx ]]; then
    family=agy
  fi
  if [[ -z "${spec}" ]]; then
    printf 'default\n'
    return 0
  fi
  if [[ "${spec}" != *:* ]]; then
    if ! ntm_agent_mode::is_mode "${spec}"; then
      ntm_agent_mode::err "unknown mode '${spec}' (use: ${NTM_AGENT_MODE_MODES})"
      return "${EX_USAGE}"
    fi
    printf '%s\n' "${spec}"
    return 0
  fi
  if [[ "${spec}" == +* || "${spec}" == *+ || "${spec}" == *++* ]]; then
    ntm_agent_mode::err "empty entry in mode map '${spec}'"
    return "${EX_USAGE}"
  fi
  IFS=+ read -r -a entries <<<"${spec}"
  for entry in "${entries[@]}"; do
    entry_key="${entry%%:*}"
    entry_mode="${entry#*:}"
    if [[ "${entry}" != *:* || -z "${entry_key}" || "${entry_mode}" == *:* ]]; then
      ntm_agent_mode::err "invalid mode map entry '${entry}' (use KEY:MODE joined by +)"
      return "${EX_USAGE}"
    fi
    if [[ "${entry_key}" != all ]] && ! entry_key="$(ntm_agent_mode::agent_key "${entry_key}")"; then
      ntm_agent_mode::err "unknown agent key in '${entry}' (use: ${NTM_AGENT_MODE_TYPES} all)"
      return "${EX_USAGE}"
    fi
    if ! ntm_agent_mode::is_mode "${entry_mode}"; then
      ntm_agent_mode::err "unknown mode in '${entry}' (use: ${NTM_AGENT_MODE_MODES})"
      return "${EX_USAGE}"
    fi
    case "${seen}" in
      *" ${entry_key} "*)
        ntm_agent_mode::err "agent key ${entry_key} appears twice in '${spec}'"
        return "${EX_USAGE}"
        ;;
    esac
    seen+="${entry_key} "
    if [[ "${entry_key}" == "${key}" ]]; then
      exact="${entry_mode}"
    elif [[ "${entry_key}" == "${family}" ]]; then
      from_family="${entry_mode}"
    elif [[ "${entry_key}" == all ]]; then
      from_all="${entry_mode}"
    fi
  done
  printf '%s\n' "${exact:-${from_family:-${from_all:-default}}}"
}

# ntm_agent_mode::flags — print the launch flags of agent KEY in MODE, one per
# line. "default" keeps each CLI's flags from the previous NTM templates.
ntm_agent_mode::flags() {
  case "$1:$2" in
    cc:default | agy:default | agyx:default | cop:default | kimi:default) ;;
    cc:plan) printf '%s\n' --permission-mode plan ;;
    cc:edits) printf '%s\n' --permission-mode acceptEdits ;;
    cc:auto) printf '%s\n' --permission-mode auto ;;
    cc:yolo) printf '%s\n' --dangerously-skip-permissions ;;
    cod:default | cod:edits) printf '%s\n' --sandbox workspace-write --ask-for-approval on-request ;;
    cod:plan) printf '%s\n' --sandbox read-only --ask-for-approval on-request ;;
    cod:auto) printf '%s\n' --approve-for-me ;;
    cod:yolo) printf '%s\n' --dangerously-bypass-approvals-and-sandbox ;;
    agy:plan | agyx:plan) printf '%s\n' --mode plan ;;
    agy:edits | agyx:edits) printf '%s\n' --mode accept-edits ;;
    agy:auto | agyx:auto) printf '%s\n' --mode auto ;;
    agy:yolo | agyx:yolo) printf '%s\n' --dangerously-skip-permissions ;;
    cop:plan) printf '%s\n' --plan ;;
    cop:edits) printf '%s\n' --allow-tool write ;;
    cop:auto) printf '%s\n' --assisted-approval ;;
    cop:yolo) printf '%s\n' --yolo ;;
    grok:default) printf '%s\n' --permission-mode default ;;
    grok:plan) printf '%s\n' --permission-mode plan ;;
    grok:edits) printf '%s\n' --permission-mode acceptEdits ;;
    grok:auto) printf '%s\n' --permission-mode auto ;;
    grok:yolo) printf '%s\n' --permission-mode bypassPermissions ;;
    kimi:plan) printf '%s\n' --plan ;;
    kimi:edits)
      ntm_agent_mode::err 'mode_unsupported: Kimi has no edits-only mode'
      return "${EX_UNSUPPORTED}"
      ;;
    kimi:auto) printf '%s\n' --yolo ;;
    kimi:yolo) printf '%s\n' --auto ;;
    *)
      ntm_agent_mode::err "no flags for agent $1 in mode $2"
      return "${EX_USAGE}"
      ;;
  esac
}

# ntm_agent_mode::table — print "MODE<TAB>FLAG FLAG..." for supported modes of an
# agent, in mode order; a mode without flags has an empty second field.
ntm_agent_mode::table() {
  local key mode output
  if ! key="$(ntm_agent_mode::agent_key "${1:-}")"; then
    ntm_agent_mode::err "unknown agent type: ${1:-} (use: ${NTM_AGENT_MODE_TYPES})"
    return "${EX_USAGE}"
  fi
  for mode in ${NTM_AGENT_MODE_MODES}; do
    [[ "${key}:${mode}" != kimi:edits ]] || continue
    output="$(ntm_agent_mode::flags "${key}" "${mode}")" || return
    printf '%s\t%s\n' "${mode}" "${output//$'\n'/ }"
  done
}

# ntm_agent_mode::cli_for — print the CLI binary that agent KEY runs.
ntm_agent_mode::cli_for() {
  case "$1" in
    cc) printf 'claude\n' ;;
    cod) printf 'codex\n' ;;
    agy | agyx) printf 'agy\n' ;;
    cop) printf 'copilot\n' ;;
    grok) printf 'grok\n' ;;
    kimi) printf 'kimi\n' ;;
    *) return 1 ;;
  esac
}

# ntm_agent_mode::missing_tokens — print, once each, the flags and values that
# some mode emits for agent KEY and that HELP does not list as a whole word.
# Args: KEY HELP.
ntm_agent_mode::missing_tokens() {
  local key="$1" help="$2" mode output token seen=" "
  for mode in ${NTM_AGENT_MODE_MODES}; do
    [[ "${key}:${mode}" != kimi:edits ]] || continue
    output="$(ntm_agent_mode::flags "${key}" "${mode}")" || return
    while IFS= read -r token; do
      [[ -n "${token}" ]] || continue
      case "${seen}" in
        *" ${token} "*) continue ;;
      esac
      seen+="${token} "
      # Tokens hold only letters, digits, and "-", so they are literal here.
      if [[ ! "${help}" =~ (^|[^A-Za-z0-9-])${token}([^A-Za-z0-9-]|$) ]]; then
        printf '%s\n' "${token}"
      fi
    done <<<"${output}"
  done
}

# ntm_agent_mode::verify — check that each CLI's --help still lists every flag
# and value that some mode emits for it, as a whole word. CLIs update often;
# a renamed flag would make the CLI refuse to start in that mode.
# Args: [AGENT...]; default: NTM_AGENT_MODE_VERIFY_DEFAULT.
# Prints one line per agent; returns 1 when a token is missing.
ntm_agent_mode::verify() {
  local -a keys=()
  local agent key cli help missing failures=0
  if (($# == 0)); then
    # shellcheck disable=SC2206  # The constant is a space-separated word list.
    keys=(${NTM_AGENT_MODE_VERIFY_DEFAULT})
  fi
  for agent in "$@"; do
    if ! key="$(ntm_agent_mode::agent_key "${agent}")"; then
      ntm_agent_mode::err "unknown agent type: ${agent} (use: ${NTM_AGENT_MODE_TYPES})"
      return "${EX_USAGE}"
    fi
    keys+=("${key}")
  done
  for key in "${keys[@]}"; do
    cli="$(ntm_agent_mode::cli_for "${key}")"
    if ! command -v "${cli}" >/dev/null 2>&1; then
      printf 'skip %s: %s is not on PATH\n' "${key}" "${cli}"
      continue
    fi
    # RUNTIME_COMMAND_ALLOW: claude
    help="$("${cli}" --help 2>&1)" || true
    missing="$(ntm_agent_mode::missing_tokens "${key}" "${help}")" || return
    # exec_cli adds --disable hooks for Codex.
    if [[ "${key}" == cod && ! "${help}" =~ (^|[^A-Za-z0-9-])--disable([^A-Za-z0-9-]|$) ]]; then
      missing="${missing:+${missing}$'\n'}--disable"
    fi
    # Persona flags: Claude --append-system-prompt-file (its help lists it as
    # "--append-system-prompt[-file]"), Codex -c/--config.
    if [[ "${key}" == cc && "${help}" != *"--append-system-prompt-file"* \
      && "${help}" != *"--append-system-prompt[-file]"* ]]; then
      missing="${missing:+${missing}$'\n'}--append-system-prompt-file"
    fi
    if [[ "${key}" == cod && ! "${help}" =~ (^|[^A-Za-z0-9-])--config([^A-Za-z0-9-]|$) ]]; then
      missing="${missing:+${missing}$'\n'}--config"
    fi
    if [[ -n "${missing}" ]]; then
      printf 'FAIL %s (%s): --help does not list: %s\n' "${key}" "${cli}" "${missing//$'\n'/ }"
      failures=$((failures + 1))
    else
      printf 'ok %s (%s)\n' "${key}" "${cli}"
    fi
  done
  ((failures == 0))
}

# ntm_agent_mode::arg_model ARG... — print the model a CLI argv selects
# (--model X, --model=X, -m X), or nothing.
ntm_agent_mode::arg_model() {
  while (($# > 0)); do
    case "$1" in
      --model | -m)
        if (($# > 1)); then
          printf '%s\n' "$2"
          return 0
        fi
        ;;
      --model=*)
        printf '%s\n' "${1#--model=}"
        return 0
        ;;
    esac
    shift
  done
}

ntm_agent_mode::_sha256_str() {
  local out
  if command -v shasum >/dev/null 2>&1; then
    out="$(printf '%s' "$1" | shasum -a 256)" || return 1
  else
    out="$(printf '%s' "$1" | sha256sum)" || return 1
  fi
  printf '%s\n' "${out%% *}"
}

ntm_agent_mode::_sha256_file() {
  local out
  if command -v shasum >/dev/null 2>&1; then
    out="$(shasum -a 256 <"$1")" || return 1
  else
    out="$(sha256sum <"$1")" || return 1
  fi
  printf '%s\n' "${out%% *}"
}

ntm_agent_mode::_mode_octal() {
  local mode=""
  # GNU first: GNU stat -f prints filesystem text to stdout; BSD stat rejects -c cleanly.
  mode="$(stat -c '%a' -- "$1" 2>/dev/null)" || mode=""
  if [[ ! "${mode}" =~ ^[0-7]{3,4}$ ]]; then
    mode="$(stat -f '%Lp' -- "$1" 2>/dev/null)" || mode=""
  fi
  [[ "${mode}" =~ ^[0-7]{3,4}$ ]] || return 1
  printf '%s\n' "${mode}"
}

ntm_agent_mode::_valid_persona_target() {
  local target="$1" allow_none="${2:-0}" role_part
  if [[ "${target}" == "none" ]]; then
    ((allow_none == 1))
    return
  fi
  if [[ "${target}" == *@* ]]; then
    [[ "${target}" =~ ${NTM_AGENT_PERSONA_SNAP_RE} ]] || return 1
    role_part="${target%@*}"
    [[ "${role_part}" != "none" ]]
    return
  fi
  [[ "${target}" =~ ${NTM_AGENT_PERSONA_ROLE_RE} && "${target}" != "none" ]]
}

# ntm_agent_mode::resolve_persona SPEC KEY MODEL — print the role/snapshot
# target SPEC gives agent KEY running MODEL, or nothing. Every entry is validated.
ntm_agent_mode::resolve_persona() {
  local spec="$1" key="$2" model="$3" family="$2" entry entry_key entry_model role best="" rank best_rank=0
  local key_has_scoped=0 base_model="${3%%@*}"
  local -a entries=()
  [[ "${key}" == agyx ]] && family=agy
  [[ -n "${spec}" ]] || return 0
  if [[ "${spec}" != *:* ]]; then
    if ! ntm_agent_mode::_valid_persona_target "${spec}" 0; then
      ntm_agent_mode::err "invalid persona role '${spec}'"
      return "${EX_USAGE}"
    fi
    printf '%s\n' "${spec}"
    return 0
  fi
  if [[ "${spec}" == +* || "${spec}" == *+ || "${spec}" == *++* ]]; then
    ntm_agent_mode::err "empty entry in persona map '${spec}'"
    return "${EX_USAGE}"
  fi
  IFS=+ read -r -a entries <<<"${spec}"
  for entry in "${entries[@]}"; do
    # The role follows the last ":" (a model may hold ":"); the key precedes the first "/".
    role="${entry##*:}"
    entry_key="${entry%:*}"
    entry_model=""
    if [[ "${entry_key}" == */* ]]; then
      entry_model="${entry_key#*/}"
      entry_key="${entry_key%%/*}"
    fi
    if [[ "${entry}" != *:* || -z "${entry_key}" ]] || ! ntm_agent_mode::_valid_persona_target "${role}" 1 \
      || [[ "${entry_key}" == */* || ("${entry_key}" == all && (-n "${entry_model}" || "${role}" == "none")) ]]; then
      ntm_agent_mode::err "invalid persona map entry '${entry}' (use KEY[/MODEL]:ROLE[@HEX64] joined by +)"
      return "${EX_USAGE}"
    fi
    if [[ "${entry_key}" != all ]] && ! entry_key="$(ntm_agent_mode::agent_key "${entry_key}")"; then
      ntm_agent_mode::err "unknown agent key in persona entry '${entry}'"
      return "${EX_USAGE}"
    fi
    if [[ ("${entry_key}" == "${key}" || "${entry_key}" == "${family}") && -n "${entry_model}" ]]; then
      key_has_scoped=1
    fi
    rank=0
    if [[ "${entry_key}" == "${key}" && -n "${entry_model}" && ("${entry_model}" == "${model}" || "${entry_model}" == "${base_model}") ]]; then
      rank=6
    elif [[ "${entry_key}" == "${key}" && -z "${entry_model}" ]]; then
      rank=5
    elif [[ "${entry_key}" == "${family}" && -n "${entry_model}" && ("${entry_model}" == "${model}" || "${entry_model}" == "${base_model}") ]]; then
      rank=4
    elif [[ "${entry_key}" == "${family}" && -z "${entry_model}" ]]; then
      rank=3
    elif [[ "${entry_key}" == all ]]; then
      rank=1
    fi
    if ((rank > best_rank)); then
      best_rank="${rank}"
      best="${role}"
    fi
  done
  if ((best_rank == 0 && key_has_scoped == 1)); then
    ntm_agent_mode::err "no persona entry matched ${key} model '${model:-<none>}' in '${spec}'"
    return "${EX_USAGE}"
  fi
  if [[ -z "${best}" || "${best}" == "none" ]]; then
    return 0
  fi
  printf '%s\n' "${best}"
}

ntm_agent_mode::check_codex_arg_conflicts() {
  local val=""
  while (($# > 0)); do
    case "$1" in
      -c | --config)
        if (($# > 1)); then
          val="$2"
          if [[ "${val}" =~ ^[[:space:]]*(developer_instructions|model_instructions_file)([[:space:].=]|$) ]]; then
            ntm_agent_mode::err "conflicting Codex config override '${val}' while NTM_AGENT_PERSONA is active"
            return "${EX_USAGE}"
          fi
          shift 2
          continue
        fi
        ;;
      --config=*)
        val="${1#--config=}"
        if [[ "${val}" =~ ^[[:space:]]*(developer_instructions|model_instructions_file)([[:space:].=]|$) ]]; then
          ntm_agent_mode::err "conflicting Codex config override '${val}' while NTM_AGENT_PERSONA is active"
          return "${EX_USAGE}"
        fi
        ;;
    esac
    shift
  done
  return 0
}

# ntm_agent_mode::persona_flags KEY TARGET — print the launch flags that give
# agent KEY the persona TARGET (ROLE or ROLE@HEX64), one per line (none for
# Agy, Copilot, Grok, and Kimi, after still verifying the persona artifact).
ntm_agent_mode::persona_flags() {
  local key="$1" target="$2" role file bytes content="" encoded actual_sha
  _NTM_AGENT_RESOLVED_SHA=""
  _NTM_AGENT_PERSONA_FLAGS=()
  if [[ "${target}" == *@* ]]; then
    local sha="${target#*@}" gen="${NTM_AGENT_PERSONA_GENERATION:-}" root="${NTM_AGENT_PERSONA_ROOT:-}"
    local gen_dir lanes_dir manifest dmode fmode content_bytes
    role="${target%@*}"
    if [[ ! "${gen}" =~ ^[0-9a-f]{64}$ || -z "${root}" || "${root}" != /* || "${root}" == *+* || "${root}" == *$'\n'* || "${root}" == *$'\r'* ]]; then
      ntm_agent_mode::err "snapshot persona ${target} requires valid NTM_AGENT_PERSONA_ROOT and 64-hex NTM_AGENT_PERSONA_GENERATION"
      return "${EX_USAGE}"
    fi
    gen_dir="${root}/${gen}"
    lanes_dir="${gen_dir}/lanes"
    manifest="${gen_dir}/manifest.json"
    file="${lanes_dir}/${sha}.md"
    if [[ ! -d "${root}" || -L "${root}" || ! -O "${root}" \
      || ! -d "${gen_dir}" || -L "${gen_dir}" || ! -O "${gen_dir}" \
      || ! -d "${lanes_dir}" || -L "${lanes_dir}" || ! -O "${lanes_dir}" ]]; then
      ntm_agent_mode::err "snapshot directory missing, symlinked, or not owned by current user (${gen_dir})"
      return "${EX_USAGE}"
    fi
    for dmode in "$(ntm_agent_mode::_mode_octal "${gen_dir}")" "$(ntm_agent_mode::_mode_octal "${lanes_dir}")"; do
      if [[ "${dmode}" != "700" ]]; then
        ntm_agent_mode::err "snapshot directory permissions must be 0700 (got '${dmode}' in ${gen_dir})"
        return "${EX_USAGE}"
      fi
    done
    if [[ ! -f "${manifest}" || ! -r "${manifest}" || -L "${manifest}" || ! -O "${manifest}" \
      || ! -f "${file}" || ! -r "${file}" || -L "${file}" || ! -O "${file}" ]]; then
      ntm_agent_mode::err "snapshot manifest or lane file missing, unreadable, symlinked, or wrong owner (${file})"
      return "${EX_USAGE}"
    fi
    for fmode in "$(ntm_agent_mode::_mode_octal "${manifest}")" "$(ntm_agent_mode::_mode_octal "${file}")"; do
      if [[ "${fmode}" != "400" ]]; then
        ntm_agent_mode::err "snapshot file permissions must be 0400 (got '${fmode}' on ${file})"
        return "${EX_USAGE}"
      fi
    done
    if ! jq -e --arg g "${gen}" --arg h "${sha}" \
      '.schema == "ntm-personas-snapshot/v1" and .generation == $g and (.lane_hashes | index($h) != null)' \
      "${manifest}" >/dev/null 2>&1; then
      ntm_agent_mode::err "snapshot manifest does not authorize lane digest ${sha} in generation ${gen}"
      return "${EX_USAGE}"
    fi
    bytes="$(LC_ALL=C wc -c <"${file}" | tr -d '[:space:]')"
    if ((bytes == 0 || bytes > NTM_AGENT_SNAPSHOT_MAX_BYTES)); then
      ntm_agent_mode::err "snapshot persona ${role} is ${bytes} bytes; the limit is ${NTM_AGENT_SNAPSHOT_MAX_BYTES}"
      return "${EX_USAGE}"
    fi
    # Single read preserving trailing newline (OPUS-R2-05).
    IFS= read -r -d '' content <"${file}" || [[ -n "${content}" ]] || {
      ntm_agent_mode::err "cannot read snapshot persona ${role} (${file})"
      return "${EX_USAGE}"
    }
    content_bytes="$(printf '%s' "${content}" | LC_ALL=C wc -c | tr -d '[:space:]')"
    actual_sha="$(ntm_agent_mode::_sha256_str "${content}")" || return "${EX_USAGE}"
    if ((content_bytes != bytes)) || [[ "${actual_sha}" != "${sha}" ]]; then
      ntm_agent_mode::err "snapshot persona ${role} failed SHA-256 integrity verification (${file})"
      return "${EX_USAGE}"
    fi
    _NTM_AGENT_RESOLVED_SHA="${sha}"
    case "${key}" in
      cc) _NTM_AGENT_PERSONA_FLAGS=(--append-system-prompt-file "${file}") ;;
      cod)
        encoded="$(printf '%s' "${content}" | jq -Rs .)" || {
          ntm_agent_mode::err "failed to encode developer_instructions for ${role}"
          return "${EX_USAGE}"
        }
        _NTM_AGENT_PERSONA_FLAGS=(-c "developer_instructions=${encoded}")
        ;;
    esac
    return 0
  fi

  role="${target}"
  file="${NTM_AGENT_PERSONA_DIR}/${role}.md"
  if [[ -z "${NTM_AGENT_PERSONA_EXPLICIT}" && ! -f "${file}" && -n "${NTM_AGENT_SIBLING_PERSONA_DIR}" && -f "${NTM_AGENT_SIBLING_PERSONA_DIR}/${role}.md" ]]; then
    file="${NTM_AGENT_SIBLING_PERSONA_DIR}/${role}.md"
  fi
  if [[ ! -f "${file}" || ! -r "${file}" || -L "${file}" ]]; then
    ntm_agent_mode::err "no persona file for role ${role} (${file})"
    return "${EX_USAGE}"
  fi
  bytes="$(LC_ALL=C wc -c <"${file}" | tr -d '[:space:]')"
  if ((bytes > NTM_AGENT_PERSONA_MAX_BYTES)); then
    ntm_agent_mode::err "persona ${role} is ${bytes} bytes; the limit is ${NTM_AGENT_PERSONA_MAX_BYTES}"
    return "${EX_USAGE}"
  fi
  IFS= read -r -d '' content <"${file}" || [[ -n "${content}" ]] || {
    ntm_agent_mode::err "cannot read persona file for role ${role} (${file})"
    return "${EX_USAGE}"
  }
  _NTM_AGENT_RESOLVED_SHA="$(ntm_agent_mode::_sha256_str "${content}")" || return "${EX_USAGE}"
  case "${key}" in
    cc) _NTM_AGENT_PERSONA_FLAGS=(--append-system-prompt-file "${file}") ;;
    # -c parses its value as TOML; jq -Rs . (without -a) is a valid TOML basic string.
    cod)
      encoded="$(printf '%s' "${content}" | jq -Rs .)" || {
        ntm_agent_mode::err "failed to encode developer_instructions for ${role}"
        return "${EX_USAGE}"
      }
      _NTM_AGENT_PERSONA_FLAGS=(-c "developer_instructions=${encoded}")
      ;;
  esac
}

# ntm_agent_mode::exec_cli — replace this process with CLI, mode flags first.
# Args: SPEC AGENT CLI [ARG...].
ntm_agent_mode::exec_cli() {
  local spec="$1" agent="$2" cli="$3" key mode output line
  local -a mode_flags=()
  shift 3
  unset ARTAGON_LANE_ROLE ARTAGON_LANE_PERSONA_SHA256 ARTAGON_LANE_MODE
  if [[ -n "${NTM_EVAL_MANIFEST:-}${NTM_EVAL_MANIFEST_SHA256:-}${NTM_EVAL_RUN_DIR:-}" ]]; then
    if [[ -z "${NTM_EVAL_MANIFEST:-}" || -z "${NTM_EVAL_RUN_DIR:-}" ||
      -z "${NTM_EVAL_PYTHON:-}" || ! -x "${NTM_EVAL_PYTHON:-}" ||
      ! "${NTM_EVAL_PYTHON_SHA256:-}" =~ ^[0-9a-f]{64}$ ||
      ! "${NTM_EVAL_MANIFEST_SHA256:-}" =~ ^[0-9a-f]{64}$ || "${spec}" != plan ]]; then
      ntm_agent_mode::err 'incomplete pinned eval launch or mode differs from plan'
      return "${EX_USAGE}"
    fi
    export ARTAGON_LANE_MODE=plan
    # RUNTIME_COMMAND_ALLOW: python3
    exec "${NTM_EVAL_PYTHON}" "${NTM_AGENT_EVAL_HELPER}" launch "${NTM_EVAL_MANIFEST}" \
      "${NTM_EVAL_MANIFEST_SHA256}" "${NTM_EVAL_RUN_DIR}" -- "${cli}" "$@"
  fi
  if ! key="$(ntm_agent_mode::agent_key "${agent}")"; then
    ntm_agent_mode::err "unknown agent type: ${agent} (use: ${NTM_AGENT_MODE_TYPES})"
    return "${EX_USAGE}"
  fi
  mode="$(ntm_agent_mode::resolve "${spec}" "${key}")" || return
  output="$(ntm_agent_mode::flags "${key}" "${mode}")" || return
  while IFS= read -r line; do
    [[ -n "${line}" ]] && mode_flags+=("${line}")
  done <<<"${output}"
  # Codex lanes start with hooks off: a hook runs on every tool or model call,
  # and an untrusted or changed hook stops for /hooks review. Set
  # NTM_AGENT_CODEX_HOOKS=on in the pane environment to keep a Codex pane's
  # hooks. NTM panes inherit the tmux server environment, which every pane on
  # that server shares, so the front door has no per-swarm opt-out yet.
  if [[ "${key}" == cod && "${NTM_AGENT_CODEX_HOOKS:-off}" != on ]]; then
    mode_flags+=(--disable hooks)
  fi
  # A persona (NTM_AGENT_PERSONA) goes after the mode flags; a bad persona
  # stops the launch, so no lane starts with a role it was not given.
  local resolved_target role_only
  resolved_target="$(ntm_agent_mode::resolve_persona "${NTM_AGENT_PERSONA:-}" "${key}" "$(ntm_agent_mode::arg_model "$@")")" \
    || return
  if [[ -n "${resolved_target}" ]]; then
    if [[ "${key}" == cod ]]; then
      ntm_agent_mode::check_codex_arg_conflicts "$@" || return
    fi
    ntm_agent_mode::persona_flags "${key}" "${resolved_target}" || return
    mode_flags+=(${_NTM_AGENT_PERSONA_FLAGS[@]+"${_NTM_AGENT_PERSONA_FLAGS[@]}"})
    role_only="${resolved_target%@*}"
    export ARTAGON_LANE_ROLE="${role_only}"
    export ARTAGON_LANE_PERSONA_SHA256="${_NTM_AGENT_RESOLVED_SHA}"
  fi
  export ARTAGON_LANE_MODE="${mode}"
  # RUNTIME_COMMAND_ALLOW: claude
  exec "${cli}" ${mode_flags[@]+"${mode_flags[@]}"} "$@"
}

# Gate only the effective selected mode; --check/--table/--verify do not expand
# ambient modes into a launch. The digest is a non-secret upstream confirmation.
ntm_agent_mode::require_confirmation() {
  if [[ "$1" == yolo && "$2" == 0 && ! "${NTM_AGENT_MODE_CONFIRMED:-}" =~ ^[0-9a-f]{64}$ ]]; then
    ntm_agent_mode::err 'env-sourced yolo requires NTM_AGENT_MODE_CONFIRMED (64 lowercase hex digits)'
    return "${EX_USAGE}"
  fi
}

main() {
  local spec="${NTM_AGENT_MODE:-}" check=0 explicit_mode=0 agent="" key mode
  while (($# > 0)); do
    case "$1" in
      exec)
        if [[ -n "${agent}" ]] || ((check == 1)) || (($# < 3)); then
          ntm_agent_mode::err 'usage: exec AGENT CLI [ARG...]'
          return "${EX_USAGE}"
        fi
        shift
        if ! key="$(ntm_agent_mode::agent_key "$1")"; then
          ntm_agent_mode::err "unknown agent type: $1 (use: ${NTM_AGENT_MODE_TYPES})"
          return "${EX_USAGE}"
        fi
        mode="$(ntm_agent_mode::resolve "${spec}" "${key}")" || return
        ntm_agent_mode::require_confirmation "${mode}" "${explicit_mode}" || return
        ntm_agent_mode::exec_cli "${spec}" "$@"
        return
        ;;
      --mode)
        if (($# < 2)); then
          ntm_agent_mode::err '--mode requires SPEC'
          return "${EX_USAGE}"
        fi
        spec="$2"
        explicit_mode=1
        shift 2
        ;;
      --mode=*)
        spec="${1#--mode=}"
        explicit_mode=1
        shift
        ;;
      --check)
        check=1
        shift
        ;;
      --table)
        if [[ -n "${agent}" ]] || ((check == 1)) || (($# != 2)); then
          ntm_agent_mode::err 'usage: --table AGENT'
          return "${EX_USAGE}"
        fi
        ntm_agent_mode::table "$2"
        return
        ;;
      --verify)
        if [[ -n "${agent}" ]] || ((check == 1)); then
          ntm_agent_mode::err '--verify takes AGENT... and no other option'
          return "${EX_USAGE}"
        fi
        shift
        ntm_agent_mode::verify "$@"
        return
        ;;
      -h | --help)
        usage
        return 0
        ;;
      -*)
        ntm_agent_mode::err "unknown option: $1"
        return "${EX_USAGE}"
        ;;
      *)
        if [[ -n "${agent}" ]]; then
          ntm_agent_mode::err 'expected exactly one AGENT'
          return "${EX_USAGE}"
        fi
        agent="$1"
        shift
        ;;
    esac
  done
  if ((check == 1)); then
    if [[ -n "${agent}" ]]; then
      ntm_agent_mode::err '--check takes no AGENT'
      return "${EX_USAGE}"
    fi
    ntm_agent_mode::resolve "${spec}" cc >/dev/null
    return
  fi
  if [[ -z "${agent}" ]]; then
    usage >&2
    return "${EX_USAGE}"
  fi
  if ! key="$(ntm_agent_mode::agent_key "${agent}")"; then
    ntm_agent_mode::err "unknown agent type: ${agent} (use: ${NTM_AGENT_MODE_TYPES})"
    return "${EX_USAGE}"
  fi
  mode="$(ntm_agent_mode::resolve "${spec}" "${key}")" || return
  ntm_agent_mode::require_confirmation "${mode}" "${explicit_mode}" || return
  ntm_agent_mode::flags "${key}" "${mode}"
}

main "$@"
