#!/usr/bin/env bash
# plugins/artagon-ntm-swarm/scripts/agent_mail.sh: Agent Mail fallback helper and round
# watcher for NTM swarms (artagon-ntm/agent-mail/v1). Agents with the agent-mail
# MCP server use the MCP tools; this script is the `am` CLI fallback for shells,
# shell Monitors, and sessions without MCP. See references/agent-mail.md and
# references/event-protocol.md. Bash 3.2+ compatible; requires jq and am >= 0.3.29.
#
# Commands:
#   register --project DIR --program P --model M [--name AdjNoun] [--task T]
#   event EVENT --project DIR --agent NAME --swarm S --round N --lane L --nonce HEX
#         --to NAME[,NAME] [--seq N] [--thread ID] [--field k=v]... [--report PATH]
#         [--report-stdin] [--compose-only]
#   compose --report PATH --seq N  (pure assignment publication on stdin;
#         prints native send_message arguments, never sends or writes state)
#   compose-typed --event EVENT --payload PATH --seq N
#         (pure typed payload plus canonical assignment publication on stdin)
#   send --project DIR --agent NAME --to NAME[,NAME] --subject S (--body B | --body-file F)
#        --op-id K [--thread ID] [--importance I] [--ack-required]
#   inbox --project DIR --agent NAME [--unread] [--urgent] [--bodies] [--limit N] [--since TS]
#   ack --project DIR --agent NAME MSG_ID
#   link --project DIR --agent NAME --to NAME[,NAME] [--ttl SECONDS]   approved contact
#        links before the first send (default TTL 7 days; renew each round)
#   watch ROUND_DIR --project DIR --agent NAME --round N (--session S | --no-panes)
#         [--interval 20] [--timeout SEC] [--cursor-file F] [--mail-after CURSOR]
#         [--from-start] [--once] [--require-am] [--swarm S] [--config NTM_CONFIG]
#         [--dispatch-ts EPOCH]
#         A lanes.txt row may name its own session, so --session is optional when
#         every row does (lanes of one round can span sessions). After its
#         positional fields a row may carry options: report=PATH (the lane's
#         report file, relative to ROUND_DIR or absolute; a .md or .txt file is
#         a sentinel report: first line holds the nonce, last line is
#         "END <nonce>"), sidecar=PATH (required JSON sidecar whose verdict must
#         match the sentinel report and DONE event), mail=none (the lane sends no
#         Agent Mail: no ACK-TIMEOUT; it completes on its report, or without
#         report= on a pane line "DONE <nonce>"), and done=pane (the report also
#         needs that pane line). A sentinel report counts only after it is
#         unchanged for one interval (AGENT_MAIL_SENTINEL_SETTLE) and its pane is
#         not working; until then REPORT-INTERIM. One watcher per round: a second
#         exits 75.
#   tail-cursor --project DIR --agent NAME
#         print the lead's current inbox-events tail_cursor (non-negative integer).
#   doctor --project DIR [--agent NAME] [--check-allow-rules CLI...]
#
# State (mode 0700 directories, files written by temp file + rename) under
# ${XDG_STATE_HOME:-~/.local/state}/art-swarm/am-state/<project_hash>/<agent>/:
#   <swarm>-r<round>/outbox/<sha256 of event_id>.json   the sender's request records
#   general/outbox/<sha256 of message_op_id>.json        general messages (send)
#   <swarm>-r<round>/{cursor,processed-events,done-seq-<lane>,nack-<lane>,...}  watch
#   acked                                                message ids acknowledged here
# project_hash is the first 16 hex digits of the SHA-256 of the physical project
# path. A request is recorded before it is sent and marked delivered after; a
# pending record is resent unchanged (same id, ts, and body) on the next call.
#
# Exit codes: 0 success (WATCH-END for watch); 6 WATCH-TIMEOUT; 64 usage;
# 65 validation failure; 69 dependency or service unavailable; 75 an am call
# exceeded AGENT_MAIL_HELPER_TIMEOUT (default 30 s), or another watcher holds the round.
#
# Never: a token on argv (am reads AGENT_MAIL_SENDER_TOKEN from the environment
# or its own identity store), the MCP health_check tool, or marking mail read
# while listing an inbox. The bearer token reaches only am inbox-events, which
# calls the authenticated HTTP API, and only through that child's environment.

set -euo pipefail

readonly AGENT_MAIL_EX_TIMEOUT=6
readonly AGENT_MAIL_EX_USAGE=64
readonly AGENT_MAIL_EX_INVALID=65
readonly AGENT_MAIL_EX_UNAVAILABLE=69
readonly AGENT_MAIL_EX_CORRUPT=70
readonly AGENT_MAIL_EX_WATCHDOG=75
readonly AGENT_MAIL_EX_LOCKED=75
readonly AGENT_MAIL_MIN_AM_VERSION='0.3.29'
readonly AGENT_MAIL_EVENT_SCHEMA='ntm-swarm-event/v1'
readonly AGENT_MAIL_REPORT_JSON_MAX=262144
readonly AGENT_MAIL_REPORT_INPUT_MAX=1048576
readonly AGENT_MAIL_MAX_NACKS=2
readonly AGENT_MAIL_BODY_FETCH_ATTEMPTS=3
readonly AGENT_MAIL_QUARANTINE_MAX_TICKS="${AGENT_MAIL_QUARANTINE_MAX_TICKS:-3}"
readonly AGENT_MAIL_ACK_DEADLINE=90
readonly AGENT_MAIL_ACK_REQUIRED_DEADLINE=120
readonly AGENT_MAIL_NAME_RE='^[A-Za-z][A-Za-z0-9_-]{0,63}$'
readonly AGENT_MAIL_ADJ_NOUN_RE='^[A-Z][a-z]+[A-Z][a-z]+$'
readonly AGENT_MAIL_TOKEN_RE='^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$'
readonly AGENT_MAIL_THREAD_RE='^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$'
# Required Agent Mail MCP tools that need non-interactive allow rules (UV-2).
readonly AGENT_MAIL_TOOLS='ensure_project register_agent macro_start_session fetch_inbox_events fetch_inbox
search_messages send_message reply_message acknowledge_message mark_message_read file_reservation_paths
renew_file_reservations release_file_reservations'
# Active modal cues in a pane's bottom block (a modal pane cannot send mail).
readonly AGENT_MAIL_MODAL_RE='Enter to confirm|Esc to cancel|Do you want to proceed\?|Would you like to proceed\?|Allow .* to |Trust this folder\?|Accessing workspace:|Hooks need review|Run this command\?'
# Folder-trust screens among those cues (Claude, Codex, Agy); DIALOG class trust_screen.
readonly AGENT_MAIL_TRUST_RE='Accessing workspace:|Folder access|Trust this folder\?|Is this a project you created or one you trust|Do you trust the (contents of this (project|directory)|files in this folder)'
# The Antigravity feedback survey shown after a turn (NTM does not classify it);
# DIALOG class feedback_survey. Agy setting showFeedbackSurvey=false turns it off.
readonly AGENT_MAIL_SURVEY_RE='How.s the CLI experience so far|\[1\] Good[[:space:]]+\[2\] Fine[[:space:]]+\[3\] Bad[[:space:]]+\[0\] Skip'
# Working cues: a pane showing one is busy with the prompt, so no first packet is overdue yet.
readonly AGENT_MAIL_WORKING_RE='esc to interrupt|esc to cancel|Esc to interrupt|Working \(|Thinking\.\.\.|Generating|Calling MCP tool'
# Approval dialogs each CLI draws, from the CLI binaries' own strings (Claude
# Code, Codex 0.166, Agy 1.x). NTM does not classify them; DIALOG class approval.
# Keep these equal to NTM_SWARM_APPROVAL_*_RE in lib/ntm_swarm.sh (a Bats test checks).
readonly AGENT_MAIL_APPROVAL_CLAUDE_RE='Do you want to (proceed|continue|make this edit|create|delete|overwrite|allow)|Would you like to proceed\?|Allow Claude to change it\?|No, and tell Claude what to do differently'
readonly AGENT_MAIL_APPROVAL_CODEX_RE='Do you want to proceed\?|Would you like to (run the following command|make the following edits|grant these permissions|send input to the existing terminal)\?|Approve app tool call|Yes, just this once|No, and tell Codex what to do differently'
readonly AGENT_MAIL_APPROVAL_AGY_RE='Run this command\?|Allow access to this [A-Za-z]+\?|Allow agent to access files outside workspace|Yes, allow (tool call|access|creation)|No, deny (tool call|access|creation|permission)'
readonly AGENT_MAIL_APPROVAL_COPILOT_RE='Yes, and approve .* for the rest of the running session|No, and tell Copilot what to do differently|Allow Copilot to '
# A spinner cue in the last lines means the CLI is still running a step: dialog
# text above it is tool output, not an open dialog.
readonly AGENT_MAIL_INTERRUPT_RE='esc to interrupt|Esc to interrupt|Working \('
# Dialog text counts only in the prompt area: the last N non-blank pane lines.
readonly AGENT_MAIL_PROMPT_LINES=12
# A dialog option row: an optional cursor glyph and number, then Yes or No
# (Claude "❯ 1. Yes", Codex "› 1. Yes, proceed", Agy "❯ Yes, allow tool call"). Every
# approval dialog draws one; a question quoted in a report or tool output has none.
readonly AGENT_MAIL_MENU_ROW_RE='^[[:space:]]*((❯|›|>)[[:space:]]*)?([0-9]+\.[[:space:]]*)?(Yes|No)([[:space:],.]|$)'
# Shells a pane falls back to when its CLI exits (tmux pane_current_command).
readonly AGENT_MAIL_SHELL_RE='^-?(zsh|bash|fish|sh|dash|ksh|mksh|tcsh|csh|login)$'

_agent_mail_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)"
readonly AGENT_MAIL_SCHEMA_DIR="${AGENT_MAIL_SCHEMA_DIR:-${_agent_mail_dir%/*}/assets/schemas}"
unset _agent_mail_dir
readonly AGENT_MAIL_TIMEOUT="${AGENT_MAIL_HELPER_TIMEOUT:-30}"
readonly AGENT_MAIL_STATE_ROOT="${XDG_STATE_HOME:-${HOME}/.local/state}/art-swarm/am-state"

_AGENT_MAIL_TMP=""
_AGENT_MAIL_VALIDATOR=unknown
_AGENT_MAIL_VALIDATOR_MODE=""
_AGENT_MAIL_VALIDATOR_RESOLVED=""
# The round's watch lock this process holds (a directory), removed on exit.
_AGENT_MAIL_LOCK=""
_AGENT_MAIL_LOCK_TOKEN=""
# Watch tick state: one tmux listing and one pane read per lane per tick.
_W_TICK=0
_W_TMUX_TICK=-1
_W_TMUX_OK=0
_W_TMUX=""
_W_PANES=0
_W_REPORT=()
_W_SIDECAR=()
_W_MAIL=()
_W_MAIL_NAME=()
_W_PTICK=()
_W_PTEXT=()
_W_PREAD=()
_W_PSTATE=()
_W_LASTSTATE=()
_W_DIALOG=()
_W_MAIL_FAILED=0
_W_REOPEN_DIGEST=()
_W_DONE_PANE=()
_W_SETTLE=20
_W_GAP_PENDING=0
_W_BODY_HELD=0
_W_BODY_BLOCKED=0

agent_mail::_err() {
  printf 'agent_mail: error: %s\n' "$*" >&2
}

agent_mail::_die() {
  local code="$1"
  shift
  agent_mail::_err "$*"
  exit "${code}"
}

agent_mail::_cleanup() {
  local rc=$?
  if [[ -n "${_AGENT_MAIL_TMP}" ]]; then
    rm -rf -- "${_AGENT_MAIL_TMP}" 2>/dev/null || :
  fi
  if [[ -n "${_AGENT_MAIL_LOCK}" && -n "${_AGENT_MAIL_LOCK_TOKEN}" \
    && "$(readlink -- "${_AGENT_MAIL_LOCK}" 2>/dev/null)" == "${_AGENT_MAIL_LOCK_TOKEN}" ]]; then
    rm -f -- "${_AGENT_MAIL_LOCK}" 2>/dev/null || :
  fi
  return "${rc}"
}

# agent_mail::_proc_token PID — the process's start time as one word (ps lstart),
# so a reused pid is not taken for the watcher that wrote a lock. Empty when gone.
agent_mail::_proc_token() {
  local start
  start="$(ps -o lstart= -p "$1" 2>/dev/null)" || return 0
  start="$(printf '%s' "${start}" | tr -s '[:space:]' '_')"
  start="${start#_}"
  printf '%s\n' "${start%_}"
}

# agent_mail::_lock_holder_alive TOKEN — true while the process named by a lock
# token "PID:START" still runs with that start time.
agent_mail::_lock_holder_alive() {
  local pid="${1%%:*}" start="${1#*:}"
  [[ "${pid}" =~ ^[0-9]+$ ]] && kill -0 "${pid}" 2>/dev/null \
    && [[ "$(agent_mail::_proc_token "${pid}")" == "${start}" ]]
}

# agent_mail::_watch_lock DIR — take the round's watch lock, so a second watcher
# cannot share the round's cursor and drop the first one's events. The lock is
# a symlink DIR/watch.lock whose target is "PID:START" (created in one atomic
# step, so it never exists without its owner). A lock whose owner is gone is
# taken over under DIR/watch.lock.takeover, so two contenders cannot both win.
# Exit 75 when another live watcher holds it.
agent_mail::_watch_lock() {
  local lock="$1/watch.lock" guard="$1/watch.lock.takeover" token holder age
  token="$$:$(agent_mail::_proc_token "$$")"
  if [[ ! -d "${lock}" || -L "${lock}" ]] && ln -s -- "${token}" "${lock}" 2>/dev/null; then
    _AGENT_MAIL_LOCK="${lock}" _AGENT_MAIL_LOCK_TOKEN="${token}"
    return 0
  fi
  if ! mkdir -- "${guard}" 2>/dev/null; then
    # A takeover in progress; one older than 30 s belongs to a dead contender.
    age=$(($(agent_mail::_epoch) - $(agent_mail::_mtime "${guard}" 2>/dev/null || agent_mail::_epoch)))
    if ((age < 30)); then
      agent_mail::_die "${AGENT_MAIL_EX_LOCKED}" "another watcher is starting for this round"
    fi
    rm -rf -- "${guard}"
    mkdir -- "${guard}" 2>/dev/null \
      || agent_mail::_die "${AGENT_MAIL_EX_LOCKED}" "another watcher is starting for this round"
  fi
  holder="$(readlink -- "${lock}" 2>/dev/null)" || holder=""
  if [[ -n "${holder}" ]] && agent_mail::_lock_holder_alive "${holder}"; then
    rmdir -- "${guard}" 2>/dev/null || :
    agent_mail::_die "${AGENT_MAIL_EX_LOCKED}" \
      "another watcher (pid ${holder%%:*}) watches this round; run one watcher and filter lanes with ntm-swarm.sh watch --only '*:LANE'"
  fi
  # The owner is gone (or the lock is the older directory form): replace it.
  rm -rf -- "${lock}"
  if ! ln -s -- "${token}" "${lock}" 2>/dev/null; then
    rmdir -- "${guard}" 2>/dev/null || :
    agent_mail::_die "${AGENT_MAIL_EX_LOCKED}" "another watcher took this round's lock"
  fi
  rmdir -- "${guard}" 2>/dev/null || :
  _AGENT_MAIL_LOCK="${lock}" _AGENT_MAIL_LOCK_TOKEN="${token}"
}

agent_mail::_tmp_init() {
  _AGENT_MAIL_TMP="$(mktemp -d "${TMPDIR:-/tmp}/agent-mail.XXXXXX")" \
    || agent_mail::_die 1 "cannot create a temporary directory"
}

agent_mail::_sha256() {
  local digest
  if command -v shasum >/dev/null 2>&1; then
    digest="$(shasum -a 256)" || return 1
  else
    digest="$(sha256sum)" || return 1
  fi
  printf '%s\n' "${digest%% *}"
}

agent_mail::_now() {
  date -u +%Y-%m-%dT%H:%M:%SZ
}

agent_mail::_epoch() {
  date +%s
}

# agent_mail::_mtime PATH — the file's modification time in epoch seconds.
agent_mail::_mtime() {
  # GNU first: GNU stat -f prints file-system text and fails; BSD rejects -c silently.
  stat -c '%Y' -- "$1" 2>/dev/null || stat -f '%m' -- "$1"
}

# agent_mail::_project_key DIR — the physical project path (the Agent Mail project key).
agent_mail::_project_key() {
  local key
  [[ -n "$1" ]] || agent_mail::_die "${AGENT_MAIL_EX_USAGE}" "--project DIR is required"
  key="$(cd -P -- "$1" 2>/dev/null && pwd -P)" \
    || agent_mail::_die "${AGENT_MAIL_EX_USAGE}" "--project is not a directory: $1"
  printf '%s\n' "${key}"
}

agent_mail::_project_hash() {
  local digest
  digest="$(printf '%s' "$1" | agent_mail::_sha256)" || return 1
  printf '%s\n' "${digest:0:16}"
}

# agent_mail::_state_path HASH AGENT SCOPE — a state directory path (not created).
agent_mail::_state_path() {
  printf '%s/%s/%s/%s\n' "${AGENT_MAIL_STATE_ROOT}" "$1" "$2" "$3"
}

agent_mail::_mkdir_private() {
  (umask 077 && mkdir -p -- "$1") || agent_mail::_die 1 "cannot create the state directory"
}

