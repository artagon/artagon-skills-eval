#!/usr/bin/env bash
# Scientific trials use the existing spawn/bind/cleanup owner, Bash 3.2+.
# This optional path requires Python 3.11+ for bounded no-follow JSON operations.

ntm_swarm::_eval_helper() {
  # RUNTIME_COMMAND_ALLOW: python3
  "${NTM_EVAL_PYTHON:-python3}" "${NTM_SWARM_LIB_DIR}/ntm_swarm_eval.py" "$@"
}

# Bind the one proven worker pane without requiring an interactive provider CLI.
# Requested provider slots remain distinct from observed provider evidence.
ntm_swarm::_eval_status() {
  local session="$1" file="$2" status="$3" marker manifest digest directory
  local pane pid started created cwd observed_session index
  marker="${file%/*}/eval.json"
  manifest="$(jq -er '.manifest' "$marker")" || return
  digest="$(jq -er '.manifest_sha256' "$marker")" || return
  directory="$(jq -er '.owner_directory' "$marker")" || return
  pane="$(ntm_swarm::_tmux list-panes -s -t "=${session}" -F '#{pane_id}')" || return
  [[ "$pane" =~ ^%[0-9]+$ ]] || return 3
  pid="$(ntm_swarm::_tmux display-message -p -t "$pane" '#{pane_pid}')" || return
  [[ "$pid" =~ ^[0-9]+$ ]] || return 3
  started="$(ps -o lstart= -p "$pid")" || return
  created="$(ntm_swarm::_tmux display-message -p -t "$pane" '#{session_created}')" || return
  cwd="$(ntm_swarm::_tmux display-message -p -t "$pane" '#{pane_current_path}')" || return
  observed_session="$(ntm_swarm::_tmux display-message -p -t "$pane" '#{session_name}')" || return
  index="$(ntm_swarm::_tmux display-message -p -t "$pane" '#{pane_index}')" || return
  ntm_swarm::_eval_helper machine-status "$manifest" "$digest" "$directory" "$file" \
    "$pane" "$pid" "$started" "$created" "$cwd" "$observed_session" "$index" <<<"$status"
}

# Copy identity values into the trap: function locals are gone at script EXIT.
ntm_swarm::_eval_arm_exit() {
  local cleanup_command
  printf -v cleanup_command 'ntm_swarm::_eval_exit "$?" %q %q %q %q %q %q' "$1" "$2" "$3" "$4" "$5" "$6"
  # shellcheck disable=SC2064 # Capture identities now; status stays literal.
  trap "$cleanup_command" EXIT
}

# Cleanup never assumes that a child exit or an idle pane proves quiescence.
ntm_swarm::_eval_exit() {
  local status="$1" session="$2" started="$3" manifest="$4" digest="$5" directory="$6" phase="$7"
  trap - EXIT INT TERM HUP
  trap '' INT TERM HUP
  ntm_swarm::_eval_finalize "$session" "$started" "$manifest" "$digest" "$directory" owner_failure "$phase" || status=3
  ntm_swarm::cleanup_handler
  exit "$status"
}

# Every post-claim exit uses this cleanup and non-dispatching receipt path.
ntm_swarm::_eval_finalize() {
  local session="$1" started="$2" manifest="$3" digest="$4" directory="$5" cause="$6" phase="$7"
  local receipt
  # The helper owns one child process group for the entire canonical cleanup
  # command, including config/state locks, external commands and EXIT handlers.
  # Its bounded wait always precedes non-dispatching evidence reconciliation.
  receipt="$(ntm_swarm::_eval_helper finish "$manifest" "$digest" "$directory" monitored "$cause" "$phase" \
    "$started" "$session" "$BASH" "$NTM_SWARM_REPO_ROOT" "$NTM_SWARM_SCRATCH_DIR" "$NTM_SWARM_DEFAULT_CONFIG")" || return
  printf '%s\n' "$receipt"
  printf '%s\n' "$receipt" | jq -e '.lifecycle_valid == true' >/dev/null || return 3
}

