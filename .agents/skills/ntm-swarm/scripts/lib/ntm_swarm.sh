#!/usr/bin/env bash
# scripts/lib/ntm_swarm.sh: NTM swarm orchestration and two-plane messaging.
#
# Source this file; it does not change shell options or export variables.
# JSON, ownership records, identity binding, and the Agent Mail transport live
# in the Bash 3.2 + jq state helper ntm_swarm_state.sh next to this file.
# Bash 3.2+ compatible; no Python.

if [[ "${BASH_SOURCE[0]:-}" == "${0}" ]]; then
  printf 'ntm_swarm.sh: source this file, do not execute\n' >&2
  exit 64
fi

if [[ "${NTM_SWARM_LIB_LOADED:-}" == "1" ]] \
  && declare -F ntm_swarm::spawn >/dev/null 2>&1; then
  return 0
fi

_ntm_swarm_lib_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)" || return 1
# shellcheck source=plugins/artagon-ntm-swarm/scripts/lib/project_base.sh
source "${_ntm_swarm_lib_dir}/project_base.sh" || return 1
# shellcheck source=plugins/artagon-ntm-swarm/scripts/lib/agent_identity.sh
source "${_ntm_swarm_lib_dir}/agent_identity.sh" || return 1
# shellcheck source=plugins/artagon-ntm-swarm/scripts/lib/ntm_swarm_worktrees.sh
source "${_ntm_swarm_lib_dir}/ntm_swarm_worktrees.sh" || return 1

readonly NTM_SWARM_LIB_LOADED=1
readonly NTM_SWARM_LIB_DIR="${_ntm_swarm_lib_dir}"
readonly NTM_SWARM_HCOM_COORDINATOR="${NTM_SWARM_LIB_DIR%/*}/hcom-coordinator.sh"
# Validates spawn --mode; the NTM agent templates run the same script per pane.
readonly NTM_SWARM_AGENT_MODE="${NTM_SWARM_LIB_DIR%/*}/ntm-agent-mode.sh"
# The plugin root holds assets/; this library lives in <plugin>/scripts/lib.
readonly NTM_SWARM_BRIEF_TEMPLATE="${NTM_SWARM_LIB_DIR%/*/*}/assets/prompts/agent-mail-protocol.md"
# brief --events appends the ntm-swarm-event/v1 protocol after the template.
readonly NTM_SWARM_EVENTS_BRIEF="${NTM_SWARM_LIB_DIR%/*/*}/assets/prompts/event-protocol-brief.md"
readonly NTM_SWARM_EVENTS_IDENTITY="${NTM_SWARM_LIB_DIR%/*/*}/assets/prompts/event-identity.md"
readonly NTM_SWARM_ASSIGNMENT_FILTER="${NTM_SWARM_LIB_DIR%/*/*}/assets/prompts/assignment-brief.jq"
readonly NTM_SWARM_ASSIGNMENT_BRIEF="${NTM_SWARM_LIB_DIR%/*/*}/assets/prompts/assignment-worker.md"
# Role persona files (--agents KEY=N[:MODEL]#ROLE); ntm-agent-mode.sh reads the same directory.
readonly NTM_SWARM_PERSONA_DIR="${NTM_SWARM_PERSONA_DIR:-${NTM_SWARM_LIB_DIR%/*/*}/assets/personas}"
# event composes packets with the packaged helper and sends them with the state
# helper's am-send (thread, importance, ack-required, multi-recipient, and
# idempotency-key options).
readonly NTM_SWARM_AGENT_MAIL="${NTM_SWARM_LIB_DIR%/*}/agent_mail.sh"
readonly NTM_SWARM_STATE_SH="${NTM_SWARM_LIB_DIR}/ntm_swarm_state.sh"
unset _ntm_swarm_lib_dir

_ntm_swarm_root="$(project_base::root "${PWD:-.}" 2>/dev/null)" || _ntm_swarm_root="$(pwd -P)"
readonly NTM_SWARM_WORKSPACE_ROOT="${_ntm_swarm_root}"
_ntm_swarm_canonical="$(ntm_workspace::canonical_root "${_ntm_swarm_root}")" || _ntm_swarm_canonical="${_ntm_swarm_root}"
_ntm_swarm_root="${_ntm_swarm_canonical}"
unset _ntm_swarm_canonical
readonly NTM_SWARM_REPO_ROOT="${_ntm_swarm_root}"
unset _ntm_swarm_root
# Agent Mail project key (absolute project root, as NTM uses it).
readonly NTM_SWARM_PROJECT_NAME="${NTM_SWARM_REPO_ROOT}"
readonly NTM_SWARM_PROJECT_SLUG="${NTM_SWARM_REPO_ROOT##*/}"
readonly NTM_SWARM_DEFAULT_CONFIG="${NTM_SWARM_BASE_CONFIG:-${HOME}/.config/ntm/config.toml}"
readonly NTM_SWARM_DEFAULT_SESSION="${NTM_SWARM_PROJECT_SLUG}--remediation"
readonly NTM_SWARM_DEFAULT_LEASE_TTL=900
readonly NTM_SWARM_DEFAULT_SCRATCH_DIR="${NTM_SWARM_REPO_ROOT}/scratch/ntm-swarm"
readonly NTM_SWARM_SCRATCH_DIR="${NTM_SWARM_SCRATCH_DIR:-${NTM_SWARM_DEFAULT_SCRATCH_DIR}}"
readonly NTM_SWARM_SESSION_RE='^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$'
readonly NTM_SWARM_PANE_RE='^(%[0-9]+|[0-9]+(\.[0-9]+)?)$'
# Dialog classes the answer command may answer through NTM: folder trust,
# consented single-step tool/command approval, and update dismissal.
# Destructive confirms, rate-limit options, usage overlays, paste limbo, and
# arbitrary unknown classes are refused before anything reaches the pane.
readonly NTM_SWARM_ANSWER_CLASSES='trust_prompt,folder_trust,approval,permission,command_approval,option_prompt,update_available,update_prompt'
readonly NTM_SWARM_ANSWER_CHOICE_RE='^(option-[1-9][0-9]*|approve|decline|dismiss)$'
readonly NTM_SWARM_MAIL_NAME_RE='^[A-Za-z][A-Za-z0-9_-]{0,63}$'
readonly NTM_SWARM_THREAD_RE='^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$'
# An option whose label grants broad, persistent, or session-wide consent ("trust all", "allow all", "always", "auto-accept", "bypass", "don't/do not/never ask", "remember", "for/during this/the session", "this session", "for the rest of", "from now on", "permanently") is never answered.
readonly NTM_SWARM_ANSWER_TRUST_ALL_RE='(^|[^[:alpha:]])([Tt][Rr][Uu][Ss][Tt][[:space:]]+[Aa][Ll][Ll]|[Aa][Ll][Ll][Oo][Ww][[:space:]]+[Aa][Ll][Ll]|[Yy][Ee][Ss][[:space:]]+[Tt][Oo][[:space:]]+[Aa][Ll][Ll]|[Aa][Pp][Pp][Rr][Oo][Vv][Ee][[:space:]]+[Aa][Ll][Ll]|[Aa][Ll][Ww][Aa][Yy][Ss]|[Aa][Uu][Tt][Oo](-|[[:space:]])+[Aa][Cc][Cc][Ee][Pp][Tt]|[Bb][Yy][Pp][Aa][Ss][Ss]|([Dd][Oo][Nn][^[:alpha:][:space:]]*[Tt]|[Dd][Oo][[:space:]]+[Nn][Oo][Tt]|[Nn][Ee][Vv][Ee][Rr])[[:space:]]+[Aa][Ss][Kk]|[Rr][Ee][Mm][Ee][Mm][Bb][Ee][Rr]|(([Ff][Oo][Rr]|[Dd][Uu][Rr][Ii][Nn][Gg])[[:space:]]+([Tt][Hh][Ii][Ss]|[Tt][Hh][Ee])[[:space:]]+|[Tt][Hh][Ii][Ss][[:space:]]+)[Ss][Ee][Ss][Ss][Ii][Oo][Nn]|([Ff][Oo][Rr][[:space:]]+)?[Tt][Hh][Ii][Ss][[:space:]]+[Cc][Oo][Nn][Vv][Ee][Rr][Ss][Aa][Tt][Ii][Oo][Nn]|[Uu][Nn][Tt][Ii][Ll][[:space:]]+[Ii][[:space:]]+[Ee][Xx][Ii][Tt]|[Ff][Oo][Rr][[:space:]]+[Tt][Hh][Ee][[:space:]]+[Rr][Ee][Ss][Tt][[:space:]]+[Oo][Ff]|[Ff][Rr][Oo][Mm][[:space:]]+[Nn][Oo][Ww][[:space:]]+[Oo][Nn]|[Pp][Ee][Rr][Mm][Aa][Nn][Ee][Nn][Tt][Ll][Yy])([^[:alpha:]]|$)'
# Project hook sources a folder-trust answer enables; their digests join the plan.
readonly NTM_SWARM_ANSWER_HOOK_SOURCES='.claude/settings.json .claude/settings.local.json .codex/hooks.json .codex/config.toml .github/copilot/settings.json .github/copilot/settings.local.json'
# CLIs whose own folder-trust store the trust command writes by default when no provider is named.
readonly NTM_SWARM_TRUST_PROVIDERS='claude codex agy'
# A trust screen is active when its dialog block (from its first line to the
# bottom of the pane) holds at most this many non-blank lines; a longer block
# means the CLI printed more after an earlier dialog that was answered.
readonly NTM_SWARM_TRUST_SCREEN_MAX_LINES=20
# A pane whose current command is one of these runs no agent CLI (it quit or never started).
readonly NTM_SWARM_SHELL_RE='^-?(zsh|bash|fish|sh|dash|ksh|mksh|tcsh|csh|login)$'
# A spinner cue near the bottom of a pane: the CLI is running a step.
readonly NTM_SWARM_INTERRUPT_RE='esc to interrupt|Esc to interrupt|Working \('
# A dialog option row: an optional cursor glyph and number, then Yes or No
# (Claude "❯ 1. Yes", Codex "› 1. Yes, proceed", Agy "❯ Yes, allow tool call"). Every
# approval dialog draws one; a question quoted in a report or tool output has none.
readonly NTM_SWARM_MENU_ROW_RE='^[[:space:]]*((❯|›|>)[[:space:]]*)?([0-9]+\.[[:space:]]*)?(Yes|No)([[:space:],.]|$)'

_NTM_SWARM_TEMP_FILES=()
# Process groups and scratch directory of a multi-round or filtered watch (cleanup_handler).
_NTM_SWARM_WATCH_PIDS=()
_NTM_SWARM_WATCH_MANY_DIR=""
_NTM_SWARM_SPAWN_PID=""

# ntm_swarm::_err — print one sanitized error line to stderr.
ntm_swarm::_err() {
  printf 'ntm_swarm: error: %s\n' "$*" >&2
}

# ntm_swarm::_state — run the Bash 3.2 + jq state helper in its own process.
ntm_swarm::_state() {
  bash "${NTM_SWARM_STATE_SH}" "$@"
}

# ntm_swarm::_ntm — run ntm without Agent Mail secrets in its environment, so
# spawned or restarted agents never inherit the bearer or sender token, and
# without echoing ntm's stderr (it can hold paths or configuration). stdout is
# passed through. On failure it reports the verb, the exit code, and whether
# stderr was present, never the stderr text; non-empty stderr of a failed call
# is kept in a private 0600 file under the scratch directory's logs/ and only
# its path is printed (stderr_log=PATH), so a failure can still be diagnosed.
ntm_swarm::_ntm() {
  local err_file="${_NTM_SWARM_NTM_ERR_FILE:-}" kept=""
  local rc=0
  local stderr_present=no
  local verb=""
  local arg
  local skip_next=0
  for arg in "$@"; do
    if ((skip_next == 1)); then
      skip_next=0
    elif [[ "${arg}" == --config ]]; then
      skip_next=1
    else
      verb="${arg%%=*}"
      break
    fi
  done
  local -a env_args=(-u AGENT_MAIL_BEARER_TOKEN -u HTTP_BEARER_TOKEN -u AGENT_MAIL_TOKEN -u AGENT_MAIL_SENDER_TOKEN -u _NTM_SWARM_NTM_ERR_FILE)
  if [[ "${verb}" != spawn && "${verb}" != --robot-restart-pane ]]; then
    env_args+=(AGENT_MAIL_URL=disabled://)
  fi
  if [[ -z "${err_file}" ]]; then
    err_file="$(mktemp "${NTM_SWARM_SCRATCH_DIR}/ntm-err.XXXXXX" 2>/dev/null)" || err_file=""
  fi
  if [[ -n "${err_file}" ]]; then
    # RUNTIME_COMMAND_ALLOW: ntm
    env "${env_args[@]}" ntm "$@" 2>"${err_file}" || rc=$?
    [[ -s "${err_file}" ]] && stderr_present=yes
    if ((rc != 0)) && [[ "${stderr_present}" == yes ]]; then
      kept="$(ntm_swarm::_keep_stderr "${err_file}" "${verb}")" || kept=""
    fi
    [[ -n "${kept}" ]] || rm -f -- "${err_file}"
  else
    # RUNTIME_COMMAND_ALLOW: ntm
    env "${env_args[@]}" ntm "$@" 2>/dev/null || rc=$?
    stderr_present=unknown
  fi
  if ((rc != 0)); then
    printf 'ntm_swarm: error: ntm %s failed (exit %s; stderr_present=%s text_withheld=yes%s)\n' \
      "${verb:-command}" "${rc}" "${stderr_present}" "${kept:+ stderr_log=${kept}}" >&2
  fi
  return "${rc}"
}

# ntm_swarm::_parse_duration_seconds TEXT — parse durations like "4.8m",
# "2m30s", or "45s" into whole seconds, or print nothing.
ntm_swarm::_parse_duration_seconds() {
  printf '%s\n' "$1" | awk '
    {
      s = tolower($0)
      if (match(s, /[0-9]+m[[:space:]]*[0-9]+(\.[0-9]+)?s/)) {
        tok = substr(s, RSTART, RLENGTH)
        sub(/s$/, "", tok)
        split(tok, parts, /m[[:space:]]*/)
        printf "%d\n", int(parts[1] * 60 + parts[2] + 0.5)
        exit
      }
      if (match(s, /[0-9]+(\.[0-9]+)?m([^a-z]|$)/)) {
        tok = substr(s, RSTART, RLENGTH)
        sub(/m.*$/, "", tok)
        printf "%d\n", int(tok * 60 + 0.5)
        exit
      }
      if (match(s, /[0-9]+(\.[0-9]+)?s([^a-z]|$)/)) {
        tok = substr(s, RSTART, RLENGTH)
        sub(/s.*$/, "", tok)
        printf "%d\n", int(tok + 0.5)
        exit
      }
    }
  '
}

# ntm_swarm::_extract_cooldown_notice FILE... — extract and redact the latest
# cooldown line from spawn stdout/stderr without leaking filesystem paths or control bytes.
ntm_swarm::_extract_cooldown_notice() {
  local -a files=()
  local f
  for f in "$@"; do
    [[ -s "${f}" ]] && files+=("${f}")
  done
  ((${#files[@]} > 0)) || return 0
  awk -v esc=$'\033' '
    {
      line = $0
      gsub(/\r/, "", line)
      gsub(esc "\\[[0-9;]*[A-Za-z]", "", line)
      if (tolower(line) ~ /cooldown/) {
        last = line
      }
    }
    END {
      if (last == "") exit 0
      gsub(/\/[A-Za-z0-9._\/-]+/, "<path>", last)
      gsub(/[^A-Za-z0-9 .,:;_()-]/, " ", last)
      gsub(/[[:space:]]+/, " ", last)
      sub(/^ /, "", last)
      sub(/ $/, "", last)
      if (last != "") print substr(last, 1, 120)
    }
  ' "${files[@]}" 2>/dev/null || true
}

# ntm_swarm::_run_spawn_with_progress SESSION SPAWN_OUT ARGS... — execute ntm spawn
# in its own process group, capturing stdout to SPAWN_OUT and stderr to a private
# file while streaming redacted cooldown/progress lines from either stream to stderr
# after NTM_SWARM_SPAWN_PROGRESS_AFTER seconds (default: 5s).
ntm_swarm::_run_spawn_with_progress() {
  local session="$1" spawn_out="$2"
  shift 2
  local progress_after="${NTM_SWARM_SPAWN_PROGRESS_AFTER:-5}"
  local progress_interval="${NTM_SWARM_SPAWN_PROGRESS_INTERVAL:-5}"
  [[ "${progress_after}" =~ ^[0-9]+$ ]] || progress_after=5
  [[ "${progress_interval}" =~ ^[1-9][0-9]*$ ]] || progress_interval=5

  local spawn_err="" restore_monitor=0
  ntm_swarm::_mktemp spawn_err || return 1

  local spawn_pid="" spawn_rc=0 spawn_wait_start now elapsed=0 last_emit=0
  local notice="" seen_notice="" notice_seen_at=0 cooldown_total_s="" remaining_s=0 notice_emitted=0
  spawn_wait_start="$(date +%s)"
  case "$-" in
    *m*) ;;
    *)
      set -m
      restore_monitor=1
      ;;
  esac
  # R2-m04: Redirect stdin from /dev/null under set -m so a backgrounded ntm
  # process group never stops on SIGTTIN if it attempts to read the terminal.
  _NTM_SWARM_NTM_ERR_FILE="${spawn_err}" ntm_swarm::_ntm "$@" </dev/null >"${spawn_out}" &
  spawn_pid=$!
  if ((restore_monitor == 1)); then
    set +m
  fi
  _NTM_SWARM_SPAWN_PID="${spawn_pid}"

  while kill -0 "${spawn_pid}" 2>/dev/null; do
    now="$(date +%s)"
    elapsed=$((now - spawn_wait_start))
    notice="$(ntm_swarm::_extract_cooldown_notice "${spawn_out}" "${spawn_err}")"
    if [[ -n "${notice}" && "${notice}" != "${seen_notice}" ]]; then
      seen_notice="${notice}"
      notice_seen_at="${now}"
      cooldown_total_s="$(ntm_swarm::_parse_duration_seconds "${notice}")"
      notice_emitted=0
    fi
    if ((elapsed >= progress_after)); then
      if ((last_emit == 0 || now - last_emit >= progress_interval)) \
        || { [[ -n "${seen_notice}" ]] && ((notice_emitted == 0)); }; then
        if [[ -n "${seen_notice}" && "${cooldown_total_s}" =~ ^[0-9]+$ ]]; then
          remaining_s=$((cooldown_total_s - (now - notice_seen_at)))
          ((remaining_s < 0)) && remaining_s=0
          printf 'ntm_swarm: spawn progress: session=%s %s (elapsed=%ss remaining=%ss)\n' \
            "${session}" "${seen_notice}" "${elapsed}" "${remaining_s}" >&2
          notice_emitted=1
        elif [[ -n "${seen_notice}" ]]; then
          printf 'ntm_swarm: spawn progress: session=%s %s (elapsed=%ss)\n' \
            "${session}" "${seen_notice}" "${elapsed}" >&2
          notice_emitted=1
        else
          printf 'ntm_swarm: spawn progress: session=%s waiting for ntm spawn (elapsed=%ss)\n' \
            "${session}" "${elapsed}" >&2
        fi
        last_emit="${now}"
      fi
    fi
    kill -0 "${spawn_pid}" 2>/dev/null || break
    if ((elapsed < 1)); then
      sleep 0.1 2>/dev/null || sleep 1
    else
      sleep 1 || break
    fi
  done

  wait "${spawn_pid}" || spawn_rc=$?
  _NTM_SWARM_SPAWN_PID=""
  return "${spawn_rc}"
}

# ntm_swarm::_keep_stderr ERR_FILE VERB — move a failed call's stderr into the
# private logs/ directory (0700, file 0600) and print its path. The text stays
# private: it is never printed, because NTM stderr can hold paths or config.
ntm_swarm::_keep_stderr() {
  local err_file="$1" verb="${2:-command}" log_dir kept
  log_dir="${NTM_SWARM_SCRATCH_DIR}/logs"
  [[ -L "${log_dir}" ]] && return 1
  if [[ ! -d "${log_dir}" ]]; then
    (umask 077 && mkdir -p -- "${log_dir}") 2>/dev/null || return 1
  fi
  chmod 700 "${log_dir}" 2>/dev/null || return 1
  verb="$(printf '%s' "${verb#--}" | tr -c 'A-Za-z0-9._-' '-')"
  kept="${log_dir}/ntm-${verb}-$(date +%Y%m%dT%H%M%S)-$$.err"
  chmod 600 "${err_file}" 2>/dev/null || return 1
  mv -f -- "${err_file}" "${kept}" 2>/dev/null || return 1
  printf '%s\n' "${kept}"
}

# ntm_swarm::_tmux — run tmux without Agent Mail secrets in its environment.
ntm_swarm::_tmux() {
  env -u AGENT_MAIL_BEARER_TOKEN -u HTTP_BEARER_TOKEN -u AGENT_MAIL_TOKEN \
    -u AGENT_MAIL_SENDER_TOKEN tmux "$@"
}

# ntm_swarm::_mktemp — create a private temp file removed by cleanup_handler.
# Must run in the caller's shell (not inside $(...)) so the registry sees it.
# Sets the variable named by $1 to the new path.
ntm_swarm::_mktemp() {
  local __var="$1"
  local __path
  ntm_swarm::ensure_scratch || return 1
  __path="$(mktemp "${NTM_SWARM_SCRATCH_DIR}/tmp.XXXXXX")" || return 1
  _NTM_SWARM_TEMP_FILES+=("${__path}")
  printf -v "${__var}" '%s' "${__path}"
}

# ntm_swarm::cleanup_handler — remove registered temp files (EXIT/INT/TERM).
ntm_swarm::cleanup_handler() {
  local path
  for path in ${_NTM_SWARM_TEMP_FILES[@]+"${_NTM_SWARM_TEMP_FILES[@]}"}; do
    rm -f -- "${path}"
  done
  _NTM_SWARM_TEMP_FILES=()
  if [[ -n "${_NTM_SWARM_SPAWN_PID:-}" ]]; then
    kill -TERM -- "-${_NTM_SWARM_SPAWN_PID}" 2>/dev/null || kill -TERM "${_NTM_SWARM_SPAWN_PID}" 2>/dev/null || :
    _NTM_SWARM_SPAWN_PID=""
  fi
  # A surviving sleep would hold the caller's stdout open.
  if [[ -n "${_NTM_SWARM_WATCH_SLEEP:-}" ]]; then
    kill "${_NTM_SWARM_WATCH_SLEEP}" 2>/dev/null || :
  fi
  if [[ -n "${_NTM_SWARM_WATCH_DIR:-}" ]]; then
    rm -rf -- "${_NTM_SWARM_WATCH_DIR}"
  fi
  # watch with --only, --until, or several rounds runs each round's watcher in
  # its own process group; stop them, so no watcher outlives the front door
  # and keeps its round lock.
  local pid
  for pid in ${_NTM_SWARM_WATCH_PIDS[@]+"${_NTM_SWARM_WATCH_PIDS[@]}"}; do
    kill -TERM -- "-${pid}" 2>/dev/null || kill -TERM "${pid}" 2>/dev/null || :
  done
  _NTM_SWARM_WATCH_PIDS=()
  if [[ -n "${_NTM_SWARM_WATCH_MANY_DIR:-}" ]]; then
    rm -rf -- "${_NTM_SWARM_WATCH_MANY_DIR}"
  fi
}

# ntm_swarm::ensure_scratch — create or verify the private scratch directory.
# The default directory is repaired to 0700. An operator-supplied
# NTM_SWARM_SCRATCH_DIR that already exists must already be private; it is
# never chmodded.
ntm_swarm::ensure_scratch() {
  local dir="${NTM_SWARM_SCRATCH_DIR}"
  local created=0
  if [[ -L "${dir}" ]]; then
    ntm_swarm::_err "scratch directory is a symlink; refusing: ${dir}"
    return 1
  fi
  if [[ ! -d "${dir}" ]]; then
    (umask 077 && mkdir -p -- "${dir}") || return 1
    created=1
  fi
  if [[ ! -O "${dir}" ]]; then
    ntm_swarm::_err "scratch directory is not owned by the current user: ${dir}"
    return 1
  fi
  if ((created == 1)) || [[ "${dir}" == "${NTM_SWARM_DEFAULT_SCRATCH_DIR}" ]]; then
    # BSD chmod treats a "--" after the mode as a file name; the path is absolute.
    chmod 0700 "${dir}"
  elif ! ntm_swarm::_state private-dir --path "${dir}"; then
    return 1
  fi
}

# ntm_swarm::canonical_session — map SESSION|LABEL to PROJECT--LABEL.
# Rejects sessions that belong to another project and unsafe characters.
ntm_swarm::canonical_session() {
  local raw="${1:-${NTM_SWARM_SESSION:-${NTM_SWARM_DEFAULT_SESSION}}}"
  local project="${NTM_SWARM_PROJECT_SLUG}"
  local session=""
  if [[ "${project}" == *--* ]]; then
    # NTM uses "--" to join PROJECT and LABEL, so such a name cannot be parsed back.
    ntm_swarm::_err "project directory name contains '--'; rename it to use ntm-swarm"
    return 64
  fi
  case "${raw}" in
    "${project}" | "${project}--"?*) session="${raw}" ;;
    *--*)
      ntm_swarm::_err "session ${raw} belongs to another project (expected ${project}--LABEL)"
      return 64
      ;;
    *) session="${project}--${raw}" ;;
  esac
  if [[ ! "${session}" =~ ${NTM_SWARM_SESSION_RE} || "${session}" == *..* ]]; then
    ntm_swarm::_err "invalid session name (allowed: A-Z a-z 0-9 . _ -, max 128, no '..')"
    return 64
  fi
  printf '%s\n' "${session}"
}

# ntm_swarm::ownership_file — print the per-session ownership record path.
ntm_swarm::ownership_file() {
  local session
  session="$(ntm_swarm::canonical_session "${1:-}")" || return
  printf '%s/sessions/%s/ownership.json\n' "${NTM_SWARM_SCRATCH_DIR}" "${session}"
}

# ntm_swarm::_validate_pane — accept N, W.P, or %N pane selectors only.
ntm_swarm::_validate_pane() {
  if [[ ! "${1:-}" =~ ${NTM_SWARM_PANE_RE} ]]; then
    ntm_swarm::_err "invalid pane selector (use %N, N, or W.P): ${1:-}"
    return 64
  fi
}

# ntm_swarm::ensure_config — rebuild the private NTM config from the user config.
# Sets projects_base to the repository parent and disables spawn pacing.
ntm_swarm::ensure_config() {
  local dir="${NTM_SWARM_SCRATCH_DIR}/ntm-config"
  local base_agents="${NTM_SWARM_DEFAULT_CONFIG%/*}/agents"
  local projects_base="${NTM_SWARM_REPO_ROOT%/*}"
  ntm_swarm::ensure_scratch || return 1
  if [[ ! -f "${NTM_SWARM_DEFAULT_CONFIG}" ]]; then
    ntm_swarm::_err "missing base ntm config: ${NTM_SWARM_DEFAULT_CONFIG}"
    return 1
  fi
  (umask 077 && mkdir -p -- "${dir}") || return 1
  # The helper mirrors the agent definitions under a lock and leaves an
  # unchanged copy alone, so concurrent swarm commands cannot race on it.
  ntm_swarm::_state edit-config --base "${NTM_SWARM_DEFAULT_CONFIG}" \
    --out "${dir}/config.toml" --projects-base="${projects_base:-/}" \
    --agents-src "${base_agents}" || return 1
  printf '%s\n' "${dir}/config.toml"
}

# ntm_swarm::doctor — check required tools, providers, and Agent Mail reachability.
ntm_swarm::doctor() {
  local missing=0
  local tool
  for tool in ntm tmux jq am; do
    if ! command -v "${tool}" >/dev/null 2>&1; then
      printf 'ntm_swarm: missing tool: %s\n' "${tool}" >&2
      missing=$((missing + 1))
    fi
  done
  # Optional: hcom (notify) and br (beads) serve only the verbs that use them.
  for tool in hcom br; do
    if ! command -v "${tool}" >/dev/null 2>&1; then
      printf 'ntm_swarm: warning: optional tool not found: %s\n' "${tool}" >&2
    fi
  done
  if command -v tmux >/dev/null 2>&1; then
    ntm_swarm::_doctor_tmux_passthrough >&2
  fi
  ntm_swarm::_doctor_agent_mode >&2
  local trust
  for tool in claude codex agy; do
    if ! command -v "${tool}" >/dev/null 2>&1; then
      printf 'ntm_swarm: warning: provider binary not found on PATH: %s\n' "${tool}" >&2
      continue
    fi
    # A lane whose CLI does not trust the project stops at a folder-trust
    # screen, and send refuses that pane (exit 4) until someone answers it.
    trust="$(ntm_swarm::_local_trust "${tool}")"
    if [[ "${trust}" != trusted ]]; then
      printf 'ntm_swarm: warning: %s records %s as %s; its lanes stop at a folder-trust screen [fix, approval: ntm-swarm.sh trust %s --dry-run, then --confirm PLAN]\n' \
        "${tool}" "$(ntm_swarm::_trust_root "${tool}")" "${trust}" "${tool}" >&2
    fi
    if [[ "${tool}" == codex ]]; then
      ntm_swarm::_doctor_codex_models >&2
    fi
  done
  if command -v copilot >/dev/null 2>&1 && [[ -f "$(ntm_swarm::_trust_store copilot)" ]]; then
    trust="$(ntm_swarm::_local_trust copilot)"
    if [[ "${trust}" != trusted ]]; then
      printf 'ntm_swarm: warning: copilot records %s as %s; its lanes stop at a folder-trust screen [fix, approval: ntm-swarm.sh trust copilot --dry-run, then --confirm PLAN]\n' \
        "$(ntm_swarm::_trust_root copilot)" "${trust}" >&2
    fi
  fi
  if ((missing == 0)); then
    local health
    if health="$(ntm_swarm::_state am-health)"; then
      printf 'ntm_swarm: agent mail: %s\n' "${health}" >&2
      # Parse the JSON instead of matching its spacing (the helper prints it compact).
      if printf '%s\n' "${health}" | jq -e '.server == "alive" and .token_source == null' >/dev/null 2>&1; then
        printf 'ntm_swarm: warning: Agent Mail server is running but no bearer token was found\n' >&2
      fi
      if printf '%s\n' "${health}" | jq -e '.transport == "unavailable"' >/dev/null 2>&1; then
        printf 'ntm_swarm: warning: Agent Mail HTTP service is down; mail and lease commands will fail\n' >&2
      fi
    fi
    # A Claude or Codex lane without allow rules for the Agent Mail tools stops
    # at an approval prompt before every send, so DONE never arrives.
    local rules
    rules="$(bash "${NTM_SWARM_AGENT_MAIL}" doctor --project "${NTM_SWARM_PROJECT_NAME}" \
      --check-allow-rules claude codex agy copilot --perf 2>/dev/null)" || :
    printf '%s\n' "${rules}" | jq -r '.store.warnings[]?' 2>/dev/null | while IFS= read -r tool; do
      printf 'ntm_swarm: warning: Agent Mail %s\n' "${tool}" >&2
    done
    if printf '%s\n' "${rules}" | jq -e '.agy_mcp == "missing"' >/dev/null 2>&1; then
      printf 'ntm_swarm: warning: the Agy MCP config has no agent-mail server; Agy lanes cannot send mail (scripts/sync-mcp.sh)\n' >&2
    fi
    if printf '%s\n' "${rules}" | jq -e '.copilot_mcp == "missing"' >/dev/null 2>&1; then
      printf 'ntm_swarm: warning: the Copilot MCP config has no agent-mail server; Copilot lanes cannot send mail (scripts/sync-mcp.sh)\n' >&2
    fi
    rules="$(printf '%s\n' "${rules}" | jq -r '.allow_rules // {} | to_entries[]
        | select(.value.status == "missing") | .key' 2>/dev/null)" || rules=""
    for tool in ${rules}; do
      printf 'ntm_swarm: warning: %s has no allow rules for the Agent Mail tools; its lanes will stop at an approval prompt before sending mail (agent_mail.sh doctor --check-allow-rules %s)\n' \
        "${tool}" "${tool}" >&2
    done
  fi
  # Agy shows a feedback survey after turns unless showFeedbackSurvey is false;
  # the survey blocks send until someone dismisses it.
  if command -v agy >/dev/null 2>&1 && [[ -f "${NTM_SWARM_AGY_SETTINGS}" ]] \
    && ! jq -e '.showFeedbackSurvey == false' "${NTM_SWARM_AGY_SETTINGS}" >/dev/null 2>&1; then
    printf 'ntm_swarm: warning: Agy shows its feedback survey after turns, which blocks send until dismissed [fix, approval: set "showFeedbackSurvey": false in %s, or /settings in agy]\n' \
      "${NTM_SWARM_AGY_SETTINGS}" >&2
  fi
  ntm_swarm::_doctor_skills >&2 || missing=$((missing + 1))
  ((missing == 0))
}

# ntm_swarm::_doctor_finding LEVEL WHERE MESSAGE [FIX_KIND FIX] — print one
# doctor finding; FIX_KIND is safe (doctor --fix applies it) or approval (the
# user decides).
ntm_swarm::_doctor_finding() {
  local level="$1" where="$2" message="$3" kind="${4:-}" fix="${5:-}"
  if [[ -n "${fix}" ]]; then
    printf 'doctor: %s %s: %s [fix, %s: %s]\n' "${level}" "${where}" "${message}" "${kind}" "${fix}"
  else
    printf 'doctor: %s %s: %s\n' "${level}" "${where}" "${message}"
  fi
}

# ntm_swarm::_doctor_agent_mode — warn when `ntm-agent-mode` on PATH points
# outside artagon-ntm-swarm (e.g., to split sibling artagon-ntm).
ntm_swarm::_doctor_agent_mode() {
  local mode_bin="" mode_link="" mode_dir="" expected_dir=""
  mode_bin="$(command -v ntm-agent-mode 2>/dev/null || true)"
  [[ -n "${mode_bin}" && "${mode_bin}" == /* ]] || return 0
  while [[ -L "${mode_bin}" ]]; do
    mode_link="$(readlink "${mode_bin}" 2>/dev/null || true)"
    [[ -n "${mode_link}" ]] || break
    case "${mode_link}" in
      /*) mode_bin="${mode_link}" ;;
      *) mode_bin="$(dirname "${mode_bin}")/${mode_link}" ;;
    esac
  done
  mode_dir="$(cd "$(dirname "${mode_bin}")" 2>/dev/null && pwd -P || true)"
  expected_dir="$(cd "${NTM_SWARM_LIB_DIR}/.." 2>/dev/null && pwd -P || true)"
  if [[ -n "${mode_dir}" && -n "${expected_dir}" && "${mode_dir}" != "${expected_dir}" \
    && "${mode_dir}" != */artagon-ntm-swarm/* ]]; then
    ntm_swarm::_doctor_finding warn ntm-agent-mode \
      "ntm-agent-mode on PATH resolves outside artagon-ntm-swarm (${mode_dir}/${mode_bin##*/})" \
      approval "ln -sfn ${expected_dir}/ntm-agent-mode.sh ~/.local/bin/ntm-agent-mode"
  fi
}

# ntm_swarm::_doctor_tmux_passthrough [CONFIG_HOME] — inspect the current
# server without changing options or config. CONFIG_HOME selects config paths.
ntm_swarm::_doctor_tmux_passthrough() {
  local config_home="${1:-${HOME}}" passthrough config
  if ! ntm_swarm::_tmux list-sessions >/dev/null 2>&1; then
    ntm_swarm::_doctor_finding info tmux "no running server detected; allow-passthrough was not checked"
    return 0
  fi
  if ! passthrough="$(ntm_swarm::_tmux show-options -gv allow-passthrough 2>/dev/null)"; then
    ntm_swarm::_doctor_finding warn tmux "server is running but allow-passthrough could not be read; check tmux version and option support"
    return 0
  fi
  case "${passthrough}" in
    on)
      ntm_swarm::_doctor_finding info tmux "allow-passthrough is on: visible panes only; hidden-window notifications require all, which also permits invisible panes"
      ;;
    all)
      ntm_swarm::_doctor_finding info tmux "allow-passthrough is all: visible and invisible panes can pass through terminal sequences; prefer on unless hidden-window notifications are needed"
      ;;
    off)
      config="$(ntm_swarm::_tmux_config_path "${config_home}")"
      ntm_swarm::_doctor_finding warn tmux \
        "allow-passthrough is off; terminal notifications may be blocked. Recommend on for visible panes; all also permits invisible panes when hidden-window notifications are needed" \
        approval "ntm-swarm.sh passthrough on --persist --dry-run, then --confirm PLAN (sets tmux allow-passthrough on and persists 'set -g allow-passthrough on' in ${config})"
      ;;
    *)
      ntm_swarm::_doctor_finding warn tmux "server is running but allow-passthrough returned an unrecognized value"
      ;;
  esac
}

# Passthrough toggle: `ntm-swarm passthrough status|on|all|off`. Terminal
# notifications from a lane or lead inside tmux (Claude Code
# preferredNotifChannel iterm2/kitty/ghostty, Codex tui.notification_method
# osc9) reach the outer terminal only when tmux allows passthrough.

# Any config line that already sets the option (set or set-option, any -g cluster).
readonly NTM_SWARM_PASSTHROUGH_LINE_RE='^[[:space:]]*set(-option)?[[:space:]]+-[a-zA-Z]*g[a-zA-Z]*[[:space:]]+allow-passthrough([[:space:]]|$)'

# ntm_swarm::_tmux_config_path [HOME_DIR] — the tmux config this host uses:
# NTM_SWARM_TMUX_CONFIG when set; else an existing ~/.tmux.conf; else an
# existing ~/.config/tmux/tmux.conf; else ~/.tmux.conf (created on --persist).
ntm_swarm::_tmux_config_path() {
  local home="${1:-${HOME}}"
  if [[ -n "${NTM_SWARM_TMUX_CONFIG:-}" ]]; then
    printf '%s\n' "${NTM_SWARM_TMUX_CONFIG}"
  elif [[ ! -f "${home}/.tmux.conf" && -f "${home}/.config/tmux/tmux.conf" ]]; then
    printf '%s\n' "${home}/.config/tmux/tmux.conf"
  else
    printf '%s\n' "${home}/.tmux.conf"
  fi
}

# ntm_swarm::_passthrough_persisted CONFIG — the value the last
# allow-passthrough line in CONFIG sets, or nothing when no line sets it.
ntm_swarm::_passthrough_persisted() {
  local config="$1" line value=""
  [[ -f "${config}" ]] || return 0
  while IFS= read -r line || [[ -n "${line}" ]]; do
    if [[ "${line}" =~ ${NTM_SWARM_PASSTHROUGH_LINE_RE} ]]; then
      line="${line%%#*}"
      # shellcheck disable=SC2086 # split the directive into words on purpose
      set -- ${line}
      value="${4:-}"
    fi
  done <"${config}"
  printf '%s\n' "${value}"
}

# ntm_swarm::_passthrough_live — the server's global value; exit 4 without a
# running server, 1 when the option cannot be read.
ntm_swarm::_passthrough_live() {
  if ! ntm_swarm::_tmux list-sessions >/dev/null 2>&1; then
    ntm_swarm::_err "no running tmux server; start one (any NTM session) and retry"
    return 4
  fi
  ntm_swarm::_tmux show-options -gv allow-passthrough 2>/dev/null || {
    ntm_swarm::_err "tmux could not read allow-passthrough; check the tmux version (3.3+)"
    return 1
  }
}

# ntm_swarm::_passthrough_write CONFIG VALUE BEFORE_SHA — append one
# "set -g allow-passthrough VALUE" override to CONFIG, keeping its existing
# bytes and file mode. A backup CONFIG.bak-ntm-swarm-<UTC>
# is taken first when CONFIG exists. Prints the backup path (or nothing).
# Exit 9 when CONFIG changed since the plan; 1 on a failed write.
ntm_swarm::_passthrough_write() {
  local config="$1" value="$2" before="$3" dir backup="" tmp
  dir="$(dirname -- "${config}")"
  [[ -d "${dir}" ]] || { ntm_swarm::_err "${dir} does not exist; nothing was written"; return 1; }
  if [[ -f "${config}" ]]; then
    if [[ "$(ntm_swarm::_sha256 <"${config}")" != "${before}" ]]; then
      ntm_swarm::_err "${config} changed since the dry run; run --dry-run again, nothing was written"
      return 9
    fi
    backup="${config}.bak-ntm-swarm-$(date -u +%Y%m%dT%H%M%SZ)"
    cp -p -- "${config}" "${backup}" || return 1
  elif [[ "${before}" != absent ]]; then
    ntm_swarm::_err "${config} disappeared since the dry run; run --dry-run again, nothing was written"
    return 9
  fi
  tmp="$(mktemp "${dir}/.ntm-swarm-tmux.XXXXXX")" || return 1
  if [[ -n "${backup}" ]]; then
    cp -p -- "${backup}" "${tmp}" || { rm -f -- "${tmp}"; return 1; }
    # Two newlines separate the override even after an unterminated line or
    # trailing continuation. Never parse or reconstruct the user's commands.
    printf '\n\nset -g allow-passthrough %s # ntm-swarm passthrough\n' "${value}" >>"${tmp}" ||
      { rm -f -- "${tmp}"; return 1; }
  else
    printf 'set -g allow-passthrough %s # ntm-swarm passthrough\n' "${value}" >"${tmp}" ||
      { rm -f -- "${tmp}"; return 1; }
  fi
  mv -f -- "${tmp}" "${config}" || { rm -f -- "${tmp}"; return 1; }
  [[ -z "${backup}" ]] || printf '%s\n' "${backup}"
}

# ntm_swarm::passthrough ACTION DRY_RUN CONFIRM PERSIST — status | on | all | off.
# status is read-only. on/all/off need --dry-run (prints the plan and its
# token) or --confirm PLAN (applies only when a fresh plan matches): set the
# live global option, and with --persist append a tmux config override.
# Exit: 0 ok; 4 no tmux server or a refused config (symlink); 9 stale plan;
# 64 usage; 1 a failed read or write.
ntm_swarm::passthrough() {
  local action="${1:-status}" dry_run="${2:-0}" confirm="${3:-}" persist="${4:-0}"
  local live config persisted config_sha plan backup="" after
  config="$(ntm_swarm::_tmux_config_path)" || return 1
  persisted="$(ntm_swarm::_passthrough_persisted "${config}")" || return 1
  case "${action}" in
    status)
      if ((dry_run == 1)) || [[ -n "${confirm}" ]] || ((persist == 1)); then
        ntm_swarm::_err "passthrough status takes no --dry-run, --confirm, or --persist"
        return 64
      fi
      # Read-only: no server (or an unreadable option) is reported as live: null.
      live="$(ntm_swarm::_passthrough_live 2>/dev/null)" || live=""
      jq -nc --arg live "${live}" --arg config "${config}" --arg persisted "${persisted}" \
        '{live: (if $live == "" then null else $live end), config: $config,
          persisted: (if $persisted == "" then null else $persisted end),
          note: "on: visible panes may pass terminal sequences; all: invisible panes too; off: none"}'
      return 0
      ;;
    on | all | off) ;;
    *)
      ntm_swarm::_err "passthrough takes status, on, all, or off"
      return 64
      ;;
  esac
  if ((dry_run == 1)) && [[ -n "${confirm}" ]]; then
    ntm_swarm::_err "passthrough takes --dry-run or --confirm PLAN, not both"
    return 64
  fi
  if ((dry_run == 0)) && [[ -z "${confirm}" ]]; then
    ntm_swarm::_err "passthrough ${action} requires --dry-run, or --confirm PLAN with the token the dry run printed"
    return 64
  fi
  live="$(ntm_swarm::_passthrough_live)" || return
  config_sha=absent
  if ((persist == 1)); then
    if [[ -L "${config}" ]]; then
      ntm_swarm::_err "${config} is a symlink; edit its target yourself or set NTM_SWARM_TMUX_CONFIG to the real file"
      return 4
    fi
    if [[ -e "${config}" && ! -f "${config}" ]]; then
      ntm_swarm::_err "${config} is not a regular file; nothing was planned"
      return 4
    fi
    if [[ -f "${config}" ]]; then
      config_sha="$(ntm_swarm::_sha256 <"${config}")" || return 1
    fi
  fi
  plan="$(jq -nc -S --arg value "${action}" --arg live "${live}" --argjson persist "${persist}" \
    --arg config "${config}" --arg sha "${config_sha}" \
    '{value: $value, live_before: $live, persist: $persist, config: (if $persist == 1 then $config else null end), config_sha: $sha}' |
    ntm_swarm::_sha256)" || return 1
  if ((dry_run == 1)); then
    jq -nc --arg value "${action}" --arg live "${live}" --argjson persist "${persist}" \
      --arg config "${config}" --arg persisted "${persisted}" --arg plan "${plan}" \
      '{dry_run: true, value: $value, live_before: $live,
        live_change: ("tmux set-option -g allow-passthrough " + $value),
        persist: ($persist == 1), config: $config,
        persisted_before: (if $persisted == "" then null else $persisted end),
        config_change: (if $persist == 1 then ("set -g allow-passthrough " + $value + " # ntm-swarm passthrough (appends an override; preserves existing bytes; backup first)") else null end),
        plan: $plan}'
    return 0
  fi
  if [[ "${confirm}" != "${plan}" ]]; then
    ntm_swarm::_err "the passthrough plan changed since the dry run (value, live setting, or config); run --dry-run again, nothing was changed"
    return 9
  fi
  ntm_swarm::_tmux set-option -g allow-passthrough "${action}" || {
    ntm_swarm::_err "tmux refused set-option -g allow-passthrough ${action}"
    return 1
  }
  after="$(ntm_swarm::_tmux show-options -gv allow-passthrough 2>/dev/null)" || after=""
  if [[ "${after}" != "${action}" ]]; then
    ntm_swarm::_err "tmux reports allow-passthrough=${after:-unreadable} after the change; expected ${action}"
    return 1
  fi
  if ((persist == 1)); then
    backup="$(ntm_swarm::_passthrough_write "${config}" "${action}" "${config_sha}")" || return
  fi
  jq -nc --arg value "${action}" --arg live "${live}" --argjson persist "${persist}" \
    --arg config "${config}" --arg backup "${backup}" --arg plan "${plan}" \
    '{applied: true, value: $value, live_before: $live, live_after: $value,
      persisted: (if $persist == 1 then $config else null end),
      backup: (if $backup == "" then null else $backup end), plan: $plan}'
}

# ntm_swarm::_epoch_of ISO — seconds since the epoch for an RFC 3339 UTC time.
ntm_swarm::_epoch_of() {
  jq -rn --arg t "${1:-}" '$t | sub("\\.[0-9]+Z$"; "Z") | fromdateiso8601' 2>/dev/null
}

# ntm_swarm::_newest_mtime FILE... — the newest modification time (epoch) among
# the files that exist; 0 when none does.
ntm_swarm::_newest_mtime() {
  local file mtime newest=0
  for file in "$@"; do
    [[ -f "${file}" ]] || continue
    mtime="$(stat -c %Y -- "${file}" 2>/dev/null || stat -f %m -- "${file}" 2>/dev/null)" || continue
    [[ "${mtime}" =~ ^[0-9]+$ ]] && ((mtime > newest)) && newest="${mtime}"
  done
  printf '%s\n' "${newest}"
}

# ntm_swarm::doctor_session SESSION LEAD FIX — check one swarm's lanes for the
# problems that stall a round, print a finding with its fix for each, and with
# FIX=1 apply the safe fixes (register-agents --lead re-registers missing mail
# names and renews contact links). Never answers a dialog or restarts a pane.
# Returns 1 when a finding remains.
ntm_swarm::doctor_session() {
  local session="$1" lead="$2" fix="${3:-0}" file record config issues=0 safe_needed=0
  local slot pane pane_index cli mail started observed screen lanes="" started_epoch settings_epoch report bad
  local listing approval workspace_mode
  file="$(ntm_swarm::ownership_file "${session}")" || return
  if [[ ! -f "${file}" ]]; then
    ntm_swarm::_doctor_finding error "${session}" "no ownership record; the front door did not spawn this session"
    return 1
  fi
  record="$(cat -- "${file}")" || return 1
  workspace_mode="$(jq -r '.workspace_mode // "shared"' <<<"${record}")" || return 1
  config="$(ntm_swarm::ensure_config 2>/dev/null)" || config=""
  settings_epoch="$(ntm_swarm::_newest_mtime "${NTM_SWARM_PROJECT_NAME}/.claude/settings.json" \
    "${NTM_SWARM_PROJECT_NAME}/.claude/settings.local.json" "${HOME}/.claude/settings.json")"
  listing="$(ntm_swarm::_tmux list-panes -a -F $'#{pane_id}\t#{session_name}\t#{pane_current_command}' 2>/dev/null)" \
    || listing=""
  if printf '%s\n' "${record}" | jq -e '.status == "spawning"' >/dev/null 2>&1 \
    && ! ntm_swarm::_record_owner_alive "${record}"; then
    ntm_swarm::_doctor_finding issue "${session}" "the spawn was interrupted (record at spawning, spawner gone); its panes may be half started" \
      approval "$(ntm_swarm::_lifecycle_hint "${workspace_mode}" "ntm-swarm.sh cleanup ${session}, then spawn again")"
    issues=$((issues + 1))
  fi
  local row
  while IFS= read -r row; do
    # Split by hand: read with a tab IFS merges empty fields (an empty mail name
    # would shift the start time into it).
    slot="${row%%$'\t'*}" row="${row#*$'\t'}"
    pane="${row%%$'\t'*}" row="${row#*$'\t'}"
    pane_index="${row%%$'\t'*}" row="${row#*$'\t'}"
    cli="${row%%$'\t'*}" row="${row#*$'\t'}"
    mail="${row%%$'\t'*}" started="${row#*$'\t'}"
    [[ -n "${slot}" && "${pane}" =~ ^%[0-9]+$ ]] || continue
    if [[ -z "${mail}" ]]; then
      ntm_swarm::_doctor_finding issue "${slot} ${pane}" "no Agent Mail name (a relaunched pane gets a new slot)" \
        safe "ntm-swarm.sh register-agents --lead ${lead:-LEAD}"
      issues=$((issues + 1)) safe_needed=1
    else
      lanes+="${lanes:+,}${mail}"
    fi
    case "$(ntm_swarm::_cli_running "${listing}" "${session}" "${pane}")" in
      false)
        ntm_swarm::_doctor_finding issue "${slot} ${pane}" "the pane is back at a shell: its CLI quit or never started" \
          approval "$(ntm_swarm::_lifecycle_hint "${workspace_mode}" "ntm-swarm.sh recover ${session} --pane=${pane}, then register-agents --lead ${lead:-LEAD}")"
        issues=$((issues + 1))
        continue
        ;;
      gone)
        ntm_swarm::_doctor_finding issue "${slot} ${pane}" "the pane is gone from ${session}" \
          approval "$(ntm_swarm::_lifecycle_hint "${workspace_mode}" "ntm-swarm.sh cleanup ${session}, then spawn again")"
        issues=$((issues + 1))
        continue
        ;;
    esac
    if [[ -n "${config}" ]] && screen="$(ntm_swarm::_detect_screen_text "${session}" "${pane}" "${pane_index}" "${config}")"; then
      approval="$(ntm_swarm::_approval_in "${screen}" "${cli}")"
      # A pane running a step shows no dialog: any dialog text is tool output.
      if ntm_swarm::_screen_working "${screen}"; then
        :
      elif ntm_swarm::_trust_screen_active "${screen}"; then
        ntm_swarm::_doctor_finding issue "${slot} ${pane}" "folder-trust screen is open" \
          approval "ntm-swarm.sh trust --dry-run, then --confirm PLAN (or answer it in the pane)"
        issues=$((issues + 1))
      elif ntm_swarm::_survey_screen_active "${screen}"; then
        ntm_swarm::_doctor_finding issue "${slot} ${pane}" "the Agy feedback survey is open; send refuses the pane" \
          approval "ntm-swarm.sh answer ${session} ${pane} --choice dismiss --dry-run, then --confirm PLAN"
        issues=$((issues + 1))
      elif [[ -n "${approval}" ]]; then
        ntm_swarm::_doctor_finding issue "${slot} ${pane}" \
          "${approval%% *} asks for permission (\"${approval#* }\"); the lane waits for the user" \
          approval "$(ntm_swarm::_approval_fix "${approval%% *}" "${workspace_mode}")"
        issues=$((issues + 1))
      elif ntm_swarm::_modal_screen_active "${screen}"; then
        ntm_swarm::_doctor_finding issue "${slot} ${pane}" "an approval dialog is open; the lane waits for the user" \
          approval "answer it in the pane, or approve that one dialog explicitly"
        issues=$((issues + 1))
      fi
    fi
    if [[ "${cli}" == claude-code ]]; then
      started_epoch="$(ntm_swarm::_epoch_of "${started}")" || started_epoch=""
      if [[ "${started_epoch}" =~ ^[0-9]+$ ]] && ((settings_epoch > started_epoch)); then
        ntm_swarm::_doctor_finding issue "${slot} ${pane}" "Claude settings changed after this pane started; it has not loaded the new allow rules" \
          approval "$(ntm_swarm::_lifecycle_hint "${workspace_mode}" "ntm-swarm.sh recover ${session} --pane=${pane}, then register-agents --lead ${lead:-LEAD}")"
        issues=$((issues + 1))
      fi
      observed="$(ntm_swarm::_observed_mode "${pane}")"
      if [[ "${observed}" == plan ]]; then
        ntm_swarm::_doctor_finding warn "${slot} ${pane}" "Claude in plan mode asks before every Agent Mail send, even with the allow rule; its DONE waits for the user"
      fi
    fi
  done <<<"$(printf '%s\n' "${record}" | jq -r '(.agents // {}) | to_entries[] | select(.value.present == true)
    | [.key, (.value.pane_id // ""), ((.value.pane_index // "") | tostring), (.value.cli // ""),
       (.value.mail_name // ""), (.value.pane_started_at // "")] | @tsv')"
  if [[ -n "${lead}" && -n "${lanes}" ]]; then
    report="$(bash "${NTM_SWARM_AGENT_MAIL}" doctor --project "${NTM_SWARM_PROJECT_NAME}" --lead "${lead}" \
      --lanes "${lanes}" 2>/dev/null)" || :
    bad="$(printf '%s\n' "${report}" | jq -r '.contacts // {} | to_entries[] | select(.value.status != "ok")
      | "\(.key)=\(.value.status)"' 2>/dev/null | tr '\n' ' ')"
    if [[ -n "${bad// /}" ]]; then
      ntm_swarm::_doctor_finding issue "${session}" "contact links to ${lead}: ${bad% }; a lane's first send can stall on a handshake" \
        safe "ntm-swarm.sh register-agents --lead ${lead}"
      issues=$((issues + 1)) safe_needed=1
    fi
  elif [[ -z "${lead}" ]]; then
    ntm_swarm::_doctor_finding warn "${session}" "contact links not checked; pass --lead NAME"
  fi
  if ((fix && safe_needed)); then
    if [[ -z "${lead}" ]]; then
      ntm_swarm::_doctor_finding error "${session}" "--fix needs --lead NAME to re-link the lanes"
      return 1
    fi
    if ntm_swarm::register_swarm_agents "${session}" "${lead}" >/dev/null; then
      ntm_swarm::_doctor_finding fixed "${session}" "re-registered the lanes and renewed their contact links to ${lead}"
      # Run the checks once more so the result reflects the fix.
      printf 'doctor: recheck after the fix:\n'
      ntm_swarm::doctor_session "${session}" "${lead}" 0
      return
    fi
    ntm_swarm::_doctor_finding error "${session}" "register-agents --lead ${lead} failed"
  fi
  ((issues == 0))
}

# ntm_swarm::_doctor_skills — check that each packaged SKILL.md front matter
# parses (a loader skips a skill whose front matter does not). Needs yq.
ntm_swarm::_doctor_skills() {
  local root="${NTM_SWARM_LIB_DIR%/scripts/lib}" skill bad=0
  command -v yq >/dev/null 2>&1 || return 0
  for skill in "${root}"/skills/*/SKILL.md; do
    [[ -f "${skill}" ]] || continue
    if ! yq --front-matter=extract -e '.name and .description' "${skill}" >/dev/null 2>&1; then
      ntm_swarm::_doctor_finding issue "${skill#"${root}/"}" "front matter does not parse; CLIs skip this skill" \
        approval "quote the description with double quotes or remove the bare apostrophe"
      bad=$((bad + 1))
    fi
  done
  ((bad == 0))
}

# ntm_swarm::_status_json — print `ntm status SESSION --json`.
# ntm_swarm::_ntm reports a failure without its stderr text.
ntm_swarm::_status_json() {
  local session="$1"
  local config="$2"
  local output
  output="$(ntm_swarm::_ntm --config "${config}" status "${session}" --json)" || return 1
  local ownership
  ownership="$(ntm_swarm::ownership_file "${session}")" || return
  if [[ -e "${ownership%/*}/eval.json" || -L "${ownership%/*}/eval.json" ]]; then
    ntm_swarm::_eval_status "${session}" "${ownership}" "${output}"
    return
  fi
  printf '%s\n' "${output}"
}

# ntm_swarm::_bind — bind live panes into the ownership record; prints bound count.
ntm_swarm::_bind() {
  local session="$1"
  local config="$2"
  local file="$3"
  local status_json
  status_json="$(ntm_swarm::_status_json "${session}" "${config}")" || return 1
  printf '%s\n' "${status_json}" \
    | ntm_swarm::_state bind --file "${file}" --table "$(agent_identity::table)"
}

# ntm_swarm::_bind_until SESSION CONFIG FILE EXPECTED — bind every second until
# EXPECTED panes are bound or NTM_SWARM_BIND_TIMEOUT seconds pass; print the
# last bound count.
ntm_swarm::_bind_until() {
  local session="$1" config="$2" file="$3" expected="$4"
  local timeout="${NTM_SWARM_BIND_TIMEOUT:-30}" waited=0 bound=0
  [[ "${timeout}" =~ ^[0-9]+$ ]] || timeout=30
  while :; do
    bound="$(ntm_swarm::_bind "${session}" "${config}" "${file}")" || bound=0
    [[ "${bound}" =~ ^[0-9]+$ ]] || bound=0
    if ((bound >= expected || waited >= timeout)); then
      break
    fi
    sleep 1
    waited=$((waited + 1))
  done
  printf '%s\n' "${bound}"
}

# ntm_swarm::_boot_check_failed_only SPAWN_TEXT — 0 when NTM's spawn receipt
# shows every agent launched and only the --verify-boot step did not end [OK].
ntm_swarm::_boot_check_failed_only() {
  local text="$1"
  [[ "${text}" == *"Launching "*" agent(s)..."*"[OK]"* ]] || return 1
  [[ "${text}" == *"reached a working prompt..."* ]] || return 1
  [[ "${text}" != *"reached a working prompt... [OK]"* ]]
}

# ntm_swarm::_panes_run_agents FILE — 0 when every present pane of the record
# runs a foreground program that is not a login shell (its agent CLI started
# and has not exited back to the shell).
ntm_swarm::_panes_run_agents() {
  local file="$1" pane command count=0
  while IFS= read -r pane; do
    [[ "${pane}" =~ ^%[0-9]+$ ]] || return 1
    command="$(ntm_swarm::_tmux display-message -p -t "${pane}" '#{pane_current_command}' 2>/dev/null)" \
      || return 1
    case "${command#-}" in
      '' | bash | zsh | sh | dash | fish | ksh | mksh | tcsh | csh | login) return 1 ;;
    esac
    count=$((count + 1))
  done < <(jq -r '.agents // {} | .[] | select(.present == true) | .pane_id // ""' "${file}" 2>/dev/null)
  ((count > 0))
}

# ntm_swarm::bind_panes — rebind canonical pane ids for an owned session.
ntm_swarm::bind_panes() {
  local session file config
  session="$(ntm_swarm::canonical_session "${1:-}")" || return
  file="$(ntm_swarm::ownership_file "${session}")" || return
  config="$(ntm_swarm::ensure_config)" || return 1
  ntm_swarm::_state verify-owner --file "${file}" --session "${session}" \
    --project-root "${NTM_SWARM_REPO_ROOT}" >/dev/null || return
  ntm_swarm::_bind "${session}" "${config}" "${file}" >/dev/null
}

# ntm_swarm::_verify_live_session — prove running ownership and the requested pane.
# Args: SESSION PANE FILE CONFIG. Prints the proven live pane ids.
ntm_swarm::_verify_live_session() {
  local session="$1" pane="$2" file="$3" config="$4"
  local state status_json live_panes workspace
  state="$(ntm_swarm::_state verify-owner --file "${file}" --session "${session}" \
    --project-root "${NTM_SWARM_REPO_ROOT}")" || return
  if [[ "${state}" != running ]]; then
    ntm_swarm::_err "session status is ${state}; expected running"
    return 3
  fi
  workspace="$(ntm_workspace::load "${file}")" || return
  if [[ "${workspace}" != null && "$(printf '%s\n' "${workspace}" | jq -r '.phase')" != bound ]]; then
    ntm_swarm::_err 'workspace outcome needs reconciliation before dispatch or recovery'
    return 3
  fi
  if ! ntm_swarm::_tmux has-session -t "=${session}" 2>/dev/null; then
    ntm_swarm::_err "session ${session} is not running"
    return 3
  fi
  status_json="$(ntm_swarm::_status_json "${session}" "${config}")" || return 1
  live_panes="$(printf '%s\n' "${status_json}" | ntm_swarm::_state check-panes \
    --file "${file}" --session "${session}" --project-root "${NTM_SWARM_REPO_ROOT}")" || return
  case ",${live_panes}," in
    *",${pane},"*) printf '%s\n' "${live_panes}" ;;
    *)
      ntm_swarm::_err "pane ${pane} is not in the live ownership proof"
      return 3
      ;;
  esac
}

# ntm_swarm::spawn — spawn an owned ensemble.
# Args: [SESSION] [AGENTS_SPEC] [MODE] [MODE_SOURCE argv|env] [DRY_RUN 0|1] [CONFIRM_PLAN].
# AGENTS_SPEC example: cc=1:opus,cod=1:gpt-6-luna@xhigh,agy=1,agyx=1:gemini-4-argon-high
# MODE (see ntm-agent-mode.sh) reaches every pane as NTM_AGENT_MODE through
# `ntm spawn --pane-env`, with NTM_AGENT_MODE_CONFIRMED (0, or the confirmed
# 64-hex plan for yolo). Pane env is passed only when a MODE is given or the tmux
# server inherited NTM_AGENT_MODE (then NTM_AGENT_MODE=default overrides it);
# otherwise no pane env, so recover keeps working (NTM refuses
# --robot-restart-pane for a pane started with --pane-env). A pane that resolves
# to yolo needs MODE from argv and a --dry-run, then --confirm PLAN, whose plan
# shows each yolo provider's trust and hook preflight.
ntm_swarm::spawn() {
  if [[ "${7:-0}" == 1 && "${5:-0}" != 1 ]]; then
    # All front-door worktree launches share the Git repository lock. Never
    # break an unknown lock: a crashed provisioning run needs reconciliation.
    (
      local common lock lock_rc
      common="$(ntm_workspace::common_dir "${NTM_SWARM_REPO_ROOT}")" || exit 3
      lock="${common}/ntm-swarm-worktrees.lock"
      (umask 077 && mkdir "${lock}") 2>/dev/null || {
        ntm_swarm::_err 'worktree repository lock held; reconcile before retry'
        exit 75
      }
      trap 'lock_rc=$?; if ((lock_rc != 130 && lock_rc != 143 && lock_rc != 129)); then rmdir -- "${lock}"; fi; ntm_swarm::cleanup_handler; exit "${lock_rc}"' EXIT
      ntm_swarm::_spawn "$@"
    )
  else
    ntm_swarm::_spawn "$@"
  fi
}

ntm_swarm::_spawn() {
  local session file config spec explicit_spec mode flags_output run_id label expected line
  local mode_source dry_run confirm inherited key pane_mode effective="" pane_env=0 confirmed=0
  local yolo_keys="" preview plan=""
  local worktrees="${7:-0}" workspace='null' workspace_recheck
  local eval_manifest="${8:-}" eval_sha256="${9:-}" eval_owner="${10:-}"
  local lanes_file="${11:-}" allow_proj="${12:-0}" show_personas="${13:-0}"
  local -a agent_flags=() check_flags=() keys=()
  session="$(ntm_swarm::canonical_session "${1:-}")" || return
  explicit_spec="${2:-}"
  if [[ -n "${explicit_spec}" && -n "${lanes_file}" ]]; then
    ntm_swarm::_err "spawn takes --agents or --lanes-file, not both"
    return 64
  fi
  if [[ -n "${lanes_file}" ]]; then
    spec=""
  else
    spec="${explicit_spec:-${NTM_SWARM_AGENTS:-}}"
  fi
  mode="${3:-}"
  mode_source="${4:-argv}"
  dry_run="${5:-0}"
  confirm="${6:-}"
  if ((show_personas == 1 && dry_run == 0)); then
    ntm_swarm::_err "--show-personas requires --dry-run"
    return 64
  fi
  [[ "${worktrees}" == 0 || "${worktrees}" == 1 ]] || {
    ntm_swarm::_err 'WORKTREES must be 0 or 1'
    return 64
  }
  [[ -n "${mode}" ]] || mode_source=""
  # The launcher's own environment never chooses a pane mode.
  unset NTM_AGENT_MODE NTM_AGENT_MODE_CONFIRMED
  local default_mode="${NTM_SWARM_DEFAULT_MODE:-yolo}" env_mode=""
  [[ "${mode_source}" != env ]] || env_mode="${mode}"
  if [[ -z "$(ntm_swarm::_server_mode)" && "${default_mode}" != none ]]; then
    if [[ -z "${mode}" ]]; then
      mode="${default_mode}"
      mode_source=default
    elif [[ "${mode}" == *:* && ! "${mode}" =~ (^|\+)all: ]]; then
      mode="${mode}+all:${default_mode}"
    fi
  fi
  if [[ -n "${mode}" ]] && ! bash "${NTM_SWARM_AGENT_MODE}" --check --mode "${mode}"; then
    ntm_swarm::_err "invalid --mode ${mode}; see ${NTM_SWARM_AGENT_MODE} --help"
    return 64
  fi
  if ((dry_run == 1)) && [[ -n "${confirm}" ]]; then
    ntm_swarm::_err "spawn takes --dry-run or --confirm PLAN, not both"
    return 64
  fi
  # Compile lane specs / manifests: Stage-1 and snapshot-backed spawns run
  # compile-personas once; pure role-less spawns stay on fast Bash+jq unless
  # --show-personas or NTM_SWARM_SNAPSHOT_BASE is set, and legacy single-#ROLE
  # specs retain a Bash+jq fallback if python3 is unavailable on PATH.
  local compiled_json="" entries_json="" canonical_spec="" compiled_lanes_file=""
  local persona_env="" persona_generation="" persona_snapshot_root=""
  local requires_project_opt_in="false" personas_json='[]' show_personas_json='null'
  local use_compiler=0
  if [[ -n "${lanes_file}" ]] || ((show_personas == 1 || allow_proj == 1)) || [[ -n "${NTM_SWARM_SNAPSHOT_BASE:-}" ]]; then
    use_compiler=1
  elif [[ "${spec}" == *#* ]]; then
    if ntm_swarm_state::_is_stage1_spec "${spec}" 2>/dev/null || [[ "${spec#*#}" == *+* || "${spec#*#}" == *:* ]]; then
      use_compiler=1
    elif command -v python3 >/dev/null 2>&1; then
      use_compiler=1
    fi
  fi

  if ((use_compiler == 1)); then
    local -a comp_args=(
      compile-personas
      --spec "${spec}"
      --lanes-file "${lanes_file}"
      --repo-root "${NTM_SWARM_REPO_ROOT}"
      --session "${session}"
      --project-name "${NTM_SWARM_PROJECT_NAME}"
      --snapshot-base "${NTM_SWARM_SNAPSHOT_BASE:-}"
    )
    if ((allow_proj == 1)); then
      comp_args+=(--allow-project-personas)
    fi
    if ! compiled_json="$(ntm_swarm::_state "${comp_args[@]}")"; then
      return 64
    fi
    canonical_spec="$(printf '%s\n' "${compiled_json}" | jq -r '.canonical_spec')" || return 1
    compiled_lanes_file="$(printf '%s\n' "${compiled_json}" | jq -r '.lanes_file // ""')" || return 1
    entries_json="$(printf '%s\n' "${compiled_json}" | jq -c '.entries')" || return 1
    persona_env="$(printf '%s\n' "${compiled_json}" | jq -r '.persona_env // ""')" || return 1
    persona_generation="$(printf '%s\n' "${compiled_json}" | jq -r '.generation // ""')" || return 1
    persona_snapshot_root="$(printf '%s\n' "${compiled_json}" | jq -r '.snapshot_root // ""')" || return 1
    requires_project_opt_in="$(printf '%s\n' "${compiled_json}" | jq -r 'if .requires_project_opt_in then "true" else "false" end')" || return 1
    personas_json="$(printf '%s\n' "${compiled_json}" | jq -c '.personas_preview')" || return 1
    show_personas_json="$(printf '%s\n' "${compiled_json}" | jq -c '.show_personas')" || return 1
    expected="$(printf '%s\n' "${compiled_json}" | jq -r '.expected_panes')" || return 1
    while IFS= read -r line; do
      [[ -n "${line}" ]] && agent_flags+=("${line}")
    done < <(printf '%s\n' "${compiled_json}" | jq -r '.agent_flags[]')
  else
    if ! entries_json="$(ntm_swarm::_state agents-entries --spec "${spec}")"; then
      return 64
    fi
    canonical_spec="$(ntm_swarm::_state canonical_agents_spec "${spec}" 2>/dev/null)" || canonical_spec="${spec:-cc=1,cod=1,agy=1}"
    # Bash+jq fallback also emits KEY/MODEL:none for role-less siblings on mixed keys (CARBON-14).
    persona_env="$(printf '%s\n' "${entries_json}" | jq -r '
      (any(.[]; .key == "agy" and .role != "")) as $agy_has
      | [group_by(.key)[] as $grp
         | ($grp[0].key) as $k
         | if all($grp[]; .role == "") then
             (if $k == "agyx" and $agy_has then "agyx:none" else empty end)
           elif (any($grp[]; .model == "") and any($grp[]; .model != "")) or (($grp | length) == 1 and $grp[0].model == "") then
             "\($k):\($grp[0].role)"
           else
             ($grp[] | "\($k)/\(.model | sub("@.*$"; "")):\(if .role != "" then .role else "none" end)")
           end] | join("+")')" || return 1
    personas_json="$(printf '%s\n' "${entries_json}" | jq -c '[.[] | select(.role != "")
      | {key, model, role, persona_sha256}]')" || return 1
    flags_output="$(ntm_swarm::_state agents-flags --spec "${spec}")" || return 64
    expected=""
    while IFS= read -r line; do
      if [[ -z "${expected}" ]]; then
        expected="${line}"
      else
        agent_flags+=("${line}")
      fi
    done <<<"${flags_output}"
  fi
  # Planning lanes do not get the default: a key whose every entry has the
  # planner role runs in plan mode (a mode is per key, so a key that mixes
  # planner and other lanes keeps the default).
  if [[ "${mode_source}" == default ]]; then
    local planner_keys
    planner_keys="$(printf '%s\n' "${entries_json}" | jq -r 'group_by(.key)[]
      | select(all(.[]; .role == "planner")) | .[0].key + ":plan"' | paste -sd+ -)" || planner_keys=""
    if [[ -n "${planner_keys}" ]]; then
      mode="${planner_keys}+all:${default_mode}"
    fi
  fi
  # Derive unique mode keys strictly from compiled entries_json (CARBON-12).
  while IFS= read -r key; do
    if [[ -n "${key}" ]] && key="$(ntm_swarm::_mode_key "${key}")"; then
      [[ " ${keys[*]+"${keys[*]}"} " == *" ${key} "* ]] || keys+=("${key}")
    fi
  done < <(printf '%s\n' "${entries_json}" | jq -r '.[].key')
  ntm_swarm::_check_codex_models "${entries_json}" || return
  inherited="$(ntm_swarm::_server_mode)"
  if [[ -n "${mode}" || -n "${inherited}" ]]; then
    pane_env=1
    effective="${mode:-default}"
  fi
  for key in ${keys[@]+"${keys[@]}"}; do
    pane_mode="$(ntm_swarm::_pane_mode "${mode}" "${key}")"
    if [[ "${pane_mode}" == yolo && " ${yolo_keys} " != *" ${key} "* ]]; then
      yolo_keys+="${yolo_keys:+ }${key}"
    fi
  done
  if [[ -n "${yolo_keys}" ]]; then
    # yolo comes from --mode on argv or from the swarm default; never from
    # NTM_SWARM_MODE in the environment.
    if [[ "${mode_source}" == env && "${env_mode}" == *yolo* ]]; then
      ntm_swarm::_err "NTM_SWARM_MODE never selects yolo; pass --mode on the command line or use the default"
      return 64
    fi
    if ((dry_run == 0)) && [[ -z "${confirm}" ]]; then
      ntm_swarm::_err "a yolo spawn needs --dry-run first, then --confirm PLAN with the plan it prints"
      return 64
    fi
  fi
  if [[ "${requires_project_opt_in}" == "true" ]] && ((dry_run == 0)) && [[ -z "${confirm}" ]]; then
    ntm_swarm::_err "project personas require --dry-run first (inspect rendered persona_lanes), then --confirm PLAN"
    return 64
  fi
  if ((worktrees == 1)); then
    if ((dry_run == 0)) && [[ -z "${confirm}" ]]; then
      ntm_swarm::_err 'a worktree spawn needs --dry-run first, then --confirm PLAN in every mode'
      return 64
    fi
    # Probe native support in preview too; no session or checkout is created.
    ntm_swarm::_check_spawn_flags "${NTM_SWARM_DEFAULT_CONFIG}" --worktrees || return
    workspace="$(ntm_swarm::_worktree_plan "${session}" "${entries_json}")" || return
  fi
  # Accept --confirm PLAN in ALL modes; compute plan whenever dry-run, confirm,
  # yolo, worktrees, or project personas are active.
  if [[ -n "${yolo_keys}" || -n "${confirm}" || "${requires_project_opt_in}" == "true" ]] || ((dry_run == 1 || worktrees == 1)); then
    preview="$(ntm_swarm::_spawn_preview "${session}" "${canonical_spec}" "${effective}" "${mode_source}" "${pane_env}" \
      "${inherited}" "${yolo_keys}" ${keys[@]+"${keys[@]}"})" || return
    # The plan covers each lane's role, raw source digests, rendered digest, generation, and snapshot root.
    preview="$(printf '%s\n' "${preview}" | jq -c \
      --argjson personas "${personas_json}" \
      --arg pgen "${persona_generation}" \
      --arg psroot "${persona_snapshot_root}" \
      --argjson pproj "${requires_project_opt_in}" \
      '. + {personas: $personas}
       + (if $pgen == "" then {} else {persona_generation: $pgen, persona_snapshot_root: $psroot} end)
       + (if $pproj then {allow_project_personas: true} else {} end)')" \
      || return 1
    preview="$(printf '%s\n' "${preview}" | jq -c --argjson workspace "${workspace}" '. + {workspace:$workspace}')" || return 1
    plan="$(printf '%s\n' "${preview}" | jq -cS . | ntm_swarm::_sha256)" || return 1
    if ((dry_run == 1)); then
      local emit_show=0
      if ((show_personas == 1)) || [[ "${requires_project_opt_in}" == "true" ]]; then
        emit_show=1
      fi
      printf '%s\n' "${preview}" | jq -c \
        --arg plan "${plan}" \
        --argjson yolo "$([[ -n "${yolo_keys}" ]] && printf true || printf false)" \
        --arg penv "${persona_env}" \
        --arg pgen "${persona_generation}" \
        --arg psroot "${persona_snapshot_root}" \
        --argjson show_flag "${emit_show}" \
        --argjson show_doc "${show_personas_json}" \
        '. + {dry_run: true, mutations: "none", yolo: $yolo, plan: $plan,
              warnings: ((if $yolo then ["worker_yolo_mode"] else [] end)
                + [(.lane_trust // [])[] | select(.local_trust != "trusted") | "folder_not_trusted:" + .provider]),
              pane_env_flags: ((if .pane_env then ["NTM_AGENT_MODE=" + .mode,
                "NTM_AGENT_MODE_CONFIRMED=" + (if $yolo then $plan else "0" end)] else [] end)
                + (if $pgen != "" then ["NTM_AGENT_PERSONA_ROOT=" + $psroot,
                    "NTM_AGENT_PERSONA_GENERATION=" + $pgen,
                    "NTM_AGENT_PERSONA=" + $penv]
                   elif $penv != "" then ["NTM_AGENT_PERSONA=" + $penv]
                   else [] end))}
         + (if $show_flag == 1 and $show_doc != null then
              {generation: $show_doc.generation, snapshot_root: $show_doc.snapshot_root, persona_lanes: $show_doc.lanes}
            else {} end)'
      return 0
    fi
    confirm="${confirm#sha256:}"
    if [[ ! "${confirm}" =~ ^[0-9a-f]{64}$ ]]; then
      ntm_swarm::_err "--confirm takes the 64-hex plan the dry run printed"
      return 64
    fi
    if [[ "${confirm}" != "${plan}" ]]; then
      ntm_swarm::_err "the spawn plan changed since the dry run (mode, agents, personas, workspace, inputs, trust, or hooks); run --dry-run again, nothing was spawned"
      return 9
    fi
    if [[ -n "${yolo_keys}" ]]; then confirmed=1; fi
  fi
  label="${session#"${NTM_SWARM_PROJECT_SLUG}"}"
  label="${label#--}"
  ntm_swarm::ensure_scratch || return 1
  file="$(ntm_swarm::ownership_file "${session}")" || return
  # A session that exists before this spawn was not created by it. Refuse
  # before writing a record, so the failure path below can never bind (and a
  # later cleanup can never kill) panes of a foreign session with this name.
  if ntm_swarm::_tmux has-session -t "=${session}" 2>/dev/null; then
    if [[ -f "${file}" ]]; then
      ntm_swarm::_err "session ${session} already exists; $(ntm_swarm::_session_health "${session}" "${file}")"
    else
      ntm_swarm::_err "session ${session} already exists and was not created by this spawn; refusing"
    fi
    return 3
  fi
  if ((worktrees == 0)); then
    run_id="$(ntm_swarm::_state init --file "${file}" --session "${session}" \
      --project-root "${NTM_SWARM_REPO_ROOT}" --project-key "${NTM_SWARM_PROJECT_NAME}" \
      --agents-spec "${canonical_spec}" --entries-json "${entries_json}" \
      --persona-generation "${persona_generation}" --persona-snapshot-root "${persona_snapshot_root}" \
      --lanes-file "${compiled_lanes_file}" --expected-panes "${expected}" \
      --owner-pid "$$" --workspace-plan "${workspace}")" || return
    if [[ -n "${persona_generation}" ]]; then
      local comp_tmp
      ntm_swarm::_mktemp comp_tmp || return 1
      printf '%s\n' "${compiled_json}" >"${comp_tmp}"
      if ! ntm_swarm::_state publish-personas --compiled-file "${comp_tmp}" \
        --run-id "${run_id}" --session "${session}" \
        --binding-dir "${NTM_SWARM_BINDING_DIR:-}" >/dev/null; then
        ntm_swarm::_state set-status --file "${file}" --status spawn_failed
        return 1
      fi
    fi
    if [[ -n "${eval_manifest}" ]]; then
      ntm_swarm::_eval_helper journal "${eval_manifest}" "${eval_sha256}" \
        "${eval_owner}" "${file}" >/dev/null || return
    fi
  fi
  check_flags=(${agent_flags[@]+"${agent_flags[@]}"})
  if ((pane_env == 1)) || [[ -n "${persona_env}" || -n "${persona_generation}" ]]; then
    check_flags+=(--pane-env)
  fi
  if ((worktrees == 1)); then check_flags+=(--worktrees); fi
  if ! config="$(ntm_swarm::ensure_config)" \
    || ! ntm_swarm::_check_spawn_flags "${config}" ${check_flags[@]+"${check_flags[@]}"}; then
    if ((worktrees == 0)); then ntm_swarm::_state set-status --file "${file}" --status spawn_failed; fi
    return 1
  fi
  if [[ -n "${eval_manifest}" ]]; then
    local eval_config
    eval_config="$(ntm_swarm::_eval_helper pin-config "${eval_manifest}" "${eval_sha256}" \
      "${eval_owner}" "${config}")" || return
    config="$(printf '%s\n' "${eval_config}" | jq -er '.config_path')" || return
  fi

  ntm_swarm::_warn_untrusted ${keys[@]+"${keys[@]}"}
  local -a spawn_args=(--config "${config}" spawn "${NTM_SWARM_PROJECT_SLUG}" --no-user --safety)
  if ((worktrees == 1)); then spawn_args+=(--worktrees); fi
  if [[ "${NTM_SWARM_SPAWN_RECOVERY:-0}" != 1 ]]; then
    spawn_args+=(--no-recovery --no-cass-context)
  fi
  if [[ -z "${eval_manifest}" ]]; then spawn_args+=(--verify-boot); fi
  spawn_args+=(${agent_flags[@]+"${agent_flags[@]}"})
  local seed_env_json='{}'
  if ((pane_env == 1)); then
    local conf_val="0"
    if ((confirmed == 1)); then conf_val="${plan}"; fi
    spawn_args+=(--pane-env "NTM_AGENT_MODE=${effective}")
    spawn_args+=(--pane-env "NTM_AGENT_MODE_CONFIRMED=${conf_val}")
    seed_env_json="$(printf '%s\n' "${seed_env_json}" | jq -c \
      --arg m "${effective}" --arg c "${conf_val}" \
      '. + {NTM_AGENT_MODE: $m, NTM_AGENT_MODE_CONFIRMED: $c}')" || return 1
  fi
  if [[ -n "${persona_generation}" ]]; then
    spawn_args+=(--pane-env "NTM_AGENT_PERSONA_ROOT=${persona_snapshot_root}")
    spawn_args+=(--pane-env "NTM_AGENT_PERSONA_GENERATION=${persona_generation}")
    spawn_args+=(--pane-env "NTM_AGENT_PERSONA=${persona_env}")
    seed_env_json="$(printf '%s\n' "${seed_env_json}" | jq -c \
      --arg r "${persona_snapshot_root}" --arg g "${persona_generation}" --arg p "${persona_env}" \
      '. + {NTM_AGENT_PERSONA_ROOT: $r, NTM_AGENT_PERSONA_GENERATION: $g, NTM_AGENT_PERSONA: $p}')" || return 1
  elif [[ -n "${persona_env}" ]]; then
    spawn_args+=(--pane-env "NTM_AGENT_PERSONA=${persona_env}")
    seed_env_json="$(printf '%s\n' "${seed_env_json}" | jq -c \
      --arg p "${persona_env}" '. + {NTM_AGENT_PERSONA: $p}')" || return 1
  fi
  if [[ -n "${eval_manifest}" ]]; then
    spawn_args+=(--pane-env "NTM_EVAL_MANIFEST=${eval_manifest}")
    spawn_args+=(--pane-env "NTM_EVAL_MANIFEST_SHA256=${eval_sha256}")
    spawn_args+=(--pane-env "NTM_EVAL_RUN_DIR=${eval_owner}")
    spawn_args+=(--pane-env "NTM_EVAL_PYTHON=${NTM_EVAL_PYTHON}")
    spawn_args+=(--pane-env "NTM_EVAL_PYTHON_SHA256=${NTM_EVAL_PYTHON_SHA256}")
    if [[ -n "${MCP_TOOL_TIMEOUT+x}" ]]; then
      spawn_args+=(--pane-env "MCP_TOOL_TIMEOUT=${MCP_TOOL_TIMEOUT}")
    fi
  fi
  if [[ -n "${label}" ]]; then
    spawn_args+=(--label "${label}")
  fi
  local spawn_started
  spawn_started="$(date +%s)"
  if ntm_swarm::_tmux has-session -t "=${session}" 2>/dev/null; then
    if ((worktrees == 0)); then ntm_swarm::_state set-status --file "${file}" --status spawn_failed; fi
    ntm_swarm::_err "session ${session} appeared before ntm spawn ran; refusing"
    return 3
  fi
  local spawn_out spawn_rc=0 spawn_text="" boot_unverified=0
  ntm_swarm::_mktemp spawn_out || return 1
  if ((worktrees == 1)); then
    workspace_recheck="$(ntm_swarm::_worktree_plan "${session}" "${entries_json}")" || return
    if [[ "${workspace_recheck}" != "${workspace}" ]]; then
      ntm_swarm::_err 'workspace inputs changed before native spawn; nothing spawned or journaled'
      return 9
    fi
  fi
  # Only now journal a native attempt: prelaunch refusals leave its label reusable.
  if ((worktrees == 1)); then
    run_id="$(ntm_swarm::_state init --file "${file}" --session "${session}" \
      --project-root "${NTM_SWARM_REPO_ROOT}" --project-key "${NTM_SWARM_PROJECT_NAME}" \
      --agents-spec "${canonical_spec}" --entries-json "${entries_json}" \
      --persona-generation "${persona_generation}" --persona-snapshot-root "${persona_snapshot_root}" \
      --lanes-file "${compiled_lanes_file}" --expected-panes "${expected}" \
      --owner-pid "$$" --workspace-plan "${workspace}")" || return
    if [[ -n "${persona_generation}" ]]; then
      local comp_wt_tmp
      ntm_swarm::_mktemp comp_wt_tmp || return 1
      printf '%s\n' "${compiled_json}" >"${comp_wt_tmp}"
      if ! ntm_swarm::_state publish-personas --compiled-file "${comp_wt_tmp}" \
        --run-id "${run_id}" --session "${session}" \
        --binding-dir "${NTM_SWARM_BINDING_DIR:-}" >/dev/null; then
        ntm_swarm::_state set-status --file "${file}" --status spawn_failed
        return 1
      fi
    fi
  fi
  printf 'ntm_swarm: spawning session=%s run=%s panes=%s mode=%s\n' "${session}" "${run_id}" "${expected}" \
    "${effective:-default}"
  if [[ -n "${eval_manifest}" ]]; then
    ntm_swarm::_eval_helper verify-spawn "${eval_manifest}" "${eval_sha256}" \
      "${eval_owner}" "${config}" >/dev/null || return
  fi
  ntm_swarm::_run_spawn_with_progress "${session}" "${spawn_out}" "${spawn_args[@]}" || spawn_rc=$?
  if ((worktrees == 1)); then
    ntm_swarm::_state workspace-observe --file "${file}" --phase provisioned || return
  fi
  spawn_text="$(cat -- "${spawn_out}")"
  if [[ -n "${spawn_text}" ]]; then
    printf '%s\n' "${spawn_text}"
  fi
  if [[ -n "${eval_manifest}" && "${spawn_text}" == *"Creating session '${session}'"*"[OK]"* ]]; then
    ntm_swarm::_eval_helper creation "${eval_manifest}" "${eval_sha256}" "${eval_owner}" \
      "${file}" "${spawn_out}" "${spawn_started}" >/dev/null || return
  elif [[ -n "${eval_manifest}" && "${spawn_rc}" == 0 ]]; then
    ntm_swarm::_state set-status --file "${file}" --status spawn_failed
    ntm_swarm::_err 'eval spawn returned without its creation receipt; nothing bound'
    return 3
  fi
  if ((spawn_rc != 0)); then
    # Bind after a failed spawn only with this attempt's creation receipt and
    # a tmux creation time at or after the spawn started; the record becomes
    # "partial" and cleanup can then prove ownership and remove it instead of
    # leaving an orphan. Without both, a same-name session that appeared
    # (for example one that made --safety fail) is never bound or cleaned up.
    local failed_bound=0 created=""
    if ! ntm_swarm::_tmux has-session -t "=${session}" 2>/dev/null; then
      if ((worktrees == 1)); then
        ntm_swarm::_state set-status --file "${file}" --status partial
      else
        ntm_swarm::_state set-status --file "${file}" --status spawn_failed
      fi
      ntm_swarm::_err "ntm spawn failed for ${session}"
      return 1
    fi
    created="$(ntm_swarm::_tmux display-message -p -t "=${session}:" '#{session_created}' 2>/dev/null)" \
      || created=""
    if [[ "${spawn_text}" != *"Creating session '${session}'"*"[OK]"* ||
      ! "${created}" =~ ^[0-9]+$ ]] || ((created < spawn_started)); then
      ntm_swarm::_state set-status --file "${file}" --status spawn_failed
      ntm_swarm::_err "ntm spawn failed and session ${session} was not created by it; nothing was bound"
      return 3
    fi
    # NTM may list the panes a moment after it returns, so wait for them as
    # the success path does: one early empty read is not proof of no panes.
    local batch_recorded=0
    failed_bound="$(ntm_swarm::_bind_until "${session}" "${config}" "${file}" "${expected}")" \
      || failed_bound=0
    batch_recorded="$(ntm_swarm::_record_failed_batch_panes "${session}" "${config}" "${file}")" \
      || batch_recorded=0
    if ((failed_bound >= expected)) && ntm_swarm::_boot_check_failed_only "${spawn_text}" \
      && ntm_swarm::_state verify-composition --file "${file}" >/dev/null 2>&1 \
      && ntm_swarm::_panes_run_agents "${file}" \
      && [[ -z "$(ntm_swarm::_trust_screen_panes "${session}" "${file}" "${config}")" ]]; then
      # NTM's --verify-boot can miss a custom agent's prompt (agyx). Every
      # pane is bound, matches the spec, runs its agent, and shows no
      # folder-trust screen (a pane at one is not ready), so continue as a
      # spawn whose boot NTM could not confirm; the warning says so.
      boot_unverified=1
    elif ((failed_bound > 0 || batch_recorded > 0)); then
      ntm_swarm::_state set-status --file "${file}" --status partial
      ntm_swarm::_err "ntm spawn failed for ${session} after creating it; $(ntm_swarm::_spawn_failure_guidance "${worktrees}" "${session}")"
      return 1
    else
      # No pane can be proven, so cleanup may proceed only after NTM proves
      # this exact session is empty; keep the record to block replacement.
      ntm_swarm::_state set-status --file "${file}" --status spawn_orphaned
      if ((worktrees == 1)); then
        ntm_swarm::_err "ntm spawn failed for ${session} with no recorded panes; $(ntm_swarm::_spawn_failure_guidance "${worktrees}" "${session}")"
      else
        ntm_swarm::_err "ntm spawn failed for ${session} with no recorded panes; cleanup will proceed only after an empty-session proof." \
          "Run: ntm-swarm.sh cleanup ${session}"
      fi
      return 1
    fi
  fi

  local timeout="${NTM_SWARM_BIND_TIMEOUT:-30}"
  local waited=0
  local bound=0
  if [[ ! "${timeout}" =~ ^[0-9]+$ ]]; then
    ntm_swarm::_err "NTM_SWARM_BIND_TIMEOUT must be a non-negative integer"
    timeout=30
  fi
  while :; do
    bound="$(ntm_swarm::_bind "${session}" "${config}" "${file}")" || bound=0
    if ((bound >= expected)); then
      break
    fi
    if ((waited >= timeout)); then
      ntm_swarm::_state set-status --file "${file}" --status partial
      ntm_swarm::_err "only ${bound}/${expected} panes bound after ${timeout}s; $(ntm_swarm::_spawn_failure_guidance "${worktrees}" "${session}")"
      return 1
    fi
    sleep 1
    waited=$((waited + 1))
  done
  if ! ntm_swarm::_state verify-composition --file "${file}"; then
    ntm_swarm::_state set-status --file "${file}" --status partial
    ntm_swarm::_err "spawned panes do not match the agents spec; $(ntm_swarm::_spawn_failure_guidance "${worktrees}" "${session}")"
    return 1
  fi
  if ((worktrees == 1)) && ! ntm_swarm::_state workspace-observe --file "${file}" --phase bound; then
    ntm_swarm::_state set-status --file "${file}" --status partial
    return 3
  fi
  ntm_swarm::_state set-status --file "${file}" --status running --only-from spawning || return
  if ((boot_unverified == 1)); then
    printf 'ntm_swarm: warning: ntm --verify-boot reported a failure, but every pane of %s is bound and runs its agent; read status and a fresh tail before sending\n' \
      "${session}" >&2
  fi
  if ! ntm_swarm::_write_modes "${file}" "${effective}" "${mode_source}" "${pane_env}" "${confirmed}" \
    "${inherited}"; then
    ntm_swarm::_err "could not record the per-pane modes of ${session}; status will not show them"
  fi
  # Keep what NTM leaves out of each saved launch, so recover can relaunch.
  if [[ -z "${eval_manifest}" ]]; then ntm_swarm::_capture_all_launch_env "${file}" "${seed_env_json}"; fi
  ntm_swarm::_size_window "${session}"
  if [[ -z "${eval_manifest}" ]]; then
    ntm_swarm::_warn_trust_screens "${session}" "${file}" "${config}"
  fi
  printf '%s\n' "${run_id}"
}

# ntm_swarm::_spec_keys SPEC — print the mode key (cc, cod, agy, agyx) of each
# agents-spec entry, once each.
ntm_swarm::_spec_keys() {
  local entry key seen=" "
  local -a entries=()
  IFS=, read -r -a entries <<<"${1:-}"
  for entry in ${entries[@]+"${entries[@]}"}; do
    key="$(ntm_swarm::_mode_key "${entry%%=*}")" || continue
    [[ "${seen}" == *" ${key} "* ]] && continue
    seen+="${key} "
    printf '%s\n' "${key}"
  done
}

# ntm_swarm::_mode_key NAME — the ntm-agent-mode key of an agent name or type.
ntm_swarm::_mode_key() {
  case "${1:-}" in
    cc | claude) printf 'cc\n' ;;
    cod | codex) printf 'cod\n' ;;
    agyx) printf 'agyx\n' ;;
    agy | antigravity | gemini) printf 'agy\n' ;;
    cop | copilot | copilot-cli) printf 'cop\n' ;;
    grok) printf 'grok\n' ;;
    kimi | km) printf 'kimi\n' ;;
    *) return 1 ;;
  esac
}

# ntm_swarm::_pane_mode SPEC KEY — the mode SPEC gives agent KEY: its own map
# entry, then agy for agyx, then all, then default (ntm-agent-mode.sh's order).
ntm_swarm::_pane_mode() {
  local spec="${1:-}" key="$2" entry entry_key exact="" family="" all=""
  local -a entries=()
  if [[ -z "${spec}" ]]; then
    printf 'default\n'
    return 0
  fi
  if [[ "${spec}" != *:* ]]; then
    printf '%s\n' "${spec}"
    return 0
  fi
  IFS=+ read -r -a entries <<<"${spec}"
  for entry in ${entries[@]+"${entries[@]}"}; do
    entry_key="${entry%%:*}"
    if [[ "${entry_key}" != all ]]; then
      entry_key="$(ntm_swarm::_mode_key "${entry_key}")" || continue
    fi
    if [[ "${entry_key}" == "${key}" ]]; then
      exact="${entry#*:}"
    elif [[ "${key}" == agyx && "${entry_key}" == agy ]]; then
      family="${entry#*:}"
    elif [[ "${entry_key}" == all ]]; then
      all="${entry#*:}"
    fi
  done
  printf '%s\n' "${exact:-${family:-${all:-default}}}"
}

# ntm_swarm::_server_mode — the NTM_AGENT_MODE the tmux server's global
# environment holds (new panes inherit it), or nothing.
ntm_swarm::_server_mode() {
  local line
  line="$(ntm_swarm::_tmux show-environment -g NTM_AGENT_MODE 2>/dev/null)" || return 0
  if [[ "${line}" == NTM_AGENT_MODE=* ]]; then
    printf '%s\n' "${line#NTM_AGENT_MODE=}"
  fi
  return 0
}

# ntm_swarm::_provider_name KEY — the provider of a mode key.
ntm_swarm::_provider_name() {
  case "$1" in
    cc) printf 'claude\n' ;;
    cod) printf 'codex\n' ;;
    agy | agyx) printf 'agy\n' ;;
    cop) printf 'copilot\n' ;;
    *) printf '%s\n' "$1" ;;
  esac
}

# ntm_swarm::_copilot_json_header FILE — print leading `//` comment lines in FILE.
ntm_swarm::_copilot_json_header() {
  awk '/^[[:space:]]*\/\// { print; next } { exit }' "$1"
}

# ntm_swarm::_copilot_json_body FILE — print FILE after leading `//` comment lines.
ntm_swarm::_copilot_json_body() {
  awk 'body { print; next } /^[[:space:]]*\/\// { next } { body = 1; print }' "$1"
}

# ntm_swarm::_trust_provider NAME — the trust provider (claude, codex, agy, copilot)
# of a provider or agent-spec name; fails for any other name.
ntm_swarm::_trust_provider() {
  case "${1:-}" in
    claude | cc) printf 'claude\n' ;;
    codex | cod) printf 'codex\n' ;;
    agy | agyx | antigravity) printf 'agy\n' ;;
    copilot | cop | copilot-cli) printf 'copilot\n' ;;
    *) return 1 ;;
  esac
}

# ntm_swarm::_trust_store PROVIDER — the file in which PROVIDER records folder
# trust: Claude ~/.claude.json, Codex config.toml, Agy
# antigravity-cli/settings.json, Copilot ~/.copilot/config.json.
ntm_swarm::_trust_store() {
  case "${1:-}" in
    claude) printf '%s\n' "${CLAUDE_CONFIG_DIR:-${HOME}}/.claude.json" ;;
    codex) printf '%s\n' "${CODEX_HOME:-${HOME}/.codex}/config.toml" ;;
    agy) printf '%s\n' "${NTM_SWARM_AGY_SETTINGS:-${HOME}/.gemini/antigravity-cli/settings.json}" ;;
    copilot) printf '%s\n' "${COPILOT_HOME:-${HOME}/.copilot}/config.json" ;;
    *) return 1 ;;
  esac
}

# ntm_swarm::_main_root — the main checkout of this repository (the folder
# that holds its common .git directory); NTM_SWARM_REPO_ROOT when there is none.
ntm_swarm::_main_root() {
  local common
  common="$(
    unset GIT_DIR GIT_WORK_TREE
    git -C "${NTM_SWARM_REPO_ROOT}" rev-parse --path-format=absolute --git-common-dir 2>/dev/null
  )" || common=""
  if [[ "${common}" == */.git && -d "${common%/.git}" ]]; then
    (cd -P -- "${common%/.git}" && pwd -P)
  else
    printf '%s\n' "${NTM_SWARM_REPO_ROOT}"
  fi
}

# ntm_swarm::_trust_root PROVIDER — the folder PROVIDER checks for trust.
# Claude and Codex check the main checkout, so a linked worktree inherits its
# trust; Agy and Copilot check the exact workspace folder.
ntm_swarm::_trust_root() {
  case "${1:-}" in
    claude | codex) ntm_swarm::_main_root ;;
    *) printf '%s\n' "${NTM_SWARM_WORKSPACE_ROOT}" ;;
  esac
}

# ntm_swarm::_local_trust PROVIDER — the folder trust the caller's own store
# records for this project: trusted, untrusted, or unknown (read-only).
ntm_swarm::_local_trust() {
  local store root state=""
  if store="$(ntm_swarm::_trust_store "${1:-}")" && [[ -f "${store}" ]]; then
    root="$(ntm_swarm::_trust_root "$1")"
    case "$1" in
      claude)
        state="$(jq -r --arg root "${root}" \
          '.projects[$root].hasTrustDialogAccepted // empty
           | if . == true then "trusted" elif . == false then "untrusted" else empty end' "${store}" 2>/dev/null)"
        ;;
      codex)
        state="$(awk -v header="[projects.\"${root}\"]" '
          /^[[:space:]]*\[/ { inside = ($0 == header); next }
          inside && /^[[:space:]]*trust_level[[:space:]]*=/ {
            value = $0; sub(/^[^=]*=[[:space:]]*"/, "", value); sub(/".*$/, "", value); print value; exit }' \
          "${store}" 2>/dev/null)"
        ;;
      agy)
        # Agy lists trusted folders; a folder it does not list stops at its
        # trust screen, which NTM does not classify.
        state="$(jq -r --arg root "${root}" \
          '.trustedWorkspaces // [] | if type == "array" and index($root) != null then "trusted" else empty end' \
          "${store}" 2>/dev/null)"
        ;;
      copilot)
        # Copilot stores trustedFolders in ~/.copilot/config.json with leading // comments.
        state="$(ntm_swarm::_copilot_json_body "${store}" 2>/dev/null | jq -r --arg root "${root}" \
          '.trustedFolders // [] | if type == "array" and index($root) != null then "trusted" else empty end' \
          2>/dev/null)"
        ;;
    esac
  fi
  case "${state}" in
    trusted | untrusted) printf '%s\n' "${state}" ;;
    *) printf 'unknown\n' ;;
  esac
}

# ntm_swarm::_warn_untrusted KEY... — warn (stderr) for each lane CLI whose
# store does not record this project as trusted. Never fails.
ntm_swarm::_warn_untrusted() {
  local key provider seen=" "
  for key in "$@"; do
    provider="$(ntm_swarm::_trust_provider "${key}")" || continue
    [[ "${seen}" == *" ${provider} "* ]] && continue
    seen+="${provider} "
    if [[ "$(ntm_swarm::_local_trust "${provider}")" != trusted ]]; then
      printf 'ntm_swarm: warning: %s does not record %s as trusted; its pane may stop at a folder-trust screen. Run: ntm-swarm.sh trust %s --dry-run\n' \
        "${provider}" "$(ntm_swarm::_trust_root "${provider}")" "${provider}" >&2
    fi
  done
  return 0
}

# ntm_swarm::_spawn_preview SESSION SPEC EFFECTIVE MODE_SOURCE PANE_ENV INHERITED
# YOLO_KEYS KEY... — the spawn plan the confirmation binds: agents, resolved
# per-key modes, pane env, the server's inherited mode (by digest), and for each
# yolo provider the trust and hook preflight (the backend trust of an NTM pane is
# unknown; local_trust is the caller's store; hooks are the project hook digests).
ntm_swarm::_spawn_preview() {
  local session="$1" spec="$2" effective="$3" source="$4" pane_env="$5" inherited="$6" yolo_keys="$7"
  local key panes='[]' trust='[]' hooks provider server='null' seen=" " lane_trust='[]' lane_seen=" "
  shift 7
  for key in "$@"; do
    panes="$(printf '%s\n' "${panes}" | jq -c --arg k "${key}" --arg m "$(ntm_swarm::_pane_mode "${effective}" "${key}")" \
      '. + [{key: $k, mode: $m}]')" || return 1
    # Folder trust of every lane CLI: an untrusted folder stops the pane at a
    # trust screen (Agy's is one NTM does not classify).
    provider="$(ntm_swarm::_trust_provider "${key}")" || continue
    [[ "${lane_seen}" == *" ${provider} "* ]] && continue
    lane_seen+="${provider} "
    lane_trust="$(printf '%s\n' "${lane_trust}" | jq -c --arg p "${provider}" \
      --arg root "$(ntm_swarm::_trust_root "${provider}")" --arg local "$(ntm_swarm::_local_trust "${provider}")" \
      '. + [{provider: $p, root: $root, local_trust: $local}]')" || return 1
  done
  if [[ -n "${yolo_keys}" ]]; then
    if ! hooks="$(ntm_swarm::_hook_sources 2>/dev/null)"; then
      ntm_swarm::_err "a project hook source is a symbolic link; a yolo plan cannot bind it, nothing was spawned"
      return 4
    fi
    for key in ${yolo_keys}; do
      provider="$(ntm_swarm::_provider_name "${key}")"
      [[ "${seen}" == *" ${provider} "* ]] && continue
      seen+="${provider} "
      trust="$(printf '%s\n' "${trust}" | jq -c --arg p "${provider}" --arg local "$(ntm_swarm::_local_trust "${provider}")" \
        --argjson hooks "${hooks}" '. + [{provider: $p, trust: "unknown", trust_reason: "provider_environment_unverified",
          local_trust: $local, hooks: $hooks}]')" || return 1
    done
  fi
  if [[ -n "${inherited}" ]]; then
    server="$(jq -nc --arg d "$(printf '%s' "${inherited}" | ntm_swarm::_sha256)" '{present: true, sha256: $d}')"
  fi
  jq -nc --arg session "${session}" --arg agents "${spec}" --arg mode "${effective}" --arg source "${source}" \
    --argjson pane_env "$( ((pane_env == 1)) && printf true || printf false)" --argjson panes "${panes}" \
    --argjson server "${server}" --argjson trust "${trust}" --argjson lane_trust "${lane_trust}" \
    '{session: $session, agents: $agents, mode: (if $mode == "" then null else $mode end),
      mode_source: (if $source == "" then null else $source end), pane_env: $pane_env,
      server_mode: ($server // {present: false, sha256: null}), panes: $panes, yolo_trust: $trust,
      lane_trust: $lane_trust}'
}

# ntm_swarm::_write_modes FILE EFFECTIVE SOURCE PANE_ENV CONFIRMED INHERITED —
# record each bound pane's mode in modes.json next to the ownership record.
ntm_swarm::_write_modes() {
  local file="$1" effective="$2" source="$3" pane_env="$4" confirmed="$5" inherited="$6"
  local dir="${file%/*}" record panes='{}' line slot pane type key
  record="$(cat -- "${file}")" || return 1
  while IFS=$'\t' read -r slot pane type; do
    [[ -n "${slot}" ]] || continue
    key="$(ntm_swarm::_mode_key "${type}")" || key=""
    panes="$(printf '%s\n' "${panes}" | jq -c --arg p "${pane}" --arg s "${slot}" --arg k "${key}" \
      --arg m "$(if [[ -n "${key}" ]]; then ntm_swarm::_pane_mode "${effective}" "${key}"; else printf 'default'; fi)" \
      '.[$p] = {slot: $s, key: (if $k == "" then null else $k end), mode_effective: $m}')" || return 1
  done <<<"$(printf '%s\n' "${record}" | jq -r '(.agents // {}) | to_entries[] | select(.value.pane_id != null)
    | [.key, .value.pane_id, (.value.type // .value.cli // "")] | @tsv')"
  line="$(jq -n --arg mode "${effective}" --arg source "${source}" \
    --argjson pane_env "$( ((pane_env == 1)) && printf true || printf false)" \
    --argjson confirmed "$( ((confirmed == 1)) && printf true || printf false)" \
    --argjson inherited "$([[ -n "${inherited}" ]] && printf true || printf false)" --argjson panes "${panes}" \
    '{schema: "ntm-swarm-modes/v1", mode: (if $mode == "" then null else $mode end),
      mode_source: (if $source == "" then (if $inherited then "server_override" else null end) else $source end),
      pane_env: $pane_env, yolo_confirmed: $confirmed, panes: $panes}')" || return 1
  (umask 077 && printf '%s\n' "${line}" >"${dir}/modes.json.tmp" && mv -f -- "${dir}/modes.json.tmp" "${dir}/modes.json")
}

# ntm_swarm::_size_window — a detached session starts at 80x24, which is too
# small for full-screen agent CLIs in tiled panes. Best effort: a failure only
# warns, because the session is already running and recorded.
ntm_swarm::_size_window() {
  local session="$1"
  local width="${NTM_SWARM_WINDOW_WIDTH:-300}"
  local height="${NTM_SWARM_WINDOW_HEIGHT:-90}"
  if [[ ! "${width}" =~ ^[1-9][0-9]*$ || ! "${height}" =~ ^[1-9][0-9]*$ ]]; then
    ntm_swarm::_err "NTM_SWARM_WINDOW_WIDTH and NTM_SWARM_WINDOW_HEIGHT must be positive integers; window not resized"
    return 0
  fi
  # resize-window and select-layout take a window target; "=NAME:" is the exact
  # session's current window ("=NAME" alone is rejected as a window target).
  if ! ntm_swarm::_tmux resize-window -t "=${session}:" -x "${width}" -y "${height}" 2>/dev/null \
    || ! ntm_swarm::_tmux select-layout -t "=${session}:" tiled >/dev/null 2>&1; then
    ntm_swarm::_err "could not resize the window of ${session}; agent panes may be too small to read"
  fi
  return 0
}

# ntm_swarm::_codex_models_cache_path — path to Codex's local model catalog.
ntm_swarm::_codex_models_cache_path() {
  printf '%s\n' "${CODEX_HOME:-${HOME}/.codex}/models_cache.json"
}

# ntm_swarm::_codex_default_model — resolve the implicit Codex model when a cod
# lane omits :MODEL: [models].default_codex from NTM_SWARM_DEFAULT_CONFIG first,
# then top-level model = "..." from $CODEX_HOME/config.toml.
ntm_swarm::_codex_default_model() {
  local val="" codex_cfg=""
  if [[ -f "${NTM_SWARM_DEFAULT_CONFIG}" && -r "${NTM_SWARM_DEFAULT_CONFIG}" ]]; then
    val="$(awk -v sq="'" '
      /^[[:space:]]*\[/ {
        hdr = $0
        sub(/^[[:space:]]*/, "", hdr)
        sub(/[[:space:]]*(#.*)?$/, "", hdr)
        inside = (hdr == "[models]")
        next
      }
      inside && /^[[:space:]]*default_codex[[:space:]]*=/ {
        v = $0
        sub(/^[^=]*=[[:space:]]*/, "", v)
        q = substr(v, 1, 1)
        if (q == "\"" || q == sq) {
          rest = substr(v, 2)
          idx = index(rest, q)
          if (idx > 0) print substr(rest, 1, idx - 1)
        }
        exit
      }
    ' "${NTM_SWARM_DEFAULT_CONFIG}" 2>/dev/null)" || val=""
  fi
  if [[ -z "${val}" ]]; then
    codex_cfg="$(ntm_swarm::_trust_store codex)" || codex_cfg=""
    if [[ -n "${codex_cfg}" && -f "${codex_cfg}" && -r "${codex_cfg}" ]]; then
      val="$(awk -v sq="'" '
        /^[[:space:]]*\[/ { exit }
        /^[[:space:]]*model[[:space:]]*=/ {
          v = $0
          sub(/^[^=]*=[[:space:]]*/, "", v)
          q = substr(v, 1, 1)
          if (q == "\"" || q == sq) {
            rest = substr(v, 2)
            idx = index(rest, q)
            if (idx > 0) print substr(rest, 1, idx - 1)
          }
          exit
        }
      ' "${codex_cfg}" 2>/dev/null)" || val=""
    fi
  fi
  printf '%s\n' "${val}"
}

# ntm_swarm::_codex_alias_target MODEL — resolve MODEL via [models.codex] in
# NTM_SWARM_DEFAULT_CONFIG (supports bare and quoted keys). Returns 1 if none.
ntm_swarm::_codex_alias_target() {
  local target="${1:-}" resolved=""
  [[ -n "${target}" && -f "${NTM_SWARM_DEFAULT_CONFIG}" && -r "${NTM_SWARM_DEFAULT_CONFIG}" ]] || return 1
  resolved="$(NTM_CODEX_ALIAS_KEY="${target}" awk -v sq="'" '
    BEGIN { target = ENVIRON["NTM_CODEX_ALIAS_KEY"] }
    /^[[:space:]]*\[/ {
      hdr = $0
      sub(/^[[:space:]]*/, "", hdr)
      sub(/[[:space:]]*(#.*)?$/, "", hdr)
      inside = (hdr == "[models.codex]")
      next
    }
    inside {
      line = $0
      sub(/^[[:space:]]*/, "", line)
      if (line == "" || substr(line, 1, 1) == "#") next
      eq = index(line, "=")
      if (eq == 0) next
      k = substr(line, 1, eq - 1)
      sub(/[[:space:]]*$/, "", k)
      if (length(k) >= 2) {
        kq = substr(k, 1, 1)
        if ((kq == "\"" || kq == sq) && substr(k, length(k), 1) == kq) {
          k = substr(k, 2, length(k) - 2)
        }
      }
      if (k != target) next
      v = substr(line, eq + 1)
      sub(/^[[:space:]]*/, "", v)
      q = substr(v, 1, 1)
      if (q == "\"" || q == sq) {
        rest = substr(v, 2)
        idx = index(rest, q)
        if (idx > 0) print substr(rest, 1, idx - 1)
      }
      exit
    }
  ' "${NTM_SWARM_DEFAULT_CONFIG}" 2>/dev/null)" || resolved=""
  [[ -n "${resolved}" ]] || return 1
  printf '%s\n' "${resolved}"
}

# ntm_swarm::_codex_cache_summary CACHE — validate CACHE and print
# "<fetched_at>\t<available_csv>". Returns 4 when malformed or empty.
ntm_swarm::_codex_cache_summary() {
  local cache="$1" summary=""
  if [[ ! -f "${cache}" || ! -r "${cache}" ]]; then
    return 4
  fi
  summary="$(jq -er '
    select(type == "object" and (.models | type == "array"))
    | ([.models[]? | select(type == "object" and (.slug | type == "string") and (.slug != ""))]) as $valid
    | select(($valid | length) > 0)
    | ([$valid[] | select((.visibility // "list") == "list") | .slug]) as $vis
    | (if ($vis | length) > 0 then $vis else [$valid[].slug] end) as $avail
    | ((.fetched_at // "unknown") | tostring) + "\t" + ($avail | join(", "))
  ' "${cache}" 2>/dev/null)" || return 4
  printf '%s\n' "${summary}"
}

# ntm_swarm::_codex_model_lookup CACHE SLUG — inspect SLUG in CACHE and print
# "MISSING", "OK_ANY" (supported_reasoning_levels absent/null), or
# "OK_LIST:<efforts_csv>" (explicit array, possibly empty).
ntm_swarm::_codex_model_lookup() {
  local cache="$1" slug="$2"
  jq -r --arg slug "${slug}" '
    ([.models[]? | select(type == "object" and .slug == $slug)] | first) as $m
    | if $m == null then
        "MISSING"
      elif ($m.supported_reasoning_levels | type) == "array" then
        "OK_LIST:" + ([$m.supported_reasoning_levels[]? | select(type == "object") | .effort | strings | select(. != "")] | join(","))
      else
        "OK_ANY"
      end
  ' "${cache}" 2>/dev/null
}

# ntm_swarm::_check_codex_models ENTRIES_JSON — fail fast (return 4) before
# preview/spawn when a requested or default Codex model (or its @effort) is
# absent from $CODEX_HOME/models_cache.json. Graceful no-op when no cache file
# exists or NTM_SWARM_CODEX_MODEL_CHECK=0.
ntm_swarm::_check_codex_models() {
  local entries_json="$1" check_enabled="${NTM_SWARM_CODEX_MODEL_CHECK:-1}"
  local cod_rows="" cache="" summary="" fetched_at="" available=""
  local row="" spec_model="" raw_model="" effort="" slug="" origin_note=""
  local alias_target="" model_check="" supported_efforts=""
  case "${check_enabled}" in
    0) return 0 ;;
    1) ;;
    *)
      ntm_swarm::_err "NTM_SWARM_CODEX_MODEL_CHECK must be 0 or 1"
      return 64
      ;;
  esac
  cod_rows="$(printf '%s\n' "${entries_json}" | jq -r '.[] | select(.key == "cod") | "cod\t" + (.model // "")')" || return 1
  [[ -n "${cod_rows}" ]] || return 0
  cache="$(ntm_swarm::_codex_models_cache_path)"
  if [[ ! -e "${cache}" && ! -L "${cache}" ]]; then
    return 0
  fi
  if ! summary="$(ntm_swarm::_codex_cache_summary "${cache}")"; then
    ntm_swarm::_err "Codex model cache ${cache} is unreadable, malformed, or empty; run 'codex logout && codex login' or set NTM_SWARM_CODEX_MODEL_CHECK=0"
    return 4
  fi
  fetched_at="${summary%%$'\t'*}"
  available="${summary#*$'\t'}"
  while IFS= read -r row; do
    [[ -n "${row}" ]] || continue
    spec_model="${row#*$'\t'}"
    raw_model="${spec_model%%@*}"
    if [[ "${spec_model}" == *@* ]]; then
      effort="${spec_model#*@}"
    else
      effort=""
    fi
    origin_note=""
    if [[ -z "${raw_model}" ]]; then
      raw_model="$(ntm_swarm::_codex_default_model)"
      [[ -n "${raw_model}" ]] || continue
      if [[ "${raw_model}" == *@* ]]; then
        if [[ -z "${effort}" ]]; then
          effort="${raw_model#*@}"
        fi
        raw_model="${raw_model%%@*}"
      fi
      if alias_target="$(ntm_swarm::_codex_alias_target "${raw_model}")"; then
        slug="${alias_target}"
        origin_note=" (default via alias '${raw_model}')"
      else
        slug="${raw_model}"
        origin_note=" (default)"
      fi
    elif alias_target="$(ntm_swarm::_codex_alias_target "${raw_model}")"; then
      slug="${alias_target}"
      origin_note=" (from alias '${raw_model}')"
    else
      slug="${raw_model}"
    fi
    if ! model_check="$(ntm_swarm::_codex_model_lookup "${cache}" "${slug}")"; then
      ntm_swarm::_err "failed to query Codex model cache ${cache}"
      return 4
    fi
    if [[ "${model_check}" == "MISSING" ]]; then
      ntm_swarm::_err "Codex model '${slug}'${origin_note} is not in ${cache} (fetched_at=${fetched_at}); available models: ${available}. Check your ChatGPT plan/workspace and run 'codex logout && codex login', pick an available model, or set NTM_SWARM_CODEX_MODEL_CHECK=0 for API-key sessions"
      return 4
    fi
    if [[ -n "${effort}" && "${model_check}" == OK_LIST:* ]]; then
      supported_efforts="${model_check#OK_LIST:}"
      if [[ -z "${supported_efforts}" || ",${supported_efforts}," != *",${effort},"* ]]; then
        ntm_swarm::_err "Codex model '${slug}'${origin_note} does not support reasoning effort '${effort}' in ${cache} (supported: ${supported_efforts:-none}); choose a supported effort or set NTM_SWARM_CODEX_MODEL_CHECK=0"
        return 4
      fi
    fi
  done <<<"${cod_rows}"
  return 0
}

# ntm_swarm::_doctor_codex_models — warn when models_cache.json is unusable or
# omits the configured default Codex model. Never fails doctor.
ntm_swarm::_doctor_codex_models() {
  local cache="" summary="" fetched_at="" available="" default_raw=""
  local raw_model="" effort="" slug="" alias_target="" model_check="" supported_efforts=""
  [[ "${NTM_SWARM_CODEX_MODEL_CHECK:-1}" == "0" ]] && return 0
  cache="$(ntm_swarm::_codex_models_cache_path)"
  if [[ ! -e "${cache}" && ! -L "${cache}" ]]; then
    return 0
  fi
  if ! summary="$(ntm_swarm::_codex_cache_summary "${cache}")"; then
    ntm_swarm::_doctor_finding warn codex \
      "model cache ${cache} is unreadable, malformed, or empty" \
      approval "run 'codex logout && codex login'"
    return 0
  fi
  fetched_at="${summary%%$'\t'*}"
  available="${summary#*$'\t'}"
  default_raw="$(ntm_swarm::_codex_default_model)"
  [[ -n "${default_raw}" ]] || return 0
  raw_model="${default_raw%%@*}"
  if [[ "${default_raw}" == *@* ]]; then
    effort="${default_raw#*@}"
  else
    effort=""
  fi
  if alias_target="$(ntm_swarm::_codex_alias_target "${raw_model}")"; then
    slug="${alias_target}"
  else
    slug="${raw_model}"
  fi
  model_check="$(ntm_swarm::_codex_model_lookup "${cache}" "${slug}")" || return 0
  if [[ "${model_check}" == "MISSING" ]]; then
    ntm_swarm::_doctor_finding warn codex \
      "configured default model '${slug}' is not in ${cache} (fetched_at=${fetched_at}; available: ${available})" \
      approval "verify ChatGPT plan/workspace and run 'codex logout && codex login', or pick an available model"
  elif [[ -n "${effort}" && "${model_check}" == OK_LIST:* ]]; then
    supported_efforts="${model_check#OK_LIST:}"
    if [[ -z "${supported_efforts}" || ",${supported_efforts}," != *",${effort},"* ]]; then
      ntm_swarm::_doctor_finding warn codex \
        "configured default model '${slug}' does not support reasoning effort '${effort}' in ${cache} (supported: ${supported_efforts:-none})" \
        approval "choose a supported reasoning effort"
    fi
  fi
  return 0
}

# ntm_swarm::_check_spawn_flags — confirm NTM knows each requested agent flag.
# agyx and other plugin agents exist only when their agent definition loads.
ntm_swarm::_check_spawn_flags() {
  local config="$1"
  local help_text flag name
  shift
  help_text="$(ntm_swarm::_ntm --config "${config}" spawn --help)" || {
    ntm_swarm::_err "cannot read ntm spawn --help to verify agent flags"
    return 1
  }
  if [[ "${help_text}" != *"--verify-boot"* ]]; then
    ntm_swarm::_err "ntm spawn does not support --verify-boot; boot verification is required"
    return 1
  fi
  for flag in "$@"; do
    name="${flag%%=*}"
    if [[ "${help_text}" != *"${name} "* ]]; then
      ntm_swarm::_err "ntm spawn does not support ${name}; check the NTM agent definitions"
      return 1
    fi
  done
}

# Only the audited native implementation proves the prelaunch provisioning
# barrier. Bind its version plus executable/config/profile bytes to confirmation.
ntm_swarm::_worktree_plan() {
  local workspace profile
  profile="$(ntm_swarm::_worktree_profile)" || return
  workspace="$(ntm_workspace::plan "${NTM_SWARM_REPO_ROOT}" "$1" "$2")" || return
  printf '%s\n' "${workspace}" | jq -c --argjson profile "${profile}" '. + $profile'
}

# Wording only: mode selects advice, never proves lifecycle readiness.
ntm_swarm::_lifecycle_hint() {
  if [[ "$1" == native ]]; then
    printf '%s' 'state retained; native recovery, cleanup and lease release unavailable pending independent writer/child reconciliation; see references/native-worktrees.md'
  else
    printf '%s' "$2"
  fi
}

ntm_swarm::_spawn_failure_guidance() {
  local mode=shared
  [[ "$1" != 1 ]] || mode=native
  ntm_swarm::_lifecycle_hint "${mode}" "run: ntm-swarm.sh cleanup $2"
}

ntm_swarm::_worktree_profile() {
  local version native config='missing' profile generated agents='[]' path digest name tree
  version="$(ntm_swarm::_ntm version)" || return 3
  [[ "${version}" == *53a1a8bbd712520fd29507b6ef24428aec885a51* ]] \
    || {
      ntm_swarm::_err 'native worktree startup barrier is unverified for this NTM build'
      return 3
    }
  native="$(command -v ntm)" || return 3
  [[ -f "${native}" ]] || return 3
  native="$(ntm_workspace::sha256 <"${native}")" || return 1
  if [[ -f "${NTM_SWARM_DEFAULT_CONFIG}" && ! -L "${NTM_SWARM_DEFAULT_CONFIG}" ]]; then
    config="$(ntm_workspace::sha256 <"${NTM_SWARM_DEFAULT_CONFIG}")" || return 1
  elif [[ -L "${NTM_SWARM_DEFAULT_CONFIG}" ]]; then
    ntm_swarm::_err 'worktree launch config is a symlink'
    return 3
  fi
  tree="${NTM_SWARM_DEFAULT_CONFIG%/*}/agents"
  if [[ -e "${tree}" || -L "${tree}" ]]; then
    [[ -d "${tree}" && ! -L "${tree}" ]] || return 3
    [[ -z "$(find "${tree}" ! -type d ! -type f -print)" ]] || {
      ntm_swarm::_err 'worktree agent definitions contain symlinks or special files'
      return 3
    }
  fi
  generated="$(ntm_swarm::ensure_config)" || return
  [[ -f "${generated}" && ! -L "${generated}" ]] || return 3
  digest="$(ntm_workspace::sha256 <"${generated}")" || return
  tree="${generated%/*}/agents"
  if [[ -e "${tree}" || -L "${tree}" ]]; then
    [[ -d "${tree}" && ! -L "${tree}" ]] || return 3
    [[ -z "$(find "${tree}" ! -type d ! -type f -print)" ]] || return 3
    while IFS= read -r -d '' path; do
      name="${path#"${tree}/"}"
      agents="$(jq -cn --argjson agents "${agents}" --arg name "${name}" \
        --arg sha "$(ntm_workspace::sha256 <"${path}")" '$agents + [{name:$name,sha256:$sha}]')" || return
    done < <(find "${tree}" -type f -print0)
  fi
  profile="$(cat "${NTM_SWARM_AGENT_MODE}" "${NTM_SWARM_LIB_DIR}/ntm_swarm.sh" \
    "${NTM_SWARM_LIB_DIR}/ntm_swarm_worktrees.sh" "${NTM_SWARM_LIB_DIR}/ntm_swarm_state.sh" \
    "${NTM_SWARM_LIB_DIR}/ntm_swarm_state_config.sh" "${NTM_SWARM_LIB_DIR}/ntm_swarm_state_record.sh" \
    "${NTM_SWARM_LIB_DIR}/ntm_swarm_state_mail.sh" | ntm_workspace::sha256)" || return 1
  jq -nc --arg native "${native}" --arg config "${config}" --arg profile "${profile}" \
    --arg generated "${digest}" --argjson agents "${agents}" \
    --arg recovery "${NTM_SWARM_SPAWN_RECOVERY:-0}" --arg delay "${NTM_SWARM_PANE_INIT_DELAY_MS:-15000}" \
    '{native_sha256:$native,config_sha256:$config,launch_profile_sha256:$profile,
      generated_config_sha256:$generated,agent_definitions:($agents | sort_by(.name)),
      spawn_recovery:$recovery,pane_init_delay_ms:$delay,native_commit:"53a1a8bbd712520fd29507b6ef24428aec885a51"}'
}

# ntm_swarm::get_pane_id — print the canonical pane id for an agent identifier.
ntm_swarm::get_pane_id() {
  local file
  file="$(ntm_swarm::ownership_file "${2:-}")" || return
  ntm_swarm::_state resolve --file "${file}" --table "$(agent_identity::table)" \
    --identifier "${1:-}" --field pane_id
}

# ntm_swarm::get_mail_name — print the registered mail name or fail (no fallback).
ntm_swarm::get_mail_name() {
  local file
  file="$(ntm_swarm::ownership_file "${2:-}")" || return
  ntm_swarm::_state resolve --file "${file}" --table "$(agent_identity::table)" \
    --identifier "${1:-}" --field mail_name
}

# ntm_swarm::send SESSION PANE PROMPT_FILE [NONCE] — send a prompt file to one
# pane with a nonce prefix. NONCE (32 lowercase hex) is the lane's round
# nonce, so the prefix, lanes.txt, and the DONE packet share one value; a
# correction prompt passes the same NONCE again. Without it a fresh one is made.
ntm_swarm::send() {
  local session pane prompt_file file config nonce robot_status started_at pane_index
  session="$(ntm_swarm::canonical_session "${1:-}")" || return
  pane="${2:-}"
  prompt_file="${3:-}"
  nonce="${4:-}"
  # RAW=1 (the context verb): send the file as the whole input, with no nonce
  # prefix and no nonce record, so a slash command reaches the CLI.
  local raw="${5:-0}"
  # DRY_RUN=1: run every read-only check, print the plan, send nothing.
  local dry_run="${6:-0}"
  local -a prefix_args=()
  if [[ -n "${nonce}" && ! "${nonce}" =~ ^[0-9a-f]{32}$ ]]; then
    ntm_swarm::_err "--nonce must be 32 lowercase hex characters"
    return 64
  fi
  if [[ ! "${pane}" =~ ^%[0-9]+$ ]]; then
    ntm_swarm::_err "send requires a canonical recorded pane id (%N)"
    return 64
  fi
  if [[ ! -f "${prompt_file}" || ! -r "${prompt_file}" ]]; then
    ntm_swarm::_err "prompt file does not exist or is not readable: ${prompt_file}"
    return 1
  fi
  file="$(ntm_swarm::ownership_file "${session}")" || return
  config="$(ntm_swarm::ensure_config)" || return 1
  ntm_swarm::_verify_live_session "${session}" "${pane}" "${file}" "${config}" >/dev/null || return
  started_at="$(ntm_swarm::_state resolve --file "${file}" --table "$(agent_identity::table)" \
    --identifier "${pane}" --field pane_started_at)" || return
  pane_index="$(ntm_swarm::_state resolve --file "${file}" --table "$(agent_identity::table)" \
    --identifier "${pane}" --field pane_index)" || return
  # A folder-trust screen or an approval dialog NTM did not classify can look
  # idle (NTM may even call it safe to dispatch); the Enter that ends a prompt
  # would answer it, so check both first. A pane that cannot be read is left to
  # the idle check below.
  local screen
  if screen="$(ntm_swarm::_detect_screen_text "${session}" "${pane}" "${pane_index}" "${config}")"; then
    if ntm_swarm::_trust_screen_active "${screen}"; then
      ntm_swarm::_err "pane ${pane} shows a folder-trust screen; Enter would answer it, so the prompt was not sent. Run: ntm-swarm.sh trust --dry-run, or accept it in the pane"
      return 4
    fi
    if ntm_swarm::_survey_screen_active "${screen}"; then
      ntm_swarm::_err "pane ${pane} shows the Agy feedback survey, so the prompt was not sent. Dismiss it: ntm-swarm.sh answer ${session} ${pane} --choice dismiss --dry-run, then --confirm PLAN; or set showFeedbackSurvey to false in ${NTM_SWARM_AGY_SETTINGS}"
      return 4
    fi
    if ntm_swarm::_modal_screen_active "${screen}"; then
      ntm_swarm::_err "pane ${pane} shows an approval dialog; Enter would answer it, so the prompt was not sent. The user answers it in the pane"
      return 4
    fi
  else
    printf 'ntm_swarm: warning: pane %s could not be read, so only the NTM dialog check guards this send\n' "${pane}" >&2
  fi
  # A dialog NTM itself classifies blocks a send even when NTM calls the pane
  # idle. A failed classification is left to the idle check.
  local dialog_class=""
  if dialog_class="$(ntm_swarm::_classify_dialog "${session}" "${pane}" "${pane_index}" "${config}" 2>/dev/null \
    | jq -r '.classification // empty' 2>/dev/null)" && [[ -n "${dialog_class}" ]]; then
    ntm_swarm::_err "pane ${pane} shows a ${dialog_class} dialog, so the prompt was not sent. Answer it with ntm-swarm.sh answer (folder trust) or in the pane"
    return 4
  fi
  # ntm 1.33: --robot-status takes no session and does not accept --panes; the
  # per-pane idle check is --robot-is-working (answer keyed by pane index).
  if ! robot_status="$(ntm_swarm::_ntm --config "${config}" \
    --robot-is-working="${session}" --panes="${pane}")"; then
    ntm_swarm::_err "pane ${pane} is not idle; prompt was not sent"
    return 1
  fi
  local idle_err="" idle_rc=0
  idle_err="$(printf '%s\n' "${robot_status}" | ntm_swarm::_state robot-idle --pane "${pane}" \
    --pane-index "${pane_index}" --started-at "${started_at}" 2>&1 >/dev/null)" || idle_rc=$?
  if ((idle_rc != 0)); then
    # Only NTM's "busy" verdict may be overruled, after every identity and
    # generation check passed; NTM 1.36-1.38 call idle Agy, Kimi, and Codex
    # prompts working. A settled screen at the input prompt is the proof.
    if [[ "${idle_err}" == *"is not safe to dispatch"* ]] \
      && ntm_swarm::_screen_settled_idle "${session}" "${pane}" "${pane_index}" "${config}"; then
      printf 'ntm_swarm: warning: ntm reports pane %s as working, but its screen is unchanged at the input prompt with no dialog or working cue; %s\n' \
        "${pane}" "$( ((dry_run == 1)) && printf 'a send would proceed' || printf sending)" >&2
    else
      [[ -z "${idle_err}" ]] || printf '%s\n' "${idle_err}" >&2
      ntm_swarm::_err "pane ${pane} is not idle; prompt was not sent"
      return 1
    fi
  fi
  if ((dry_run == 1)); then
    # Every read-only check above passed; show what a send would do and stop.
    jq -nc --arg session "${session}" --arg pane "${pane}" --arg file "${prompt_file}" \
      --arg nonce "${nonce}" --argjson bytes "$(LC_ALL=C wc -c <"${prompt_file}" | tr -d '[:space:]')" \
      '{dry_run: true, session: $session, pane: $pane, prompt_file: $file, prompt_bytes: $bytes,
        nonce: (if $nonce == "" then "(a new nonce)" else $nonce end),
        checks: ["ownership", "trust_screen", "survey", "approval_dialog", "ntm_dialog", "idle"],
        mutations: "none"}'
    return 0
  fi
  if [[ "${raw}" != 1 ]]; then
    [[ -n "${nonce}" ]] || nonce="$(ntm_swarm::_state new-nonce)" || return 1
    prefix_args=("--prefix=[ntm-swarm nonce=${nonce}] ")
  fi
  ntm_swarm::_ntm --config "${config}" send "${session}" \
    --pane="${pane}" \
    --file="${prompt_file}" \
    ${prefix_args[@]+"${prefix_args[@]}"} \
    --no-cass \
    --no-cass-check \
    --no-hooks || return
  [[ "${raw}" != 1 ]] || return 0
  ntm_swarm::_state record-nonce --file "${file}" --pane "${pane}" --nonce "${nonce}" || return
  printf 'nonce=%s\n' "${nonce}"
}

# ntm_swarm::context SESSION PANE ACTION — reuse a lane between rounds. ACTION
# compact keeps a summary of the conversation; clear starts it empty. Sends the
# CLI's own command (Claude /compact, /clear; Codex /compact, /new) through send's
# identity, trust, and idle guards, without a nonce prefix. Other CLIs: respawn.
ntm_swarm::context() {
  local session pane="${2:-}" action="${3:-}" file slot provider command tmp rc=0
  session="$(ntm_swarm::canonical_session "${1:-}")" || return
  if [[ ! "${pane}" =~ ^%[0-9]+$ ]]; then
    ntm_swarm::_err "context requires a canonical recorded pane id (%N)"
    return 64
  fi
  file="$(ntm_swarm::ownership_file "${session}")" || return
  slot="$(ntm_swarm::_state resolve --file "${file}" --table "$(agent_identity::table)" \
    --identifier "${pane}" --field slot)" || return
  provider="${slot%_*}"
  case "${provider}:${action}" in
    claude:compact | codex:compact | copilot:compact) command=/compact ;;
    claude:clear | copilot:clear) command=/clear ;;
    codex:clear) command=/new ;;
    *:compact | *:clear)
      ntm_swarm::_err "context ${action} has no known command for ${provider}; $(ntm_swarm::_lifecycle_hint "$(jq -r '.workspace_mode // "shared"' "${file}")" "reuse the lane as is or respawn it (cleanup, then spawn)")"
      return 64
      ;;
    *)
      ntm_swarm::_err "context takes compact or clear"
      return 64
      ;;
  esac
  tmp="$(mktemp "${NTM_SWARM_SCRATCH_DIR}/context.XXXXXX")" || return 1
  printf '%s\n' "${command}" >"${tmp}"
  ntm_swarm::send "${session}" "${pane}" "${tmp}" "" 1 || rc=$?
  rm -f -- "${tmp}"
  ((rc == 0)) || return "${rc}"
  printf 'context=%s pane=%s command=%s\n' "${action}" "${pane}" "${command}"
}

# ntm_swarm::_require_jq — the answer command parses NTM's JSON with jq.
ntm_swarm::_require_jq() {
  if ! command -v jq >/dev/null 2>&1; then
    ntm_swarm::_err "jq is required by the answer command"
    return 1
  fi
}

# ntm_swarm::_dialog_filter — print the jq program that reduces one
# --robot-dialogs reply to the selected pane. Inputs: $session, $pane (%N),
# $idx (the recorded pane index). It accepts the ntm 1.36 row shape (index in
# pane, %N in target, class in dialog.class) and the older map shape keyed by
# index with pane_id and dialog.classification. It fails for a failed reply,
# another session, a missing or foreign entry, or a malformed dialog.
# Output: {"classification": CLASS|null, "options": [{number, label, selected}]}.
ntm_swarm::_dialog_filter() {
  cat <<'EOF'
if (.success != true) then error("classifier reported failure") else . end
| if ((.session // $session) != $session) then error("classifier answered for another session") else . end
| ((.panes // .agents) // .dialogs // null) as $rows
| (if $rows == null then error("classifier returned no pane entries")
   elif ($rows | type) == "object" then ($rows[$pane] // $rows[$idx])
   elif ($rows | type) == "array" then
     (if ($rows | length) == 0 and (.panes // .agents) == null then {dialog: null}
      else ([$rows[] | select(type == "object" and (((.pane_id // .target // .pane) | tostring) == $pane))]
            | if length == 1 then .[0] else null end)
      end)
   else null end) as $entry
| if ($entry | type) != "object" then error("classifier did not answer for the selected pane") else . end
| ($entry | (.pane_id // .target // .pane)) as $target
| if ($target != null and ($target | tostring) != $pane
      and (($entry | has("pane_id")) or ($entry | has("target")) or (($target | tostring) != $idx)))
  then error("classifier entry names another pane") else . end
| ($entry | if has("dialog") then .dialog
            elif (has("class") or has("classification") or has("type")) then . else null end) as $dialog
| if $dialog == null then {classification: null, options: []}
  elif ($dialog | type) != "object" then error("malformed dialog classification")
  else ($dialog | (.class // .classification // .type)) as $cls
    | if ($cls == null or $cls == "" or $cls == "none" or $cls == "unknown" or $cls == "no_dialog")
      then {classification: null, options: []}
      else ({classification: ($cls | tostring),
             options: [($dialog.options // []) | to_entries[] | .key as $i | .value
                       | if type == "string" then {number: ($i + 1), label: ., selected: false}
                         elif type == "object" then
                           {number: ((.number // .index // ($i + 1)) | tonumber),
                            label: ((.label // .text // .option // .name // "") | tostring),
                            selected: ((.selected // .default // false) == true)}
                         else empty end]}
            + (if (($dialog.input_mode // $entry.input_mode // "") | tostring) != "" then
                 {input_mode: (($dialog.input_mode // $entry.input_mode // "") | tostring)}
               else {} end))
      end
  end
EOF
}

# ntm_swarm::_resolve_approve_option — resolve --choice approve to the single-step
# affirmative option-K (explicit single-step Yes/Approve allow-list with optional
# hotkey hint, excluding session-wide or persistent grants). Prints option-K or rc 4.
ntm_swarm::_resolve_approve_option() {
  local options="$1" num
  num="$(printf '%s\n' "${options}" | jq -r '
    [.[] | select(
      (.label | test("^([1-9][0-9]*\\.[[:space:]]*)?(Yes(,[[:space:]]*(proceed|allow[[:space:]]+once|allow[[:space:]]+this[[:space:]]+once|run[[:space:]]+once|allow[[:space:]]+tool[[:space:]]+call|allow[[:space:]]+this[[:space:]]+command|run[[:space:]]+command|(I[[:space:]]+)?trust[[:space:]]+this[[:space:]]+folder))?|Approve([[:space:]]+(once|and[[:space:]]+run))?)([[:space:]]*\\(([YyAa]|[1-9]|[Ee]nter|[Rr]eturn)\\))?[[:space:].!]*$"))
      and ((.label | test("(?i)(^|[^a-z])(trust[[:space:]]+all|allow[[:space:]]+all|yes[[:space:]]+to[[:space:]]+all|approve[[:space:]]+all|always|auto(-|[[:space:]])+accept|bypass|(don[^a-z[:space:]]*t|do[[:space:]]+not|never)[[:space:]]+ask|remember|((for|during)[[:space:]]+(this|the)[[:space:]]+|this[[:space:]]+)session|(for[[:space:]]+)?this[[:space:]]+conversation|until[[:space:]]+i[[:space:]]+exit|for[[:space:]]+the[[:space:]]+rest[[:space:]]+of|from[[:space:]]+now[[:space:]]+on|permanently)([^a-z]|$)")) | not)
    ) | .number] | if length >= 1 then ("option-" + (.[0] | tostring)) else "" end
  ' 2>/dev/null)" || num=""
  if [[ -z "${num}" ]]; then
    ntm_swarm::_err "approve found no single-step Yes/Approve option in the classified dialog; nothing was answered"
    return 4
  fi
  printf '%s\n' "${num}"
}

# ntm_swarm::_option_filter — print the jq program that checks option-K
# against the classified options. Input: the options array; $choice, $expect.
# Output: two lines, a verdict (ok, missing, mismatch) and the option label.
ntm_swarm::_option_filter() {
  cat <<'EOF'
(($choice | ltrimstr("option-")) | tonumber) as $k
| ([.[] | select(.number == $k)] | .[0]) as $opt
| if $opt == null then "missing\n"
  elif ($expect != "" and $opt.label != $expect) then "mismatch\n" + $opt.label
  else "ok\n" + $opt.label end
EOF
}

# Working cues a CLI shows while it generates; a screen with one is not idle,
# however still it looks (a static frame can last two seconds mid-generation).
# Text cues only: Codex draws its banner with braille glyphs that spinners
# also use, so a spinner character alone proves nothing.
readonly NTM_SWARM_WORKING_CUES='esc to interrupt|esc to cancel|Working \(|Thinking\.\.\.|Generating'

# ntm_swarm::_screen_settled_idle SESSION PANE PANE_INDEX CONFIG — 0 when a pane
# NTM calls busy is provably at rest: NTM classifies no dialog, no folder-trust
# screen shows, two fresh screens read NTM_SWARM_SETTLE_MS apart (default
# 2000) are identical, the newest lines end at the CLI's own input prompt
# (Claude ❯, Codex ›, Agy >), and no working cue is on screen. Read-only.
ntm_swarm::_screen_settled_idle() {
  local session="$1" pane="$2" pane_index="$3" config="$4" dialog first second tail_block settle
  dialog="$(ntm_swarm::_classify_dialog "${session}" "${pane}" "${pane_index}" "${config}" 2>/dev/null)" \
    || return 1
  printf '%s\n' "${dialog}" | jq -e '.classification == null' >/dev/null 2>&1 || return 1
  first="$(ntm_swarm::_detect_screen_text "${session}" "${pane}" "${pane_index}" "${config}" 2>/dev/null)" \
    || return 1
  ntm_swarm::_trust_screen_active "${first}" && return 1
  ntm_swarm::_modal_screen_active "${first}" && return 1
  settle="${NTM_SWARM_SETTLE_MS:-2000}"
  [[ "${settle}" =~ ^[0-9]+$ ]] || settle=2000
  sleep "$((settle / 1000)).$(printf '%03d' "$((settle % 1000))")"
  second="$(ntm_swarm::_detect_screen_text "${session}" "${pane}" "${pane_index}" "${config}" 2>/dev/null)" \
    || return 1
  [[ -n "${first}" && "${first}" == "${second}" ]] || return 1
  # The input prompt must be among the last few non-blank lines.
  tail_block="$(printf '%s\n' "${second}" | awk 'NF' | tail -n 8)"
  # A selection menu draws its cursor with the same glyphs ("❯ 1. Yes",
  # "› 1. Yes, proceed"); a numbered option row is never the input prompt.
  printf '%s\n' "${tail_block}" | grep -Eq '^[[:space:]]*(❯|›|>)[[:space:]]*[0-9]+\.' && return 1
  printf '%s\n' "${tail_block}" | grep -Eq '^[[:space:]]*(❯|›|>)([[:space:]]|$)' || return 1
  ! printf '%s\n' "${tail_block}" | grep -Eiq "${NTM_SWARM_WORKING_CUES}"
}

# ntm_swarm::_classify_dialog — classify the dialog in one owned pane with
# NTM's own classifier. Args: SESSION PANE PANE_INDEX CONFIG. Prints the
# reduced JSON (a null classification means no dialog); fails when NTM fails
# or its reply is malformed or names another pane.
ntm_swarm::_classify_dialog() {
  local session="$1" pane="$2" pane_index="$3" config="$4"
  local raw reduced
  raw="$(ntm_swarm::_ntm --config "${config}" --robot-dialogs="${session}" --panes="${pane}")" || return 1
  if ! reduced="$(printf '%s\n' "${raw}" | jq -c --arg session "${session}" --arg pane "${pane}" \
    --arg idx "${pane_index}" "$(ntm_swarm::_dialog_filter)" 2>/dev/null)"; then
    ntm_swarm::_err "ntm dialog classification for pane ${pane} is malformed or names another pane"
    return 1
  fi
  printf '%s\n' "${reduced}"
}

# ntm_swarm::_answer_policy — refuse every class outside NTM_SWARM_ANSWER_CLASSES
# (except NTM 1.38 numbered unknown_dialog whose option 1 is a single-step Yes/Approve),
# every option-K that is not a classified option (or whose label is not
# EXPECT_LABEL), and every option whose label means "trust all" / "allow all".
# Args: CLASS CHOICE OPTIONS_JSON EXPECT_LABEL [INPUT_MODE]. Prints the chosen
# label (empty for decline and dismiss); returns 4 on a refusal.
ntm_swarm::_answer_policy() {
  local class="$1" choice="$2" options="$3" expect="$4" input_mode="${5:-}"
  local verdict status label eff_choice numbered_yes
  case ",${NTM_SWARM_ANSWER_CLASSES}," in
    *",${class},"*)
      if [[ ( "${class}" == "update_available" || "${class}" == "update_prompt" ) && "${choice}" == "approve" ]]; then
        ntm_swarm::_err "dialog class ${class} only accepts dismiss or decline; nothing was answered"; return 4
      elif [[ "${choice}" == "dismiss" && "${class}" != "update_available" && "${class}" != "update_prompt" ]]; then
        ntm_swarm::_err "dialog class ${class} does not accept dismiss (use decline); nothing was answered"; return 4; fi
      ;;
    *)
      numbered_yes="$(printf '%s\n' "${options}" | jq -r '
        if (length >= 1)
           and (.[0].number == 1)
           and (.[0].label | test("^([1-9][0-9]*\\.[[:space:]]*)?(Yes(,[[:space:]]*(proceed|allow[[:space:]]+once|allow[[:space:]]+this[[:space:]]+once|run[[:space:]]+once|allow[[:space:]]+tool[[:space:]]+call|allow[[:space:]]+this[[:space:]]+command|run[[:space:]]+command|(I[[:space:]]+)?trust[[:space:]]+this[[:space:]]+folder))?|Approve([[:space:]]+(once|and[[:space:]]+run))?)([[:space:]]*\\(([YyAa]|[1-9]|[Ee]nter|[Rr]eturn)\\))?[[:space:].!]*$"))
           and ((.[0].label | test("(?i)(^|[^a-z])(trust[[:space:]]+all|allow[[:space:]]+all|yes[[:space:]]+to[[:space:]]+all|approve[[:space:]]+all|always|auto(-|[[:space:]])+accept|bypass|(don[^a-z[:space:]]*t|do[[:space:]]+not|never)[[:space:]]+ask|remember|((for|during)[[:space:]]+(this|the)[[:space:]]+|this[[:space:]]+)session|(for[[:space:]]+)?this[[:space:]]+conversation|until[[:space:]]+i[[:space:]]+exit|for[[:space:]]+the[[:space:]]+rest[[:space:]]+of|from[[:space:]]+now[[:space:]]+on|permanently)([^a-z]|$)")) | not)
        then "1" else "0" end
      ' 2>/dev/null)" || numbered_yes="0"
      if [[ "${class}" == "unknown_dialog" && "${input_mode}" == "numbered" && "${numbered_yes}" == "1" \
        && ( "${choice}" == "approve" || "${choice}" == "option-1" ) ]]; then
        :
      else
        ntm_swarm::_err "dialog class ${class} is not answerable by ntm-swarm; answer it in the pane"
        return 4
      fi
      ;;
  esac
  if [[ "${expect}" =~ ${NTM_SWARM_ANSWER_TRUST_ALL_RE} ]]; then
    ntm_swarm::_err "a 'trust all' option is never answered by ntm-swarm; nothing was answered"
    return 4
  fi
  eff_choice="${choice}"
  if [[ "${choice}" == "approve" ]]; then
    eff_choice="$(ntm_swarm::_resolve_approve_option "${options}")" || return 4
  elif [[ "${choice}" != option-* ]]; then
    printf '\n'
    return 0
  fi
  verdict="$(printf '%s\n' "${options}" | jq -r --arg choice "${eff_choice}" --arg expect "${expect}" \
    "$(ntm_swarm::_option_filter)")" || return 1
  status="${verdict%%$'\n'*}"
  label="${verdict#*$'\n'}"
  case "${status}" in
    ok)
      if [[ "${label}" =~ ${NTM_SWARM_ANSWER_TRUST_ALL_RE} ]]; then
        ntm_swarm::_err "${eff_choice} is labeled '${label}'; a 'trust all' option is never answered by ntm-swarm"
        return 4
      fi
      printf '%s\n' "${label}"
      ;;
    missing)
      ntm_swarm::_err "${eff_choice} is not among the classified options of the dialog"
      return 4
      ;;
    *)
      ntm_swarm::_err "${eff_choice} is labeled '${label}', not '${expect}'; the dialog changed, nothing was answered"
      return 4
      ;;
  esac
}

# ntm_swarm::_sha256 — print the SHA-256 hex digest of stdin.
ntm_swarm::_sha256() {
  local digest
  if command -v shasum >/dev/null 2>&1; then
    digest="$(shasum -a 256)" || return 1
  else
    digest="$(sha256sum)" || return 1
  fi
  printf '%s\n' "${digest%% *}"
}

# ntm_swarm::_tail_filter — reduce --robot-tail to one owned pane (handle match + .pane_pid == $pid when present or index-keyed).
ntm_swarm::_tail_filter() {
  cat <<'EOF'
if type != "object" then error("tail is not a JSON object") else . end
| if .success != true then error("tail reported failure") else . end
| if (.session | type) != "string" or .session != $session then error("tail did not name the requested session")
  else . end
| ((.panes // .agents) // .outputs // null) as $rows
| (if $rows == null then error("tail returned no pane entries")
   elif ($rows | type) == "object" then [$rows | to_entries[] | {key, value}]
   elif ($rows | type) == "array" then [$rows | to_entries[] | {key: (.key | tostring), value}]
   else error("tail entries are malformed") end) as $list
| [$list[] | select(.value | type == "object")
   | {key, entry: .value, handles: [.value.pane_id, .value.target | select(. != null) | tostring],
      pane: (if .value.pane == null then null else (.value.pane | tostring) end),
      pane_pid: (if .value.pane_pid == null then null elif ((.value.pane_pid | type) == "number" or (.value.pane_pid | type) == "string") then (.value.pane_pid | tostring) else "INVALID" end)}] as $ids
| [$ids[] | select(any(.handles[]; . == $pane) or .pane == $pane)] as $matches
| (if ($matches | length) == 1 and ($matches[0].pane_pid == null or (($matches[0].pane_pid | test("^[1-9][0-9]*$")) and $pid != "" and $matches[0].pane_pid == $pid)) then $matches[0]
   elif ($matches | length) == 0 and ($ids | length) == 1 and $idx != "" and $ids[0].key == $idx
        and ($ids[0].handles | length) == 0 and ($ids[0].pane == null or $ids[0].pane == $idx)
        and $ids[0].pane_pid != null and ($ids[0].pane_pid | test("^[1-9][0-9]*$")) and $pid != "" and $ids[0].pane_pid == $pid
   then $ids[0]
   else error("tail did not answer for exactly the selected pane") end) as $row
| if any($row.handles[]; . != $pane) or ($row.pane != null and $row.pane != $pane and $row.pane != $idx)
  then error("tail entry names conflicting panes") else . end
| ($row.entry | (.output // .content // .text // .lines)) as $text
| if ($text | type) == "string" then $text
  elif ($text | type) == "array" and all($text[]; type == "string") then ($text | join("\n"))
  else error("tail output is malformed") end
EOF
}

# ntm_swarm::_screen_text — print fresh >= #{pane_height} text of owned pane SESSION PANE PANE_INDEX CONFIG.
ntm_swarm::_screen_text() {
  local session="$1" pane="$2" pane_index="$3" config="$4"
  local raw text height="" lines=60 live_pid=""
  height="$(ntm_swarm::_tmux display-message -p -t "${pane}" '#{pane_height}' 2>/dev/null)" || height=""
  if ! [[ "${height}" =~ ^[1-9][0-9]*$ ]]; then ntm_swarm::_err "pane ${pane} height unavailable or invalid"; return 1; fi; if ((height > lines)); then lines="${height}"; fi
  raw="$(ntm_swarm::_ntm --config "${config}" --robot-tail="${session}" --panes="${pane}" --lines="${lines}" --fresh)" || return 1
  if ! text="$(printf '%s\n' "${raw}" | jq -r --arg session "${session}" --arg pane "${pane}" \
    --arg idx "${pane_index}" --arg pid "" "$(ntm_swarm::_tail_filter)" 2>/dev/null)"; then
    if printf '%s\n' "${raw}" | jq -e '([((.panes // .agents) // .outputs) | if type == "array" then .[] elif type == "object" then .[] else empty end | select((type == "object") and (.pane_pid != null))] | length) > 0' >/dev/null 2>&1; then
      live_pid="$(ntm_swarm::_tmux display-message -p -t "${pane}" '#{pane_pid}' 2>/dev/null)" || live_pid=""
    fi
    if [[ ! "${live_pid}" =~ ^[1-9][0-9]*$ ]] || ! text="$(printf '%s\n' "${raw}" | jq -r --arg session "${session}" \
      --arg pane "${pane}" --arg idx "${pane_index}" --arg pid "${live_pid}" "$(ntm_swarm::_tail_filter)" 2>/dev/null)"; then
      ntm_swarm::_err "ntm tail for pane ${pane} is malformed, failed, or names another session or pane"
      return 1
    fi
  fi
  printf '%s\n' "${text}"
}

# ntm_swarm::_scope_filter — print the jq program (raw-slurped input) that
# reads the folder the ACTIVE dialog names. Dialog start lines are "Accessing
# workspace:" (Claude, Agy) and "Folder access" (Codex); question lines are
# "Trust this folder?", "Is this a project you created or one you trust",
# "Do you trust the contents of this project" (or "directory"), and "Do you
# trust the files in this folder". The active dialog is the newest block: it
# starts at the last marker in the tail, or, when that marker is a question,
# at the nearest start line within the six lines above it, but only when that
# start line is proven to be the question's own: no other question lies
# between them, and every line between them is blank, the path (a line that
# starts with "/", or the path on the start line itself), or a piece of that
# path the pane wrapped onto the lines directly below it. Those pieces are
# listed in bridge, and the caller requires the chosen path to use them all.
# Otherwise the question starts its own block and unproven_start is true: an
# older dialog never supplies the path. A Codex path between "Folder access"
# and its question is kept. Paths are whole lines that start with "/" (spaces
# survive), or the rest of an "Accessing workspace:" line. Output: {found,
# scope ("" when none or when the dialog names several), ambiguous,
# continuation (the lines right after the path, for a path the pane wrapped),
# bridge, unproven_start, block (the active dialog text)}.
ntm_swarm::_scope_filter() {
  cat <<'EOF'
def trim: sub("^[ \t]+"; "") | sub("[ \t]+$"; "");
def start: test("^Accessing workspace:|^Folder access");
def question: test("Trust this folder\\?|Is this a project you created or one you trust|Do you trust the (contents of this (project|directory)|files in this folder)");
def marker: start or question;
def inline_path: if test("^Accessing workspace:") then sub("^Accessing workspace:[ \t]*"; "") else "" end;
# The wrapped path pieces between start line $s and question line $q, or null
# when a line between them is not blank, a path, or a piece directly below one.
def bridge($lines; $s; $q):
  reduce range($s + 1; $q) as $i ({ok: true, below: ($lines[$s] | inline_path | startswith("/")), pieces: []};
    if (.ok | not) then .
    elif $lines[$i] == "" then .below = false
    elif ($lines[$i] | startswith("/")) then .below = true
    elif .below then .pieces += [$lines[$i]]
    else .ok = false end)
  | if .ok then .pieces else null end;
(split("\n") | map(trim)) as $lines
| [range(0; $lines | length) | select($lines[.] | marker)] as $marks
| if ($marks | length) == 0
  then {found: false, scope: "", ambiguous: false, continuation: [], bridge: [], unproven_start: false, block: ""}
  else $marks[-1] as $m
    | (if ($lines[$m] | start) then {start: $m, bridge: [], unproven: false}
       else ([range(([$m - 6, 0] | max); $m) | select($lines[.] | start)]) as $starts
         | ([range(([$m - 6, 0] | max); $m) | select($lines[.] | question)]) as $questions
         | if ($starts | length) > 0 and (($questions | length) == 0 or $questions[-1] < $starts[-1])
           then bridge($lines; $starts[-1]; $m) as $pieces
             | if $pieces == null then {start: $m, bridge: [], unproven: true}
               else {start: $starts[-1], bridge: $pieces, unproven: false} end
           else {start: $m, bridge: [], unproven: false} end
       end) as $head
    | $lines[$head.start:] as $active
    | ([$active | to_entries[] | .key as $i
        | (.value | if test("^Accessing workspace:") then sub("^Accessing workspace:[ \t]*"; "") else . end) as $v
        | select($v | startswith("/")) | {index: $i, path: $v}]) as $hits
    | ([$hits[].path] | unique) as $paths
    | (if ($hits | length) > 0 then $hits[0].index else -1 end) as $first
    | {found: true,
       scope: (if ($paths | length) == 1 then $paths[0] else "" end),
       ambiguous: (($paths | length) > 1),
       continuation: (if $first < 0 then []
                      else ([range($first + 1; ([$first + 4, ($active | length)] | min)) | $active[.]]
                            | (index("") // length) as $stop | .[:$stop]
                            | map(select((startswith("/") | not) and (marker | not)))) end),
       bridge: $head.bridge,
       unproven_start: $head.unproven,
       block: ($active | join("\n"))}
  end
EOF
}

# ntm_swarm::_dialog_scope — print the scope JSON of the screen's active dialog.
ntm_swarm::_dialog_scope() {
  printf '%s\n' "$1" | jq -Rs -c "$(ntm_swarm::_scope_filter)"
}

# ntm_swarm::_detect_tail_filter — print the jq program that reduces a
# --robot-tail reply for READ-ONLY detection. It first applies the strict
# identity rules of _tail_filter. NTM 1.36 answers a single-pane request with
# an object keyed by the pane INDEX whose entry carries no pane_id, target, or
# pane field (only lines); _tail_filter refuses that shape, so this filter also
# takes the reply's only entry when its key is the recorded index ($idx). Use
# it to warn or to refuse, never to act on a pane: answer keeps _tail_filter.
ntm_swarm::_detect_tail_filter() {
  cat <<'EOF'
if type != "object" then error("tail is not a JSON object") else . end
| if .success != true then error("tail reported failure") else . end
| if (.session | type) != "string" or .session != $session then error("tail did not name the requested session")
  else . end
| ((.panes // .agents) // .outputs // null) as $rows
| (if $rows == null then error("tail returned no pane entries")
   elif ($rows | type) == "object" then [$rows | to_entries[] | {key, value}]
   elif ($rows | type) == "array" then [$rows | to_entries[] | {key: (.key | tostring), value}]
   else error("tail entries are malformed") end) as $list
| [$list[] | select(.value | type == "object")
   | {key, entry: .value, handles: [.value.pane_id, .value.target | select(. != null) | tostring],
      pane: (if .value.pane == null then null else (.value.pane | tostring) end)}] as $ids
| [$ids[] | select(any(.handles[]; . == $pane) or .pane == $pane)] as $matches
| (if ($matches | length) == 1 then $matches[0]
   elif ($matches | length) == 0 and ($ids | length) == 1 and $idx != "" and $ids[0].key == $idx
        and ($ids[0].handles | length) == 0 and ($ids[0].pane == null or $ids[0].pane == $idx)
   then $ids[0]
   else error("tail did not answer for exactly the selected pane") end) as $row
| if any($row.handles[]; . != $pane) then error("tail entry names another pane") else . end
| ($row.entry | (.output // .content // .text // .lines)) as $text
| if ($text | type) == "string" then $text
  elif ($text | type) == "array" and all($text[]; type == "string") then ($text | join("\n"))
  else error("tail output is malformed") end
EOF
}

# ntm_swarm::_detect_screen_text SESSION PANE PANE_INDEX CONFIG — print the
# fresh text of one owned pane for read-only detection (see
# _detect_tail_filter). It asks for at least the pane's height in lines, so a
# full-screen view whose dialog sits at the top is not cut off.
ntm_swarm::_detect_screen_text() {
  local session="$1" pane="$2" pane_index="$3" config="$4" height lines=60 raw
  height="$(ntm_swarm::_tmux display-message -p -t "${pane}" '#{pane_height}' 2>/dev/null)" || height=""
  if [[ "${height}" =~ ^[0-9]+$ ]] && ((height > lines)); then
    lines="${height}"
  fi
  raw="$(ntm_swarm::_ntm --config "${config}" --robot-tail="${session}" --panes="${pane}" --lines="${lines}" --fresh \
    2>/dev/null)" || return 1
  printf '%s\n' "${raw}" | jq -r --arg session "${session}" --arg pane "${pane}" --arg idx "${pane_index}" \
    "$(ntm_swarm::_detect_tail_filter)" 2>/dev/null
}

# ntm_swarm::_trust_screen_active SCREEN_TEXT — succeed when the pane text ends
# in a folder-trust screen (the markers _scope_filter knows: Claude and Agy
# "Accessing workspace:", Codex "Folder access", and their questions) whose
# block holds at most NTM_SWARM_TRUST_SCREEN_MAX_LINES non-blank lines. NTM
# 1.36 does not classify Agy's screen, and an Enter typed into it answers it.
ntm_swarm::_trust_screen_active() {
  local scope
  scope="$(ntm_swarm::_dialog_scope "${1:-}" 2>/dev/null)" || return 1
  printf '%s\n' "${scope}" | jq -e --argjson max "${NTM_SWARM_TRUST_SCREEN_MAX_LINES}" \
    '.found == true and ([.block | split("\n")[] | select(test("\\S"))] | length) <= $max' >/dev/null 2>&1
}

# Questions an approval or confirmation dialog asks (Claude tool and plan
# approval, Codex command and edit approval, hook review). NTM 1.38 can call a
# Claude pane with one of these open idle and safe to dispatch; the Enter that
# ends a prompt would answer it.
# Approval dialogs each CLI draws, from the CLI binaries' own strings (Claude
# Code, Codex 0.166, Agy 1.x). Keep them equal to AGENT_MAIL_APPROVAL_*_RE in
# agent_mail.sh, which the lines watcher uses (a Bats test checks).
readonly NTM_SWARM_APPROVAL_CLAUDE_RE='Do you want to (proceed|continue|make this edit|create|delete|overwrite|allow)|Would you like to proceed\?|Allow Claude to change it\?|No, and tell Claude what to do differently'
readonly NTM_SWARM_APPROVAL_CODEX_RE='Do you want to proceed\?|Would you like to (run the following command|make the following edits|grant these permissions|send input to the existing terminal)\?|Approve app tool call|Yes, just this once|No, and tell Codex what to do differently'
readonly NTM_SWARM_APPROVAL_AGY_RE='Run this command\?|Allow access to this [A-Za-z]+\?|Allow agent to access files outside workspace|Yes, allow (tool call|access|creation)|No, deny (tool call|access|creation|permission)'
readonly NTM_SWARM_APPROVAL_COPILOT_RE='Yes, and approve .* for the rest of the running session|No, and tell Copilot what to do differently|Allow Copilot to '
readonly NTM_SWARM_MODAL_RE="Do you want to (make|create|allow|delete|overwrite)|Hooks need review|Enter to confirm|${NTM_SWARM_APPROVAL_CLAUDE_RE}|${NTM_SWARM_APPROVAL_CODEX_RE}|${NTM_SWARM_APPROVAL_AGY_RE}|${NTM_SWARM_APPROVAL_COPILOT_RE}"

# ntm_swarm::_modal_screen_active SCREEN_TEXT — succeed when one of the last
# NTM_SWARM_MODAL_TAIL_LINES (default 15) non-blank lines asks an approval
# question, so older scrollback and echoed prompts further up do not count.
ntm_swarm::_modal_screen_active() {
  local n="${NTM_SWARM_MODAL_TAIL_LINES:-15}"
  [[ "${n}" =~ ^[0-9]+$ ]] || n=15
  local block
  block="$(printf '%s\n' "${1:-}" | awk 'NF' | tail -n "${n}")"
  # A question counts only with an option row below it: quoted text has none.
  { printf '%s\n' "${block}" | grep -Eq "${NTM_SWARM_MODAL_RE}" \
    && printf '%s\n' "${block}" | grep -Eq "${NTM_SWARM_MENU_ROW_RE}"; } \
    || ntm_swarm::_menu_rows_active "${1:-}"
}

# The Antigravity and Claude Code post-turn feedback surveys, plus Codex startup
# update modals. NTM does not classify these screens; Skip/Dismiss sends 0 and
# Codex Update available Skip sends Escape under the confirm plan lock.
readonly NTM_SWARM_SURVEY_RE='\[1\] Good[[:space:]]+\[2\] Fine[[:space:]]+\[3\] Bad[[:space:]]+\[0\] Skip'
readonly NTM_SWARM_AGY_SETTINGS="${NTM_SWARM_AGY_SETTINGS:-${HOME}/.gemini/antigravity-cli/settings.json}"

# ntm_swarm::_survey_screen_active SCREEN_TEXT — succeed when an idle pane's
# prompt area shows an anchored Agy or Claude survey with no newer dialog below.
ntm_swarm::_survey_screen_active() {
  local tail_block
  ntm_swarm::_screen_working "${1:-}" && return 1
  tail_block="$(printf '%s\n' "${1:-}" | awk 'NF' | tail -n 12)"
  printf '%s\n' "${tail_block}" | env SURVEY_RE="${NTM_SWARM_SURVEY_RE}" awk 'BEGIN { agy = "^([ \t>]|│|•)*(" ENVIRON["SURVEY_RE"] ")([ \t]|│)*$" } $0 ~ agy { ok=1; q=0; next }
    /^([ \t>*-]|│|●|•)*How is (Claude|Antigravity) doing this session\?([ \t]*\([Oo]ptional\))?([ \t]|│)*$/ { q=1; ok=0; next } q && /^([ \t>]|│|•)*(([1-3]:[ \t]*[A-Za-z]+[ \t]+)*0:[ \t]*[Dd]ismiss|\[0\] Skip)([ \t]|│)*$/ { ok=1; q=0; next }
    { q=0 } ok && (/\?([ \t]|│)*$/ || /Accessing workspace:|Update available/ || /^([ \t>]|│|❯|›|•)*([1-9][0-9]*\.[ \t]+|(Yes, proceed|Approve and run))/) { ok=0 } END { exit(ok ? 0 : 1) }'
}

# ntm_swarm::_update_screen_active SCREEN_TEXT — succeed when an idle pane's
# bottom lines show Codex's startup "Update available" modal.
ntm_swarm::_update_screen_active() {
  local tail_block
  ntm_swarm::_screen_working "${1:-}" && return 1
  tail_block="$(printf '%s\n' "${1:-}" | awk 'NF' | tail -n 15)"
  printf '%s\n' "${tail_block}" | grep -Eq '^[[:space:]│╭╰❯›>•]*Update available' \
    && printf '%s\n' "${tail_block}" | grep -Eq '^[[:space:]│❯›>•]*(1\.[[:space:]]*Update now|Update now)' \
    && printf '%s\n' "${tail_block}" | grep -Eq '^[[:space:]│❯›>•]*(2\.[[:space:]]*Skip|Skip)'
}

# ntm_swarm::_screen_approve_spec SCREEN_TEXT — inspect bottom 18 non-blank lines on classification=null (single-step + bound key).
ntm_swarm::_screen_approve_spec() {
  local screen="${1:-}" tail_block menu_block="" scope_json scope physical opt_lines opt_label key single_re hk="" hk_re="" exp_cnt=0
  single_re='^([1-9][0-9]*\.[[:space:]]*)?(Yes(,[[:space:]]*(proceed|allow[[:space:]]+once|allow[[:space:]]+this[[:space:]]+once|run[[:space:]]+once|allow[[:space:]]+tool[[:space:]]+call|allow[[:space:]]+this[[:space:]]+command|run[[:space:]]+command|(I[[:space:]]+)?trust[[:space:]]+this[[:space:]]+folder))?|Approve([[:space:]]+(once|and[[:space:]]+run))?)([[:space:]]*\(([YyAa]|[1-9]|[Ee]nter|[Rr]eturn)\))?[[:space:].!]*$'
  if ntm_swarm::_screen_working "${screen}"; then return 1; fi; tail_block="$(printf '%s\n' "${screen}" | awk 'NF' | tail -n 18)"
  if printf '%s\n' "${tail_block}" | grep -Eiq 'Do you want to (delete|overwrite)|rm[[:space:]]+-rf|git[[:space:]]+reset[[:space:]]+--hard'; then return 1; fi
  if printf '%s\n' "${tail_block}" | grep -Eq '^[[:space:]│╭╰>•]*(Do you trust the (files in this folder|contents of this (project|directory))|Trust the contents of this directory|Trust this folder\?|Accessing workspace:)' && ! printf '%s\n' "${tail_block}" | awk '/^([ \t>]|│|╭|╰|•)*(Do you trust the (files in this folder|contents of this (project|directory))|Trust the contents of this directory|Trust this folder\?|Accessing workspace:|Quick safety check: Is this a project you created or one you trust\?)/{f=1;b="";next} f{b=b ORS $0} END{if(!f)exit 1; print b}' | grep -Ev '^[[:space:]│❯›>•]*[0-9]+\.' | grep -Eiq '\?[[:space:]│]*$|Press[[:space:]]+[0-9]|(allow|trust)[[:space:]]+all'; then
    opt_lines="$(printf '%s\n' "${tail_block}" | grep -E '^[[:space:]│❯›>•]*([1-9][0-9]*\.[[:space:]]*Yes,[[:space:]]*(I[[:space:]]+)?trust[[:space:]]+this[[:space:]]+folder|1\.[[:space:]]*Yes(,[[:space:]]*proceed)?|(❯|›|>)[[:space:]]*Yes,[[:space:]]*(I[[:space:]]+)?trust[[:space:]]+this[[:space:]]+folder)([[:space:]]*\(([YyAa]|[1-9]|[Ee]nter|[Rr]eturn)\))?[[:space:].!│]*$' || true)"
    [[ "$(printf '%s\n' "${opt_lines}" | awk 'NF{c++} END{print c+0}')" == "1" ]] || return 1
    opt_label="$(printf '%s\n' "${opt_lines}" | sed -E 's/^[[:space:]│❯›>•]+//; s/[[:space:]│]+$//')"
    [[ "${opt_label}" =~ ${single_re} && ! "${opt_label}" =~ ${NTM_SWARM_ANSWER_TRUST_ALL_RE} ]] || return 1
    scope_json="$(ntm_swarm::_dialog_scope "${screen}" 2>/dev/null)" || return 3
    scope="$(printf '%s\n' "${scope_json}" | jq -er 'select(.found == true and .ambiguous != true and .unproven_start != true and ((.bridge | length) == 0)) | .scope | select(length > 0)' 2>/dev/null)" || return 3
    physical="$(cd -P -- "${scope}" 2>/dev/null && pwd -P)" || physical=""
    [[ "${physical}" == "${NTM_SWARM_REPO_ROOT}" ]] || return 3
    key="Enter"; if [[ "${opt_label}" =~ ^([1-9][0-9]*)\. ]]; then key="${BASH_REMATCH[1]}"; { [[ ! "${opt_label}" =~ \(([1-9]|[Aa])\) || "${opt_label}" =~ \(${key}\) ]]; } && [[ "$(printf '%s\n' "${tail_block}" | grep -Ec "^[[:space:]│❯›>•]*${key}\\." || true)" == "1" && "$(printf '%s\n' "${tail_block}" | grep -Ev "^[[:space:]│❯›>•]*${key}\\." | grep -Ec "\\(${key}\\)" || true)" == "0" ]] || return 1; else exp_cnt=0; if [[ "${opt_label}" =~ \(([Ee]nter|[Rr]eturn)\) ]]; then exp_cnt=1; fi; [[ ! "${opt_label}" =~ \(([1-9]|[YyAa])\) && "$(printf '%s\n' "${tail_block}" | grep -Ec '\(([Ee]nter|[Rr]eturn)\)' || true)" == "${exp_cnt}" && "$(printf '%s\n' "${tail_block}" | grep -Ec '^[[:space:]│]*(❯|›|>)' || true)" == "1" ]] || return 1; fi
    printf 'folder_trust\t%s\t%s\t%s\n' "${key}" "${opt_label}" "${physical}"; return 0
  fi
  if printf '%s\n' "${tail_block}" | grep -Eq '^[[:space:]│>•]*(Do you want to proceed\?|Allow .* to run\?)'; then
    menu_block="$(printf '%s\n' "${tail_block}" | awk '/^( |\t|>|│|•)*(Do you want to proceed\?|Allow .* to run\?)/{b=$0; f=1; next} f{b=b ORS $0} END{if(f) print b}')"
    opt_lines="$(printf '%s\n' "${menu_block}" | grep -E '^[[:space:]│❯›>•]*1\.[[:space:]]*' || true)"; opt_label="$(printf '%s\n' "${opt_lines}" | sed -E 's/^[[:space:]│❯›>•]+//; s/[[:space:]│]+$//')"
    if printf '%s\n' "${menu_block}" | awk 'NR==1{next} !o{if(/^([ \t>]|│|❯|›|•)*[1-9][0-9]*\.[ \t]+/){o=1;next} if(!/^([ \t]|│)*\$/ && /\?([ \t]|│)*$/)exit 1; next} /^([ \t>]|│|❯|›|•)*[1-9][0-9]*\.[ \t]+/{next} /^([ \t]|╭|╰|─|━|═|│|┃|╯|╮)+$/{next} /^([ \t]|│)*(Esc|esc|Tab|Enter|enter|Use arrow keys)([ \t]|│|·|•|\||,|-|↑|↓|to|or|cancel|confirm|amend|select|navigate|Esc|esc|Tab|Enter|enter)*$/{next} {exit 1} END{exit(o?0:1)}' && [[ "$(printf '%s\n' "${opt_lines}" | awk 'NF{c++} END{print c+0}')" == "1" && "${opt_label}" =~ ^1\. && ! "${opt_label}" =~ \(([2-9]|[Aa])\) && "$(printf '%s\n' "${menu_block}" | grep -Ev '^[[:space:]│❯›>•]*1\.' | grep -Ec '\(1\)' || true)" == "0" && "${opt_label}" =~ ${single_re} && ! "${opt_label}" =~ ${NTM_SWARM_ANSWER_TRUST_ALL_RE} ]]; then
      printf 'claude_permission\t1\t%s\t%s\n' "${opt_label}" "${NTM_SWARM_REPO_ROOT}"; return 0
    fi
  fi
  if printf '%s\n' "${tail_block}" | grep -Eq '^[[:space:]│>•]*Would you like to (run the following command|make the following edits)\?'; then
    menu_block="$(printf '%s\n' "${tail_block}" | awk '/^( |\t|>|│|•)*Would you like to (run the following command|make the following edits)\?/{b=$0; f=1; next} f{b=b ORS $0} END{if(f) print b}')"
    opt_lines="$(printf '%s\n' "${menu_block}" | grep -E '^[[:space:]│❯›>•]*(1\.[[:space:]]*(Yes|Approve).*|(Yes, proceed|Approve and run).*)$' || true)"; opt_label="$(printf '%s\n' "${opt_lines}" | sed -E 's/^[[:space:]│❯›>•]+//; s/[[:space:]│]+$//')"
    if printf '%s\n' "${menu_block}" | awk 'NR==1{next} !o{if(/^([ \t>]|│|❯|›|•)*([1-9][0-9]*\.[ \t]+|(Yes|Approve|Always|Allow|No|Cancel|Reject|Skip)([, \t.(]|$))/){o=1;next} if(!/^([ \t]|│)*\$/ && /\?([ \t]|│)*$/)exit 1; next} /^([ \t>]|│|❯|›|•)*([1-9][0-9]*\.[ \t]+|(Yes|Approve|Always|Allow|No|Cancel|Reject|Skip|Don\047t|Never)([, \t.(]|$))/{next} /^([ \t]|╭|╰|─|━|═|│|┃|╯|╮)+$/{next} /^([ \t]|│)*(Esc|esc|Tab|Enter|enter|Press enter to confirm|Use arrow keys)([ \t]|│|·|•|\||,|-|\/|↑|↓|to|or|cancel|confirm|amend|select|navigate|quit|Esc|esc|Tab|Enter|enter)*$/{next} {exit 1} END{exit(o?0:1)}' && [[ "$(printf '%s\n' "${opt_lines}" | awk 'NF{c++} END{print c+0}')" == "1" && "${opt_label}" =~ ${single_re} && ! "${opt_label}" =~ ${NTM_SWARM_ANSWER_TRUST_ALL_RE} ]]; then
      if [[ "${opt_label}" =~ ^1\. ]]; then [[ ! "${opt_label}" =~ \(([2-9]|[Aa])\) && "$(printf '%s\n' "${menu_block}" | grep -Ec '^[[:space:]│❯›>•]*1\.' || true)" == "1" && "$(printf '%s\n' "${menu_block}" | grep -Ev '^[[:space:]│❯›>•]*1\.' | grep -Ec '\(1\)' || true)" == "0" ]] || return 1; key="1"
      else hk=""; if [[ "${opt_label}" =~ \(([A-Za-z0-9]+)\)[[:space:].!]*$ ]]; then hk="${BASH_REMATCH[1]}"; exp_cnt=1; fi; [[ -n "${hk}" || "${opt_label}" =~ ^Yes ]] || return 1; case "${hk}" in "" | y | Y) key="y"; hk_re='\([Yy]\)' ;; a | A) key="a"; hk_re='\([Aa]\)' ;; enter | Enter | return | Return) key="Enter"; hk_re='\(([Ee]nter|[Rr]eturn)\)' ;; *) return 1 ;; esac; [[ "$(printf '%s\n' "${menu_block}" | grep -Ec "${hk_re}" || true)" == "${exp_cnt}" ]] || return 1; if [[ "${key}" == "Enter" ]]; then { printf '%s\n' "${opt_lines}" | grep -Eq '^[[:space:]│]*(❯|›|>)' && [[ "$(printf '%s\n' "${menu_block}" | grep -Ec '^[[:space:]│]*(❯|›|>)' || true)" == "1" ]]; } || return 1; fi; fi
      printf 'codex_approval\t%s\t%s\t%s\n' "${key}" "${opt_label}" "${NTM_SWARM_REPO_ROOT}"; return 0
    fi
  fi
  return 1
}

# ntm_swarm::_screen_working SCREEN_TEXT — succeed when the pane is running a
# step: a spinner cue in its last 8 non-blank lines and no dialog selection row
# in its last 12. Dialog text on such a screen is tool output, not a dialog.
ntm_swarm::_screen_working() {
  local tail_block
  tail_block="$(printf '%s\n' "${1:-}" | awk 'NF' | tail -n 12)"
  printf '%s\n' "${tail_block}" | grep -Eq "${NTM_SWARM_MENU_ROW_RE}" && return 1
  printf '%s\n' "${tail_block}" | tail -n 8 | grep -Eq "${NTM_SWARM_INTERRUPT_RE}"
}

# ntm_swarm::_approval_in SCREEN_TEXT CLI — print "<cli> <question>" when the
# prompt area (the last 12 non-blank lines) shows a CLI's approval dialog: the
# lane's own CLI (claude, codex, agy) first, then any. Prints nothing while a
# spinner cue shows in the last three lines (the pane runs a step, so the text
# is tool output). The question is the fixed dialog text that matched, never
# the command or file it asks about.
ntm_swarm::_approval_in() {
  local area cli="" re cue name
  area="$(printf '%s\n' "${1:-}" | awk 'NF' | tail -n 12)"
  [[ -n "${area}" ]] || return 0
  ntm_swarm::_screen_working "${1:-}" && return 0
  # A question quoted in a report or tool output has no option row; a dialog does.
  printf '%s\n' "${area}" | grep -Eq "${NTM_SWARM_MENU_ROW_RE}" || return 0
  case "${2:-}" in
    claude*) cli=claude ;;
    codex*) cli=codex ;;
    agy* | antigravity* | gemini*) cli=agy ;;
    copilot* | cop) cli=copilot ;;
  esac
  for name in ${cli} codex agy copilot claude; do
    case "${name}" in
      claude) re="${NTM_SWARM_APPROVAL_CLAUDE_RE}" ;;
      codex) re="${NTM_SWARM_APPROVAL_CODEX_RE}" ;;
      agy) re="${NTM_SWARM_APPROVAL_AGY_RE}" ;;
      copilot) re="${NTM_SWARM_APPROVAL_COPILOT_RE}" ;;
    esac
    if [[ "${area}" =~ ${re} ]]; then
      cue="${BASH_REMATCH[0]}"
      printf '%s %s\n' "${name}" "${cue}"
      return 0
    fi
  done
}

# Run a read-only NTM observation with private, ephemeral stderr. Unlike
# _ntm, failures here do not retain diagnostic files in controller scratch.
ntm_swarm::_approval_inspect_ntm() (
  local error_file rc=0 diagnostic=no
  umask 077
  error_file="$(mktemp "${NTM_SWARM_SCRATCH_DIR}/approval-inspect.XXXXXX" 2>/dev/null)" || {
    ntm_swarm::_err 'cannot create private inspection diagnostic'
    return 1
  }
  trap 'rm -f -- "${error_file}" 2>/dev/null || { ntm_swarm::_err "cannot remove private inspection diagnostic"; exit 1; }' EXIT
  {
    env -u AGENT_MAIL_BEARER_TOKEN -u HTTP_BEARER_TOKEN -u AGENT_MAIL_TOKEN \
      -u AGENT_MAIL_SENDER_TOKEN AGENT_MAIL_URL=disabled:// ntm "$@" 2>"${error_file}"
  } 2>/dev/null || rc=$?
  [[ ! -s "${error_file}" ]] || diagnostic=yes
  if ! rm -f -- "${error_file}" 2>/dev/null; then
    ntm_swarm::_err 'cannot remove private inspection diagnostic'
    return 1
  fi
  trap - EXIT
  if ((rc != 0)); then
    ntm_swarm::_err "NTM inspection failed (exit ${rc}; diagnostic_present=${diagnostic}; text withheld)"
  elif [[ "${diagnostic}" == yes ]]; then
    ntm_swarm::_err 'NTM inspection emitted diagnostic text; text withheld'
  fi
  return "${rc}"
)

# Capture a fresh tail from a uniquely identified pane. NTM releases may
# identify the row by pane ID or by the tmux pane PID; conflicting identifiers
# are refused. The resulting text is private to the caller and never emitted.
ntm_swarm::_approval_inspect_screen() {
  local session="$1" pane="$2" pane_index="$3" config="$4" pane_pid="$5" lines="$6"
  local raw screen
  raw="$(ntm_swarm::_ntm --config "${config}" --robot-tail="${session}" --panes="${pane}" --lines="${lines}" --fresh)" \
    || return 1
  if ! screen="$(printf '%s\n' "${raw}" | jq -sr --arg session "${session}" --arg pane "${pane}" \
    --arg idx "${pane_index}" --arg pid "${pane_pid}" '
      if length != 1 then error("ambiguous reply") else .[0] end
      |
      if type != "object" or .success != true or .session != $session then
        error("invalid session or tail")
      else . end
      | ((.panes // .agents) // .outputs // null) as $rows
      | (if ($rows | type) == "object" then [$rows[]]
         elif ($rows | type) == "array" then $rows
         else error("invalid pane rows") end) as $list
      | [$list[] | select(type == "object")
         | {entry: ., handles: [.pane_id, .target | select(. != null) | tostring],
            pane: (if .pane == null then null else (.pane | tostring) end),
            pid: (if .pane_pid == null then null else (.pane_pid | tostring) end)}] as $ids
      | [$ids[] | select(any(.handles[]; . == $pane) or .pane == $pane or .pid == $pid)] as $matches
      | if ($matches | length) != 1 then error("ambiguous pane") else $matches[0] end
      | if any(.handles[]; . != $pane)
          or (.pane != null and .pane != $pane and .pane != $idx)
          or (.pid != null and .pid != $pid)
          or (.entry.observation_freshness != "fresh")
          or (.entry.capture_provenance != "fresh")
        then error("conflicting or stale pane") else .entry end
      | (.output // .content // .text // .lines) as $text
      | if ($text | type) == "string" then $text
        elif ($text | type) == "array" and all($text[]; type == "string") then ($text | join("\n"))
        else error("invalid screen") end' 2>/dev/null)"; then
    ntm_swarm::_err 'NTM inspection returned a malformed, stale, or ambiguous pane'
    return 1
  fi
  [[ "${screen}" =~ [^[:space:]] ]] || {
    ntm_swarm::_err 'NTM inspection returned an empty screen'
    return 1
  }
  printf '%s\n' "${screen}"
}

# Inspect an owned live pane for a possible approval cue. This is not request
# authentication: the provider screen can be spoofed, truncated, or change.
# It never answers a prompt, records a decision, or refreshes controller config.
ntm_swarm::approval_inspect() (
  local raw_session="${1:-}" pane="${2:-}" session file config agent provider pane_index
  local before after session_id session_name pane_id pane_pid pane_dead command extra height height_after lines rc
  local record_before record_after screen cue state=unknown tail_block
  [[ "${raw_session}" =~ ${NTM_SWARM_SESSION_RE} && "${raw_session}" != *..* ]] || {
    ntm_swarm::_err 'invalid approval inspection session'
    return 64
  }
  [[ "${pane}" =~ ^%[0-9]+$ ]] || {
    ntm_swarm::_err 'approval inspection requires a canonical pane id (%N)'
    return 64
  }
  session="$(ntm_swarm::canonical_session "${raw_session}" 2>/dev/null)" || {
    ntm_swarm::_err 'approval inspection session is not in this project'
    return 64
  }
  file="$(ntm_swarm::ownership_file "${session}")" || return
  [[ -f "${file}" && -r "${file}" && ! -L "${file}" ]] || {
    ntm_swarm::_err 'approval inspection requires an existing ownership record'
    return 3
  }
  # Eval status can create pane-proof.json, so it is outside this observer's
  # read-only contract even when an ownership record already exists.
  if [[ -e "${file%/*}/eval.json" || -L "${file%/*}/eval.json" ]]; then
    ntm_swarm::_err 'approval inspection does not support evaluation sessions'
    return 3
  fi
  config="${NTM_SWARM_SCRATCH_DIR}/ntm-config/config.toml"
  [[ -d "${config%/*}" && ! -L "${config%/*}" && -O "${config%/*}" &&
    -f "${config}" && -r "${config}" && ! -L "${config}" && -O "${config}" ]] || {
    ntm_swarm::_err 'approval inspection requires an existing private NTM config'
    return 3
  }
  ntm_swarm::_state private-dir --path "${NTM_SWARM_SCRATCH_DIR}" >/dev/null 2>&1 || {
    ntm_swarm::_err 'approval inspection scratch verification failed; diagnostic withheld'
    return 3
  }
  # Only this subshell changes the wrapper; sibling operations keep _ntm.
  ntm_swarm::_ntm() { ntm_swarm::_approval_inspect_ntm "$@"; }
  # Avoid the evaluator's status side effects even if eval.json appears after
  # the check above. This path is limited to ordinary recorded sessions.
  ntm_swarm::_status_json() { ntm_swarm::_ntm --config "$2" status "$1" --json; }
  record_before="$({ ntm_swarm::_sha256 <"${file}"; } 2>/dev/null)" || {
    ntm_swarm::_err 'approval inspection ownership record unavailable; diagnostic withheld'
    return 1
  }
  if ntm_swarm::_verify_live_session "${session}" "${pane}" "${file}" "${config}" >/dev/null 2>&1; then :; else
    rc=$?
    ntm_swarm::_err "approval inspection ownership verification failed (exit ${rc}; diagnostic withheld)"
    return "${rc}"
  fi
  agent="$(ntm_swarm::_state resolve --file "${file}" --identifier "${pane}" --field record 2>/dev/null)" || {
    ntm_swarm::_err 'approval inspection pane resolution failed; diagnostic withheld'
    return 3
  }
  pane_index="$(printf '%s\n' "${agent}" | jq -er --arg pane "${pane}" \
    'select(.present == true and .pane_id == $pane and (.pane_started_at | type == "string") and .pane_started_at != "")
     | .pane_index | select((type == "number" and . >= 0 and . == floor) or
                            (type == "string" and test("^[0-9]+$"))) | tostring')" || return 3
  provider="$(printf '%s\n' "${agent}" | jq -er '
    .type | if . == "claude" then "claude"
            elif . == "codex" then "codex"
            elif . == "agy" or . == "agyx" or . == "antigravity" then "agy"
            elif . == "copilot" or . == "cop" then "copilot"
            else empty end')" || {
    ntm_swarm::_err 'approval inspection provider is unsupported'
    return 3
  }
  before="$(ntm_swarm::_tmux display-message -p -t "${pane}" \
    '#{session_id}|#{session_name}|#{pane_id}|#{pane_pid}|#{pane_dead}|#{pane_current_command}' 2>/dev/null)" || {
    ntm_swarm::_err 'approval inspection pane identity unavailable; diagnostic withheld'
    return 3
  }
  [[ "${before}" != *$'\n'* ]] || {
    ntm_swarm::_err 'approval inspection pane identity is ambiguous'
    return 3
  }
  IFS='|' read -r session_id session_name pane_id pane_pid pane_dead command extra <<<"${before}"
  [[ "${session_id}" =~ ^\$[0-9]+$ && "${session_name}" == "${session}" && "${pane_id}" == "${pane}" &&
    "${pane_pid}" =~ ^[1-9][0-9]*$ && "${pane_dead}" == 0 &&
    "${command}" =~ ^[A-Za-z0-9._+-]+$ && -z "${extra:-}" &&
    ! "${command}" =~ ${NTM_SWARM_SHELL_RE} ]] || {
    ntm_swarm::_err 'approval inspection cannot prove a live owned provider pane'
    return 3
  }
  height="$(ntm_swarm::_tmux display-message -p -t "${pane}" '#{pane_height}' 2>/dev/null)" || {
    ntm_swarm::_err 'approval inspection pane height unavailable; diagnostic withheld'
    return 3
  }
  [[ "${height}" =~ ^[1-9][0-9]{0,3}$ ]] || {
    ntm_swarm::_err 'approval inspection pane height is invalid'
    return 3
  }
  lines=60
  ((height <= lines)) || lines="${height}"
  screen="$(ntm_swarm::_approval_inspect_screen "${session}" "${pane}" "${pane_index}" "${config}" "${pane_pid}" "${lines}")" \
    || return 1
  after="$(ntm_swarm::_tmux display-message -p -t "${pane}" \
    '#{session_id}|#{session_name}|#{pane_id}|#{pane_pid}|#{pane_dead}|#{pane_current_command}' 2>/dev/null)" || {
    ntm_swarm::_err 'approval inspection pane identity unavailable; diagnostic withheld'
    return 3
  }
  [[ "${before}" == "${after}" ]] || {
    ntm_swarm::_err 'approval inspection pane identity changed during observation'
    return 3
  }
  height_after="$(ntm_swarm::_tmux display-message -p -t "${pane}" '#{pane_height}' 2>/dev/null)" || {
    ntm_swarm::_err 'approval inspection pane height unavailable; diagnostic withheld'
    return 3
  }
  [[ "${height}" == "${height_after}" ]] || {
    ntm_swarm::_err 'approval inspection pane height changed during observation'
    return 3
  }
  if ntm_swarm::_verify_live_session "${session}" "${pane}" "${file}" "${config}" >/dev/null 2>&1; then :; else
    rc=$?
    ntm_swarm::_err "approval inspection ownership verification failed (exit ${rc}; diagnostic withheld)"
    return "${rc}"
  fi
  record_after="$({ ntm_swarm::_sha256 <"${file}"; } 2>/dev/null)" || {
    ntm_swarm::_err 'approval inspection ownership record unavailable; diagnostic withheld'
    return 1
  }
  [[ "${record_before}" == "${record_after}" ]] || {
    ntm_swarm::_err 'approval inspection ownership changed during observation'
    return 3
  }
  cue="$(ntm_swarm::_approval_in "${screen}" "${provider}")" || return 1
  if [[ -n "${cue}" ]]; then
    state=possible
  elif ntm_swarm::_modal_screen_active "${screen}" || ntm_swarm::_screen_working "${screen}"; then
    state=unknown
  else
    # A bare provider input marker suggests no visible approval cue. Other
    # screens stay unknown; this is not a proof that no dialog exists.
    tail_block="$(printf '%s\n' "${screen}" | awk 'NF' | tail -n 1)"
    case "${provider}" in
      codex)
        printf '%s\n' "${tail_block}" \
          | grep -Eq '^[[:space:]]*(›|>)([[:space:]]*|[[:space:]]+Ask Codex to do anything[[:space:]]*)$' \
          && state=none
        ;;
      claude | copilot)
        printf '%s\n' "${tail_block}" | grep -Eq '^[[:space:]]*(❯|>)[[:space:]]*$' && state=none
        ;;
      agy)
        printf '%s\n' "${tail_block}" | grep -Eq '^[[:space:]]*>[[:space:]]*$' && state=none
        ;;
    esac
  fi
  jq -nc --arg session "${session}" --arg pane "${pane}" --arg provider "${provider}" --arg state "${state}" \
    '{session:$session,pane:$pane,provider:$provider,state:$state,request_verified:false}'
)

# ntm_swarm::_approval_fix CLI — how to stop a CLI's approval prompts from
# repeating, using the options the CLI's own dialog offers.
ntm_swarm::_approval_fix() {
  if [[ "${2:-shared}" == native ]]; then
    printf 'the user answers this dialog in the pane; %s\n' "$(ntm_swarm::_lifecycle_hint native '')"
    return 0
  fi
  case "${1:-}" in
    claude) printf 'the user answers it in the pane; to stop repeats choose "Yes, and don'"'"'t ask again", add a permissions.allow rule in .claude/settings.json and recover the pane, or spawn the lane with --mode auto (edits covers file edits only)\n' ;;
    codex) printf 'the user answers it in the pane; to stop repeats choose "Yes, and don'"'"'t ask again for this command", or spawn the lane with --mode auto (Codex edits asks like default)\n' ;;
    agy) printf 'the user answers it in the pane; to stop repeats choose "Yes, and always allow", or spawn the lane with --mode auto (edits covers file edits only)\n' ;;
    copilot) printf 'the user answers it in the pane; to stop repeats choose "Yes, and approve ... for the rest of the running session", or spawn the lane with --mode auto (edits covers file writes only)\n' ;;
    *) printf 'the user answers it in the pane, or approves that one dialog explicitly\n' ;;
  esac
}

# ntm_swarm::_menu_rows_active SCREEN_TEXT — succeed when one of the last 15
# non-blank lines is a numbered selection row ("❯ 1. Yes", "› 1. Yes, proceed"):
# every CLI dialog draws one, whatever its question says.
ntm_swarm::_menu_rows_active() {
  printf '%s\n' "${1:-}" | awk 'NF' | tail -n 15 | grep -Eq '^[[:space:]]*(❯|›)[[:space:]]*[0-9]+\.'
}

# ntm_swarm::_trust_screen_panes SESSION FILE CONFIG — print each recorded pane
# whose fresh screen shows an active folder-trust screen. A pane that cannot be
# read is skipped. Read-only; never fails.
ntm_swarm::_trust_screen_panes() {
  local session="$1" file="$2" config="$3" pane pane_index screen
  while IFS=$'\t' read -r pane pane_index; do
    [[ "${pane}" =~ ^%[0-9]+$ ]] || continue
    screen="$(ntm_swarm::_detect_screen_text "${session}" "${pane}" "${pane_index}" "${config}")" || continue
    if ntm_swarm::_trust_screen_active "${screen}"; then
      printf '%s\n' "${pane}"
    fi
  done <<<"$(jq -r '(.agents // {}) | to_entries[]
    | [(.value.pane_id // ""), ((.value.pane_index // "") | tostring)] | @tsv' "${file}" 2>/dev/null)"
  return 0
}

# ntm_swarm::_warn_trust_screens SESSION FILE CONFIG — warn (stderr) for each
# pane that shows a folder-trust screen. Never fails.
ntm_swarm::_warn_trust_screens() {
  local pane
  while IFS= read -r pane; do
    [[ -n "${pane}" ]] || continue
    printf 'ntm_swarm: warning: pane %s shows a folder-trust screen; send refuses it. Run: ntm-swarm.sh trust --dry-run, then --confirm PLAN, and respawn; or accept it in the pane\n' \
      "${pane}" >&2
  done <<<"$(ntm_swarm::_trust_screen_panes "$@")"
  return 0
}

# ntm_swarm::_hook_sources — print a JSON list of the project hook sources
# under the repository root, each with its SHA-256 (names and digests only).
# A source or its directory that is a symbolic link is refused (return 4):
# the plan could not bind what the trust answer enables.
ntm_swarm::_hook_sources() {
  local hooks='[]' source path dir digest
  # The constant is a space-separated list of relative paths.
  # shellcheck disable=SC2086
  for source in ${NTM_SWARM_ANSWER_HOOK_SOURCES}; do
    path="${NTM_SWARM_REPO_ROOT}/${source}"
    dir="${path%/*}"
    if [[ -L "${dir}" || -L "${path}" ]]; then
      ntm_swarm::_err "project hook source ${source} is a symbolic link; nothing was answered"
      return 4
    fi
    [[ -f "${path}" ]] || continue
    digest="$(ntm_swarm::_sha256 <"${path}")" || return 1
    hooks="$(printf '%s\n' "${hooks}" | jq -c --arg s "${source}" --arg h "${digest}" \
      '. + [{source: $s, sha256: $h}]')" || return 1
  done
  printf '%s\n' "${hooks}"
}

# ntm_swarm::_answer_plan — print the plan token: the SHA-256 of the canonical
# JSON of session, pane, pane index, pane generation, the classified dialog
# (class, options with labels and selection), scope, choice, hook sources, and
# the digest of the active dialog text. Args: SESSION PANE PANE_INDEX
# GENERATION DIALOG_JSON SCOPE CHOICE HOOKS_JSON BLOCK_SHA256.
ntm_swarm::_answer_plan() {
  local session="$1" pane="$2" pane_index="$3" generation="$4" dialog="$5" scope="$6" choice="$7" hooks="$8"
  local block="$9"
  jq -nc -S --arg session "${session}" --arg pane "${pane}" --arg idx "${pane_index}" --arg gen "${generation}" \
    --argjson dialog "${dialog}" --arg scope "${scope}" --arg choice "${choice}" --argjson hooks "${hooks}" \
    --arg block "${block}" \
    '{session: $session, pane: $pane, pane_index: $idx, generation: $gen, classification: $dialog.classification,
      options: [$dialog.options[] | {number, label, selected}], scope: (if $scope == "" then null else $scope end),
      choice: $choice, hooks: $hooks, dialog_block_sha256: $block}' | ntm_swarm::_sha256
}

# ntm_swarm::_answers_dir — the private per-session directory for answer
# locks, applying records, and holds, next to the ownership record. Arg: FILE.
ntm_swarm::_answers_dir() {
  local dir="${1%/*}/answers"
  (umask 077 && mkdir -p -- "${dir}") || return 1
  printf '%s\n' "${dir}"
}

# ntm_swarm::_pid_link — print the pid a lock or marker link names, or nothing
# when the path is not a link to a pid. Arg: PATH.
ntm_swarm::_pid_link() {
  local target
  target="$(readlink "$1" 2>/dev/null)" || return 1
  [[ "${target}" =~ ^[0-9]+$ ]] || return 1
  printf '%s\n' "${target}"
}

# ntm_swarm::_take_pid_link — create PATH as a link to this pid in one step.
# Fails when PATH exists in any form: ln puts a link inside a directory at
# PATH instead of failing, so the result is read back and a stray link is
# removed again. Arg: PATH.
ntm_swarm::_take_pid_link() {
  local path="$1"
  ln -s -n "$$" "${path}" 2>/dev/null || return 1
  [[ "$(ntm_swarm::_pid_link "${path}")" == "$$" ]] && return 0
  rm -f "${path}/$$"
  return 1
}

# ntm_swarm::_answer_lock — take the per-pane lock: a symbolic link whose
# target is the owner pid, created in one atomic step, so no caller ever sees
# a lock without its owner. A lock that is not a pid link is never stolen.
# A lock whose owner is gone is replaced only by the holder of the recovery
# marker (a second pid link, taken in one step); the holder re-reads the lock
# before replacing it, so two recoverers never both take the lock and a live
# newcomer is never evicted. Nothing moves or unlinks a marker or a lock but
# its own creator: a marker whose holder is gone, or that names no pid, fails
# closed (75) until the operator removes it after checking that no answer
# runs on the pane. Returns 75 while another answer holds the pane. Arg: LOCK.
ntm_swarm::_answer_lock() {
  local lock="$1" owner marker holder
  if ntm_swarm::_take_pid_link "${lock}"; then
    return 0
  fi
  if ! owner="$(ntm_swarm::_pid_link "${lock}")"; then
    ntm_swarm::_err "another answer holds this pane's lock; retry later"
    return 75
  fi
  if kill -0 "${owner}" 2>/dev/null; then
    ntm_swarm::_err "another answer is running on this pane (pid ${owner}); retry later"
    return 75
  fi
  marker="${lock}.recover"
  if ! ntm_swarm::_take_pid_link "${marker}"; then
    if holder="$(ntm_swarm::_pid_link "${marker}")" && kill -0 "${holder}" 2>/dev/null; then
      ntm_swarm::_err "another answer is recovering this pane's lock; retry later"
    else
      ntm_swarm::_err "a stale recovery marker ${marker} blocks this pane's lock; remove it by hand after checking that no answer runs on the pane"
    fi
    return 75
  fi
  if [[ "$(ntm_swarm::_pid_link "${lock}")" != "${owner}" ]] || kill -0 "${owner}" 2>/dev/null; then
    ntm_swarm::_release_pid_link "${marker}"
    ntm_swarm::_err "another answer took this pane's lock; retry later"
    return 75
  fi
  rm -f "${lock}"
  if ! ntm_swarm::_take_pid_link "${lock}"; then
    ntm_swarm::_release_pid_link "${marker}"
    ntm_swarm::_err "another answer took this pane's lock; retry later"
    return 75
  fi
  ntm_swarm::_release_pid_link "${marker}"
}

# ntm_swarm::_release_pid_link — remove PATH only while it is this process's
# own pid link; a link another process holds is left alone. Arg: PATH.
ntm_swarm::_release_pid_link() {
  if [[ "$(ntm_swarm::_pid_link "$1")" == "$$" ]]; then
    rm -f "$1"
  fi
  return 0
}

# ntm_swarm::_append_answer_event — append one event line (labels and
# verdicts only, never screen text) to answers.ndjson next to the ownership
# record. Args: FILE EVENT_JSON; ts and run_id are added.
ntm_swarm::_append_answer_event() {
  local file="$1" event="$2"
  local events="${file%/*}/answers.ndjson"
  local state run_id ts line
  state="$(ntm_swarm::_state record-state --file "${file}")" || return 1
  read -r run_id _ <<<"${state}"
  ts="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
  line="$(printf '%s\n' "${event}" | jq -c --arg ts "${ts}" --arg run_id "${run_id}" \
    '{ts: $ts, run_id: $run_id} + .')" || return 1
  (umask 077 && printf '%s\n' "${line}" >>"${events}")
}

# ntm_swarm::answer_dialog — answer one consented dialog or screen-only modal
# in an owned pane (via ntm --robot-answer-dialog for NTM-classified dialogs or
# confined per-pane keys for screen-only surveys, update modals, and approvals).
# Args: SESSION PANE CHOICE EXPECT_LABEL DRY_RUN(0|1) CONFIRM. Ownership is
# proven exactly as send proves it. The dry run prints the plan token; a real
# answer needs --confirm with that token and refuses when fresh classification,
# scope, or hook sources give another one. Runs under a per-pane lock with an
# applying record; an unconfirmed outcome or failed re-read holds the pane until
# a fresh classification shows no dialog.
# Exit: 0 answered or dry run; 1 NTM refused before acting; 3 ownership unproven
# or path mismatch; 4 policy refused before answering; 6 outcome unknown or pane
# held; 9 stale plan; 64 usage; 75 another answer holds the pane lock.
ntm_swarm::answer_dialog() {
  local session pane choice expect dry_run confirm file config pane_index generation answers lock rc=0
  session="$(ntm_swarm::canonical_session "${1:-}")" || return
  pane="${2:-}"
  choice="${3:-}"
  expect="${4:-}"
  dry_run="${5:-0}"
  confirm="${6:-}"
  if [[ ! "${pane}" =~ ^%[0-9]+$ ]]; then
    ntm_swarm::_err "answer requires a canonical recorded pane id (%N)"
    return 64
  fi
  if [[ ! "${choice}" =~ ${NTM_SWARM_ANSWER_CHOICE_RE} ]]; then
    ntm_swarm::_err "invalid --choice (use option-K, approve, decline, or dismiss): ${choice}"
    return 64
  fi
  if [[ -n "${expect}" && "${choice}" != option-* ]]; then
    ntm_swarm::_err "--expect-label applies to option-K only"
    return 64
  fi
  if ((dry_run == 1)) && [[ -n "${confirm}" ]]; then
    ntm_swarm::_err "answer takes --dry-run or --confirm PLAN, not both"
    return 64
  fi
  if ((dry_run != 1)) && [[ ! "${confirm}" =~ ^[0-9a-f]{64}$ ]]; then
    ntm_swarm::_err "answer requires --dry-run, or --confirm PLAN with the token the dry run printed"
    return 64
  fi
  ntm_swarm::_require_jq || return 1
  file="$(ntm_swarm::ownership_file "${session}")" || return
  config="$(ntm_swarm::ensure_config)" || return 1
  ntm_swarm::_verify_live_session "${session}" "${pane}" "${file}" "${config}" >/dev/null || return
  pane_index="$(ntm_swarm::_state resolve --file "${file}" --table "$(agent_identity::table)" \
    --identifier "${pane}" --field pane_index)" || return
  generation="$(ntm_swarm::_state resolve --file "${file}" --table "$(agent_identity::table)" \
    --identifier "${pane}" --field pane_started_at)" || return
  answers="$(ntm_swarm::_answers_dir "${file}")" || return 1
  lock="${answers}/pane-${pane#%}.lock"
  ntm_swarm::_answer_lock "${lock}" || return
  ntm_swarm::_answer_locked "${session}" "${pane}" "${choice}" "${expect}" "${dry_run}" "${confirm}" \
    "${file}" "${config}" "${pane_index}" "${generation}" "${answers}" || rc=$?
  ntm_swarm::_release_pid_link "${lock}"
  return "${rc}"
}

# ntm_swarm::_answer_survey — dismiss Agy's feedback survey on an owned pane:
# the one key Skip (0), never a rating. Same gate as every answer: the dry run
# prints a plan bound to the pane, its generation, and the survey's screen
# block; --confirm must repeat it. Re-reads the pane and records the outcome
# in answers.ndjson. Args: SESSION PANE PANE_INDEX GENERATION DRY_RUN CONFIRM
# FILE CONFIG SCREEN. Exit: 0 dismissed or dry run; 6 the survey is still
# shown; 9 stale plan; 1 the key could not be sent.
ntm_swarm::_answer_survey() {
  local session="$1" pane="$2" pane_index="$3" generation="$4" dry_run="$5" confirm="$6" file="$7"
  local config="$8" screen="$9" applying="${10}" hold="${11}" block hooks plan after outcome
  block="$(printf '%s\n' "${screen}" | awk 'NF' | ntm_swarm::_sha256)" || return 1
  hooks="$(ntm_swarm::_hook_sources)" || return
  plan="$(jq -nc -S --arg session "${session}" --arg pane "${pane}" --arg idx "${pane_index}" --arg gen "${generation}" \
    --argjson hooks "${hooks}" --arg block "${block}" '{session: $session, pane: $pane, pane_index: $idx, generation: $gen,
      classification: "feedback_survey", choice: "dismiss", key: "0", hooks: $hooks, dialog_block_sha256: $block}' | ntm_swarm::_sha256)" || return 1
  if ((dry_run == 1)); then
    jq -nc --arg session "${session}" --arg pane "${pane}" --arg idx "${pane_index}" --arg gen "${generation}" \
      --argjson hooks "${hooks}" --arg plan "${plan}" --arg block "${block}" '{dry_run: true, session: $session, pane: $pane,
        pane_index: $idx, generation: $gen, dialog: {classification: "feedback_survey", source: "screen"}, choice: "dismiss",
        label: "Skip", hooks: $hooks, dialog_block_sha256: $block, plan: $plan, argv: ["tmux", "send-keys", "-t", $pane, "0"]}'
    return 0
  fi
  if [[ "${confirm}" != "${plan}" ]]; then
    ntm_swarm::_err "the plan token does not match the fresh survey on pane ${pane}; run --dry-run again, nothing was answered"; return 9
  fi
  if ! (umask 077 && jq -nc --arg session "${session}" --arg pane "${pane}" --arg idx "${pane_index}" --arg plan "${plan}" \
    --arg block "${block}" --arg pid "$$" '{session: $session, pane: $pane, pane_index: $idx, plan: $plan,
      classification: "feedback_survey", source: "screen", choice: "dismiss", label: "Skip", dialog_block_sha256: $block, pid: ($pid | tonumber)}' >"${applying}"); then
    ntm_swarm::_err "could not write the applying record for pane ${pane}; nothing was answered"; return 1
  fi
  outcome=unknown
  if ntm_swarm::_tmux send-keys -t "${pane}" 0; then
    sleep "${NTM_SWARM_SURVEY_SETTLE:-1}"
    if after="$(ntm_swarm::_screen_text "${session}" "${pane}" "${pane_index}" "${config}")"; then
      if ntm_swarm::_survey_screen_active "${after}"; then outcome=still_shown; else outcome=dismissed; fi
    fi
  else
    ntm_swarm::_err "could not send Skip (0) to pane ${pane}; the outcome is unknown and the pane is held"
  fi
  if [[ "${outcome}" == dismissed ]]; then rm -f -- "${applying}"; else mv -f -- "${applying}" "${hold}" || ntm_swarm::_err "could not record the hold for pane ${pane}"; fi
  ntm_swarm::_append_answer_event "${file}" "$(jq -nc --arg session "${session}" --arg pane "${pane}" --arg plan "${plan}" --arg outcome "${outcome}" \
    '{event: "survey_dismiss", session: $session, pane: $pane, plan: $plan, classification: "feedback_survey", choice: "dismiss", outcome: $outcome}')" \
    || ntm_swarm::_err "the survey dismissal on pane ${pane} was not recorded in answers.ndjson"
  jq -nc --arg pane "${pane}" --arg outcome "${outcome}" '{pane: $pane, classification: "feedback_survey", choice: "dismiss", outcome: $outcome}'
  if [[ "${outcome}" != dismissed ]]; then ntm_swarm::_err "pane ${pane} survey outcome is ${outcome} after Skip; the pane is held"; return 6; fi
}

# ntm_swarm::_answer_screen_modal — answer a screen-classified modal (Codex
# Update available dismissal or screen-only consented single-step approval)
# under strict _screen_text, scope + hooks plan, and applying/hold contract.
ntm_swarm::_answer_screen_modal() {
  local session="$1" pane="$2" pane_index="$3" generation="$4" dry_run="$5" confirm="$6" file="$7"
  local config="$8" screen="$9" modal_cls="${10}" modal_choice="${11}" send_key="${12}" modal_label="${13}"
  local modal_scope="${14}" applying="${15}" hold="${16}" block hooks plan after outcome after_spec="" after_rc=0
  block="$(printf '%s\n' "${screen}" | awk 'NF' | ntm_swarm::_sha256)" || return 1
  hooks="$(ntm_swarm::_hook_sources)" || return
  plan="$(jq -nc -S --arg session "${session}" --arg pane "${pane}" --arg idx "${pane_index}" --arg gen "${generation}" \
    --arg cls "${modal_cls}" --arg scope "${modal_scope}" --arg choice "${modal_choice}" --arg key "${send_key}" \
    --argjson hooks "${hooks}" --arg block "${block}" '{session: $session, pane: $pane, pane_index: $idx, generation: $gen,
      classification: $cls, scope: (if $scope == "" then null else $scope end), choice: $choice, key: $key, hooks: $hooks, dialog_block_sha256: $block}' | ntm_swarm::_sha256)" || return 1
  if ((dry_run == 1)); then
    jq -nc --arg session "${session}" --arg pane "${pane}" --arg idx "${pane_index}" --arg gen "${generation}" \
      --arg cls "${modal_cls}" --arg scope "${modal_scope}" --arg choice "${modal_choice}" --arg label "${modal_label}" \
      --arg key "${send_key}" --argjson hooks "${hooks}" --arg plan "${plan}" --arg block "${block}" \
      '{dry_run: true, session: $session, pane: $pane, pane_index: $idx, generation: $gen, dialog: {classification: $cls, source: "screen"},
        scope: (if $scope == "" then null else $scope end), hooks: $hooks, choice: $choice, label: $label, dialog_block_sha256: $block,
        plan: $plan, argv: ["tmux", "send-keys", "-t", $pane, $key]}'
    return 0
  fi
  if [[ "${confirm}" != "${plan}" ]]; then
    ntm_swarm::_err "the plan token does not match the fresh ${modal_cls}, scope, or hook sources on pane ${pane}; run --dry-run again, nothing was answered"; return 9
  fi
  if ! (umask 077 && jq -nc --arg session "${session}" --arg pane "${pane}" --arg idx "${pane_index}" --arg plan "${plan}" \
    --arg cls "${modal_cls}" --arg choice "${modal_choice}" --arg label "${modal_label}" --arg block "${block}" --arg pid "$$" \
    '{session: $session, pane: $pane, pane_index: $idx, plan: $plan, classification: $cls, source: "screen",
      choice: $choice, label: $label, dialog_block_sha256: $block, pid: ($pid | tonumber)}' >"${applying}"); then
    ntm_swarm::_err "could not write the applying record for pane ${pane}; nothing was answered"; return 1
  fi
  outcome=unknown
  if ntm_swarm::_tmux send-keys -t "${pane}" "${send_key}"; then
    sleep "${NTM_SWARM_SURVEY_SETTLE:-1}"
    if after="$(ntm_swarm::_screen_text "${session}" "${pane}" "${pane_index}" "${config}")"; then
      after_rc=0; after_spec="$(ntm_swarm::_screen_approve_spec "${after}" 2>/dev/null)" || after_rc=$?
      if [[ "${modal_cls}" == "update_modal" ]] && ntm_swarm::_update_screen_active "${after}"; then
        outcome=still_shown
      elif [[ "${modal_choice}" == "approve" ]] && { { ((after_rc == 0)) && [[ "${after_spec%%$'\t'*}" == "${modal_cls}" ]]; } || ((after_rc == 3)) \
        || { [[ "${modal_cls}" == "folder_trust" ]] && ntm_swarm::_trust_screen_active "${after}"; } \
        || { [[ "${modal_cls}" != "folder_trust" ]] && ntm_swarm::_modal_screen_active "${after}"; }; }; then
        outcome=still_shown
      else
        outcome=resolved
      fi
    fi
  else
    ntm_swarm::_err "could not send ${send_key} to pane ${pane}; the outcome is unknown and the pane is held"
  fi
  if [[ "${outcome}" == resolved ]]; then rm -f -- "${applying}"; else mv -f -- "${applying}" "${hold}" || ntm_swarm::_err "could not record the hold for pane ${pane}"; fi
  ntm_swarm::_append_answer_event "${file}" "$(jq -nc --arg session "${session}" --arg pane "${pane}" --arg plan "${plan}" \
    --arg cls "${modal_cls}" --arg choice "${modal_choice}" --arg outcome "${outcome}" \
    '{event: "screen_modal_answer", session: $session, pane: $pane, plan: $plan, classification: $cls, choice: $choice, outcome: $outcome}')" \
    || ntm_swarm::_err "the ${modal_cls} answer on pane ${pane} was not recorded in answers.ndjson"
  jq -nc --arg pane "${pane}" --arg cls "${modal_cls}" --arg choice "${modal_choice}" --arg outcome "${outcome}" \
    '{pane: $pane, classification: $cls, choice: $choice, outcome: $outcome}'
  if [[ "${outcome}" != resolved ]]; then ntm_swarm::_err "pane ${pane} ${modal_cls} outcome is ${outcome} after ${send_key}; the pane is held"; return 6; fi
}

# ntm_swarm::_answer_locked — the answer flow under the pane lock; see
# ntm_swarm::answer_dialog for the contract. Args: SESSION PANE CHOICE
# EXPECT_LABEL DRY_RUN CONFIRM FILE CONFIG PANE_INDEX GENERATION ANSWERS_DIR.
ntm_swarm::_answer_locked() {
  local session="$1" pane="$2" choice="$3" expect="$4" dry_run="$5" confirm="$6" file="$7" config="$8"
  local pane_index="$9" generation="${10}" answers="${11}"
  local slot hold applying before after class input_mode options label ntm_choice screen="" scope physical hooks plan held_plan
  local scope_json block_sha piece i bridged approve_spec modal_cls send_key modal_label modal_scope spec_rc hold_rec held_src held_blk hspec_rc
  local -a candidates=()
  local answer_json answer_rc verdict answered=null ntm_ok=false rc=0
  slot="pane-${pane#%}"; hold="${answers}/${slot}.hold"; applying="${answers}/${slot}.applying"
  if ! before="$(ntm_swarm::_classify_dialog "${session}" "${pane}" "${pane_index}" "${config}")"; then
    ntm_swarm::_err "could not classify the dialog on pane ${pane}; nothing was answered"; return 4
  fi
  class="$(printf '%s\n' "${before}" | jq -r '.classification // ""')" || return 1; input_mode="$(printf '%s\n' "${before}" | jq -r '.input_mode // ""')" || input_mode=""
  if [[ -e "${hold}" || -e "${applying}" ]]; then
    hold_rec="${hold}"; [[ -e "${hold_rec}" ]] || hold_rec="${applying}"
    held_src="$(jq -r '.source // ""' "${hold_rec}" 2>/dev/null)" || held_src=""
    held_blk="$(jq -r '.dialog_block_sha256 // ""' "${hold_rec}" 2>/dev/null)" || held_blk=""
    if [[ -n "${class}" ]]; then
      ntm_swarm::_err "pane ${pane} is held by an earlier answer whose outcome is unknown; resolve the dialog in the pane, then retry"; return 6
    fi
    if [[ "${held_src}" == "screen" ]]; then
      hspec_rc=0; screen="$(ntm_swarm::_screen_text "${session}" "${pane}" "${pane_index}" "${config}")" || hspec_rc=99
      if ((hspec_rc == 0)); then ntm_swarm::_screen_approve_spec "${screen}" >/dev/null 2>&1 || hspec_rc=$?; fi
      if ((hspec_rc != 1)) || ntm_swarm::_survey_screen_active "${screen}" || ntm_swarm::_update_screen_active "${screen}" \
        || ntm_swarm::_trust_screen_active "${screen}" || ntm_swarm::_modal_screen_active "${screen}" \
        || { [[ -n "${held_blk}" ]] && [[ "$(printf '%s\n' "${screen}" | awk 'NF' | ntm_swarm::_sha256)" == "${held_blk}" ]]; }; then
        ntm_swarm::_err "pane ${pane} is held by an earlier screen answer whose outcome is unknown; resolve the dialog in the pane, then retry"; return 6
      fi
    fi
    screen=""; held_plan="$(jq -r '.plan // ""' "${hold_rec}" 2>/dev/null)" || held_plan=""
    rm -f -- "${hold}" "${applying}"
    ntm_swarm::_append_answer_event "${file}" "$(jq -nc --arg session "${session}" --arg pane "${pane}" \
      --arg plan "${held_plan}" '{event: "hold_released", session: $session, pane: $pane,
        plan: (if $plan == "" then null else $plan end), reason: "no_dialog_on_fresh_read"}')" \
      || ntm_swarm::_err "the hold release on pane ${pane} was not recorded in answers.ndjson"
  fi
  if [[ ( "${class}" == "trust_prompt" || "${class}" == "folder_trust" ) && -z "${expect}" && ( "${choice}" == "dismiss" || "${choice}" == "approve" ) ]] && screen="$(ntm_swarm::_screen_text "${session}" "${pane}" "${pane_index}" "${config}" 2>/dev/null)" && [[ "$(ntm_swarm::_dialog_scope "${screen}" 2>/dev/null | jq -r '.found')" == "false" ]] && { { [[ "${choice}" == "dismiss" ]] && { ntm_swarm::_survey_screen_active "${screen}" || ntm_swarm::_update_screen_active "${screen}"; }; } || { [[ "${choice}" == "approve" ]] && approve_spec="$(ntm_swarm::_screen_approve_spec "${screen}" 2>/dev/null)" && [[ "${approve_spec%%$'\t'*}" != "folder_trust" ]]; }; }; then class=""; else screen=""; fi
  if [[ -z "${class}" ]]; then
    if [[ "${choice}" == dismiss ]] && { [[ -n "${screen}" ]] || screen="$(ntm_swarm::_screen_text "${session}" "${pane}" "${pane_index}" "${config}")"; }; then
      if ntm_swarm::_survey_screen_active "${screen}"; then
        ntm_swarm::_answer_survey "${session}" "${pane}" "${pane_index}" "${generation}" "${dry_run}" "${confirm}" "${file}" "${config}" "${screen}" "${applying}" "${hold}"; return
      elif ntm_swarm::_update_screen_active "${screen}"; then
        ntm_swarm::_answer_screen_modal "${session}" "${pane}" "${pane_index}" "${generation}" "${dry_run}" "${confirm}" "${file}" "${config}" "${screen}" "update_modal" "dismiss" "Escape" "Skip" "${NTM_SWARM_REPO_ROOT}" "${applying}" "${hold}"; return
      fi
    elif [[ "${choice}" == approve ]] && { [[ -n "${screen}" ]] || screen="$(ntm_swarm::_screen_text "${session}" "${pane}" "${pane_index}" "${config}")"; }; then
      spec_rc=0; approve_spec="$(ntm_swarm::_screen_approve_spec "${screen}")" || spec_rc=$?
      if ((spec_rc == 0)); then
        IFS=$'\t' read -r modal_cls send_key modal_label modal_scope <<<"${approve_spec}"
        ntm_swarm::_answer_screen_modal "${session}" "${pane}" "${pane_index}" "${generation}" "${dry_run}" "${confirm}" "${file}" "${config}" "${screen}" "${modal_cls}" "approve" "${send_key}" "${modal_label}" "${modal_scope}" "${applying}" "${hold}"; return
      elif ((spec_rc == 3)); then
        ntm_swarm::_err "the dialog on pane ${pane} names a folder outside this project's root; nothing was answered"; return 3
      fi
    fi
    ntm_swarm::_err "no dialog on pane ${pane}; nothing to answer"; return 4
  fi
  options="$(printf '%s\n' "${before}" | jq -c '.options')" || return 1
  if [[ "$(printf '%s\n' "${options}" | jq -r '[.[].number] | length - (unique | length)')" != 0 ]]; then
    ntm_swarm::_err "the dialog on pane ${pane} lists an option number more than once; nothing was answered"
    return 4
  fi
  label="$(ntm_swarm::_answer_policy "${class}" "${choice}" "${options}" "${expect}" "${input_mode}")" || return
  ntm_choice="${choice}"
  if [[ "${choice}" == "approve" ]]; then
    ntm_choice="$(ntm_swarm::_resolve_approve_option "${options}")" || return
  fi
  if ! screen="$(ntm_swarm::_screen_text "${session}" "${pane}" "${pane_index}" "${config}")"; then
    ntm_swarm::_err "could not read pane ${pane} to check the path the dialog names; nothing was answered"
    return 4
  fi
  if [[ "${class}" == "trust_prompt" || "${class}" == "folder_trust" ]]; then
    if ! scope_json="$(ntm_swarm::_dialog_scope "${screen}")"; then
      ntm_swarm::_err "could not read the dialog text of pane ${pane}; nothing was answered"
      return 4
    fi
    if [[ "$(printf '%s\n' "${scope_json}" | jq -r '.ambiguous')" == true ]]; then
      ntm_swarm::_err "the dialog on pane ${pane} names more than one folder; nothing was answered"
      return 3
    fi
    scope="$(printf '%s\n' "${scope_json}" | jq -r '.scope')" || return 1
    if [[ -z "${scope}" ]]; then
      if [[ "$(printf '%s\n' "${scope_json}" | jq -r '.unproven_start')" == true ]]; then
        ntm_swarm::_err "the newest dialog on pane ${pane} has no start line of its own, and an earlier dialog's folder is never used; nothing was answered"
        return 3
      fi
      ntm_swarm::_err "the dialog on pane ${pane} names no recognizable folder; nothing was answered"
      return 3
    fi
    candidates=("${scope}")
    while IFS= read -r piece; do
      [[ -n "${piece}" ]] || continue
      candidates+=("${candidates[${#candidates[@]} - 1]}${piece}")
    done <<<"$(printf '%s\n' "${scope_json}" | jq -r '.continuation[]')"
    physical=""
    for ((i = 0; i < ${#candidates[@]}; i++)); do
      physical="$(cd -P -- "${candidates[i]}" 2>/dev/null && pwd -P)" && break
      physical=""
    done
    if [[ -z "${physical}" || "${physical}" != "${NTM_SWARM_REPO_ROOT}" ]]; then
      ntm_swarm::_err "the dialog names '${scope}', not this project's root; nothing was answered"
      return 3
    fi
    bridged="$(printf '%s\n' "${scope_json}" | jq -r '.bridge | length')" || return 1
    if ((i < bridged)); then
      ntm_swarm::_err "pane ${pane} shows text between the dialog's start line and its question that is not part of the folder path; nothing was answered"
      return 3
    fi
    scope="${physical}"
    block_sha="$(printf '%s\n' "${scope_json}" | jq -r '.block' | ntm_swarm::_sha256)" || return 1
  else
    scope="${NTM_SWARM_REPO_ROOT}"
    block_sha="$(printf '%s\n' "${screen}" | awk 'NF' | ntm_swarm::_sha256)" || return 1
  fi
  hooks="$(ntm_swarm::_hook_sources)" || return
  plan="$(ntm_swarm::_answer_plan "${session}" "${pane}" "${pane_index}" "${generation}" "${before}" \
    "${scope}" "${choice}" "${hooks}" "${block_sha}")" || return 1
  if ((dry_run == 1)); then
    jq -nc --argjson dialog "${before}" --arg session "${session}" --arg pane "${pane}" --arg idx "${pane_index}" \
      --arg gen "${generation}" --arg scope "${scope}" --argjson hooks "${hooks}" --arg choice "${choice}" \
      --arg ntm_choice "${ntm_choice}" --arg label "${label}" --arg plan "${plan}" --arg config "${config}" --arg block "${block_sha}" \
      '{dry_run: true, session: $session, pane: $pane, pane_index: $idx, generation: $gen, dialog: $dialog,
        scope: $scope, dialog_block_sha256: $block, hooks: $hooks, choice: $choice, label: $label,
        plan: $plan, argv: ["ntm", "--config", $config, ("--robot-answer-dialog=" + $session),
                            ("--panes=" + $idx), ("--choice=" + $ntm_choice)]}'
    return 0
  fi
  if [[ "${confirm}" != "${plan}" ]]; then
    ntm_swarm::_err "the plan token does not match the fresh dialog, scope, or hook sources; run --dry-run again, nothing was answered"
    return 9
  fi
  if ! (umask 077 && jq -nc --arg session "${session}" --arg pane "${pane}" --arg idx "${pane_index}" \
    --arg plan "${plan}" --arg choice "${choice}" --arg label "${label}" --arg pid "$$" \
    '{session: $session, pane: $pane, pane_index: $idx, plan: $plan, choice: $choice, label: $label,
      pid: ($pid | tonumber)}' >"${applying}"); then
    ntm_swarm::_err "could not write the applying record for pane ${pane}; nothing was answered"
    return 1
  fi
  answer_rc=0
  answer_json="$(ntm_swarm::_ntm --config "${config}" "--robot-answer-dialog=${session}" \
    "--panes=${pane_index}" "--choice=${ntm_choice}")" || answer_rc=$?
  verdict="$(printf '%s\n' "${answer_json}" | jq -r \
    'if type != "object" then "unknown"
     elif (.applied == false or .answered == false) then "rejected"
     elif .success == true then "success"
     else "unknown" end' 2>/dev/null)" || verdict=unknown
  [[ -n "${verdict}" ]] || verdict=unknown
  # A call that exited non-zero or timed out may have acted unless NTM said it did not apply.
  if ((answer_rc != 0)) && [[ "${verdict}" != rejected ]]; then
    verdict=unknown
  fi
  after=null
  case "${verdict}" in
    rejected)
      answered=false
      rc=1
      ntm_swarm::_err "ntm refused the answer on pane ${pane} before acting"
      ;;
    success)
      ntm_ok=true
      if after="$(ntm_swarm::_classify_dialog "${session}" "${pane}" "${pane_index}" "${config}")"; then
        if printf '%s\n' "${after}" | jq -e --argjson before "${before}" \
          '(.classification == null) or (.classification != $before.classification)' >/dev/null; then
          answered=true
        else
          rc=6
          ntm_swarm::_err "ntm reported success but pane ${pane} still shows a ${class} dialog; the outcome is unknown and the pane is held"
        fi
      else
        after=null
        rc=6
        ntm_swarm::_err "the re-read after the answer failed; whether pane ${pane} was answered is unknown; the pane is held"
      fi
      ;;
    *)
      rc=6
      ntm_swarm::_err "ntm did not confirm the answer on pane ${pane} and may have acted; the pane is held"
      ;;
  esac
  if [[ "${answered}" == null ]]; then
    mv -f -- "${applying}" "${hold}" || ntm_swarm::_err "could not record the hold for pane ${pane}"
  else
    rm -f -- "${applying}"
  fi
  if ! ntm_swarm::_append_answer_event "${file}" "$(jq -nc --arg session "${session}" --arg pane "${pane}" \
    --arg idx "${pane_index}" --arg class "${class}" --arg choice "${choice}" --arg label "${label}" \
    --arg scope "${scope}" --arg plan "${plan}" --arg answered "${answered}" --arg ntm_ok "${ntm_ok}" \
    '{event: "dialog_answer", session: $session, pane: $pane, pane_index: $idx, classification: $class,
      choice: $choice, label: $label, scope: (if $scope == "" then null else $scope end), plan: $plan,
      ntm_success: ($ntm_ok == "true"),
      answered: (if $answered == "true" then true elif $answered == "false" then false else null end)}')"; then
    ntm_swarm::_err "the answer on pane ${pane} was not recorded in answers.ndjson"
  fi
  jq -nc --argjson before "${before}" --argjson after "${after}" --arg answered "${answered}" --arg plan "${plan}" \
    '{answered: (if $answered == "true" then true elif $answered == "false" then false else null end),
      plan: $plan, before: $before, after: $after}'
  return "${rc}"
}

# ntm_swarm::_duration VALUE — print VALUE as an NTM (Go) duration. A bare
# integer means seconds ("120" -> "120s"), because NTM rejects a duration
# without a unit. Exit 64 for anything other than digits with an optional
# s, m, or h suffix.
ntm_swarm::_duration() {
  local value="${1:-}"
  if [[ "${value}" =~ ^[0-9]+$ ]]; then
    printf '%ss\n' "${value}"
  elif [[ "${value}" =~ ^[0-9]+[smh]$ ]]; then
    printf '%s\n' "${value}"
  else
    ntm_swarm::_err "invalid timeout: ${value} (use seconds or a duration such as 90s, 5m, 1h)"
    return 64
  fi
}

# ntm_swarm::_duration_seconds DURATION — print a duration from _duration
# (Ns, Nm, or Nh) as whole seconds. Exit 64 for any other value.
ntm_swarm::_duration_seconds() {
  local value="${1:-}" n
  n="${value%[smh]}"
  if [[ ! "${n}" =~ ^[0-9]+$ || "${n}" == "${value}" ]]; then
    ntm_swarm::_err "invalid duration: ${value}"
    return 64
  fi
  n=$((10#${n}))
  case "${value}" in
    *h) printf '%s\n' "$((n * 3600))" ;;
    *m) printf '%s\n' "$((n * 60))" ;;
    *) printf '%s\n' "${n}" ;;
  esac
}

# ntm_swarm::wait_pane SESSION PANE [TIMEOUT] — finite wait for pane completion.
# NTM 1.36-1.38 keep calling idle Agy and Codex panes working, so NTM is asked
# in slices of NTM_SWARM_WAIT_SLICE seconds (default 30). After each slice NTM
# did not finish, a %N pane whose screen send's _screen_settled_idle proves at
# rest (no dialog, unchanged at the input prompt, no working cue) counts as
# complete. A timeout that fits one slice goes to NTM unchanged. The whole wait
# ends by TIMEOUT (plus at most one settle read); then the pane is captured and
# NTM's last exit code is returned.
ntm_swarm::wait_pane() {
  local session pane timeout total slice step step_s left deadline config rc=1 capture lines
  local file pane_index="" resolved=0
  session="$(ntm_swarm::canonical_session "${1:-}")" || return
  pane="${2:-}"
  ntm_swarm::_validate_pane "${pane}" || return
  timeout="$(ntm_swarm::_duration "${3:-${NTM_SWARM_LANE_TIMEOUT:-300s}}")" || return
  total="$(ntm_swarm::_duration_seconds "${timeout}")" || return
  slice="${NTM_SWARM_WAIT_SLICE:-30}"
  [[ "${slice}" =~ ^[1-9][0-9]*$ ]] || slice=30
  config="$(ntm_swarm::ensure_config)" || return 1
  deadline=$((SECONDS + total))
  left="${total}"
  while :; do
    if ((left > slice)); then
      step="${slice}s" step_s="${slice}"
    elif ((left == total)); then
      step="${timeout}" step_s="${total}"
    else
      step="${left}s" step_s="${left}"
    fi
    if ntm_swarm::_ntm --config "${config}" --robot-wait="${session}" \
      --panes="${pane}" \
      --wait-until=complete \
      --timeout="${step}"; then
      return 0
    else
      rc=$?
    fi
    left=$((left - step_s))
    # Only a canonical pane id can be matched to one tail and dialog entry.
    if [[ "${pane}" =~ ^%[0-9]+$ ]]; then
      if ((resolved == 0)); then
        # The recorded index (when an ownership record names this pane) lets
        # the helper read older NTM reply shapes too; without it they fail closed.
        resolved=1
        file="$(ntm_swarm::ownership_file "${session}")" || return
        if [[ -f "${file}" ]]; then
          pane_index="$(ntm_swarm::_state resolve --file "${file}" --table "$(agent_identity::table)" \
            --identifier "${pane}" --field pane_index 2>/dev/null)" || pane_index=""
        fi
      fi
      if ntm_swarm::_screen_settled_idle "${session}" "${pane}" "${pane_index}" "${config}"; then
        printf 'ntm_swarm: warning: ntm reports pane %s as working, but its screen is unchanged at the input prompt with no dialog or working cue; counting it as complete\n' \
          "${pane}" >&2
        return 0
      fi
    fi
    # Settle reads and NTM overhead count against the timeout as well.
    if ((deadline - SECONDS < left)); then left=$((deadline - SECONDS)); fi
    ((left > 0)) || break
  done
  lines="${NTM_SWARM_TIMEOUT_CAPTURE_LINES:-80}"
  if [[ ! "${lines}" =~ ^[1-9][0-9]*$ ]]; then lines=80; fi
  capture="$(ntm_swarm::_ntm --config "${config}" --robot-tail="${session}" \
    --panes="${pane}" --lines="${lines}")" || capture=""
  ntm_swarm::_err "timed out waiting for pane ${pane}; pane capture follows"
  if [[ -n "${capture}" ]]; then printf '%s\n' "${capture}" >&2; fi
  return "${rc}"
}

# ntm_swarm::tail_pane — read the output tail of one pane: the last LINES lines.
# NTM 1.38 returns the whole visible pane whatever --lines says, so the reply's
# lines arrays are cut to LINES here (truncated becomes true when lines were
# dropped). A reply jq cannot read prints unchanged.
ntm_swarm::tail_pane() {
  local session pane lines config reply
  session="$(ntm_swarm::canonical_session "${1:-}")" || return
  pane="${2:-}"
  lines="${3:-80}"
  ntm_swarm::_validate_pane "${pane}" || return
  if [[ ! "${lines}" =~ ^[0-9]+$ ]]; then
    ntm_swarm::_err "invalid line count: ${lines}"
    return 64
  fi
  config="$(ntm_swarm::ensure_config)" || return 1
  reply="$(ntm_swarm::_ntm --config "${config}" --robot-tail="${session}" \
    --panes="${pane}" \
    --lines="${lines}")" || return
  printf '%s\n' "${reply}" | jq -c --argjson n "${lines}" '
    def cut: if (.lines | type) == "array" and (.lines | length) > $n
      then .lines = (if $n == 0 then [] else .lines[-$n:] end) | .truncated = true else . end;
    if (.panes | type) == "object" then .panes |= map_values(if type == "object" then cut else . end)
    elif (.panes | type) == "array" then .panes |= map(if type == "object" then cut else . end)
    else . end' 2>/dev/null || printf '%s\n' "${reply}"
}

# Launch environment that NTM leaves out of a pane's saved launch
# (@ntm_agent_launch .spec.omitted_env), so it refuses --robot-restart-pane and
# --robot-kill-agent --relaunch for that pane. Only these names are captured
# and replayed; any other omitted name keeps recover failing closed.
readonly NTM_SWARM_RELAUNCH_ENV_ALLOW="NTM_AGENT_MODE NTM_AGENT_MODE_CONFIRMED NTM_AGENT_PERSONA NTM_AGENT_PERSONA_GENERATION NTM_AGENT_PERSONA_ROOT CLAUDE_CODE_HOOKS"

ntm_swarm::_mode_octal() {
  local mode=""
  # GNU first: GNU stat -f prints filesystem text to stdout; BSD stat rejects -c cleanly.
  mode="$(stat -c '%a' -- "$1" 2>/dev/null)" || mode=""
  if [[ ! "${mode}" =~ ^[0-7]{3,4}$ ]]; then
    mode="$(stat -f '%Lp' -- "$1" 2>/dev/null)" || mode=""
  fi
  [[ "${mode}" =~ ^[0-7]{3,4}$ ]] || return 1
  printf '%s\n' "${mode}"
}

ntm_swarm::_canonical_dir_path() {
  local raw="$1" cur missing=""
  [[ -n "${raw}" && "${raw}" == /* ]] || return 1
  if [[ -d "${raw}" && ! -L "${raw}" ]]; then
    (cd -P -- "${raw}" && pwd -P)
    return
  fi
  cur="${raw%/}"
  while [[ -n "${cur}" && "${cur}" != "/" && ! -e "${cur}" ]]; do
    [[ ! -L "${cur}" ]] || return 1
    missing="/${cur##*/}${missing}"
    cur="${cur%/*}"
  done
  [[ -z "${cur}" ]] && cur="/"
  [[ ! -L "${cur}" || "${cur}" == "/var" || "${cur}" == "/tmp" || "${cur}" == "/etc" ]] || return 1
  printf '%s%s\n' "$(cd -P -- "${cur}" && pwd -P)" "${missing}"
}

ntm_swarm::_path_in_repo_roots() {
  local cand="${1%/}" rroot wroot line wt
  [[ -n "${cand}" ]] || return 1
  rroot="$(cd -P -- "${NTM_SWARM_REPO_ROOT}" 2>/dev/null && pwd -P)" || rroot="${NTM_SWARM_REPO_ROOT%/}"
  if [[ "${cand}" == "${rroot}" || "${cand}" == "${rroot}/"* || "${rroot}" == "${cand}/"* ]]; then
    return 0
  fi
  if [[ -n "${NTM_SWARM_WORKSPACE_ROOT:-}" ]]; then
    wroot="$(cd -P -- "${NTM_SWARM_WORKSPACE_ROOT}" 2>/dev/null && pwd -P)" || wroot="${NTM_SWARM_WORKSPACE_ROOT%/}"
    if [[ "${cand}" == "${wroot}" || "${cand}" == "${wroot}/"* || "${wroot}" == "${cand}/"* ]]; then
      return 0
    fi
  fi
  while IFS= read -r line; do
    if [[ "${line}" == "worktree "* ]]; then
      wt="${line#worktree }"
      wt="$(cd -P -- "${wt}" 2>/dev/null && pwd -P)" || wt="${wt%/}"
      if [[ -n "${wt}" && ("${cand}" == "${wt}" || "${cand}" == "${wt}/"* || "${wt}" == "${cand}/"*) ]]; then
        return 0
      fi
    fi
  done < <(git -C "${NTM_SWARM_REPO_ROOT}" worktree list --porcelain 2>/dev/null || true)
  return 1
}

ntm_swarm::_binding_receipt_file() {
  local run_id="$1" bdir
  [[ "${run_id}" =~ ^run-[0-9]+-[0-9a-f]+$ ]] || return 1
  bdir="${NTM_SWARM_BINDING_DIR:-${XDG_STATE_HOME:-${HOME}/.local/state}/artagon/ntm-swarm/bindings}"
  printf '%s/%s.json\n' "${bdir%/}" "${run_id}"
}

ntm_swarm::_record_persona_env() {
  local file="$1"
  jq -r '
    (.persona_generation // "") as $gen
    | (.agents_entries // []) as $entries
    | if ($entries | length) == 0 then ""
      else
        (any($entries[]; .key == "agy" and (.role // "") != "")) as $agy_has
        | [($entries | group_by(.key))[] as $grp
           | ($grp[0].key) as $k
           | if all($grp[]; (.role // "") == "") then
               (if $k == "agyx" and $agy_has then "agyx:none" else empty end)
             elif (any($grp[]; (.model // "") == "") and any($grp[]; (.model // "") != ""))
                  or (($grp | length) == 1 and ($grp[0].model // "") == "") then
               "\($k):\($grp[0].role)" + (if $gen != "" then "@\($grp[0].persona_sha256)" else "" end)
             else
               ($grp[] | "\($k)/\((.model // "") | sub("@.*$"; "")):"
                 + (if (.role // "") != "" then
                      .role + (if $gen != "" then "@\(.persona_sha256)" else "" end)
                    else "none" end))
             end] | join("+")
      end' "${file}" 2>/dev/null
}

# Verify recorded persona snapshot binding, out-of-workspace receipt, caller
# NTM_SWARM_SNAPSHOT_BASE consistency, manifest.json, and optional lane digest.
# Sets _NTM_SWARM_VERIFIED_LANE_BODY when LANE_SHA is non-empty.
# Returns 3 on ownership/binding/root tamper, 1 on corrupt/missing snapshot file.
_NTM_SWARM_VERIFIED_LANE_BODY=""
ntm_swarm::_verify_persona_snapshot_binding() {
  local file="$1" session="$2" lane_sha="${3:-}"
  local run_id rec_gen rec_root receipt canon_repo exp_root
  local gen_dir lanes_dir manifest lane_file dmode bytes content="" content_bytes actual_sha
  _NTM_SWARM_VERIFIED_LANE_BODY=""
  run_id="$(jq -r '.run_id // empty' "${file}" 2>/dev/null)" || return 3
  rec_gen="$(jq -r '.persona_generation // empty' "${file}" 2>/dev/null)" || return 3
  rec_root="$(jq -r '.persona_snapshot_root // empty' "${file}" 2>/dev/null)" || return 3
  receipt=""
  if [[ -n "${run_id}" ]]; then
    receipt="$(ntm_swarm::_binding_receipt_file "${run_id}" 2>/dev/null)" || receipt=""
  fi
  if [[ -z "${rec_gen}" ]]; then
    if [[ -n "${rec_root}" ]]; then
      ntm_swarm::_err "ownership record has persona_snapshot_root without persona_generation; refusing"
      return 3
    fi
    if [[ -n "${receipt}" && (-e "${receipt}" || -L "${receipt}") ]]; then
      ntm_swarm::_err "persona binding receipt exists for ${run_id} but ownership record omitted persona_generation; refusing"
      return 3
    fi
    return 0
  fi
  if [[ ! "${rec_gen}" =~ ^[0-9a-f]{64}$ || -z "${rec_root}" || "${rec_root}" != /* || "${rec_root}" == *+* ]]; then
    ntm_swarm::_err "ownership record holds malformed persona_generation or persona_snapshot_root"
    return 3
  fi
  if ntm_swarm::_path_in_repo_roots "${rec_root}"; then
    ntm_swarm::_err "recorded persona_snapshot_root lies inside repository or worktree roots; refusing"
    return 3
  fi
  canon_repo="$(cd -P -- "${NTM_SWARM_REPO_ROOT}" && pwd -P)" || return 3
  if [[ -n "${NTM_SWARM_SNAPSHOT_BASE:-}" ]]; then
    local norm_base repo_hash
    if ! norm_base="$(ntm_swarm::_canonical_dir_path "${NTM_SWARM_SNAPSHOT_BASE}")"; then
      ntm_swarm::_err "explicit NTM_SWARM_SNAPSHOT_BASE is invalid: ${NTM_SWARM_SNAPSHOT_BASE}"
      return 3
    fi
    repo_hash="$(printf '%s' "${canon_repo}" | ntm_swarm::_sha256)" || return 3
    exp_root="${norm_base%/}/${repo_hash}"
    if [[ "${exp_root}" != "${rec_root}" ]]; then
      ntm_swarm::_err "explicit NTM_SWARM_SNAPSHOT_BASE (${exp_root}) disagrees with recorded session persona_snapshot_root (${rec_root})"
      return 3
    fi
  fi
  if [[ -z "${receipt}" || ! -f "${receipt}" || -L "${receipt}" || ! -O "${receipt}" || "$(ntm_swarm::_mode_octal "${receipt}")" != "400" ]]; then
    ntm_swarm::_err "persona binding receipt missing, symlinked, wrong owner, or not mode 0400: ${receipt:-<none>}"
    return 3
  fi
  if ! jq -e --arg rid "${run_id}" --arg s "${session}" --arg pr "${canon_repo}" \
    --arg sr "${rec_root}" --arg g "${rec_gen}" '
    .schema == "ntm-personas-binding/v1"
    and .run_id == $rid
    and .session == $s
    and .project_root == $pr
    and .persona_snapshot_root == $sr
    and .persona_generation == $g' "${receipt}" >/dev/null 2>&1; then
    ntm_swarm::_err "ownership record disagrees with out-of-workspace persona binding receipt (${receipt})"
    return 3
  fi
  gen_dir="${rec_root}/${rec_gen}"
  lanes_dir="${gen_dir}/lanes"
  manifest="${gen_dir}/manifest.json"
  if [[ ! -d "${rec_root}" || -L "${rec_root}" || ! -O "${rec_root}" \
    || ! -d "${gen_dir}" || -L "${gen_dir}" || ! -O "${gen_dir}" \
    || ! -d "${lanes_dir}" || -L "${lanes_dir}" || ! -O "${lanes_dir}" ]]; then
    ntm_swarm::_err "persona snapshot directory missing, symlinked, or wrong owner (${gen_dir})"
    return 3
  fi
  for dmode in "$(ntm_swarm::_mode_octal "${rec_root}")" "$(ntm_swarm::_mode_octal "${gen_dir}")" "$(ntm_swarm::_mode_octal "${lanes_dir}")"; do
    if [[ "${dmode}" != "700" ]]; then
      ntm_swarm::_err "persona snapshot directory permissions must be 0700 (${gen_dir})"
      return 3
    fi
  done
  if [[ ! -f "${manifest}" || ! -r "${manifest}" || -L "${manifest}" || ! -O "${manifest}" \
    || "$(ntm_swarm::_mode_octal "${manifest}")" != "400" ]]; then
    ntm_swarm::_err "persona snapshot manifest missing, symlinked, wrong owner, or not mode 0400 (${manifest})"
    return 3
  fi
  if ! jq -e --arg g "${rec_gen}" --arg pr "${canon_repo}" \
    '.schema == "ntm-personas-snapshot/v1" and .generation == $g and .project_root == $pr and (.lane_hashes | type == "array")' \
    "${manifest}" >/dev/null 2>&1; then
    ntm_swarm::_err "persona snapshot manifest metadata invalid (${manifest})"
    return 3
  fi
  if [[ -n "${lane_sha}" ]]; then
    if [[ ! "${lane_sha}" =~ ^[0-9a-f]{64}$ ]]; then
      ntm_swarm::_err "malformed recorded persona_sha256 '${lane_sha}'"
      return 3
    fi
    if ! jq -e --arg h "${lane_sha}" '.lane_hashes | index($h) != null' "${manifest}" >/dev/null 2>&1; then
      ntm_swarm::_err "persona digest ${lane_sha} is not listed in snapshot manifest (${manifest})"
      return 3
    fi
    lane_file="${lanes_dir}/${lane_sha}.md"
    if [[ ! -f "${lane_file}" || ! -r "${lane_file}" || -L "${lane_file}" || ! -O "${lane_file}" \
      || "$(ntm_swarm::_mode_octal "${lane_file}")" != "400" ]]; then
      ntm_swarm::_err "persona snapshot lane file missing, symlinked, wrong owner, or not mode 0400 (${lane_file})"
      return 3
    fi
    bytes="$(LC_ALL=C wc -c <"${lane_file}" | tr -d '[:space:]')"
    if ((bytes == 0 || bytes > 16384)); then
      ntm_swarm::_err "persona snapshot lane file has invalid size ${bytes} bytes (${lane_file})"
      return 3
    fi
    IFS= read -r -d '' content <"${lane_file}" || [[ -n "${content}" ]] || {
      ntm_swarm::_err "cannot read persona snapshot lane file (${lane_file})"
      return 3
    }
    content_bytes="$(printf '%s' "${content}" | LC_ALL=C wc -c | tr -d '[:space:]')"
    actual_sha="$(printf '%s' "${content}" | ntm_swarm::_sha256)" || return 3
    if ((content_bytes != bytes)) || [[ "${actual_sha}" != "${lane_sha}" ]]; then
      ntm_swarm::_err "persona snapshot lane file failed SHA-256 verification (${lane_file})"
      return 3
    fi
    _NTM_SWARM_VERIFIED_LANE_BODY="${content}"
  fi
  return 0
}

# ntm_swarm::_launch_env_file FILE PANE — the private per-pane file that holds
# the captured launch environment (JSON object, mode 0600).
ntm_swarm::_launch_env_file() {
  printf '%s/launch-env/%s.json\n' "${1%/*}" "${2#%}"
}

# ntm_swarm::_launch_spec PANE — print NTM's saved launch spec of PANE
# (decoded @ntm_agent_launch); fail when it is absent or not for this pane.
ntm_swarm::_launch_spec() {
  local pane="$1" encoded spec
  encoded="$(ntm_swarm::_tmux show-options -p -v -t "${pane}" @ntm_agent_launch 2>/dev/null)" || return 1
  [[ -n "${encoded}" ]] || return 1
  spec="$(printf '%s' "${encoded}" | base64 --decode 2>/dev/null)" || return 1
  printf '%s\n' "${spec}" | jq -ce --arg pane "${pane}" \
    'select(.pane_id == $pane and (.spec.command | type) == "string" and (.spec.command | length) > 0
      and ((.spec.omitted_env // []) | type) == "array") | .spec' 2>/dev/null
}

# ntm_swarm::_valid_launch_value NAME VALUE — 0 when VALUE is a well-formed
# value for an allowlisted relaunch variable.
ntm_swarm::_valid_launch_value() {
  local name="$1" value="$2"
  case "${name}" in
    NTM_AGENT_MODE) bash "${NTM_SWARM_AGENT_MODE}" --check --mode "${value}" >/dev/null 2>&1 ;;
    NTM_AGENT_MODE_CONFIRMED) [[ "${value}" =~ ^(0|[0-9a-f]{64})$ ]] ;;
    NTM_AGENT_PERSONA_GENERATION) [[ "${value}" =~ ^[0-9a-f]{64}$ ]] ;;
    NTM_AGENT_PERSONA_ROOT)
      [[ -n "${value}" && "${value}" == /* && "${value}" != *+* && ! "${value}" =~ [[:space:][:cntrl:]] ]] || return 1
      [[ -d "${value}" && ! -L "${value}" && -O "${value}" && "$(ntm_swarm::_mode_octal "${value}")" == "700" ]] || return 1
      ! ntm_swarm::_path_in_repo_roots "${value}"
      ;;
    # KEY[/MODEL]:(ROLE[@HEX64]|none) joined by "+".
    NTM_AGENT_PERSONA)
      local entry target rpart
      local -a entries=()
      [[ -n "${value}" && "${value}" != +* && "${value}" != *+ && "${value}" != *++* ]] || return 1
      ((${#value} <= 4096)) || return 1
      IFS=+ read -r -a entries <<<"${value}"
      for entry in "${entries[@]}"; do
        [[ "${entry}" == *:* ]] || return 1
        target="${entry##*:}"
        if [[ "${target}" == "none" ]]; then
          continue
        elif [[ "${target}" =~ ^[a-z][a-z0-9-]{0,31}@[0-9a-f]{64}$ ]]; then
          rpart="${target%@*}"
          [[ "${rpart}" != "none" ]] || return 1
        else
          [[ "${target}" != "none" && "${target}" =~ ^[a-z][a-z0-9-]{0,31}$ &&
            -f "${NTM_SWARM_PERSONA_DIR}/${target}.md" &&
            ! -L "${NTM_SWARM_PERSONA_DIR}/${target}.md" ]] || return 1
        fi
      done
      ;;
    CLAUDE_CODE_HOOKS) printf '%s' "${value}" | jq -e 'type == "object"' >/dev/null 2>&1 ;;
    *) return 1 ;;
  esac
}

# ntm_swarm::_capture_launch_env FILE PANE [SEED_ENV_JSON] — record the
# allowlisted values of the variables NTM omitted from PANE's saved launch,
# preferring validated spawn values over ps eww scraping.
ntm_swarm::_capture_launch_env() {
  local file="$1" pane="$2" seed_json="${3-}" spec names name pane_pid="" child="" line value out tmp env_json='{}'
  [[ -n "${seed_json}" ]] || seed_json='{}'
  # No saved launch means NTM restarts the pane itself; nothing to capture.
  spec="$(ntm_swarm::_launch_spec "${pane}")" || return 0
  names="$(printf '%s\n' "${spec}" | jq -r '(.omitted_env // [])[]')" || return 1
  [[ -n "${names}" ]] || return 0
  for name in ${names}; do
    [[ " ${NTM_SWARM_RELAUNCH_ENV_ALLOW} " == *" ${name} "* ]] || continue
    value="$(printf '%s\n' "${seed_json}" | jq -r --arg k "${name}" '.[$k] // empty' 2>/dev/null)" || value=""
    if [[ -z "${value}" ]]; then
      if [[ -z "${child}" ]]; then
        pane_pid="$(ntm_swarm::_tmux display-message -p -t "${pane}" '#{pane_pid}' 2>/dev/null)" || pane_pid=""
        if [[ "${pane_pid}" =~ ^[0-9]+$ ]]; then
          child="$(pgrep -P "${pane_pid}" 2>/dev/null | head -n 1)" || child=""
        fi
      fi
      if [[ "${child}" =~ ^[0-9]+$ ]]; then
        line="$(ps eww -o command= -p "${child}" 2>/dev/null)" || line=""
        if [[ "${line}" =~ (^|[[:space:]])${name}=([^[:space:]]*) ]]; then
          value="${BASH_REMATCH[2]}"
        fi
        line=""
      fi
    fi
    [[ -n "${value}" ]] || continue
    ntm_swarm::_valid_launch_value "${name}" "${value}" || continue
    env_json="$(printf '%s\n' "${env_json}" | jq -c --arg k "${name}" --arg v "${value}" '. + {($k): $v}')" \
      || return 1
  done
  out="$(ntm_swarm::_launch_env_file "${file}" "${pane}")"
  [[ ! -L "${out%/*}" ]] || return 1
  (umask 077 && mkdir -p -- "${out%/*}") 2>/dev/null || return 1
  tmp="${out}.tmp.$$"
  (umask 077 && printf '%s\n' "${env_json}" >"${tmp}") 2>/dev/null || return 1
  mv -f -- "${tmp}" "${out}" || {
    rm -f -- "${tmp}"
    return 1
  }
}

# ntm_swarm::_capture_all_launch_env FILE [SEED_ENV_JSON] — capture the launch
# environment of every present pane; report (not fail) panes it could not capture.
ntm_swarm::_capture_all_launch_env() {
  local file="$1" seed_json="${2-}" pane missed="" spec digest workspace
  [[ -n "${seed_json}" ]] || seed_json='{}'
  workspace="$(ntm_workspace::load "${file}")" || return
  while IFS= read -r pane; do
    [[ "${pane}" =~ ^%[0-9]+$ ]] || continue
    ntm_swarm::_capture_launch_env "${file}" "${pane}" "${seed_json}" || missed+="${missed:+,}${pane}"
    if [[ "${workspace}" != null ]]; then
      if spec="$(ntm_swarm::_launch_spec "${pane}")"; then
        digest="$(printf '%s\n' "${spec}" | jq -cS . | ntm_workspace::sha256)" || return 1
        ntm_swarm::_state workspace-launch --file "${file}" --pane "${pane}" --digest "${digest}" || return
      else
        missed+="${missed:+,}${pane}:saved-launch"
      fi
    fi
  done < <(jq -r '.agents // {} | .[] | select(.present == true) | .pane_id // ""' "${file}" 2>/dev/null)
  if [[ -n "${missed}" ]]; then
    printf 'ntm_swarm: warning: launch environment not captured for %s; recover may refuse them\n' "${missed}" >&2
  fi
}

# ntm_swarm::_relaunch_pane SESSION PANE FILE — restart PANE the way NTM does
# (respawn a fresh shell, then type the saved launch command), supplying the
# environment NTM did not persist. Every omitted name must be allowlisted and
# have a captured, valid value; otherwise nothing is restarted (return 3).
ntm_swarm::_relaunch_pane() {
  local session="$1" pane="$2" file="$3" spec command names name value env_file env_json delay execution_root
  local rec_gen rec_root rec_penv auth_val
  local -a env_args=()
  if [[ -e "${file%/*}/eval.json" || -L "${file%/*}/eval.json" ]]; then
    ntm_swarm::_err 'eval attempts never replay; register and reserve a new attempt'
    return 3
  fi
  spec="$(ntm_swarm::_launch_spec "${pane}")" || {
    ntm_swarm::_err "pane ${pane} has no saved NTM launch; nothing was restarted"
    return 3
  }
  command="$(printf '%s\n' "${spec}" | jq -r '.command')" || return 1
  names="$(printf '%s\n' "${spec}" | jq -r '(.omitted_env // [])[]')" || return 1
  env_file="$(ntm_swarm::_launch_env_file "${file}" "${pane}")"
  rec_gen="$(jq -r '.persona_generation // empty' "${file}" 2>/dev/null)" || rec_gen=""
  rec_root="$(jq -r '.persona_snapshot_root // empty' "${file}" 2>/dev/null)" || rec_root=""
  rec_penv=""
  if [[ -n "${rec_gen}" ]]; then
    rec_penv="$(ntm_swarm::_record_persona_env "${file}")" || rec_penv=""
  fi
  if [[ -n "${names}" ]]; then
    if [[ -L "${env_file}" || -L "${env_file%/*}" ]]; then
      ntm_swarm::_err "launch-env path is a symlink for ${pane}; nothing was restarted"
      return 3
    fi
    if [[ ! -f "${env_file}" ]]; then
      # A pane spawned before this capture existed: read it while it still runs.
      ntm_swarm::_capture_launch_env "${file}" "${pane}" || true
    fi
    env_json="$(jq -c 'select(type == "object")' "${env_file}" 2>/dev/null)" || env_json=""
    [[ -n "${env_json}" ]] || env_json='{}'
    for name in ${names}; do
      if [[ " ${NTM_SWARM_RELAUNCH_ENV_ALLOW} " != *" ${name} "* ]]; then
        ntm_swarm::_err "pane ${pane}'s launch needs ${name}, which the front door does not replay; nothing was restarted"
        return 3
      fi
      value="$(printf '%s\n' "${env_json}" | jq -r --arg k "${name}" '.[$k] // empty')" || value=""
      auth_val=""
      if [[ -n "${rec_gen}" ]]; then
        case "${name}" in
          NTM_AGENT_PERSONA_GENERATION) auth_val="${rec_gen}" ;;
          NTM_AGENT_PERSONA_ROOT) auth_val="${rec_root}" ;;
          NTM_AGENT_PERSONA) auth_val="${rec_penv}" ;;
        esac
        if [[ -n "${auth_val}" ]]; then
          if [[ -n "${value}" && "${value}" != "${auth_val}" ]]; then
            ntm_swarm::_err "tampered launch-env ${name} disagrees with recorded persona binding for ${pane}; nothing was restarted"
            return 3
          fi
          value="${auth_val}"
        fi
      fi
      if [[ -z "${value}" ]] || ! ntm_swarm::_valid_launch_value "${name}" "${value}"; then
        ntm_swarm::_err "pane ${pane}'s launch needs ${name}, but no valid value was captured; nothing was restarted"
        return 3
      fi
      env_args+=(-e "${name}=${value}")
    done
  fi
  execution_root="$(ntm_swarm::_state workspace-root --file "${file}" --pane "${pane}")" || return
  printf 'ntm_swarm: relaunching %s from its saved NTM launch (NTM did not persist %s)\n' \
    "${pane}" "$(printf '%s' "${names}" | tr '\n' ' ')"
  ntm_swarm::_tmux respawn-pane -k -t "${pane}" -c "${execution_root}" \
    ${env_args[@]+"${env_args[@]}"} || {
    ntm_swarm::_err "tmux respawn-pane failed for ${pane}"
    return 1
  }
  delay="${NTM_SWARM_RELAUNCH_DELAY_MS:-${NTM_SWARM_PANE_INIT_DELAY_MS:-15000}}"
  [[ "${delay}" =~ ^[0-9]+$ ]] || delay=15000
  sleep "$((delay / 1000)).$(printf '%03d' "$((delay % 1000))")"
  ntm_swarm::_tmux send-keys -t "${pane}" -l -- "${command}" || return 1
  ntm_swarm::_tmux send-keys -t "${pane}" Enter || return 1
}

# ntm_swarm::recover_pane — restart one owned pane, then release its old leases.
ntm_swarm::recover_pane() {
  local session pane file config old_mail_name restart_json ready_timeout
  local workspace execution_root spec digest profile current_profile status_json pane_persona_sha=""
  session="$(ntm_swarm::canonical_session "${1:-}")" || return
  pane="${2:-}"
  if [[ ! "${pane}" =~ ^%[0-9]+$ ]]; then
    ntm_swarm::_err "recover requires a canonical pane id (%N)"
    return 64
  fi
  ready_timeout="$(ntm_swarm::_duration "${NTM_SWARM_READY_TIMEOUT:-120s}")" || return
  file="$(ntm_swarm::ownership_file "${session}")" || return
  if [[ -e "${file%/*}/eval.json" || -L "${file%/*}/eval.json" ]]; then
    ntm_swarm::_err 'eval attempts never recover or replay; reserve a new attempt'
    return 3
  fi
  config="$(ntm_swarm::ensure_config)" || return 1
  ntm_swarm::_verify_live_session "${session}" "${pane}" "${file}" "${config}" >/dev/null || return
  # Pre-restart snapshot & out-of-workspace binding receipt check: 0 restarts on failure!
  pane_persona_sha="$(jq -r --arg p "${pane}" '([.agents // {} | .[] | select(.present == true and .pane_id == $p) | .persona_sha256 // ""] | first) // ""' "${file}" 2>/dev/null)" || pane_persona_sha=""
  ntm_swarm::_verify_persona_snapshot_binding "${file}" "${session}" "${pane_persona_sha}" || return $?
  old_mail_name="$(ntm_swarm::_state pane-mail-name --file "${file}" --pane "${pane}")" || return
  workspace="$(ntm_workspace::load "${file}")" || return
  if [[ "${workspace}" != null ]]; then
    [[ "$(git -C "${NTM_SWARM_REPO_ROOT}" rev-parse HEAD)" == "$(printf '%s\n' "${workspace}" | jq -r '.base_sha')" ]] \
      || {
        ntm_swarm::_err 'canonical source commit changed since launch'
        return 3
      }
    ntm_workspace::inputs "${NTM_SWARM_REPO_ROOT}" "$(printf '%s\n' "${workspace}" | jq -r '.base_sha')" >/dev/null || return
    execution_root="$(ntm_swarm::_state workspace-root --file "${file}" --pane "${pane}")" || return
    # The audited native restart uses the pane's current CWD (the saved spec
    # has no CWD). Refuse subdirectories too: CWD-relative policy must not drift.
    [[ "$(ntm_swarm::_tmux display-message -p -t "${pane}" '#{pane_current_path}')" == "${execution_root}" ]] \
      || {
        ntm_swarm::_err 'recovery CWD differs from saved execution root'
        return 3
      }
    spec="$(ntm_swarm::_launch_spec "${pane}")" || {
      ntm_swarm::_err 'native recovery needs the captured launch'
      return 3
    }
    digest="$(printf '%s\n' "${spec}" | jq -cS . | ntm_workspace::sha256)" || return 1
    printf '%s\n' "${workspace}" | jq -e --arg pane "${pane}" --arg digest "${digest}" \
      '.lanes[] | select(.pane_id == $pane) | .launch_sha256 == $digest' >/dev/null \
      || {
        ntm_swarm::_err 'saved native launch changed; retain state'
        return 3
      }
    printf '%s\n' "${spec}" | jq -e --arg root "${NTM_SWARM_PROJECT_NAME}" \
      '(.agent_mail_project // $root) == $root' >/dev/null \
      || {
        ntm_swarm::_err 'saved launch has another Mail project'
        return 3
      }
    current_profile="$(ntm_swarm::_worktree_profile | jq -cS .)" || return
    profile="$(printf '%s\n' "${workspace}" | jq -cS --argjson profile "${current_profile}" \
      'with_entries(select(.key as $k | $profile | has($k)))')" || return 1
    [[ "${profile}" == "${current_profile}" ]] \
      || {
        ntm_swarm::_err 'native launch profile drift; retain state'
        return 3
      }
    ntm_swarm::_state workspace-recovery --file "${file}" --pane "${pane}" --action begin || return
  fi

  printf 'ntm_swarm: recovering pane %s in session %s\n' "${pane}" "${session}"
  restart_json="$(ntm_swarm::_ntm --config "${config}" --robot-restart-pane="${session}" --panes="${pane}")" \
    || true
  if ! printf '%s\n' "${restart_json}" | ntm_swarm::_state robot-ok 2>/dev/null; then
    # NTM refuses to restart a pane whose launch needs environment it did not
    # persist (--pane-env modes, Claude hooks); relaunch it from its saved
    # launch with the environment captured at spawn instead.
    if printf '%s\n' "${restart_json}" \
      | jq -e '(.error // "") | test("environment values that were not persisted")' >/dev/null 2>&1; then
      local relaunch_rc=0
      ntm_swarm::_relaunch_pane "${session}" "${pane}" "${file}" || relaunch_rc=$?
      if ((relaunch_rc != 0)); then
        ntm_swarm::_err "restart of ${pane} failed; its leases were kept"
        return "${relaunch_rc}"
      fi
    else
      ntm_swarm::_err "restart of ${pane} failed; its leases were kept"
      return 1
    fi
  fi
  if ! ntm_swarm::_ntm --config "${config}" --robot-wait="${session}" --panes="${pane}" \
    --wait-until=agent_ready --timeout="${ready_timeout}" >/dev/null; then
    ntm_swarm::_err "pane ${pane} restarted but did not become ready; its leases were kept"
    return 1
  fi
  if [[ "${workspace}" != null ]]; then
    [[ "$(ntm_swarm::_tmux display-message -p -t "${pane}" '#{pane_current_path}')" == "${execution_root}" ]] \
      || {
        ntm_swarm::_err 'restarted pane left saved root; state and leases retained'
        return 3
      }
    status_json="$(ntm_swarm::_status_json "${session}" "${config}")" || return 1
    printf '%s\n' "${status_json}" | ntm_swarm::_state workspace-recovery --file "${file}" --pane "${pane}" --action complete || return
    ntm_swarm::_bind "${session}" "${config}" "${file}" >/dev/null || return
    printf 'ntm_swarm: recovered in saved native root; old leases retained pending child/writer reconciliation\n'
    return 0
  fi
  if [[ -n "${old_mail_name}" ]]; then
    if ! ntm_swarm::_state am-release --file "${file}" --mail-name "${old_mail_name}" >/dev/null; then
      ntm_swarm::_err "pane ${pane} restarted but releasing leases of ${old_mail_name} failed"
      return 1
    fi
    ntm_swarm::_state clear-mail-name --file "${file}" --pane "${pane}" || return
  fi
  ntm_swarm::_bind "${session}" "${config}" "${file}" >/dev/null
}

# ntm_swarm::get_identity — print the identity record JSON for an agent.
ntm_swarm::get_identity() {
  local identifier="${1:-}"
  local file rc cli_norm session
  if [[ -z "${identifier}" ]]; then
    ntm_swarm::_err "agent identifier required"
    return 1
  fi
  session="$(ntm_swarm::canonical_session "${2:-}")" || return
  file="$(ntm_swarm::ownership_file "${session}")" || return
  if [[ -f "${file}" ]]; then
    local record_json=""
    rc=0
    record_json="$(ntm_swarm::_state resolve --file "${file}" --table "$(agent_identity::table)" \
      --identifier "${identifier}" --field record --quiet-missing)" || rc=$?
    if ((rc == 0)); then
      printf '%s\n' "${record_json}"
      return 0
    fi
    if ((rc != 4)); then
      return "${rc}"
    fi
  fi
  cli_norm="$(agent_identity::normalize_cli "${identifier}")"
  agent_identity::build_record "${cli_norm}" "" "" 0 "" "" "${session}" "Swarm participant"
}

# ntm_swarm::get_identities — print all agent identities as a JSON array.
ntm_swarm::get_identities() {
  local session file
  session="$(ntm_swarm::canonical_session "${1:-}")" || return
  file="$(ntm_swarm::ownership_file "${session}")" || return
  if [[ -f "${file}" ]]; then
    ntm_swarm::_state identities --file "${file}"
  else
    ntm_swarm::_state default-identities --table "$(agent_identity::table)" --session "${session}"
  fi
}

# ntm_swarm::get_urn — print the URN for an agent.
ntm_swarm::get_urn() {
  local identity_json
  identity_json="$(ntm_swarm::get_identity "${1:-}" "${2:-}")" || return 1
  printf '%s\n' "${identity_json}" | ntm_swarm::_state json-get --key urn
}

# ntm_swarm::get_slug — print the slug for an agent.
ntm_swarm::get_slug() {
  local identity_json
  identity_json="$(ntm_swarm::get_identity "${1:-}" "${2:-}")" || return 1
  printf '%s\n' "${identity_json}" | ntm_swarm::_state json-get --key slug
}

# ntm_swarm::register_agent — register one bound agent with Agent Mail.
# Args: IDENTIFIER [SUMMARY] [SESSION]. Prints the Agent Mail name.
ntm_swarm::register_agent() {
  local file
  file="$(ntm_swarm::ownership_file "${3:-}")" || return
  ntm_swarm::_state am-register --file "${file}" --table "$(agent_identity::table)" \
    --identifier "${1:-}" --task "${2:-Swarm participant}"
}

# ntm_swarm::register_swarm_agents [SESSION] [LEAD] — register every bound agent
# in a session. With LEAD (the lead's mail name), also give each lane an
# approved contact link to the lead (agent_mail.sh link), so a new or relaunched
# lane's first send is not held for an auto-handshake and timed out.
ntm_swarm::register_swarm_agents() {
  local session file slots slot name lead="${2:-}" failures=0
  session="$(ntm_swarm::canonical_session "${1:-}")" || return
  if [[ -n "${lead}" && ! "${lead}" =~ ^[A-Za-z][A-Za-z0-9_-]{0,63}$ ]]; then
    ntm_swarm::_err "--lead is not an Agent Mail name: ${lead}"
    return 64
  fi
  file="$(ntm_swarm::ownership_file "${session}")" || return
  slots="$(ntm_swarm::_state slots --file "${file}")" || return
  printf 'ntm_swarm: registering bound agents of %s with Agent Mail\n' "${session}"
  while IFS= read -r slot; do
    [[ -n "${slot}" ]] || continue
    if ! name="$(ntm_swarm::register_agent "${slot}" "Swarm participant" "${session}")"; then
      failures=$((failures + 1))
      continue
    fi
    printf '%s\n' "${name}"
    [[ -n "${lead}" && -n "${name}" ]] || continue
    if ! bash "${NTM_SWARM_AGENT_MAIL}" link --project "${NTM_SWARM_PROJECT_NAME}" --agent "${name}" \
      --to "${lead}" >/dev/null; then
      ntm_swarm::_err "could not link ${name} to the lead ${lead}; its first send may stall (agent_mail.sh link)"
      failures=$((failures + 1))
    fi
  done <<<"${slots}"
  ((failures == 0))
}

# ntm_swarm::reserve_files — exclusive leases, sorted paths, jittered backoff.
# Args: AGENT PATH... Uses NTM_SWARM_SESSION to select the session.
ntm_swarm::reserve_files() {
  local agent="${1:-}"
  local file
  shift || true
  if (($# == 0)); then
    ntm_swarm::_err "reserve_files requires at least one path"
    return 1
  fi
  file="$(ntm_swarm::ownership_file)" || return
  ntm_swarm::_state am-reserve --file "${file}" --table "$(agent_identity::table)" \
    --identifier "${agent}" --ttl "${NTM_SWARM_DEFAULT_LEASE_TTL}" \
    --max-retries "${NTM_SWARM_MAX_RETRIES:-5}" -- "$@"
}

# ntm_swarm::reserve_file — single-path alias.
ntm_swarm::reserve_file() {
  ntm_swarm::reserve_files "${1:-}" "${2:-}"
}

# ntm_swarm::release_files — release an agent's leases (all, or the given paths).
ntm_swarm::release_files() {
  local agent="${1:-}"
  local file
  shift || true
  file="$(ntm_swarm::ownership_file)" || return
  ntm_swarm::_state am-release --file "${file}" --table "$(agent_identity::table)" \
    --identifier "${agent}" -- "$@"
}

# ntm_swarm::release_file — single-path alias.
ntm_swarm::release_file() {
  ntm_swarm::release_files "${1:-}" "${2:-}"
}

# ntm_swarm::guard_check — advisory commit-time check for one staged path.
ntm_swarm::guard_check() {
  local mail_name file
  file="$(ntm_swarm::ownership_file)" || return
  ntm_swarm::_state workspace-guard --file "${file}" --identifier "${1:-}" --path "${2:-}" \
    --table "$(agent_identity::table)" || return
  mail_name="$(ntm_swarm::get_mail_name "${1:-}")" || return
  printf '%s\n' "${2:-}" | AGENT_NAME="${mail_name}" am guard check --repo "${NTM_SWARM_REPO_ROOT}"
}

# ntm_swarm::install_guard — install the Agent Mail pre-commit guard.
ntm_swarm::install_guard() {
  am guard install "${NTM_SWARM_PROJECT_NAME}" "${NTM_SWARM_REPO_ROOT}"
}

# ntm_swarm::send_mail — durable mail plus optional HCOM pointer notifications.
# Args: FROM TO SUBJECT BODY [--notify @hcom-name]...
ntm_swarm::send_mail() {
  local from="${1:-}" to="${2:-}" subject="${3:-}" body="${4:-}"
  local file
  local -a notify_args=()
  shift 4 || {
    ntm_swarm::_err "send_mail requires FROM TO SUBJECT BODY"
    return 1
  }
  while (($# > 0)); do
    case "$1" in
      --notify)
        [[ -n "${2:-}" ]] || {
          ntm_swarm::_err "--notify requires @name"
          return 64
        }
        notify_args+=(--notify "$2")
        shift 2
        ;;
      --notify=*)
        notify_args+=(--notify "${1#--notify=}")
        shift
        ;;
      *)
        ntm_swarm::_err "unknown mail option: $1"
        return 64
        ;;
    esac
  done
  file="$(ntm_swarm::ownership_file)" || return
  # The body goes over stdin so it never appears in the helper's argv.
  NTM_SWARM_HCOM_COMMAND="${NTM_SWARM_HCOM_COMMAND:-${NTM_SWARM_HCOM_COORDINATOR}}" \
    ntm_swarm::_state am-send --file "${file}" --table "$(agent_identity::table)" \
    --sender "${from}" --recipient "${to}" --subject "${subject}" \
    ${notify_args[@]+"${notify_args[@]}"} <<<"${body}"
}

# ntm_swarm::notify — (re)send an opaque HCOM pointer for a stored message.
# Args: FROM MSG_ID @hcom-name... Never resends the mail itself.
ntm_swarm::notify() {
  local from="${1:-}" message_id="${2:-}" file target
  local -a notify_args=()
  shift 2 || {
    ntm_swarm::_err "notify requires FROM MSG_ID @name..."
    return 64
  }
  if [[ ! "${message_id}" =~ ^[0-9]+$ ]] || (($# == 0)); then
    ntm_swarm::_err "notify requires FROM MSG_ID @name..."
    return 64
  fi
  for target in "$@"; do
    notify_args+=(--notify "${target}")
  done
  file="$(ntm_swarm::ownership_file)" || return
  NTM_SWARM_HCOM_COMMAND="${NTM_SWARM_HCOM_COMMAND:-${NTM_SWARM_HCOM_COORDINATOR}}" \
    ntm_swarm::_state am-notify --file "${file}" --table "$(agent_identity::table)" \
    --sender "${from}" --message-id "${message_id}" "${notify_args[@]}"
}

# ntm_swarm::renew_files — extend an agent's recorded leases. Args: AGENT [SECONDS].
# A non-zero exit means some leases lapsed; stop writing those paths.
ntm_swarm::renew_files() {
  local file
  file="$(ntm_swarm::ownership_file)" || return
  ntm_swarm::_state am-renew --file "${file}" --table "$(agent_identity::table)" \
    --identifier "${1:-}" --extend "${2:-${NTM_SWARM_DEFAULT_LEASE_TTL}}"
}

# ntm_swarm::ack_mail — acknowledge a message for an agent.
ntm_swarm::ack_mail() {
  local file who="${1:-}" message_id="${2:-}"
  file="$(ntm_swarm::ownership_file)" || return
  # The lead is not a pane of the session: when WHO is no recorded agent but is
  # a mail name, acknowledge as that name through the helper, which also
  # records the id where the round watcher looks for it.
  if [[ "${who}" =~ ${NTM_SWARM_MAIL_NAME_RE} ]] && ! ntm_swarm::_state resolve --file "${file}" \
    --table "$(agent_identity::table)" --identifier "${who}" --field slot >/dev/null 2>&1; then
    bash "${NTM_SWARM_AGENT_MAIL}" ack --project "${NTM_SWARM_PROJECT_NAME}" --agent "${who}" "${message_id}"
    return
  fi
  ntm_swarm::_state am-ack --file "${file}" --table "$(agent_identity::table)" \
    --identifier "${who}" --message-id "${message_id}"
}

# ntm_swarm::inbox — read (without marking read) an agent's inbox.
ntm_swarm::inbox() {
  local file
  file="$(ntm_swarm::ownership_file)" || return
  ntm_swarm::_state am-inbox --file "${file}" --table "$(agent_identity::table)" \
    --identifier "${1:-}"
}

# ntm_swarm::brief — print the Agent Mail protocol for one registered agent:
# its mail name, the project key, the coordinator, and the thread, filled into
# configs/ntm/agent-mail-protocol.md. Prepend the output to a prompt file.
# ntm_swarm::_assignment_brief FILE RECORD PANE MAIL LEAD THREAD — validate a
# scoped publication against its recorded worker and render concrete requests.
# This is read-only: no tracker, transport, terminal or controller-state call.
ntm_swarm::_assignment_brief() {
  local assignment="$1" record="$2" pane="$3" mail="$4" lead="$5" thread="$6"
  local bytes now workspace
  workspace="$(ntm_workspace::load "${record}")" || return
  if [[ "${workspace}" != null ]] && ! jq -e '.phase == "bound"' <<<"${workspace}" >/dev/null; then
    ntm_swarm::_err 'native workspace is not bound; assignment readiness refused'
    return 3
  fi
  if [[ ! -f "${assignment}" || ! -r "${assignment}" || -L "${assignment}" ]]; then
    ntm_swarm::_err "assignment must be a readable regular snapshot file"
    return 64
  fi
  bytes="$(LC_ALL=C wc -c <"${assignment}" | tr -d '[:space:]')" || return 1
  if [[ ! "${bytes}" =~ ^[0-9]+$ ]] || ((bytes > 65536)); then
    ntm_swarm::_err "assignment exceeds 64 KiB"
    return 64
  fi
  if [[ ! -r "${NTM_SWARM_ASSIGNMENT_FILTER}" || ! -r "${NTM_SWARM_ASSIGNMENT_BRIEF}" ]]; then
    ntm_swarm::_err "assignment renderer or worker bootstrap is missing"
    return 1
  fi
  now="$(date -u +%Y-%m-%dT%H:%M:%SZ)" || return 1
  jq -cn --slurpfile assignment "${assignment}" --slurpfile record "${record}" \
    --arg pane "${pane}" --arg mail "${mail}" --arg lead "${lead}" \
    --arg thread "${thread}" --arg project "${NTM_SWARM_PROJECT_NAME}" --arg now "${now}" \
    -f "${NTM_SWARM_ASSIGNMENT_FILTER}"
}

# ntm_swarm::compose_event ASSIGNMENT PAYLOAD SEQ COORDINATOR [EVENT] — a pure, owned
# assignment-to-send_message adapter. No Mail, tracker, terminal, or persistent
# controller-state operation occurs. EVENT defaults to DONE for existing callers;
# the caller retains the exact output for retry.
ntm_swarm::compose_event() {
  local assignment="$1" report="$2" seq="$3" coordinator="$4" event="${5:-DONE}"
  local session file pane mail binding bytes
  local start="${6:-}" finish="${7:-}" source_root="${8:-}"
  local expected_root actual_root root_sha capture phase start_json=null finish_json=null composed snapshot
  local -a mail_args=()
  case "${event}" in ACK | STATUS | BLOCKED | CONTRACT | ISSUE | DONE | NACK) ;;
    *) ntm_swarm::_err 'unsupported compose-event event'; return 64 ;; esac
  [[ "${seq}" =~ ^[1-9][0-9]*$ ]] || {
    ntm_swarm::_err '--seq must be an integer >= 1'
    return 64
  }
  [[ "${coordinator}" =~ ${NTM_SWARM_MAIL_NAME_RE} ]] || {
    ntm_swarm::_err 'invalid coordinator Mail name'
    return 64
  }
  if [[ ! -f "${assignment}" || ! -r "${assignment}" || -L "${assignment}" ]]; then
    ntm_swarm::_err 'assignment must be a readable regular snapshot file'
    return 65
  fi
  bytes="$(LC_ALL=C wc -c <"${assignment}" | tr -d '[:space:]')" || return 1
  if [[ ! "${bytes}" =~ ^[0-9]+$ ]] || ((bytes > 65536)); then
    ntm_swarm::_err 'assignment exceeds 64 KiB'
    return 65
  fi
  session="$(jq -er -s 'select(length == 1) | .[0].session | select(type == "string")' -- "${assignment}" 2>/dev/null)" || {
    ntm_swarm::_err 'assignment must contain one scoped JSON object'
    return 65
  }
  if [[ -n "${NTM_SWARM_SESSION:-}" &&
    "$(ntm_swarm::canonical_session "${NTM_SWARM_SESSION}")" != "${session}" ]]; then
    ntm_swarm::_err 'assignment session conflicts with --session'
    return 3
  fi
  file="$(ntm_swarm::ownership_file "${session}")" || return
  [[ -f "${file}" && -r "${file}" && ! -L "${file}" ]] || {
    ntm_swarm::_err 'assignment ownership record is unavailable'
    return 3
  }
  pane="$(jq -r '.pane_id' -- "${assignment}")" || return 65
  mail="$(jq -r '.mail_name' -- "${assignment}")" || return 65
  binding="$(ntm_swarm::_assignment_brief "${assignment}" "${file}" "${pane}" "${mail}" "${coordinator}" '')" || return
  if [[ "${event}" == DONE && -z "${start}${finish}${source_root}" && -f "${report}" && ! -L "${report}" ]]; then
    bytes="$(LC_ALL=C wc -c <"${report}" | tr -d '[:space:]')" || return 1
    if [[ "${bytes}" =~ ^[0-9]+$ ]] && ((bytes <= 1048576)) && jq -e '
      has("provenance") and (.provenance.start != null or .provenance.finish != null
        or any(.provenance.checks[]?; .comparison_to_finish != "unknown"))' "${report}" >/dev/null 2>&1; then
      ntm_swarm::_err 'provenance captures require explicit root binding'
      return 65
    fi
  fi
  if [[ -n "${start}${finish}${source_root}" ]]; then
    [[ "${event}" == DONE && -n "${source_root}" && -n "${start}${finish}" ]] || {
      ntm_swarm::_err 'provenance requires DONE, source root and a capture'; return 64
    }
    expected_root="$(ntm_swarm::_state workspace-root --file "${file}" --pane "${pane}")" || return 3
    actual_root="$(cd "${source_root}" && pwd -P)" || return 65
    [[ "${actual_root}" == "${expected_root}" ]] || {
      ntm_swarm::_err 'source root conflicts with the owned workspace'; return 65
    }
    case "${actual_root}" in
      "${NTM_SWARM_REPO_ROOT}") ;;
      "${NTM_SWARM_REPO_ROOT}"/.ntm/worktrees/*)
        ntm_workspace::safe_path "${NTM_SWARM_REPO_ROOT}" "${actual_root#"${NTM_SWARM_REPO_ROOT}/"}" || return 65 ;;
      *) ntm_swarm::_err 'unsupported execution root'; return 65 ;;
    esac
    root_sha="$(printf %s "${actual_root}" | ntm_swarm::_sha256)" || return 1
    for phase in start finish; do
      if [[ "${phase}" == start ]]; then capture="${start}"; else capture="${finish}"; fi
      [[ -n "${capture}" ]] || continue
      [[ -f "${capture}" && -r "${capture}" && ! -L "${capture}" ]] || return 65
      snapshot="$(mktemp "${TMPDIR:-/tmp}/ntm-capture.XXXXXXXX")" || return 1
      _NTM_SWARM_TEMP_FILES+=("${snapshot}")
      head -c 262145 -- "${capture}" >"${snapshot}" || return 65
      bytes="$(LC_ALL=C wc -c <"${snapshot}" | tr -d '[:space:]')" || return 1
      [[ "${bytes}" =~ ^[0-9]+$ ]] && ((bytes <= 262144)) || return 65
      jq -e --slurpfile a "${assignment}" --arg phase "${phase}" --arg root "${root_sha}" \
        '.phase == $phase and .root_sha256 == $root and .assignment == ($a[0] | {run_id,lane,round,nonce})
          and .scope == $a[0].scope and .expected.revision == $a[0].source.revision
          and .expected.revision_comparison == (if .git.head == null then "unknown"
            elif .git.head == $a[0].source.revision then "match" else "mismatch" end)
          and (if .fingerprint == null then true else .fingerprint.scope == $a[0].scope end)' "${snapshot}" >/dev/null || {
        ntm_swarm::_err 'capture does not match assignment, phase, or root'; return 65
      }
      if [[ "${phase}" == start ]]; then start_json="$(cat "${snapshot}")"; else finish_json="$(cat "${snapshot}")"; fi
    done
    [[ -f "${report}" && -r "${report}" && ! -L "${report}" ]] || return 65
    snapshot="$(mktemp "${TMPDIR:-/tmp}/ntm-report.XXXXXXXX")" || return 1
    _NTM_SWARM_TEMP_FILES+=("${snapshot}")
    head -c 1048577 -- "${report}" >"${snapshot}" || return 65
    bytes="$(LC_ALL=C wc -c <"${snapshot}" | tr -d '[:space:]')" || return 1
    [[ "${bytes}" =~ ^[0-9]+$ ]] && ((bytes <= 1048576)) || return 65
    composed="$(mktemp "${TMPDIR:-/tmp}/ntm-compose.XXXXXXXX")" || return 1
    _NTM_SWARM_TEMP_FILES+=("${composed}")
    jq --argjson start "${start_json}" --argjson finish "${finish_json}" \
      '.provenance = ((.provenance // {}) + {start:$start,finish:$finish})
        | if .provenance.checks then .provenance.checks |= map(
            .comparison_to_finish = (if .source == null or $finish == null or $finish.fingerprint == null then "unknown"
              elif .source.algorithm != $finish.fingerprint.algorithm or .source.format != $finish.fingerprint.format
                or .source.scope != $finish.fingerprint.scope then "unknown"
              elif .source.value == $finish.fingerprint.value then "match" else "stale" end))
          else . end' "${snapshot}" >"${composed}" || return 65
    report="${composed}"
  fi
  if [[ "${event}" == DONE ]]; then
    mail_args=(compose --report "${report}" --seq "${seq}")
  else
    mail_args=(compose-typed --event "${event}" --payload "${report}" --seq "${seq}")
  fi
  (
    if [[ -z "${AGENT_MAIL_VALIDATOR_BIN:-}" && -n "${NTM_PROTOCOL_VALIDATOR_BIN:-}" ]]; then
      export AGENT_MAIL_VALIDATOR_BIN="${NTM_PROTOCOL_VALIDATOR_BIN}"
    fi
    unset NTM_PROTOCOL_VALIDATOR_BIN
    printf '%s\n' "${binding}" | bash "${NTM_SWARM_AGENT_MAIL}" "${mail_args[@]}"
  )
}

# Args: AGENT COORDINATOR [THREAD] [EVENTS 0|1] [ASSIGNMENT] (THREAD defaults to the session
# name). EVENTS=1 is the lean profile: a short identity block (event-identity.md)
# and the ntm-swarm-event/v1 brief, followed by an optional CLI host block,
# without the legacy ACK and inbox-poll rules.
# ASSIGNMENT implies EVENTS=1 and uses its bead ID as the thread.
ntm_swarm::brief() {
  local agent="${1:-}" coordinator="${2:-}" thread="${3:-}" events="${4:-0}"
  local assignment="${5:-}" requested_thread="${3:-}" assignment_json=""
  local session file mail_name pane_id text
  local template="${NTM_SWARM_BRIEF_TEMPLATE_FILE:-${NTM_SWARM_BRIEF_TEMPLATE}}"
  local events_brief="${NTM_SWARM_EVENTS_BRIEF_FILE:-${NTM_SWARM_EVENTS_BRIEF}}"
  [[ -z "${assignment}" ]] || events=1
  ((events != 1)) || template="${NTM_SWARM_EVENTS_IDENTITY_FILE:-${NTM_SWARM_EVENTS_IDENTITY}}"
  if ((events == 1)) && [[ -z "${assignment}" && ! -r "${events_brief}" ]]; then
    ntm_swarm::_err "event protocol brief is missing: ${events_brief}"
    return 1
  fi
  session="$(ntm_swarm::canonical_session)" || return
  thread="${thread:-${session}}"
  if [[ ! "${coordinator}" =~ ${NTM_SWARM_MAIL_NAME_RE} ]]; then
    ntm_swarm::_err "invalid coordinator name (an Agent Mail agent name, letters first): ${coordinator}"
    return 64
  fi
  if [[ ! "${thread}" =~ ${NTM_SWARM_THREAD_RE} ]]; then
    ntm_swarm::_err "invalid thread id (allowed: A-Z a-z 0-9 . _ : -, max 128): ${thread}"
    return 64
  fi
  file="$(ntm_swarm::ownership_file "${session}")" || return
  if [[ ! -f "${file}" ]]; then
    ntm_swarm::_err "no ownership record for ${session}; run spawn and register-agents first"
    return 3
  fi
  if [[ ! -r "${template}" ]]; then
    ntm_swarm::_err "protocol template is missing: ${template}"
    return 1
  fi
  mail_name="$(ntm_swarm::_state resolve --file "${file}" --table "$(agent_identity::table)" \
    --identifier "${agent}" --field mail_name)" || {
    ntm_swarm::_err "agent ${agent} has no Agent Mail name; run: ntm-swarm.sh register-agents"
    return 1
  }
  pane_id="$(ntm_swarm::_state resolve --file "${file}" --table "$(agent_identity::table)" \
    --identifier "${agent}" --field pane_id)" || return
  if [[ ! "${mail_name}" =~ ${NTM_SWARM_MAIL_NAME_RE} || ! "${pane_id}" =~ ^%[0-9]+$ ]]; then
    ntm_swarm::_err "the ownership record holds an unexpected mail name or pane id for ${agent}"
    return 1
  fi
  if [[ -n "${assignment}" ]]; then
    assignment_json="$(ntm_swarm::_assignment_brief "${assignment}" "${file}" \
      "${pane_id}" "${mail_name}" "${coordinator}" "${requested_thread}")" || return
    thread="$(printf '%s\n' "${assignment_json}" | jq -r '.assignment.bead.id')" || return 1
  fi
  text="$(cat -- "${template}")" || return 1
  text="$(ntm_swarm::_fill "${text}" '{{agent_name}}' "${mail_name}")"
  text="$(ntm_swarm::_fill "${text}" '{{project_key}}' "${NTM_SWARM_PROJECT_NAME}")"
  text="$(ntm_swarm::_fill "${text}" '{{coordinator}}' "${coordinator}")"
  text="$(ntm_swarm::_fill "${text}" '{{thread_id}}' "${thread}")"
  text="$(ntm_swarm::_fill "${text}" '{{session}}' "${session}")"
  text="$(ntm_swarm::_fill "${text}" '{{pane_id}}' "${pane_id}")"
  printf '%s\n' "${text}"
  # The lane's recorded role and its persona text appear before the protocol in
  # both plain `brief` (used by `dispatch-round`) and `brief --events`, so a
  # lane that was cleared or relaunched gets its role back and brief-only hosts
  # (Antigravity, Copilot) receive their persona in every workflow.
  # Only an explicitly chosen role (#ROLE, recorded with its digest) is printed;
  # a lane on its CLI's default role gets no role text, preserving exact output.
  local agent_record role="" digest="" agent_gen="" rec_gen="" cli="" persona="" actual_digest=""
  agent_record="$(ntm_swarm::_state resolve --file "${file}" --table "$(agent_identity::table)" \
    --identifier "${agent}" --field record)" || return $?
  role="$(printf '%s\n' "${agent_record}" | jq -r '.role // empty')" || return 1
  digest="$(printf '%s\n' "${agent_record}" | jq -r '.persona_sha256 // empty')" || return 1
  agent_gen="$(printf '%s\n' "${agent_record}" | jq -r '.persona_generation // empty')" || return 1
  rec_gen="$(jq -r '.persona_generation // empty' "${file}" 2>/dev/null)" || return 1
  cli="$(printf '%s\n' "${agent_record}" | jq -r '.cli // empty')" || return 1
  # Always verify session persona snapshot binding & receipt before emitting output!
  ntm_swarm::_verify_persona_snapshot_binding "${file}" "${session}" "${digest}" || return $?
  if [[ -n "${digest}" ]]; then
    if [[ ! "${role}" =~ ^[a-z][a-z0-9-]{0,31}$ || "${role}" == "none" ]]; then
      ntm_swarm::_err "invalid recorded persona role '${role}' for ${agent}"
      return 1
    fi
    if [[ -n "${agent_gen}" || -n "${rec_gen}" ]]; then
      if [[ -n "${agent_gen}" && -n "${rec_gen}" && "${agent_gen}" != "${rec_gen}" ]]; then
        ntm_swarm::_err "agent ${agent} persona_generation disagrees with session persona_generation"
        return 3
      fi
      printf '\n## Your role: %s\n\n%s' "${role}" "${_NTM_SWARM_VERIFIED_LANE_BODY}"
    else
      # Legacy pre-snapshot record: read assets/personas/<role>.md with drift warning.
      persona="${NTM_SWARM_PERSONA_DIR}/${role}.md"
      if [[ ! -f "${persona}" || ! -r "${persona}" || -L "${persona}" ]]; then
        ntm_swarm::_err "persona file for role ${role} is missing, unreadable, or a symlink: ${persona}"
        return 1
      fi
      actual_digest="$(ntm_swarm::_sha256 <"${persona}")" || return 1
      if [[ "${actual_digest}" != "${digest}" ]]; then
        printf 'ntm_swarm: warning: persona %s changed since spawn; the brief carries the current text, the launch persona the old one\n' \
          "${role}" >&2
      fi
      printf '\n## Your role: %s\n\n' "${role}"
      awk 'NR == 1 && /^# / { next } NR == 2 && /^$/ { next } { print }' "${persona}" || return 1
    fi
  fi
  if ((events == 1)); then
    printf '\n'
    if [[ -n "${assignment}" ]]; then
      cat -- "${NTM_SWARM_ASSIGNMENT_BRIEF}" || return 1
      local assignment_root assignment_root_json
      assignment_root="$(ntm_swarm::_state workspace-root --file "${file}" --pane "${pane_id}" 2>/dev/null)" || assignment_root=""
      if [[ -n "${assignment_root}" ]]; then
        assignment_root_json="$(jq -nc --arg root "${assignment_root}" '$root')" || return 1
      else
        assignment_root_json=null
      fi
      printf '\nAssigned source root (JSON; null means unavailable): %s\n' "${assignment_root_json}"
      # shellcheck disable=SC2016 # Code fences are literal Markdown.
      printf '\n```json\n%s\n```\n' "${assignment_json}"
    else
      cat -- "${events_brief}" || return 1
    fi
    # Host guidance is separate from the role persona and follows the event
    # or assignment contract. Older installs and hosts without a block keep
    # the same brief.
    local host="" host_brief
    case "${cli}" in
      claude-code) host=claude ;;
      codex-cli) host=codex ;;
      antigravity) host=agy ;;
      copilot-cli) host=copilot ;;
    esac
    if [[ -n "${host}" ]]; then
      host_brief="$(dirname -- "${events_brief}")/hosts/${host}-worker.md"
      if [[ -f "${host_brief}" && -r "${host_brief}" ]]; then
        printf '\n'
        cat -- "${host_brief}" || return 1
      fi
    fi
  fi
}

# ntm_swarm::_events_file FILE — the session's event ledger next to the record:
# {seq: {"<swarm>:r<round>:<lane>:<nonce>:<EVENT>[:<direction>]": delivered seq},
#  pending: {"<same key>": composed envelope}, last: {"<slot>": last event}}.
ntm_swarm::_events_file() {
  printf '%s/events.json\n' "${1%/*}"
}

# ntm_swarm::event — send one ntm-swarm-event/v1 packet as an owned agent (the
# am fallback; agents with the agent-mail MCP server send it themselves). The
# packet is composed by agent_mail.sh event --compose-only and sent with the
# shell state helper's am-send, keeping every recipient, the thread, the
# importance, ack_required, and the event_id as the idempotency key.
# Args: AGENT EVENT --swarm S --round N --lane L --nonce HEX --to NAME[,NAME]
#       [--seq N] [--thread ID] [--field k=v]... [--report PATH]
# Without --seq, seq is one above the session's last delivered seq for the same
# swarm, round, lane, nonce, and event (and direction); a send whose outcome was
# not confirmed is resent unchanged (same event_id, ts, and body) by the next call.
ntm_swarm::event() {
  local agent="${1:-}" event="${2:-}" file ledger mail_name seq="" key direction="" swarm="" round="" lane="" nonce=""
  local envelope sent arg previous="" next_value=0 delivered rc=0 body slot
  local -a pass=() send_args=()
  shift 2 || {
    ntm_swarm::_err "event requires AGENT EVENT and options"
    return 64
  }
  for arg in "$@"; do
    if ((next_value == 1)); then
      case "${previous}" in
        --seq) seq="${arg}" ;;
        --swarm) swarm="${arg}" ;;
        --round) round="${arg}" ;;
        --lane) lane="${arg}" ;;
        --nonce) nonce="${arg}" ;;
        --field) [[ "${arg}" == direction=* ]] && direction="${arg#direction=}" ;;
      esac
      next_value=0
      [[ "${previous}" == --seq ]] || pass+=("${previous}" "${arg}")
      continue
    fi
    case "${arg}" in
      --seq | --swarm | --round | --lane | --nonce | --to | --thread | --field | --report)
        previous="${arg}"
        next_value=1
        ;;
      --compose-only | --report-stdin | --project | --agent | --project=* | --agent=* | --compose-only=*)
        ntm_swarm::_err "event sets ${arg%%=*} itself (the session project and the agent's mail name)"
        return 64
        ;;
      *)
        ntm_swarm::_err "unknown event option: ${arg} (use --opt VALUE)"
        return 64
        ;;
    esac
  done
  if ((next_value == 1)); then
    ntm_swarm::_err "${previous} requires a value"
    return 64
  fi
  file="$(ntm_swarm::ownership_file)" || return
  if [[ ! -f "${file}" ]]; then
    ntm_swarm::_err "no ownership record; run spawn and register-agents first"
    return 3
  fi
  mail_name="$(ntm_swarm::_state resolve --file "${file}" --table "$(agent_identity::table)" \
    --identifier "${agent}" --field mail_name)" || {
    ntm_swarm::_err "agent ${agent} has no Agent Mail name; run: ntm-swarm.sh register-agents"
    return 1
  }
  slot="$(ntm_swarm::_state resolve --file "${file}" --table "$(agent_identity::table)" \
    --identifier "${agent}" --field slot)" || slot="${agent}"
  ledger="$(ntm_swarm::_events_file "${file}")"
  [[ -f "${ledger}" ]] || printf '{"seq": {}, "pending": {}, "last": {}}\n' >"${ledger}"
  key="${swarm}:r${round}:${lane}:${nonce}:${event}${direction:+:${direction}}"
  envelope="$(jq -c --arg k "${key}" '.pending[$k] // empty' "${ledger}")" || return 1
  if [[ -n "${envelope}" && -n "${seq}" && "$(printf '%s\n' "${envelope}" | jq -r '.body.seq')" != "${seq}" ]]; then
    envelope=""
  fi
  if [[ -n "${envelope}" ]]; then
    ntm_swarm::_err "resending the unconfirmed ${event} $(printf '%s\n' "${envelope}" | jq -r '.event_id') unchanged"
  else
    if [[ -z "${seq}" ]]; then
      delivered="$(jq -r --arg k "${key}" '.seq[$k] // 0' "${ledger}")" || return 1
      seq=$((delivered + 1))
    fi
    envelope="$(bash "${NTM_SWARM_AGENT_MAIL}" event "${event}" --project "${NTM_SWARM_PROJECT_NAME}" \
      --agent "${mail_name}" --seq "${seq}" ${pass[@]+"${pass[@]}"} --compose-only)" || return
    (umask 077 && jq -c --arg k "${key}" --argjson e "${envelope}" '.pending[$k] = $e' "${ledger}" >"${ledger}.tmp" \
      && mv -f -- "${ledger}.tmp" "${ledger}") || return 1
  fi
  send_args=(am-send --file "${file}" --table "$(agent_identity::table)" --sender "${agent}"
  --subject "$(printf '%s\n' "${envelope}" | jq -r '.subject')"
  --thread "$(printf '%s\n' "${envelope}" | jq -r '.thread')"
  --importance "$(printf '%s\n' "${envelope}" | jq -r '.importance')"
  --idempotency-key "$(printf '%s\n' "${envelope}" | jq -r '.event_id')")
  while IFS= read -r arg; do
    [[ -n "${arg}" ]] && send_args+=(--to "${arg}")
  done <<<"$(printf '%s\n' "${envelope}" | jq -r '.to[]')"
  if printf '%s\n' "${envelope}" | jq -e '.ack_required == true' >/dev/null; then
    send_args+=(--ack-required)
  fi
  body="$(printf '%s\n' "${envelope}" | jq -r '.body_md')"
  sent="$(bash "${NTM_SWARM_STATE_SH}" "${send_args[@]}" <<<"${body}")" || rc=$?
  if ((rc != 0)); then
    ntm_swarm::_err "the ${event} send was not confirmed; the next call resends it unchanged"
    return "${rc}"
  fi
  printf '%s\n' "${sent}"
  (umask 077 && jq -c --arg k "${key}" --arg slot "${slot}" --argjson e "${envelope}" --arg at "$(date -u +%Y-%m-%dT%H:%M:%SZ)" \
    '.seq[$k] = ([(.seq[$k] // 0), $e.body.seq] | max) | del(.pending[$k])
     | .last[$slot] = {event: $e.body.event, seq: $e.body.seq, event_id: $e.event_id, at: $at,
         summary: ($e.body.fields.summary // $e.body.fields.step // $e.body.fields.detail // $e.body.fields.task // null),
         status_summary: (if $e.body.event == "STATUS" then ($e.body.fields.summary // $e.body.fields.step) else null end)}' \
    "${ledger}" >"${ledger}.tmp" && mv -f -- "${ledger}.tmp" "${ledger}") \
    || ntm_swarm::_err "sent, but the session event ledger was not updated"
}

# ntm_swarm::status_view SESSION FILE — print the ownership record with a
# read-only pane view: each pane's recorded mode (mode_effective), the mode its
# CLI process shows (mode_observed, null when unknown), NTM's working state, and
# the last event the session sent for it (with the latest STATUS summary);
# warning worker_yolo_mode when a pane runs yolo. Nothing is written.
ntm_swarm::status_view() {
  local session="$1" file="$2" dir="${2%/*}" record modes='{}' ledger='{}' config status_json="" view='[]' warnings='[]'
  local workspace='null' hint
  local slot pane pane_index rec_started live_started gen_match working observed effective last trust_screen screen listing cli_running
  record="$(cat -- "${file}")" || return 1
  workspace="$(ntm_workspace::load "${file}")" || return
  listing="$(ntm_swarm::_tmux list-panes -a -F $'#{pane_id}\t#{session_name}\t#{pane_current_command}' 2>/dev/null)" \
    || listing=""
  # A spawn whose launcher died (a host restart, a killed shell) leaves the
  # record at spawning: its panes may be half started, so do not reuse it.
  if printf '%s\n' "${record}" | jq -e '.status == "spawning"' >/dev/null 2>&1 \
    && ! ntm_swarm::_record_owner_alive "${record}"; then
    hint='the spawn did not finish; run cleanup SESSION and spawn again'
    if [[ "${workspace}" != null ]]; then hint="$(ntm_swarm::_lifecycle_hint native '')"; fi
    warnings="$(printf '%s\n' "${warnings}" | jq -c --arg hint "${hint}" '. + [{code: "spawn_interrupted", hint:$hint}]')"
  fi
  [[ -f "${dir}/modes.json" ]] && modes="$(jq -c '.panes // {}' "${dir}/modes.json" 2>/dev/null || printf '{}')"
  [[ -f "${dir}/events.json" ]] && ledger="$(jq -c '.last // {}' "${dir}/events.json" 2>/dev/null || printf '{}')"
  config="$(ntm_swarm::ensure_config 2>/dev/null)" || config=""
  if [[ -n "${config}" ]]; then
    status_json="$(ntm_swarm::_status_json "${session}" "${config}" 2>/dev/null)" || status_json=""
  fi
  while IFS=$'\t' read -r slot pane pane_index rec_started; do
    [[ -n "${slot}" && "${pane}" =~ ^%[0-9]+$ ]] || continue
    # NTM does not classify Agy's folder-trust screen; read the pane for it.
    trust_screen=null
    if [[ -n "${config}" ]] \
      && screen="$(ntm_swarm::_detect_screen_text "${session}" "${pane}" "${pane_index}" "${config}")"; then
      if ntm_swarm::_trust_screen_active "${screen}"; then trust_screen=true; else trust_screen=false; fi
    fi
    working=null
    if [[ -n "${config}" ]] && working="$(ntm_swarm::_ntm --config "${config}" "--robot-is-working=${session}" \
      "--panes=${pane}" 2>/dev/null | jq -c '[(.panes // {}) | .[] | objects
        | {is_working, is_idle, recommendation}] | if length == 1 then .[0] else null end' 2>/dev/null)"; then
      [[ -n "${working}" ]] || working=null
    else
      working=null
    fi
    observed="$(ntm_swarm::_observed_mode "${pane}")"
    effective="$(printf '%s\n' "${modes}" | jq -r --arg p "${pane}" '.[$p].mode_effective // "default"')"
    last="$(printf '%s\n' "${ledger}" | jq -c --arg s "${slot}" '.[$s] // null')"
    cli_running="$(ntm_swarm::_cli_running "${listing}" "${session}" "${pane}")"
    live_started=""
    if [[ -n "${status_json}" ]]; then
      live_started="$(printf '%s\n' "${status_json}" | jq -r --arg p "${pane}" \
        '([(.panes // .agents // [])[] | select(type == "object" and .pane_id == $p) | (.pane_started_at // "")] | first) // ""' 2>/dev/null)" || live_started=""
    fi
    gen_match=null
    if [[ -n "${live_started}" && -n "${rec_started}" ]]; then
      if [[ "${live_started}" == "${rec_started}" ]]; then
        gen_match=true
      else
        gen_match=false
      fi
    elif [[ "${cli_running}" == "gone" ]]; then
      gen_match=false
    fi
    case "${cli_running}" in
      false) warnings="$(printf '%s\n' "${warnings}" | jq -c --arg p "${pane}" '. + [{code: "cli_not_running", pane_id: $p}]')" ;;
      gone) warnings="$(printf '%s\n' "${warnings}" | jq -c --arg p "${pane}" '. + [{code: "pane_gone", pane_id: $p}]')" ;;
    esac
    view="$(printf '%s\n' "${view}" | jq -c --arg slot "${slot}" --arg pane "${pane}" --arg effective "${effective}" \
      --arg observed "${observed}" --argjson working "${working}" --argjson last "${last}" \
      --argjson trust_screen "${trust_screen}" --arg cli "${cli_running}" \
      --arg live_started "${live_started}" --argjson gen_match "${gen_match}" \
      '. + [{slot: $slot, pane_id: $pane, mode_effective: $effective,
             mode_observed: (if $observed == "" then null else $observed end), working: $working,
             trust_screen: $trust_screen,
             cli_running: (if $cli == "true" then true elif $cli == "false" or $cli == "gone" then false else null end),
             pane_alive: (if $cli == "gone" then false elif $cli == "" then null else true end),
             pane_started_at: (if $live_started == "" then null else $live_started end),
             generation_matches_record: $gen_match,
             last_event: ($last | if . == null then null else {event, seq, event_id, at} end),
             status_summary: ($last.status_summary // null)}]')" || return 1
    if [[ "${effective}" == yolo || "${observed}" == yolo ]]; then
      warnings="$(printf '%s\n' "${warnings}" | jq -c --arg p "${pane}" '. + [{code: "worker_yolo_mode", pane_id: $p}]')"
    fi
    if [[ "${trust_screen}" == true ]]; then
      warnings="$(printf '%s\n' "${warnings}" | jq -c --arg p "${pane}" '. + [{code: "trust_screen", pane_id: $p}]')"
    fi
  done <<<"$(printf '%s\n' "${record}" | jq -r '(.agents // {}) | to_entries[]
    | [.key, (.value.pane_id // ""), ((.value.pane_index // "") | tostring), (.value.pane_started_at // "")] | @tsv')"
  # Compact JSON by default (token economy); pipe through jq for a pretty view.
  printf '%s\n' "${record}" | jq -cS --argjson view "${view}" --argjson warnings "${warnings}" --argjson workspace "${workspace}" \
    '. + {pane_view: $view, warnings: $warnings}
     + (if $workspace == null then {} else {workspace:$workspace,
         warnings:($warnings + [{code:"worktree_writers_unreconciled",hint:"retain leases and checkouts; automatic cleanup unavailable"}])} end)'
}

# ntm_swarm::_cli_running LISTING SESSION PANE — from a tmux "pane_id<TAB>session
# <TAB>command" listing, print true (the pane runs a program other than a shell),
# false (the pane is back at a shell: its CLI never started or quit), gone (no
# such pane in SESSION), or nothing when tmux could not list.
ntm_swarm::_cli_running() {
  local listing="$1" session="$2" pane="$3" id name command
  [[ -n "${listing}" ]] || return 0
  while read -r id name command; do
    [[ "${id}" == "${pane}" ]] || continue
    if [[ "${name}" != "${session}" ]]; then
      printf 'gone\n'
    elif [[ "${command}" =~ ${NTM_SWARM_SHELL_RE} ]]; then
      printf 'false\n'
    elif [[ -n "${command}" ]]; then
      printf 'true\n'
    fi
    return 0
  done <<<"${listing}"
  printf 'gone\n'
}

# ntm_swarm::_record_owner_alive RECORD_JSON — true while the process that wrote
# the record (spawner_pid) still runs.
ntm_swarm::_record_owner_alive() {
  local pid
  pid="$(printf '%s\n' "$1" | jq -r '.spawner_pid // .owner_pid // empty' 2>/dev/null)" || pid=""
  [[ "${pid}" =~ ^[0-9]+$ ]] && kill -0 "${pid}" 2>/dev/null
}

# ntm_swarm::_session_health SESSION FILE — one line for spawn's exit 3: whether
# the existing session is a healthy front-door session that can be reused.
ntm_swarm::_session_health() {
  local session="$1" file="$2" record listing pane total=0 running=0 status workspace
  if [[ ! -f "${file}" ]]; then
    printf 'it has no ownership record here (a native or foreign session): not reusable\n'
    return 0
  fi
  record="$(cat -- "${file}" 2>/dev/null)" || record='{}'
  status="$(printf '%s\n' "${record}" | jq -r '.status // "unknown"' 2>/dev/null)" || status=unknown
  listing="$(ntm_swarm::_tmux list-panes -a -F $'#{pane_id}\t#{session_name}\t#{pane_current_command}' 2>/dev/null)" \
    || listing=""
  while IFS= read -r pane; do
    [[ "${pane}" =~ ^%[0-9]+$ ]] || continue
    total=$((total + 1))
    [[ "$(ntm_swarm::_cli_running "${listing}" "${session}" "${pane}")" == true ]] && running=$((running + 1))
  done <<<"$(printf '%s\n' "${record}" | jq -r '(.agents // {})[] | objects | .pane_id // empty' 2>/dev/null)"
  if [[ "$(jq -r '.workspace_mode // "shared"' <<<"${record}")" == native ]]; then
    workspace="$(ntm_workspace::load "${file}")" || workspace=null
    if [[ "${status}" == running && "${total}" -gt 0 && "${running}" -eq "${total}" ]] \
      && jq -e '.phase == "bound"' <<<"${workspace}" >/dev/null; then
      printf 'record status running, %s/%s panes run a CLI, workspace recorded bound; inspect fresh status and dispatch proof before reuse; %s\n' \
        "${running}" "${total}" "$(ntm_swarm::_lifecycle_hint native '')"
    else
      printf 'record status %s, %s/%s panes run a CLI: not reusable; %s\n' \
        "${status}" "${running}" "${total}" "$(ntm_swarm::_lifecycle_hint native '')"
    fi
    return 0
  fi
  if [[ "${status}" == spawning ]] && ! ntm_swarm::_record_owner_alive "${record}"; then
    printf 'record status spawning but its spawn is gone (interrupted), %s/%s panes run a CLI: not reusable; run cleanup %s\n' \
      "${running}" "${total}" "${session}"
  elif [[ "${status}" == running && "${total}" -gt 0 && "${running}" -eq "${total}" ]]; then
    printf 'record status running, %s/%s panes run a CLI: healthy; reuse it (status, register-agents, send) or run cleanup %s first\n' \
      "${running}" "${total}" "${session}"
  else
    printf 'record status %s, %s/%s panes run a CLI: not reusable; check status %s, then run cleanup %s\n' \
      "${status}" "${running}" "${total}" "${session}" "${session}"
  fi
}

# ntm_swarm::status_native SESSION CONFIG — ntm's status of a session this front
# door did not spawn (an agyx lane is spawned natively), plus a read-only pane_view
# with each pane's working state and dialog class. A failed read leaves null. When
# the replies cannot be merged, ntm's status prints as it came.
ntm_swarm::status_native() {
  local session="$1" config="$2" status working dialogs
  status="$(ntm_swarm::_ntm --config "${config}" status "${session}" --json)" || return
  working="$(ntm_swarm::_ntm --config "${config}" "--robot-is-working=${session}" 2>/dev/null)" || working=""
  dialogs="$(ntm_swarm::_ntm --config "${config}" "--robot-dialogs=${session}" 2>/dev/null)" || dialogs=""
  [[ -n "${working}" ]] || working='{}'
  [[ -n "${dialogs}" ]] || dialogs='{}'
  printf '%s\n' "${status}" | jq -cS --argjson working "${working}" --argjson dialogs "${dialogs}" '
    . + {pane_view: [(.panes // [])[] | . as $pane | {
      pane_id: $pane.pane_id,
      working: (($working.panes // {} | if type == "object" then . else {} end)[($pane.index // -1) | tostring]
        | if type == "object" then {is_working, is_idle, recommendation} else null end),
      dialog: ([($dialogs.panes // [] | if type == "array" then . else [] end)[]
        | select(.target == $pane.pane_id) | .dialog.class // empty][0] // null)}]}' 2>/dev/null \
    || printf '%s\n' "${status}"
}

# ntm_swarm::_watch_pane_state SESSION PANE CONFIG — one pane's state for watch:
# DIALOG:<class>, TRUST-SCREEN, RATE-LIMITED, working, idle, or unknown.
# NTM reports a folder-trust screen it does not classify (Agy's) as working or
# idle, so those two states read the screen. Read-only.
ntm_swarm::_watch_pane_state() {
  local session="$1" pane="$2" config="$3" state pane_index screen
  state="$(ntm_swarm::_watch_pane_state_raw "$@")"
  case "${state}" in
    working | idle)
      pane_index="$(ntm_swarm::_tmux display-message -p -t "${pane}" '#{pane_index}' 2>/dev/null)" || pane_index=""
      if screen="$(ntm_swarm::_detect_screen_text "${session}" "${pane}" "${pane_index}" "${config}")"; then
        if ntm_swarm::_screen_working "${screen}"; then
          # NTM can call a busy pane idle; a spinner with no dialog row means working.
          state=working
        elif ntm_swarm::_trust_screen_active "${screen}"; then
          state=TRUST-SCREEN
        elif ntm_swarm::_survey_screen_active "${screen}"; then
          state=DIALOG:feedback_survey
        elif ntm_swarm::_modal_screen_active "${screen}"; then
          # NTM 1.38 calls a Claude pane at an approval dialog idle.
          state=DIALOG:approval
        fi
      fi
      ;;
  esac
  printf '%s\n' "${state}"
}

# ntm_swarm::_watch_pane_state_raw SESSION PANE CONFIG — NTM's view of one pane:
# DIALOG:<class>, RATE-LIMITED, working, idle, or unknown. Read-only.
ntm_swarm::_watch_pane_state_raw() {
  local session="$1" pane="$2" config="$3" class working pane_index
  # The shared filter reads both reply shapes (a list, or a map keyed by pane index).
  pane_index="$(ntm_swarm::_tmux display-message -p -t "${pane}" '#{pane_index}' 2>/dev/null)" || pane_index=""
  class="$(ntm_swarm::_classify_dialog "${session}" "${pane}" "${pane_index}" "${config}" 2>/dev/null \
    | jq -r '.classification // "none"' 2>/dev/null)" || class=unknown
  case "${class}" in
    none | unknown | '') ;;
    *)
      printf 'DIALOG:%s\n' "${class}"
      return 0
      ;;
  esac
  working="$(ntm_swarm::_ntm --config "${config}" "--robot-is-working=${session}" "--panes=${pane}" 2>/dev/null \
    | jq -r '[(.panes // {}) | .[] | objects][0]
        | if .is_rate_limited then "RATE-LIMITED" elif .is_working then "working"
          elif .is_idle then "idle" else (.observation_state // "unknown") end' 2>/dev/null)" || working=unknown
  printf '%s\n' "${working:-unknown}"
}

# ntm_swarm::_watch_read_sources DIR CONFIG LEAD SESSIONS — refresh each session's
# status, each pane's state, and the inbox in DIR. Robot calls can take seconds, so
# they run in parallel. A failed read keeps the last good value, so it cannot look
# like a change.
ntm_swarm::_watch_read_sources() {
  local dir="$1" config="$2" lead="$3" sessions="$4" session lane pane mail state _rest
  for session in ${sessions}; do
    ntm_swarm::_ntm --config "${config}" status "${session}" --json >"${dir}/${session}.json" 2>/dev/null &
  done
  while read -r lane pane session mail _rest; do
    (
      state="$(ntm_swarm::_watch_pane_state "${session}" "${pane}" "${config}")"
      if [[ "${state}" != unknown ]]; then
        printf '%s\n' "${state}" >"${dir}/${lane}.state"
      fi
    ) &
  done <"${dir}/lanes"
  wait
  if bash "${NTM_SWARM_AGENT_MAIL}" inbox --project "${NTM_SWARM_PROJECT_NAME}" --agent "${lead}" --limit 100 \
    >"${dir}/inbox.new" 2>/dev/null && jq -e 'type == "array"' "${dir}/inbox.new" >/dev/null 2>&1; then
    mv -f -- "${dir}/inbox.new" "${dir}/inbox.json"
  fi
}

# ntm_swarm::_watch_print_mail DIR CURSOR_FILE — print each message after
# _NTM_SWARM_WATCH_AFTER, oldest first, skipping the liveness sender. Lane events
# are mail, so their subjects appear here. Advances the cursor file.
ntm_swarm::_watch_print_mail() {
  local dir="$1" cursor_file="$2" id from subject
  [[ -f "${dir}/inbox.json" ]] || return 0
  if [[ -z "${_NTM_SWARM_WATCH_AFTER}" ]]; then
    _NTM_SWARM_WATCH_AFTER="$(cat -- "${cursor_file}" 2>/dev/null || :)"
    if [[ -z "${_NTM_SWARM_WATCH_AFTER}" ]]; then
      _NTM_SWARM_WATCH_AFTER="$(jq -r '[.[].id] | max // 0' "${dir}/inbox.json")"
    fi
  fi
  jq -r --argjson after "${_NTM_SWARM_WATCH_AFTER}" '[.[] | select(.id > $after)] | sort_by(.id) | .[]
    | [.id, .from, .subject] | @tsv' "${dir}/inbox.json" >"${dir}/new-mail" 2>/dev/null || return 0
  while IFS=$'\t' read -r id from subject; do
    _NTM_SWARM_WATCH_AFTER="${id}"
    printf '%s\n' "${id}" >"${cursor_file}"
    # Skip the liveness sender and the server's contact-request notices.
    if [[ "${from}" != AirTrafficControl && "${subject}" != "Contact request from "* ]]; then
      printf '%s  %s: %s\n' "$(date -u +%H:%M:%SZ)" "${from}" "${subject}"
    fi
  done <"${dir}/new-mail"
}

# ntm_swarm::watch ROUND_DIR --lead NAME [options] — watch one round.
#
# --format lines (the default) prints one line per change and nothing else, for
# CLI monitors and low token use. It runs agent_mail.sh watch, which reads the
# lead's delivery events from a cursor (no inbox refetch), checks each
# ntm-swarm-event/v1 packet against the lane's swarm, round, nonce, and seq,
# writes a Pattern B report from DONE fields.report_json, checks report files,
# and prints EVENT, REPORT, REPORT-INVALID, REPORT-STALE, PARTIAL, DIALOG (class
# trust_screen for a folder-trust screen), ACK-TIMEOUT, CURSOR-GAP, WATCH-WARN,
# WATCH-END, WATCH-TIMEOUT, and WATCH-BLOCKED lines. WATCH-END needs the END line
# in lanes.txt.
# The swarm name is --swarm, then '# swarm=S' in lanes.txt, then the round
# folder's parent (with a WATCH-WARN: packets naming another swarm are refused).
#
# --format table (implied by --bead, --report-dir, --report-prefix, or
# --heartbeat; --mail-after applies to both formats) is the human view: a lane
# table on each change and heartbeat,
# and each new message as it arrives. A lane is done on a DONE event in the
# subject form of the event protocol, or on the plain subject "DONE <bead>
# <mail-name>". A pane state is DIALOG:<class>, TRUST-SCREEN, RATE-LIMITED,
# working, idle, PANE-GONE, or STATUS-ERROR.
#
# Read-only, apart from cursors, the front door's scratch, and (lines) the
# Pattern B report files. Exit 0 when every lane is done (WATCH-END), 6 at the
# time limit (WATCH-TIMEOUT) or unresolved gap/quarantine block (WATCH-BLOCKED),
# 64 on bad usage.
ntm_swarm::watch() {
  local only="" until="" arg format=lines
  local -a dirs=() passthru=()
  while (($# > 0)); do
    arg="$1"
    case "${arg}" in
      --only | --until)
        if [[ -z "${2:-}" ]]; then
          ntm_swarm::_err "${arg} requires a value"
          return 64
        fi
        if [[ ! "$2" =~ ^([A-Za-z][A-Za-z0-9_-]*(:[A-Za-z0-9._-]+)?|\*:[A-Za-z0-9._-]+)(,([A-Za-z][A-Za-z0-9_-]*(:[A-Za-z0-9._-]+)?|\*:[A-Za-z0-9._-]+))*$ ]]; then
          ntm_swarm::_err "${arg} takes KIND[:LANE] or *:LANE items separated by commas, such as REPORT,DIALOG, REPORT:codex-luna, or *:codex-luna"
          return 64
        fi
        if [[ "${arg}" == --only ]]; then only="$2"; else until="$2"; fi
        shift 2
        ;;
      --once | --from-start | --strict-review)
        passthru+=("${arg}")
        shift
        ;;
      --*)
        [[ "${arg}" != --format || "${2:-}" != table ]] || format=table
        case "${arg}" in
          --bead | --report-dir | --report-prefix | --heartbeat) format=table ;;
        esac
        passthru+=("${arg}")
        if [[ -n "${2+x}" ]]; then
          passthru+=("$2")
          shift
        fi
        shift
        ;;
      *)
        dirs+=("${arg}")
        shift
        ;;
    esac
  done
  if ((${#dirs[@]} <= 1)) && [[ -z "${only}${until}" ]]; then
    ntm_swarm::_watch_one ${dirs[@]+"${dirs[@]}"} ${passthru[@]+"${passthru[@]}"}
    return
  fi
  if [[ "${format}" == table ]]; then
    ntm_swarm::_err "--only, --until, and several ROUND_DIRs apply to --format lines"
    return 64
  fi
  if ((${#dirs[@]} == 0)); then
    ntm_swarm::_err "watch requires a ROUND_DIR with lanes.txt"
    return 64
  fi
  ntm_swarm::_watch_many "${only}" "${until}" "${dirs[@]}" -- ${passthru[@]+"${passthru[@]}"}
}

# ntm_swarm::_watch_line_matches LINE ITEMS — succeed when LINE matches one of
# the comma-separated KIND[:LANE] items. A kind matches the line's first word
# (REPORT matches REPORT, INVALID matches EVENT-INVALID and REPORT-INVALID) or,
# for an EVENT line, its event name (NACK, BLOCKED, ISSUE, CONTRACT, DONE...).
# LANE, when given, must be the line's second word. The kind * matches every
# line of that lane (*:codex-luna): one watcher with a per-lane filter is how a
# lead follows one lane, since a second watcher of a round is refused.
ntm_swarm::_watch_line_matches() {
  local line="$1" items="$2" item kind lane first second third
  local -a list=()
  read -r first second third _ <<<"${line}"
  IFS=, read -r -a list <<<"${items}"
  for item in ${list[@]+"${list[@]}"}; do
    kind="${item%%:*}"
    lane=""
    [[ "${item}" != *:* ]] || lane="${item#*:}"
    if [[ "${kind}" == '*' ]]; then
      [[ "${second}" == "${lane}" ]] && return 0
      continue
    fi
    if [[ "${first}" == "${kind}" || "${first}" == *"-${kind}" ||
      ("${first}" == EVENT && "${third}" == "${kind}") ]]; then
      [[ -z "${lane}" || "${second}" == "${lane}" ]] && return 0
    fi
  done
  return 1
}

# ntm_swarm::_watch_many ONLY UNTIL DIR... -- OPTION... — watch several rounds
# (or one round with a filter) as one stream. Each round runs its own
# _watch_one in a job of its own; with more than one round every line starts
# with the round folder's name. ONLY keeps the matching lines (WATCH-END,
# WATCH-TIMEOUT, and WATCH-BLOCKED always pass); UNTIL stops at the first matching line, prints
# WATCH-UNTIL ITEMS, stops every watcher, and exits 0. Otherwise the exit is 0
# when every round ended with WATCH-END, else the first non-zero round exit.
ntm_swarm::_watch_many() {
  local only="$1" until="$2" dir tmp fifo label line body rc=0 round_rc pid stop
  shift 2
  local -a dirs=() opts=() pids=()
  while (($# > 0)) && [[ "$1" != -- ]]; do
    dirs+=("$1")
    shift
  done
  [[ "${1:-}" != -- ]] || shift
  opts=("$@")
  (umask 077 && mkdir -p -- "${NTM_SWARM_SCRATCH_DIR}") || return 1
  tmp="$(mktemp -d "${NTM_SWARM_SCRATCH_DIR}/watch-many.XXXXXX")" || return 1
  _NTM_SWARM_WATCH_MANY_DIR="${tmp}"
  fifo="${tmp}/lines"
  mkfifo "${fifo}" || return 1
  # Job control gives each watcher its own process group, so stopping one
  # stops its agent_mail.sh child too.
  set -m
  for dir in "${dirs[@]}"; do
    label=""
    ((${#dirs[@]} == 1)) || label="${dir%/}"
    label="${label##*/}"
    (
      round_rc=0
      ntm_swarm::_watch_one "${dir}" ${opts[@]+"${opts[@]}"} 2>&1 || round_rc=$?
      printf 'WATCH-EXIT rc=%s\n' "${round_rc}"
    ) </dev/null | while IFS= read -r line; do
      printf '%s%s\n' "${label:+${label} }" "${line}"
    done >"${fifo}" &
    pids+=("$!")
    _NTM_SWARM_WATCH_PIDS+=("$!")
  done
  set +m
  while IFS= read -r line; do
    body="${line}"
    if ((${#dirs[@]} > 1)); then body="${line#* }"; fi
    case "${body}" in
      'WATCH-EXIT rc='*)
        round_rc="${body#WATCH-EXIT rc=}"
        if ((rc == 0)) && [[ "${round_rc}" =~ ^[0-9]+$ ]] && ((round_rc != 0)); then rc="${round_rc}"; fi
        continue
        ;;
    esac
    # --until is checked before --only, so a stop line the display filter would
    # hide still stops the watch (and is printed).
    stop=0
    if [[ -n "${until}" ]] && ntm_swarm::_watch_line_matches "${body}" "${until}"; then
      stop=1
    fi
    if ((stop == 0)) && [[ -n "${only}" ]] && [[ "${body}" != WATCH-END* && "${body}" != WATCH-TIMEOUT* && "${body}" != WATCH-BLOCKED* ]] \
      && [[ "${body}" != *": error"* && "${body}" != *": warning"* ]] \
      && ! ntm_swarm::_watch_line_matches "${body}" "${only}"; then
      continue
    fi
    printf '%s\n' "${line}"
    if ((stop == 1)); then
      printf 'WATCH-UNTIL %s\n' "${until}"
      for pid in "${pids[@]}"; do
        kill -TERM -- "-${pid}" 2>/dev/null || kill -TERM "${pid}" 2>/dev/null || :
      done
      rc=0
      break
    fi
  done <"${fifo}"
  wait 2>/dev/null || :
  rm -rf -- "${tmp}"
  _NTM_SWARM_WATCH_PIDS=()
  _NTM_SWARM_WATCH_MANY_DIR=""
  return "${rc}"
}

ntm_swarm::_watch_one() {
  local round_dir="" lead="" bead="" report_dir="" report_prefix="" mail_after=""
  local interval=30 heartbeat=300 limit=7200 once=0 format="" swarm_opt="" from_start=0 legacy=0
  local strict_review=0 lanes_file="" lanes_meta=""
  while (($# > 0)); do
    case "$1" in
      --once)
        once=1
        shift
        ;;
      --from-start)
        from_start=1
        shift
        ;;
      --strict-review)
        strict_review=1
        shift
        ;;
      --lead | --bead | --report-dir | --report-prefix | --mail-after | --interval | --heartbeat | --timeout | \
        --format | --swarm | --lanes-file | --lanes-meta)
        if [[ -z "${2:-}" ]]; then
          ntm_swarm::_err "$1 requires a value"
          return 64
        fi
        case "$1" in
          --lead) lead="$2" ;;
          --bead) bead="$2" legacy=1 ;;
          --report-dir) report_dir="$2" legacy=1 ;;
          --report-prefix) report_prefix="$2" legacy=1 ;;
          --mail-after) mail_after="$2" ;;
          --interval) interval="$2" ;;
          --heartbeat) heartbeat="$2" legacy=1 ;;
          --timeout) limit="$2" ;;
          --format) format="$2" ;;
          --swarm) swarm_opt="$2" ;;
          --lanes-file) lanes_file="$2" ;;
          --lanes-meta) lanes_meta="$2" ;;
        esac
        shift 2
        ;;
      -*)
        ntm_swarm::_err "unknown watch option: $1"
        return 64
        ;;
      *)
        if [[ -n "${round_dir}" ]]; then
          ntm_swarm::_err "watch takes one ROUND_DIR"
          return 64
        fi
        round_dir="$1"
        shift
        ;;
    esac
  done
  local lanes_src="${lanes_file:-${round_dir}/lanes.txt}"
  if [[ -n "${lanes_file}" && -L "${lanes_file}" ]]; then
    ntm_swarm::_err "--lanes-file must not be a symlink: ${lanes_file}"
    return 6
  fi
  if [[ -n "${lanes_meta}" && -L "${lanes_meta}" ]]; then
    ntm_swarm::_err "--lanes-meta must not be a symlink: ${lanes_meta}"
    return 6
  fi
  if [[ ! -f "${lanes_src}" ]]; then
    ntm_swarm::_err "watch requires a ROUND_DIR with lanes.txt"
    return 64
  fi
  if [[ ! "${lead}" =~ ${NTM_SWARM_MAIL_NAME_RE} ]]; then
    ntm_swarm::_err "watch requires --lead NAME, the supervisor's mail name"
    return 64
  fi
  if [[ ! "${interval}" =~ ^[1-9][0-9]*$ || ! "${heartbeat}" =~ ^[1-9][0-9]*$ || ! "${limit}" =~ ^[1-9][0-9]*$ ]]; then
    ntm_swarm::_err "--interval, --heartbeat, and --timeout must be positive whole seconds"
    return 64
  fi
  if [[ ! "${mail_after}" =~ ^[0-9]*$ ]]; then
    ntm_swarm::_err "--mail-after must be a message id"
    return 64
  fi
  if [[ -z "${format}" ]]; then
    if ((legacy == 1)); then format=table; else format=lines; fi
  fi
  case "${format}" in
    lines)
      if ((legacy == 1)); then
        ntm_swarm::_err "--bead, --report-dir, --report-prefix, and --heartbeat apply to --format table"
        return 64
      fi
      ;;
    table) ;;
    *)
      ntm_swarm::_err "--format takes lines or table"
      return 64
      ;;
  esac
  if [[ -n "${swarm_opt}" && ! "${swarm_opt}" =~ ${NTM_SWARM_SESSION_RE} ]]; then
    ntm_swarm::_err "--swarm takes a name of letters, digits, '.', '_', and '-'"
    return 64
  fi
  command -v jq >/dev/null 2>&1 || {
    ntm_swarm::_err "watch requires jq"
    return 1
  }

  local config dir line name pane nonce ts session mail extra lane word positional
  local -a row_words=()
  local round="" swarm="" sessions="" total=0 header_session=""
  config="$(ntm_swarm::ensure_config)" || return 1
  dir="$(mktemp -d "${NTM_SWARM_SCRATCH_DIR}/watch.XXXXXX")" || return 1
  _NTM_SWARM_WATCH_DIR="${dir}"
  while IFS= read -r line || [[ -n "${line}" ]]; do
    case "${line}" in
      '#'*)
        for word in ${line#\#}; do
          case "${word}" in
            round=*) round="${word#round=}" ;;
            swarm=*) swarm="${word#swarm=}" ;;
            session=*) header_session="${word#session=}" ;;
          esac
        done
        continue
        ;;
      END | '') continue ;;
    esac
    name="" pane="" nonce="" ts="" session="" mail="" extra="" positional=""
    # Row options (report=PATH, mail=none) follow the positional fields. Check
    # them here for both formats; only the lines watcher applies them.
    read -r -a row_words <<<"${line}"
    local seen_option=0
    for word in ${row_words[@]+"${row_words[@]}"}; do
      case "${word}" in
        report=?* | sidecar=?* | mail=none | done=pane)
          if [[ "${word}" == report=* && "/${word#report=}/" == */../* ]]; then
            ntm_swarm::_err "lanes.txt report= must not contain '..': ${word}"
            return 64
          fi
          if [[ "${word}" == sidecar=* && "/${word#sidecar=}/" == */../* ]]; then
            ntm_swarm::_err "lanes.txt sidecar= must not contain '..': ${word}"
            return 64
          fi
          seen_option=1
          ;;
        *=*)
          ntm_swarm::_err "lanes.txt option is not report=PATH, sidecar=PATH, mail=none, or done=pane: ${word}"
          return 64
          ;;
        *)
          if ((seen_option == 1)); then
            ntm_swarm::_err "lanes.txt options must follow the positional fields: ${line}"
            return 64
          fi
          positional+="${positional:+ }${word}"
          ;;
      esac
    done
    if ((seen_option == 1)) && [[ "${format}" == table ]]; then
      ntm_swarm::_err "lanes.txt report=, sidecar=, mail=none, and done=pane apply to --format lines; the table view cannot complete those lanes"
      return 64
    fi
    read -r name pane nonce ts session mail extra <<<"${positional}"
    # A row may omit its session when the header names one (# session=S).
    [[ -n "${session}" ]] || session="${header_session}"
    if [[ ! "${pane}" =~ ^%[0-9]+$ || ! "${session}" =~ ${NTM_SWARM_SESSION_RE} || -n "${extra}" ]]; then
      ntm_swarm::_err "watch needs each lanes.txt row to be: <name> <pane> <nonce> <dispatch_ts> [<session> [<mail_name>]], with the session in the row or in a '# session=S' header"
      return 64
    fi
    lane="${name#*:}"
    printf '%s %s %s %s %s %s\n' "${lane}" "${pane}" "${session}" "${mail:--}" "${name%%:*}" "${nonce}" >>"${dir}/lanes"
    case " ${sessions} " in
      *" ${session} "*) ;;
      *) sessions="${sessions} ${session}" ;;
    esac
    total=$((total + 1))
  done <"${lanes_src}"
  if ((total == 0)); then
    ntm_swarm::_err "lanes.txt lists no lane"
    return 64
  fi
  local swarm_source=header
  if [[ -n "${swarm_opt}" ]]; then
    swarm="${swarm_opt}" swarm_source=option
  elif [[ -z "${swarm}" ]]; then
    swarm="$(cd -P -- "${round_dir}/.." && pwd -P)"
    swarm="${swarm##*/}"
    swarm_source=folder
  fi
  if [[ -z "${round}" ]]; then
    round="${round_dir%/}"
    round="${round##*/r}"
  fi

  if [[ "${format}" == lines ]]; then
    if [[ ! "${round}" =~ ^[1-9][0-9]*$ ]]; then
      ntm_swarm::_err "watch needs '# round=N' in lanes.txt or a round folder named rN"
      return 64
    fi
    if [[ "${swarm_source}" == folder ]]; then
      printf 'WATCH-WARN swarm=%s reason=swarm_from_round_folder hint=add_swarm_to_lanes_header_or_pass_--swarm\n' \
        "${swarm}"
    fi
    local -a watch_args=(watch "${round_dir}" --project "${NTM_SWARM_PROJECT_NAME}" --agent "${lead}"
      --round "${round}" --swarm "${swarm}" --config "${config}" --interval "${interval}" --timeout "${limit}")
    if [[ -n "${mail_after}" ]]; then watch_args+=(--mail-after "${mail_after}"); fi
    if [[ -n "${lanes_file}" ]]; then watch_args+=(--lanes-file "${lanes_file}"); fi
    if [[ -n "${lanes_meta}" ]]; then watch_args+=(--lanes-meta "${lanes_meta}"); fi
    if ((strict_review == 1)); then watch_args+=(--strict-review); fi
    if ((once == 1)); then watch_args+=(--once); fi
    if ((from_start == 1)); then watch_args+=(--from-start); fi
    local watch_rc=0
    bash "${NTM_SWARM_AGENT_MAIL}" "${watch_args[@]}" || watch_rc=$?
    return "${watch_rc}"
  fi

  local cursor_file="${round_dir}/.watch-cursor" start now next_beat=0 last="" table signature finished working
  local status_file model state report wrote sent file
  _NTM_SWARM_WATCH_AFTER="${mail_after}"
  start="$(date +%s)"
  while :; do
    ntm_swarm::_watch_read_sources "${dir}" "${config}" "${lead}" "${sessions}"
    if ((once == 0)); then
      ntm_swarm::_watch_print_mail "${dir}" "${cursor_file}"
    fi
    table="" signature="" finished=0 working=0
    local slug lane_nonce
    while read -r lane pane session mail slug lane_nonce; do
      status_file="${dir}/${session}.json"
      if ! jq -e .session "${status_file}" >/dev/null 2>&1; then
        model='?' state='STATUS-ERROR'
      else
        model="$(jq -r --arg p "${pane}" '[.panes[]? | select(.pane_id == $p)][0] | .variant // .type // empty' "${status_file}")"
        if [[ -z "${model}" ]]; then
          model='?' state='PANE-GONE'
        else
          state="$(cat -- "${dir}/${lane}.state" 2>/dev/null || :)"
          state="${state:-unknown}"
        fi
      fi
      report=- wrote=no
      file=""
      if [[ -n "${report_prefix}" ]]; then
        file="${report_dir:-${round_dir}}/${report_prefix}-${mail}.md"
      fi
      if [[ -n "${file}" && -f "${file}" ]]; then
        report="$(($(wc -c <"${file}") / 1024)) KB" wrote=yes
      fi
      # A legacy bead lane is done on its plain "DONE <bead> <mail>" subject. An
      # event lane's DONE subject is only a claim (DONE?): it counts once its
      # report file in the round folder names this lane and nonce (the lines
      # watcher validates and writes it, or the worker does in edits mode), this
      # round, and a final status or verdict. Schema validation stays with lines.
      if [[ ! -f "${dir}/${lane}.done" && -n "${bead}" ]] && jq -e --arg plain "DONE ${bead} ${mail}" \
        'any(.[]?; .subject == $plain)' "${dir}/inbox.json" >/dev/null 2>&1; then
        : >"${dir}/${lane}.done"
      fi
      # A report is checked again on every tick (only the bead subject leaves a
      # sticky marker), so a report the lead rejected and set aside stops counting.
      local lane_done=0
      [[ -f "${dir}/${lane}.done" ]] && lane_done=1
      if [[ -f "${round_dir}/${slug}.json" ]] \
        && jq -e --arg l "${lane}" --arg n "${lane_nonce}" --arg r "${round}" '.lane == $l and .nonce == $n
          and (.round | tostring) == $r
          and ((.status == "ok" or .status == "failed")
            or (.verdict == "APPROVE" or .verdict == "APPROVE_WITH_NITS" or .verdict == "NEEDS_FIX"))' \
          "${round_dir}/${slug}.json" >/dev/null 2>&1; then
        lane_done=1
      fi
      sent=-
      if ((lane_done)); then
        sent=DONE
        finished=$((finished + 1))
      elif jq -e --arg event "[${swarm} r${round} ${lane}] DONE" \
        'any(.[]?; (.subject // "") | startswith($event))' "${dir}/inbox.json" >/dev/null 2>&1; then
        sent='DONE?'
      fi
      if [[ "${state}" == working ]]; then
        working=$((working + 1))
      fi
      table+="$(printf '  %-14s %-22s %-5s %-14s %-7s %s' "${lane}" "${model}" "${pane}" "${state}" "${report}" "${sent}")"$'\n'
      signature+=" ${lane}:${state}:${wrote}:${sent}"
    done <"${dir}/lanes"
    now="$(date +%s)"
    if [[ "${signature}" != "${last}" ]] || ((now >= next_beat || once == 1)); then
      printf '%s  %s r%s: %d of %d done, %d working\n%s' "$(date -u +%H:%M:%SZ)" "${swarm}" "${round}" \
        "${finished}" "${total}" "${working}" "${table}"
      last="${signature}"
      next_beat=$((now + heartbeat))
    fi
    if ((once == 1)); then
      return 0
    fi
    if ((finished == total)); then
      printf 'WATCH-END %s\n' "${total}"
      return 0
    fi
    if ((now - start >= limit)); then
      printf 'WATCH-TIMEOUT done=%s/%s\n' "${finished}" "${total}"
      return 6
    fi
    sleep "${interval}" &
    _NTM_SWARM_WATCH_SLEEP=$!
    wait "${_NTM_SWARM_WATCH_SLEEP}" || :
    _NTM_SWARM_WATCH_SLEEP=""
  done
}

# ntm_swarm::_observed_mode PANE — the mode the pane's CLI command line shows
# (bypass and permission flags), or nothing when it cannot be read.
ntm_swarm::_observed_mode() {
  local pid child args
  pid="$(ntm_swarm::_tmux display-message -p -t "$1" '#{pane_pid}' 2>/dev/null)" || return 0
  [[ "${pid}" =~ ^[0-9]+$ ]] || return 0
  child="$(pgrep -P "${pid}" 2>/dev/null | head -n 1)" || child=""
  args="$(ps -o args= -p "${child:-${pid}}" 2>/dev/null)" || return 0
  case "${args}" in
    *--dangerously-skip-permissions* | *--dangerously-bypass-approvals-and-sandbox* | *bypassPermissions* | \
      *"copilot --yolo"* | *"copilot "*" --yolo"* | *--allow-all* | \
      *"kimi --auto"* | *"kimi "*" --auto"*) printf 'yolo\n' ;;
    *"--permission-mode plan"* | *"--mode plan"* | *"--sandbox read-only"* | \
      *"copilot --plan"* | *"copilot "*" --plan"* | *"kimi --plan"*) printf 'plan\n' ;;
    *acceptEdits* | *"--mode accept-edits"* | *"--allow-tool write"*) printf 'edits\n' ;;
    *"--permission-mode auto"* | *"--mode auto"* | *--approve-for-me* | *--assisted-approval* | *"kimi --yolo"*) printf 'auto\n' ;;
  esac
  return 0
}

# ntm_swarm::_fill — print TEXT with every PLACEHOLDER replaced by VALUE,
# literally. ${var//pat/rep} is not portable here: bash 3.2 keeps quotes in a
# quoted replacement, and bash 5.2 expands "&" in an unquoted one.
ntm_swarm::_fill() {
  local text="$1" placeholder="$2" value="$3" out=""
  while [[ "${text}" == *"${placeholder}"* ]]; do
    out+="${text%%"${placeholder}"*}${value}"
    text="${text#*"${placeholder}"}"
  done
  printf '%s' "${out}${text}"
}

# ntm_swarm::hcom_status — HCOM coordinator status as JSON.
ntm_swarm::_hcom() {
  local command="${NTM_SWARM_HCOM_COMMAND:-${NTM_SWARM_HCOM_COORDINATOR}}"
  # RUNTIME_COMMAND_ALLOW: hcom
  env -u AGENT_MAIL_BEARER_TOKEN -u HTTP_BEARER_TOKEN -u AGENT_MAIL_TOKEN \
    -u AGENT_MAIL_SENDER_TOKEN "${command}" "$@"
}

ntm_swarm::hcom_status() {
  ntm_swarm::_hcom status --json
}

# ntm_swarm::hcom_hooks_status — HCOM hook status.
ntm_swarm::hcom_hooks_status() {
  ntm_swarm::_hcom hooks status
}

# ntm_swarm::_pane_session — print the session that holds pane %N, or nothing
# when tmux lists every pane and %N is not among them. Returns non-zero when
# tmux cannot list panes, so no caller mistakes an unknown state for "gone".
ntm_swarm::_pane_session() {
  local pane="$1"
  local listing id name
  listing="$(ntm_swarm::_tmux list-panes -a -F '#{pane_id} #{session_name}' 2>/dev/null)" || return 1
  while read -r id name; do
    if [[ "${id}" == "${pane}" ]]; then
      printf '%s\n' "${name}"
      return 0
    fi
  done <<<"${listing}"
}

# ntm_swarm::_kill_owned_panes — remove exactly the proven panes, never another.
# NTM refuses a --pane selection that covers every pane, so all proven panes
# but the last are removed with `ntm kill --pane`, and the last with
# `tmux kill-pane -t %N`, which acts on that one pane. tmux ends the session
# with its last pane; a pane created after the ownership proof is never in a
# kill selection, so it survives, together with its session.
# Args: SESSION CONFIG PANES (comma-separated proven pane ids).
ntm_swarm::_kill_owned_panes() {
  local session="$1" config="$2" panes="$3"
  local last_pane="${panes##*,}"
  local owner
  if [[ "${panes}" == *,* ]]; then
    ntm_swarm::_ntm --config "${config}" kill "${session}" --force --pane="${panes%,*}" || return 1
  fi
  # Remove the last pane only while tmux still places it in this session: a
  # pane id reused after a tmux server restart would belong elsewhere. Only a
  # full pane listing that lacks the pane proves it is gone; an unknown state
  # fails, so leases are never released while an owned pane may still run.
  if ! owner="$(ntm_swarm::_pane_session "${last_pane}")"; then
    ntm_swarm::_err "tmux could not list panes; pane ${last_pane} may still be running"
    return 1
  fi
  if [[ -n "${owner}" && "${owner}" != "${session}" ]]; then
    ntm_swarm::_err "pane ${last_pane} now belongs to session ${owner}; not removing it"
    return 1
  fi
  if [[ -n "${owner}" ]] && ! ntm_swarm::_tmux kill-pane -t "${last_pane}" 2>/dev/null; then
    if ! owner="$(ntm_swarm::_pane_session "${last_pane}")" || [[ -n "${owner}" ]]; then
      ntm_swarm::_err "tmux could not remove pane ${last_pane}"
      return 1
    fi
  fi
  if ntm_swarm::_tmux has-session -t "=${session}" 2>/dev/null; then
    ntm_swarm::_err "warning: session ${session} has panes this record does not own; they were left running"
  fi
}

# ntm_swarm::cleanup — stop an owned session, then release its recorded leases.
# Order: snapshot the record's run and status, prove ownership, mark the record
# "stopping" under the session lifecycle lock only if it is still that run and
# status (no new lease or identity can be created after this), kill the proven
# panes (see _kill_owned_panes), then release every recorded identity and
# write the final status under the same lock. Exit 3 when ownership cannot be
# proven or the record changed. A failed kill writes "stop_failed" and keeps
# leases; a failed release writes "lease_release_failed"; an unreachable Agent
# Mail leaves "stopping" with the leases recorded; "stopped" is written only
# on success. Every non-success state is safe to retry with another cleanup.
# ntm_swarm::_orphan_shell_status SESSION FILE STATUS_JSON — print STATUS_JSON
# without the panes a failed spawn leaves behind: NTM type "user" panes whose
# process is a plain shell, in a session tmux created at or after the record.
# Only for a partial or spawn_orphaned record that binds no pane; otherwise the
# status prints unchanged. A failed spawn always leaves the window's first
# shell, so without this the empty-session proof could never pass.
ntm_swarm::_orphan_shell_status() {
  local session="$1" file="$2" status_json="$3" created recorded pane command shells=""
  if ! jq -e '(.status | IN("partial", "spawn_orphaned"))
      and ([(.agents // {})[] | objects | .pane_id // empty] | length) == 0' "${file}" >/dev/null 2>&1; then
    printf '%s\n' "${status_json}"
    return 0
  fi
  created="$(ntm_swarm::_tmux display-message -p -t "=${session}:" '#{session_created}' 2>/dev/null)" || created=""
  recorded="$(jq -r '.created_at // empty | sub("\\.[0-9]+"; "") | fromdateiso8601' "${file}" 2>/dev/null)" \
    || recorded=""
  if [[ ! "${created}" =~ ^[0-9]+$ || ! "${recorded}" =~ ^[0-9]+$ ]] || ((created < recorded)); then
    printf '%s\n' "${status_json}"
    return 0
  fi
  while IFS=$'\t' read -r pane command; do
    case "${command}" in
      zsh | bash | fish | sh | dash | -zsh | -bash | -fish | -sh) shells+="${pane} " ;;
    esac
  done <<<"$(ntm_swarm::_tmux list-panes -t "=${session}" -F '#{pane_id}	#{pane_current_command}' 2>/dev/null)"
  printf '%s\n' "${status_json}" | jq -c --arg shells " ${shells}" \
    '.panes = [(.panes // [])[] | ((.pane_id // "?") | tostring) as $p
       | select((.type == "user" and ($shells | contains(" " + $p + " "))) | not)]'
}

# ntm_swarm::_record_failed_batch_panes SESSION CONFIG FILE — record any
# `${session}__*` sibling panes created by a failed spawn batch into
# `spawn_batch_panes` of ownership.json; print the recorded count.
ntm_swarm::_record_failed_batch_panes() {
  local session="$1" config="$2" file="$3" status_json="{}" tmux_rows="" ids_json="[]"
  status_json="$(ntm_swarm::_status_json "${session}" "${config}" 2>/dev/null)" || status_json="{}"
  tmux_rows="$(ntm_swarm::_tmux list-panes -t "=${session}" -F $'#{pane_id}\t#{pane_title}\t#{pane_current_command}' 2>/dev/null)" \
    || tmux_rows=""
  ids_json="$(jq -nc --arg s "${session}" --arg rows "${tmux_rows}" --argjson st "${status_json}" '
    ([($rows | split("\n")[] | select(length > 0) | split("\t")
       | select((.[0] | test("^%[0-9]+$")) and ((.[1] // "") | startswith($s + "__"))) | .[0]),
      (($st.panes // [])[] | select(type == "object" and ((.pane_id // "") | test("^%[0-9]+$"))
       and ((.title // "") | startswith($s + "__"))) | .pane_id)]
     | unique)')" || ids_json="[]"
  if [[ "${ids_json}" != "[]" ]]; then
    local tmp_rec=""
    if ntm_swarm::_mktemp tmp_rec; then
      if jq --argjson ids "${ids_json}" '.spawn_batch_panes = (((.spawn_batch_panes // []) + $ids) | unique)' \
        "${file}" >"${tmp_rec}" 2>/dev/null && [[ -s "${tmp_rec}" ]]; then
        mv -f -- "${tmp_rec}" "${file}" 2>/dev/null || rm -f -- "${tmp_rec}"
      else
        rm -f -- "${tmp_rec}"
      fi
    fi
  fi
  jq -r '(.spawn_batch_panes // []) | length' "${file}" 2>/dev/null || printf '0\n'
}

# ntm_swarm::_prove_failed_batch_panes SESSION FILE STATUS_JSON — for an owned
# partial, spawn_orphaned, or dead-spawner spawning record created before or at
# tmux #{session_created} in the same project root, prove every live pane in
# STATUS_JSON belongs to that failed/interrupted spawn batch (recorded agent,
# recorded spawn_batch_panes, `${session}__*` pane title, or idle shell
# alongside a batch pane). Prints comma-separated pane IDs, or returns 1.
ntm_swarm::_prove_failed_batch_panes() {
  local session="$1" file="$2" status_json="$3"
  local created="" recorded="" workdir="" workdir_canon="" root_canon="" tmux_rows=""
  created="$(ntm_swarm::_tmux display-message -p -t "=${session}:" '#{session_created}' 2>/dev/null)" || created=""
  recorded="$(jq -r '.created_at // empty | sub("\\.[0-9]+"; "") | fromdateiso8601' "${file}" 2>/dev/null)" || recorded=""
  if [[ ! "${created}" =~ ^[0-9]+$ || ! "${recorded}" =~ ^[0-9]+$ ]] || ((created < recorded)); then
    return 1
  fi
  workdir="$(printf '%s\n' "${status_json}" | jq -r 'if type == "object" and .session == "'"${session}"'" and (.working_directory | type) == "string" then .working_directory else "" end' 2>/dev/null)" || workdir=""
  [[ -n "${workdir}" ]] || return 1
  workdir_canon="$(cd -P -- "${workdir}" 2>/dev/null && pwd -P || true)"
  root_canon="$(cd -P -- "${NTM_SWARM_REPO_ROOT}" 2>/dev/null && pwd -P || true)"
  [[ -n "${workdir_canon}" && "${workdir_canon}" == "${root_canon}" ]] || return 1

  tmux_rows="$(ntm_swarm::_tmux list-panes -t "=${session}" -F $'#{pane_id}\t#{pane_title}\t#{pane_current_command}' 2>/dev/null)" \
    || tmux_rows=""
  jq -re --arg s "${session}" --arg rows "${tmux_rows}" --slurpfile rec "${file}" '
    def is_shell($c):
      ($c // "") | IN("zsh","bash","fish","sh","dash","-zsh","-bash","-fish","-sh");
    ($rec[0] // {}) as $r
    | ([($r.agents // {})[] | select(type == "object" and ((.pane_id // "") != "")) | {key: .pane_id, value: .}] | from_entries) as $agents
    | (($r.spawn_batch_panes // []) | map({key: ., value: true}) | from_entries) as $batch
    | ([($rows | split("\n")[] | select(length > 0) | split("\t") | select((.[0] // "") != "")
        | {key: .[0], value: {title: (.[1] // ""), cmd: (.[2] // "")}})] | from_entries) as $tmux
    | (.panes // []) as $live
    | select(($live | type) == "array" and ($live | length) > 0)
    | ($live | map(
        (.pane_id // "") as $id
        | ($agents[$id] // null) as $ag
        | ($tmux[$id] // {title: "", cmd: ""}) as $tm
        | ((.title // "") as $st_t | if $st_t != "" then $st_t else $tm.title end) as $title
        | ((.command // "") as $st_c | if $st_c != "" then $st_c else $tm.cmd end) as $cmd
        | {
            id: $id,
            agent_ok: ($ag != null and ((($ag.type // "") == "") or .type == $ag.type)
              and (($ag.pane_started_at // "") != "") and (.pane_started_at // "") == $ag.pane_started_at),
            agent_conflict: ($ag != null and ((((($ag.type // "") != "") and .type != $ag.type))
              or (($ag.pane_started_at // "") == "") or (.pane_started_at // "") != $ag.pane_started_at)),
            batch_ok: (($batch[$id] == true) or ($title | startswith($s + "__"))),
            shell_ok: ((.type // "") == "user" and is_shell($cmd))
          }
      )) as $checked
    | select(all($checked[]; (.id | test("^%[0-9]+$")) and (.agent_conflict | not) and (.agent_ok or .batch_ok or .shell_ok)))
    | select(any($checked[]; .agent_ok or .batch_ok))
    | ($checked | map(.id) | join(","))
  ' <<<"${status_json}" 2>/dev/null
}

# ntm_swarm::_kill_batch_panes SESSION PANES — stop each proven pane of a failed
# or interrupted spawn batch individually via tmux after verifying session membership.
ntm_swarm::_kill_batch_panes() {
  local session="$1" panes="$2" pane="" owner=""
  local -a pane_list=()
  IFS=, read -r -a pane_list <<<"${panes}"
  for pane in ${pane_list[@]+"${pane_list[@]}"}; do
    [[ "${pane}" =~ ^%[0-9]+$ ]] || continue
    if ! owner="$(ntm_swarm::_pane_session "${pane}")"; then
      ntm_swarm::_err "tmux could not list panes; pane ${pane} may still be running"
      return 1
    fi
    if [[ -n "${owner}" && "${owner}" != "${session}" ]]; then
      ntm_swarm::_err "pane ${pane} now belongs to session ${owner}; not removing it"
      return 1
    fi
    if [[ -n "${owner}" ]] && ! ntm_swarm::_tmux kill-pane -t "${pane}" 2>/dev/null; then
      if ! owner="$(ntm_swarm::_pane_session "${pane}")" || [[ -n "${owner}" ]]; then
        ntm_swarm::_err "tmux could not remove pane ${pane}"
        return 1
      fi
    fi
  done
}

ntm_swarm::cleanup() {
  local session file config status_json live=0 empty=0 panes="" rc=0 state run_id run_status orphan_shells=0 batch_kill=0
  session="$(ntm_swarm::canonical_session "${1:-}")" || return
  file="$(ntm_swarm::ownership_file "${session}")" || return
  if [[ ! -f "${file}" ]]; then
    ntm_swarm::_err "no ownership record for ${session}; refusing cleanup"
    return 3
  fi
  ntm_swarm::_state verify-owner --file "${file}" --session "${session}" \
    --project-root "${NTM_SWARM_REPO_ROOT}" >/dev/null || return
  if [[ "$(jq -r '.workspace_mode // "shared"' "${file}")" == native ]]; then
    ntm_swarm::_err 'native workspace cleanup requires independent writer/child reconciliation; all panes, leases, branches, checkouts and journals were retained'
    return 3
  fi
  config="$(ntm_swarm::ensure_config)" || return 1
  state="$(ntm_swarm::_state record-state --file "${file}")" || return 1
  read -r run_id run_status <<<"${state}"

  local interrupted_spawning=0
  if [[ "${run_status}" == "spawning" ]] && ! ntm_swarm::_record_owner_alive "$(cat -- "${file}")"; then
    interrupted_spawning=1
  fi

  if ntm_swarm::_tmux has-session -t "=${session}" 2>/dev/null; then
    live=1
    status_json="$(ntm_swarm::_status_json "${session}" "${config}")" || return 1
    local proof_json
    proof_json="$(ntm_swarm::_orphan_shell_status "${session}" "${file}" "${status_json}")" || proof_json="${status_json}"
    if printf '%s\n' "${proof_json}" | ntm_swarm::_state check-empty-session \
      --file "${file}" --session "${session}" --project-root "${NTM_SWARM_REPO_ROOT}"; then
      empty=1
      if [[ "${proof_json}" != "${status_json}" ]]; then
        orphan_shells=1
      fi
    elif ((interrupted_spawning == 1)) \
      && jq -e '([(.agents // {})[] | objects | .pane_id // empty] | length) == 0' "${file}" >/dev/null 2>&1; then
      local sp_created="" sp_recorded="" sp_shells="" sp_pane="" sp_cmd="" sp_filtered="" sp_wd="" sp_wd_c="" sp_rt_c=""
      sp_created="$(ntm_swarm::_tmux display-message -p -t "=${session}:" '#{session_created}' 2>/dev/null)" || sp_created=""
      sp_recorded="$(jq -r '.created_at // empty | sub("\\.[0-9]+"; "") | fromdateiso8601' "${file}" 2>/dev/null)" || sp_recorded=""
      sp_wd="$(printf '%s\n' "${status_json}" | jq -r 'if type == "object" and .session == "'"${session}"'" and (.working_directory | type) == "string" then .working_directory else "" end' 2>/dev/null)" || sp_wd=""
      sp_wd_c="$(cd -P -- "${sp_wd}" 2>/dev/null && pwd -P || true)"
      sp_rt_c="$(cd -P -- "${NTM_SWARM_REPO_ROOT}" 2>/dev/null && pwd -P || true)"
      if [[ "${sp_created}" =~ ^[0-9]+$ && "${sp_recorded}" =~ ^[0-9]+$ ]] && ((sp_created >= sp_recorded)) \
        && [[ -n "${sp_wd_c}" && "${sp_wd_c}" == "${sp_rt_c}" ]]; then
        while IFS=$'\t' read -r sp_pane sp_cmd; do
          case "${sp_cmd}" in
            zsh | bash | fish | sh | dash | -zsh | -bash | -fish | -sh) sp_shells+="${sp_pane} " ;;
          esac
        done <<<"$(ntm_swarm::_tmux list-panes -t "=${session}" -F '#{pane_id}	#{pane_current_command}' 2>/dev/null)"
        sp_filtered="$(printf '%s\n' "${status_json}" | jq -c --arg shells " ${sp_shells}" \
          '.panes = [(.panes // [])[] | ((.pane_id // "?") | tostring) as $p
             | select((.type == "user" and ($shells | contains(" " + $p + " "))) | not)]')" || sp_filtered="${status_json}"
        if printf '%s\n' "${sp_filtered}" | jq -e '(.panes | type) == "array" and (.panes | length) == 0' >/dev/null 2>&1; then
          empty=1
          [[ "${sp_filtered}" != "${status_json}" ]] && orphan_shells=1
        fi
      fi
    fi
    if ((empty == 0)); then
      if [[ "${run_status}" == "partial" || "${run_status}" == "spawn_orphaned" ]] || ((interrupted_spawning == 1)); then
        if ! panes="$(printf '%s\n' "${status_json}" | ntm_swarm::_state check-panes \
          --file "${file}" --session "${session}" --project-root "${NTM_SWARM_REPO_ROOT}" 2>/dev/null)"; then
          if panes="$(ntm_swarm::_prove_failed_batch_panes "${session}" "${file}" "${status_json}")"; then
            batch_kill=1
          else
            panes="$(printf '%s\n' "${status_json}" | ntm_swarm::_state check-panes \
              --file "${file}" --session "${session}" --project-root "${NTM_SWARM_REPO_ROOT}")" || return
          fi
        fi
      else
        panes="$(printf '%s\n' "${status_json}" | ntm_swarm::_state check-panes \
          --file "${file}" --session "${session}" --project-root "${NTM_SWARM_REPO_ROOT}")" || return
      fi
    fi
  fi
  ntm_swarm::_state begin-stop --file "${file}" --run-id "${run_id}" \
    --expect-status "${run_status}" || return
  if ((live == 1)); then
    if ((empty == 1 && orphan_shells == 1)); then
      # Only the failed spawn's own idle shells remain: remove the session.
      if ! ntm_swarm::_tmux kill-session -t "=${session}" 2>/dev/null; then
        ntm_swarm::_state set-status --file "${file}" --status stop_failed
        ntm_swarm::_err "could not remove the orphaned session ${session}; leases were kept"
        return 1
      fi
      printf 'ntm_swarm: removed orphaned session %s (only the failed spawn'"'"'s idle shell remained)\n' "${session}" >&2
    elif ((empty == 1)); then
      printf 'ntm_swarm: session %s has no recorded panes; no pane was killed\n' "${session}" >&2
    elif ((batch_kill == 1)); then
      printf 'ntm_swarm: stopping panes %s of session %s\n' "${panes}" "${session}"
      if ! ntm_swarm::_kill_batch_panes "${session}" "${panes}"; then
        ntm_swarm::_state set-status --file "${file}" --status stop_failed
        ntm_swarm::_err "could not remove the proven panes of ${session}; leases were kept"
        return 1
      fi
    else
      printf 'ntm_swarm: stopping panes %s of session %s\n' "${panes}" "${session}"
      if ! ntm_swarm::_kill_owned_panes "${session}" "${config}" "${panes}"; then
        ntm_swarm::_state set-status --file "${file}" --status stop_failed
        ntm_swarm::_err "could not remove the proven panes of ${session}; leases were kept"
        return 1
      fi
    fi
  else
    printf 'ntm_swarm: session %s is not running; releasing recorded leases\n' "${session}" >&2
  fi
  ntm_swarm::_state release-all --file "${file}" || rc=$?
  if ((rc != 0)); then
    ntm_swarm::_err "leases of ${session} were not all released; rerun cleanup once Agent Mail is reachable"
  fi
  return "${rc}"
}

# The trust command (ntm_swarm::trust) uses the helpers above.
# shellcheck source=plugins/artagon-ntm-swarm/scripts/lib/ntm_swarm_trust.sh
source "${NTM_SWARM_LIB_DIR}/ntm_swarm_trust.sh" || return 1
# Optional scientific path; ordinary swarms retain their Bash/jq-only contract.
# shellcheck source=plugins/artagon-ntm-swarm/scripts/lib/ntm_swarm_eval.sh
source "${NTM_SWARM_LIB_DIR}/ntm_swarm_eval.sh" || return 1