# agent_mail::_write_atomic PATH — write stdin to PATH by temp file and rename.
agent_mail::_write_atomic() {
  local path="$1" tmp rc=0
  tmp="$(mktemp "${path%/*}/.tmp.XXXXXX")" || return 1
  if cat >"${tmp}"; then
    :
  else
    rc=$?
    rm -f -- "${tmp}"
    return "${rc}"
  fi
  if mv -f -- "${tmp}" "${path}"; then
    return 0
  else
    rc=$?
    rm -f -- "${tmp}"
    return "${rc}"
  fi
}

# agent_mail::_counter_check_budget FILE MAX [FLOOR] — read-only pre-check for a
# durable counter. Returns 0 if below MAX, 65 if budget exhausted, 70 if corrupt/symlink.
agent_mail::_counter_check_budget() {
  local file="$1" max_val="${2:-0}" floor_val="${3:-0}" current=0 effective=0
  if [[ -L "${file}" ]]; then
    agent_mail::_err "counter file must not be a symlink: ${file}"
    return "${AGENT_MAIL_EX_CORRUPT}"
  fi
  if [[ -f "${file}" ]]; then
    current="$(cat -- "${file}" 2>/dev/null)" || return 1
    if [[ ! "${current}" =~ ^[0-9]+$ ]]; then
      agent_mail::_err "corrupt counter file: ${file}"
      return "${AGENT_MAIL_EX_CORRUPT}"
    fi
  fi
  effective=$((10#${current}))
  if [[ "${floor_val}" =~ ^[0-9]+$ ]] && ((10#${floor_val} > effective)); then
    effective=$((10#${floor_val}))
  fi
  if [[ "${max_val}" =~ ^[1-9][0-9]*$ ]] && ((effective >= 10#${max_val})); then
    return "${AGENT_MAIL_EX_INVALID}"
  fi
  return 0
}

# agent_mail::_counter_release LOCK TOKEN — release LOCK only when owned by TOKEN.
agent_mail::_counter_release() {
  local lock="$1" token="$2" owner="" rel_tmp="${1}.rel.$$"
  owner="$(cat -- "${lock}/owner" 2>/dev/null)" || owner=""
  if [[ -z "${owner}" || "${owner}" == "${token}" ]]; then
    if mv -- "${lock}" "${rel_tmp}" 2>/dev/null; then
      rm -rf -- "${rel_tmp}"
    else
      rm -rf -- "${lock}"
    fi
  fi
}

# agent_mail::_counter_increment FILE [MAX] [FLOOR] — atomically increment a
# durable non-negative integer counter under a stale-safe mkdir lock with atomic
# stale-lock takeover. Returns 65 when MAX (> 0) is already reached, and 70
# (AGENT_MAIL_EX_CORRUPT) when the counter file is symlinked or corrupt.
agent_mail::_counter_increment() {
  local file="$1" max_val="${2:-0}" floor_val="${3:-0}"
  local lock="${file}.lock" owner_file="${file}.lock/owner" guard="${file}.lock.takeover"
  local token tries=0 holder age g_age current=0 effective=0 next rc=0 stale_tmp="" acquired=0
  token="$$:$(agent_mail::_proc_token "$$")"
  while ((acquired == 0)); do
    if mkdir -- "${lock}" 2>/dev/null; then
      printf '%s\n' "${token}" >"${owner_file}" 2>/dev/null || :
      acquired=1
      break
    fi
    tries=$((tries + 1))
    holder="$(cat -- "${owner_file}" 2>/dev/null)" || holder=""
    age=$(($(agent_mail::_epoch) - $(agent_mail::_mtime "${lock}" 2>/dev/null || agent_mail::_epoch)))
    if { [[ -n "${holder}" ]] && ! agent_mail::_lock_holder_alive "${holder}"; } || ((age >= 30)); then
      if mkdir -- "${guard}" 2>/dev/null; then
        # Re-check staleness inside the takeover guard before atomic rename.
        holder="$(cat -- "${owner_file}" 2>/dev/null)" || holder=""
        age=$(($(agent_mail::_epoch) - $(agent_mail::_mtime "${lock}" 2>/dev/null || agent_mail::_epoch)))
        if [[ ! -d "${lock}" ]] || { [[ -n "${holder}" ]] && ! agent_mail::_lock_holder_alive "${holder}"; } || ((age >= 30)); then
          stale_tmp="${lock}.stale.$$.${tries}"
          if [[ -e "${lock}" || -L "${lock}" ]] && mv -- "${lock}" "${stale_tmp}" 2>/dev/null; then
            rm -rf -- "${stale_tmp}"
          fi
          if mkdir -- "${lock}" 2>/dev/null; then
            printf '%s\n' "${token}" >"${owner_file}" 2>/dev/null || :
            acquired=1
          fi
        fi
        rmdir -- "${guard}" 2>/dev/null || :
        ((acquired == 1)) && break
      else
        g_age=$(($(agent_mail::_epoch) - $(agent_mail::_mtime "${guard}" 2>/dev/null || agent_mail::_epoch)))
        if ((g_age >= 30)); then
          stale_tmp="${guard}.stale.$$.${tries}"
          if mv -- "${guard}" "${stale_tmp}" 2>/dev/null; then
            rm -rf -- "${stale_tmp}"
          fi
        fi
      fi
    fi
    if ((tries >= 50)); then
      agent_mail::_err "timed out waiting for counter lock: ${lock}"
      return "${AGENT_MAIL_EX_LOCKED}"
    fi
    sleep 0.1 2>/dev/null || sleep 1
  done
  if [[ -L "${file}" ]]; then
    agent_mail::_counter_release "${lock}" "${token}"
    agent_mail::_err "counter file must not be a symlink: ${file}"
    return "${AGENT_MAIL_EX_CORRUPT}"
  fi
  if [[ -f "${file}" ]]; then
    current="$(cat -- "${file}" 2>/dev/null)" || {
      agent_mail::_counter_release "${lock}" "${token}"
      return 1
    }
    if [[ ! "${current}" =~ ^[0-9]+$ ]]; then
      agent_mail::_counter_release "${lock}" "${token}"
      agent_mail::_err "corrupt counter file: ${file}"
      return "${AGENT_MAIL_EX_CORRUPT}"
    fi
  fi
  effective=$((10#${current}))
  if [[ "${floor_val}" =~ ^[0-9]+$ ]] && ((10#${floor_val} > effective)); then
    effective=$((10#${floor_val}))
  fi
  if [[ "${max_val}" =~ ^[1-9][0-9]*$ ]] && ((effective >= 10#${max_val})); then
    agent_mail::_counter_release "${lock}" "${token}"
    return "${AGENT_MAIL_EX_INVALID}"
  fi
  next=$((effective + 1))
  if printf '%s\n' "${next}" | agent_mail::_write_atomic "${file}"; then
    :
  else
    rc=$?
    agent_mail::_counter_release "${lock}" "${token}"
    return "${rc}"
  fi
  chmod 600 "${file}" 2>/dev/null || :
  agent_mail::_counter_release "${lock}" "${token}"
  printf '%s\n' "${next}"
}

# agent_mail::_redact_token TEXT — replace any occurrence of _AM_BEARER_TOKEN
# literally without glob/regex expansion (Bash 3.2+ safe).
agent_mail::_redact_token() {
  local text="$1" out=""
  if [[ -z "${_AM_BEARER_TOKEN:-}" || "${text}" != *"${_AM_BEARER_TOKEN}"* ]]; then
    printf '%s\n' "${text}"
    return 0
  fi
  while [[ "${text}" == *"${_AM_BEARER_TOKEN}"* ]]; do
    out+="${text%%"${_AM_BEARER_TOKEN}"*}[REDACTED]"
    text="${text#*"${_AM_BEARER_TOKEN}"}"
  done
  printf '%s\n' "${out}${text}"
}

agent_mail::_require_name() {
  local flag="$1" value="$2"
  if [[ ! "${value}" =~ ${AGENT_MAIL_NAME_RE} ]]; then
    agent_mail::_die "${AGENT_MAIL_EX_USAGE}" "${flag} is not an Agent Mail name: ${value}"
  fi
}

agent_mail::_require_token() {
  local flag="$1" value="$2"
  if [[ ! "${value}" =~ ${AGENT_MAIL_TOKEN_RE} ]]; then
    agent_mail::_die "${AGENT_MAIL_EX_USAGE}" "${flag} must match ${AGENT_MAIL_TOKEN_RE}: ${value}"
  fi
}

# agent_mail::_names_json CSV — print the comma-separated names as a JSON array, each validated.
agent_mail::_names_json() {
  local csv="$1" name json='[]'
  local -a names=()
  IFS=, read -r -a names <<<"${csv}"
  for name in ${names[@]+"${names[@]}"}; do
    [[ -n "${name}" ]] || continue
    agent_mail::_require_name --to "${name}"
    json="$(printf '%s\n' "${json}" | jq -c --arg n "${name}" 'if index([$n]) then . else . + [$n] end')" || return 1
  done
  if [[ "${json}" == '[]' ]]; then
    agent_mail::_die "${AGENT_MAIL_EX_USAGE}" "--to needs at least one Agent Mail name"
  fi
  printf '%s\n' "${json}"
}

# agent_mail::_watchdog CHILD SECONDS MARKER — kill CHILD after SECONDS, leaving MARKER.
agent_mail::_watchdog() {
  local child="$1" seconds="$2" marker="$3" sleeper=''
  trap '[[ -z "${sleeper}" ]] || kill "${sleeper}" 2>/dev/null; exit 0' TERM INT HUP
  sleep "${seconds}" &
  sleeper=$!
  wait "${sleeper}" || exit 0
  : >"${marker}"
  kill -TERM "${child}" 2>/dev/null || exit 0
  sleep 1 &
  sleeper=$!
  wait "${sleeper}" || exit 0
  kill -KILL "${child}" 2>/dev/null || :
}

# agent_mail::_load_bearer_token — set _AM_BEARER_TOKEN from the environment, or
# from HTTP_BEARER_TOKEN in the owner-only Agent Mail config.env. It is never
# printed. A missing, shared, or malformed source leaves it empty.
_AM_BEARER_TOKEN=""
agent_mail::_load_bearer_token() {
  local name path mode line value
  _AM_BEARER_TOKEN=""
  for name in AGENT_MAIL_BEARER_TOKEN HTTP_BEARER_TOKEN AGENT_MAIL_TOKEN; do
    if [[ -n "${!name:-}" ]]; then
      _AM_BEARER_TOKEN="${!name}"
      return 0
    fi
  done
  path="${NTM_SWARM_AM_CONFIG:-${XDG_CONFIG_HOME:-${HOME}/.config}/mcp-agent-mail/config.env}"
  [[ -f "${path}" && ! -L "${path}" && -O "${path}" ]] || return 0
  mode="$(stat -c '%a' "${path}" 2>/dev/null || stat -f '%Lp' "${path}" 2>/dev/null)" || return 0
  [[ "${mode}" =~ ^[0-7]+$ ]] || return 0
  (((8#${mode} & 077) == 0)) || return 0
  while IFS= read -r line || [[ -n "${line}" ]]; do
    [[ "${line}" =~ ^[[:space:]]*(export[[:space:]]+)?HTTP_BEARER_TOKEN[[:space:]]*=[[:space:]]*(.*)$ ]] || continue
    value="${BASH_REMATCH[2]%"${BASH_REMATCH[2]##*[![:space:]]}"}"
    value="${value%\"}"
    value="${value#\"}"
    value="${value%\'}"
    value="${value#\'}"
    [[ "${value}" =~ ^[A-Za-z0-9._~-]+$ ]] && _AM_BEARER_TOKEN="${value}"
    return 0
  done <"${path}"
}

# agent_mail::_am ARGS... — run am under the watchdog without bearer tokens in its
# environment, apart from inbox-events (see the header). stdout and stderr land in
# the temp directory as am.out and am.err. Returns am's exit code, or 124 when the
# watchdog stopped it.
agent_mail::_am() {
  local rc=0 child timer marker="${_AGENT_MAIL_TMP}/am.timed-out"
  rm -f -- "${marker}"
  (
    unset AGENT_MAIL_BEARER_TOKEN HTTP_BEARER_TOKEN AGENT_MAIL_TOKEN
    if [[ "${1:-}" == inbox-events && -n "${_AM_BEARER_TOKEN}" ]]; then
      export HTTP_BEARER_TOKEN="${_AM_BEARER_TOKEN}"
    fi
    exec am "$@"
  ) >"${_AGENT_MAIL_TMP}/am.out" 2>"${_AGENT_MAIL_TMP}/am.err" </dev/null &
  child=$!
  agent_mail::_watchdog "${child}" "${AGENT_MAIL_TIMEOUT}" "${marker}" &
  timer=$!
  wait "${child}" || rc=$?
  kill -TERM "${timer}" 2>/dev/null || :
  wait "${timer}" 2>/dev/null || :
  if [[ -e "${marker}" ]]; then
    return 124
  fi
  return "${rc}"
}

# agent_mail::_am_or_die VERB ARGS... — run am; exit 75 on the watchdog, 69 on failure.
agent_mail::_am_or_die() {
  local verb="$1" rc=0 detail=""
  shift
  command -v am >/dev/null 2>&1 \
    || agent_mail::_die "${AGENT_MAIL_EX_UNAVAILABLE}" "the am CLI is not on PATH (am >= ${AGENT_MAIL_MIN_AM_VERSION})"
  agent_mail::_am "$@" || rc=$?
  if ((rc == 124)); then
    agent_mail::_die "${AGENT_MAIL_EX_WATCHDOG}" "am ${verb} did not finish within ${AGENT_MAIL_TIMEOUT}s"
  fi
  if ((rc != 0)); then
    detail="$(head -n 1 -- "${_AGENT_MAIL_TMP}/am.err" 2>/dev/null | tr -d '\000-\010\013-\037' | cut -c1-200)" \
      || detail=""
    detail="$(agent_mail::_redact_token "${detail}")"
    agent_mail::_die "${AGENT_MAIL_EX_UNAVAILABLE}" "am ${verb} failed (exit ${rc})${detail:+: ${detail}}"
  fi
}

# agent_mail::_am_json — print am.out as one compact JSON value, or fail.
agent_mail::_am_json() {
  jq -sc 'if length == 1 then .[0] else error("not one JSON value") end' "${_AGENT_MAIL_TMP}/am.out" 2>/dev/null
}

# agent_mail::_message_id JSON — the message id of an am send reply.
agent_mail::_message_id() {
  printf '%s\n' "$1" | jq -r '
    [.id?, .message_id?, (.message? | objects | .id), (.deliveries? | arrays | .[0]? | objects | .payload? | objects | .id)]
    | map(select(. != null)) | if length > 0 then (.[0] | tostring) else "unknown" end'
}

# agent_mail::_parse_opts FLAGS ARGS... — normalize options into _AM_OPTS lines
# "name<TAB>value" (repeatable) and positional arguments into _AM_ARGS. FLAGS is a
# space-padded list of valueless options; every other --name takes a value.
_AM_OPTS=""
_AM_ARGS=()
agent_mail::_parse_opts() {
  local flags="$1" opt value
  shift
  _AM_OPTS=""
  _AM_ARGS=()
  while (($# > 0)); do
    case "$1" in
      --)
        shift
        while (($# > 0)); do
          _AM_ARGS+=("$1")
          shift
        done
        break
        ;;
      --*=*)
        opt="${1%%=*}"
        value="${1#*=}"
        shift
        ;;
      --*)
        opt="$1"
        shift
        if [[ "${flags}" == *" ${opt} "* ]]; then
          value=1
        else
          (($# > 0)) || agent_mail::_die "${AGENT_MAIL_EX_USAGE}" "${opt} requires a value"
          value="$1"
          shift
        fi
        ;;
      *)
        _AM_ARGS+=("$1")
        shift
        continue
        ;;
    esac
    if [[ "${value}" == *$'\t'* || "${value}" == *$'\n'* ]]; then
      agent_mail::_die "${AGENT_MAIL_EX_USAGE}" "${opt} must not contain tabs or newlines"
    fi
    _AM_OPTS+="${opt#--}"$'\t'"${value}"$'\n'
  done
}

# agent_mail::_opt NAME [DEFAULT] — the last value given for --NAME.
agent_mail::_opt() {
  local name="$1" default="${2:-}" line value="" found=0
  while IFS= read -r line; do
    [[ -n "${line}" ]] || continue
    if [[ "${line%%$'\t'*}" == "${name}" ]]; then
      value="${line#*$'\t'}"
      found=1
    fi
  done <<<"${_AM_OPTS}"
  if ((found)); then
    printf '%s\n' "${value}"
  else
    printf '%s\n' "${default}"
  fi
}

# agent_mail::_opts NAME — every value given for --NAME, one per line.
agent_mail::_opts() {
  local name="$1" line
  while IFS= read -r line; do
    [[ -n "${line}" ]] || continue
    [[ "${line%%$'\t'*}" == "${name}" ]] && printf '%s\n' "${line#*$'\t'}"
  done <<<"${_AM_OPTS}"
  return 0
}

# agent_mail::_known_opts ALLOWED — fail on any option outside ALLOWED (space-padded).
agent_mail::_known_opts() {
  local allowed="$1" line
  while IFS= read -r line; do
    [[ -n "${line}" ]] || continue
    if [[ "${allowed}" != *" ${line%%$'\t'*} "* ]]; then
      agent_mail::_die "${AGENT_MAIL_EX_USAGE}" "unknown option --${line%%$'\t'*}"
    fi
  done <<<"${_AM_OPTS}"
}

# ---------------------------------------------------------------------------
# Event packets (ntm-swarm-event/v1)
# ---------------------------------------------------------------------------

# agent_mail::_fields_filter — jq program that checks one event's fields against
# the section-3 contract (the schema's per-event fields). Input: {event, fields}.
# Output: "" when valid, else the first problem.
agent_mail::_fields_filter() {
  cat <<'EOF'
def allowed: {
  ACK: ["task", "files_reserved"],
  STATUS: ["state", "step", "done", "total", "summary", "pending_event_id"],
  BLOCKED: ["kind", "detail", "owner"],
  CONTRACT: ["owner", "request", "symbol", "files"],
  ISSUE: ["detail", "owner", "finding_id", "severity", "file", "line"],
  DONE: ["report", "schema", "status", "verdict", "tests", "files_touched", "summary", "report_json"],
  NACK: ["direction", "reason", "detail", "report", "rejected_done_seq", "next_done_seq", "retry_budget_remaining"]};
def required: {ACK: ["task"], STATUS: ["state", "step"], BLOCKED: ["kind", "detail"],
  CONTRACT: ["owner", "request"], ISSUE: ["detail"], DONE: ["report", "schema"],
  NACK: ["direction", "reason", "detail"]};
.event as $e | .fields as $f
| ([$f | keys[] | select(. as $k | allowed[$e] | index([$k]) | not)] | first) as $extra
| ([required[$e][] | select(. as $k | $f | has($k) | not)] | first) as $missing
| if $extra != null then "field \($extra) is not allowed for \($e)"
  elif $missing != null then "field \($missing) is required for \($e)"
  elif $e == "ACK" and (($f.task | length) > 200) then "field task exceeds 200 characters"
  elif $e == "STATUS" and ([$f.state] | inside(["working", "progress", "waiting_tests", "idle"]) | not)
    then "field state must be working, progress, waiting_tests, or idle"
  elif $e == "BLOCKED" and ([$f.kind] | inside(["dialog", "input", "approval", "lease_conflict", "dependency"]) | not)
    then "field kind must be dialog, input, approval, lease_conflict, or dependency"
  elif $e == "ISSUE" and ($f | has("severity")) and ([$f.severity] | inside(["critical", "high", "medium", "low"]) | not)
    then "field severity must be critical, high, medium, or low"
  elif $e == "DONE" and (($f | has("status")) == ($f | has("verdict")))
    then "DONE needs exactly one of status and verdict"
  elif $e == "NACK" and $f.direction == "lane_to_lead"
    and ([$f.reason] | inside(["prompt_unparsable", "nonce_mismatch"]) | not)
    then "a lane_to_lead NACK reason must be prompt_unparsable or nonce_mismatch"
  elif $e == "NACK" and $f.direction == "lead_to_lane"
    and ([$f.reason] | inside(["report_missing", "report_invalid", "nonce_mismatch", "contract_rejected"]) | not)
    then "a lead_to_lane NACK reason must be report_missing, report_invalid, nonce_mismatch, or contract_rejected"
  elif $e == "NACK" and ([$f.direction] | inside(["lane_to_lead", "lead_to_lane"]) | not)
    then "field direction must be lane_to_lead or lead_to_lane"
  elif (($f.owner? // "x") | test("^[^:\\s]+$") | not) then "field owner must be a logical lane"
  elif ([$f | to_entries[] | select((.key == "done" or .key == "total" or .key == "retry_budget_remaining")
        and ((.value | type) != "number" or .value < 0))] | length) > 0 then "counts must be integers >= 0"
  elif ([$f | to_entries[] | select((.key == "line" or .key == "rejected_done_seq")
        and ((.value | type) != "number" or .value < 1))] | length) > 0 then "line and rejected_done_seq must be >= 1"
  elif ($f | has("next_done_seq")) and (($f.next_done_seq | type) != "number" or $f.next_done_seq < 2)
    then "next_done_seq must be >= 2"
  elif ($f | has("retry_budget_remaining")) and $f.retry_budget_remaining > 2 then "retry_budget_remaining must be 0..2"
  else "" end
EOF
}

# agent_mail::_report_problem REPORT_JSON LANE ROUND NONCE — print "" when REPORT_JSON
# is a terminal report for this assignment, else the first problem.
agent_mail::_report_problem() {
  printf '%s\n' "$1" | jq -r --arg lane "$2" --argjson round "$3" --arg nonce "$4" --argjson assignment "${5:-null}" '
    def comparison($source; $finish):
      if $source == null or $finish == null or $finish.fingerprint == null then "unknown"
      elif $source.algorithm != $finish.fingerprint.algorithm or $source.format != $finish.fingerprint.format
        or $source.scope != $finish.fingerprint.scope then "unknown"
      elif $source.value == $finish.fingerprint.value then "match" else "stale" end;
    def ordered($start; $finish):
      (try ($start | fromdateiso8601) catch null) as $a
      | (try ($finish | fromdateiso8601) catch null) as $b
      | $a != null and $b != null and $a <= $b;
    def capture_consistent($phase):
      . == null or (.phase == $phase and .assignment.lane == $lane
        and .assignment.round == $round and .assignment.nonce == $nonce
        and (if .fingerprint == null then true else .fingerprint.scope == .scope end)
        and (if $assignment == null then true else
          .assignment.run_id == $assignment.run_id and .scope == $assignment.scope
          and .expected.revision == $assignment.source.revision end));
    if type != "object" then "the report is not a JSON object"
    elif (.schema != "art-swarm-impl-report/v1" and .schema != "art-swarm-impl-review/v1")
      then "the report schema is not art-swarm-impl-report/v1 or art-swarm-impl-review/v1"
    elif .lane != $lane then "the report lane is not \($lane)"
    elif .round != $round then "the report round is not \($round)"
    elif .nonce != $nonce then "the report nonce does not match"
    elif .provenance != null and ((.provenance.start | capture_consistent("start")) | not)
      then "the provenance start capture does not match the report"
    elif .provenance != null and ((.provenance.finish | capture_consistent("finish")) | not)
      then "the provenance finish capture does not match the report"
    elif .provenance.start != null and .provenance.finish != null
      and (ordered(.provenance.start.captured_at; .provenance.finish.captured_at) | not)
      then "the provenance capture times are invalid or reversed"
    elif .provenance != null and (.provenance as $p |
      any($p.checks[]?; .comparison_to_finish != comparison(.source; $p.finish)))
      then "the provenance check source comparison is inconsistent"
    elif .schema == "art-swarm-impl-report/v1" and .status == "partial" then "the report is partial (not terminal)"
    elif .schema == "art-swarm-impl-report/v1" and ([.status] | inside(["ok", "failed"]) | not)
      then "the report status is not ok or failed"
    elif .schema == "art-swarm-impl-report/v1"
      and (all(.tests.passed, .tests.failed, .tests.skipped; type == "number" and . >= 0 and . == floor) | not)
      then "the report test counts must be nonnegative integers"
    elif .schema == "art-swarm-impl-review/v1"
      and ([.verdict] | inside(["APPROVE", "APPROVE_WITH_NITS", "NEEDS_FIX"]) | not)
      then "the review verdict is not terminal"
    else "" end' 2>/dev/null || printf 'the report is not valid JSON\n'
}

# agent_mail::_typed_field KEY VALUE — print the JSON value for one --field.
agent_mail::_typed_field() {
  local key="$1" value="$2"
  case "${key}" in
    done | total | line | rejected_done_seq | next_done_seq | retry_budget_remaining)
      [[ "${value}" =~ ^[0-9]+$ ]] \
        || agent_mail::_die "${AGENT_MAIL_EX_INVALID}" "field ${key} must be an integer"
      printf '%s\n' "$((10#${value}))"
      ;;
    files_reserved | files | files_touched)
      jq -nc --arg v "${value}" '$v | split(",") | map(select(. != ""))'
      ;;
    *) jq -nc --arg v "${value}" '$v' ;;
  esac
}

# agent_mail::_subject SWARM ROUND LANE EVENT FIELDS — the <= 80 character subject.
agent_mail::_subject() {
  local summary subject
  summary="$(printf '%s\n' "$5" | jq -r --arg e "$4" '
    if $e == "ACK" then .task
    elif $e == "STATUS" then (.summary // .step)
    elif $e == "BLOCKED" or $e == "ISSUE" then .detail
    elif $e == "CONTRACT" then .request
    elif $e == "DONE" then ((.status // .verdict) + (if .summary then " " + .summary else "" end))
    elif $e == "NACK" then (.direction + " " + .reason)
    else "" end | tostring | gsub("[\\r\\n\\t]+"; " ")')" || summary=""
  subject="[$1 r$2 $3] $4: ${summary}"
  printf '%s\n' "${subject:0:80}"
}

# agent_mail::_event_policy EVENT DIRECTION — "importance ack_required" for an event.
agent_mail::_event_policy() {
  case "$1" in
    ACK | STATUS | DONE) printf 'normal false\n' ;;
    BLOCKED) printf 'urgent true\n' ;;
    CONTRACT) printf 'high true\n' ;;
    ISSUE) printf 'high false\n' ;;
    NACK) if [[ "$2" == lead_to_lane ]]; then printf 'high true\n'; else printf 'high false\n'; fi ;;
  esac
}

# agent_mail::_outbox_seq DIR PREFIX — the highest delivered seq among records whose id starts with PREFIX.
agent_mail::_outbox_seq() {
  local dir="$1" prefix="$2" record max=0 seq
  [[ -d "${dir}" ]] || {
    printf '0\n'
    return 0
  }
  for record in "${dir}"/*.json; do
    [[ -f "${record}" ]] || continue
    seq="$(jq -r --arg p "${prefix}" \
      'if (.id | startswith($p)) and .status == "delivered" then .seq else 0 end' "${record}" 2>/dev/null)" || seq=0
    [[ "${seq}" =~ ^[0-9]+$ ]] || seq=0
    ((seq > max)) && max="${seq}"
  done
  printf '%s\n' "${max}"
}

# agent_mail::_send_record RECORD_PATH — send the recorded request through am mail
# send and mark it delivered. Prints the delivery receipt JSON.
agent_mail::_send_record() {
  local path="$1" record message_id
  local -a argv=()
  record="$(cat -- "${path}")" || return 1
  argv=(mail send --project "$(printf '%s\n' "${record}" | jq -r '.project_key')"
    --from "$(printf '%s\n' "${record}" | jq -r '.sender_name')"
    --to "$(printf '%s\n' "${record}" | jq -r '.to | join(",")')"
    --subject "$(printf '%s\n' "${record}" | jq -r '.subject')"
    --body "$(printf '%s\n' "${record}" | jq -jr '.body_md')"
    --importance "$(printf '%s\n' "${record}" | jq -r '.importance')")
  if [[ "$(printf '%s\n' "${record}" | jq -r '.thread_id // ""')" != "" ]]; then
    argv+=(--thread-id "$(printf '%s\n' "${record}" | jq -r '.thread_id')")
  fi
  if printf '%s\n' "${record}" | jq -e '.ack_required == true' >/dev/null; then
    argv+=(--ack-required)
  fi
  argv+=(--json)
  agent_mail::_am_or_die send "${argv[@]}"
  message_id="$(agent_mail::_message_id "$(agent_mail::_am_json || printf '{}')")"
  printf '%s\n' "${record}" | jq -c --arg id "${message_id}" --arg at "$(agent_mail::_now)" \
    '.status = "delivered" | .message_id = $id | .delivered_at = $at' | agent_mail::_write_atomic "${path}" \
    || agent_mail::_die 1 "sent, but could not mark the outbox record delivered: ${path}"
  printf '%s\n' "${record}" | jq -c --arg id "${message_id}" \
    '{id, seq, message_id: $id, to, thread_id, subject, delivered: true}'
}

agent_mail::cmd_event() {
  local event="${1:-}"
  shift || true
  agent_mail::_parse_opts ' --report-stdin --compose-only ' "$@"
  agent_mail::_known_opts ' project agent swarm round lane nonce to seq thread field report report-stdin compose-only '
  ((${#_AM_ARGS[@]} == 0)) || agent_mail::_die "${AGENT_MAIL_EX_USAGE}" "event takes one EVENT and options"
  case "${event}" in
    ACK | STATUS | BLOCKED | CONTRACT | ISSUE | DONE | NACK) ;;
    *) agent_mail::_die "${AGENT_MAIL_EX_USAGE}" "event must be ACK, STATUS, BLOCKED, CONTRACT, ISSUE, DONE, or NACK" ;;
  esac
  local project agent swarm round lane nonce to seq thread report report_stdin compose_only
  local key phash fields line field_key field_value to_json direction="" prefix event_id outbox record_path
  local report_json="" problem compact ts packet subject policy importance ack status
  project="$(agent_mail::_opt project)"
  agent="$(agent_mail::_opt agent)"
  swarm="$(agent_mail::_opt swarm)"
  round="$(agent_mail::_opt round)"
  lane="$(agent_mail::_opt lane)"
  nonce="$(agent_mail::_opt nonce)"
  to="$(agent_mail::_opt to)"
  seq="$(agent_mail::_opt seq)"
  thread="$(agent_mail::_opt thread)"
  report="$(agent_mail::_opt report)"
  report_stdin="$(agent_mail::_opt report-stdin 0)"
  compose_only="$(agent_mail::_opt compose-only 0)"
  for key in project agent swarm round lane nonce to; do
    [[ -n "$(agent_mail::_opt "${key}")" ]] || agent_mail::_die "${AGENT_MAIL_EX_USAGE}" "event requires --${key}"
  done
  agent_mail::_require_name --agent "${agent}"
  agent_mail::_require_token --swarm "${swarm}"
  agent_mail::_require_token --lane "${lane}"
  [[ "${round}" =~ ^[1-9][0-9]*$ ]] || agent_mail::_die "${AGENT_MAIL_EX_USAGE}" "--round must be an integer >= 1"
  [[ "${nonce}" =~ ^[0-9a-f]{32}$ ]] || agent_mail::_die "${AGENT_MAIL_EX_USAGE}" "--nonce must be 32 lowercase hex digits"
  [[ -z "${seq}" || "${seq}" =~ ^[1-9][0-9]*$ ]] || agent_mail::_die "${AGENT_MAIL_EX_USAGE}" "--seq must be an integer >= 1"
  thread="${thread:-${swarm}-r${round}-${lane}}"
  [[ "${thread}" =~ ${AGENT_MAIL_THREAD_RE} ]] || agent_mail::_die "${AGENT_MAIL_EX_USAGE}" "invalid --thread: ${thread}"
  to_json="$(agent_mail::_names_json "${to}")"
  key="$(agent_mail::_project_key "${project}")"
  phash="$(agent_mail::_project_hash "${key}")"

  fields='{}'
  while IFS= read -r line; do
    [[ -n "${line}" ]] || continue
    field_key="${line%%=*}"
    field_value="${line#*=}"
    if [[ "${line}" != *=* || ! "${field_key}" =~ ^[a-z_]+$ ]]; then
      agent_mail::_die "${AGENT_MAIL_EX_USAGE}" "--field takes key=value: ${line}"
    fi
    # A plain assignment, so a typing failure exits with its own code (65).
    field_value="$(agent_mail::_typed_field "${field_key}" "${field_value}")"
    fields="$(printf '%s\n' "${fields}" | jq -c --arg k "${field_key}" --argjson v "${field_value}" '.[$k] = $v')" \
      || return 1
  done <<<"$(agent_mail::_opts field)"

  if [[ "${event}" == DONE ]]; then
    [[ -n "${report}" ]] || agent_mail::_die "${AGENT_MAIL_EX_USAGE}" "DONE requires --report PATH"
    if [[ "${report_stdin}" == 1 ]]; then
      report_json="$(cat)"
    else
      [[ -f "${report}" ]] || agent_mail::_die "${AGENT_MAIL_EX_INVALID}" "the report is missing: ${report}"
      report_json="$(cat -- "${report}")"
    fi
    problem="$(agent_mail::_report_problem "${report_json}" "${lane}" "${round}" "${nonce}")"
    [[ -z "${problem}" ]] || agent_mail::_die "${AGENT_MAIL_EX_INVALID}" "${problem}; DONE was not sent"
    compact="$(printf '%s\n' "${report_json}" | jq -c .)"
    fields="$(printf '%s\n%s\n' "${fields}" "${compact}" | jq -cs --arg path "${report}" '
      .[0] as $f | .[1] as $r
      | $f + {report: $path, schema: $r.schema}
      + (if $r.schema == "art-swarm-impl-report/v1" then {status: $r.status} else {verdict: $r.verdict} end)
      + (if ($r.tests | type) == "object"
           and all($r.tests.passed, $r.tests.failed, $r.tests.skipped; type == "number" and . >= 0 and . == floor)
         then {tests: ($r.tests | {passed, failed, skipped})} else {} end)')" || return 1
    if [[ "${report_stdin}" == 1 ]]; then
      if (($(agent_mail::_bytes "${compact}") > AGENT_MAIL_REPORT_JSON_MAX)); then
        agent_mail::_die "${AGENT_MAIL_EX_INVALID}" "report_json exceeds 256 KiB; DONE was not sent"
      fi
      fields="$(printf '%s\n%s\n' "${fields}" "${compact}" | jq -cs '.[0] + {report_json: .[1]}')" || return 1
    fi
  elif [[ -n "${report}" || "${report_stdin}" == 1 ]]; then
    agent_mail::_die "${AGENT_MAIL_EX_USAGE}" "--report applies to DONE only"
  fi
  problem="$(printf '%s\n' "${fields}" | jq -c --arg e "${event}" '{event: $e, fields: .}' \
    | jq -r "$(agent_mail::_fields_filter)")"
  [[ -z "${problem}" ]] || agent_mail::_die "${AGENT_MAIL_EX_INVALID}" "${problem}"

  # event_id: <swarm>:r<round>:<lane>:<nonce>:<EVENT>:<seq>, with the direction before seq for NACK.
  prefix="${swarm}:r${round}:${lane}:${nonce}:${event}:"
  if [[ "${event}" == NACK ]]; then
    direction="$(printf '%s\n' "${fields}" | jq -r '.direction')"
    prefix+="${direction}:"
  fi
  outbox="$(agent_mail::_state_path "${phash}" "${agent}" "${swarm}-r${round}")/outbox"
  local outbox_max=0 nack_counter="" nack_rc=0
  outbox_max="$(agent_mail::_outbox_seq "${outbox}" "${prefix}")"
  if [[ -z "${seq}" ]]; then
    seq=$((outbox_max + 1))
  fi
  event_id="${prefix}${seq}"
  record_path="${outbox}/$(printf '%s' "${event_id}" | agent_mail::_sha256).json"

  if [[ -f "${record_path}" ]]; then
    status="$(jq -r '.status' "${record_path}")"
    if [[ "${status}" == delivered ]]; then
      agent_mail::_die "${AGENT_MAIL_EX_INVALID}" "${event_id} was already delivered; a new send needs the next seq"
    fi
    if [[ "${compose_only}" == 1 ]]; then
      jq -c '{event_id: .id, subject, body: (.body_md | fromjson), body_md, importance, ack_required,
              thread: .thread_id, to, recorded: true}' "${record_path}"
      return 0
    fi
    # A pending record is a request whose outcome is unknown: resend it unchanged.
    agent_mail::_err "resending the recorded request for ${event_id} unchanged (its original ts and fields)"
    agent_mail::_send_record "${record_path}"
    return 0
  fi

  # R1-AM-4 / m-12: pre-check NACK budget before composing/writing outbox, then
  # atomically increment the durable counter AFTER the pending outbox record exists.
  if [[ "${event}" == NACK ]]; then
    if ((10#${seq} > AGENT_MAIL_MAX_NACKS || outbox_max >= AGENT_MAIL_MAX_NACKS)); then
      agent_mail::_die "${AGENT_MAIL_EX_INVALID}" \
        "NACK retry budget exhausted for ${lane} (${direction}): max ${AGENT_MAIL_MAX_NACKS} NACKs allowed"
    fi
    if [[ "${compose_only}" != 1 ]]; then
      agent_mail::_mkdir_private "${outbox%/*}"
      nack_counter="${outbox%/*}/nack-count-${lane}-${direction}"
      nack_rc=0
      agent_mail::_counter_check_budget "${nack_counter}" "${AGENT_MAIL_MAX_NACKS}" "${outbox_max}" || nack_rc=$?
      if ((nack_rc == AGENT_MAIL_EX_INVALID)); then
        agent_mail::_die "${AGENT_MAIL_EX_INVALID}" \
          "NACK retry budget exhausted for ${lane} (${direction}): max ${AGENT_MAIL_MAX_NACKS} NACKs allowed"
      elif ((nack_rc != 0)); then
        exit "${nack_rc}"
      fi
    fi
  fi

  ts="$(agent_mail::_now)"
  packet="$(printf '%s\n' "${fields}" | jq -c --arg schema "${AGENT_MAIL_EVENT_SCHEMA}" --arg id "${event_id}" --arg e "${event}" \
    --arg swarm "${swarm}" --argjson round "${round}" --arg lane "${lane}" --arg nonce "${nonce}" \
    --argjson seq "${seq}" --arg ts "${ts}" \
    '{schema: $schema, event_id: $id, event: $e, swarm: $swarm, round: $round, lane: $lane, nonce: $nonce,
      seq: $seq, ts: $ts, fields: .}')"
  subject="$(agent_mail::_subject "${swarm}" "${round}" "${lane}" "${event}" "${fields}")"
  policy="$(agent_mail::_event_policy "${event}" "${direction}")"
  importance="${policy% *}"
  ack="${policy#* }"
  if [[ "${compose_only}" == 1 ]]; then
    printf '%s\n' "${packet}" | jq -c --arg id "${event_id}" --arg subject "${subject}" --arg importance "${importance}" \
      --argjson ack "${ack}" --arg thread "${thread}" --argjson to "${to_json}" \
      '. as $body | {event_id: $id, subject: $subject, body: $body, body_md: ($body | tojson), importance: $importance,
        ack_required: $ack, thread: $thread, to: $to}'
    return 0
  fi
  agent_mail::_mkdir_private "${outbox}"
  printf '%s' "${packet}" | jq -Rsc --arg id "${event_id}" --arg project "${key}" --arg sender "${agent}" --argjson to "${to_json}" \
    --arg subject "${subject}" --arg thread "${thread}" --arg importance "${importance}" --argjson ack "${ack}" \
    --argjson seq "${seq}" --arg ts "${ts}" \
    '. as $body | {id: $id, project_key: $project, sender_name: $sender, to: $to, subject: $subject, thread_id: $thread,
      importance: $importance, ack_required: $ack, seq: $seq, ts: $ts, body_md: $body, status: "pending"}' \
    | agent_mail::_write_atomic "${record_path}" || agent_mail::_die 1 "could not record ${event_id} in the outbox"
  if [[ "${event}" == NACK ]]; then
    nack_rc=0
    agent_mail::_counter_increment "${nack_counter}" "${AGENT_MAIL_MAX_NACKS}" "${outbox_max}" >/dev/null || nack_rc=$?
    if ((nack_rc != 0)); then
      rm -f -- "${record_path}"
      if ((nack_rc == AGENT_MAIL_EX_INVALID)); then
        agent_mail::_die "${AGENT_MAIL_EX_INVALID}" \
          "NACK retry budget exhausted for ${lane} (${direction}): max ${AGENT_MAIL_MAX_NACKS} NACKs allowed"
      fi
      exit "${nack_rc}"
    fi
  fi
  agent_mail::_send_record "${record_path}"
}

# Pure composition for the front door: its validated assignment publication is
# supplied on stdin. Ignore request body scaffolds; derive the complete report
# and event from the assignment, then validate both before emitting any bytes.
agent_mail::cmd_compose() {
  agent_mail::_parse_opts ' ' "$@"
  agent_mail::_known_opts ' report seq '
  ((${#_AM_ARGS[@]} == 0)) || agent_mail::_die 64 'compose takes options only'
  local report seq binding payload reserved schema lane round nonce problem packet request input_size
  report="$(agent_mail::_opt report)"
  seq="$(agent_mail::_opt seq)"
  [[ "${seq}" =~ ^[1-9][0-9]*$ ]] || agent_mail::_die 64 '--seq must be an integer >= 1'
  [[ -f "${report}" && -r "${report}" && ! -L "${report}" ]] \
    || agent_mail::_die 65 'report must be a readable regular file'
  binding="$(jq -ces 'select(length == 1 and (.[0] | type) == "object") | .[0]' 2>/dev/null)" \
    || agent_mail::_die 65 'assignment publication must be one JSON object'
  printf '%s\n' "${binding}" >"${_AGENT_MAIL_TMP}/binding.json" || return 1
  printf '%s\n' "${binding}" | jq '.assignment' >"${_AGENT_MAIL_TMP}/assignment.json" || return 1
  agent_mail::_validator_ok || agent_mail::_die 69 'validator_unavailable; no request composed'
  agent_mail::_schema_valid "${_AGENT_MAIL_TMP}/assignment.json" artagon-ntm-assignment/v1 \
    || agent_mail::_die "${_AGENT_MAIL_SCHEMA_RC}" "assignment ${_AGENT_MAIL_SCHEMA_ERR}"
  # Bound the raw input before parsing; allow whitespace beyond the compact cap.
  head -c "$((AGENT_MAIL_REPORT_INPUT_MAX + 1))" -- "${report}" >"${_AGENT_MAIL_TMP}/report-input.json" \
    || agent_mail::_die 65 'report could not be read'
  input_size="$(wc -c <"${_AGENT_MAIL_TMP}/report-input.json")" || return 1
  ((input_size <= AGENT_MAIL_REPORT_INPUT_MAX)) || agent_mail::_die 65 'report path=$ kind=too_large'
  payload="$(jq -ces 'select(length == 1 and (.[0] | type) == "object") | .[0]' -- "${_AGENT_MAIL_TMP}/report-input.json" 2>/dev/null)" \
    || agent_mail::_die 65 'report must contain one JSON object'
  (($(agent_mail::_bytes "${payload}") <= AGENT_MAIL_REPORT_JSON_MAX)) \
    || agent_mail::_die 65 'report path=$ kind=too_large'
  reserved="$(printf '%s\n' "${payload}" | jq -r 'first(["schema", "lane", "round", "nonce"][] as $k | select(has($k)) | $k) // empty')" || return 1
  [[ -z "${reserved}" ]] || agent_mail::_die 65 "report path=\$.${reserved} kind=reserved_identity"
  printf '%s\n' "${payload}" >"${_AGENT_MAIL_TMP}/payload.json" || return 1
  payload="$(jq -nc --slurpfile b "${_AGENT_MAIL_TMP}/binding.json" --slurpfile p "${_AGENT_MAIL_TMP}/payload.json" \
    '$p[0] + ($b[0].assignment | {schema: .report.schema, lane, round, nonce})')" || return 1
  printf '%s\n' "${payload}" >"${_AGENT_MAIL_TMP}/report.json" || return 1
  schema="$(printf '%s\n' "${binding}" | jq -r '.assignment.report.schema')" || return 1
  agent_mail::_schema_valid "${_AGENT_MAIL_TMP}/report.json" "${schema}" \
    || agent_mail::_die "${_AGENT_MAIL_SCHEMA_RC}" "report ${_AGENT_MAIL_SCHEMA_ERR}"
  problem="$(agent_mail::_escape_path "${_AGENT_MAIL_TMP}/report.json")"
  [[ -z "${problem}" ]] || agent_mail::_die 65 "report path=${problem} kind=markdown_escape"
  (($(agent_mail::_bytes "${payload}") <= AGENT_MAIL_REPORT_JSON_MAX)) \
    || agent_mail::_die 65 'report path=$ kind=too_large'
  lane="$(printf '%s\n' "${binding}" | jq -r '.assignment.lane')"
  round="$(printf '%s\n' "${binding}" | jq -r '.assignment.round')"
  nonce="$(printf '%s\n' "${binding}" | jq -r '.assignment.nonce')"
  problem="$(agent_mail::_report_problem "${payload}" "${lane}" "${round}" "${nonce}" "$(printf '%s\n' "${binding}" | jq -c '.assignment')")"
  [[ -z "${problem}" ]] || agent_mail::_die 65 'report path=$ kind=not_terminal'
  # The publication is generated locally by the guarded front door. Only its
  # routing fields are used; neither serialized body_md nor placeholder ts is
  # read or edited. Generate the timestamp once and retain the exact request
  # for an uncertain-delivery retry rather than composing it again.
  packet="$(jq -nc --slurpfile b "${_AGENT_MAIL_TMP}/binding.json" --slurpfile r "${_AGENT_MAIL_TMP}/report.json" \
    --argjson seq "${seq}" --arg ts "$(agent_mail::_now)" '
    $b[0] as $b | $r[0] as $r
  | $b.assignment as $a
    | {schema: "ntm-swarm-event/v1", event: "DONE", swarm: $a.swarm,
       round: $a.round, lane: $a.lane, nonce: $a.nonce, seq: $seq, ts: $ts,
       fields: ({report: $a.report.path, schema: $r.schema, report_json: $r}
         + if $r | has("verdict") then {verdict: $r.verdict}
           else {status: $r.status, tests: ($r.tests | {passed, failed, skipped})} end)}
    | .event_id = ($a.swarm + ":r" + ($a.round | tostring) + ":" + $a.lane + ":" + $a.nonce + ":DONE:" + ($seq | tostring))')" || return 1
  printf '%s\n' "${packet}" >"${_AGENT_MAIL_TMP}/packet.json" || return 1
  agent_mail::_schema_valid "${_AGENT_MAIL_TMP}/packet.json" ntm-swarm-event/v1 \
    || agent_mail::_die "${_AGENT_MAIL_SCHEMA_RC}" "envelope ${_AGENT_MAIL_SCHEMA_ERR}"
  request="$(jq -nc --slurpfile b "${_AGENT_MAIL_TMP}/binding.json" --slurpfile p "${_AGENT_MAIL_TMP}/packet.json" '
    $b[0] as $b | $p[0] as $p
  | {project_key: $b.completion_request.project_key, sender_name: $b.assignment.mail_name,
     to: $b.completion_request.to, thread_id: $b.assignment.bead.id,
     subject: (("[" + $p.swarm + " r" + ($p.round | tostring) + " " + $p.lane + "] DONE: " + $b.assignment.bead.id)[0:80]),
     body_md: ($p | tojson), idempotency_key: $p.event_id, importance: "normal", ack_required: false}')" || return 1
  printf '%s\n' "${request}"
}

# Typed pure composition shares the canonical report, field, envelope and policy
# authorities. The protocol tools supply a guarded assignment publication and
# retain the resulting bytes; no outbox or transport path is reachable here.
agent_mail::cmd_compose_typed() {
  agent_mail::_parse_opts ' ' "$@"
  agent_mail::_known_opts ' event payload seq '
  ((${#_AM_ARGS[@]} == 0)) || agent_mail::_die 64 'compose-typed takes options only'
  local event payload seq binding fields packet request direction="" policy importance ack problem bytes
  event="$(agent_mail::_opt event)"
  payload="$(agent_mail::_opt payload)"
  seq="$(agent_mail::_opt seq)"
  case "${event}" in ACK | STATUS | BLOCKED | CONTRACT | ISSUE | DONE | NACK) ;;
    *) agent_mail::_die 64 'unsupported event' ;; esac
  [[ "${seq}" =~ ^[1-9][0-9]*$ ]] || agent_mail::_die 64 'seq must be a positive integer'
  [[ -f "${payload}" && -r "${payload}" && ! -L "${payload}" ]] || agent_mail::_die 65 'payload path=$ kind=invalid_file'
  binding="$(jq -ces 'select(length == 1 and (.[0]|type) == "object") | .[0]' 2>/dev/null)" \
    || agent_mail::_die 65 'binding path=$ kind=invalid_json'
  if [[ "${event}" == DONE ]]; then
    printf '%s\n' "${binding}" | agent_mail::cmd_compose --report "${payload}" --seq "${seq}"
    return $?
  fi
  printf '%s\n' "${binding}" >"${_AGENT_MAIL_TMP}/typed-binding.json" || return 1
  printf '%s\n' "${binding}" | jq '.assignment' >"${_AGENT_MAIL_TMP}/typed-assignment.json" || return 1
  agent_mail::_validator_ok || agent_mail::_die 69 'validator_unavailable; no request composed'
  agent_mail::_schema_valid "${_AGENT_MAIL_TMP}/typed-assignment.json" artagon-ntm-assignment/v1 \
    || agent_mail::_die "${_AGENT_MAIL_SCHEMA_RC}" "assignment ${_AGENT_MAIL_SCHEMA_ERR}"
  head -c "$((AGENT_MAIL_REPORT_INPUT_MAX + 1))" -- "${payload}" >"${_AGENT_MAIL_TMP}/typed-payload.json" \
    || agent_mail::_die 65 'payload path=$ kind=unreadable'
  bytes="$(wc -c <"${_AGENT_MAIL_TMP}/typed-payload.json")" || return 1
  ((bytes <= AGENT_MAIL_REPORT_INPUT_MAX)) || agent_mail::_die 65 'payload path=$ kind=too_large'
  fields="$(jq -ces 'select(length == 1 and (.[0]|type) == "object") | .[0]' "${_AGENT_MAIL_TMP}/typed-payload.json" 2>/dev/null)" \
    || agent_mail::_die 65 'payload path=$ kind=invalid_json'
  problem="$(jq -nr --arg event "${event}" --argjson fields "${fields}" '{event:$event,fields:$fields}' \
    | jq -r "$(agent_mail::_fields_filter)" 2>/dev/null)" \
    || agent_mail::_die 65 'payload path=$ kind=invalid_fields'
  [[ -z "${problem}" ]] || agent_mail::_die 65 'payload path=$ kind=invalid_fields'
  [[ "${event}" != NACK ]] || direction="$(printf '%s\n' "${fields}" | jq -r '.direction')"
  policy="$(agent_mail::_event_policy "${event}" "${direction}")" || return 1
  importance="${policy% *}"
  ack="${policy#* }"
  packet="$(jq -nc --slurpfile b "${_AGENT_MAIL_TMP}/typed-binding.json" --arg event "${event}" \
    --argjson fields "${fields}" --argjson seq "${seq}" --arg ts "$(agent_mail::_now)" --arg direction "${direction}" '
      $b[0].assignment as $a
      | {schema:"ntm-swarm-event/v1",event:$event,swarm:$a.swarm,round:$a.round,lane:$a.lane,
         nonce:$a.nonce,seq:$seq,ts:$ts,fields:$fields}
      | .event_id = ($a.swarm+":r"+($a.round|tostring)+":"+$a.lane+":"+$a.nonce+":"+$event+":"
         +(if $event == "NACK" then $direction+":" else "" end)+($seq|tostring))')" || return 1
  printf '%s\n' "${packet}" >"${_AGENT_MAIL_TMP}/typed-packet.json" || return 1
  agent_mail::_schema_valid "${_AGENT_MAIL_TMP}/typed-packet.json" ntm-swarm-event/v1 \
    || agent_mail::_die "${_AGENT_MAIL_SCHEMA_RC}" "envelope ${_AGENT_MAIL_SCHEMA_ERR}"
  local subject swarm round lane
  swarm="$(printf '%s\n' "${packet}" | jq -r '.swarm')"
  round="$(printf '%s\n' "${packet}" | jq -r '.round')"
  lane="$(printf '%s\n' "${packet}" | jq -r '.lane')"
  subject="$(agent_mail::_subject "${swarm}" "${round}" "${lane}" "${event}" "${fields}")" || return 1
  request="$(jq -nc --slurpfile b "${_AGENT_MAIL_TMP}/typed-binding.json" --argjson packet "${packet}" \
    --arg subject "${subject}" --arg importance "${importance}" --argjson ack "${ack}" --arg direction "${direction}" '
      $b[0] as $b | $b.assignment as $a
      | {project_key:$b.completion_request.project_key,
         sender_name:(if $direction == "lead_to_lane" then $b.completion_request.to[0] else $a.mail_name end),
         to:(if $direction == "lead_to_lane" then [$a.mail_name] else $b.completion_request.to end),
         thread_id:$a.bead.id,subject:$subject,body_md:($packet|tojson),idempotency_key:$packet.event_id,
         importance:$importance,ack_required:$ack}')" || return 1
  printf '%s\n' "${request}"
}

agent_mail::cmd_send() {
  agent_mail::_parse_opts ' --ack-required ' "$@"
  agent_mail::_known_opts ' project agent to subject body body-file op-id thread importance ack-required '
  ((${#_AM_ARGS[@]} == 0)) || agent_mail::_die "${AGENT_MAIL_EX_USAGE}" "send takes options only"
  local project agent to subject body body_file op_id thread importance ack key phash op_digest message_op_id
  local outbox record_path to_json
  project="$(agent_mail::_opt project)"
  agent="$(agent_mail::_opt agent)"
  to="$(agent_mail::_opt to)"
  subject="$(agent_mail::_opt subject)"
  body="$(agent_mail::_opt body)"
  body_file="$(agent_mail::_opt body-file)"
  op_id="$(agent_mail::_opt op-id)"
  thread="$(agent_mail::_opt thread)"
  importance="$(agent_mail::_opt importance normal)"
  ack="$(agent_mail::_opt ack-required 0)"
  [[ -n "${agent}" && -n "${to}" && -n "${subject}" ]] \
    || agent_mail::_die "${AGENT_MAIL_EX_USAGE}" "send requires --agent, --to, and --subject"
  [[ -n "${op_id}" ]] || agent_mail::_die "${AGENT_MAIL_EX_USAGE}" "send requires --op-id K (the idempotency identity)"
  if [[ -n "${body}" && -n "${body_file}" || -z "${body}" && -z "${body_file}" ]]; then
    agent_mail::_die "${AGENT_MAIL_EX_USAGE}" "send takes exactly one of --body and --body-file"
  fi
  case "${importance}" in
    low | normal | high | urgent) ;;
    *) agent_mail::_die "${AGENT_MAIL_EX_USAGE}" "--importance must be low, normal, high, or urgent" ;;
  esac
  [[ -z "${thread}" || "${thread}" =~ ${AGENT_MAIL_THREAD_RE} ]] \
    || agent_mail::_die "${AGENT_MAIL_EX_USAGE}" "invalid --thread: ${thread}"
  if [[ -n "${body_file}" ]]; then
    [[ -f "${body_file}" ]] || agent_mail::_die "${AGENT_MAIL_EX_USAGE}" "--body-file is not a file: ${body_file}"
    body="$(cat -- "${body_file}")"
  fi
  [[ "${body}" =~ [^[:space:]] ]] || agent_mail::_die "${AGENT_MAIL_EX_USAGE}" "the message body is empty"
  agent_mail::_require_name --agent "${agent}"
  to_json="$(agent_mail::_names_json "${to}")"
  key="$(agent_mail::_project_key "${project}")"
  phash="$(agent_mail::_project_hash "${key}")"
  op_digest="$(printf '%s' "${op_id}" | agent_mail::_sha256)"
  message_op_id="${phash}:${agent}:${op_digest}"
  outbox="$(agent_mail::_state_path "${phash}" "${agent}" general)/outbox"
  record_path="${outbox}/$(printf '%s' "${message_op_id}" | agent_mail::_sha256).json"
  if [[ -f "${record_path}" ]]; then
    if [[ "$(jq -r '.status' "${record_path}")" == delivered ]]; then
      jq -c '{id, message_id, to, thread_id, subject, delivered: true, replayed: true}' "${record_path}"
      return 0
    fi
    agent_mail::_err "resending the recorded request for op ${op_id} unchanged"
    agent_mail::_send_record "${record_path}"
    return 0
  fi
  agent_mail::_mkdir_private "${outbox}"
  jq -nc --arg id "${message_op_id}" --arg project "${key}" --arg sender "${agent}" --argjson to "${to_json}" \
    --arg subject "${subject}" --arg thread "${thread}" --arg importance "${importance}" \
    --argjson ack "$([[ "${ack}" == 1 ]] && printf true || printf false)" --arg ts "$(agent_mail::_now)" \
    --arg body "${body}"$'\n\n'"<!-- ntm-mail-op-id: ${message_op_id} -->" \
    '{id: $id, project_key: $project, sender_name: $sender, to: $to, subject: $subject,
      thread_id: (if $thread == "" then null else $thread end), importance: $importance, ack_required: $ack,
      seq: null, ts: $ts, body_md: $body, status: "pending"}' \
    | agent_mail::_write_atomic "${record_path}" || agent_mail::_die 1 "could not record the message in the outbox"
  agent_mail::_send_record "${record_path}"
}

# agent_mail::_dedupe_filter — jq definitions: dedupe_key is a message's event_id,
# its message_op_id trailer, or "message:<id>".
agent_mail::_dedupe_filter() {
  cat <<'EOF'
def body_text: (.body_md // .body // (.message? | objects | (.body_md // .body)) // "") | tostring;
def dedupe_key:
  (body_text) as $b
  | ([try ($b | fromjson | select(type == "object" and .schema == "ntm-swarm-event/v1") | .event_id) catch empty]
     | .[0]) as $event
  | ([$b | capture("<!-- ntm-mail-op-id: (?<op>[^ ]+) -->")? | .op] | .[0]) as $op
  | ($event // $op // ("message:" + ((.id // .message_id // "?") | tostring)));
EOF
}

agent_mail::cmd_inbox() {
  agent_mail::_parse_opts ' --unread --urgent --bodies ' "$@"
  agent_mail::_known_opts ' project agent unread urgent bodies limit since '
  ((${#_AM_ARGS[@]} == 0)) || agent_mail::_die "${AGENT_MAIL_EX_USAGE}" "inbox takes options only"
  local project agent limit since key
  local -a argv=()
  project="$(agent_mail::_opt project)"
  agent="$(agent_mail::_opt agent)"
  limit="$(agent_mail::_opt limit)"
  since="$(agent_mail::_opt since)"
  [[ -n "${agent}" ]] || agent_mail::_die "${AGENT_MAIL_EX_USAGE}" "inbox requires --agent"
  agent_mail::_require_name --agent "${agent}"
  [[ -z "${limit}" || "${limit}" =~ ^[1-9][0-9]*$ ]] || agent_mail::_die "${AGENT_MAIL_EX_USAGE}" "--limit must be >= 1"
  key="$(agent_mail::_project_key "${project}")"
  # am robot inbox never marks messages read (am 0.3.29; read state changes only
  # through `am mail read` or an acknowledgement).
  argv=(robot inbox --project "${key}" --agent "${agent}" --json)
  if [[ "$(agent_mail::_opt unread 0)" == 1 ]]; then argv+=(--unread); else argv+=(--all); fi
  [[ "$(agent_mail::_opt urgent 0)" == 1 ]] && argv+=(--urgent)
  [[ "$(agent_mail::_opt bodies 0)" == 1 ]] && argv+=(--include-bodies)
  [[ -n "${limit}" ]] && argv+=(--limit "${limit}")
  agent_mail::_am_or_die inbox "${argv[@]}"
  agent_mail::_am_json | jq -c --arg since "${since}" "$(agent_mail::_dedupe_filter)"'
    (if type == "array" then . else (.messages // .items // .inbox // []) end)
    | map(select($since == "" or ((.created_ts // "") > $since)))
    | reduce .[] as $m ({seen: [], out: []};
        ($m | dedupe_key) as $k
        | if (.seen | index([$k])) then . else .seen += [$k] | .out += [$m + {dedupe_key: $k}] end)
    | .out' || agent_mail::_die "${AGENT_MAIL_EX_UNAVAILABLE}" "am inbox returned output that is not JSON"
}

agent_mail::cmd_ack() {
  agent_mail::_parse_opts ' ' "$@"
  agent_mail::_known_opts ' project agent '
  local project agent key phash message_id acked
  project="$(agent_mail::_opt project)"
  agent="$(agent_mail::_opt agent)"
  ((${#_AM_ARGS[@]} == 1)) || agent_mail::_die "${AGENT_MAIL_EX_USAGE}" "ack takes one MSG_ID"
  message_id="${_AM_ARGS[0]}"
  [[ "${message_id}" =~ ^[0-9]+$ ]] || agent_mail::_die "${AGENT_MAIL_EX_USAGE}" "MSG_ID must be a message number"
  agent_mail::_require_name --agent "${agent}"
  key="$(agent_mail::_project_key "${project}")"
  phash="$(agent_mail::_project_hash "${key}")"
  agent_mail::_am_or_die ack mail ack --project "${key}" --agent "${agent}" "${message_id}"
  # The watcher reads this list to clear an ack_required packet (ACK-TIMEOUT).
  acked="$(agent_mail::_state_path "${phash}" "${agent}" acked)"
  agent_mail::_mkdir_private "${acked%/*}"
  (umask 077 && printf '%s\n' "${message_id}" >>"${acked}") || agent_mail::_die 1 "could not record the acknowledgement"
  jq -nc --arg id "${message_id}" '{message_id: $id, acknowledged: true}'
}

agent_mail::cmd_register() {
  agent_mail::_parse_opts ' ' "$@"
  agent_mail::_known_opts ' project program model name task '
  ((${#_AM_ARGS[@]} == 0)) || agent_mail::_die "${AGENT_MAIL_EX_USAGE}" "register takes options only"
  local project program model name task key reply
  local -a argv=()
  project="$(agent_mail::_opt project)"
  program="$(agent_mail::_opt program)"
  model="$(agent_mail::_opt model)"
  name="$(agent_mail::_opt name)"
  task="$(agent_mail::_opt task)"
  [[ -n "${program}" && -n "${model}" ]] || agent_mail::_die "${AGENT_MAIL_EX_USAGE}" "register requires --program and --model"
  # The server accepts only adjective+noun names; without --name it assigns one.
  if [[ -n "${name}" && ! "${name}" =~ ${AGENT_MAIL_ADJ_NOUN_RE} ]]; then
    agent_mail::_die "${AGENT_MAIL_EX_USAGE}" "--name must be an adjective+noun name such as BlueLake; omit it to get one"
  fi
  key="$(agent_mail::_project_key "${project}")"
  argv=(agents register --project "${key}" --program "${program}" --model "${model}")
  [[ -n "${task}" ]] && argv+=(--task "${task}")
  [[ -n "${name}" ]] && argv+=(--name "${name}")
  argv+=(--json)
  agent_mail::_am_or_die register "${argv[@]}"
  reply="$(agent_mail::_am_json)" || agent_mail::_die "${AGENT_MAIL_EX_UNAVAILABLE}" "am register returned no JSON"
  name="$(printf '%s\n' "${reply}" | jq -r '.name // (.agent? | objects | .name) // ""')"
  [[ "${name}" =~ ${AGENT_MAIL_NAME_RE} ]] || agent_mail::_die "${AGENT_MAIL_EX_UNAVAILABLE}" "am register returned no agent name"
  jq -nc --arg name "${name}" --arg project "${key}" '{name: $name, project: $project}'
}

# link: give AGENT an approved contact link to each --to name (both ways) before
# its first send. Without one, the server holds the first send_message for an
# auto-handshake and the sender's MCP call can time out with nothing delivered.
# Links expire, so a swarm renews them each round (--ttl, default 7 days).
#
# am macros contact-handshake --auto-accept inserts a "Contact request from
# <AGENT>" message (ack_required=true) in each recipient's inbox and does not
# acknowledge it; _ack_contact_requests clears those pending requests as the
# recipient so they do not pile up in the lead's inbox.
agent_mail::_ack_contact_requests() {
  local key="$1" from="$2" to="$3" ids msg_id
  agent_mail::_am_or_die link list-acks --project "${key}" --agent "${to}" --limit 200
  ids="$(awk -v from="${from}" '
    NR > 1 && $1 ~ /^[0-9]+$/ && $2 == from && $3 == "Contact" && $4 == "request" && $5 == "from" && $6 == from && $(NF-1) == "pending" {
      print $1
    }' "${_AGENT_MAIL_TMP}/am.out")"
  while IFS= read -r msg_id; do
    [[ -n "${msg_id}" ]] || continue
    agent_mail::_am_or_die link mail ack --project "${key}" --agent "${to}" "${msg_id}"
  done <<<"${ids}"
}

agent_mail::cmd_link() {
  agent_mail::_parse_opts ' ' "$@"
  agent_mail::_known_opts ' project agent to ttl '
  ((${#_AM_ARGS[@]} == 0)) || agent_mail::_die "${AGENT_MAIL_EX_USAGE}" "link takes options only"
  local project agent ttl key names name linked='[]'
  project="$(agent_mail::_opt project)"
  agent="$(agent_mail::_opt agent)"
  ttl="$(agent_mail::_opt ttl)"
  ttl="${ttl:-604800}"
  [[ "${ttl}" =~ ^[1-9][0-9]{0,8}$ ]] || agent_mail::_die "${AGENT_MAIL_EX_USAGE}" "--ttl must be whole seconds >= 1"
  agent_mail::_require_name --agent "${agent}"
  names="$(agent_mail::_names_json "$(agent_mail::_opt to)")" || exit
  key="$(agent_mail::_project_key "${project}")"
  while IFS= read -r name; do
    [[ -n "${name}" && "${name}" != "${agent}" ]] || continue
    # The macro requests the link and approves it in one call; acknowledge the
    # contact request message it leaves in the recipient's inbox.
    agent_mail::_am_or_die link macros contact-handshake --project "${key}" --from "${agent}" \
      --to "${name}" --auto-accept --ttl "${ttl}" --json
    agent_mail::_ack_contact_requests "${key}" "${agent}" "${name}"
    linked="$(printf '%s\n' "${linked}" | jq -c --arg n "${name}" '. + [$n]')"
  done <<<"$(printf '%s\n' "${names}" | jq -r '.[]')"
  jq -nc --arg agent "${agent}" --argjson to "${linked}" --argjson ttl "${ttl}" \
    '{agent: $agent, linked: $to, ttl_seconds: $ttl}'
}

# agent_mail::_version_ok VERSION — true when VERSION >= AGENT_MAIL_MIN_AM_VERSION.
agent_mail::_version_ok() {
  local have="$1" want="${AGENT_MAIL_MIN_AM_VERSION}" i a b
  local -a hv=() wv=()
  IFS=. read -r -a hv <<<"${have}"
  IFS=. read -r -a wv <<<"${want}"
  for i in 0 1 2; do
    a="${hv[i]:-0}"
    b="${wv[i]:-0}"
    [[ "${a}" =~ ^[0-9]+$ ]] || return 1
    ((10#${a} > 10#${b})) && return 0
    ((10#${a} < 10#${b})) && return 1
  done
  return 0
}

# agent_mail::_health_url — the loopback /healthz URL (never the MCP health_check tool).
agent_mail::_health_url() {
  local url="${AGENT_MAIL_HEALTH_URL:-}" base authority
  if [[ -z "${url}" ]]; then
    base="${AGENT_MAIL_URL:-${NTM_SWARM_AM_URL:-http://127.0.0.1:8765/mcp/}}"
    authority="${base#*://}"
    authority="${authority%%/*}"
    url="http://${authority}/healthz"
  fi
  if [[ ! "${url}" =~ ^http://(127\.0\.0\.1|localhost|\[::1\])(:[0-9]{1,5})?/healthz$ ]]; then
    agent_mail::_die "${AGENT_MAIL_EX_USAGE}" "the Agent Mail health URL must be a loopback http://HOST:PORT/healthz"
  fi
  printf '%s\n' "${url}"
}

# agent_mail::_claude_allowed PROJECT_KEY — the allow rules of the Claude settings files, one per line.
agent_mail::_claude_allowed() {
  local file
  for file in "${HOME}/.claude/settings.json" "$1/.claude/settings.json" "$1/.claude/settings.local.json"; do
    [[ -f "${file}" ]] || continue
    jq -r '.permissions.allow[]? | strings' "${file}" 2>/dev/null || :
  done
}

# agent_mail::_codex_approved PROJECT_KEY TOOL — true when a Codex config approves the tool.
agent_mail::_codex_approved() {
  local file
  for file in "${HOME}/.codex/config.toml" "$1/.codex/config.toml"; do
    [[ -f "${file}" ]] || continue
    if awk -v section="[mcp_servers.agent-mail.tools.$2]" '
      /^[[:space:]]*\[/ { inside = ($0 ~ /^[[:space:]]*\[/ && index($0, section) > 0) ; next }
      inside && /^[[:space:]]*approval_mode[[:space:]]*=[[:space:]]*"approve"/ { found = 1 }
      END { exit(found ? 0 : 1) }' "${file}"; then
      return 0
    fi
  done
  return 1
}

# agent_mail::_contacts_report KEY LEAD LANES_CSV — print {lane: {status,
# expires_ts}} for each lane's contact link with LEAD. status is ok, expiring
# (within an hour), or missing. A failed list call marks every lane unknown.
agent_mail::_contacts_report() {
  local key="$1" lead="$2" lanes_csv="$3" lanes list soon
  lanes="$(agent_mail::_names_json "${lanes_csv}")" || return 1
  soon="$(date -u -v+1H +%Y-%m-%dT%H:%M:%S 2>/dev/null || date -u -d '+1 hour' +%Y-%m-%dT%H:%M:%S)"
  if agent_mail::_am contacts list --project "${key}" --agent "${lead}" --json \
    && list="$(agent_mail::_am_json)"; then
    jq -nc --argjson lanes "${lanes}" --argjson list "${list}" --arg soon "${soon}" '
      [$lanes[] as $lane
       | ([$list[]? | select(.status == "approved" and (.from == $lane or .to == $lane))]
          | max_by(.expires_ts // "")) as $link
       | {key: $lane, value:
           (if $link == null then {status: "missing", expires_ts: null}
            elif ($link.expires_ts // "9999") < $soon then {status: "expiring", expires_ts: $link.expires_ts}
            else {status: "ok", expires_ts: $link.expires_ts} end)}]
      | from_entries'
  else
    jq -nc --argjson lanes "${lanes}" '[$lanes[] | {key: ., value: {status: "unknown", expires_ts: null}}] | from_entries'
  fi
}

# agent_mail::_store_report — size and message-file count of the Agent Mail
# store (STORAGE_ROOT in its config.env; the path only, never other values),
# and the /healthz round trip in milliseconds. Large stores slow every send.
agent_mail::_store_report() {
  local url="$1" path root="" line files=null kb=null ms=null
  path="${NTM_SWARM_AM_CONFIG:-${XDG_CONFIG_HOME:-${HOME}/.config}/mcp-agent-mail/config.env}"
  if [[ -f "${path}" ]]; then
    while IFS= read -r line || [[ -n "${line}" ]]; do
      [[ "${line}" =~ ^[[:space:]]*(export[[:space:]]+)?STORAGE_ROOT[[:space:]]*=[[:space:]]*[\"\']?([^\"\']*)[\"\']?[[:space:]]*$ ]] || continue
      root="${BASH_REMATCH[2]}"
    done <"${path}"
  fi
  root="${root/#\~/${HOME}}"
  if [[ -n "${root}" && -d "${root}" ]]; then
    files="$(find "${root}" -type f -name '*.md' -path '*/messages/*' 2>/dev/null | wc -l | tr -d ' ')"
    kb="$(du -sk "${root}" 2>/dev/null | awk '{print $1}')"
    [[ "${files}" =~ ^[0-9]+$ ]] || files=null
    [[ "${kb}" =~ ^[0-9]+$ ]] || kb=null
  fi
  if command -v curl >/dev/null 2>&1; then
    ms="$(curl -fsS --max-time 5 -o /dev/null -w '%{time_total}' "${url}" 2>/dev/null \
      | awk '{printf "%d", $1 * 1000}')" || ms=null
    [[ "${ms}" =~ ^[0-9]+$ ]] || ms=null
  fi
  # Open-files exhaustion: the server's log (the MCP controller writes it) shows
  # "Too many open files (os error 24)" when its soft limit is too low.
  local log="${AGENT_MAIL_LOG:-${XDG_STATE_HOME:-${HOME}/.local/state}/mcp/agent-mail.log}"
  local emfile=null emfile_last="" pid="" fds=null nofile=null
  if [[ -r "${log}" ]]; then
    emfile="$(tail -n "${AGENT_MAIL_LOG_SCAN_LINES:-5000}" -- "${log}" 2>/dev/null \
      | grep -Ec 'Too many open files|os error 24' || :)"
    [[ "${emfile}" =~ ^[0-9]+$ ]] || emfile=0
    if ((emfile > 0)); then
      emfile_last="$(tail -n "${AGENT_MAIL_LOG_SCAN_LINES:-5000}" -- "${log}" 2>/dev/null \
        | grep -E 'Too many open files|os error 24' | tail -n 1 | cut -c1-27)"
    fi
  fi
  pid="$(pgrep -f 'am serve-http' 2>/dev/null | head -n 1)" || pid=""
  if [[ "${pid}" =~ ^[0-9]+$ ]]; then
    if command -v lsof >/dev/null 2>&1; then
      fds="$(lsof -nP -p "${pid}" 2>/dev/null | awk 'NR > 1' | wc -l | tr -d ' ')"
      [[ "${fds}" =~ ^[0-9]+$ ]] || fds=null
    fi
    # Linux shows a running process's limit; macOS does not without root.
    if [[ -r "/proc/${pid}/limits" ]]; then
      nofile="$(awk '/^Max open files/ {print $4}' "/proc/${pid}/limits")"
      [[ "${nofile}" =~ ^[0-9]+$ ]] || nofile=null
    fi
    # Errors logged before this server started were fixed by its restart.
    local started started_epoch last_epoch
    started="$(ps -o lstart= -p "${pid}" 2>/dev/null | sed 's/^ *//')"
    started_epoch="$(date -j -f '%a %b %d %T %Y' "${started}" +%s 2>/dev/null \
      || date -d "${started}" +%s 2>/dev/null)" || started_epoch=""
    if [[ -n "${emfile_last}" && "${started_epoch}" =~ ^[0-9]+$ ]]; then
      last_epoch="$(jq -rn --arg t "${emfile_last}" '$t | sub("\\.[0-9]+Z?$"; "Z") | fromdateiso8601' 2>/dev/null)" \
        || last_epoch=""
      if [[ "${last_epoch}" =~ ^[0-9]+$ ]] && ((last_epoch < started_epoch)); then
        emfile=0
      fi
    fi
  fi
  jq -nc --argjson files "${files}" --argjson kb "${kb}" --argjson ms "${ms}" \
    --argjson emfile "${emfile}" --arg emfile_last "${emfile_last}" --argjson fds "${fds}" --argjson nofile "${nofile}" \
    --argjson max_files "${AGENT_MAIL_STORE_WARN_FILES:-20000}" --argjson max_mb "${AGENT_MAIL_STORE_WARN_MB:-1024}" '
    {message_files: $files, size_mb: (if $kb == null then null else ($kb / 1024 | floor) end), healthz_ms: $ms,
     open_files: {server_fds: $fds, soft_limit: $nofile, log_errors: $emfile,
                  last_error_at: (if $emfile_last == "" then null else $emfile_last end)},
     warnings: ([
       (if $emfile != null and $emfile > 0 then "the server hit its open-files limit \($emfile) times in the recent log (last \($emfile_last)); restart it so the launcher raises the limit: scripts/mcp.sh -m agent-mail restart (approval)" else empty end),
       (if $nofile != null and $nofile < 1024 then "the server soft open-files limit is \($nofile); restart it with scripts/mcp.sh -m agent-mail restart (approval)" else empty end),
       (if $files != null and $files > $max_files then "store holds more than \($max_files) message files; archive it while the swarm is idle (am archive)" else empty end),
       (if $kb != null and ($kb / 1024) > $max_mb then "store is larger than \($max_mb) MB; archive it while the swarm is idle" else empty end),
       (if $ms != null and $ms > 1000 then "/healthz took \($ms) ms; the server is overloaded or swapping" else empty end)])}'
}

# agent_mail::_agy_mcp_status — ok when the Agy MCP config names the agent-mail
# server, missing when it does not, unverified when the file is absent.
agent_mail::_agy_mcp_status() {
  local file="${HOME}/.gemini/config/mcp_config.json"
  [[ -f "${file}" ]] || {
    printf 'unverified\n'
    return 0
  }
  if jq -e '(.mcpServers // {}) | has("agent-mail") or has("mcp-agent-mail")' "${file}" >/dev/null 2>&1; then
    printf 'ok\n'
  else
    printf 'missing\n'
  fi
}

# agent_mail::_copilot_mcp_status — ok when the Copilot MCP config names the
# agent-mail server, missing when it does not, unverified when the file is absent.
agent_mail::_copilot_mcp_status() {
  local file="${COPILOT_HOME:-${HOME}/.copilot}/mcp-config.json"
  [[ -f "${file}" ]] || {
    printf 'unverified\n'
    return 0
  }
  if jq -e '(.mcpServers // {}) | has("agent-mail") or has("mcp-agent-mail")' "${file}" >/dev/null 2>&1; then
    printf 'ok\n'
  else
    printf 'missing\n'
  fi
}

agent_mail::cmd_doctor() {
  local check_rules=0
  local -a clis=() rest=()
  # --check-allow-rules takes the CLI names that follow it.
  while (($# > 0)); do
    if [[ "$1" == --check-allow-rules ]]; then
      check_rules=1
      shift
      while (($# > 0)) && [[ "$1" != --* ]]; do
        clis+=("$1")
        shift
      done
      continue
    fi
    rest+=("$1")
    shift
  done
  agent_mail::_parse_opts ' --perf ' ${rest[@]+"${rest[@]}"}
  agent_mail::_known_opts ' project agent lead lanes perf '
  ((${#_AM_ARGS[@]} == 0)) || agent_mail::_die "${AGENT_MAIL_EX_USAGE}" "doctor takes options only"
  local lead lanes contacts=null store=null agy_mcp=null copilot_mcp=null bad
  lead="$(agent_mail::_opt lead)"
  lanes="$(agent_mail::_opt lanes)"
  if [[ -n "${lead}${lanes}" ]]; then
    [[ -n "${lead}" && -n "${lanes}" ]] || agent_mail::_die "${AGENT_MAIL_EX_USAGE}" "--lead and --lanes go together"
    agent_mail::_require_name --lead "${lead}"
  fi
  local project agent key version healthz=down registered=null failures=0 rules='{}' tool missing cli allowed url
  project="$(agent_mail::_opt project)"
  agent="$(agent_mail::_opt agent)"
  key="$(agent_mail::_project_key "${project}")"
  url="$(agent_mail::_health_url)"
  version=""
  if command -v am >/dev/null 2>&1 && agent_mail::_am --version; then
    version="$(sed -n 's/^am \([0-9][0-9.]*\).*/\1/p' "${_AGENT_MAIL_TMP}/am.out" | head -n 1)"
  fi
  if [[ -z "${version}" ]] || ! agent_mail::_version_ok "${version}"; then
    agent_mail::_err "am >= ${AGENT_MAIL_MIN_AM_VERSION} is required (found: ${version:-none})"
    failures=$((failures + 1))
  fi
  if command -v curl >/dev/null 2>&1 \
    && curl -fsS --max-time 5 -o /dev/null "${url}" 2>/dev/null; then
    healthz=alive
  else
    agent_mail::_err "the Agent Mail /healthz endpoint did not answer"
    failures=$((failures + 1))
  fi
  if [[ -n "${agent}" ]]; then
    agent_mail::_require_name --agent "${agent}"
    if [[ -n "${version}" ]] && agent_mail::_am agents show --project "${key}" "${agent}" --json; then
      registered=true
    else
      registered=false
      agent_mail::_err "agent ${agent} is not registered in project ${key}"
      failures=$((failures + 1))
    fi
  fi
  if ((check_rules)); then
    for cli in ${clis[@]+"${clis[@]}"}; do
      missing='[]'
      case "${cli}" in
        claude)
          allowed="$(agent_mail::_claude_allowed "${key}")"
          for tool in ${AGENT_MAIL_TOOLS}; do
            if ! printf '%s\n' "${allowed}" | grep -qxE "mcp__agent-mail__${tool}|mcp__agent-mail__\\*|mcp__agent-mail"; then
              missing="$(printf '%s\n' "${missing}" | jq -c --arg t "${tool}" '. + [$t]')"
            fi
          done
          ;;
        codex)
          for tool in ${AGENT_MAIL_TOOLS}; do
            agent_mail::_codex_approved "${key}" "${tool}" \
              || missing="$(printf '%s\n' "${missing}" | jq -c --arg t "${tool}" '. + [$t]')"
          done
          ;;
        agy)
          agy_mcp="$(agent_mail::_agy_mcp_status)"
          if [[ "${agy_mcp}" == missing ]]; then
            failures=$((failures + 1))
            agent_mail::_err "the Agy MCP config (~/.gemini/config/mcp_config.json) has no agent-mail server; sync it (scripts/sync-mcp.sh)"
          fi
          agy_mcp="\"${agy_mcp}\""
          rules="$(printf '%s\n' "${rules}" | jq -c '.agy = {status: "unverified", missing: null}')"
          continue
          ;;
        copilot)
          copilot_mcp="$(agent_mail::_copilot_mcp_status)"
          if [[ "${copilot_mcp}" == missing ]]; then
            failures=$((failures + 1))
            agent_mail::_err "the Copilot MCP config (${COPILOT_HOME:-${HOME}/.copilot}/mcp-config.json) has no agent-mail server; sync it (scripts/sync-mcp.sh)"
          fi
          copilot_mcp="\"${copilot_mcp}\""
          rules="$(printf '%s\n' "${rules}" | jq -c '.copilot = {status: "unverified", missing: null}')"
          continue
          ;;
        grok | kimi)
          rules="$(printf '%s\n' "${rules}" | jq -c --arg c "${cli}" '.[$c] = {status: "unverified", missing: null}')"
          continue
          ;;
        *) agent_mail::_die "${AGENT_MAIL_EX_USAGE}" "unknown CLI for --check-allow-rules: ${cli}" ;;
      esac
      if [[ "${missing}" != '[]' ]]; then
        failures=$((failures + 1))
        agent_mail::_err "${cli} has no allow rule for: $(printf '%s\n' "${missing}" | jq -r 'join(", ")')"
      fi
      rules="$(printf '%s\n' "${rules}" | jq -c --arg c "${cli}" --argjson m "${missing}" \
        '.[$c] = {status: (if ($m | length) == 0 then "ok" else "missing" end), missing: $m}')"
    done
  fi
  if [[ -n "${lead}" ]]; then
    contacts="$(agent_mail::_contacts_report "${key}" "${lead}" "${lanes}")" || contacts=null
    bad="$(printf '%s\n' "${contacts}" | jq -r 'to_entries[]? | select(.value.status != "ok") | "\(.key)=\(.value.status)"' 2>/dev/null | tr '\n' ' ')"
    if [[ -n "${bad// /}" ]]; then
      failures=$((failures + 1))
      agent_mail::_err "contact links to ${lead} are not ok: ${bad% }; their first send can stall. Fix: ntm-swarm.sh register-agents --lead ${lead}"
    fi
  fi
  if [[ "$(agent_mail::_opt perf)" == 1 ]]; then
    store="$(agent_mail::_store_report "${url}")" || store=null
    printf '%s\n' "${store}" | jq -r '.warnings[]?' 2>/dev/null | while IFS= read -r bad; do
      printf 'agent_mail: warning: %s\n' "${bad}" >&2
    done
  fi
  jq -nc --arg version "${version}" --arg healthz "${healthz}" --argjson registered "${registered}" \
    --argjson rules "${rules}" --arg project "${key}" --argjson contacts "${contacts}" \
    --argjson store "${store}" --argjson agy_mcp "${agy_mcp}" --argjson copilot_mcp "${copilot_mcp}" \
    '{project: $project, am_version: (if $version == "" then null else $version end), healthz: $healthz,
      agent_registered: $registered, allow_rules: $rules, contacts: $contacts, store: $store,
      agy_mcp: $agy_mcp, copilot_mcp: $copilot_mcp}'
  ((failures == 0)) || exit "${AGENT_MAIL_EX_UNAVAILABLE}"
}

agent_mail::cmd_tail_cursor() {
  agent_mail::_parse_opts ' ' "$@"
  agent_mail::_known_opts ' project agent '
  ((${#_AM_ARGS[@]} == 0)) || agent_mail::_die "${AGENT_MAIL_EX_USAGE}" "tail-cursor takes options only"
  local key agent reply tail_cursor=""
  key="$(agent_mail::_project_key "$(agent_mail::_opt project)")"
  agent="$(agent_mail::_opt agent)"
  [[ -n "${agent}" ]] || agent_mail::_die "${AGENT_MAIL_EX_USAGE}" "tail-cursor requires --agent"
  agent_mail::_require_name --agent "${agent}"
  command -v am >/dev/null 2>&1 \
    || agent_mail::_die "${AGENT_MAIL_EX_UNAVAILABLE}" "the am CLI is not on PATH (am >= ${AGENT_MAIL_MIN_AM_VERSION})"
  agent_mail::_load_bearer_token
  agent_mail::_am_or_die inbox-events inbox-events --project "${key}" --agent "${agent}" --after 0 --limit 1 --json
  reply="$(agent_mail::_am_json)" || agent_mail::_die "${AGENT_MAIL_EX_UNAVAILABLE}" "am inbox-events did not return JSON"
  if printf '%s\n' "${reply}" | jq -e '.error? // empty' >/dev/null 2>&1; then
    agent_mail::_die "${AGENT_MAIL_EX_UNAVAILABLE}" "am inbox-events returned an error"
  fi
  tail_cursor="$(printf '%s\n' "${reply}" | jq -er '(.tail_cursor // .next_cursor // 0) | select(type == "number" and . >= 0 and . == floor)' 2>/dev/null)" \
    || agent_mail::_die "${AGENT_MAIL_EX_UNAVAILABLE}" "am inbox-events did not return a valid tail_cursor"
  printf '%s\n' "${tail_cursor}"
}

# ---------------------------------------------------------------------------
# watch: the shell Monitor / am fallback round watcher
# ---------------------------------------------------------------------------

# Lane table (parallel arrays; Bash 3.2 has no associative arrays).
_W_SLUG=()
_W_LANE=()
_W_PANE=()
_W_NONCE=()
_W_TS=()
_W_ROW_SESSION=()
_W_DONE=()
_W_LAST_SENTINEL_DIGEST=()
_W_PANES=0
_W_END=0
_W_ROUND=""
_W_SCHEMA=""
_W_SESSION=""
_W_SWARM=""
_W_STRICT_REVIEW=0
_W_LANES_FILE=""
_W_LANES_META=""

# agent_mail::_path_has_symlink_component PATH — true when PATH or any ancestor
# (excluding macOS root OS symlinks /tmp, /var, /etc -> private/*) is a symlink.
agent_mail::_path_has_symlink_component() {
  local raw_path="$1" clean="" cur="" comp="" tgt=""
  local -a parts=()
  clean="${raw_path}"
  while [[ "${clean}" == */ && "${clean}" != "/" ]]; do
    clean="${clean%/}"
  done
  [[ -n "${clean}" ]] || return 1
  [[ -L "${clean}" ]] && return 0
  if [[ "${clean}" == /* ]]; then
    local rel_rest="${clean#/}" idx=0
    IFS='/' read -r -a parts <<<"${rel_rest}"
    cur=""
    for ((idx = 0; idx < ${#parts[@]}; idx++)); do
      comp="${parts[idx]}"
      [[ -n "${comp}" ]] || continue
      cur="${cur}/${comp}"
      if [[ -L "${cur}" ]]; then
        if ((idx == 0)) && [[ "${cur}" == "/tmp" || "${cur}" == "/var" || "${cur}" == "/etc" ]]; then
          tgt="$(readlink -- "${cur}" 2>/dev/null || true)"
          if [[ "${tgt}" == "private/${comp}" || "${tgt}" == "/private/${comp}" ]]; then
            continue
          fi
        fi
        return 0
      fi
    done
  else
    local idx=0
    IFS='/' read -r -a parts <<<"${clean}"
    cur=""
    for ((idx = 0; idx < ${#parts[@]}; idx++)); do
      comp="${parts[idx]}"
      [[ -n "${comp}" ]] || continue
      if [[ -z "${cur}" ]]; then
        cur="${comp}"
      else
        cur="${cur}/${comp}"
      fi
      [[ -L "${cur}" ]] && return 0
    done
  fi
  return 1
}

# agent_mail::_canonical_lane TOKEN — "slug canonical" for a lanes.txt name field.
agent_mail::_canonical_lane() {
  local token="$1" slug canonical
  if [[ "${token}" == *:* ]]; then
    slug="${token%%:*}"
    canonical="${token#*:}"
  else
    case "${token}" in
      opus) canonical=claude-opus ;;
      fable) canonical=claude-fable ;;
      sol) canonical=codex-sol ;;
      terra) canonical=codex-terra ;;
      astra) canonical=codex-astra ;;
      neon) canonical=agy-neon ;;
      carbon) canonical=agy-carbon ;;
      argon) canonical=agy-argon ;;
      hydrogen) canonical=agy-hydrogen ;;
      *) canonical="${token}" ;;
    esac
    slug="${token}"
  fi
  printf '%s %s\n' "${slug}" "${canonical}"
}

# agent_mail::_read_lanes FILE [META_FILE] — fill the lane table and the header values.
agent_mail::_read_lanes() {
  local file="$1" meta_file="${2:-}" line name pane nonce ts session mail extra pair word report sidecar mail_opt done_pane positional
  local -a words=()
  _W_SLUG=()
  _W_LANE=()
  _W_PANE=()
  _W_NONCE=()
  _W_TS=()
  _W_ROW_SESSION=()
  _W_REPORT=()
  _W_SIDECAR=()
  _W_MAIL=()
  _W_MAIL_NAME=()
  _W_DONE_PANE=()
  _W_END=0
  while IFS= read -r line || [[ -n "${line}" ]]; do
    line="${line%$'\r'}"
    case "${line}" in
      '#'*)
        read -r -a words <<<"${line#\#}"
        for word in ${words[@]+"${words[@]}"}; do
          case "${word}" in
            round=*) _W_ROUND="${_W_ROUND:-${word#round=}}" ;;
            schema=*) _W_SCHEMA="${_W_SCHEMA:-${word#schema=}}" ;;
            session=*) _W_SESSION="${_W_SESSION:-${word#session=}}" ;;
            swarm=*) _W_SWARM="${_W_SWARM:-${word#swarm=}}" ;;
          esac
        done
        continue
        ;;
      END)
        _W_END=1
        continue
        ;;
    esac
    [[ "${line}" =~ [^[:space:]] ]] || continue
    name="" pane="" nonce="" ts="" session="" mail="" extra="" report="" sidecar="" mail_opt=1 done_pane=0 positional=""
    # Options (KEY=VALUE) follow the positional fields; no positional field holds '='.
    read -r -a words <<<"${line}"
    for word in ${words[@]+"${words[@]}"}; do
      case "${word}" in
        report=?*) report="${word#report=}" ;;
        sidecar=?*) sidecar="${word#sidecar=}" ;;
        mail=none) mail_opt=0 ;;
        done=pane) done_pane=1 ;;
        *=*) agent_mail::_die "${AGENT_MAIL_EX_USAGE}" "lanes.txt option is not report=PATH, sidecar=PATH, mail=none, or done=pane: ${word}" ;;
        *)
          [[ -z "${report}" && -z "${sidecar}" && "${mail_opt}" == 1 && "${done_pane}" == 0 ]] \
            || agent_mail::_die "${AGENT_MAIL_EX_USAGE}" "lanes.txt options must follow the positional fields: ${line}"
          positional+="${positional:+ }${word}"
          ;;
      esac
    done
    read -r name pane nonce ts session mail extra <<<"${positional}"
    if [[ -n "${extra}" || -z "${nonce}" || ! "${nonce}" =~ ^[0-9a-f]{32}$ ]]; then
      agent_mail::_die "${AGENT_MAIL_EX_USAGE}" \
        "lanes.txt row is not '<name> <pane> <nonce> [<dispatch_ts> [<session> [<mail_name>]]] [report=PATH] [sidecar=PATH] [mail=none] [done=pane]': ${line}"
    fi
    if ((_W_STRICT_REVIEW == 1)); then
      if ((mail_opt == 0)); then
        agent_mail::_die "${AGENT_MAIL_EX_INVALID}" "--strict-review forbids mail=none in lanes table: ${line}"
      fi
      if ((done_pane == 1)); then
        agent_mail::_die "${AGENT_MAIL_EX_INVALID}" "--strict-review forbids done=pane in lanes table: ${line}"
      fi
      if [[ -z "${report}" ]]; then
        agent_mail::_die "${AGENT_MAIL_EX_INVALID}" "--strict-review requires report=PATH in every lane row: ${line}"
      fi
      if [[ "${report}" == /* || "${report}" == */ ]]; then
        agent_mail::_die "${AGENT_MAIL_EX_INVALID}" "--strict-review requires relative file report= inside ROUND_DIR: ${report}"
      fi
      case "/${report}/" in
        */../* | */./* | *//*)
          agent_mail::_die "${AGENT_MAIL_EX_INVALID}" "--strict-review forbids '..', '.', or '//' in report=: ${report}"
          ;;
      esac
      case "${report}" in
        *.md | *.txt) ;;
        *)
          agent_mail::_die "${AGENT_MAIL_EX_INVALID}" "--strict-review requires sentinel .md or .txt report=: ${report}"
          ;;
      esac
    fi
    if [[ -n "${report}" ]]; then
      case "/${report}/" in
        */../*) agent_mail::_die "${AGENT_MAIL_EX_USAGE}" "lanes.txt report= must not contain '..': ${report}" ;;
      esac
      [[ "${report}" == /* ]] || report="${_W_DIR}/${report}"
    fi
    if [[ -n "${sidecar}" ]]; then
      if [[ "${sidecar}" == /* ]]; then
        agent_mail::_die "${AGENT_MAIL_EX_USAGE}" "lanes.txt sidecar= must be a relative path inside ROUND_DIR: ${sidecar}"
      fi
      case "/${sidecar}/" in
        */../* | */./* | *//*)
          agent_mail::_die "${AGENT_MAIL_EX_USAGE}" "lanes.txt sidecar= must not contain '..', '.', or '//': ${sidecar}"
          ;;
      esac
      if [[ "${sidecar}" == */ ]]; then
        agent_mail::_die "${AGENT_MAIL_EX_USAGE}" "lanes.txt sidecar= must name a file, not a directory: ${sidecar}"
      fi
      sidecar="${_W_DIR}/${sidecar}"
    fi
    [[ -z "${ts}" || "${ts}" =~ ^[0-9]+$ ]] \
      || agent_mail::_die "${AGENT_MAIL_EX_USAGE}" "lanes.txt dispatch_ts is not epoch seconds: ${line}"
    pair="$(agent_mail::_canonical_lane "${name}")"
    agent_mail::_require_token "lanes.txt name" "${pair%% *}"
    agent_mail::_require_token "lanes.txt lane" "${pair#* }"
    [[ -z "${session}" ]] || agent_mail::_require_token "lanes.txt session" "${session}"
    [[ -z "${mail}" ]] || agent_mail::_require_name "lanes.txt mail_name" "${mail}"
    _W_SLUG+=("${pair%% *}")
    _W_LANE+=("${pair#* }")
    _W_PANE+=("${pane}")
    _W_NONCE+=("${nonce}")
    _W_TS+=("${ts:-${_W_DISPATCH_OVERRIDE:-}}")
    _W_ROW_SESSION+=("${session}")
    _W_REPORT+=("${report}")
    _W_SIDECAR+=("${sidecar}")
    _W_MAIL+=("${mail_opt}")
    _W_MAIL_NAME+=("${mail}")
    _W_DONE_PANE+=("${done_pane}")
  done <"${file}"
  ((${#_W_LANE[@]} > 0)) || agent_mail::_die "${AGENT_MAIL_EX_USAGE}" "lanes.txt lists no lane"
  if ((_W_STRICT_REVIEW == 1)); then
    if [[ -n "${_W_SCHEMA}" && "${_W_SCHEMA}" != "review" ]]; then
      agent_mail::_die "${AGENT_MAIL_EX_INVALID}" "--strict-review requires schema=review (got '${_W_SCHEMA}')"
    fi
    _W_SCHEMA="review"
  fi
  local meta_src=""
  if [[ -n "${meta_file}" ]]; then
    meta_src="${meta_file}"
  elif [[ -z "${_W_LANES_FILE}" ]]; then
    meta_src="${_W_DIR}/lanes-meta.tsv"
  fi
  if [[ -n "${meta_src}" && -f "${meta_src}" && ! -L "${meta_src}" ]]; then
    local m_slug m_lane _m_pane _m_name _m_eff _m_nonce m_mail _m_rest m_idx m_pair m_canon
    while IFS=$'\t' read -r m_slug m_lane _m_pane _m_name _m_eff _m_nonce m_mail _m_rest; do
      [[ -n "${m_slug}" && "${m_slug}" != \#* ]] || continue
      m_mail="${m_mail%$'\r'}"
      [[ -n "${m_mail}" && "${m_mail}" =~ ${AGENT_MAIL_NAME_RE} ]] || continue
      m_canon="${m_lane}"
      if [[ -n "${m_lane}" ]]; then
        m_pair="$(agent_mail::_canonical_lane "${m_lane}")"
        m_canon="${m_pair#* }"
      fi
      for ((m_idx = 0; m_idx < ${#_W_LANE[@]}; m_idx++)); do
        if [[ "${_W_LANE[m_idx]}" == "${m_lane}" || "${_W_LANE[m_idx]}" == "${m_canon}" || "${_W_SLUG[m_idx]}" == "${m_slug}" ]]; then
          _W_MAIL_NAME[m_idx]="${m_mail}"
        fi
      done
    done <"${meta_src}"
  fi
}

# agent_mail::_lane_index LANE — the table index of a canonical lane, or -1.
agent_mail::_lane_index() {
  local i
  for ((i = 0; i < ${#_W_LANE[@]}; i++)); do
    if [[ "${_W_LANE[i]}" == "$1" ]]; then
      printf '%s\n' "${i}"
      return 0
    fi
  done
  printf -- '-1\n'
}

# agent_mail::_once KEY — true the first time KEY is seen in this watch run.
agent_mail::_once() {
  local seen="${_AGENT_MAIL_TMP}/once"
  [[ -f "${seen}" ]] && grep -qxF -- "$1" "${seen}" && return 1
  printf '%s\n' "$1" >>"${seen}"
  return 0
}

# agent_mail::_report_path INDEX — the report file of a lane: its report= path, else
# <slug>.json, or for a canonical-lane token without that file, <suffix>.json
# (codex-terra -> terra.json).
agent_mail::_report_path() {
  local slug="${_W_SLUG[$1]}" lane="${_W_LANE[$1]}"
  if [[ -n "${_W_REPORT[$1]:-}" ]]; then
    printf '%s\n' "${_W_REPORT[$1]}"
  elif [[ "${slug}" == "${lane}" && "${lane}" == *-* && ! -e "${_W_DIR}/${lane}.json" ]]; then
    printf '%s/%s.json\n' "${_W_DIR}" "${lane#*-}"
  else
    printf '%s/%s.json\n' "${_W_DIR}" "${slug}"
  fi
}

# agent_mail::_nack_next INDEX — the highest next_done_seq a lead_to_lane NACK
# demands of a lane: from the watcher's inbox, or from its own outbox (the lead
# sends the NACK to the lane, so it is not in the lead's inbox). Empty when none.
agent_mail::_nack_next() {
  local i="$1" best="" value record prefix
  value="$(cat -- "${_W_STATE}/nack-${_W_LANE[i]}" 2>/dev/null)" || value=""
  [[ "${value}" =~ ^[0-9]+$ ]] && best="${value}"
  prefix="${_W_SWARM}:r${_W_ROUND}:${_W_LANE[i]}:${_W_NONCE[i]}:NACK:lead_to_lane:"
  for record in "${_W_STATE}/outbox"/*.json; do
    [[ -f "${record}" ]] || continue
    value="$(jq -r --arg p "${prefix}" 'select(.id | startswith($p)) | .body_md | fromjson
      | .fields.next_done_seq // empty' "${record}" 2>/dev/null)" || value=""
    if [[ "${value}" =~ ^[0-9]+$ ]] && { [[ -z "${best}" ]] || ((value > best)); }; then
      best="${value}"
    fi
  done
  printf '%s\n' "${best}"
}

# agent_mail::_nack_outbox_count INDEX — count distinct lead_to_lane NACKs
# recorded in the lead's outbox for lane INDEX.
agent_mail::_nack_outbox_count() {
  local i="$1" count=0 record prefix
  prefix="${_W_SWARM}:r${_W_ROUND}:${_W_LANE[i]}:${_W_NONCE[i]}:NACK:lead_to_lane:"
  for record in "${_W_STATE}/outbox"/*.json; do
    [[ -f "${record}" ]] || continue
    if jq -e --arg p "${prefix}" '.id | startswith($p)' "${record}" >/dev/null 2>&1; then
      count=$((count + 1))
    fi
  done
  printf '%s\n' "${count}"
}

# agent_mail::_nack_sender_authorized INDEX DIRECTION SENDER — when the lane's
# Agent Mail sender name is recorded (lanes-meta.tsv or lanes.txt mail_name),
# require matching Agent Mail sender identity (lane mail_name for lane_to_lead,
# or lead _W_AGENT for lead_to_lane) so peer lanes reading lanes.txt cannot
# spoof another lane's NACK (R2-m09).
agent_mail::_nack_sender_authorized() {
  local i="$1" direction="$2" sender="${3:-}"
  local expected_mail="${_W_MAIL_NAME[i]:-}"
  if [[ -n "${expected_mail}" ]]; then
    if [[ "${direction}" == "lane_to_lead" ]]; then
      [[ -n "${sender}" && "${sender}" == "${expected_mail}" ]]
      return $?
    elif [[ "${direction}" == "lead_to_lane" ]]; then
      [[ -n "${sender}" && "${sender}" == "${_W_AGENT}" ]]
      return $?
    fi
    return 1
  fi
  if [[ "${direction}" == "lead_to_lane" && -n "${sender}" ]]; then
    [[ "${sender}" == "${_W_AGENT}" ]]
    return $?
  fi
  return 0
}

# agent_mail::_nack_assignment_authenticated PACKET_JSON [SENDER] — return 0
# only when PACKET_JSON proves knowledge of a known lane's assignment (swarm,
# round, lane, 128-bit nonce, seq, direction, and exact matching event_id) AND
# matches the recorded Agent Mail sender identity when present.
agent_mail::_nack_assignment_authenticated() {
  local packet="$1" sender="${2:-}" lane i direction seq event_id expected mismatch
  lane="$(printf '%s\n' "${packet}" | jq -r '.lane | if type == "string" and test("^[A-Za-z0-9._-]{1,128}$") then . else "" end' 2>/dev/null)" || return 1
  [[ -n "${lane}" ]] || return 1
  i="$(agent_mail::_lane_index "${lane}")"
  ((i >= 0)) || return 1
  direction="$(printf '%s\n' "${packet}" | jq -r '.fields.direction | if type == "string" then . else "" end' 2>/dev/null)" || return 1
  [[ "${direction}" == "lane_to_lead" || "${direction}" == "lead_to_lane" ]] || return 1
  seq="$(printf '%s\n' "${packet}" | jq -r '.seq | if type == "number" and . >= 1 and . == floor then . else 0 end' 2>/dev/null)" || return 1
  ((seq >= 1)) || return 1
  event_id="$(printf '%s\n' "${packet}" | jq -r '.event_id | if type == "string" then . else "" end' 2>/dev/null)" || return 1
  expected="${_W_SWARM}:r${_W_ROUND}:${lane}:${_W_NONCE[i]}:NACK:${direction}:${seq}"
  [[ "${event_id}" == "${expected}" ]] || return 1
  mismatch="$(printf '%s\n' "${packet}" | jq -r --arg s "${_W_SWARM}" --argjson r "${_W_ROUND}" --arg n "${_W_NONCE[i]}" '
    if .event != "NACK" then "event"
    elif .swarm != $s then "swarm"
    elif .round != $r then "round"
    elif .nonce != $n then "nonce"
    else "" end' 2>/dev/null)" || return 1
  [[ -z "${mismatch}" ]] || return 1
  agent_mail::_nack_sender_authorized "${i}" "${direction}" "${sender}"
}

# agent_mail::_record_nack_or_halt LANE MESSAGE_ID KIND — atomically track
# authenticated NACKs for LANE against AGENT_MAIL_MAX_NACKS (2). On the 3rd
# NACK, persist a durable halt marker, emit NACK-BUDGET-EXHAUSTED, and return 65.
# Corrupt counter state returns AGENT_MAIL_EX_CORRUPT (70) without writing a halt.
agent_mail::_record_nack_or_halt() {
  local lane="$1" message_id="$2" kind="${3:-nack}"
  local counter="${_W_STATE}/nack-count-${lane}" halted="${_W_STATE}/nack-halted-${lane}"
  local rc=0
  if [[ -f "${halted}" ]]; then
    printf 'NACK-BUDGET-EXHAUSTED %s kind=%s max=%s reason=already_halted message_id=%s\n' \
      "${lane}" "${kind}" "${AGENT_MAIL_MAX_NACKS}" "${message_id}"
    return "${AGENT_MAIL_EX_INVALID}"
  fi
  agent_mail::_counter_increment "${counter}" "${AGENT_MAIL_MAX_NACKS}" 0 >/dev/null || rc=$?
  if ((rc == AGENT_MAIL_EX_INVALID)); then
    printf 'halted kind=%s max=%s message_id=%s ts=%s\n' \
      "${kind}" "${AGENT_MAIL_MAX_NACKS}" "${message_id}" "$(agent_mail::_now)" \
      | agent_mail::_write_atomic "${halted}" || :
    chmod 600 "${halted}" 2>/dev/null || :
    printf 'NACK-BUDGET-EXHAUSTED %s kind=%s count=%s max=%s reason=nack_budget_exceeded message_id=%s\n' \
      "${lane}" "${kind}" "$((AGENT_MAIL_MAX_NACKS + 1))" "${AGENT_MAIL_MAX_NACKS}" "${message_id}"
    return "${AGENT_MAIL_EX_INVALID}"
  elif ((rc == AGENT_MAIL_EX_CORRUPT)); then
    printf 'WATCH-WARN %s reason=corrupt_nack_counter message_id=%s\n' "${lane}" "${message_id}"
    return "${AGENT_MAIL_EX_CORRUPT}"
  fi
  return "${rc}"
}

# Execute an installed check-jsonschema binary inside an isolated Python environment.
agent_mail::_validator_exec_bin() {
  (
    local validator_bin="$1" python_variable
    shift
    [[ "${validator_bin}" == /* && -f "${validator_bin}" && -x "${validator_bin}" ]] || exit 69
    for python_variable in "${!PYTHON@}"; do
      [[ "${python_variable}" == PYTHON* ]] || continue
      unset "${python_variable}" 2>/dev/null || exit 69
    done
    unset __PYVENV_LAUNCHER__ 2>/dev/null || exit 69
    # RUNTIME_COMMAND_ALLOW: check-jsonschema
    PYTHONNOUSERSITE=1 PYTHONSAFEPATH=1 PYTHONDONTWRITEBYTECODE=1 "${validator_bin}" "$@"
  )
}

agent_mail::_validator_exec() {
  agent_mail::_validator_exec_bin "${AGENT_MAIL_VALIDATOR_BIN:-}" "$@"
}

# agent_mail::_validator_ok — true when the selected schema validator runs.
agent_mail::_validator_ok() {
  local resolved_bin=""
  if [[ "${_AGENT_MAIL_VALIDATOR}" != ok ]]; then
    _AGENT_MAIL_VALIDATOR_MODE=""
    _AGENT_MAIL_VALIDATOR_RESOLVED=""
    if [[ -n "${AGENT_MAIL_VALIDATOR_BIN:-}" ]]; then
      if agent_mail::_validator_exec --version >/dev/null 2>&1; then
        _AGENT_MAIL_VALIDATOR=ok
        _AGENT_MAIL_VALIDATOR_MODE=explicit
      else
        _AGENT_MAIL_VALIDATOR=missing
      fi
    elif command -v uvx >/dev/null 2>&1 \
      && uvx --offline check-jsonschema --version >/dev/null 2>&1; then
      _AGENT_MAIL_VALIDATOR=ok
      _AGENT_MAIL_VALIDATOR_MODE=uvx
    elif resolved_bin="$(command -v check-jsonschema 2>/dev/null)" \
      && agent_mail::_validator_exec_bin "${resolved_bin}" --version >/dev/null 2>&1; then
      _AGENT_MAIL_VALIDATOR=ok
      _AGENT_MAIL_VALIDATOR_MODE=bin
      _AGENT_MAIL_VALIDATOR_RESOLVED="${resolved_bin}"
    else
      _AGENT_MAIL_VALIDATOR=missing
    fi
  fi
  [[ "${_AGENT_MAIL_VALIDATOR}" == ok ]]
}

# agent_mail::_schema_valid FILE SCHEMA_ID — validate FILE with check-jsonschema
# (installed binary or uvx --offline) against the packaged schema for SCHEMA_ID.
# On failure, the first error's JSON path and a short kind (too_long, required,
# type, ...) are left in _AGENT_MAIL_SCHEMA_ERR as "path=$.x kind=K" for an
# actionable NACK.
_AGENT_MAIL_SCHEMA_ERR=""
_AGENT_MAIL_SCHEMA_RC=65
agent_mail::_schema_valid() {
  local file="$1" schema out line path kind field="" rc
  local path_re='^[$]([.][A-Za-z_][A-Za-z0-9_]*|[[][0-9]+[]])*$'
  _AGENT_MAIL_SCHEMA_ERR=""
  _AGENT_MAIL_SCHEMA_RC=65
  case "$2" in
    ntm-swarm-event/v1) schema="${AGENT_MAIL_SCHEMA_DIR}/ntm-swarm-event.schema.json" ;;
    artagon-ntm-assignment/v1) schema="${AGENT_MAIL_SCHEMA_DIR}/ntm-assignment.schema.json" ;;
    art-swarm-impl-report/v1) schema="${AGENT_MAIL_SCHEMA_DIR}/art-swarm-impl-report.schema.json" ;;
    art-swarm-impl-review/v1) schema="${AGENT_MAIL_SCHEMA_DIR}/art-swarm-impl-review.schema.json" ;;
    *)
      _AGENT_MAIL_SCHEMA_ERR="path=$.schema kind=unknown_schema"
      return 1
      ;;
  esac
  if [[ ! -r "${schema}" ]]; then
    _AGENT_MAIL_SCHEMA_ERR='path=$ kind=validator_unavailable'
    _AGENT_MAIL_SCHEMA_RC=69
    return 69
  fi
  rc=0
  if [[ -n "${AGENT_MAIL_VALIDATOR_BIN:-}" ]]; then
    out="$(agent_mail::_validator_exec --schemafile "${schema}" "${file}" --output-format json 2>&1)" || rc=$?
  else
    [[ "${_AGENT_MAIL_VALIDATOR}" == ok ]] || agent_mail::_validator_ok >/dev/null 2>&1 || true
    if [[ "${_AGENT_MAIL_VALIDATOR_MODE}" == bin && -n "${_AGENT_MAIL_VALIDATOR_RESOLVED}" ]]; then
      out="$(agent_mail::_validator_exec_bin "${_AGENT_MAIL_VALIDATOR_RESOLVED}" --schemafile "${schema}" "${file}" --output-format json 2>&1)" || rc=$?
    else
      out="$(uvx --offline check-jsonschema --schemafile "${schema}" "${file}" --output-format json 2>&1)" || rc=$?
    fi
  fi
  ((rc != 0)) || return 0
  # Prefer structured diagnostics, but retain the old text lane for packaged
  # validators/test doubles. Never print the validator message or input value.
  line="$(printf '%s\n' "${out}" | jq -r '.errors[0] | select(type == "object") | .path + ": " + .message' 2>/dev/null)" || line=""
  if [[ -n "${line}" ]]; then
    path="${line%%: *}"
  else
    # Text diagnostics name the path before the error; retain no input value.
    line="$(printf '%s\n' "${out}" | grep -m1 -E '::\$' || true)"
    path="${line#*::}"
    path="${path%%: *}"
  fi
  if [[ -z "${line}" ]]; then
    _AGENT_MAIL_SCHEMA_ERR='path=$ kind=validator_unavailable'
    _AGENT_MAIL_SCHEMA_RC=69
    _AGENT_MAIL_VALIDATOR=missing
    return 69
  fi
  case "${line}" in
    *"is too long"*) kind='too_long' ;;
    *"is a required property"*) kind='required' ;;
    *"is not of type"*) kind='type' ;;
    *"is not one of"*) kind='enum' ;;
    *"does not match"*) kind='pattern' ;;
    *"Additional properties"*) kind='additional_property' ;;
    *) kind='other' ;;
  esac
  [[ "${path}" == '$'* ]] || path='$'
  # Paths contain field names only; strip unfamiliar formatting/control bytes.
  [[ "${path}" =~ ${path_re} ]] || path='$'
  local required_re="'([A-Za-z_][A-Za-z0-9_]*)' is a required property"
  local addl_re="'([A-Za-z_][A-Za-z0-9_]*)' was unexpected"
  if [[ "${kind}" == required && "${line}" =~ ${required_re} ]]; then
    field=" field=${BASH_REMATCH[1]}"
  elif [[ "${kind}" == additional_property && "${line}" =~ ${addl_re} ]]; then
    field=" field=${BASH_REMATCH[1]}"
  fi
  _AGENT_MAIL_SCHEMA_ERR="path=${path} kind=${kind}${field}"
  return 1
}

# agent_mail::_bytes TEXT — the UTF-8 byte length of TEXT (not its character count).
agent_mail::_bytes() {
  printf '%s' "$1" | LC_ALL=C wc -c | tr -d '[:space:]'
}

# agent_mail::_escape_path FILE — the JSON path of the first decoded string that
# holds a Markdown escape (a backslash before _ or *), or nothing.
agent_mail::_escape_path() {
  jq -r 'first(paths(strings) as $p | select(getpath($p) | test("\\\\[_*]")) | $p)
    | map(if type == "number" then "[\(.)]" else ".\(.)" end) | "$" + join("")' -- "$1" 2>/dev/null || true
}

# agent_mail::_report_state INDEX FILE — print "ok SUMMARY", "partial", "stale M", or
# "invalid REASON" for a report file of lane INDEX.
agent_mail::_report_state() {
  local i="$1" file="$2" mtime expected_schema schema problem
  if [[ -n "${_W_TS[i]}" ]]; then
    mtime="$(agent_mail::_mtime "${file}")" || mtime=0
    if ((mtime < _W_TS[i])); then
      printf 'stale %s\n' "${mtime}"
      return 0
    fi
  fi
  if ! schema="$(jq -er '.schema' -- "${file}" 2>/dev/null)"; then
    printf 'invalid not_json\n'
    return 0
  fi
  problem="$(agent_mail::_escape_path "${file}")"
  if [[ -n "${problem}" ]]; then
    printf 'invalid markdown_escape path=%s\n' "${problem}"
    return 0
  fi
  case "${_W_SCHEMA}" in
    report) expected_schema=art-swarm-impl-report/v1 ;;
    review) expected_schema=art-swarm-impl-review/v1 ;;
    *) expected_schema="${schema}" ;;
  esac
  if [[ "${schema}" != "${expected_schema}" ]]; then
    printf 'invalid schema_mismatch\n'
    return 0
  fi
  if ! agent_mail::_validator_ok; then
    printf 'invalid validator_unavailable\n'
    return 0
  fi
  if ! agent_mail::_schema_valid "${file}" "${schema}"; then
    printf 'invalid schema_invalid %s\n' "${_AGENT_MAIL_SCHEMA_ERR}"
    return 0
  fi
  if jq -e '.status == "partial"' -- "${file}" >/dev/null 2>&1; then
    printf 'partial\n'
    return 0
  fi
  problem="$(agent_mail::_report_problem "$(cat -- "${file}")" "${_W_LANE[i]}" "${_W_ROUND}" "${_W_NONCE[i]}")"
  if [[ -n "${problem}" ]]; then
    case "${problem}" in
      *lane*) printf 'invalid lane_mismatch\n' ;;
      *round*) printf 'invalid round_mismatch\n' ;;
      *nonce*) printf 'invalid nonce_mismatch\n' ;;
      *) printf 'invalid not_terminal\n' ;;
    esac
    return 0
  fi
  printf 'ok %s\n' "$(jq -c '{lane, schema, status, verdict, tests,
    findings: (.findings | if type == "array" then length else null end)}
    | with_entries(select(.value != null))' -- "${file}")"
}

# agent_mail::_is_sentinel INDEX — true when the lane's report= file is a sentinel
# report (.md or .txt) rather than a JSON report.
agent_mail::_is_sentinel() {
  case "${_W_REPORT[$1]:-}" in
    *.md | *.txt) return 0 ;;
  esac
  return 1
}

# agent_mail::_sentinel_state INDEX SNAP_FILE [BYTES] — print "ok SUMMARY_JSON",
# "started", or "invalid REASON" for an already-verified sentinel snapshot: its
# first non-blank line must byte-exactly equal "<nonce>" or "nonce=<nonce>"
# (R1-AM-3), and it is complete only when its last non-blank line byte-exactly
# equals "END <nonce>". A "verdict: X" line is extracted (strictly line 2 in
# strict review/sidecar mode). The snapshot is read, never written.
agent_mail::_sentinel_state() {
  local i="$1" file="$2" bytes="${3:-}" nonce="${_W_NONCE[$1]}" first last verdict
  first="$(awk 'NF { print; exit }' "${file}")"
  last="$(awk 'NF { l = $0 } END { print l }' "${file}")"
  first="${first%$'\r'}"
  last="${last%$'\r'}"
  if [[ "${first}" != "${nonce}" && "${first}" != "nonce=${nonce}" ]]; then
    printf 'invalid nonce_mismatch\n'
    return 0
  fi
  if [[ "${last}" != "END ${nonce}" ]]; then
    printf 'started\n'
    return 0
  fi
  if agent_mail::_sentinel_requires_strict_evidence "${i}"; then
    # R2-M14: In strict review/sidecar mode, enforce the contract verdict line
    # strictly on line 2 (sed -n -e '2p' --) so later prose can never spoof a verdict.
    local line2=""
    line2="$(sed -n -e '2p' -- "${file}" 2>/dev/null)" || line2=""
    line2="${line2%$'\r'}"
    verdict="$(printf '%s\n' "${line2}" | awk '
      { line = $0; gsub(/[*`#>]/, "", line) }
      tolower(line) ~ /^[[:space:]]*verdict[[:space:]]*[:=]/ {
        sub(/^[^:=]*[:=][[:space:]]*/, "", line)
        sub(/[[:space:]]+$/, "", line)
        if (line != "") print line
      }')"
  else
    verdict="$(awk '{ line = $0; gsub(/[*`#>]/, "", line) }
      tolower(line) ~ /^[[:space:]]*verdict[[:space:]]*[:=]/ {
        sub(/^[^:=]*[:=][[:space:]]*/, "", line); split(line, w, /[[:space:],.;]+/);
        if (first == "") first = w[1];
        if (w[1] == "APPROVE" || w[1] == "APPROVE_WITH_NITS" || w[1] == "NEEDS_FIX") { contract = w[1]; exit }
      }
      END { print (contract != "" ? contract : first) }' "${file}")"
  fi
  if [[ -z "${bytes}" ]]; then
    bytes="$(LC_ALL=C wc -c <"${file}" | tr -d '[:space:]')"
  fi
  printf 'ok %s\n' "$(jq -cn --arg v "${verdict}" --argjson b "${bytes:-0}" \
    '{format: "sentinel", bytes: $b} + (if $v == "" then {} else {verdict: $v} end)')"
}

# agent_mail::_sentinel_requires_strict_evidence INDEX — true when sentinel
# completion must verify required sidecar + verdict parity (coordinator-trusted
# --strict-review, explicit sidecar= row option, OR mail-enabled review round).
agent_mail::_sentinel_requires_strict_evidence() {
  local i="$1"
  ((_W_STRICT_REVIEW == 1)) && return 0
  [[ -n "${_W_SIDECAR[i]:-}" ]] && return 0
  [[ "${_W_SCHEMA}" == "review" && "${_W_MAIL[i]}" == 1 ]] && return 0
  return 1
}

# agent_mail::_sentinel_sidecar_path INDEX — resolve expected JSON sidecar path.
agent_mail::_sentinel_sidecar_path() {
  local i="$1" rep="${_W_REPORT[$1]}"
  if [[ -n "${_W_SIDECAR[i]:-}" ]]; then
    printf '%s\n' "${_W_SIDECAR[i]}"
  else
    printf '%s.manifest.json\n' "${rep%.*}"
  fi
}

# agent_mail::_verify_confined_sidecar_path ROOT FILE — pure-Bash fallback to
# verify FILE is strictly relative inside ROOT with zero symlink ancestors and a
# non-symlink leaf (R2-M14).
# Returns: 0=confined, 1=outside/traversal, 2=symlink_ancestor, 3=not_regular, 4=missing_ancestor.
agent_mail::_verify_confined_sidecar_path() {
  local root="$1" file="$2" rel="" cur="" comp="" parent_phys=""
  local -a parts=()
  [[ "${file}" == "${root}/"* ]] || return 1
  rel="${file#"${root}/"}"
  [[ -n "${rel}" && "${rel}" != */ && "${rel}" != *$'\n'* ]] || return 1
  case "/${rel}/" in
    */../* | */./* | *//*) return 1 ;;
  esac
  IFS='/' read -r -a parts <<<"${rel}"
  local idx last_idx=$((${#parts[@]} - 1))
  cur="${root}"
  for ((idx = 0; idx < last_idx; idx++)); do
    comp="${parts[idx]}"
    [[ -n "${comp}" ]] || return 1
    cur="${cur}/${comp}"
    if [[ -L "${cur}" ]]; then
      return 2
    fi
    if [[ ! -e "${cur}" ]]; then
      return 4
    fi
    if [[ ! -d "${cur}" ]]; then
      return 3
    fi
  done
  cur="${cur}/${parts[last_idx]}"
  if [[ -L "${cur}" ]]; then
    return 3
  fi
  parent_phys="$(cd -P -- "$(dirname "${file}")" 2>/dev/null && pwd -P)" || return 1
  if [[ "${parent_phys}" != "${root}" && "${parent_phys}" != "${root}/"* ]]; then
    return 1
  fi
  return 0
}

# agent_mail::_python3_strict_ready — verify python3 is executable and supports
# the descriptor-bound reader stdlib modules under isolated mode (-I) (R5-m01).
agent_mail::_python3_strict_ready() {
  command -v python3 >/dev/null 2>&1 || return 1
  local probe_out=""
  probe_out="$(python3 -I -c 'import errno, json, os, stat, sys; sys.stdout.write("AGENT_MAIL_PY3_OK\n")' 2>/dev/null)" || return 1
  [[ "${probe_out}" == "AGENT_MAIL_PY3_OK" ]]
}

# agent_mail::_read_confined_file ROOT FILE DISPATCH_TS MAX_BYTES OUT_FILE MODE
# Atomically verify confinement, open once via dir_fd + O_NOFOLLOW|O_NONBLOCK
# (when python3 is available; pure-Bash fallback otherwise), fstat S_ISREG +
# size + mtime, and copy exact bytes to OUT_FILE inside private _AGENT_MAIL_TMP.
# MODE is "sidecar" or "sentinel". Prints:
#   ok <mtime> <bytes>
#   pending <reason>
#   stale <mtime>
#   invalid <reason>
agent_mail::_read_confined_file() {
  local root="$1" file="$2" dispatch_ts="$3" max_bytes="$4" out_file="$5" mode="$6"
  rm -f -- "${out_file}"
  if command -v python3 >/dev/null 2>&1; then
    local py_out="" py_rc=0 payload="" ok_re='^ok [0-9]+ [0-9]+$'
    if py_out="$(python3 -I -c '
import errno, os, stat, sys
root, target, dispatch_s, max_s, out_path, mode = sys.argv[1:7]
max_bytes = int(max_s)
dispatch_ts = int(dispatch_s) if dispatch_s else None
is_sidecar = (mode == "sidecar")
pref = "sidecar_" if is_sidecar else ""
missing_msg = "pending awaiting_manifest_sidecar" if is_sidecar else "pending missing"

def finish(msg):
    sys.stdout.write("AM_CONFINED_V1:" + msg + "\n")
    sys.exit(0)

o_clo = getattr(os, "O_CLOEXEC", 0)
o_nofol = getattr(os, "O_NOFOLLOW", 0)
o_nonblk = getattr(os, "O_NONBLOCK", 0)
o_dir = getattr(os, "O_DIRECTORY", 0)
confined = is_sidecar or target.startswith(root + "/")
cur_fd = -1
leaf_fd = -1
try:
    if confined:
        if not target.startswith(root + "/"):
            finish(f"invalid {pref}outside_round_dir")
        rel = target[len(root) + 1:]
        if not rel or rel.endswith("/") or "\n" in rel or "\r" in rel or "\x00" in rel:
            finish(f"invalid {pref}outside_round_dir")
        parts = rel.split("/")
        if any(p in ("", ".", "..") for p in parts):
            finish(f"invalid {pref}outside_round_dir")
        try:
            cur_fd = os.open(root, os.O_RDONLY | o_nofol | o_dir | o_nonblk | o_clo)
            root_st = os.fstat(cur_fd)
        except OSError:
            finish(f"invalid {pref}outside_round_dir")
        if not stat.S_ISDIR(root_st.st_mode):
            finish(f"invalid {pref}outside_round_dir")
        for comp in parts[:-1]:
            try:
                nxt = os.open(comp, os.O_RDONLY | o_nofol | o_nonblk | o_clo, dir_fd=cur_fd)
            except OSError as exc:
                if exc.errno == errno.ELOOP:
                    finish("invalid sidecar_symlink_ancestor" if is_sidecar else "invalid not_regular_file")
                if exc.errno == errno.ENOENT:
                    finish(missing_msg)
                if exc.errno in (errno.ENOTDIR, errno.ENXIO):
                    finish(f"invalid {pref}not_regular_file")
                finish(f"invalid {pref}unreadable" if is_sidecar else "invalid not_regular_file")
            try:
                nxt_st = os.fstat(nxt)
            except OSError:
                os.close(nxt)
                finish(f"invalid {pref}unreadable" if is_sidecar else "invalid not_regular_file")
            if not stat.S_ISDIR(nxt_st.st_mode):
                os.close(nxt)
                finish(f"invalid {pref}not_regular_file")
            os.close(cur_fd)
            cur_fd = nxt
        try:
            leaf_fd = os.open(parts[-1], os.O_RDONLY | o_nofol | o_nonblk | o_clo, dir_fd=cur_fd)
        except OSError as exc:
            if exc.errno == errno.ENOENT:
                finish(missing_msg)
            if exc.errno in (errno.ELOOP, errno.ENXIO, errno.EISDIR, errno.ENOTDIR):
                finish(f"invalid {pref}not_regular_file")
            finish(f"invalid {pref}unreadable" if is_sidecar else "invalid not_regular_file")
    else:
        try:
            leaf_fd = os.open(target, os.O_RDONLY | o_nofol | o_nonblk | o_clo)
        except OSError as exc:
            if exc.errno == errno.ENOENT:
                finish(missing_msg)
            if exc.errno in (errno.ELOOP, errno.ENXIO, errno.EISDIR, errno.ENOTDIR):
                finish("invalid not_regular_file")
            finish("invalid not_regular_file")
    try:
        st = os.fstat(leaf_fd)
    except OSError:
        finish(f"invalid {pref}unreadable" if is_sidecar else "invalid not_regular_file")
    if not stat.S_ISREG(st.st_mode):
        finish(f"invalid {pref}not_regular_file")
    if st.st_size == 0:
        finish(missing_msg)
    if st.st_size > max_bytes:
        finish(f"invalid {pref}too_large" if is_sidecar else "invalid report_too_large")
    mtime = int(st.st_mtime)
    if dispatch_ts is not None and mtime < dispatch_ts:
        finish(f"stale {mtime}")
    chunks = []
    total = 0
    try:
        while total <= max_bytes:
            buf = os.read(leaf_fd, min(65536, max_bytes - total + 1))
            if not buf:
                break
            chunks.append(buf)
            total += len(buf)
    except OSError:
        finish(f"invalid {pref}unreadable" if is_sidecar else "invalid not_regular_file")
    if total == 0:
        finish(missing_msg)
    if total > max_bytes:
        finish(f"invalid {pref}too_large" if is_sidecar else "invalid report_too_large")
    try:
        with open(out_path, "wb") as out_f:
            out_f.write(b"".join(chunks))
    except OSError:
        finish(f"invalid {pref}unreadable" if is_sidecar else "invalid not_regular_file")
    finish(f"ok {mtime} {total}")
finally:
    if leaf_fd >= 0:
        try:
            os.close(leaf_fd)
        except OSError:
            pass
    if cur_fd >= 0:
        try:
            os.close(cur_fd)
        except OSError:
            pass
' "${root}" "${file}" "${dispatch_ts}" "${max_bytes}" "${out_file}" "${mode}" 2>/dev/null)"; then
      py_rc=0
    else
      py_rc=$?
    fi
    if ((py_rc == 0)) && [[ "${py_out}" == AM_CONFINED_V1:* ]]; then
      payload="${py_out#AM_CONFINED_V1:}"
      if [[ "${payload}" != *$'\n'* ]]; then
        case "${payload}" in
          ok\ *)
            if [[ "${payload}" =~ ${ok_re} ]]; then
              printf '%s\n' "${payload}"
              return 0
            fi
            ;;
          pending\ * | stale\ * | invalid\ *)
            printf '%s\n' "${payload}"
            return 0
            ;;
        esac
      fi
    fi
    rm -f -- "${out_file}"
    if [[ "${_W_STRICT_REVIEW:-0}" == "1" ]]; then
      agent_mail::_err "descriptor-bound reader python3 failed (exit=${py_rc}; sidecar_python3_failed)"
      printf 'invalid sidecar_python3_failed\n'
      return "${AGENT_MAIL_EX_INVALID}"
    fi
    if [[ "${mode}" == "sidecar" ]]; then
      printf 'invalid sidecar_unreadable\n'
    else
      printf 'invalid not_regular_file\n'
    fi
    return 0
  fi
  # R4-m07: In --strict-review mode, fail closed instead of falling back to
  # non-atomic Bash pathname reads when python3 is unavailable.
  if [[ "${_W_STRICT_REVIEW:-0}" == "1" ]]; then
    printf 'invalid sidecar_python3_required\n'
    return "${AGENT_MAIL_EX_INVALID}"
  fi
  # Pure-Bash fallback when python3 is unavailable (non-strict mode only).
  local pref="" missing_msg="pending missing" conf_rc=0 mtime=0 bytes=""
  if [[ "${mode}" == "sidecar" ]]; then
    pref="sidecar_"
    missing_msg="pending awaiting_manifest_sidecar"
  fi
  if [[ "${mode}" == "sidecar" || "${file}" == "${root}/"* ]]; then
    if agent_mail::_verify_confined_sidecar_path "${root}" "${file}"; then
      conf_rc=0
    else
      conf_rc=$?
    fi
    case "${conf_rc}" in
      0) ;;
      1) printf 'invalid %soutside_round_dir\n' "${pref}"; return 0 ;;
      2)
        if [[ "${mode}" == "sidecar" ]]; then
          printf 'invalid sidecar_symlink_ancestor\n'
        else
          printf 'invalid not_regular_file\n'
        fi
        return 0
        ;;
      3) printf 'invalid %snot_regular_file\n' "${pref}"; return 0 ;;
      4) printf '%s\n' "${missing_msg}"; return 0 ;;
    esac
  fi
  if [[ -L "${file}" ]]; then
    printf 'invalid %snot_regular_file\n' "${pref}"
    return 0
  fi
  if [[ ! -e "${file}" || ! -s "${file}" ]]; then
    printf '%s\n' "${missing_msg}"
    return 0
  fi
  if [[ ! -f "${file}" ]]; then
    printf 'invalid %snot_regular_file\n' "${pref}"
    return 0
  fi
  mtime="$(agent_mail::_mtime "${file}")" || mtime=0
  if [[ -n "${dispatch_ts}" ]] && ((mtime < dispatch_ts)); then
    printf 'stale %s\n' "${mtime}"
    return 0
  fi
  if ! cat -- "${file}" >"${out_file}" 2>/dev/null; then
    if [[ "${mode}" == "sidecar" ]]; then
      printf 'invalid sidecar_unreadable\n'
    else
      printf 'invalid not_regular_file\n'
    fi
    return 0
  fi
  bytes="$(LC_ALL=C wc -c <"${out_file}" | tr -d '[:space:]')" || bytes=""
  if [[ ! "${bytes}" =~ ^[0-9]+$ ]] || ((bytes == 0)); then
    printf '%s\n' "${missing_msg}"
    return 0
  fi
  if ((bytes > max_bytes)); then
    if [[ "${mode}" == "sidecar" ]]; then
      printf 'invalid sidecar_too_large\n'
    else
      printf 'invalid report_too_large\n'
    fi
    return 0
  fi
  printf 'ok %s %s\n' "${mtime}" "${bytes}"
}

# agent_mail::_validate_sentinel_sidecar INDEX FILE EXPECTED_VERDICT — verify
# required JSON sidecar confinement, existence, freshness, JSON object validity,
# mandatory assignment identity fields (lane/round/nonce), and verdict parity
# from one verified open descriptor (R2-M14 / R3-M12).
agent_mail::_validate_sentinel_sidecar() {
  local i="$1" file="$2" expected_verdict="$3" sidecar_check="" sidecar_tmp="" snap_res="" snap_rc=0
  sidecar_tmp="${_AGENT_MAIL_TMP}/sidecar.json"
  snap_res="$(agent_mail::_read_confined_file "${_W_DIR}" "${file}" "${_W_TS[i]}" "${AGENT_MAIL_REPORT_INPUT_MAX}" "${sidecar_tmp}" sidecar)" || snap_rc=$?
  if ((snap_rc != 0)); then
    if [[ -n "${snap_res}" ]]; then
      printf '%s\n' "${snap_res}"
    else
      printf 'invalid sidecar_python3_failed\n'
    fi
    return "${snap_rc}"
  fi
  case "${snap_res}" in
    ok\ *) ;;
    *)
      printf '%s\n' "${snap_res}"
      return 0
      ;;
  esac
  if ! jq -e 'type == "object"' -- "${sidecar_tmp}" >/dev/null 2>&1; then
    printf 'invalid sidecar_invalid_json\n'
    return 0
  fi
  sidecar_check="$(jq -r --arg l "${_W_LANE[i]}" --argjson r "${_W_ROUND}" \
    --arg n "${_W_NONCE[i]}" --arg v "${expected_verdict}" '
    if ((has("lane") | not) or (.lane | type) != "string" or (.lane | length) == 0) then "sidecar_missing_lane"
    elif (.lane != $l) then "sidecar_lane_mismatch"
    elif ((has("round") | not) or (.round | type) != "number" or .round != (.round | floor)) then "sidecar_missing_round"
    elif (.round != $r) then "sidecar_round_mismatch"
    elif ((has("nonce") | not) or (.nonce | type) != "string" or (.nonce | length) == 0) then "sidecar_missing_nonce"
    elif (.nonce != $n) then "sidecar_nonce_mismatch"
    elif ((has("verdict") | not) or (.verdict | type) != "string" or (.verdict | length) == 0) then "sidecar_missing_verdict"
    elif (.verdict != $v) then "sidecar_verdict_mismatch"
    else "ok" end' -- "${sidecar_tmp}" 2>/dev/null)" || sidecar_check="sidecar_invalid_json"
  if [[ "${sidecar_check}" == "ok" ]]; then
    printf 'ok\n'
  else
    printf 'invalid %s\n' "${sidecar_check}"
  fi
}

# agent_mail::_pane_done INDEX — true when the lane's prompt area shows its own
# line "DONE <nonce>" (a lane without Agent Mail ends its turn with it) while
# the pane is not running a step. A line that says more than that does not
# count, so the prompt's own instruction to reply DONE never completes a lane.
agent_mail::_pane_done() {
  local i="$1" text area
  agent_mail::_pane_probe "${i}"
  # Only a pane NTM reads as idle counts; unknown, working, or a spinner does not.
  [[ "${_W_PSTATE[i]}" == idle ]] || return 1
  text="${_W_PTEXT[i]}"
  [[ -n "${text}" ]] || return 1
  # The reply must be among the last 6 non-blank lines (the lane's final answer
  # above its input prompt), so a DONE line in a longer echoed prompt or in tool
  # output further up never completes the lane.
  area="$(printf '%s\n' "${text}" | grep -v '^[[:space:]]*$' | tail -n 6)" || area=""
  printf '%s\n' "${area}" | tail -n 3 | grep -qE "${AGENT_MAIL_INTERRUPT_RE}" && return 1
  # An assistant line (a bullet such as • ⏺ ✦ or none), never a user prompt line (› ❯ >).
  printf '%s\n' "${area}" \
    | sed -n -e 's/^[[:space:]]*[•●⏺✦*-]*[[:space:]]*//' -e 's/[[:space:]]*$//' -e '/^[›❯>]/d' -e p \
    | grep -qxF -- "DONE ${_W_NONCE[i]}"
}

# agent_mail::_rejected_slot FILE SEQ — the first free FILE.rejected-<n>, n starting at SEQ (>= 1).
agent_mail::_rejected_slot() {
  local file="$1" n="$2"
  ((n >= 1)) || n=1
  while [[ -e "${file}.rejected-${n}" ]]; do
    n=$((n + 1))
  done
  printf '%s.rejected-%s\n' "${file}" "${n}"
}

# agent_mail::_materialize INDEX SEQ REPORT_JSON — Pattern B: write a validated
# report_json from a DONE packet to the lane's report file. An identical file is a
# replay only when fresh and valid; any other existing file is kept as .rejected-<seq>.
# Without the validator the report is kept as FILE.unverified (0600) for the lead.
# A numeric pending-envelope file is the older unvalidated-message quarantine.
# A validated publication also binds its sequence and exact canonical envelope.
# Corrupt state must not silently turn a pending publication into a file report.
agent_mail::_pending_publication_seq() {
  local lane="$1" marker="${_W_STATE}/pending-envelope-$1" seq
  if [[ ! -e "${marker}" ]]; then
    printf '0\n'
    return 0
  fi
  seq="$(jq -er '
    if type == "number" then
      if . >= 0 and . == floor then 0 else error("invalid quarantine") end
    elif type == "object" then
      if keys == ["event_id", "packet_sha256", "seq"]
        and (.seq | type) == "number" and .seq >= 1 and .seq == (.seq | floor)
        and (.event_id | type) == "string" and (.event_id | length) > 0
        and (.packet_sha256 | type) == "string"
        and (.packet_sha256 | test("^[0-9a-f]{64}$"))
      then .seq else error("invalid publication") end
    else error("invalid pending envelope") end' "${marker}" 2>/dev/null)" || {
    printf 'WATCH-WARN %s reason=invalid_pending_publication\n' "${lane}" >&2
    return 1
  }
  printf '%s\n' "${seq}"
}

agent_mail::_materialize() {
  local i="$1" seq="$2" report="$3" file tmp state prior_seq slot problem
  # The packet caller tests our status, so errexit cannot protect these writes.
  file="$(agent_mail::_report_path "${i}")" || return
  if (($(agent_mail::_bytes "${report}") > AGENT_MAIL_REPORT_JSON_MAX)); then
    printf 'REPORT-INVALID %s reason=report_json_too_large seq=%s\n' "${_W_LANE[i]}" "${seq}"
    return 0
  fi
  if ! agent_mail::_validator_ok; then
    ( umask 077 && printf '%s\n' "${report}" | jq . >"${file}.unverified" ) || true
    printf 'REPORT-INVALID %s reason=validator_unavailable seq=%s kept=%s\n' "${_W_LANE[i]}" "${seq}" "${file##*/}.unverified"
    return 69
  fi
  tmp="$(mktemp "${_W_DIR}/.report.XXXXXX")" || return 1
  printf '%s\n' "${report}" | jq . >"${tmp}" || {
    rm -f -- "${tmp}"
    return 1
  }
  if ! agent_mail::_schema_valid "${tmp}" "$(jq -r '.schema // ""' "${tmp}")"; then
    if ((${_AGENT_MAIL_SCHEMA_RC} == 69)); then
      chmod 600 "${tmp}" || return 1
      mv -f -- "${tmp}" "${file}.unverified" || return 1
      printf 'REPORT-INVALID %s reason=validator_unavailable seq=%s kept=%s\n' "${_W_LANE[i]}" "${seq}" "${file##*/}.unverified"
      return 69
    fi
    rm -f -- "${tmp}"
    printf 'REPORT-INVALID %s reason=report_json_invalid seq=%s %s\n' "${_W_LANE[i]}" "${seq}" "${_AGENT_MAIL_SCHEMA_ERR}"
    return 0
  fi
  # Refuse a Markdown escape here too, before any file is written or replaced:
  # the report check would reject the written file and strand the lane.
  problem="$(agent_mail::_escape_path "${tmp}")"
  if [[ -n "${problem}" ]]; then
    rm -f -- "${tmp}"
    printf 'REPORT-INVALID %s reason=markdown_escape seq=%s path=%s\n' "${_W_LANE[i]}" "${seq}" "${problem}"
    return 0
  fi
  problem="$(agent_mail::_report_problem "${report}" "${_W_LANE[i]}" "${_W_ROUND}" "${_W_NONCE[i]}")"
  if [[ -n "${problem}" ]]; then
    rm -f -- "${tmp}"
    printf 'REPORT-INVALID %s reason=report_json_invalid seq=%s detail=%s\n' "${_W_LANE[i]}" "${seq}" "${problem// /_}"
    return 0
  fi
  if [[ -f "${file}" ]]; then
    state="$(agent_mail::_report_state "${i}" "${file}")"
    prior_seq="$(cat -- "${_W_STATE}/file-seq-${_W_LANE[i]}" 2>/dev/null)" || prior_seq=""
    if cmp -s -- "${tmp}" "${file}" && [[ "${state}" == ok* ]] \
      && { [[ -z "${prior_seq}" ]] || ((prior_seq >= seq)); }; then
      rm -f -- "${tmp}"
      printf '%s\n' "${seq}" | agent_mail::_write_atomic "${_W_STATE}/file-seq-${_W_LANE[i]}" || return
      return 0
    fi
    slot="$(agent_mail::_rejected_slot "${file}" "${prior_seq:-1}")" || return
    mv -f -- "${file}" "${slot}" || return
    printf 'REPORT-REPLACED %s previous=%s seq=%s\n' "${_W_LANE[i]}" "${slot##*/}" "${seq}"
  fi
  chmod 600 "${tmp}" || return
  mv -f -- "${tmp}" "${file}" || return
  printf '%s\n' "${seq}" | agent_mail::_write_atomic "${_W_STATE}/file-seq-${_W_LANE[i]}" || return
}

# agent_mail::_reject_pending_envelope LANE MESSAGE_ID — retire only this rejected quarantine.
agent_mail::_reject_pending_envelope() {
  local lane="$1" message_id="$2" i marker pending file rejected
  [[ "${message_id}" =~ ^[0-9]+$ ]] || return 0
  i="$(agent_mail::_lane_index "${lane}")"
  ((i >= 0)) || return 0
  marker="${_W_STATE}/pending-envelope-${lane}"
  [[ -f "${marker}" ]] || return 0
  pending="$(cat -- "${marker}")" || return 1
  # JSON publication guards and another delivery's numeric marker stay held.
  [[ "${pending}" == "${message_id}" ]] || return 0
  file="$(agent_mail::_report_path "${i}")"
  if [[ -e "${file}.unverified" ]]; then
    # File-only recovery must never promote bytes from a rejected envelope.
    # Reserve a private destination so rejected evidence is retained on retry.
    rejected="$(mktemp "${file}.rejected-envelope-${message_id}.XXXXXX")" || return 1
    if ! mv -f -- "${file}.unverified" "${rejected}"; then
      rm -f -- "${rejected}"
      return 1
    fi
  fi
  rm -f -- "${marker}" || return 1
}

# agent_mail::_handle_packet PACKET_JSON MESSAGE_ID [SENDER] — process one lifecycle packet.
agent_mail::_handle_packet() {
  local packet="$1" message_id="$2" sender="${3:-}" lane event seq event_id expected i direction max report_json mismatch rc stage
  local pending_seq published_seq packet_hash inline_report
  # The lead's inbox holds every swarm and round it ever led. A packet of
  # another swarm, or of another round of this one, is not this round's
  # traffic: skip it silently. Only this round's packets can be invalid.
  if printf '%s\n' "${packet}" | jq -e --arg s "${_W_SWARM}" --argjson r "${_W_ROUND}" \
    '((.swarm | type) == "string" and (.swarm | test("^[^:\\s]+$")) and .swarm != $s)
      or ((.round | type) == "number" and .round >= 1 and .round == (.round | floor) and .round != $r)' >/dev/null 2>&1; then
    return 0
  fi
  # Validate the strict envelope and embedded report before computing an
  # assignment ID, acknowledging a lane, or advancing any DONE sequence.
  lane="$(printf '%s\n' "${packet}" | jq -r '.lane | if type == "string" and test("^[A-Za-z0-9._-]{1,128}$") then . else "unknown" end')"
  event="$(printf '%s\n' "${packet}" | jq -r '.event // ""')"
  seq="$(printf '%s\n' "${packet}" | jq -r '.seq | if type == "number" and . >= 1 and . == floor then . else 0 end')"
  stage=envelope
  rc=0
  printf '%s\n' "${packet}" >"${_AGENT_MAIL_TMP}/packet.json" || return 1
  if ! agent_mail::_validator_ok; then
    rc=69
  elif agent_mail::_schema_valid "${_AGENT_MAIL_TMP}/packet.json" ntm-swarm-event/v1; then
    if [[ "${event}" == DONE ]] && printf '%s\n' "${packet}" | jq -e '.fields | has("report_json")' >/dev/null; then
      stage=report
      report_json="$(printf '%s\n' "${packet}" | jq -c '.fields.report_json')" || return 1
      printf '%s\n' "${report_json}" >"${_AGENT_MAIL_TMP}/packet-report.json" || return 1
      if (($(agent_mail::_bytes "${report_json}") > AGENT_MAIL_REPORT_JSON_MAX)); then
        _AGENT_MAIL_SCHEMA_ERR='path=$.fields.report_json kind=too_large'
        rc=65
      elif agent_mail::_schema_valid "${_AGENT_MAIL_TMP}/packet-report.json" \
        "$(printf '%s\n' "${packet}" | jq -r '.fields.schema')"; then
        mismatch="$(agent_mail::_escape_path "${_AGENT_MAIL_TMP}/packet-report.json")"
        if [[ -n "${mismatch}" ]]; then
          _AGENT_MAIL_SCHEMA_ERR="path=${mismatch} kind=markdown_escape"
          rc=65
        else
          mismatch="$(agent_mail::_report_problem "${report_json}" "${lane}" \
            "$(printf '%s\n' "${packet}" | jq -r '.round')" "$(printf '%s\n' "${packet}" | jq -r '.nonce')")"
          if [[ -n "${mismatch}" ]] || ! printf '%s\n' "${packet}" | jq -e '
            .fields as $f | $f.report_json as $r
            | (if $r.schema == "art-swarm-impl-review/v1" then $f.verdict == $r.verdict
               else $f.status == $r.status end)' >/dev/null; then
            _AGENT_MAIL_SCHEMA_ERR='path=$.fields.report_json kind=identity_or_outcome_mismatch'
            rc=65
          fi
        fi
      else
        rc="${_AGENT_MAIL_SCHEMA_RC}"
      fi
    fi
  else
    rc="${_AGENT_MAIL_SCHEMA_RC}"
  fi
  if ((rc == 69)); then
    # Keep the original packet and do not consume its mailbox cursor/dedupe
    # key. A later tick/restart can validate the same delivery after repair.
    local quarantine="${_W_STATE}/unverified-message-${message_id}.json"
    [[ "${message_id}" =~ ^[0-9]+$ ]] || quarantine="${_W_STATE}/unverified-packet.json"
    (umask 077 && printf '%s\n' "${packet}" >"${quarantine}") || return 1
    printf 'EVENT-UNVERIFIED %s reason=validator_unavailable message_id=%s\n' "${lane}" "${message_id}"
    i="$(agent_mail::_lane_index "${lane}")"
    if ((i >= 0)) && [[ "${event}" == DONE ]] \
      && printf '%s\n' "${packet}" | jq -e '.fields.report_json | type == "object"' >/dev/null 2>&1; then
      local unverified_report
      unverified_report="$(agent_mail::_report_path "${i}")"
      # Do not replace a validated publication's sequence/hash guard during a
      # later validator outage. Both marker forms block file-only recovery.
      if [[ ! -e "${_W_STATE}/pending-envelope-${lane}" ]]; then
        printf '%s\n' "${message_id}" | agent_mail::_write_atomic "${_W_STATE}/pending-envelope-${lane}" || return 1
      fi
      # A later outage must not replace another delivery's quarantined report.
      if [[ "$(cat -- "${_W_STATE}/pending-envelope-${lane}")" == "${message_id}" \
        && ! -e "${unverified_report}.unverified" ]]; then
        (umask 077 && printf '%s\n' "${packet}" | jq '.fields.report_json' >"${unverified_report}.unverified") || return 1
      fi
      printf 'REPORT-INVALID %s reason=validator_unavailable seq=%s kept=%s message_id=%s\n' \
        "${lane}" "${seq}" "${unverified_report##*/}.unverified" "${message_id}"
    fi
    return 69
  elif ((rc != 0)); then
    if [[ "${stage}" == report ]]; then
      if [[ "${_AGENT_MAIL_SCHEMA_ERR}" == *'kind=markdown_escape' ]]; then
        printf 'REPORT-INVALID %s reason=markdown_escape seq=%s %s message_id=%s\n' \
          "${lane}" "${seq}" "${_AGENT_MAIL_SCHEMA_ERR}" "${message_id}"
      else
        printf 'REPORT-INVALID %s reason=report_json_invalid seq=%s %s message_id=%s\n' \
          "${lane}" "${seq}" "${_AGENT_MAIL_SCHEMA_ERR}" "${message_id}"
      fi
    else
      printf 'EVENT-INVALID %s reason=envelope %s message_id=%s\n' \
        "${lane}" "${_AGENT_MAIL_SCHEMA_ERR}" "${message_id}"
    fi
    agent_mail::_reject_pending_envelope "${lane}" "${message_id}" || return 1
    if [[ "${event}" == NACK ]] && agent_mail::_nack_assignment_authenticated "${packet}" "${sender}"; then
      agent_mail::_record_nack_or_halt "${lane}" "${message_id}" "malformed_envelope" || return $?
    fi
    return 0
  fi
  event_id="$(printf '%s\n' "${packet}" | jq -r '.event_id')"
  i="$(agent_mail::_lane_index "${lane}")"
  if ((i < 0)); then
    printf 'EVENT-INVALID %s reason=unknown_lane path=$.lane message_id=%s\n' "${lane}" "${message_id}"
    return 0
  fi
  direction="$(printf '%s\n' "${packet}" | jq -r '.fields.direction // ""')"
  expected="${_W_SWARM}:r${_W_ROUND}:${lane}:${_W_NONCE[i]}:${event}:"
  [[ "${event}" == NACK ]] && expected+="${direction}:"
  expected+="${seq}"
  mismatch="$(printf '%s\n' "${packet}" | jq -r --arg s "${_W_SWARM}" --argjson r "${_W_ROUND}" \
    --arg n "${_W_NONCE[i]}" 'if .swarm != $s then "swarm" elif .round != $r then "round"
      elif .nonce != $n then "nonce" elif (.seq | type) != "number" or .seq < 1 then "seq" else "" end')"
  if [[ -n "${mismatch}" || "${event_id}" != "${expected}" ]]; then
    printf 'EVENT-INVALID %s reason=assignment_mismatch path=$.%s message_id=%s\n' "${lane}" "${mismatch:-event_id}" "${message_id}"
    agent_mail::_reject_pending_envelope "${lane}" "${message_id}" || return 1
    return 0
  fi
  if [[ "${event}" == NACK ]] && ! agent_mail::_nack_sender_authorized "${i}" "${direction}" "${sender}"; then
    printf 'EVENT-INVALID %s reason=sender_mismatch path=$.sender message_id=%s\n' "${lane}" "${message_id}"
    agent_mail::_reject_pending_envelope "${lane}" "${message_id}" || return 1
    return 0
  fi
  local fields_err="" bad_field=""
  fields_err="$(jq -nc --argjson p "${packet}" '$p | {event, fields}' | jq -r "$(agent_mail::_fields_filter)")"
  if [[ -n "${fields_err}" ]]; then
    if [[ "${fields_err}" =~ field[[:space:]]+([A-Za-z_][A-Za-z0-9_]*) ]]; then
      bad_field="${BASH_REMATCH[1]}"
    fi
    printf 'EVENT-INVALID %s reason=fields path=$.fields%s message_id=%s\n' \
      "${lane}" "${bad_field:+ field=${bad_field}}" "${message_id}"
    agent_mail::_reject_pending_envelope "${lane}" "${message_id}" || return 1
    if [[ "${event}" == NACK ]]; then
      agent_mail::_record_nack_or_halt "${lane}" "${message_id}" "malformed_fields" || return $?
    fi
    return 0
  fi
  if [[ "${event}" == NACK ]]; then
    agent_mail::_record_nack_or_halt "${lane}" "${message_id}" "${direction}" || return $?
  fi
  printf 'EVENT %s %s seq=%s id=%s\n' "${lane}" "${event}" "${seq}" "${event_id}"
  case "${event}" in
    # Lean profile: any valid packet from the lane proves it read the prompt,
    # so ACK is optional and a lane may go straight to DONE (marked below).
    ACK | STATUS | BLOCKED | CONTRACT | ISSUE) : >"${_W_STATE}/ack-${lane}" || return ;;
    NACK)
      if [[ "${direction}" == lane_to_lead ]]; then
        : >"${_W_STATE}/ack-${lane}" || return
      else
        # A lead_to_lane NACK reopens the lane until a DONE reaches next_done_seq.
        printf '%s\n' "${packet}" | jq -r '.fields.next_done_seq // empty' \
          | agent_mail::_write_atomic "${_W_STATE}/nack-${lane}" || return
        _W_DONE[i]=0
      fi
      ;;
    DONE)
      max="$(cat -- "${_W_STATE}/done-seq-${lane}" 2>/dev/null)" || max=0
      [[ "${max}" =~ ^[0-9]+$ ]] || max=0
      published_seq="$(cat -- "${_W_STATE}/file-seq-${lane}" 2>/dev/null)" || published_seq=0
      [[ "${published_seq}" =~ ^[0-9]+$ ]] || published_seq=0
      pending_seq="$(agent_mail::_pending_publication_seq "${lane}")" || return
      ((published_seq <= max)) || max="${published_seq}"
      ((pending_seq <= max)) || max="${pending_seq}"
      if ((seq < max)); then
        printf 'DONE-STALE-SEQ %s seq=%s max=%s\n' "${lane}" "${seq}" "${max}"
        agent_mail::_reject_pending_envelope "${lane}" "${message_id}" || return 1
        return 0
      fi
      packet_hash=""
      if ((pending_seq > 0)); then
        packet_hash="$(printf '%s\n' "${packet}" | jq -cS . | agent_mail::_sha256)" || return
        if ((seq != pending_seq)) || ! jq -e --arg id "${event_id}" --arg hash "${packet_hash}" \
          '.event_id == $id and .packet_sha256 == $hash' "${_W_STATE}/pending-envelope-${lane}" >/dev/null; then
          printf 'EVENT-PENDING %s reason=publication_in_progress seq=%s pending_seq=%s retry=original_envelope\n' \
            "${lane}" "${seq}" "${pending_seq}"
          return 75
        fi
      fi
      report_json="$(printf '%s\n' "${packet}" | jq -c '.fields.report_json // empty')"
      inline_report=0
      # A sentinel-report lane writes its own report; JSON never replaces it.
      if [[ -n "${report_json}" ]] && ! agent_mail::_is_sentinel "${i}"; then
        inline_report=1
        if ((pending_seq == 0)); then
          packet_hash="$(printf '%s\n' "${packet}" | jq -cS . | agent_mail::_sha256)" || return
          jq -nc --arg id "${event_id}" --arg hash "${packet_hash}" --argjson seq "${seq}" \
            '{event_id: $id, packet_sha256: $hash, seq: $seq}' \
            | agent_mail::_write_atomic "${_W_STATE}/pending-envelope-${lane}" || return
        fi
        # The durable guard precedes publication, including a validator outage
        # inside materialization. A previous completion cannot survive it.
        _W_DONE[i]=0
        agent_mail::_materialize "${i}" "${seq}" "${report_json}" || return
      fi
      : >"${_W_STATE}/ack-${lane}" || return
      printf '%s\n' "${seq}" | agent_mail::_write_atomic "${_W_STATE}/done-seq-${lane}" || return
      local done_verdict=""
      done_verdict="$(printf '%s\n' "${packet}" | jq -r '.fields.verdict // ""')"
      printf '%s %s\n' "${seq}" "${done_verdict}" | agent_mail::_write_atomic "${_W_STATE}/done-verdict-${lane}" || return
      if ((inline_report)); then
        rm -f -- "$(agent_mail::_report_path "${i}").unverified" || return 1
        rm -f -- "${_W_STATE}/pending-envelope-${lane}" || return 1
      fi
      if ((seq > max)); then
        _W_DONE[i]=0
      fi
      ;;
  esac
  if printf '%s\n' "${packet}" | jq -e '.event == "BLOCKED" or .event == "CONTRACT"
      or (.event == "NACK" and .fields.direction == "lead_to_lane")' >/dev/null; then
    printf '%s %s %s %s\n' "${message_id}" "$(agent_mail::_epoch)" "${lane}" "${event_id}" >>"${_W_STATE}/ack-required" || return
  fi
}

# agent_mail::_fetch_message_body MESSAGE_ID — fetch a delivery body with
# bounded retries and backoff (R1-AM-2). Prints non-empty body on success and
# leaves the fetched message JSON in ${_AGENT_MAIL_TMP}/am.out.
agent_mail::_fetch_message_body() {
  local message_id="$1" attempt=1 max_attempts="${AGENT_MAIL_BODY_FETCH_ATTEMPTS}"
  local body="" delay=""
  local -a delays=()
  IFS=' ' read -r -a delays <<<"${AGENT_MAIL_BODY_RETRY_DELAYS:-0.1 0.2}"
  [[ "${message_id}" =~ ^[0-9]+$ ]] || return 1
  while ((attempt <= max_attempts)); do
    if agent_mail::_am robot message "${message_id}" --project "${_W_PROJECT}" --agent "${_W_AGENT}" --json; then
      body="$(agent_mail::_am_json | jq -r '(.body_md // .body // (.message? | objects | (.body_md // .body))) // empty' \
        2>/dev/null)" || body=""
      if [[ -n "${body}" ]]; then
        printf '%s\n' "${body}"
        return 0
      fi
    fi
    if ((attempt < max_attempts)); then
      delay="${delays[attempt - 1]:-0.2}"
      if [[ "${delay}" != "0" ]]; then
        sleep "${delay}" 2>/dev/null || sleep 1
      fi
    fi
    attempt=$((attempt + 1))
  done
  return 1
}

# agent_mail::_gap_high_water FILE — extract numeric high_water=N from a
# gap-pending or body-quarantine-blocked state file, or print empty.
agent_mail::_gap_high_water() {
  local file="$1" content word val=""
  [[ -f "${file}" ]] || return 0
  content="$(cat -- "${file}" 2>/dev/null)" || return 0
  for word in ${content}; do
    case "${word}" in
      high_water=*)
        val="${word#high_water=}"
        if [[ "${val}" =~ ^[0-9]+$ ]]; then
          printf '%s\n' "${val}"
        fi
        return 0
        ;;
    esac
  done
  return 0
}

# agent_mail::_quarantine_body MESSAGE_ID CURSOR — durably record a persistent
# body-fetch failure in quarantined-bodies (R1-AM-2).
agent_mail::_quarantine_body() {
  local message_id="$1" event_cursor="$2" qfile="${_W_STATE}/quarantined-bodies"
  local entry="${message_id} ${event_cursor}" existing=""
  if [[ -f "${qfile}" ]] && grep -qxF -- "${entry}" "${qfile}" 2>/dev/null; then
    return 0
  fi
  if [[ -f "${qfile}" ]]; then
    existing="$(cat -- "${qfile}" 2>/dev/null)" || existing=""
  fi
  {
    [[ -n "${existing}" ]] && printf '%s\n' "${existing}"
    printf '%s\n' "${entry}"
  } | agent_mail::_write_atomic "${qfile}" || return 1
  chmod 600 "${qfile}" 2>/dev/null || :
}

# agent_mail::_quarantine_is_permanent MESSAGE_ID CURSOR — true if this delivery
# already exhausted bounded quarantine retries and was permanently skipped.
agent_mail::_quarantine_is_permanent() {
  local entry="$1 $2" pfile="${_W_STATE}/quarantined-permanent"
  [[ -f "${pfile}" ]] && grep -qxF -- "${entry}" "${pfile}" 2>/dev/null
}

# agent_mail::_quarantine_bump MESSAGE_ID CURSOR — record in quarantined-bodies,
# increment per-entry tick count in quarantined-counts, and print new count.
agent_mail::_quarantine_bump() {
  local message_id="$1" event_cursor="$2"
  local cfile="${_W_STATE}/quarantined-counts"
  local line mid cur cnt found=0 new_cnt=1 out=""
  agent_mail::_quarantine_body "${message_id}" "${event_cursor}" || return 1
  if [[ -f "${cfile}" ]]; then
    while IFS=' ' read -r mid cur cnt; do
      [[ -n "${mid}" ]] || continue
      if [[ "${mid}" == "${message_id}" && "${cur}" == "${event_cursor}" ]]; then
        [[ "${cnt}" =~ ^[0-9]+$ ]] || cnt=0
        new_cnt=$((10#${cnt} + 1))
        out+="${mid} ${cur} ${new_cnt}"$'\n'
        found=1
      else
        out+="${mid} ${cur} ${cnt}"$'\n'
      fi
    done <"${cfile}"
  fi
  if ((found == 0)); then
    out+="${message_id} ${event_cursor} 1"$'\n'
  fi
  printf '%s' "${out}" | agent_mail::_write_atomic "${cfile}" || return 1
  chmod 600 "${cfile}" 2>/dev/null || :
  printf '%s\n' "${new_cnt}"
}

# agent_mail::_quarantine_mark_permanent MESSAGE_ID CURSOR — durably mark a body
# delivery as exhausted and persist body-quarantine-blocked with high_water.
agent_mail::_quarantine_mark_permanent() {
  local message_id="$1" event_cursor="$2"
  local pfile="${_W_STATE}/quarantined-permanent" bfile="${_W_STATE}/body-quarantine-blocked"
  local entry="${message_id} ${event_cursor}" existing="" prev_hw="" hw="${event_cursor}"
  if ! { [[ -f "${pfile}" ]] && grep -qxF -- "${entry}" "${pfile}" 2>/dev/null; }; then
    if [[ -f "${pfile}" ]]; then
      existing="$(cat -- "${pfile}" 2>/dev/null)" || existing=""
    fi
    {
      [[ -n "${existing}" ]] && printf '%s\n' "${existing}"
      printf '%s\n' "${entry}"
    } | agent_mail::_write_atomic "${pfile}" || return 1
    chmod 600 "${pfile}" 2>/dev/null || :
  fi
  prev_hw="$(agent_mail::_gap_high_water "${bfile}")"
  if [[ ! "${hw}" =~ ^[0-9]+$ ]]; then
    hw="${prev_hw:-unknown}"
  elif [[ "${prev_hw}" =~ ^[0-9]+$ ]] && ((10#${prev_hw} > 10#${hw})); then
    hw="${prev_hw}"
  fi
  printf 'message_id=%s cursor=%s high_water=%s ts=%s\n' \
    "${message_id}" "${event_cursor}" "${hw}" "$(agent_mail::_now)" \
    | agent_mail::_write_atomic "${bfile}" || return 1
  chmod 600 "${bfile}" 2>/dev/null || :
}

# agent_mail::_quarantine_clear_entry MESSAGE_ID CURSOR — clean transient
# quarantine markers when a previously unavailable body recovers cleanly.
agent_mail::_quarantine_clear_entry() {
  local message_id="$1" event_cursor="$2"
  local qfile="${_W_STATE}/quarantined-bodies" cfile="${_W_STATE}/quarantined-counts"
  local entry="${message_id} ${event_cursor}" mid cur cnt out=""
  if [[ -f "${qfile}" ]] && grep -qxF -- "${entry}" "${qfile}" 2>/dev/null; then
    out="$(grep -vxF -- "${entry}" "${qfile}" 2>/dev/null || true)"
    if [[ -n "${out}" ]]; then
      printf '%s\n' "${out}" | agent_mail::_write_atomic "${qfile}" || :
    else
      rm -f -- "${qfile}"
    fi
  fi
  if [[ -f "${cfile}" ]]; then
    out=""
    while IFS=' ' read -r mid cur cnt; do
      [[ -n "${mid}" ]] || continue
      if [[ "${mid}" == "${message_id}" && "${cur}" == "${event_cursor}" ]]; then
        continue
      fi
      out+="${mid} ${cur} ${cnt}"$'\n'
    done <"${cfile}"
    if [[ -n "${out}" ]]; then
      printf '%s' "${out}" | agent_mail::_write_atomic "${cfile}" || :
    else
      rm -f -- "${cfile}"
    fi
  fi
}

# agent_mail::_poll_mail — read new delivery events, resolve bodies by message_id
# with 3x retry + bounded quarantine (R1-AM-2 / M-08), dedupe per recipient,
# never pin cursor forever past 100 events, and never silently jump an expired
# cursor to tail (R1-AM-1).
agent_mail::_poll_mail() {
  local cursor="" rc reply next has_more event message_id event_cursor body key packet hw oldest pages=0
  local i pending_seq safe_cursor body_held events_lines q_ticks q_max
  q_max="${AGENT_MAIL_QUARANTINE_MAX_TICKS:-3}"
  [[ "${q_max}" =~ ^[1-9][0-9]*$ ]] || q_max=3
  _W_BODY_HELD=0
  if [[ -f "${_W_CURSOR}" ]]; then
    cursor="$(cat -- "${_W_CURSOR}")" || return 1
    if [[ -n "${cursor}" && ! "${cursor}" =~ ^[0-9]+$ ]]; then
      agent_mail::_die "${AGENT_MAIL_EX_INVALID}" "corrupt cursor file: ${_W_CURSOR}"
    fi
  fi
  while :; do
    # The server requires an integer: an omitted --after reaches it as null.
    local -a argv=(inbox-events --project "${_W_PROJECT}" --agent "${_W_AGENT}" --limit 100 --json --after "${cursor:-0}")
    rc=0
    agent_mail::_am "${argv[@]}" || rc=$?
    if ((rc == 124)); then
      printf 'WATCH-WARN mail reason=am_timeout\n'
      return 0
    fi
    if ((rc != 0)) || ! reply="$(agent_mail::_am_json)" || printf '%s\n' "${reply}" | jq -e '.error? // empty' >/dev/null 2>&1; then
      # R1-AM-1: CURSOR_EXPIRED / CURSOR_AHEAD never jump the cursor to tail
      # with exit 0. Query high-water metadata (still via --after 0 --limit 1),
      # persist gap-pending, and let cmd_watch reconcile reports or fail closed (6).
      if grep -qE 'CURSOR_EXPIRED|CURSOR_AHEAD' "${_AGENT_MAIL_TMP}/am.out" "${_AGENT_MAIL_TMP}/am.err" 2>/dev/null; then
        oldest="unknown"
        next="unknown"
        if agent_mail::_am inbox-events --project "${_W_PROJECT}" --agent "${_W_AGENT}" --after 0 --limit 1 --json \
          && hw="$(agent_mail::_am_json)"; then
          oldest="$(printf '%s\n' "${hw}" | jq -er '(.oldest_available_cursor // 0) | select(type == "number" and . >= 0 and . == floor)' 2>/dev/null)" || oldest="unknown"
          next="$(printf '%s\n' "${hw}" | jq -er '(.tail_cursor // .next_cursor // 0) | select(type == "number" and . >= 0 and . == floor)' 2>/dev/null)" || next="unknown"
        fi
        _W_GAP_PENDING=1
        printf 'prev_cursor=%s oldest_available=%s high_water=%s ts=%s\n' \
          "${cursor:-none}" "${oldest}" "${next}" "$(agent_mail::_now)" \
          | agent_mail::_write_atomic "${_W_STATE}/gap-pending" || return 1
        chmod 600 "${_W_STATE}/gap-pending" 2>/dev/null || :
        printf 'CURSOR-GAP prev_cursor=%s oldest_available=%s high_water=%s status=gap_pending\n' \
          "${cursor:-none}" "${oldest}" "${next}"
        return 0
      fi
      # Print it once per outage, not on every tick; WATCH-INFO marks the recovery.
      if [[ "${_W_MAIL_FAILED}" != 1 ]]; then
        _W_MAIL_FAILED=1
        printf 'WATCH-WARN mail reason=am_failed\n'
      fi
      return 0
    fi
    if ! printf '%s\n' "${reply}" | jq -e 'type == "object" and ((.events // []) | type) == "array"' >/dev/null 2>&1; then
      printf 'WATCH-WARN mail reason=am_invalid_json\n'
      return 0
    fi
    if [[ "${_W_MAIL_FAILED}" == 1 ]]; then
      _W_MAIL_FAILED=0
      printf 'WATCH-INFO mail reason=am_recovered\n'
    fi
    safe_cursor="${cursor:-0}"
    body_held=0
    events_lines="$(printf '%s\n' "${reply}" | jq -c '.events[]?')" || return 1
    while IFS= read -r event; do
      [[ -n "${event}" ]] || continue
      message_id="$(printf '%s\n' "${event}" | jq -r '.message_id // .id // ""')"
      event_cursor="$(printf '%s\n' "${event}" | jq -r '.cursor // ""')"
      if [[ -n "${event_cursor}" && ! "${event_cursor}" =~ ^[0-9]+$ ]]; then
        _W_BODY_BLOCKED=1
        agent_mail::_quarantine_mark_permanent "${message_id:-unknown}" "${event_cursor:-unknown}" || return 1
        printf 'WATCH-WARN mail reason=invalid_event_cursor message_id=%s\n' "${message_id:-unknown}"
        continue
      fi
      if agent_mail::_quarantine_is_permanent "${message_id:-unknown}" "${event_cursor:-unknown}"; then
        _W_BODY_BLOCKED=1
        if ((body_held == 0)) && [[ "${event_cursor}" =~ ^[0-9]+$ ]]; then
          safe_cursor="${event_cursor}"
        fi
        continue
      fi
      body=""
      if ! body="$(agent_mail::_fetch_message_body "${message_id}")"; then
        q_ticks="$(agent_mail::_quarantine_bump "${message_id:-unknown}" "${event_cursor:-unknown}")" || return 1
        if ((q_ticks >= q_max)); then
          agent_mail::_quarantine_mark_permanent "${message_id:-unknown}" "${event_cursor:-unknown}" || return 1
          _W_BODY_BLOCKED=1
          printf 'BODY-QUARANTINED message_id=%s cursor=%s retries=%s ticks=%s status=quarantine_exhausted\n' \
            "${message_id:-unknown}" "${event_cursor}" "${AGENT_MAIL_BODY_FETCH_ATTEMPTS}" "${q_ticks}"
          if ((body_held == 0)) && [[ "${event_cursor}" =~ ^[0-9]+$ ]]; then
            safe_cursor="${event_cursor}"
          fi
        else
          body_held=1
          _W_BODY_HELD=1
          printf 'CURSOR-GAP reason=body_unavailable message_id=%s cursor=%s\n' "${message_id:-unknown}" "${event_cursor}"
          printf 'BODY-QUARANTINED message_id=%s cursor=%s retries=%s\n' \
            "${message_id:-unknown}" "${event_cursor}" "${AGENT_MAIL_BODY_FETCH_ATTEMPTS}"
        fi
        continue
      fi
      agent_mail::_quarantine_clear_entry "${message_id:-unknown}" "${event_cursor:-unknown}"
      key="$(jq -nr --arg b "${body}" --arg id "${message_id}" \
        "$(agent_mail::_dedupe_filter)"' {body_md: $b, id: $id} | dedupe_key')"
      if [[ -f "${_W_STATE}/processed-events" ]] && grep -qxF -- "${key}" "${_W_STATE}/processed-events"; then
        if ((body_held == 0)) && [[ "${event_cursor}" =~ ^[0-9]+$ ]]; then
          safe_cursor="${event_cursor}"
        fi
        continue
      fi
      packet="$(jq -nc --arg b "${body}" 'try ($b | fromjson | select(type == "object" and .schema == "ntm-swarm-event/v1")) catch empty')"
      if [[ -n "${packet}" ]]; then
        local msg_sender=""
        msg_sender="$(agent_mail::_am_json | jq -r '
          (.from | strings)
          // (.from_agent | strings)
          // (.sender_name | strings)
          // (.sender | strings)
          // (.sender? | objects | ((.name | strings) // (.agent_name | strings) // (.sender_name | strings)))
          // (.message? | objects | (
              (.from | strings)
              // (.from_agent | strings)
              // (.sender_name | strings)
              // (.sender | strings)
              // (.sender? | objects | ((.name | strings) // (.agent_name | strings) // (.sender_name | strings)))
            ))
          // ""' 2>/dev/null)" || msg_sender=""
        if [[ -z "${msg_sender}" ]]; then
          msg_sender="$(printf '%s\n' "${event}" | jq -r '(.from | strings) // (.from_agent | strings) // (.sender_name | strings) // (.sender | strings) // ""' 2>/dev/null)" || msg_sender=""
        fi
        if agent_mail::_handle_packet "${packet}" "${message_id}" "${msg_sender}"; then
          :
        else
          rc=$?
          # Leave this batch's cursor unchanged and this delivery unprocessed
          # when schema validation is temporarily unavailable.
          ((rc == 69)) && return 0
          return "${rc}"
        fi
      elif [[ "${body}" == *'"schema":"ntm-swarm-event/v1"'* || "${body}" == *'"schema": "ntm-swarm-event/v1"'* ]]; then
        # A packet whose JSON does not parse (for example a raw line break in a
        # string) is this protocol's traffic, not general mail: name it, unless
        # its swarm or round fields show another swarm or an earlier round (the
        # lead's inbox holds every swarm it led).
        local bad_lane="unknown" bad_swarm="" bad_round=""
        [[ "${body}" =~ \"lane\":[[:space:]]*\"([A-Za-z0-9._-]+)\" ]] && bad_lane="${BASH_REMATCH[1]}"
        [[ "${body}" =~ \"swarm\":[[:space:]]*\"([A-Za-z0-9._-]+)\" ]] && bad_swarm="${BASH_REMATCH[1]}"
        [[ "${body}" =~ \"round\":[[:space:]]*([0-9]+) ]] && bad_round="${BASH_REMATCH[1]}"
        if [[ (-n "${bad_swarm}" && "${bad_swarm}" != "${_W_SWARM}") \
          || (-n "${bad_round}" && "${bad_round}" -ne "${_W_ROUND}") ]]; then
          :
        else
          printf 'EVENT-INVALID %s reason=json message_id=%s\n' "${bad_lane}" "${message_id}"
        fi
      elif [[ ! "${body}" =~ ^[A-Za-z][A-Za-z0-9_-]*\ requests\ permission\ to\ contact\  ]]; then
        # The server's contact-request notice (one per link or first send) is
        # not lane traffic, so it prints nothing.
        printf 'MAIL message_id=%s key=%s\n' "${message_id}" "${key}"
      fi
      printf '%s\n' "${key}" >>"${_W_STATE}/processed-events" || return
      if ((body_held == 0)) && [[ "${event_cursor}" =~ ^[0-9]+$ ]]; then
        safe_cursor="${event_cursor}"
      fi
    done <<<"${events_lines}"
    # A body gap must not advance past the original validated delivery while
    # its publication is incomplete. Unrelated processed keys remain deduped.
    for ((i = 0; i < ${#_W_LANE[@]}; i++)); do
      pending_seq="$(agent_mail::_pending_publication_seq "${_W_LANE[i]}")" || return
      ((pending_seq == 0)) || return 0
    done
    # R1-AM-2: never advance cursor past an unreadable body; advance only to
    # the highest contiguous cursor strictly before the first failed message_id.
    if ((body_held == 1)); then
      if [[ "${safe_cursor}" =~ ^[0-9]+$ ]] && ((10#${safe_cursor} > 10#${cursor:-0})); then
        cursor="${safe_cursor}"
        printf '%s\n' "${cursor}" | agent_mail::_write_atomic "${_W_CURSOR}" || return
      fi
      break
    fi
    next="$(printf '%s\n' "${reply}" | jq -er '.next_cursor | select(type == "number" and . >= 0 and . == floor)' 2>/dev/null)" || next=""
    if [[ "${next}" =~ ^[0-9]+$ ]]; then
      cursor="${next}"
      printf '%s\n' "${cursor}" | agent_mail::_write_atomic "${_W_CURSOR}" || return
    fi
    has_more="$(printf '%s\n' "${reply}" | jq -r '.has_more // false')"
    pages=$((pages + 1))
    [[ "${has_more}" == true && "${pages}" -lt 50 ]] || break
  done
}

# agent_mail::_check_acks — ACK-TIMEOUT for lanes without ACK and for unacknowledged ack_required packets.
agent_mail::_check_acks() {
  local i now line message_id at lane event_id text
  now="$(agent_mail::_epoch)"
  for ((i = 0; i < ${#_W_LANE[@]}; i++)); do
    [[ -n "${_W_TS[i]}" && "${_W_DONE[i]}" == 0 ]] || continue
    # A mail=none lane sends no packet, so no first packet can be overdue.
    [[ "${_W_MAIL[i]}" == 1 ]] || continue
    ((now - _W_TS[i] > AGENT_MAIL_ACK_DEADLINE)) || continue
    [[ ! -e "${_W_STATE}/ack-${_W_LANE[i]}" ]] || continue
    # Lean profile: lanes need not ACK, so a pane still working on the prompt
    # is not overdue. Check again on the next tick.
    if ((_W_PANES)); then
      # An unreadable pane is unknown, not idle: wait for a readable tail, and
      # only after three deadlines report the lane anyway.
      if ! text="$(agent_mail::_pane_text "${i}")"; then
        ((now - _W_TS[i] > 3 * AGENT_MAIL_ACK_DEADLINE)) || continue
      elif printf '%s\n' "${text}" | grep -v '^[[:space:]]*$' | tail -n 15 | grep -qE "${AGENT_MAIL_WORKING_RE}"; then
        continue
      fi
    fi
    agent_mail::_once "ack-timeout ${_W_LANE[i]}" && printf 'ACK-TIMEOUT %s\n' "${_W_LANE[i]}"
  done
  [[ -f "${_W_STATE}/ack-required" ]] || return 0
  local server_acks="" server_read=0
  while read -r message_id at lane event_id; do
    [[ -n "${message_id}" ]] || continue
    if [[ -f "${_W_ACKED}" ]] && grep -qxF -- "${message_id}" "${_W_ACKED}"; then
      continue
    fi
    ((now - at > AGENT_MAIL_ACK_REQUIRED_DEADLINE)) || continue
    # An ack made with the MCP acknowledge_message tool is not in the local
    # list: ask the server once per tick before calling the packet overdue.
    # am list-acks prints ID FROM SUBJECT STATUS CREATED; STATUS is pending
    # until the recipient acknowledges.
    if ((server_read == 0)); then
      server_read=1
      if agent_mail::_am list-acks --project "${_W_PROJECT}" --agent "${_W_AGENT}" --limit 200; then
        server_acks="$(awk 'NR > 1 && $1 ~ /^[0-9]+$/ && $(NF-1) != "pending" {print $1}' "${_AGENT_MAIL_TMP}/am.out")"
      fi
    fi
    if [[ -n "${server_acks}" ]] && grep -qxF -- "${message_id}" <<<"${server_acks}"; then
      continue
    fi
    if agent_mail::_once "ack-timeout ${event_id}"; then
      printf 'ACK-TIMEOUT %s %s\n' "${lane}" "${event_id}"
    fi
  done <"${_W_STATE}/ack-required"
}

# agent_mail::_tmux_panes — this tick's "pane_id<TAB>session<TAB>command" listing of
# every tmux pane, read once per tick into _W_TMUX. Returns 1 when tmux cannot list
# (no tmux, no server): pane liveness is then unknown, never "gone".
agent_mail::_tmux_panes() {
  if [[ "${_W_TMUX_TICK}" != "${_W_TICK}" ]]; then
    _W_TMUX_TICK="${_W_TICK}"
    _W_TMUX_OK=0
    _W_TMUX=""
    # A running server always lists a pane, so an empty listing proves nothing.
    if command -v tmux >/dev/null 2>&1 \
      && _W_TMUX="$(tmux list-panes -a -F $'#{pane_id}\t#{session_name}\t#{pane_current_command}' 2>/dev/null)" \
      && [[ -n "${_W_TMUX}" ]]; then
      _W_TMUX_OK=1
    fi
  fi
  ((_W_TMUX_OK))
}

# agent_mail::_pane_probe INDEX — read a lane's pane once per tick: _W_PTEXT[i] (the
# fresh tail text, empty when unreadable), _W_PREAD[i] (1 when the tail was read),
# and _W_PSTATE[i]: working, idle, rate-limited, error, exited (the pane is back at
# a shell: its CLI quit), gone (tmux lists no such pane in the lane's session), or
# unknown. Read-only.
agent_mail::_pane_probe() {
  local i="$1" pane="${_W_PANE[$1]}" session="${_W_ROW_SESSION[$1]:-${_W_SESSION}}" reply row id name command
  local -a config=()
  [[ "${_W_PTICK[i]:-}" != "${_W_TICK}" ]] || return 0
  _W_PTICK[i]="${_W_TICK}"
  _W_PTEXT[i]=""
  _W_PREAD[i]=0
  _W_PSTATE[i]=unknown
  ((_W_PANES)) && [[ -n "${session}" ]] || return 0
  if agent_mail::_tmux_panes; then
    row=""
    while read -r id name command; do
      if [[ "${id}" == "${pane}" ]]; then
        row="${name}"$'\t'"${command}"
        break
      fi
    done <<<"${_W_TMUX}"
    # A missing pane, or its id reused by another session, is gone.
    if [[ -z "${row}" || "${row%%$'\t'*}" != "${session}" ]]; then
      _W_PSTATE[i]=gone
      return 0
    fi
    if [[ "${row#*$'\t'}" =~ ${AGENT_MAIL_SHELL_RE} ]]; then
      _W_PSTATE[i]=exited
      return 0
    fi
  fi
  command -v ntm >/dev/null 2>&1 || return 0
  [[ -n "${_W_CONFIG}" ]] && config=(--config "${_W_CONFIG}")
  reply="$(AGENT_MAIL_URL="disabled://" ntm ${config[@]+"${config[@]}"} "--robot-tail=${session}" "--panes=${pane}" --lines=60 --fresh 2>/dev/null)" \
    || return 0
  # ntm 1.36 answers a one-pane tail with one entry keyed by pane index that
  # carries no pane_id or target and holds the text in .lines; take that
  # only entry when no entry names this pane.
  reply="$(printf '%s\n' "${reply}" | jq -c --arg s "${session}" --arg p "${pane}" '
    select(.success == true and .session == $s)
    | ((.panes // .agents // []) | if type == "object" then [.[]] else . end)
    | map(select(type == "object"))
    | (map(select((.pane_id // .target) == $p))) as $named
    | (if ($named | length) == 1 then $named[0]
       elif ($named | length) == 0 and length == 1 and ((.[0].pane_id // .[0].target) == null) then .[0]
       else null end)
    | select(. != null)
    | {text: (.output // ((.lines // []) | if type == "array" then join("\n") else "" end)),
       state: ((.observation_state // .state // "") | tostring | ascii_downcase)}' 2>/dev/null)" || reply=""
  [[ -n "${reply}" ]] || return 0
  _W_PREAD[i]=1
  _W_PTEXT[i]="$(printf '%s\n' "${reply}" | jq -r '.text')"
  case "$(printf '%s\n' "${reply}" | jq -r '.state')" in
    working | busy | thinking) _W_PSTATE[i]=working ;;
    idle | waiting | ready) _W_PSTATE[i]=idle ;;
    *rate*) _W_PSTATE[i]=rate-limited ;;
    error | crashed) _W_PSTATE[i]=error ;;
  esac
  # NTM can call a busy Codex pane idle; a spinner cue on screen means working.
  if printf '%s\n' "${_W_PTEXT[i]}" | grep -v '^[[:space:]]*$' | tail -n 8 | grep -qE "${AGENT_MAIL_INTERRUPT_RE}"; then
    _W_PSTATE[i]=working
  fi
}

# agent_mail::_pane_text INDEX — this tick's fresh tail of a lane's pane.
# Returns 1 when the pane could not be read (unknown, not idle).
agent_mail::_pane_text() {
  agent_mail::_pane_probe "$1"
  ((_W_PREAD[$1])) || return 1
  printf '%s\n' "${_W_PTEXT[$1]}"
}

# agent_mail::_prompt_area TEXT — the last AGENT_MAIL_PROMPT_LINES non-blank lines.
agent_mail::_prompt_area() {
  printf '%s\n' "$1" | grep -v '^[[:space:]]*$' | tail -n "${AGENT_MAIL_PROMPT_LINES}" || true
}

# agent_mail::_text_class INDEX — classify the dialog in a lane's prompt area from
# its pane text: feedback_survey, trust_screen, approval (cli=claude|codex|agy),
# modal_cue, or nothing. Text is ignored while the pane runs a step (NTM says
# working, or a spinner cue shows in the last three lines), so an approval
# question or error that a tool printed is never taken for an open dialog.
agent_mail::_text_class() {
  local i="$1" area cli="" menu=0
  agent_mail::_pane_probe "${i}"
  ((_W_PREAD[i])) || return 0
  area="$(agent_mail::_prompt_area "${_W_PTEXT[i]}")"
  [[ -n "${area}" ]] || return 0
  # A selection row ("› 1. Yes, proceed", "❯ Yes, allow tool call") is drawn only
  # by an open dialog, so with one the dialog counts even under a status spinner.
  printf '%s\n' "${area}" | grep -qE "${AGENT_MAIL_MENU_ROW_RE}" && menu=1
  if ((menu == 0)); then
    [[ "${_W_PSTATE[i]}" != working ]] || return 0
    if printf '%s\n' "${area}" | tail -n 3 | grep -qE "${AGENT_MAIL_INTERRUPT_RE}"; then
      return 0
    fi
  fi
  if printf '%s\n' "${area}" | grep -qE "${AGENT_MAIL_SURVEY_RE}"; then
    printf 'feedback_survey\n'
  elif printf '%s\n' "${area}" | grep -qE "${AGENT_MAIL_TRUST_RE}"; then
    printf 'trust_screen\n'
  elif ((menu == 1)); then
    # An approval or modal needs its option row too: a question quoted in a
    # report or in tool output is not a dialog.
    # The lane name says which CLI drew it (claude-*, codex-*, agy-*, copilot-*); else the match does.
    case "${_W_LANE[i]}" in
      claude-*) printf '%s\n' "${area}" | grep -qE "${AGENT_MAIL_APPROVAL_CLAUDE_RE}" && cli=claude ;;
      codex-*) printf '%s\n' "${area}" | grep -qE "${AGENT_MAIL_APPROVAL_CODEX_RE}" && cli=codex ;;
      agy-*) printf '%s\n' "${area}" | grep -qE "${AGENT_MAIL_APPROVAL_AGY_RE}" && cli=agy ;;
      copilot-*) printf '%s\n' "${area}" | grep -qE "${AGENT_MAIL_APPROVAL_COPILOT_RE}" && cli=copilot ;;
    esac
    if [[ -z "${cli}" ]]; then
      if printf '%s\n' "${area}" | grep -qE "${AGENT_MAIL_APPROVAL_CODEX_RE}"; then
        cli=codex
      elif printf '%s\n' "${area}" | grep -qE "${AGENT_MAIL_APPROVAL_AGY_RE}"; then
        cli=agy
      elif printf '%s\n' "${area}" | grep -qE "${AGENT_MAIL_APPROVAL_COPILOT_RE}"; then
        cli=copilot
      elif printf '%s\n' "${area}" | grep -qE "${AGENT_MAIL_APPROVAL_CLAUDE_RE}"; then
        cli=claude
      fi
    fi
    if [[ -n "${cli}" ]]; then
      printf 'approval cli=%s\n' "${cli}"
    elif printf '%s\n' "${area}" | grep -qE "${AGENT_MAIL_MODAL_RE}"; then
      printf 'modal_cue\n'
    fi
  fi
}

# agent_mail::_check_dialog INDEX — DIALOG when a pending lane's pane opens a dialog
# (NTM's class first, then the prompt-area text), and DIALOG-CLEARED when it closes.
# A new dialog after a cleared one is reported again.
agent_mail::_check_dialog() {
  local i="$1" pane="${_W_PANE[$1]}" session="${_W_ROW_SESSION[$1]:-${_W_SESSION}}" class="" reply
  local -a config=()
  [[ -n "${_W_CONFIG}" ]] && config=(--config "${_W_CONFIG}")
  [[ -n "${session}" ]] || return 0
  agent_mail::_pane_probe "${i}"
  case "${_W_PSTATE[i]}" in
    gone | exited) return 0 ;;
  esac
  # A working pane (no selection row on screen) has no open dialog, whatever
  # NTM's classifier says about its output; this also clears a dialog it left.
  if [[ "${_W_PSTATE[i]}" == working ]] \
    && ! agent_mail::_prompt_area "${_W_PTEXT[i]}" | grep -qE "${AGENT_MAIL_MENU_ROW_RE}"; then
    :
  elif command -v ntm >/dev/null 2>&1 \
    && reply="$(AGENT_MAIL_URL="disabled://" ntm ${config[@]+"${config[@]}"} "--robot-dialogs=${session}" "--panes=${pane}" 2>/dev/null)"; then
    class="$(printf '%s\n' "${reply}" | jq -r --arg s "${session}" --arg p "${pane}" '
      select(.success == true and .session == $s)
      | ((.panes // .agents // []) | if type == "object" then [.[]] else . end)
      | map(select(type == "object" and ((.pane_id // .target) == $p)))
      | if length == 1 then (.[0].dialog // {}) | (.class // .classification // "") else "" end
      | select(. != "none" and . != "unknown" and . != "no_dialog")' 2>/dev/null)" || class=""
  fi
  [[ -n "${class}" ]] || class="$(agent_mail::_text_class "${i}")"
  if [[ -n "${class}" ]]; then
    if [[ "${_W_DIALOG[i]:-}" != "${class}" ]]; then
      _W_DIALOG[i]="${class}"
      printf 'DIALOG %s %s class=%s\n' "${_W_LANE[i]}" "${pane}" "${class}"
    fi
  elif [[ -n "${_W_DIALOG[i]:-}" && "${_W_PREAD[i]}" == 1 ]]; then
    # Only a pane read that shows no dialog clears it; an unreadable pane is unknown.
    _W_DIALOG[i]=""
    printf 'DIALOG-CLEARED %s %s\n' "${_W_LANE[i]}" "${pane}"
  fi
  return 0
}

# agent_mail::_check_pane INDEX — PANE <lane> <state> when a pending lane's pane
# state changes (working, idle, rate-limited, error, exited, gone). Unknown
# states print nothing, so a failed read never looks like a change.
agent_mail::_check_pane() {
  local i="$1"
  agent_mail::_pane_probe "${i}"
  [[ "${_W_PSTATE[i]}" != unknown ]] || return 0
  if [[ "${_W_LASTSTATE[i]:-}" != "${_W_PSTATE[i]}" ]]; then
    _W_LASTSTATE[i]="${_W_PSTATE[i]}"
    printf 'PANE %s %s %s\n' "${_W_LANE[i]}" "${_W_PSTATE[i]}" "${_W_PANE[i]}"
  fi
}

# agent_mail::_check_sentinel INDEX — REPORT-STARTED when a lane's sentinel report
# appears with its nonce, REPORT when it ends with "END <nonce>", and
# REPORT-PENDING when the pane says DONE before the report is complete.
agent_mail::_check_sentinel() {
  local i="$1" file="${_W_REPORT[$1]}" state="" digest="" snap_file="" snap_res="" snap_status="" snap_mtime=0 snap_bytes=0 snap_rc=0
  snap_file="${_AGENT_MAIL_TMP}/sentinel.snapshot"
  snap_res="$(agent_mail::_read_confined_file "${_W_DIR}" "${file}" "${_W_TS[i]}" 4194304 "${snap_file}" sentinel)" || snap_rc=$?
  if ((snap_rc != 0)); then
    if [[ "${snap_res}" == invalid* ]]; then
      printf 'REPORT-INVALID %s reason=%s\n' "${_W_LANE[i]}" "${snap_res#invalid }"
    else
      printf 'REPORT-INVALID %s reason=sidecar_python3_failed\n' "${_W_LANE[i]}"
    fi
    return "${snap_rc}"
  fi
  case "${snap_res}" in
    pending*)
      agent_mail::_pane_done "${i}" && agent_mail::_once "pane-done-no-report ${_W_LANE[i]}" \
        && printf 'REPORT-PENDING %s reason=pane_done_without_report\n' "${_W_LANE[i]}"
      return 0
      ;;
    stale*)
      agent_mail::_once "stale ${_W_LANE[i]} ${snap_res}" \
        && printf 'REPORT-STALE %s mtime=%s dispatch_ts=%s\n' "${_W_LANE[i]}" "${snap_res#stale }" "${_W_TS[i]}"
      return 0
      ;;
    invalid*)
      agent_mail::_once "invalid ${_W_LANE[i]} ${snap_res}" \
        && printf 'REPORT-INVALID %s reason=%s\n' "${_W_LANE[i]}" "${snap_res#invalid }"
      return 0
      ;;
    ok\ *)
      read -r snap_status snap_mtime snap_bytes <<<"${snap_res}"
      [[ "${snap_status}" == "ok" ]] || return 0
      ;;
    *)
      return 0
      ;;
  esac
  digest="$(agent_mail::_sha256 <"${snap_file}")"
  state="$(agent_mail::_sentinel_state "${i}" "${snap_file}" "${snap_bytes}")"
  case "${state}" in
    ok*)
      local nack done_seq mtime="${snap_mtime:-0}" hold=""
      # A lane can rewrite its report as it works, END line included: count it
      # only when it has not changed for one settle period and the pane is not
      # working, and with done=pane only after the pane's own DONE <nonce> line.
      if (($(agent_mail::_epoch) - mtime < _W_SETTLE)); then
        hold=changing
      elif [[ "${_W_DONE_PANE[i]:-0}" == 1 ]] && ! agent_mail::_pane_done "${i}"; then
        hold=awaiting_pane_done
      elif ((_W_PANES)); then
        agent_mail::_pane_probe "${i}"
        [[ "${_W_PSTATE[i]}" != working ]] || hold=pane_working
      fi
      if [[ -n "${hold}" ]]; then
        agent_mail::_once "interim ${_W_LANE[i]} ${digest} ${hold}" \
          && printf 'REPORT-INTERIM %s reason=%s\n' "${_W_LANE[i]}" "${hold}"
        return 0
      fi
      # After a rejection the report must change, and a mail lane must also
      # send the DONE with the seq the lead named.
      if [[ -n "${_W_REOPEN_DIGEST[i]:-}" && "${_W_REOPEN_DIGEST[i]}" == "${digest}" ]]; then
        agent_mail::_once "unchanged ${_W_LANE[i]} ${digest}" \
          && printf 'REPORT-PENDING %s reason=unchanged_after_rejection\n' "${_W_LANE[i]}"
        return 0
      fi
      if agent_mail::_sentinel_requires_strict_evidence "${i}"; then
        local md_verdict="" sidecar_file="" sidecar_state="" dv_seq="" dv_val=""
        md_verdict="$(printf '%s\n' "${state#ok }" | jq -r '.verdict // ""')"
        if [[ -z "${md_verdict}" ]]; then
          agent_mail::_once "sentinel-missing-verdict ${_W_LANE[i]} ${digest}" \
            && printf 'REPORT-INVALID %s reason=missing_verdict\n' "${_W_LANE[i]}"
          return 0
        fi
        if [[ "${_W_SCHEMA}" == "review" \
          && "${md_verdict}" != "APPROVE" \
          && "${md_verdict}" != "APPROVE_WITH_NITS" \
          && "${md_verdict}" != "NEEDS_FIX" ]]; then
          agent_mail::_once "sentinel-invalid-verdict ${_W_LANE[i]} ${digest} ${md_verdict}" \
            && printf 'REPORT-INVALID %s reason=invalid_verdict\n' "${_W_LANE[i]}"
          return 0
        fi
        local sidecar_rc=0
        sidecar_file="$(agent_mail::_sentinel_sidecar_path "${i}")"
        sidecar_state="$(agent_mail::_validate_sentinel_sidecar "${i}" "${sidecar_file}" "${md_verdict}")" || sidecar_rc=$?
        if ((sidecar_rc != 0)); then
          if [[ "${sidecar_state}" == invalid* ]]; then
            printf 'REPORT-INVALID %s reason=%s\n' "${_W_LANE[i]}" "${sidecar_state#invalid }"
          else
            printf 'REPORT-INVALID %s reason=sidecar_python3_failed\n' "${_W_LANE[i]}"
          fi
          return "${sidecar_rc}"
        fi
        case "${sidecar_state}" in
          ok) ;;
          pending*)
            agent_mail::_once "sentinel-sidecar-pending ${_W_LANE[i]} ${digest} ${sidecar_state}" \
              && printf 'REPORT-PENDING %s reason=%s\n' "${_W_LANE[i]}" "${sidecar_state#pending }"
            return 0
            ;;
          stale*)
            agent_mail::_once "sentinel-sidecar-stale ${_W_LANE[i]} ${digest} ${sidecar_state}" \
              && printf 'REPORT-STALE %s mtime=%s dispatch_ts=%s reason=stale_sidecar\n' \
                "${_W_LANE[i]}" "${sidecar_state#stale }" "${_W_TS[i]}"
            return 0
            ;;
          invalid*)
            agent_mail::_once "sentinel-sidecar-invalid ${_W_LANE[i]} ${digest} ${sidecar_state}" \
              && printf 'REPORT-INVALID %s reason=%s\n' "${_W_LANE[i]}" "${sidecar_state#invalid }"
            return 0
            ;;
        esac
        if [[ "${_W_MAIL[i]}" == 1 ]]; then
          nack="$(agent_mail::_nack_next "${i}")"
          done_seq="$(cat -- "${_W_STATE}/done-seq-${_W_LANE[i]}" 2>/dev/null)" || done_seq=0
          [[ "${done_seq}" =~ ^[0-9]+$ ]] || done_seq=0
          if [[ "${nack}" =~ ^[0-9]+$ ]] && ((done_seq < nack)); then
            agent_mail::_once "nack-wait ${_W_LANE[i]} ${digest}" \
              && printf 'REPORT-PENDING %s reason=awaiting_done_seq_%s\n' "${_W_LANE[i]}" "${nack}"
            return 0
          fi
          if ((done_seq < 1)); then
            agent_mail::_once "done-wait ${_W_LANE[i]} ${digest}" \
              && printf 'REPORT-PENDING %s reason=awaiting_done_event\n' "${_W_LANE[i]}"
            return 0
          fi
          read -r dv_seq dv_val <"${_W_STATE}/done-verdict-${_W_LANE[i]}" 2>/dev/null || { dv_seq=""; dv_val=""; }
          if [[ "${dv_seq}" != "${done_seq}" || -z "${dv_val}" || "${dv_val}" != "${md_verdict}" ]]; then
            agent_mail::_once "done-verdict-mismatch ${_W_LANE[i]} ${digest} ${done_seq} ${dv_val}" \
              && printf 'REPORT-INVALID %s reason=done_verdict_mismatch\n' "${_W_LANE[i]}"
            return 0
          fi
        fi
      elif [[ "${_W_MAIL[i]}" == 1 ]]; then
        nack="$(agent_mail::_nack_next "${i}")"
        done_seq="$(cat -- "${_W_STATE}/done-seq-${_W_LANE[i]}" 2>/dev/null)" || done_seq=0
        [[ "${done_seq}" =~ ^[0-9]+$ ]] || done_seq=0
        if [[ "${nack}" =~ ^[0-9]+$ ]] && ((done_seq < nack)); then
          agent_mail::_once "nack-wait ${_W_LANE[i]} ${digest}" \
            && printf 'REPORT-PENDING %s reason=awaiting_done_seq_%s\n' "${_W_LANE[i]}" "${nack}"
          return 0
        fi
      fi
      printf 'REPORT %s %s\n' "${_W_LANE[i]}" "${state#ok }"
      _W_LAST_SENTINEL_DIGEST[i]="${digest}"
      _W_DONE[i]=1
      ;;
    started)
      agent_mail::_once "started ${_W_LANE[i]}" && printf 'REPORT-STARTED %s\n' "${_W_LANE[i]}"
      agent_mail::_pane_done "${i}" && agent_mail::_once "pane-done-incomplete ${_W_LANE[i]} ${digest}" \
        && printf 'REPORT-PENDING %s reason=pane_done_report_incomplete\n' "${_W_LANE[i]}"
      ;;
    stale*)
      agent_mail::_once "stale ${_W_LANE[i]} ${digest}" \
        && printf 'REPORT-STALE %s mtime=%s dispatch_ts=%s\n' "${_W_LANE[i]}" "${state#stale }" "${_W_TS[i]}"
      ;;
    invalid*)
      agent_mail::_once "invalid ${_W_LANE[i]} ${digest} ${state}" \
        && printf 'REPORT-INVALID %s reason=%s\n' "${_W_LANE[i]}" "${state#invalid }"
      ;;
  esac
  return 0
}

# agent_mail::_check_reports — validate each pending lane's report file.
agent_mail::_check_reports() {
  local i file state digest nack done_seq outbox_nacks
  for ((i = 0; i < ${#_W_LANE[@]}; i++)); do
    outbox_nacks="$(agent_mail::_nack_outbox_count "${i}")"
    if [[ "${outbox_nacks}" =~ ^[0-9]+$ ]] && ((outbox_nacks > AGENT_MAIL_MAX_NACKS)); then
      printf 'NACK-BUDGET-EXHAUSTED %s kind=lead_to_lane_outbox count=%s max=%s reason=nack_budget_exceeded\n' \
        "${_W_LANE[i]}" "${outbox_nacks}" "${AGENT_MAIL_MAX_NACKS}"
      return "${AGENT_MAIL_EX_INVALID}"
    fi
    if [[ "${_W_DONE[i]}" == 1 ]]; then
      # The lead sends its lead_to_lane NACK to the lane, so it reaches this
      # watcher through the lead's outbox, not its inbox: reopen here.
      nack="$(agent_mail::_nack_next "${i}")"
      done_seq="$(cat -- "${_W_STATE}/done-seq-${_W_LANE[i]}" 2>/dev/null)" || done_seq=0
      [[ "${done_seq}" =~ ^[0-9]+$ ]] || done_seq=0
      if [[ "${nack}" =~ ^[0-9]+$ ]] && ((done_seq < nack)); then
        _W_DONE[i]=0
        # Remember what was rejected: a sentinel report must change, and a
        # pane-reply lane can no longer complete by its pane line.
        if agent_mail::_is_sentinel "${i}" && [[ -n "${_W_LAST_SENTINEL_DIGEST[i]:-}" ]]; then
          _W_REOPEN_DIGEST[i]="${_W_LAST_SENTINEL_DIGEST[i]}"
        elif agent_mail::_is_sentinel "${i}" && [[ -s "${_W_REPORT[i]}" && ! -L "${_W_REPORT[i]}" ]]; then
          _W_REOPEN_DIGEST[i]="$(agent_mail::_sha256 <"${_W_REPORT[i]}")"
        else
          _W_REOPEN_DIGEST[i]=rejected
        fi
        printf 'REPORT-REOPENED %s next_done_seq=%s\n' "${_W_LANE[i]}" "${nack}"
      fi
      continue
    fi
    if [[ -z "${_W_TS[i]}" ]] && agent_mail::_once "legacy ${_W_LANE[i]}"; then
      printf 'WATCH-WARN %s reason=legacy_three_field_lanes_no_dispatch_ts\n' "${_W_LANE[i]}"
    fi
    if agent_mail::_is_sentinel "${i}"; then
      agent_mail::_check_sentinel "${i}" || return $?
      continue
    fi
    if [[ -z "${_W_REPORT[i]}" && "${_W_MAIL[i]}" == 0 ]]; then
      # mail=none without report=: the lane's pane reply "DONE <nonce>" completes
      # it, but not after the lead rejected it (the old line is still on screen).
      if [[ -n "${_W_REOPEN_DIGEST[i]:-}" ]]; then
        agent_mail::_once "reopened-pane ${_W_LANE[i]}" \
          && printf 'REPORT-PENDING %s reason=reopened_lane_needs_report\n' "${_W_LANE[i]}"
      elif agent_mail::_pane_done "${i}"; then
        printf 'REPORT %s {"source":"pane","reply":"DONE"}\n' "${_W_LANE[i]}"
        _W_DONE[i]=1
      fi
      continue
    fi
    # Neither an unvalidated envelope nor an incomplete validated publication
    # may bypass its pending transition through file-only report recovery.
    [[ ! -f "${_W_STATE}/pending-envelope-${_W_LANE[i]}" ]] || continue
    file="$(agent_mail::_report_path "${i}")"
    # A report kept while the validator was missing is judged once it runs.
    if [[ ! -s "${file}" && -s "${file}.unverified" ]] && agent_mail::_validator_ok; then
      done_seq="$(cat -- "${_W_STATE}/done-seq-${_W_LANE[i]}" 2>/dev/null)" || done_seq=1
      [[ "${done_seq}" =~ ^[1-9][0-9]*$ ]] || done_seq=1
      agent_mail::_materialize "${i}" "${done_seq}" "$(jq -c . -- "${file}.unverified")" && rm -f -- "${file}.unverified"
    fi
    [[ -s "${file}" ]] || continue
    digest="$(agent_mail::_sha256 <"${file}")"
    state="$(agent_mail::_report_state "${i}" "${file}")"
    case "${state}" in
      ok*)
        # After a lead_to_lane NACK, only a DONE that reaches next_done_seq completes the lane.
        nack="$(agent_mail::_nack_next "${i}")"
        done_seq="$(cat -- "${_W_STATE}/done-seq-${_W_LANE[i]}" 2>/dev/null)" || done_seq=0
        [[ "${done_seq}" =~ ^[0-9]+$ ]] || done_seq=0
        if [[ "${nack}" =~ ^[0-9]+$ ]] && ((done_seq < nack)); then
          agent_mail::_once "nack-wait ${_W_LANE[i]} ${digest}" \
            && printf 'REPORT-PENDING %s reason=awaiting_done_seq_%s\n' "${_W_LANE[i]}" "${nack}"
          continue
        fi
        printf 'REPORT %s %s\n' "${_W_LANE[i]}" "${state#ok }"
        _W_DONE[i]=1
        ;;
      partial)
        agent_mail::_once "partial ${_W_LANE[i]} ${digest}" \
          && printf 'PARTIAL %s digest=%s\n' "${_W_LANE[i]}" "${digest}"
        ;;
      stale*)
        agent_mail::_once "stale ${_W_LANE[i]} ${digest}" \
          && printf 'REPORT-STALE %s mtime=%s dispatch_ts=%s\n' "${_W_LANE[i]}" "${state#stale }" "${_W_TS[i]}"
        ;;
      invalid*)
        agent_mail::_once "invalid ${_W_LANE[i]} ${digest} ${state}" \
          && printf 'REPORT-INVALID %s reason=%s\n' "${_W_LANE[i]}" "${state#invalid }"
        ;;
    esac
  done
}

agent_mail::cmd_watch() {
  agent_mail::_parse_opts ' --no-panes --from-start --once --require-am --strict-review ' "$@"
  agent_mail::_known_opts ' project agent round session no-panes interval timeout cursor-file mail-after from-start once require-am swarm config dispatch-ts lanes-file lanes-meta strict-review '
  ((${#_AM_ARGS[@]} == 1)) || agent_mail::_die "${AGENT_MAIL_EX_USAGE}" "watch takes one ROUND_DIR"
  local interval timeout start i done_count missing mail=1 panes=1 phash prev_cursor mail_after="" cur_val="" poll_rc=0 rep_rc=0 lanes_src=""
  _W_DIR="${_AM_ARGS[0]}"
  [[ -d "${_W_DIR}" ]] || agent_mail::_die "${AGENT_MAIL_EX_USAGE}" "ROUND_DIR is not a directory: ${_W_DIR}"
  if agent_mail::_path_has_symlink_component "${_W_DIR}"; then
    agent_mail::_die "${AGENT_MAIL_EX_TIMEOUT}" "ROUND_DIR must not be a symlink or traverse symlink ancestors: ${_W_DIR}"
  fi
  _W_DIR="$(cd -P -- "${_W_DIR}" && pwd -P)"
  _W_STRICT_REVIEW="$(agent_mail::_opt strict-review 0)"
  if ((_W_STRICT_REVIEW == 1)) && ! agent_mail::_python3_strict_ready; then
    agent_mail::_die "${AGENT_MAIL_EX_INVALID}" "--strict-review requires a working python3 for descriptor-bound reads (sidecar_python3_required)"
  fi
  _W_LANES_FILE="$(agent_mail::_opt lanes-file)"
  _W_LANES_META="$(agent_mail::_opt lanes-meta)"
  if [[ -n "${_W_LANES_FILE}" ]]; then
    if agent_mail::_path_has_symlink_component "${_W_LANES_FILE}"; then
      agent_mail::_die "${AGENT_MAIL_EX_TIMEOUT}" "--lanes-file must not be a symlink or traverse symlink ancestors: ${_W_LANES_FILE}"
    fi
    [[ -f "${_W_LANES_FILE}" && -r "${_W_LANES_FILE}" ]] \
      || agent_mail::_die "${AGENT_MAIL_EX_USAGE}" "--lanes-file is not a readable regular file: ${_W_LANES_FILE}"
    lanes_src="${_W_LANES_FILE}"
  else
    [[ -f "${_W_DIR}/lanes.txt" && ! -L "${_W_DIR}/lanes.txt" ]] \
      || agent_mail::_die "${AGENT_MAIL_EX_USAGE}" "ROUND_DIR has no regular lanes.txt"
    lanes_src="${_W_DIR}/lanes.txt"
  fi
  if [[ -n "${_W_LANES_META}" ]]; then
    if agent_mail::_path_has_symlink_component "${_W_LANES_META}"; then
      agent_mail::_die "${AGENT_MAIL_EX_TIMEOUT}" "--lanes-meta must not be a symlink or traverse symlink ancestors: ${_W_LANES_META}"
    fi
    [[ -f "${_W_LANES_META}" && -r "${_W_LANES_META}" ]] \
      || agent_mail::_die "${AGENT_MAIL_EX_USAGE}" "--lanes-meta is not a readable regular file: ${_W_LANES_META}"
  fi
  _W_AGENT="$(agent_mail::_opt agent)"
  [[ -n "${_W_AGENT}" ]] || agent_mail::_die "${AGENT_MAIL_EX_USAGE}" "watch requires --agent"
  agent_mail::_require_name --agent "${_W_AGENT}"
  _W_PROJECT="$(agent_mail::_project_key "$(agent_mail::_opt project)")"
  _W_ROUND="$(agent_mail::_opt round)"
  _W_SESSION="$(agent_mail::_opt session)"
  _W_SWARM="$(agent_mail::_opt swarm)"
  _W_CONFIG="$(agent_mail::_opt config)"
  _W_DISPATCH_OVERRIDE="$(agent_mail::_opt dispatch-ts)"
  mail_after="$(agent_mail::_opt mail-after)"
  [[ -z "${_W_DISPATCH_OVERRIDE}" || "${_W_DISPATCH_OVERRIDE}" =~ ^[0-9]+$ ]] \
    || agent_mail::_die "${AGENT_MAIL_EX_USAGE}" "--dispatch-ts must be epoch seconds"
  [[ -z "${mail_after}" || "${mail_after}" =~ ^[0-9]+$ ]] \
    || agent_mail::_die "${AGENT_MAIL_EX_USAGE}" "--mail-after must be a non-negative integer cursor"
  agent_mail::_read_lanes "${lanes_src}" "${_W_LANES_META}"
  [[ "${_W_ROUND}" =~ ^[1-9][0-9]*$ ]] \
    || agent_mail::_die "${AGENT_MAIL_EX_USAGE}" "watch requires --round N (or '# round=N' in lanes.txt)"
  if [[ "$(agent_mail::_opt no-panes 0)" == 1 ]]; then
    panes=0
    _W_SESSION=""
  elif [[ -z "${_W_SESSION}" ]]; then
    for ((i = 0; i < ${#_W_LANE[@]}; i++)); do
      [[ -n "${_W_ROW_SESSION[i]}" ]] && continue
      agent_mail::_die "${AGENT_MAIL_EX_USAGE}" \
        "watch requires --session S (or '# session=S', or a session in every lanes.txt row) or --no-panes"
    done
  fi
  # The swarm names the state key; it defaults to the round directory's parent.
  if [[ -z "${_W_SWARM}" ]]; then
    _W_SWARM="${_W_DIR%/*}"
    _W_SWARM="${_W_SWARM##*/}"
  fi
  agent_mail::_require_token --swarm "${_W_SWARM}"
  interval="$(agent_mail::_opt interval 20)"
  timeout="$(agent_mail::_opt timeout)"
  [[ "${interval}" =~ ^[0-9]+$ ]] || agent_mail::_die "${AGENT_MAIL_EX_USAGE}" "--interval must be seconds"
  # A sentinel report must be unchanged this long before it counts (default: one interval).
  _W_SETTLE="${AGENT_MAIL_SENTINEL_SETTLE:-${interval}}"
  [[ "${_W_SETTLE}" =~ ^[0-9]+$ ]] || agent_mail::_die "${AGENT_MAIL_EX_USAGE}" "AGENT_MAIL_SENTINEL_SETTLE must be seconds"
  [[ -z "${timeout}" || "${timeout}" =~ ^[0-9]+$ ]] || agent_mail::_die "${AGENT_MAIL_EX_USAGE}" "--timeout must be seconds"
  phash="$(agent_mail::_project_hash "${_W_PROJECT}")"
  _W_STATE="$(agent_mail::_state_path "${phash}" "${_W_AGENT}" "${_W_SWARM}-r${_W_ROUND}")"
  _W_ACKED="$(agent_mail::_state_path "${phash}" "${_W_AGENT}" acked)"
  agent_mail::_mkdir_private "${_W_STATE}"
  agent_mail::_watch_lock "${_W_STATE}"
  _W_CURSOR="$(agent_mail::_opt cursor-file "${_W_STATE}/cursor")"
  # --from-start replays the round: forget cursor, dedupe, gap, quarantine, and NACK halt state.
  if [[ "$(agent_mail::_opt from-start 0)" == 1 ]]; then
    rm -f -- "${_W_CURSOR}" "${_W_STATE}/processed-events" "${_W_STATE}/gap-pending" \
      "${_W_STATE}/quarantined-bodies" "${_W_STATE}/quarantined-counts" \
      "${_W_STATE}/quarantined-permanent" "${_W_STATE}/body-quarantine-blocked" \
      "${_W_STATE}"/nack-count-* "${_W_STATE}"/nack-halted-*
  fi
  # A new round starts where the previous round of this swarm stopped reading,
  # so the lead's inbox is not replayed as EVENT-INVALID and MAIL lines.
  if [[ ! -e "${_W_CURSOR}" && "$(agent_mail::_opt from-start 0)" != 1 && "${_W_ROUND}" -gt 1 ]]; then
    prev_cursor="$(agent_mail::_state_path "${phash}" "${_W_AGENT}" "${_W_SWARM}-r$((_W_ROUND - 1))")/cursor"
    if [[ -f "${prev_cursor}" ]]; then
      cat -- "${prev_cursor}" | agent_mail::_write_atomic "${_W_CURSOR}"
      printf 'WATCH-INFO cursor=from_round_%s\n' "$((_W_ROUND - 1))"
    fi
  fi
  if [[ -n "${mail_after}" ]]; then
    cur_val=""
    if [[ -f "${_W_CURSOR}" ]]; then
      cur_val="$(cat -- "${_W_CURSOR}" 2>/dev/null)" || cur_val=""
      if [[ -n "${cur_val}" && ! "${cur_val}" =~ ^[0-9]+$ ]]; then
        agent_mail::_die "${AGENT_MAIL_EX_INVALID}" "corrupt cursor file: ${_W_CURSOR}"
      fi
    fi
    if [[ -z "${cur_val}" ]] || ((10#${cur_val} < 10#${mail_after})); then
      printf '%s\n' "${mail_after}" | agent_mail::_write_atomic "${_W_CURSOR}" || exit 1
    fi
    if [[ -f "${_W_STATE}/gap-pending" ]]; then
      local gap_hw=""
      gap_hw="$(agent_mail::_gap_high_water "${_W_STATE}/gap-pending")"
      if [[ "${gap_hw}" =~ ^[0-9]+$ ]] && ((10#${mail_after} >= 10#${gap_hw})); then
        rm -f -- "${_W_STATE}/gap-pending"
      fi
    fi
    if [[ -f "${_W_STATE}/body-quarantine-blocked" ]]; then
      local q_hw=""
      q_hw="$(agent_mail::_gap_high_water "${_W_STATE}/body-quarantine-blocked")"
      if [[ "${q_hw}" =~ ^[0-9]+$ ]] && ((10#${mail_after} >= 10#${q_hw})); then
        rm -f -- "${_W_STATE}/body-quarantine-blocked"
      fi
    fi
  fi
  _W_GAP_PENDING=0
  [[ -f "${_W_STATE}/gap-pending" ]] && _W_GAP_PENDING=1
  _W_BODY_HELD=0
  _W_BODY_BLOCKED=0
  [[ -f "${_W_STATE}/body-quarantine-blocked" ]] && _W_BODY_BLOCKED=1
  for ((i = 0; i < ${#_W_LANE[@]}; i++)); do
    if [[ -f "${_W_STATE}/nack-halted-${_W_LANE[i]}" ]]; then
      printf 'NACK-BUDGET-EXHAUSTED %s max=%s reason=already_halted\n' "${_W_LANE[i]}" "${AGENT_MAIL_MAX_NACKS}"
      exit "${AGENT_MAIL_EX_INVALID}"
    fi
  done
  local any_mail=0
  for ((i = 0; i < ${#_W_LANE[@]}; i++)); do
    _W_DONE[i]=0
    [[ "${_W_MAIL[i]}" == 1 ]] && any_mail=1
  done
  # A round whose every lane is mail=none never touches Agent Mail.
  if ((any_mail == 0)); then
    mail=0
    printf 'WATCH-INFO mail reason=all_lanes_mail_none\n'
  elif ! command -v am >/dev/null 2>&1; then
    [[ "$(agent_mail::_opt require-am 0)" == 1 ]] \
      && agent_mail::_die "${AGENT_MAIL_EX_UNAVAILABLE}" "--require-am: the am CLI is not on PATH"
    printf 'WATCH-WARN mail reason=am_unavailable\n'
    mail=0
  fi
  _W_PANES="${panes}"
  for ((i = 0; i < ${#_W_LANE[@]}; i++)); do
    if ((panes == 0)) && [[ "${_W_MAIL[i]}" == 0 && -z "${_W_REPORT[i]}" ]]; then
      printf 'WATCH-WARN %s reason=mail_none_without_report_needs_panes\n' "${_W_LANE[i]}"
    fi
  done
  agent_mail::_validator_ok || printf 'WATCH-WARN schema reason=validator_unavailable\n'
  agent_mail::_load_bearer_token
  start="$(agent_mail::_epoch)"
  while :; do
    _W_TICK=$((_W_TICK + 1))
    if ((mail)); then
      poll_rc=0
      agent_mail::_poll_mail || poll_rc=$?
      if ((poll_rc != 0)); then
        exit "${poll_rc}"
      fi
    fi
    rep_rc=0
    agent_mail::_check_reports || rep_rc=$?
    if ((rep_rc != 0)); then
      exit "${rep_rc}"
    fi
    if ((panes)); then
      for ((i = 0; i < ${#_W_LANE[@]}; i++)); do
        [[ "${_W_DONE[i]}" == 0 ]] || continue
        agent_mail::_check_pane "${i}"
        agent_mail::_check_dialog "${i}"
      done
    fi
    ((mail)) && agent_mail::_check_acks
    done_count=0
    missing=""
    for ((i = 0; i < ${#_W_LANE[@]}; i++)); do
      if [[ "${_W_DONE[i]}" == 1 ]]; then
        done_count=$((done_count + 1))
      else
        missing+="${missing:+,}${_W_LANE[i]}"
      fi
    done
    if ((_W_END == 1 && done_count == ${#_W_LANE[@]} && _W_BODY_HELD == 0 && _W_BODY_BLOCKED == 0)); then
      if ((_W_GAP_PENDING == 1)); then
        local rec_hw=""
        rec_hw="$(agent_mail::_gap_high_water "${_W_STATE}/gap-pending")"
        if [[ "${rec_hw}" =~ ^[0-9]+$ ]]; then
          printf '%s\n' "${rec_hw}" | agent_mail::_write_atomic "${_W_CURSOR}" || return 1
          rm -f -- "${_W_STATE}/gap-pending"
          _W_GAP_PENDING=0
        else
          # R3-m02: Preserve gap-pending marker when high_water is empty or non-numeric.
          printf 'WATCH-WARN reason=gap_high_water_invalid\n'
        fi
      fi
      printf 'WATCH-END %s\n' "$(IFS=,; printf '%s' "${_W_LANE[*]}")"
      return 0
    fi
    if ((_W_GAP_PENDING == 1)); then
      printf 'WATCH-BLOCKED reason=cursor_gap_unreconciled done=%s/%s missing=%s\n' \
        "${done_count}" "${#_W_LANE[@]}" "${missing}"
      exit "${AGENT_MAIL_EX_TIMEOUT}"
    fi
    if ((_W_BODY_BLOCKED == 1)); then
      printf 'WATCH-BLOCKED reason=body_quarantined_unreconciled done=%s/%s missing=%s\n' \
        "${done_count}" "${#_W_LANE[@]}" "${missing}"
      exit "${AGENT_MAIL_EX_TIMEOUT}"
    fi
    [[ "$(agent_mail::_opt once 0)" == 1 ]] && return 0
    if [[ -n "${timeout}" ]] && (($(agent_mail::_epoch) - start >= timeout)); then
      printf 'WATCH-TIMEOUT done=%s/%s missing=%s\n' "${done_count}" "${#_W_LANE[@]}" "${missing}"
      exit "${AGENT_MAIL_EX_TIMEOUT}"
    fi
    sleep "${interval}"
  done
}

agent_mail::usage() {
  # The header comment up to the first blank line.
  sed -n '2,/^$/p' "${BASH_SOURCE[0]}" | sed -e '/^$/d' -e 's/^# \{0,1\}//'
}

agent_mail::main() {
  local command="${1:-}"
  shift || true
  case "${command}" in
    -h | --help | help | "")
      agent_mail::usage
      return 0
      ;;
  esac
  command -v jq >/dev/null 2>&1 || agent_mail::_die "${AGENT_MAIL_EX_UNAVAILABLE}" "jq is required"
  [[ "${AGENT_MAIL_TIMEOUT}" =~ ^[1-9][0-9]*$ ]] \
    || agent_mail::_die "${AGENT_MAIL_EX_USAGE}" "AGENT_MAIL_HELPER_TIMEOUT must be whole seconds >= 1"
  agent_mail::_tmp_init
  trap 'agent_mail::_cleanup' EXIT
  # A signal exits through the EXIT trap, so the round lock and temp files go too.
  trap 'exit 130' INT
  trap 'exit 143' TERM
  trap 'exit 129' HUP
  case "${command}" in
    compose-typed) agent_mail::cmd_compose_typed "$@" ;;
    tail-cursor) agent_mail::cmd_tail_cursor "$@" ;;
    register | event | compose | send | inbox | ack | link | watch | doctor) "agent_mail::cmd_${command}" "$@" ;;
    *) agent_mail::_die "${AGENT_MAIL_EX_USAGE}" "unknown command: ${command} (see --help)" ;;
  esac
}

agent_mail::main "$@"