# Args: approved manifest, byte hash, fixed output_dir/owner directory.
ntm_swarm::eval_run() {
  local manifest="$1" digest="$2" directory="$3" metadata client nonce session file
  local started=0 authorized=0 protocol_ready=0 rc=0 finalize_rc=0
  local deadline now key model claim_receipt tmux_adapter
  local termination_cause failure_stage=claim
  termination_cause=none
  metadata="$(ntm_swarm::_eval_helper inspect "$manifest" "$digest" "$directory")" || return
  NTM_EVAL_PYTHON="$(printf '%s\n' "$metadata" | jq -er '.python_executable')" || return
  NTM_EVAL_PYTHON_SHA256="$(printf '%s\n' "$metadata" | jq -er '.python_sha256')" || return
  export NTM_EVAL_PYTHON NTM_EVAL_PYTHON_SHA256
  client="$(printf '%s\n' "$metadata" | jq -er '.client')" || return
  model="$(printf '%s\n' "$metadata" | jq -er '.requested_model')" || return
  nonce="$(printf '%s\n' "$metadata" | jq -er '.nonce')" || return
  session="$(ntm_swarm::canonical_session "eval-${nonce}")" || return
  file="$(ntm_swarm::ownership_file "$session")" || return
  # Never borrow an operator session or recycle a prior eval ownership record.
  if [[ -e "$file" || -L "$file" ]] || ntm_swarm::_tmux has-session -t "=${session}" 2>/dev/null; then
    printf '%s\n' 'ntm-eval-startup:v1 stage=session code=collision' >&2
    ntm_swarm::_err 'eval requires a fresh unowned session name'
    return 3
  fi
  claim_receipt="$(ntm_swarm::_eval_helper claim "$manifest" "$digest" "$directory" \
    "$NTM_SWARM_DEFAULT_CONFIG" "$session" "$BASH" "$NTM_SWARM_SCRATCH_DIR")" || return
  ntm_swarm::_eval_arm_exit "$session" "$started" "$manifest" "$digest" "$directory" "$failure_stage"
  trap 'exit 130' INT
  trap 'exit 143' TERM
  trap 'exit 129' HUP
  deadline="$(printf '%s\n' "$claim_receipt" | jq -er '.expires_at | floor')" || rc=3
  tmux_adapter="$(printf '%s\n' "$claim_receipt" | jq -er '.tmux_adapter_path')" || rc=3
  key=cod
  [[ "$client" != agy ]] || key=agy
  if ((rc == 0)); then
    started=1
    failure_stage=spawn
    ntm_swarm::_eval_arm_exit "$session" "$started" "$manifest" "$digest" "$directory" "$failure_stage"
    # _spawn still creates, journals, binds and verifies exactly one owned pane.
    if NTM_TMUX_BINARY="$tmux_adapter" \
      ntm_swarm::spawn "$session" "${key}=1:${model}" plan argv 0 '' 0 \
      "$manifest" "$digest" "$directory" >&2; then
      failure_stage=bind
      ntm_swarm::_eval_arm_exit "$session" "$started" "$manifest" "$digest" "$directory" "$failure_stage"
      ntm_swarm::_eval_helper bind "$manifest" "$digest" "$directory" "$file" >/dev/null || rc=$?
    else
      rc=$?
    fi
  fi
  while ((rc == 0)); do
    failure_stage=deadline
    if ! now="$(date +%s)"; then
      rc=3
      break
    fi
    if ((now >= deadline)); then
      ntm_swarm::_err 'owned eval deadline expired; attempt remains spent'
      termination_cause=deadline_expired
      rc=6
      break
    fi
    if ((authorized == 0)) && [[ -f "${directory%/owner}/ready.json" || -L "${directory%/owner}/ready.json" ]] \
      && [[ -f "$directory/worker-start.json" || -L "$directory/worker-start.json" ]]; then
      failure_stage=authorize
      ntm_swarm::_eval_arm_exit "$session" "$started" "$manifest" "$digest" "$directory" "$failure_stage"
      ntm_swarm::_eval_helper authorize "$manifest" "$digest" "$directory" >/dev/null || {
        rc=$?
        break
      }
      authorized=1
    fi
    if ((protocol_ready == 0)) && [[ -f "${directory%/owner}/protocol-ready.json" || -L "${directory%/owner}/protocol-ready.json" ]]; then
      failure_stage=check
      ntm_swarm::_eval_arm_exit "$session" "$started" "$manifest" "$digest" "$directory" "$failure_stage"
      ntm_swarm::_eval_helper check "$manifest" "$digest" "$directory" >/dev/null || {
        rc=$?
        break
      }
      protocol_ready=1
    fi
    failure_stage=none
    ntm_swarm::_eval_arm_exit "$session" "$started" "$manifest" "$digest" "$directory" "$failure_stage"
    [[ ! -e "$directory/worker-exit.json" && ! -L "$directory/worker-exit.json" ]] || break
    sleep 0.1 || {
      rc=3
      break
    }
  done
  if ((rc != 0)) && [[ "$termination_cause" == none ]]; then
    termination_cause=owner_failure
  fi
  trap - EXIT
  trap '' INT TERM HUP
  ntm_swarm::_eval_finalize "$session" "$started" "$manifest" "$digest" "$directory" \
    "$termination_cause" "$failure_stage" || finalize_rc=$?
  trap - INT TERM HUP
  ntm_swarm::cleanup_handler
  ((finalize_rc == 0)) || return "$finalize_rc"
  ((authorized == 1 && protocol_ready == 1)) || rc=3
  return "$rc"
}
