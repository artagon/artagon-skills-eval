# shellcheck shell=bash
# Sourced Zero-Python NTM Swarm Coordinator Library (plugins/artagon-ntm-swarm/scripts/lib/ntm_coordinator.sh).
# Target: Bash 3.2+, jq, awk, git, openssl (macOS BSD / Linux coreutils).
# Role: Sourced 0644 library loaded on demand by `plugins/artagon-ntm-swarm/scripts/ntm-swarm.sh`.
# Caller-state contract: Never alters caller shell options, traps, IFS, or working directory.
# Strict U-05 / U-10 / U-11 Boundary:
# - Zero raw `tmux` invocations and zero direct `ntm` binary invocations.
# - 100% of status, generation verification, screen tailing, and dialog answering
#   route exclusively through `plugins/artagon-ntm-swarm/scripts/ntm-swarm.sh`.

if [[ -z "${NTM_COORD_VERSION:-}" ]]; then
  readonly NTM_COORD_VERSION="0.4.7"
  readonly NTM_COORD_DEFAULT_EFFORT="high"
  readonly NTM_COORD_DEFAULT_WATCH_ONLY='EVENT,EVENT-UNVERIFIED,EVENT-PENDING,REPORT,REPORT-STARTED,REPORT-INTERIM,REPORT-PENDING,REPORT-STALE,REPORT-REOPENED,REPORT-REPLACED,INVALID,PARTIAL,DONE-STALE-SEQ,PANE,DIALOG,DIALOG-CLEARED,ACK-TIMEOUT,CURSOR-GAP,BODY-QUARANTINED,NACK-BUDGET-EXHAUSTED,WATCH-BLOCKED,WATCH-WARN,WATCH-INFO'
fi

_COORD_SLUGS=()
_COORD_LANES=()
_COORD_PANES=()
_COORD_EFFORTS=()
_COORD_NONCES=()
_COORD_DLG_KEYS=()
_COORD_DLG_DIGESTS=()
_COORD_DISPATCH_MAILS=()
_COORD_DISPATCH_NONCES=()
_COORD_DISPATCH_TS=()

ntm_coord::err() {
  printf 'ntm-swarm: coordinator: error: %s\n' "$*" >&2
}

ntm_coord::canonical_name() {
  local lane="$1"
  local pane="$2"
  printf '%s%s\n' "${lane}" "${pane}"
}

ntm_coord::usage() {
  cat <<'EOF'
Usage: ntm-swarm.sh [--session NAME] <coordinator-subcommand> [options]

Coordinator Subcommands (effort=high mandatory):
  tree-capture <manifest_file>
      Capture HEAD + git status --porcelain=v1 + SHA-256 of dirty/untracked files.
  tree-verify <manifest_file>
      Verify current working tree matches <manifest_file> byte-for-byte.
  hashline-anchor <file> <start_line> <end_line>
      Emit git_blob_oid header and deterministic LINE#HASH|content lines.
  answer-dialogs --session SHORT_OR_FULL [--approve-permissions] [--front-door PATH] [%N ...]
      Inspect session-owned active panes via ntm-swarm.sh (live pane_started_at +
      generation_matches_record + tail) and answer supported modals via ntm-swarm.sh answer.
      Returns 5 if any consented/dismissible dialog remains unresolved after retry passes.
  dispatch-round --session FULL [--short-session SHORT] --swarm SWARM --round N \
      --lead LEAD --round-dir DIR --lanes SLUG:LANE:%N[@EFFORT][,...] [--effort high] \
      [--front-door PATH] [--report-schema SCHEMA]
      Validate inputs (enforcing effort=high), serialize envelopes with jq, write lanes.txt +
      lanes-meta.tsv with canonical name=<lane>%#, and send briefs via ntm-swarm.sh send.
  watch-round --round-dir DIR --lead LEAD --swarm SWARM [--lanes SLUG:LANE:%N[@EFFORT],...] \
      [--interval SEC] [--heartbeat SEC] [--timeout SEC] [--only SPEC] [--mail-after CURSOR] \
      [--validator PATH] [--front-door PATH] [--allow-unmanaged-round]
      Stream round watcher events (filtering unscoped raw MAIL by default via --only, with
      optional --mail-after cursor floor and opt-in --heartbeat SEC, default 0/off) with canonical
      name=<lane>%# and effort=<level> to stdout & events.log. Requires coordinator-private
      policy.env from dispatch-round (pass --allow-unmanaged-round only for manual/unmanaged
      rounds) and verifies .tree-baseline.manifest whenever armed.
  status-monitor --session SHORT_OR_FULL --swarm-dir DIR [--lanes SLUG:LANE:%N[@EFFORT],...] \
      [--interval SEC] [--auto-answer-dialogs] [--once] [--board] [--plan FILE] [--front-door PATH]
      Render live multi-lane status dashboard on state/digest changes (showing canonical
      NAME=<lane>%# and EFFORT) until STOP_STATUS_MONITOR or session cleanup.
      --board shows panes needing attention. --plan FILE adds checklist progress and implies --board.
EOF
}

ntm_coord::resolve_front_door() {
  local explicit="${1:-}"
  if [[ -n "${explicit}" ]]; then
    if [[ -x "${explicit}" ]]; then
      printf '%s\n' "${explicit}"
      return 0
    fi
    ntm_coord::err "explicit --front-door is not executable: ${explicit}"
    return 64
  fi
  local lib_dir parent_cand sibling_cand repo_cand
  lib_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)" || return 69
  parent_cand="${lib_dir}/../ntm-swarm.sh"
  if [[ -x "${parent_cand}" ]]; then
    printf '%s\n' "${parent_cand}"
    return 0
  fi
  sibling_cand="${lib_dir}/ntm-swarm.sh"
  if [[ -x "${sibling_cand}" ]]; then
    printf '%s\n' "${sibling_cand}"
    return 0
  fi
  repo_cand="plugins/artagon-ntm-swarm/scripts/ntm-swarm.sh"
  if [[ -x "${repo_cand}" ]]; then
    printf '%s\n' "${repo_cand}"
    return 0
  fi
  if command -v ntm-swarm >/dev/null 2>&1; then
    command -v ntm-swarm
    return 0
  fi
  ntm_coord::err "could not locate ntm-swarm.sh front door"
  return 69
}

ntm_coord::_sha256_file() {
  local hash_out
  if command -v sha256sum >/dev/null 2>&1; then
    hash_out="$(sha256sum -- "$1")" || return 1
  elif command -v shasum >/dev/null 2>&1; then
    hash_out="$(shasum -a 256 -- "$1")" || return 1
  else
    return 1
  fi
  printf '%s\n' "${hash_out%% *}"
}

ntm_coord::_sha256_str() {
  local hash_out
  if command -v sha256sum >/dev/null 2>&1; then
    hash_out="$(printf '%s' "$1" | sha256sum)" || return 1
  elif command -v shasum >/dev/null 2>&1; then
    hash_out="$(printf '%s' "$1" | shasum -a 256)" || return 1
  else
    return 1
  fi
  printf '%s\n' "${hash_out%% *}"
}

ntm_coord::_batch_sha256_files() {
  local nul_list="$1"
  [[ -s "${nul_list}" ]] || return 0
  if command -v sha256sum >/dev/null 2>&1; then
    xargs -0 sha256sum -- <"${nul_list}"
  elif command -v shasum >/dev/null 2>&1; then
    xargs -0 shasum -a 256 -- <"${nul_list}"
  else
    return 1
  fi
}

ntm_coord::_encode_manifest_path_into() {
  local __out_var="$1" __raw="$2"
  if [[ -z "${__raw}" || "${__raw}" == *$'\n'* || "${__raw}" == *$'\r'* || "${__raw}" == hex:* ]]; then
    local __hex
    __hex="$(printf '%s' "${__raw}" | od -An -tx1 | tr -d '[:space:]')"
    printf -v "${__out_var}" 'hex:%s' "${__hex}"
  else
    printf -v "${__out_var}" '%s' "${__raw}"
  fi
}

ntm_coord::_readlink_lossless_token() {
  local path="$1" raw=""
  # Use readlink -n (omits trailing delimiter on both BSD/macOS and GNU; BSD
  # readlink without -n suppresses trailing newlines in the target itself) and
  # append a non-newline sentinel so command substitution never strips trailing
  # newlines from the symlink target.
  raw="$(readlink -n -- "${path}" && printf 'x')" || return 1
  [[ "${raw}" == *x ]] || return 1
  raw="${raw%x}"
  if [[ -z "${raw}" || "${raw}" == *$'\n'* || "${raw}" == *$'\r'* || "${raw}" == *[[:space:]]* || "${raw}" == hex:* || "${raw}" == sha256:* ]]; then
    printf 'hex:%s\n' "$(printf '%s' "${raw}" | od -An -tx1 | tr -d '[:space:]')"
  else
    printf '%s\n' "${raw}"
  fi
}

ntm_coord::_batch_symlink_sizes() {
  local nul_list="$1"
  [[ -s "${nul_list}" ]] || return 0
  if stat -c '%s' / >/dev/null 2>&1; then
    xargs -0 stat -c '%s' -- <"${nul_list}"
  elif stat -f '%z' / >/dev/null 2>&1; then
    xargs -0 stat -f '%z' -- <"${nul_list}"
  else
    return 1
  fi
}

ntm_coord::_is_volatile_cache_path() {
  local p="$1" rest=""
  case "${p}" in
    .ntm/worktrees | .ntm/worktrees/* \
      | .ntm/protocol-retention | .ntm/protocol-retention/* \
      | .ntm/logs | .ntm/logs/* \
      | .ntm/pids | .ntm/pids/* \
      | .ntm/summaries | .ntm/summaries/* \
      | .ntm/human_inbox | .ntm/human_inbox/* \
      | .codex/.tmp | .codex/.tmp/* \
      | .codex/tmp | .codex/tmp/* \
      | .codex/sessions | .codex/sessions/* \
      | .codex/log | .codex/log/* \
      | .codex/sqlite | .codex/sqlite/* \
      | .claude/projects | .claude/projects/* \
      | .claude/todos | .claude/todos/* \
      | .claude/statsig | .claude/statsig/* \
      | .claude/shell-snapshots | .claude/shell-snapshots/* \
      | .claude/sessions | .claude/sessions/* \
      | .claude/session-env | .claude/session-env/* \
      | .claude/cache | .claude/cache/* \
      | .claude/backups | .claude/backups/* \
      | .claude/worktrees | .claude/worktrees/* \
      | .herdr-swarm | .herdr-swarm/*)
      return 0
      ;;
    .ntm/rate_limits.json)
      [[ ! -L "${p}" && -f "${p}" ]] && return 0
      ;;
    .codex/*.sqlite | .codex/*.sqlite-wal | .codex/*.sqlite-shm | .codex/*.sqlite-journal)
      rest="${p#.codex/}"
      if [[ "${rest}" != */* && ! -L "${p}" && -f "${p}" ]]; then
        return 0
      fi
      ;;
  esac
  return 1
}

ntm_coord::_is_git_control_path() {
  local p="$1" gcommon="$2" gdir="$3" hooks_path="${4:-}"
  case "${p}" in
    .git \
      | "${gcommon}/config" | "${gcommon}/hooks" | "${gcommon}/hooks/"* | "${gcommon}/info/exclude" \
      | "${gdir}/config" | "${gdir}/hooks" | "${gdir}/hooks/"* | "${gdir}/info/exclude")
      return 0
      ;;
  esac
  if [[ -n "${hooks_path}" ]]; then
    case "${p}" in
      "${hooks_path}" | "${hooks_path}/"*) return 0 ;;
    esac
  fi
  return 1
}

ntm_coord::_dir_dev_ino() {
  local target="$1"
  if stat -L -c '%d:%i' -- "${target}" >/dev/null 2>&1; then
    stat -L -c '%d:%i' -- "${target}"
  elif stat -L -f '%d:%i' -- "${target}" >/dev/null 2>&1; then
    stat -L -f '%d:%i' -- "${target}"
  else
    return 1
  fi
}

ntm_coord::_path_uid_mode() {
  local target="$1"
  if stat -c '%u %a' -- "${target}" >/dev/null 2>&1; then
    stat -c '%u %a' -- "${target}"
  elif stat -f '%u %Lp' -- "${target}" >/dev/null 2>&1; then
    stat -f '%u %Lp' -- "${target}"
  else
    return 1
  fi
}

ntm_coord::_round_dir_has_symlink_component() {
  local raw_dir="$1" clean="" cur="" comp="" tgt=""
  local -a parts=()
  clean="${raw_dir}"
  while [[ "${clean}" == */ && "${clean}" != "/" ]]; do
    clean="${clean%/}"
  done
  [[ -n "${clean}" ]] || return 1
  [[ -L "${clean}" ]] && return 0
  if [[ "${clean}" == /* ]]; then
    local rest="${clean#/}" idx=0
    IFS='/' read -r -a parts <<<"${rest}"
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

ntm_coord::_record_symlink_target_tree() {
  local dpath="$1" out_file="$2" visited="${3:-,}" logical_root="${4:-$1}"
  local root_key="" sub_tmp="" sub="" sub_rel="" logical="" safe_sub="" sha="" exec_bit="" sub_tok="" nested_dir="" safe_nested="" nested_key="" rc=0
  if ! root_key="$(ntm_coord::_dir_dev_ino "${dpath}")" || [[ -z "${root_key}" ]]; then
    return 1
  fi
  if [[ "${visited}" == *",${root_key},"* ]]; then
    return 0
  fi
  visited="${visited}${root_key},"
  sub_tmp="$(mktemp "${TMPDIR:-/tmp}/ntm-coord-symtree.XXXXXX")" || return 1
  if ! find -P "${dpath}/." \( -type f -o -type l \) -print0 >"${sub_tmp}"; then
    rm -f -- "${sub_tmp}"
    return 1
  fi
  while IFS= read -r -d '' sub; do
    [[ -n "${sub}" ]] || continue
    sub_rel="${sub#"${dpath}/./"}"
    logical="${logical_root}/${sub_rel}"
    if ntm_coord::_is_volatile_cache_path "${logical}"; then
      continue
    fi
    ntm_coord::_encode_manifest_path_into safe_sub "${logical}"
    if [[ -L "${sub}" ]]; then
      if ! sub_tok="$(ntm_coord::_readlink_lossless_token "${sub}")"; then
        rc=1
        break
      fi
      printf 'DENY_SYMLINK_TARGET sym %s %s\n' "${sub_tok}" "${safe_sub}" >>"${out_file}"
      if [[ -f "${sub}" ]]; then
        exec_bit="0"
        [[ -x "${sub}" ]] && exec_bit="1"
        if ! sha="$(ntm_coord::_sha256_file "${sub}")" || [[ ! "${sha}" =~ ^[0-9a-f]{64}$ ]]; then
          rc=1
          break
        fi
        printf 'DENY_SYMLINK_TARGET symfile x=%s %s %s\n' "${exec_bit}" "${sha}" "${safe_sub}" >>"${out_file}"
      elif [[ -d "${sub}" ]]; then
        if ! nested_dir="$(cd -P -- "${sub}" 2>/dev/null && pwd -P && printf 'x')" || [[ "${nested_dir}" != *$'\nx' ]]; then
          rc=1
          break
        fi
        nested_dir="${nested_dir%$'\nx'}"
        ntm_coord::_encode_manifest_path_into safe_nested "${nested_dir}"
        if ! nested_key="$(ntm_coord::_dir_dev_ino "${sub}")" || [[ -z "${nested_key}" ]]; then
          rc=1
          break
        fi
        if [[ "${visited}" == *",${nested_key},"* ]]; then
          printf 'DENY_SYMLINK_TARGET symdir_cycle %s %s\n' "${safe_nested}" "${safe_sub}" >>"${out_file}"
        else
          printf 'DENY_SYMLINK_TARGET symdir %s %s\n' "${safe_nested}" "${safe_sub}" >>"${out_file}"
          if ! ntm_coord::_record_symlink_target_tree "${nested_dir}" "${out_file}" "${visited}" "${logical}"; then
            rc=1
            break
          fi
        fi
      elif [[ ! -e "${sub}" ]]; then
        printf 'DENY_SYMLINK_TARGET symmissing %s\n' "${safe_sub}" >>"${out_file}"
      else
        printf 'DENY_SYMLINK_TARGET symspecial %s\n' "${safe_sub}" >>"${out_file}"
      fi
    elif [[ -f "${sub}" ]]; then
      exec_bit="0"
      [[ -x "${sub}" ]] && exec_bit="1"
      if ! sha="$(ntm_coord::_sha256_file "${sub}")" || [[ ! "${sha}" =~ ^[0-9a-f]{64}$ ]]; then
        rc=1
        break
      fi
      printf 'DENY_SYMLINK_TARGET file x=%s %s %s\n' "${exec_bit}" "${sha}" "${safe_sub}" >>"${out_file}"
    fi
  done <"${sub_tmp}"
  rm -f -- "${sub_tmp}"
  return "${rc}"
}

ntm_coord::_coord_state_root() {
  if [[ -n "${NTM_COORD_STATE_DIR:-}" ]]; then
    printf '%s\n' "${NTM_COORD_STATE_DIR}"
  else
    printf '%s/art-swarm/ntm-rounds\n' "${XDG_STATE_HOME:-${HOME}/.local/state}"
  fi
}

ntm_coord::_coord_state_has_symlink_component() {
  local state_root="$1" round_state_dir="$2"
  shift 2
  if [[ -z "${NTM_COORD_STATE_DIR:-}" ]]; then
    local art_swarm_dir="${XDG_STATE_HOME:-${HOME}/.local/state}/art-swarm"
    [[ -L "${art_swarm_dir}" ]] && return 0
  fi
  [[ -L "${state_root}" || -L "${round_state_dir}" ]] && return 0
  local f=""
  for f in "$@"; do
    [[ -n "${f}" && -L "${f}" ]] && return 0
  done
  return 1
}

ntm_coord::_write_round_policy() {
  local round_dir="$1" swarm="$2" round="$3" schema="$4" require_tree_verify="$5" baseline_sha="$6"
  local lanes_sha="${7:-}" strict_review="${8:-0}" lanes_meta_sha="${9:-}"
  local abs_round_dir="" round_key="" state_root="" round_state_dir="" policy_file="" tmp_policy=""
  if ntm_coord::_round_dir_has_symlink_component "${round_dir}"; then
    ntm_coord::err "round directory must not be a symlink or traverse symlink ancestors: ${round_dir}"
    return 1
  fi
  abs_round_dir="$(cd -P -- "${round_dir}" && pwd -P)" || return 1
  round_key="$(ntm_coord::_sha256_str "${abs_round_dir}")" || return 1
  state_root="$(ntm_coord::_coord_state_root)"
  round_state_dir="${state_root}/${round_key}"
  policy_file="${round_state_dir}/policy.env"
  if ntm_coord::_coord_state_has_symlink_component "${state_root}" "${round_state_dir}" "${policy_file}"; then
    ntm_coord::err "coordinator state path must not be a symlink: ${round_state_dir}"
    return 1
  fi
  (umask 077 && mkdir -p -- "${round_state_dir}") || return 1
  chmod 0700 "${state_root}" "${round_state_dir}" || return 1
  if ntm_coord::_coord_state_has_symlink_component "${state_root}" "${round_state_dir}" "${policy_file}"; then
    ntm_coord::err "coordinator state path must not be a symlink: ${round_state_dir}"
    return 1
  fi
  tmp_policy="$(umask 077 && mktemp "${round_state_dir}/policy.env.tmp.XXXXXX")" || return 1
  {
    printf 'version=1\n'
    printf 'round_dir=%s\n' "${abs_round_dir}"
    printf 'swarm=%s\n' "${swarm}"
    printf 'round=%s\n' "${round}"
    printf 'schema=%s\n' "${schema}"
    printf 'strict_review=%s\n' "${strict_review}"
    printf 'require_tree_verify=%s\n' "${require_tree_verify}"
    printf 'tree_baseline_sha256=%s\n' "${baseline_sha}"
    printf 'lanes_sha256=%s\n' "${lanes_sha}"
    printf 'lanes_meta_sha256=%s\n' "${lanes_meta_sha}"
  } >"${tmp_policy}" || { rm -f -- "${tmp_policy}"; return 1; }
  chmod 0600 "${tmp_policy}" || { rm -f -- "${tmp_policy}"; return 1; }
  mv -f -- "${tmp_policy}" "${policy_file}" || { rm -f -- "${tmp_policy}"; return 1; }
}

ntm_coord::_render_lanes_file_body() {
  local swarm="$1" round="$2" lanes_schema="$3" session="$4" round_effort="$5"
  local mail_after="$6" require_tree_verify="$7" baseline_sha="$8" include_end="$9"
  local with_sidecar="${10}"
  local i=0
  printf '# swarm=%s round=%s schema=%s session=%s effort=%s' \
    "${swarm}" "${round}" "${lanes_schema}" "${session}" "${round_effort}"
  if [[ -n "${mail_after}" ]]; then
    printf ' mail_after=%s' "${mail_after}"
  fi
  if ((require_tree_verify == 1)); then
    printf ' require_tree_verify=1'
    if [[ -n "${baseline_sha}" ]]; then
      printf ' tree_baseline_sha256=%s' "${baseline_sha}"
    fi
  fi
  printf '\n'
  for ((i = 0; i < ${#_COORD_SLUGS[@]}; i++)); do
    if ((with_sidecar == 1)); then
      printf '%s:%s %s %s %s %s %s report=%s.md sidecar=%s.manifest.json\n' \
        "${_COORD_SLUGS[i]}" "${_COORD_LANES[i]}" "${_COORD_PANES[i]}" "${_COORD_DISPATCH_NONCES[i]}" \
        "${_COORD_DISPATCH_TS[i]}" "${session}" "${_COORD_DISPATCH_MAILS[i]}" "${_COORD_SLUGS[i]}" "${_COORD_SLUGS[i]}"
    else
      printf '%s:%s %s %s %s %s %s report=%s.md\n' \
        "${_COORD_SLUGS[i]}" "${_COORD_LANES[i]}" "${_COORD_PANES[i]}" "${_COORD_DISPATCH_NONCES[i]}" \
        "${_COORD_DISPATCH_TS[i]}" "${session}" "${_COORD_DISPATCH_MAILS[i]}" "${_COORD_SLUGS[i]}"
    fi
  done
  if ((include_end == 1)); then
    printf 'END\n'
  fi
}

ntm_coord::_render_lanes_meta_body() {
  local i=0 cname=""
  printf '# slug\tlane\tpane\tname\teffort\tnonce\tmail\n'
  for ((i = 0; i < ${#_COORD_SLUGS[@]}; i++)); do
    cname="$(ntm_coord::canonical_name "${_COORD_LANES[i]}" "${_COORD_PANES[i]}")"
    printf '%s\t%s\t%s\t%s\t%s\t%s\t%s\n' \
      "${_COORD_SLUGS[i]}" "${_COORD_LANES[i]}" "${_COORD_PANES[i]}" "${cname}" \
      "${_COORD_EFFORTS[i]}" "${_COORD_DISPATCH_NONCES[i]}" "${_COORD_DISPATCH_MAILS[i]}"
  done
}

# R3-M12: Render authoritative lanes.authoritative.txt & lanes-meta.authoritative.tsv
# directly from coordinator memory into coordinator-private 0700/0600 state, pin
# their SHA-256 digests in policy.env, and mirror OUT to ROUND_DIR (never reading
# back from lane-writable ROUND_DIR).
ntm_coord::_publish_round_metadata() {
  local round_dir="$1" swarm="$2" round="$3" lanes_schema="$4" session="$5" round_effort="$6"
  local mail_after="$7" require_tree_verify="$8" baseline_sha="$9" include_end="${10}"
  local with_sidecar="${11}" strict_review="${12}" write_meta="${13}"
  local abs_round_dir="" round_key="" state_root="" round_state_dir=""
  local auth_lanes="" auth_meta="" tmp_lanes="" tmp_meta="" lanes_sha="" lanes_meta_sha=""
  local rd_lanes_tmp="" rd_meta_tmp=""
  if ntm_coord::_round_dir_has_symlink_component "${round_dir}"; then
    ntm_coord::err "round directory must not be a symlink or traverse symlink ancestors: ${round_dir}"
    return 1
  fi
  abs_round_dir="$(cd -P -- "${round_dir}" && pwd -P)" || return 1
  round_key="$(ntm_coord::_sha256_str "${abs_round_dir}")" || return 1
  state_root="$(ntm_coord::_coord_state_root)"
  round_state_dir="${state_root}/${round_key}"
  auth_lanes="${round_state_dir}/lanes.authoritative.txt"
  auth_meta="${round_state_dir}/lanes-meta.authoritative.tsv"
  if ntm_coord::_coord_state_has_symlink_component "${state_root}" "${round_state_dir}" "${auth_lanes}" "${auth_meta}"; then
    ntm_coord::err "coordinator state path must not be a symlink: ${round_state_dir}"
    return 1
  fi
  (umask 077 && mkdir -p -- "${round_state_dir}") || return 1
  chmod 0700 "${state_root}" "${round_state_dir}" || return 1

  tmp_lanes="$(umask 077 && mktemp "${round_state_dir}/lanes.auth.tmp.XXXXXX")" || return 1
  ntm_coord::_render_lanes_file_body "${swarm}" "${round}" "${lanes_schema}" "${session}" \
    "${round_effort}" "${mail_after}" "${require_tree_verify}" "${baseline_sha}" \
    "${include_end}" "${with_sidecar}" >"${tmp_lanes}" || { rm -f -- "${tmp_lanes}"; return 1; }
  chmod 0600 "${tmp_lanes}" || { rm -f -- "${tmp_lanes}"; return 1; }
  mv -f -- "${tmp_lanes}" "${auth_lanes}" || { rm -f -- "${tmp_lanes}"; return 1; }
  lanes_sha="$(ntm_coord::_sha256_file "${auth_lanes}")" || return 1
  if [[ ! "${lanes_sha}" =~ ^[0-9a-f]{64}$ ]]; then
    return 1
  fi

  if ((write_meta == 1)) || [[ ! -f "${auth_meta}" ]]; then
    tmp_meta="$(umask 077 && mktemp "${round_state_dir}/lanes-meta.auth.tmp.XXXXXX")" || return 1
    ntm_coord::_render_lanes_meta_body >"${tmp_meta}" || { rm -f -- "${tmp_meta}"; return 1; }
    chmod 0600 "${tmp_meta}" || { rm -f -- "${tmp_meta}"; return 1; }
    mv -f -- "${tmp_meta}" "${auth_meta}" || { rm -f -- "${tmp_meta}"; return 1; }
  fi
  lanes_meta_sha="$(ntm_coord::_sha256_file "${auth_meta}")" || return 1
  if [[ ! "${lanes_meta_sha}" =~ ^[0-9a-f]{64}$ ]]; then
    return 1
  fi

  ntm_coord::_write_round_policy "${round_dir}" "${swarm}" "${round}" "${lanes_schema}" \
    "${require_tree_verify}" "${baseline_sha}" "${lanes_sha}" "${strict_review}" "${lanes_meta_sha}" || return 1

  if ((write_meta == 1)); then
    if [[ -L "${round_dir}/lanes-meta.tsv" ]]; then
      ntm_coord::err "refusing to overwrite symlinked lanes-meta.tsv: ${round_dir}/lanes-meta.tsv"
      return 1
    fi
    rd_meta_tmp="$(mktemp "${round_dir}/lanes-meta.tsv.tmp.XXXXXX")" || return 1
    cat -- "${auth_meta}" >"${rd_meta_tmp}" || { rm -f -- "${rd_meta_tmp}"; return 1; }
    mv -f -- "${rd_meta_tmp}" "${round_dir}/lanes-meta.tsv" || { rm -f -- "${rd_meta_tmp}"; return 1; }
  fi
  if [[ -L "${round_dir}/lanes.txt" ]]; then
    ntm_coord::err "refusing to overwrite symlinked lanes.txt: ${round_dir}/lanes.txt"
    return 1
  fi
  rd_lanes_tmp="$(mktemp "${round_dir}/lanes.txt.tmp.XXXXXX")" || return 1
  cat -- "${auth_lanes}" >"${rd_lanes_tmp}" || { rm -f -- "${rd_lanes_tmp}"; return 1; }
  mv -f -- "${rd_lanes_tmp}" "${round_dir}/lanes.txt" || { rm -f -- "${rd_lanes_tmp}"; return 1; }
}

ntm_coord::tree_snapshot() (
  local root root_phys head_oid git_dir git_common_dir config_wt
  local status_tmp="" reg_batch_tmp="" reg_meta_tmp="" reg_hash_tmp=""
  local deny_tmp="" deny_reg_batch_tmp="" deny_reg_meta_tmp="" deny_hash_tmp=""
  local deny_sym_batch_tmp="" deny_sym_meta_tmp="" deny_sym_targets_tmp="" deny_sym_sizes_tmp="" deny_sym_batch_out_tmp="" deny_out_tmp=""
  local deny_sym_dir_batch_tmp="" deny_sym_dir_meta_tmp="" deny_sym_dir_resolved_tmp="" deny_ig_tmp=""
  trap 'rm -f -- "${status_tmp}" "${reg_batch_tmp}" "${reg_meta_tmp}" "${reg_hash_tmp}" "${deny_tmp}" "${deny_reg_batch_tmp}" "${deny_reg_meta_tmp}" "${deny_hash_tmp}" "${deny_sym_batch_tmp}" "${deny_sym_meta_tmp}" "${deny_sym_targets_tmp}" "${deny_sym_sizes_tmp}" "${deny_sym_batch_out_tmp}" "${deny_out_tmp}" "${deny_sym_dir_batch_tmp}" "${deny_sym_dir_meta_tmp}" "${deny_sym_dir_resolved_tmp}" "${deny_ig_tmp}"' EXIT

  root="$(git rev-parse --show-toplevel)" || exit 1
  cd "${root}" || exit 1
  root_phys="$(pwd -P)" || exit 1
  head_oid="$(git rev-parse HEAD)" || exit 1
  [[ "${head_oid}" =~ ^[0-9a-f]{40}$ ]] || exit 1
  git_dir="$(git rev-parse --git-dir)" || exit 1
  git_common_dir="$(git rev-parse --git-common-dir)" || exit 1
  config_wt="$(git rev-parse --git-path config.worktree 2>/dev/null || true)"

  local custom_hooks_path="" hooks_cfg_rc=0 hooks_raw="" safe_hooks=""
  if hooks_raw="$(git config --path --get core.hooksPath 2>/dev/null && printf 'x')"; then
    hooks_cfg_rc=0
  else
    hooks_cfg_rc=$?
  fi
  if ((hooks_cfg_rc == 0)); then
    [[ "${hooks_raw}" == *$'\nx' ]] || exit 1
    custom_hooks_path="${hooks_raw%$'\nx'}"
    while [[ "${custom_hooks_path}" == */ && "${custom_hooks_path}" != "/" ]]; do
      custom_hooks_path="${custom_hooks_path%/}"
    done
    if [[ -n "${custom_hooks_path}" && "${custom_hooks_path}" == -* ]]; then
      custom_hooks_path="./${custom_hooks_path}"
    fi
  elif ((hooks_cfg_rc != 1)); then
    exit 1
  fi

  status_tmp="$(mktemp "${TMPDIR:-/tmp}/ntm-coord-gitstatus.XXXXXX")" || exit 1
  reg_batch_tmp="$(mktemp "${TMPDIR:-/tmp}/ntm-coord-regbatch.XXXXXX")" || exit 1
  reg_meta_tmp="$(mktemp "${TMPDIR:-/tmp}/ntm-coord-regmeta.XXXXXX")" || exit 1
  reg_hash_tmp="$(mktemp "${TMPDIR:-/tmp}/ntm-coord-reghash.XXXXXX")" || exit 1
  if ! git status --porcelain=v1 -uall -z >"${status_tmp}"; then
    exit 1
  fi

  printf 'HEAD %s\n' "${head_oid}"
  if ((hooks_cfg_rc == 0)); then
    if [[ -n "${custom_hooks_path}" ]]; then
      ntm_coord::_encode_manifest_path_into safe_hooks "${custom_hooks_path}"
      if [[ -L "${custom_hooks_path}" || -e "${custom_hooks_path}" ]]; then
        printf 'HOOKS_PATH present %s\n' "${safe_hooks}"
      else
        printf 'HOOKS_PATH absent %s\n' "${safe_hooks}"
      fi
    else
      printf 'HOOKS_PATH empty\n'
    fi
  fi

  local entry status path sha orig_path safe_path safe_target snap_rc=0 exec_bit=""
  local bs='\'
  {
    while IFS= read -r -d '' entry; do
      status="${entry:0:2}"
      path="${entry:3}"
      # R2-m19: Apply volatile runtime cache exclusions to untracked git status
      # entries too (while retaining full visibility for tracked entries).
      if [[ "${status}" == "??" ]] && ntm_coord::_is_volatile_cache_path "${path}"; then
        continue
      fi
      case "${status}" in
        R* | C*)
          if ! IFS= read -r -d '' orig_path; then
            snap_rc=1
            break
          fi
          printf 'REN %s %s -> %s\n' "${status}" "${orig_path}" "${path}"
          ;;
      esac
      if [[ -L "${path}" ]]; then
        if ! safe_target="$(ntm_coord::_readlink_lossless_token "${path}")"; then
          snap_rc=1
          break
        fi
        printf 'SYM %s %s %s\n' "${status}" "${safe_target}" "${path}"
      elif [[ -f "${path}" ]]; then
        if [[ "${path}" == *$'\n'* || "${path}" == *$'\r'* || "${path}" == *"${bs}"* ]]; then
          if ! sha="$(ntm_coord::_sha256_file "${path}")" || [[ ! "${sha}" =~ ^[0-9a-f]{64}$ ]]; then
            snap_rc=1
            break
          fi
          printf 'REG %s %s %s\n' "${status}" "${sha}" "${path}"
        else
          printf '%s\0' "${path}" >&5
          printf '%s %s\n' "${status}" "${path}" >&6
        fi
      elif [[ -d "${path}" ]]; then
        printf 'DIR %s %s\n' "${status}" "${path}"
      else
        printf 'DEL %s %s\n' "${status}" "${path}"
      fi
    done <"${status_tmp}"
  } 5>"${reg_batch_tmp}" 6>"${reg_meta_tmp}"
  ((snap_rc == 0)) || exit "${snap_rc}"

  if [[ -s "${reg_batch_tmp}" ]]; then
    if ! ntm_coord::_batch_sha256_files "${reg_batch_tmp}" >"${reg_hash_tmp}"; then
      exit 1
    fi
    if ! LC_ALL=C awk '
      NR == FNR {
        meta_n++
        m_status[meta_n] = substr($0, 1, 2)
        m_path[meta_n] = substr($0, 4)
        next
      }
      {
        hash_n++
        if (hash_n > meta_n) { err = 1; exit 1 }
        sha = substr($0, 1, 64)
        h_path = substr($0, 67)
        if (sha !~ /^[0-9a-f]{64}$/ || h_path != m_path[hash_n]) { err = 1; exit 1 }
        printf "REG %s %s %s\n", m_status[hash_n], sha, m_path[hash_n]
      }
      END {
        if (err || hash_n != meta_n) exit 1
      }
    ' "${reg_meta_tmp}" "${reg_hash_tmp}"; then
      exit 1
    fi
  fi

  # Explicit deny-list sweep across gitignored/internal control directories
  # (resolving linked-worktree <git_common_dir>/{config,hooks,info/exclude} and
  # <git_dir>/{config,config.worktree,hooks}, plus .claude, .codex, .agents, .ntm
  # while pruning volatile runtime caches/databases) so review-round tree-verify
  # detects unauthorized hook, settings, or project-persona writes in <2s.
  deny_tmp="$(mktemp "${TMPDIR:-/tmp}/ntm-coord-denypaths.XXXXXX")" || exit 1
  deny_reg_batch_tmp="$(mktemp "${TMPDIR:-/tmp}/ntm-coord-denybatch.XXXXXX")" || exit 1
  deny_reg_meta_tmp="$(mktemp "${TMPDIR:-/tmp}/ntm-coord-denymeta.XXXXXX")" || exit 1
  deny_hash_tmp="$(mktemp "${TMPDIR:-/tmp}/ntm-coord-denyhash.XXXXXX")" || exit 1
  deny_sym_batch_tmp="$(mktemp "${TMPDIR:-/tmp}/ntm-coord-denysymbatch.XXXXXX")" || exit 1
  deny_sym_meta_tmp="$(mktemp "${TMPDIR:-/tmp}/ntm-coord-denysymmeta.XXXXXX")" || exit 1
  deny_sym_targets_tmp="$(mktemp "${TMPDIR:-/tmp}/ntm-coord-denysymtgt.XXXXXX")" || exit 1
  deny_sym_sizes_tmp="$(mktemp "${TMPDIR:-/tmp}/ntm-coord-denysymsz.XXXXXX")" || exit 1
  deny_sym_batch_out_tmp="$(mktemp "${TMPDIR:-/tmp}/ntm-coord-denysymout.XXXXXX")" || exit 1
  deny_out_tmp="$(mktemp "${TMPDIR:-/tmp}/ntm-coord-denyout.XXXXXX")" || exit 1
  deny_sym_dir_batch_tmp="$(mktemp "${TMPDIR:-/tmp}/ntm-coord-denysymdirbatch.XXXXXX")" || exit 1
  deny_sym_dir_meta_tmp="$(mktemp "${TMPDIR:-/tmp}/ntm-coord-denysymdirmeta.XXXXXX")" || exit 1
  deny_sym_dir_resolved_tmp="$(mktemp "${TMPDIR:-/tmp}/ntm-coord-denysymdirres.XXXXXX")" || exit 1
  deny_ig_tmp="$(mktemp "${TMPDIR:-/tmp}/ntm-coord-denyig.XXXXXX")" || exit 1

  local -a deny_targets=()
  if [[ -f .git || -L .git ]]; then
    deny_targets+=(".git")
  fi
  deny_targets+=(
    "${git_common_dir}/config"
    "${git_common_dir}/hooks"
    "${git_common_dir}/info/exclude"
  )
  if [[ "${git_dir}" != "${git_common_dir}" ]]; then
    deny_targets+=(
      "${git_dir}/config"
      "${git_dir}/hooks"
      "${git_dir}/info/exclude"
    )
  fi
  if [[ -n "${config_wt}" ]]; then
    deny_targets+=("${config_wt}")
  fi
  if [[ -n "${custom_hooks_path}" ]] \
    && [[ "${custom_hooks_path}" != "${git_common_dir}/hooks" && "${custom_hooks_path}" != "${git_dir}/hooks" ]]; then
    deny_targets+=("${custom_hooks_path}")
  fi
  deny_targets+=(.claude .codex .agents .ntm)

  local dtarget dpath sym_count=0 sym_dir_count=0
  {
    for dtarget in "${deny_targets[@]}"; do
      if [[ -L "${dtarget}" || -f "${dtarget}" ]]; then
        printf '%s\0' "${dtarget}"
      elif [[ -d "${dtarget}" ]]; then
        if ! find -P "${dtarget}" \
          \( \
            -path '.ntm/worktrees' -o -path '.ntm/worktrees/*' \
            -o -path '.ntm/protocol-retention' -o -path '.ntm/protocol-retention/*' \
            -o -path '.ntm/logs' -o -path '.ntm/logs/*' \
            -o -path '.ntm/pids' -o -path '.ntm/pids/*' \
            -o -path '.ntm/summaries' -o -path '.ntm/summaries/*' \
            -o -path '.ntm/human_inbox' -o -path '.ntm/human_inbox/*' \
            -o \( -type f -path '.ntm/rate_limits.json' \) \
            -o -path '.codex/.tmp' -o -path '.codex/.tmp/*' \
            -o -path '.codex/tmp' -o -path '.codex/tmp/*' \
            -o -path '.codex/sessions' -o -path '.codex/sessions/*' \
            -o -path '.codex/log' -o -path '.codex/log/*' \
            -o -path '.codex/sqlite' -o -path '.codex/sqlite/*' \
            -o \( -type f -path '.codex/*' ! -path '.codex/*/*' \( -name '*.sqlite' -o -name '*.sqlite-wal' -o -name '*.sqlite-shm' -o -name '*.sqlite-journal' \) \) \
            -o -path '.claude/projects' -o -path '.claude/projects/*' \
            -o -path '.claude/todos' -o -path '.claude/todos/*' \
            -o -path '.claude/statsig' -o -path '.claude/statsig/*' \
            -o -path '.claude/shell-snapshots' -o -path '.claude/shell-snapshots/*' \
            -o -path '.claude/sessions' -o -path '.claude/sessions/*' \
            -o -path '.claude/session-env' -o -path '.claude/session-env/*' \
            -o -path '.claude/cache' -o -path '.claude/cache/*' \
            -o -path '.claude/backups' -o -path '.claude/backups/*' \
            -o -path '.claude/worktrees' -o -path '.claude/worktrees/*' \
            -o -path '.herdr-swarm' -o -path '.herdr-swarm/*' \
          \) -prune \
          -o \( -type f -o -type l \) -print0; then
          exit 1
        fi
      fi
    done
  } >"${deny_tmp}"

  {
    while IFS= read -r -d '' dpath; do
      [[ -n "${dpath}" ]] || continue
      if [[ -L "${dpath}" ]]; then
        ntm_coord::_encode_manifest_path_into safe_path "${dpath}"
        if [[ "${dpath}" == *$'\n'* || "${dpath}" == *$'\r'* || "${dpath}" == hex:* ]]; then
          if ! safe_target="$(ntm_coord::_readlink_lossless_token "${dpath}")"; then
            snap_rc=1
            break
          fi
          printf 'DENY_SYM %s %s\n' "${safe_target}" "${safe_path}" >&8
        else
          printf '%s\0' "${dpath}" >&7
          printf '%s\n' "${dpath}" >&9
          sym_count=$((sym_count + 1))
        fi
        # R2-M13: Bind resolved symlink target content + executable mode (file)
        # or canonical directory + contents (dir) so target mutations are caught.
        if [[ -f "${dpath}" ]]; then
          exec_bit="0"
          [[ -x "${dpath}" ]] && exec_bit="1"
          if ! sha="$(ntm_coord::_sha256_file "${dpath}")" || [[ ! "${sha}" =~ ^[0-9a-f]{64}$ ]]; then
            snap_rc=1
            break
          fi
          printf 'DENY_SYMLINK_TARGET file x=%s %s %s\n' "${exec_bit}" "${sha}" "${safe_path}" >&8
        elif [[ -d "${dpath}" ]]; then
          printf '%s\0' "${dpath}" >&3
          if [[ "${dpath}" != *$'\n'* && "${dpath}" != *$'\r'* && "${dpath}" != hex:* ]]; then
            printf '%s\n' "${dpath}" >&4
            sym_dir_count=$((sym_dir_count + 1))
          fi
        elif [[ ! -e "${dpath}" ]]; then
          printf 'DENY_SYMLINK_TARGET missing %s\n' "${safe_path}" >&8
        else
          printf 'DENY_SYMLINK_TARGET special %s\n' "${safe_path}" >&8
        fi
      elif [[ -f "${dpath}" ]]; then
        if { [[ "${dpath}" == "${git_common_dir}/hooks/"* || "${dpath}" == "${git_dir}/hooks/"* ]] \
          || { [[ -n "${custom_hooks_path}" ]] && [[ "${dpath}" == "${custom_hooks_path}" || "${dpath}" == "${custom_hooks_path}/"* ]]; }; } \
          && [[ -x "${dpath}" ]]; then
          ntm_coord::_encode_manifest_path_into safe_path "${dpath}"
          printf 'DENY_EXEC %s\n' "${safe_path}" >&8
        fi
        if [[ "${dpath}" == *$'\n'* || "${dpath}" == *$'\r'* || "${dpath}" == *"${bs}"* || "${dpath}" == hex:* ]]; then
          ntm_coord::_encode_manifest_path_into safe_path "${dpath}"
          if ! sha="$(ntm_coord::_sha256_file "${dpath}")" || [[ ! "${sha}" =~ ^[0-9a-f]{64}$ ]]; then
            snap_rc=1
            break
          fi
          printf 'DENY_REG %s %s\n' "${sha}" "${safe_path}" >&8
        else
          printf '%s\0' "${dpath}" >&5
          printf '%s\n' "${dpath}" >&6
        fi
      fi
    done <"${deny_tmp}"
  } 3>"${deny_sym_dir_batch_tmp}" 4>"${deny_sym_dir_meta_tmp}" 5>"${deny_reg_batch_tmp}" 6>"${deny_reg_meta_tmp}" 7>"${deny_sym_batch_tmp}" 8>"${deny_out_tmp}" 9>"${deny_sym_meta_tmp}"

  if ((snap_rc == 0 && sym_count > 0)); then
    local sym_lines=0 sym_size_lines=0
    if xargs -0 readlink -- <"${deny_sym_batch_tmp}" >"${deny_sym_targets_tmp}" 2>/dev/null \
      && ntm_coord::_batch_symlink_sizes "${deny_sym_batch_tmp}" >"${deny_sym_sizes_tmp}" 2>/dev/null \
      && sym_lines="$(wc -l <"${deny_sym_targets_tmp}" | tr -d '[:space:]')" \
      && sym_size_lines="$(wc -l <"${deny_sym_sizes_tmp}" | tr -d '[:space:]')" \
      && ((sym_lines == sym_count && sym_size_lines == sym_count)) \
      && ! LC_ALL=C grep -qE '^$|[[:space:]]|^(hex|sha256):' "${deny_sym_targets_tmp}" \
      && LC_ALL=C awk '
        FNR == 1 { f++ }
        f == 1 { n++; p[n] = $0; next }
        f == 2 {
          s_n++
          if ($0 !~ /^[0-9]+$/) { err = 1; exit 1 }
          sz[s_n] = $0 + 0
          next
        }
        {
          k++
          if (k > n || k > s_n || length($0) != sz[k]) { err = 1; exit 1 }
          printf "DENY_SYM %s %s\n", $0, p[k]
        }
        END { if (err || s_n != n || k != n) exit 1 }
      ' "${deny_sym_meta_tmp}" "${deny_sym_sizes_tmp}" "${deny_sym_targets_tmp}" >"${deny_sym_batch_out_tmp}"; then
      cat -- "${deny_sym_batch_out_tmp}" >>"${deny_out_tmp}" || snap_rc=1
    else
      # Lossless fallback for symlinks whose targets contain whitespace, CR,
      # newlines (including trailing newlines), or reserved prefixes.
      {
        while IFS= read -r -d '' dpath; do
          [[ -n "${dpath}" ]] || continue
          if ! safe_target="$(ntm_coord::_readlink_lossless_token "${dpath}")"; then
            snap_rc=1
            break
          fi
          printf 'DENY_SYM %s %s\n' "${safe_target}" "${dpath}"
        done <"${deny_sym_batch_tmp}"
      } >>"${deny_out_tmp}"
    fi
  fi

  if ((snap_rc == 0)) && [[ -s "${deny_sym_dir_batch_tmp}" ]]; then
    local -a in_repo_sym_dirs=()
    local sym_dir_lines=0 batch_res_ok=0 resolved_dir="" safe_resolved="" rel_resolved=""
    if ((sym_dir_count > 0)) && command -v realpath >/dev/null 2>&1 \
      && xargs -0 realpath -- <"${deny_sym_dir_batch_tmp}" >"${deny_sym_dir_resolved_tmp}" 2>/dev/null \
      && sym_dir_lines="$(wc -l <"${deny_sym_dir_resolved_tmp}" | tr -d '[:space:]')" \
      && ((sym_dir_lines == sym_dir_count)) \
      && ! LC_ALL=C grep -q $'\r' "${deny_sym_dir_resolved_tmp}"; then
      batch_res_ok=1
    fi
    if ((batch_res_ok == 1)); then
      while IFS= read -r dpath <&3 && IFS= read -r resolved_dir <&4; do
        [[ -n "${dpath}" ]] || continue
        ntm_coord::_encode_manifest_path_into safe_path "${dpath}"
        ntm_coord::_encode_manifest_path_into safe_resolved "${resolved_dir}"
        printf 'DENY_SYMLINK_TARGET dir %s %s\n' "${safe_resolved}" "${safe_path}" >>"${deny_out_tmp}"
        if ntm_coord::_is_git_control_path "${dpath}" "${git_common_dir}" "${git_dir}" "${custom_hooks_path}" \
          || [[ "${dpath}" == ".claude" || "${dpath}" == ".codex" || "${dpath}" == ".agents" || "${dpath}" == ".ntm" ]] \
          || [[ "${resolved_dir}" != "${root_phys}" && "${resolved_dir}" != "${root_phys}/"* ]]; then
          if ! ntm_coord::_record_symlink_target_tree "${dpath}" "${deny_out_tmp}"; then
            snap_rc=1
            break
          fi
        elif [[ "${resolved_dir}" == "${root_phys}/"* ]]; then
          rel_resolved="${resolved_dir#"${root_phys}/"}"
          if ! ntm_coord::has_value_in_list "${rel_resolved}" ${in_repo_sym_dirs[@]+"${in_repo_sym_dirs[@]}"}; then
            in_repo_sym_dirs+=("${rel_resolved}")
          fi
        fi
      done 3<"${deny_sym_dir_meta_tmp}" 4<"${deny_sym_dir_resolved_tmp}"
    else
      while IFS= read -r -d '' dpath; do
        [[ -n "${dpath}" ]] || continue
        if ! resolved_dir="$(cd -P -- "${dpath}" 2>/dev/null && pwd -P && printf 'x')" || [[ "${resolved_dir}" != *$'\nx' ]]; then
          snap_rc=1
          break
        fi
        resolved_dir="${resolved_dir%$'\nx'}"
        ntm_coord::_encode_manifest_path_into safe_path "${dpath}"
        ntm_coord::_encode_manifest_path_into safe_resolved "${resolved_dir}"
        printf 'DENY_SYMLINK_TARGET dir %s %s\n' "${safe_resolved}" "${safe_path}" >>"${deny_out_tmp}"
        if ntm_coord::_is_git_control_path "${dpath}" "${git_common_dir}" "${git_dir}" "${custom_hooks_path}" \
          || [[ "${dpath}" == ".claude" || "${dpath}" == ".codex" || "${dpath}" == ".agents" || "${dpath}" == ".ntm" ]] \
          || [[ "${resolved_dir}" != "${root_phys}" && "${resolved_dir}" != "${root_phys}/"* ]]; then
          if ! ntm_coord::_record_symlink_target_tree "${dpath}" "${deny_out_tmp}"; then
            snap_rc=1
            break
          fi
        elif [[ "${resolved_dir}" == "${root_phys}/"* ]]; then
          rel_resolved="${resolved_dir#"${root_phys}/"}"
          if ! ntm_coord::has_value_in_list "${rel_resolved}" ${in_repo_sym_dirs[@]+"${in_repo_sym_dirs[@]}"}; then
            in_repo_sym_dirs+=("${rel_resolved}")
          fi
        fi
      done <"${deny_sym_dir_batch_tmp}"
    fi
    if ((snap_rc == 0 && ${#in_repo_sym_dirs[@]} > 0)); then
      if ! git ls-files --others --ignored --exclude-standard -z -- "${in_repo_sym_dirs[@]}" >"${deny_ig_tmp}"; then
        snap_rc=1
      else
        local ig_path="" ig_resolved="" safe_ig_res=""
        while IFS= read -r -d '' ig_path; do
          [[ -n "${ig_path}" ]] || continue
          if ntm_coord::_is_volatile_cache_path "${ig_path}"; then
            continue
          fi
          ntm_coord::_encode_manifest_path_into safe_path "${ig_path}"
          if [[ -L "${ig_path}" ]]; then
            if ! safe_target="$(ntm_coord::_readlink_lossless_token "${ig_path}")"; then
              snap_rc=1
              break
            fi
            printf 'DENY_SYMLINK_TARGET ignored_sym %s %s\n' "${safe_target}" "${safe_path}" >>"${deny_out_tmp}"
            if [[ -f "${ig_path}" ]]; then
              exec_bit="0"
              [[ -x "${ig_path}" ]] && exec_bit="1"
              if ! sha="$(ntm_coord::_sha256_file "${ig_path}")" || [[ ! "${sha}" =~ ^[0-9a-f]{64}$ ]]; then
                snap_rc=1
                break
              fi
              printf 'DENY_SYMLINK_TARGET ignored_symfile x=%s %s %s\n' "${exec_bit}" "${sha}" "${safe_path}" >>"${deny_out_tmp}"
            elif [[ -d "${ig_path}" ]]; then
              if ! ig_resolved="$(cd -P -- "${ig_path}" 2>/dev/null && pwd -P && printf 'x')" || [[ "${ig_resolved}" != *$'\nx' ]]; then
                snap_rc=1
                break
              fi
              ig_resolved="${ig_resolved%$'\nx'}"
              ntm_coord::_encode_manifest_path_into safe_ig_res "${ig_resolved}"
              printf 'DENY_SYMLINK_TARGET ignored_symdir %s %s\n' "${safe_ig_res}" "${safe_path}" >>"${deny_out_tmp}"
              if ! ntm_coord::_record_symlink_target_tree "${ig_path}" "${deny_out_tmp}"; then
                snap_rc=1
                break
              fi
            fi
          elif [[ -f "${ig_path}" ]]; then
            exec_bit="0"
            [[ -x "${ig_path}" ]] && exec_bit="1"
            if ! sha="$(ntm_coord::_sha256_file "${ig_path}")" || [[ ! "${sha}" =~ ^[0-9a-f]{64}$ ]]; then
              snap_rc=1
              break
            fi
            printf 'DENY_SYMLINK_TARGET ignored_file x=%s %s %s\n' "${exec_bit}" "${sha}" "${safe_path}" >>"${deny_out_tmp}"
          fi
        done <"${deny_ig_tmp}"
      fi
    fi
  fi

  if ((snap_rc == 0)) && [[ -s "${deny_reg_batch_tmp}" ]]; then
    if ! ntm_coord::_batch_sha256_files "${deny_reg_batch_tmp}" >"${deny_hash_tmp}"; then
      exit 1
    fi
    if ! LC_ALL=C awk '
      NR == FNR {
        meta_n++
        m_path[meta_n] = $0
        next
      }
      {
        hash_n++
        if (hash_n > meta_n) { err = 1; exit 1 }
        sha = substr($0, 1, 64)
        h_path = substr($0, 67)
        if (sha !~ /^[0-9a-f]{64}$/ || h_path != m_path[hash_n]) { err = 1; exit 1 }
        printf "DENY_REG %s %s\n", sha, h_path
      }
      END {
        if (err || hash_n != meta_n) exit 1
      }
    ' "${deny_reg_meta_tmp}" "${deny_hash_tmp}" >>"${deny_out_tmp}"; then
      snap_rc=1
    fi
  fi

  if ((snap_rc == 0)) && [[ -s "${deny_out_tmp}" ]]; then
    LC_ALL=C sort -u "${deny_out_tmp}" || snap_rc=1
  fi
  exit "${snap_rc}"
)

ntm_coord::cmd_tree_capture() {
  local target="${1:-}"
  if [[ -z "${target}" ]]; then
    ntm_coord::err "tree-capture requires <manifest_file>"
    return 64
  fi
  mkdir -p "$(dirname "${target}")" || return 1
  local tmp_file
  tmp_file="$(mktemp "${target}.tmp.XXXXXX")" || return 1
  if ! ntm_coord::tree_snapshot >"${tmp_file}"; then
    rm -f -- "${tmp_file}"
    return 1
  fi
  mv -f -- "${tmp_file}" "${target}" || { rm -f -- "${tmp_file}"; return 1; }
  local count digest
  count="$(wc -l <"${target}" | tr -d '[:space:]')"
  digest="$(ntm_coord::_sha256_file "${target}")" || return 1
  printf '{"status":"captured","lines":%s,"manifest_sha256":"%s"}\n' "${count}" "${digest}"
}

ntm_coord::cmd_tree_verify() {
  local target="${1:-}"
  if [[ -z "${target}" || ! -f "${target}" ]]; then
    ntm_coord::err "tree-verify requires an existing <manifest_file>"
    return 64
  fi
  local current_tmp
  current_tmp="$(mktemp "${target}.verify.XXXXXX")" || return 2
  if ! ntm_coord::tree_snapshot >"${current_tmp}"; then
    rm -f -- "${current_tmp}"
    ntm_coord::err "tree-verify snapshot failed"
    return 2
  fi
  local cmp_rc=0
  if cmp -s -- "${target}" "${current_tmp}"; then
    cmp_rc=0
  else
    cmp_rc=$?
  fi
  if ((cmp_rc == 0)); then
    local digest
    digest="$(ntm_coord::_sha256_file "${current_tmp}")" || { rm -f -- "${current_tmp}"; return 2; }
    rm -f -- "${current_tmp}"
    printf '{"status":"verified_intact","mutations":"none","manifest_sha256":"%s"}\n' "${digest}"
    return 0
  elif ((cmp_rc != 1)); then
    rm -f -- "${current_tmp}"
    ntm_coord::err "tree-verify comparison failed (cmp rc=${cmp_rc})"
    return 2
  fi
  printf '{"status":"mutation_detected"}\n' >&2
  diff -u -- "${target}" "${current_tmp}" >&2 || true
  rm -f -- "${current_tmp}"
  return 1
}

ntm_coord::cmd_hashline_anchor() {
  if (($# != 3)); then
    ntm_coord::err "Usage: hashline-anchor <file> <start_line> <end_line>"
    return 64
  fi
  local file="$1"
  local start_line="$2"
  local end_line="$3"
  if [[ ! -f "${file}" ]]; then
    ntm_coord::err "file not found: ${file}"
    return 66
  fi
  if [[ ! "${start_line}" =~ ^[0-9]+$ || ! "${end_line}" =~ ^[0-9]+$ ]] || ((start_line < 1 || end_line < start_line)); then
    ntm_coord::err "invalid line range: ${start_line}..${end_line}"
    return 64
  fi
  local blob_oid
  if ! blob_oid="$(git hash-object --no-filters -- "${file}" 2>/dev/null)"; then
    blob_oid="$(ntm_coord::_sha256_file "${file}")" || return 1
  fi
  printf '# file=%s blob=%s range=%s..%s\n' "${file}" "${blob_oid}" "${start_line}" "${end_line}"
  awk -v s="${start_line}" -v e="${end_line}" '
    BEGIN {
      alphabet = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"
      for (i = 0; i < 256; i++) {
        ord[sprintf("%c", i)] = i
      }
    }
    NR >= s && NR <= e {
      line = $0
      sub(/\r$/, "", line)
      h = 5381
      n = length(line)
      for (k = 1; k <= n; k++) {
        c = ord[substr(line, k, 1)]
        h = ((h * 33) + c) % 46656
      }
      c1 = substr(alphabet, int(h / 1296) % 36 + 1, 1)
      c2 = substr(alphabet, int(h / 36) % 36 + 1, 1)
      c3 = substr(alphabet, h % 36 + 1, 1)
      printf "%d#%s|%s\n", NR, c1 c2 c3, line
    }
  ' "${file}"
}

ntm_coord::classify_dialog() {
  local screen="$1"
  local bottom clean_bottom
  bottom="$(tail -n 22 <<<"${screen}")"
  clean_bottom="$(grep -Ev 'grep -E|AUTO-ANSWER|DIALOG-|[0-9]+#[A-Z0-9]{3}\||printf ' <<<"${bottom}" || true)"

  if grep -Eq '^[[:space:]│╭╰❯›>•]*Update available' <<<"${clean_bottom}" \
    && grep -Eq '^[[:space:]│❯›>•]*(1\. Update now|Update now)' <<<"${clean_bottom}" \
    && grep -Eq '^[[:space:]│❯›>•]*(2\. Skip|Skip)' <<<"${clean_bottom}"; then
    printf 'update_modal\n'
    return 0
  fi
  if awk '/^[ \t]*$/{next} /^([ \t>]|│|•)*(\[1\] Good[ \t]+\[2\] Fine[ \t]+\[3\] Bad[ \t]+\[0\] Skip)([ \t]|│)*$/{ok=1;q=0;next} /^([ \t>*-]|│|●|•)*How is (Claude|Antigravity) doing this session\?([ \t]*\([Oo]ptional\))?([ \t]|│)*$/{q=1;ok=0;next}
    q && /^([ \t>]|│|•)*(([1-3]:[ \t]*[A-Za-z]+[ \t]+)*0:[ \t]*[Dd]ismiss|\[0\] Skip)([ \t]|│)*$/{ok=1;q=0;next} {q=0} ok && (/\?([ \t]|│)*$/ || /Accessing workspace:|Update available/ || /^([ \t>]|│|❯|›|•)*([1-9][0-9]*\.[ \t]+|(Yes, proceed|Approve and run))/){ok=0} END{exit(ok?0:1)}' <<<"${clean_bottom}"; then
    printf 'feedback_survey\n'
    return 0
  fi
  if grep -Eq '^[[:space:]│╭╰>•]*(Do you trust the files in this folder|Trust the contents of this directory|Accessing workspace:)' <<<"${clean_bottom}" \
    && grep -Eq 'Yes, I trust this folder|1\. Yes|Trust' <<<"${clean_bottom}"; then
    printf 'folder_trust\n'
    return 0
  fi
  if grep -Eq '^[[:space:]│>•]*(Do you want to proceed\?|Allow .* to run\?)' <<<"${clean_bottom}" \
    && grep -Eq '^[[:space:]│❯›>•]*1\.[[:space:]]*(Yes|Approve|Always|Allow)' <<<"${clean_bottom}" \
    && grep -Eq '^[[:space:]│❯›>•]*2\.' <<<"${clean_bottom}"; then
    printf 'claude_permission\n'
    return 0
  fi
  if grep -Eq '^[[:space:]│>•]*Would you like to (run the following command|make the following edits)\?' <<<"${clean_bottom}" \
    && grep -Eq '^[[:space:]│❯›>•]*(1\.|› 1\.|Yes, proceed|Approve and run)' <<<"${clean_bottom}"; then
    printf 'codex_approval\n'
    return 0
  fi
  printf 'none\n'
}

ntm_coord::capture_pane_screen() {
  local front_door="$1"
  local full_session="$2"
  local pane="$3"
  local pane_idx="${4:-}"
  local lines="${5:-28}"
  if [[ -z "${pane_idx}" ]]; then
    pane_idx="${pane#%}"
  fi
  local tail_json
  # RUNTIME_COMMAND_ALLOW: ntm-swarm.sh
  if ! tail_json="$("${front_door}" tail "${full_session}" "${pane}" "${lines}" 2>/dev/null)"; then
    return 4
  fi
  jq -er --arg s "${full_session}" --arg p "${pane}" --arg idx "${pane_idx}" '
    select(.success == true and .session == $s)
    | (if (.panes | type) == "array" then
         ([.panes[] | select(type == "object" and ((.target // "") == $p or (.pane_id // "") == $p or ((.pane // "") | tostring) == $idx))] | first)
       elif (.panes | type) == "object" then
         (.panes[$idx]
          // .panes[$p]
          // ([.panes | to_entries[] | select((.value | type) == "object" and ((.value.pane_id // "") == $p or (.value.target // "") == $p)) | .value] | first))
       else null end)
    | select(type == "object" and .observation_freshness == "fresh" and (.capture_provenance == "live" or .capture_provenance == "fresh"))
    | (.lines // []) | join("\n")
  ' <<<"${tail_json}" 2>/dev/null || return 4
}

# Verify BOTH recorded ownership (.agents[]) AND live pane generation (.pane_view[].pane_started_at
# + .pane_view[].generation_matches_record) exclusively via `ntm-swarm.sh --session <S> status`.
ntm_coord::verify_pane_generation() {
  local front_door="$1"
  local full_session="$2"
  local pane="$3"
  local expected_started="$4"
  local expected_type="$5"
  local cached_status="${6:-}"
  if [[ -z "${expected_started}" || "${expected_started}" == "0" || -z "${expected_type}" ]]; then
    return 1
  fi

  local status_payload="${cached_status}"
  if [[ -z "${status_payload}" ]]; then
    # RUNTIME_COMMAND_ALLOW: ntm-swarm.sh
    status_payload="$("${front_door}" --session "${full_session}" status 2>/dev/null)" || return 1
  fi
  jq -e --arg s "${full_session}" --arg p "${pane}" --arg exp "${expected_started}" --arg et "${expected_type}" '
    .status == "running"
    and ((.session // $s) == $s)
    and ([.agents[] | select(.present == true and .pane_id == $p and .pane_started_at == $exp and .type == $et)] | length == 1)
    and ([.pane_view[]? | select(
      .pane_id == $p
      and .pane_alive == true
      and .cli_running == true
      and .pane_started_at == $exp
      and .generation_matches_record == true
    )] | length == 1)
  ' <<<"${status_payload}" >/dev/null 2>&1 || return 1
  return 0
}

ntm_coord::try_front_door_answer() {
  local front_door="$1"
  local full_session="$2"
  local pane="$3"
  local choice="$4"
  local dry_json plan_tok fd_rc=0
  # RUNTIME_COMMAND_ALLOW: ntm-swarm.sh
  dry_json="$("${front_door}" answer "${full_session}" "${pane}" --choice "${choice}" --dry-run 2>/dev/null)" || {
    fd_rc=$?
    ((fd_rc == 6)) && return 6
    return 1
  }
  plan_tok="$(jq -r '.plan // empty' <<<"${dry_json}" 2>/dev/null)" || return 1
  [[ "${plan_tok}" =~ ^[0-9a-f]{64}$ ]] || return 1
  # RUNTIME_COMMAND_ALLOW: ntm-swarm.sh
  "${front_door}" answer "${full_session}" "${pane}" --choice "${choice}" --confirm "${plan_tok}" >/dev/null 2>&1 || {
    fd_rc=$?
    ((fd_rc == 6)) && return 6
    return 1
  }
  return 0
}

ntm_coord::answer_via_front_door() {
  local front_door="$1"
  local full_session="$2"
  local pane="$3"
  local cls="$4"
  local approve_permissions="$5"

  case "${cls}" in
    update_modal | feedback_survey)
      ntm_coord::try_front_door_answer "${front_door}" "${full_session}" "${pane}" "dismiss"
      return $?
      ;;
    folder_trust | claude_permission | codex_approval)
      ((approve_permissions == 1)) || return 1
      # R8-OPUS-01: Delegate affirmative resolution exclusively to `--choice approve`
      # inside ntm_swarm.sh so refused broad/session-wide grants are never retried as
      # `--choice option-1`.
      ntm_coord::try_front_door_answer "${front_door}" "${full_session}" "${pane}" "approve"
      return $?
      ;;
    *)
      return 1
      ;;
  esac
}

ntm_coord::_dialog_state_file() {
  local session="$1" pane="$2" pane_started_at="${3:-}" state_dir key_hash
  if [[ -n "${NTM_COORD_DIALOG_STATE_DIR:-}" ]]; then
    state_dir="${NTM_COORD_DIALOG_STATE_DIR}"
  elif [[ -n "${XDG_STATE_HOME:-}" ]]; then
    state_dir="${XDG_STATE_HOME}/art-swarm/coord-dialogs"
  elif [[ -n "${HOME:-}" ]]; then
    state_dir="${HOME}/.local/state/art-swarm/coord-dialogs"
  else
    return 1
  fi
  key_hash="$(ntm_coord::_sha256_str "${session}:${pane}:${pane_started_at}")" || return 1
  printf '%s/%s.digest\n' "${state_dir}" "${key_hash}"
}

ntm_coord::_dialog_pending_digest() {
  local session="$1" pane="$2" pane_started_at="$3" cls="$4" reason="$5" screen="$6"
  local bottom clean_bottom
  bottom="$(tail -n 22 <<<"${screen}")"
  clean_bottom="$(grep -Ev 'grep -E|AUTO-ANSWER|DIALOG-|[0-9]+#[A-Z0-9]{3}\||printf ' <<<"${bottom}" | tr -d '\r' || true)"
  ntm_coord::_sha256_str "${session}|${pane}|${pane_started_at}|${cls}|${reason}|${clean_bottom}"
}

ntm_coord::_dialog_pending_should_emit() {
  local session="$1" pane="$2" pane_started_at="$3" digest="$4"
  local key="${session}:${pane}:${pane_started_at}" prev="" state_file="" state_dir="" tmp_file=""
  local idx found=0
  if state_file="$(ntm_coord::_dialog_state_file "${session}" "${pane}" "${pane_started_at}" 2>/dev/null)" && [[ -f "${state_file}" && ! -L "${state_file}" ]]; then
    prev="$(cat -- "${state_file}" 2>/dev/null)" || prev=""
  fi
  if [[ -z "${prev}" ]]; then
    for ((idx = 0; idx < ${#_COORD_DLG_KEYS[@]}; idx++)); do
      if [[ "${_COORD_DLG_KEYS[idx]}" == "${key}" ]]; then
        prev="${_COORD_DLG_DIGESTS[idx]}"
        break
      fi
    done
  fi
  if [[ -n "${prev}" && "${prev}" == "${digest}" ]]; then
    return 1
  fi
  for ((idx = 0; idx < ${#_COORD_DLG_KEYS[@]}; idx++)); do
    if [[ "${_COORD_DLG_KEYS[idx]}" == "${key}" ]]; then
      _COORD_DLG_DIGESTS[idx]="${digest}"
      found=1
      break
    fi
  done
  if ((found == 0)); then
    _COORD_DLG_KEYS+=("${key}")
    _COORD_DLG_DIGESTS+=("${digest}")
  fi
  if [[ -n "${state_file}" ]]; then
    state_dir="${state_file%/*}"
    if (umask 077 && mkdir -p -- "${state_dir}") 2>/dev/null; then
      if tmp_file="$(mktemp "${state_dir}/.dlg.XXXXXX" 2>/dev/null)"; then
        if printf '%s\n' "${digest}" >"${tmp_file}" 2>/dev/null; then
          chmod 600 "${tmp_file}" 2>/dev/null || true
          mv -f -- "${tmp_file}" "${state_file}" 2>/dev/null || rm -f -- "${tmp_file}" 2>/dev/null || true
        else
          rm -f -- "${tmp_file}" 2>/dev/null || true
        fi
      fi
    fi
  fi
  return 0
}

ntm_coord::_dialog_pending_clear() {
  local session="$1" pane="$2" pane_started_at="${3:-}"
  local key="${session}:${pane}:${pane_started_at}" idx state_file=""
  for ((idx = 0; idx < ${#_COORD_DLG_KEYS[@]}; idx++)); do
    if [[ "${_COORD_DLG_KEYS[idx]}" == "${key}" ]]; then
      _COORD_DLG_DIGESTS[idx]=""
      break
    fi
  done
  if state_file="$(ntm_coord::_dialog_state_file "${session}" "${pane}" "${pane_started_at}" 2>/dev/null)"; then
    rm -f -- "${state_file}" 2>/dev/null || true
  fi
}

# Returns:
#   0  = no dialog present (or DIALOG-PENDING when consent not granted)
#   10 = DIALOG-CLEARED (caller should re-probe in case a second chained dialog appeared)
#   11 = DIALOG-STILL-PRESENT (caller retries up to pass limit, then fails closed with rc=5)
#   3  = session/generation verification failed
#   4  = NTM screen capture failed
ntm_coord::answer_pane_once() {
  local front_door="$1"
  local full_session="$2"
  local pane="$3"
  local pane_idx="$4"
  local expected_started="$5"
  local expected_type="$6"
  local pane_name="$7"
  local pane_effort="$8"
  local approve_permissions="$9"
  local initial_status="${10:-}"
  local screen post_screen cls post_cls action ts dlg_digest
  ts="$(date -u +%Y-%m-%dT%H:%M:%SZ)"

  if ! ntm_coord::verify_pane_generation "${front_door}" "${full_session}" "${pane}" "${expected_started}" "${expected_type}" "${initial_status}"; then
    ntm_coord::err "pane ${pane} (${pane_name}) failed live front-door session/generation verification for ${full_session}"
    return 3
  fi
  if ! screen="$(ntm_coord::capture_pane_screen "${front_door}" "${full_session}" "${pane}" "${pane_idx}" 28)"; then
    return 4
  fi

  cls="$(ntm_coord::classify_dialog "${screen}")"
  case "${cls}" in
    none)
      ntm_coord::_dialog_pending_clear "${full_session}" "${pane}" "${expected_started}"
      return 0
      ;;
    update_modal | feedback_survey)
      action="front_door_answer(dismiss:${cls})"
      ;;
    folder_trust | claude_permission | codex_approval)
      if ((approve_permissions != 1)); then
        dlg_digest="$(ntm_coord::_dialog_pending_digest "${full_session}" "${pane}" "${expected_started}" "${cls}" "consent_required" "${screen}")" || dlg_digest=""
        if [[ -z "${dlg_digest}" ]] || ntm_coord::_dialog_pending_should_emit "${full_session}" "${pane}" "${expected_started}" "${dlg_digest}"; then
          printf '[%s] DIALOG-PENDING session=%s name=%s pane=%s effort=%s class=%s reason=consent_required\n' \
            "${ts}" "${full_session}" "${pane_name}" "${pane}" "${pane_effort}" "${cls}"
        fi
        return 0
      fi
      action="front_door_answer(approve:${cls})"
      ;;
    *)
      return 0
      ;;
  esac

  if ! ntm_coord::verify_pane_generation "${front_door}" "${full_session}" "${pane}" "${expected_started}" "${expected_type}" ""; then
    ntm_coord::err "pane ${pane} (${pane_name}) generation changed before dialog action in ${full_session}"
    return 3
  fi

  local ans_rc=0
  ntm_coord::answer_via_front_door "${front_door}" "${full_session}" "${pane}" "${cls}" "${approve_permissions}" || ans_rc=$?
  if ((ans_rc != 0)); then
    if ((ans_rc == 6)); then
      dlg_digest="$(ntm_coord::_dialog_pending_digest "${full_session}" "${pane}" "${expected_started}" "${cls}" "pane_held_unknown_outcome" "${screen}")" || dlg_digest=""
      if [[ -z "${dlg_digest}" ]] || ntm_coord::_dialog_pending_should_emit "${full_session}" "${pane}" "${expected_started}" "${dlg_digest}"; then
        printf '[%s] DIALOG-PENDING session=%s name=%s pane=%s effort=%s class=%s reason=pane_held_unknown_outcome\n' \
          "${ts}" "${full_session}" "${pane_name}" "${pane}" "${pane_effort}" "${cls}"
      fi
      return 6
    fi
    dlg_digest="$(ntm_coord::_dialog_pending_digest "${full_session}" "${pane}" "${expected_started}" "${cls}" "front_door_refused" "${screen}")" || dlg_digest=""
    if [[ -z "${dlg_digest}" ]] || ntm_coord::_dialog_pending_should_emit "${full_session}" "${pane}" "${expected_started}" "${dlg_digest}"; then
      printf '[%s] DIALOG-PENDING session=%s name=%s pane=%s effort=%s class=%s reason=front_door_refused\n' \
        "${ts}" "${full_session}" "${pane_name}" "${pane}" "${pane_effort}" "${cls}"
    fi
    return 11
  fi

  sleep 0.5
  if ! ntm_coord::verify_pane_generation "${front_door}" "${full_session}" "${pane}" "${expected_started}" "${expected_type}" ""; then
    ntm_coord::err "pane ${pane} (${pane_name}) generation changed after dialog action in ${full_session}"
    return 3
  fi
  if ! post_screen="$(ntm_coord::capture_pane_screen "${front_door}" "${full_session}" "${pane}" "${pane_idx}" 28)"; then
    return 4
  fi
  post_cls="$(ntm_coord::classify_dialog "${post_screen}")"
  if [[ "${post_cls}" != "${cls}" ]]; then
    ntm_coord::_dialog_pending_clear "${full_session}" "${pane}" "${expected_started}"
    printf '[%s] AUTO-ANSWER session=%s name=%s pane=%s effort=%s class=%s action=%s result=DIALOG-CLEARED\n' \
      "${ts}" "${full_session}" "${pane_name}" "${pane}" "${pane_effort}" "${cls}" "${action}"
    return 10
  fi
  printf '[%s] AUTO-ANSWER session=%s name=%s pane=%s effort=%s class=%s action=%s result=DIALOG-STILL-PRESENT\n' \
    "${ts}" "${full_session}" "${pane_name}" "${pane}" "${pane_effort}" "${cls}" "${action}"
  return 11
}

ntm_coord::derive_agent_effort() {
  local status_json="$1"
  local pane="$2"
  local fallback="${3:-${NTM_COORD_DEFAULT_EFFORT}}"
  local eff
  eff="$(jq -r --arg p "${pane}" '
    ([.agents[]? | select(.present == true and .pane_id == $p)
      | (.effort // .reasoning_effort // (
          if (.model // "") | test("@[A-Za-z0-9_-]+$") then (.model | capture("@(?<e>[A-Za-z0-9_-]+)$").e)
          elif (.model // "") | test("-(low|medium|high|xhigh|max|ultra)$") then (.model | capture("-(?<e>low|medium|high|xhigh|max|ultra)$").e)
          else empty end
        ))] | first) // ""
  ' <<<"${status_json}" 2>/dev/null)" || eff=""
  if [[ -z "${eff}" ]]; then
    eff="${fallback}"
  fi
  printf '%s\n' "${eff}"
}

ntm_coord::cmd_answer_dialogs() {
  local session="${NTM_SWARM_SESSION:-}" approve_permissions=0 front_door=""
  local -a req_panes=()
  while (($# > 0)); do
    case "$1" in
      --session)
        (($# >= 2)) || { ntm_coord::err "--session requires a value"; return 64; }
        session="$2"
        shift 2
        ;;
      --session=*)
        session="${1#--session=}"
        shift
        ;;
      --approve-permissions)
        approve_permissions=1
        shift
        ;;
      --front-door)
        (($# >= 2)) || { ntm_coord::err "--front-door requires a value"; return 64; }
        front_door="$2"
        shift 2
        ;;
      %*)
        req_panes+=("$1")
        shift
        ;;
      *)
        ntm_coord::err "unknown argument or non-canonical pane id '${1}' (expected --session S [%0 ...])"
        return 64
        ;;
    esac
  done

  if [[ -z "${session}" ]]; then
    ntm_coord::err "answer-dialogs requires --session <session>"
    return 64
  fi
  front_door="$(ntm_coord::resolve_front_door "${front_door}")" || return $?

  local status_json sess_state full_session
  # RUNTIME_COMMAND_ALLOW: ntm-swarm.sh
  status_json="$("${front_door}" --session "${session}" status 2>/dev/null)" || {
    ntm_coord::err "failed to query front-door status for session '${session}'"
    return 3
  }
  sess_state="$(jq -r '.status // "unknown"' <<<"${status_json}")"
  if [[ "${sess_state}" != "running" ]]; then
    ntm_coord::err "session ${session} is not running (status=${sess_state})"
    return 3
  fi
  full_session="$(jq -r '.session // empty' <<<"${status_json}")"
  [[ -n "${full_session}" ]] || full_session="${session}"

  local -a owned_panes=() owned_indices=() owned_started=() owned_types=() owned_names=() owned_efforts=()
  local op_id op_idx op_st op_ty op_mod op_expl_name op_name op_eff
  while IFS=$'\t' read -r op_id op_idx op_st op_ty op_mod op_expl_name; do
    [[ -n "${op_id}" ]] || continue
    if [[ ! "${op_idx}" =~ ^[0-9]+$ || -z "${op_st}" || "${op_st}" == "0" || -z "${op_ty}" ]]; then
      ntm_coord::err "pane ${op_id} has missing or invalid pane_index/pane_started_at/type in session ${full_session}"
      return 3
    fi
    if [[ -n "${op_expl_name}" ]]; then
      op_name="${op_expl_name}"
    else
      op_name="${op_ty}-${op_mod:-lane}${op_id}"
    fi
    op_eff="$(ntm_coord::derive_agent_effort "${status_json}" "${op_id}" "${NTM_COORD_DEFAULT_EFFORT}")"
    owned_panes+=("${op_id}")
    owned_indices+=("${op_idx}")
    owned_started+=("${op_st}")
    owned_types+=("${op_ty}")
    owned_names+=("${op_name}")
    owned_efforts+=("${op_eff}")
  done < <(jq -r '.agents[] | select(.present == true and (.pane_id // "") != "") | "\(.pane_id)\t\((.pane_index // "") | tostring)\t\(.pane_started_at // "")\t\(.type // "")\t\((.model // "lane") | sub("@.*$"; ""))\t\(.name // "")"' <<<"${status_json}")

  if ((${#owned_panes[@]} == 0)); then
    return 0
  fi

  local -a target_panes=() target_indices=() target_started=() target_types=() target_names=() target_efforts=()
  local rp idx found
  if ((${#req_panes[@]} > 0)); then
    for rp in "${req_panes[@]}"; do
      found=0
      for ((idx = 0; idx < ${#owned_panes[@]}; idx++)); do
        if [[ "${owned_panes[idx]}" == "${rp}" ]]; then
          target_panes+=("${rp}")
          target_indices+=("${owned_indices[idx]}")
          target_started+=("${owned_started[idx]}")
          target_types+=("${owned_types[idx]}")
          target_names+=("${owned_names[idx]}")
          target_efforts+=("${owned_efforts[idx]}")
          found=1
          break
        fi
      done
      if ((found == 0)); then
        ntm_coord::err "pane ${rp} is not an active owned pane of session ${full_session}"
        return 3
      fi
    done
  else
    target_panes=("${owned_panes[@]}")
    target_indices=("${owned_indices[@]}")
    target_started=("${owned_started[@]}")
    target_types=("${owned_types[@]}")
    target_names=("${owned_names[@]}")
    target_efforts=("${owned_efforts[@]}")
  fi

  local pass rc cached unresolved=0 pane_resolved
  for ((idx = 0; idx < ${#target_panes[@]}; idx++)); do
    pane_resolved=0
    for ((pass = 1; pass <= 4; pass++)); do
      cached=""
      ((pass == 1)) && cached="${status_json}"
      if ntm_coord::answer_pane_once \
        "${front_door}" "${full_session}" "${target_panes[idx]}" "${target_indices[idx]}" \
        "${target_started[idx]}" "${target_types[idx]}" "${target_names[idx]}" "${target_efforts[idx]}" \
        "${approve_permissions}" "${cached}"; then
        rc=0
      else
        rc=$?
      fi
      if ((rc == 0)); then
        pane_resolved=1
        break
      elif ((rc == 10 || rc == 11)); then
        if ((pass < 4)); then
          sleep 0.8
          continue
        fi
        if ((rc == 10)); then
          if ntm_coord::answer_pane_once \
            "${front_door}" "${full_session}" "${target_panes[idx]}" "${target_indices[idx]}" \
            "${target_started[idx]}" "${target_types[idx]}" "${target_names[idx]}" "${target_efforts[idx]}" \
            "${approve_permissions}" ""; then
            rc=0
          else
            rc=$?
          fi
          if ((rc == 0)); then
            pane_resolved=1
          fi
        fi
        break
      else
        return "${rc}"
      fi
    done
    if ((pane_resolved == 0)); then
      ntm_coord::err "dialog on ${full_session} ${target_names[idx]} remained unresolved after 4 attempts"
      unresolved=1
    fi
  done
  if ((unresolved != 0)); then
    return 5
  fi
  return 0
}

ntm_coord::has_value_in_list() {
  local needle="$1"
  shift
  local item
  for item in "$@"; do
    [[ "${item}" == "${needle}" ]] && return 0
  done
  return 1
}

ntm_coord::parse_lanes_csv() {
  local csv="$1"
  local default_eff="${2:-${NTM_COORD_DEFAULT_EFFORT}}"
  local allow_non_high="${3:-0}"
  _COORD_SLUGS=()
  _COORD_LANES=()
  _COORD_PANES=()
  _COORD_EFFORTS=()
  _COORD_NONCES=()
  local IFS=','
  local -a items=()
  read -r -a items <<<"${csv}"
  if ((${#items[@]} == 0)); then
    ntm_coord::err "--lanes must contain at least one slug:lane:%N[@effort] entry"
    return 64
  fi
  local item s rest l p eff
  for item in "${items[@]}"; do
    s="${item%%:*}"
    rest="${item#*:}"
    l="${rest%%:*}"
    p="${rest#*:}"
    eff="${default_eff}"
    if [[ "${p}" == *@* ]]; then
      eff="${p#*@}"
      p="${p%%@*}"
    fi
    if [[ ! "${s}" =~ ^[a-z0-9][a-z0-9_-]*$ || ! "${l}" =~ ^[a-z0-9][a-z0-9_-]*$ || ! "${p}" =~ ^%[0-9]+$ ]]; then
      ntm_coord::err "invalid lane spec '${item}' (expected lowercase slug:lane:%N[@effort])"
      return 64
    fi
    if [[ ! "${eff}" =~ ^(high|xhigh|max|ultra|medium|low|minimal|none)$ ]]; then
      ntm_coord::err "invalid effort '${eff}' in lane spec '${item}'"
      return 64
    fi
    if ((allow_non_high == 0)) && [[ "${eff}" != "high" ]]; then
      ntm_coord::err "effort must always be 'high' (got '${eff}' in '${item}'; pass --allow-non-high-effort only if explicitly authorized)"
      return 64
    fi
    if ntm_coord::has_value_in_list "${s}" ${_COORD_SLUGS[@]+"${_COORD_SLUGS[@]}"} \
      || ntm_coord::has_value_in_list "${l}" ${_COORD_LANES[@]+"${_COORD_LANES[@]}"} \
      || ntm_coord::has_value_in_list "${p}" ${_COORD_PANES[@]+"${_COORD_PANES[@]}"}; then
      ntm_coord::err "duplicate slug, lane, or pane in --lanes: '${item}'"
      return 64
    fi
    _COORD_SLUGS+=("${s}")
    _COORD_LANES+=("${l}")
    _COORD_PANES+=("${p}")
    _COORD_EFFORTS+=("${eff}")
    _COORD_NONCES+=("")
  done
}

ntm_coord::load_lanes_from_file() {
  local lanes_file="$1"
  local meta_file="${2:-}"
  local round_dir
  round_dir="$(dirname "${lanes_file}")"
  if [[ -z "${meta_file}" ]]; then
    meta_file="${round_dir}/lanes-meta.tsv"
  fi
  _COORD_SLUGS=()
  _COORD_LANES=()
  _COORD_PANES=()
  _COORD_EFFORTS=()
  _COORD_NONCES=()
  if [[ ! -f "${lanes_file}" ]]; then
    ntm_coord::err "missing lanes.txt: ${lanes_file}"
    return 66
  fi
  local hdr_effort="${NTM_COORD_DEFAULT_EFFORT}"
  local raw_line first pane nonce word
  local -a hdr_words=()
  while IFS= read -r raw_line; do
    if [[ "${raw_line}" == \#* ]]; then
      IFS=' ' read -r -a hdr_words <<<"${raw_line#\#}"
      for word in ${hdr_words[@]+"${hdr_words[@]}"}; do
        case "${word}" in
          effort=*) hdr_effort="${word#effort=}" ;;
        esac
      done
      continue
    fi
    IFS=' ' read -r first pane nonce _ <<<"${raw_line}"
    [[ -z "${first}" || "${first}" == "END" ]] && continue
    _COORD_SLUGS+=("${first%%:*}")
    _COORD_LANES+=("${first#*:}")
    _COORD_PANES+=("${pane}")
    _COORD_EFFORTS+=("${hdr_effort}")
    _COORD_NONCES+=("${nonce:-}")
  done <"${lanes_file}"

  if [[ -f "${meta_file}" && ! -L "${meta_file}" ]]; then
    local m_slug m_lane m_pane m_eff idx
    while IFS=$'\t' read -r m_slug m_lane m_pane _ m_eff _; do
      [[ -z "${m_slug}" || "${m_slug}" == \#* ]] && continue
      for ((idx = 0; idx < ${#_COORD_LANES[@]}; idx++)); do
        if [[ "${_COORD_LANES[idx]}" == "${m_lane}" || "${_COORD_PANES[idx]}" == "${m_pane}" ]]; then
          [[ -n "${m_eff}" ]] && _COORD_EFFORTS[idx]="${m_eff}"
        fi
      done
    done <"${meta_file}"
  fi
}

ntm_coord::hydrate_nonces_from_lanes_file() {
  local lanes_file="$1"
  local meta_file="${2:-}"
  [[ -f "${lanes_file}" ]] || return 0
  local round_dir
  round_dir="$(dirname "${lanes_file}")"
  if [[ -z "${meta_file}" ]]; then
    meta_file="${round_dir}/lanes-meta.tsv"
  fi
  local first nonce lane idx
  while IFS=' ' read -r first _ nonce _; do
    [[ -z "${first}" || "${first}" == \#* || "${first}" == "END" ]] && continue
    lane="${first#*:}"
    for ((idx = 0; idx < ${#_COORD_LANES[@]}; idx++)); do
      if [[ "${_COORD_LANES[idx]}" == "${lane}" ]]; then
        _COORD_NONCES[idx]="${nonce:-}"
      fi
    done
  done <"${lanes_file}"

  if [[ -f "${meta_file}" && ! -L "${meta_file}" ]]; then
    local m_slug m_lane m_pane m_eff
    while IFS=$'\t' read -r m_slug m_lane m_pane _ m_eff _; do
      [[ -z "${m_slug}" || "${m_slug}" == \#* ]] && continue
      for ((idx = 0; idx < ${#_COORD_LANES[@]}; idx++)); do
        if [[ "${_COORD_LANES[idx]}" == "${m_lane}" || "${_COORD_PANES[idx]}" == "${m_pane}" ]]; then
          [[ -n "${m_eff}" ]] && _COORD_EFFORTS[idx]="${m_eff}"
        fi
      done
    done <"${meta_file}"
  fi
}

ntm_coord::lane_metadata_by_lane() {
  local target_lane="$1"
  local i
  for ((i = 0; i < ${#_COORD_LANES[@]}; i++)); do
    if [[ "${_COORD_LANES[i]}" == "${target_lane}" ]]; then
      printf '%s\t%s\t%s\n' \
        "$(ntm_coord::canonical_name "${_COORD_LANES[i]}" "${_COORD_PANES[i]}")" \
        "${_COORD_PANES[i]}" \
        "${_COORD_EFFORTS[i]:-${NTM_COORD_DEFAULT_EFFORT}}"
      return 0
    fi
  done
  printf '%s\t-\t%s\n' "${target_lane}" "${NTM_COORD_DEFAULT_EFFORT}"
}

ntm_coord::decorate_watch_line() {
  local line="$1"
  local kind lane cname pane eff
  read -r kind lane _ <<<"${line}"
  case "${kind}" in
    EVENT | REPORT | REPORT-INTERIM | REPORT-PENDING | REPORT-INVALID | REPORT-REOPENED | PANE | DIALOG | DIALOG-CLEARED | DONE-STALE-SEQ | EVENT-INVALID)
      if [[ -n "${lane}" && "${line}" != *" name="* ]]; then
        IFS=$'\t' read -r cname pane eff <<<"$(ntm_coord::lane_metadata_by_lane "${lane}")"
        printf '%s name=%s pane=%s effort=%s\n' "${line}" "${cname}" "${pane}" "${eff}"
        return 0
      fi
      ;;
  esac
  printf '%s\n' "${line}"
}

ntm_coord::_capture_lead_tail_cursor() {
  local project_root="$1" lead="$2" lib_dir helper="" val=""
  lib_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)" || return 0
  if [[ -r "${lib_dir}/../agent_mail.sh" ]]; then
    helper="${lib_dir}/../agent_mail.sh"
  elif [[ -r "${lib_dir}/agent_mail.sh" ]]; then
    helper="${lib_dir}/agent_mail.sh"
  else
    return 0
  fi
  val="$(bash "${helper}" tail-cursor --project "${project_root}" --agent "${lead}" 2>/dev/null)" || return 0
  if [[ "${val}" =~ ^[0-9]+$ ]]; then
    printf '%s\n' "${val}"
  fi
  return 0
}

ntm_coord::_write_lanes_file() {
  local round_dir="$1" swarm="$2" round="$3" lanes_schema="$4" session="$5" round_effort="$6"
  local mail_after="$7" require_tree_verify="$8" baseline_sha="$9" include_end="${10}"
  local with_sidecar="${11}"
  local lanes_tmp=""
  lanes_tmp="$(mktemp "${round_dir}/lanes.txt.tmp.XXXXXX")" || return 1
  ntm_coord::_render_lanes_file_body "${swarm}" "${round}" "${lanes_schema}" "${session}" \
    "${round_effort}" "${mail_after}" "${require_tree_verify}" "${baseline_sha}" \
    "${include_end}" "${with_sidecar}" >"${lanes_tmp}" || { rm -f -- "${lanes_tmp}"; return 1; }
  mv -f -- "${lanes_tmp}" "${round_dir}/lanes.txt" || { rm -f -- "${lanes_tmp}"; return 1; }
}

ntm_coord::cmd_dispatch_round() {
  local session="${NTM_SWARM_SESSION:-}" short_session="" swarm="" round="" lead="" round_dir="" lanes_csv="" front_door=""
  local round_effort="${NTM_COORD_DEFAULT_EFFORT}" allow_non_high=0
  local report_schema="art-swarm-impl-review/v1"
  while (($# > 0)); do
    case "$1" in
      --session)
        (($# >= 2)) || { ntm_coord::err "--session requires a value"; return 64; }
        session="$2"; shift 2 ;;
      --session=*)
        session="${1#--session=}"; shift ;;
      --short-session)
        (($# >= 2)) || { ntm_coord::err "--short-session requires a value"; return 64; }
        short_session="$2"; shift 2 ;;
      --swarm)
        (($# >= 2)) || { ntm_coord::err "--swarm requires a value"; return 64; }
        swarm="$2"; shift 2 ;;
      --round)
        (($# >= 2)) || { ntm_coord::err "--round requires a value"; return 64; }
        round="$2"; shift 2 ;;
      --lead)
        (($# >= 2)) || { ntm_coord::err "--lead requires a value"; return 64; }
        lead="$2"; shift 2 ;;
      --round-dir)
        (($# >= 2)) || { ntm_coord::err "--round-dir requires a value"; return 64; }
        round_dir="$2"; shift 2 ;;
      --lanes)
        (($# >= 2)) || { ntm_coord::err "--lanes requires SLUG:LANE:%N[@EFFORT],..."; return 64; }
        lanes_csv="$2"; shift 2 ;;
      --effort)
        (($# >= 2)) || { ntm_coord::err "--effort requires a value"; return 64; }
        round_effort="$2"; shift 2 ;;
      --allow-non-high-effort)
        allow_non_high=1; shift ;;
      --report-schema)
        (($# >= 2)) || { ntm_coord::err "--report-schema requires a value"; return 64; }
        report_schema="$2"; shift 2 ;;
      --front-door)
        (($# >= 2)) || { ntm_coord::err "--front-door requires a path"; return 64; }
        front_door="$2"; shift 2 ;;
      *)
        ntm_coord::err "unknown dispatch-round flag: $1"
        return 64 ;;
    esac
  done

  if [[ -z "${session}" || -z "${swarm}" || -z "${round}" || -z "${lead}" || -z "${round_dir}" || -z "${lanes_csv}" ]]; then
    ntm_coord::err "dispatch-round requires --session, --swarm, --round, --lead, --round-dir, and --lanes"
    return 64
  fi
  if ((allow_non_high == 0)) && [[ "${round_effort}" != "high" ]]; then
    ntm_coord::err "--effort must always be 'high' (got '${round_effort}')"
    return 64
  fi
  if [[ ! "${round}" =~ ^[1-9][0-9]*$ ]]; then
    ntm_coord::err "--round must be a canonical positive integer without leading zeros: ${round}"
    return 64
  fi
  if [[ ! "${swarm}" =~ ^[a-z0-9][a-z0-9_-]*$ ]]; then
    ntm_coord::err "invalid --swarm identifier: ${swarm}"
    return 64
  fi
  if [[ ! "${lead}" =~ ^[A-Za-z0-9_-]+$ ]]; then
    ntm_coord::err "invalid --lead identifier: ${lead}"
    return 64
  fi
  if [[ "${session}" =~ [[:space:]] || "${round_dir}" == *".."* ]]; then
    ntm_coord::err "unsafe --session or --round-dir value"
    return 64
  fi

  [[ -n "${short_session}" ]] || short_session="${swarm}"
  front_door="$(ntm_coord::resolve_front_door "${front_door}")" || return $?
  ntm_coord::parse_lanes_csv "${lanes_csv}" "${round_effort}" "${allow_non_high}" || return $?

  local project_root status_json status_sess now_iso
  project_root="$(git rev-parse --show-toplevel)" || return 1
  if ntm_coord::_round_dir_has_symlink_component "${round_dir}"; then
    ntm_coord::err "--round-dir must not be a symlink or traverse symlink ancestors: ${round_dir}"
    return 6
  fi
  mkdir -p "${round_dir}" || return 1
  if ntm_coord::_round_dir_has_symlink_component "${round_dir}"; then
    ntm_coord::err "--round-dir must not be a symlink or traverse symlink ancestors: ${round_dir}"
    return 6
  fi
  # RUNTIME_COMMAND_ALLOW: ntm-swarm.sh
  status_json="$("${front_door}" --session "${short_session}" status)" || return 1
  status_sess="$(jq -r '.session // empty' <<<"${status_json}")"
  if [[ -n "${status_sess}" && "${status_sess}" != "${session}" ]]; then
    ntm_coord::err "--session '${session}' disagrees with recorded session '${status_sess}'"
    return 64
  fi

  local -a mails=() nonces=()
  local i slug lane pane mail nonce eff cname
  for ((i = 0; i < ${#_COORD_SLUGS[@]}; i++)); do
    slug="${_COORD_SLUGS[i]}"
    pane="${_COORD_PANES[i]}"
    if [[ ! -f "${round_dir}/task-${slug}.body.md" ]]; then
      ntm_coord::err "missing task body: ${round_dir}/task-${slug}.body.md"
      return 66
    fi
    mail="$(jq -r --arg p "${pane}" '([.agents[] | select(.present == true and .pane_id == $p) | .mail_name] | first) // ""' <<<"${status_json}")"
    if [[ -z "${mail}" ]]; then
      ntm_coord::err "no registered mail_name for active pane ${pane} (run register-agents --lead ${lead})"
      return 65
    fi
    mails+=("${mail}")
    nonce="$(openssl rand -hex 16 | tr '[:upper:]' '[:lower:]')"
    nonces+=("${nonce}")
  done

  local require_tree_verify=0 baseline_sha="" lanes_schema="review" with_sidecar=1 strict_review=1
  if [[ "${report_schema}" == "art-swarm-impl-report/v1" ]]; then
    lanes_schema="report"
    with_sidecar=0
    strict_review=0
  elif [[ "${report_schema}" == "art-swarm-impl-review/v1" ]]; then
    # Capture an automatic tree + deny-list baseline before dispatching review
    # lanes; do not edit tracked or deny-list files while watch-round is active.
    ntm_coord::cmd_tree_capture "${round_dir}/.tree-baseline.manifest" >/dev/null || return 1
    require_tree_verify=1
    baseline_sha="$(ntm_coord::_sha256_file "${round_dir}/.tree-baseline.manifest")" || return 1
    if [[ ! "${baseline_sha}" =~ ^[0-9a-f]{64}$ ]]; then
      ntm_coord::err "invalid baseline digest computed for ${round_dir}/.tree-baseline.manifest"
      return 1
    fi
  fi

  # R2-M06: Persist authoritative round verification policy and baseline SHA-256
  # in coordinator-private 0700 state (outside lane-writable ROUND_DIR) BEFORE
  # writing lane metadata or dispatching panes.
  ntm_coord::_write_round_policy "${round_dir}" "${swarm}" "${round}" "${lanes_schema}" \
    "${require_tree_verify}" "${baseline_sha}" "" "${strict_review}" "" || return 1

  local mail_after="" init_ts
  mail_after="$(ntm_coord::_capture_lead_tail_cursor "${project_root}" "${lead}")"
  init_ts="$(date +%s)"
  _COORD_DISPATCH_MAILS=("${mails[@]}")
  _COORD_DISPATCH_NONCES=("${nonces[@]}")
  _COORD_DISPATCH_TS=()
  for ((i = 0; i < ${#_COORD_SLUGS[@]}; i++)); do
    _COORD_DISPATCH_TS+=("${init_ts}")
  done

  # M-09 / R3-M12: Write authoritative lanes + lanes-meta directly from memory
  # into coordinator-private 0700/0600 state, pin both SHA-256 digests in
  # policy.env, and mirror out to ROUND_DIR BEFORE the send loop.
  ntm_coord::_publish_round_metadata "${round_dir}" "${swarm}" "${round}" "${lanes_schema}" "${session}" \
    "${round_effort}" "${mail_after}" "${require_tree_verify}" "${baseline_sha}" 0 "${with_sidecar}" "${strict_review}" 1 || return 1

  now_iso="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
  local thread_id prompt_file report_rel manifest_rel ack_json done_json ack_subj done_subj project_json lead_json mail_json thread_json brief_text lane_ts include_end
  for ((i = 0; i < ${#_COORD_SLUGS[@]}; i++)); do
    slug="${_COORD_SLUGS[i]}"
    lane="${_COORD_LANES[i]}"
    pane="${_COORD_PANES[i]}"
    eff="${_COORD_EFFORTS[i]}"
    cname="$(ntm_coord::canonical_name "${lane}" "${pane}")"
    mail="${mails[i]}"
    nonce="${nonces[i]}"
    thread_id="${swarm}-r${round}-${lane}"
    prompt_file="${round_dir}/prompt-${slug}.md"
    report_rel="${round_dir}/${slug}.md"
    manifest_rel="${round_dir}/${slug}.manifest.json"

    project_json="$(jq -nc --arg v "${project_root}" '$v')"
    mail_json="$(jq -nc --arg v "${mail}" '$v')"
    lead_json="$(jq -nc --arg v "${lead}" '[$v]')"
    thread_json="$(jq -nc --arg v "${thread_id}" '$v')"
    ack_subj="$(jq -nc --arg s "${swarm}" --arg r "${round}" --arg n "${cname}" --arg e "${eff}" '"ACK: [" + $s + " r" + $r + "] " + $n + " (effort=" + $e + ") accepted"')"
    done_subj="$(jq -nc --arg s "${swarm}" --arg r "${round}" --arg n "${cname}" --arg e "${eff}" '"DONE: [" + $s + " r" + $r + "] " + $n + " (effort=" + $e + ") completed"')"

    ack_json="$(jq -nc \
      --arg swarm "${swarm}" \
      --argjson round "${round}" \
      --arg lane "${lane}" \
      --arg nonce "${nonce}" \
      --arg ts "${now_iso}" \
      '{
        schema: "ntm-swarm-event/v1",
        event_id: ($swarm + ":r" + ($round|tostring) + ":" + $lane + ":" + $nonce + ":ACK:1"),
        event: "ACK",
        swarm: $swarm,
        round: $round,
        lane: $lane,
        nonce: $nonce,
        seq: 1,
        ts: $ts,
        fields: {task: ("Round " + ($round|tostring) + " " + $lane + " audit and synthesis")}
      }')"

    done_json="$(jq -nc \
      --arg swarm "${swarm}" \
      --argjson round "${round}" \
      --arg lane "${lane}" \
      --arg nonce "${nonce}" \
      --arg ts "${now_iso}" \
      --arg report "${report_rel}" \
      --arg rschema "${report_schema}" \
      --arg cname "${cname}" \
      --arg eff "${eff}" \
      '{
        schema: "ntm-swarm-event/v1",
        event_id: ($swarm + ":r" + ($round|tostring) + ":" + $lane + ":" + $nonce + ":DONE:1"),
        event: "DONE",
        swarm: $swarm,
        round: $round,
        lane: $lane,
        nonce: $nonce,
        seq: 1,
        ts: $ts,
        fields: {
          report: $report,
          schema: $rschema,
          verdict: "NEEDS_FIX",
          summary: ("Round " + ($round|tostring) + " " + $cname + " (effort=" + $eff + ") completed")
        }
      }')"

    # RUNTIME_COMMAND_ALLOW: ntm-swarm.sh
    brief_text="$("${front_door}" --session "${short_session}" brief "${pane}" \
      --coordinator "${lead}" \
      --thread "${thread_id}")" || return $?

    {
      printf '%s\n' "${brief_text}"
      cat <<EOF

---
## Exact Round ${round} Binding & Sentinel Delivery Contract

> **Precedence Rule:** This binding overrides the generic ACK/DONE subject, free-text body, and per-step \`fetch_inbox\` polling examples in the protocol header card above. Do **not** poll \`fetch_inbox\` or \`fetch_inbox_events\` in a loop and never call \`health_check\` (at most one optional non-blocking \`fetch_inbox(unread_only=true, mark_read=false)\` check immediately before \`DONE\` is permitted). Set \`ts\` in each JSON envelope to the current UTC ISO-8601 timestamp at send time, keep reasoning **effort = \`${eff}\`** across both parent and depth-1 economy leaf sub-agents (at most 4 concurrent read-only leaves), and follow your host CLI's exact tool contract:
> - **Claude Code (\`cc\`):** Load \`ToolSearch\` \`select:mcp__agent-mail__send_message\` (fallback \`mcp__mcp-agent-mail__send_message\`); inspect/write files exclusively with native \`Read\` (\`offset\`/\`limit\`), \`Grep\`, \`Glob\`, and \`Write\`—**never** call \`Bash\` \`sed\`, \`rtk proxy sed\`, \`awk\`, \`rtk bash\`, \`scripts/codesearch\`, or \`rtk rg\` with \`--pre*\` (which trigger interactive permission modals); use \`claude-haiku-5-5@${eff}\` for optional leaves.
> - **Codex CLI (\`cod\`):** Send via \`mcp__agent_mail__send_message\` (or code-mode \`ALL_TOOLS.find(t => t.name.endsWith("send_message") && t.name.includes("mail"))\`); inspect files with \`hashline read\` (or narrow plain \`sed -n '<start>,<end>p' <file>\` when shell-only—never \`rtk proxy sed\` or \`rtk read\`), and run single-command \`rtk jq\` and \`rtk rg\` without shell pipes; use \`gpt-6.1-terra@${eff}\` / \`gpt-6-luna@${eff}\` for optional leaves.
> - **Antigravity (\`agy\` / \`agyx\`):** First \`read_file\` \`<appDataDir>/mcp/agent-mail/send_message.json\`, then call \`call_mcp_tool(ServerName="agent-mail", ToolName="send_message", Arguments={...})\` (**never** built-in \`send_message\`); use native \`read_file\`/\`write_file\` with absolute paths and single \`rtk\` commands without shell pipes \`|\`; use \`invoke_subagent(TypeName="research", Model="flash", Workspace="inherit")\` for optional leaves.
> - **GitHub Copilot CLI (\`cop\`):** Send via \`agent-mail\` MCP \`send_message\` (\`agent-mail-send_message\`); run focused single \`rtk\` commands without compound pipelines; keep \`--reasoning-effort ${eff}\` on optional depth-1 leaves.

- **project_key**: \`${project_root}\`
- **name**: \`${cname}\`
- **lane**: \`${lane}\`
- **pane_id**: \`${pane}\`
- **effort**: \`${eff}\` (mandatory \`high\` on parent and depth-1 leaf sub-agents)
- **sender_name**: \`${mail}\`
- **coordinator (\`to\`)**: \`${lead_json}\`
- **swarm**: \`${swarm}\`
- **round**: \`${round}\`
- **nonce**: \`${nonce}\`
- **thread_id**: \`${thread_id}\`
- **sentinel_report_path**: \`${report_rel}\`
- **manifest_sidecar_path**: \`${manifest_rel}\`

### Step 1 — Send \`ACK\` Immediately via Agent Mail \`send_message\`
- \`project_key\`: \`${project_json}\`
- \`sender_name\`: \`${mail_json}\`
- \`to\`: \`${lead_json}\`
- \`thread_id\`: \`${thread_json}\`
- \`subject\`: \`${ack_subj}\`
- \`body_md\`:
\`\`\`json
${ack_json}
\`\`\`

### Step 2 — Write Deliverables in \`${round_dir}/\`
1. Write valid JSON sidecar \`${manifest_rel}\` and verify with \`rtk jq -e . ${manifest_rel}\`.
2. Write sentinel Markdown report \`${report_rel}\` with:
   - First non-blank line: \`${nonce}\`
   - Second line: \`verdict: APPROVE\` (or \`verdict: APPROVE_WITH_NITS\` / \`verdict: NEEDS_FIX\`)
   - Final non-blank line: \`END ${nonce}\`

### Step 3 — Send \`DONE\` ONLY After Deliverables Pass Validation
(Update \`ts\` to the send-time UTC timestamp and \`fields.verdict\` so it matches line 2 of \`${report_rel}\`!)
- \`project_key\`: \`${project_json}\`
- \`sender_name\`: \`${mail_json}\`
- \`to\`: \`${lead_json}\`
- \`thread_id\`: \`${thread_json}\`
- \`subject\`: \`${done_subj}\`
- \`body_md\`:
\`\`\`json
${done_json}
\`\`\`

---
EOF
      cat "${round_dir}/task-${slug}.body.md"
    } >"${prompt_file}"

    # RUNTIME_COMMAND_ALLOW: ntm-swarm.sh
    "${front_door}" send "${session}" "${pane}" "${prompt_file}" --nonce "${nonce}" || return $?
    # Stamp dispatch_ts AFTER tree-capture and pane dispatch complete (MON-4)
    # and atomically rewrite lanes.txt right after each send (M-09).
    lane_ts="$(date +%s)"
    _COORD_DISPATCH_TS[i]="${lane_ts}"
    include_end=0
    if ((i == ${#_COORD_SLUGS[@]} - 1)); then
      include_end=1
    fi
    ntm_coord::_publish_round_metadata "${round_dir}" "${swarm}" "${round}" "${lanes_schema}" "${session}" \
      "${round_effort}" "${mail_after}" "${require_tree_verify}" "${baseline_sha}" "${include_end}" "${with_sidecar}" "${strict_review}" 0 || return 1
    printf 'dispatched round=%s name=%s lane=%s effort=%s pane=%s mail=%s nonce=%s\n' \
      "${round}" "${cname}" "${lane}" "${eff}" "${pane}" "${mail}" "${nonce}"
  done
}

ntm_coord::lane_event_state() {
  local event_log="$1"
  local lane="$2"
  local expected_nonce="${3:-}"
  if [[ ! -f "${event_log}" ]]; then
    printf 'no\tno\t0\n'
    return 0
  fi
  awk -v l="${lane}" -v n="${expected_nonce}" '
    BEGIN { ack="no"; done_state="no"; done_seq=0; req_seq=1; rep_ok=0 }
    function nonce_matches() {
      if (n == "") return 1
      return (index($0, ":" n ":") > 0)
    }
    $0 ~ ("EVENT " l " (ACK|STATUS|BLOCKED|CONTRACT|ISSUE)") {
      if (nonce_matches()) ack="yes"
    }
    $0 ~ ("EVENT " l " DONE ") {
      if (nonce_matches()) {
        ack="yes"
        s=0
        for (k = 1; k <= NF; k++) {
          if ($k ~ /^seq=/) { sub(/^seq=/, "", $k); s = $k + 0 }
        }
        if (s >= req_seq && s >= done_seq) {
          done_seq = s
          if (rep_ok == 1) {
            done_state = "yes"
          } else if (done_state != "yes") {
            done_state = "pending"
          }
        }
      }
    }
    $0 ~ ("REPORT " l " \\{") {
      ack="yes"
      rep_ok = 1
      if (done_seq >= req_seq) {
        done_state = "yes"
      } else if (done_state == "no") {
        done_state = "pending"
      }
    }
    $0 ~ ("REPORT-PENDING " l " ") || $0 ~ ("REPORT-INTERIM " l " ") {
      if (done_state != "yes") {
        done_state = "pending"
      }
    }
    $0 ~ ("REPORT-INVALID " l " ") {
      rep_ok = 0
      done_state = "invalid"
      if (done_seq >= req_seq) req_seq = done_seq + 1
    }
    $0 ~ ("REPORT-REOPENED " l " ") {
      rep_ok = 0
      done_state = "reopen"
      if (done_seq >= req_seq) req_seq = done_seq + 1
    }
    $0 ~ ("EVENT " l " NACK ") {
      if ($0 ~ /:lead_to_lane:/) {
        if (nonce_matches()) {
          rep_ok = 0
          done_state = "nack"
          if (done_seq >= req_seq) req_seq = done_seq + 1
        }
      } else if (nonce_matches()) {
        ack = "yes"
      }
    }
    END { printf "%s\t%s\t%d\n", ack, done_state, done_seq }
  ' "${event_log}"
}

ntm_coord::heartbeat_summary() {
  local round_dir="$1"
  local event_log="${round_dir}/events.log"
  local out="" i slug lane pane eff cname nonce ack done_state done_seq md_sz mf_sz done_disp
  ntm_coord::hydrate_nonces_from_lanes_file "${round_dir}/lanes.txt"
  for ((i = 0; i < ${#_COORD_SLUGS[@]}; i++)); do
    slug="${_COORD_SLUGS[i]}"
    lane="${_COORD_LANES[i]}"
    pane="${_COORD_PANES[i]}"
    eff="${_COORD_EFFORTS[i]:-${NTM_COORD_DEFAULT_EFFORT}}"
    cname="$(ntm_coord::canonical_name "${lane}" "${pane}")"
    nonce="${_COORD_NONCES[i]:-}"
    IFS=$'\t' read -r ack done_state done_seq <<<"$(ntm_coord::lane_event_state "${event_log}" "${lane}" "${nonce}")"
    if [[ "${done_state}" == "yes" ]]; then
      done_disp="${done_seq}"
    elif [[ "${done_state}" == "no" ]]; then
      done_disp="0"
    else
      done_disp="${done_state}"
    fi
    md_sz="0B"
    if [[ -f "${round_dir}/${slug}.md" ]]; then
      md_sz="$(wc -c <"${round_dir}/${slug}.md" | tr -d '[:space:]')B"
    fi
    mf_sz="0B"
    if [[ -f "${round_dir}/${slug}.manifest.json" ]]; then
      mf_sz="$(wc -c <"${round_dir}/${slug}.manifest.json" | tr -d '[:space:]')B"
    fi
    out+="${out:+ | }${cname}(effort=${eff}):ack=${ack},done=${done_disp},md=${md_sz},json=${mf_sz}"
  done
  printf '%s\n' "${out}"
}

ntm_coord::kill_descendants() {
  local parent_pid="$1"
  local sig="${2:-TERM}"
  [[ -n "${parent_pid}" ]] || return 0
  local child
  while IFS= read -r child; do
    [[ -n "${child}" ]] || continue
    ntm_coord::kill_descendants "${child}" "${sig}"
  done < <(pgrep -P "${parent_pid}" 2>/dev/null || true)
  kill "-${sig}" "${parent_pid}" 2>/dev/null || true
}

ntm_coord::_resolve_only_target() {
  local token="$1" i
  if [[ "${token}" =~ ^%[0-9]+$ ]]; then
    for ((i = 0; i < ${#_COORD_PANES[@]}; i++)); do
      if [[ "${_COORD_PANES[i]}" == "${token}" ]]; then
        printf '%s\n' "${_COORD_LANES[i]}"
        return 0
      fi
    done
    return 1
  fi
  for ((i = 0; i < ${#_COORD_LANES[@]}; i++)); do
    if [[ "${_COORD_LANES[i]}" == "${token}" ]]; then
      printf '%s\n' "${_COORD_LANES[i]}"
      return 0
    fi
  done
  for ((i = 0; i < ${#_COORD_SLUGS[@]}; i++)); do
    if [[ "${_COORD_SLUGS[i]}" == "${token}" ]]; then
      printf '%s\n' "${_COORD_LANES[i]}"
      return 0
    fi
  done
  return 1
}

ntm_coord::normalize_watch_only() {
  local spec="$1" item kind target resolved out=""
  local -a items=()
  local IFS=','
  read -r -a items <<<"${spec}"
  if ((${#items[@]} == 0)); then
    ntm_coord::err "--only requires a non-empty filter"
    return 64
  fi
  for item in "${items[@]}"; do
    if [[ -z "${item}" ]]; then
      ntm_coord::err "empty item in --only: ${spec}"
      return 64
    fi
    if [[ "${item}" == *:* ]]; then
      kind="${item%%:*}"
      target="${item#*:}"
      if [[ "${kind}" != '*' && ! "${kind}" =~ ^[A-Za-z][A-Za-z0-9_-]*$ ]]; then
        ntm_coord::err "invalid --only kind '${kind}' in '${item}'"
        return 64
      fi
      if [[ "${target}" =~ ^%[0-9]+$ ]]; then
        if ! resolved="$(ntm_coord::_resolve_only_target "${target}")"; then
          ntm_coord::err "unknown pane '${target}' in --only '${item}'"
          return 64
        fi
        target="${resolved}"
      elif resolved="$(ntm_coord::_resolve_only_target "${target}")"; then
        target="${resolved}"
      elif [[ ! "${target}" =~ ^[A-Za-z0-9._-]+$ ]]; then
        ntm_coord::err "invalid --only target '${target}' in '${item}'"
        return 64
      fi
      out+="${out:+,}${kind}:${target}"
    elif [[ "${item}" =~ ^%[0-9]+$ ]]; then
      if ! resolved="$(ntm_coord::_resolve_only_target "${item}")"; then
        ntm_coord::err "unknown pane '${item}' in --only"
        return 64
      fi
      out+="${out:+,}*:${resolved}"
    elif resolved="$(ntm_coord::_resolve_only_target "${item}")"; then
      out+="${out:+,}*:${resolved}"
    elif [[ "${item}" =~ ^[A-Za-z][A-Za-z0-9_-]*$ ]]; then
      out+="${out:+,}${item}"
    else
      ntm_coord::err "invalid --only filter item: ${item}"
      return 64
    fi
  done
  printf '%s\n' "${out}"
}

ntm_coord::_read_lanes_header_value() {
  local lanes_file="$1" key="$2" raw_line word
  local -a hdr_words=()
  [[ -f "${lanes_file}" ]] || return 0
  while IFS= read -r raw_line; do
    [[ "${raw_line}" == \#* ]] || continue
    IFS=' ' read -r -a hdr_words <<<"${raw_line#\#}"
    for word in ${hdr_words[@]+"${hdr_words[@]}"}; do
      if [[ "${word}" == "${key}="* ]]; then
        printf '%s\n' "${word#"${key}="}"
        return 0
      fi
    done
  done <"${lanes_file}"
  return 0
}

ntm_coord::_read_default_mail_after() {
  local round_dir="$1" lanes_file="${2:-${1}/lanes.txt}" allow_dotfile="${3:-1}" val="" raw_line word
  local -a hdr_words=()
  if ((allow_dotfile == 1)) && [[ -f "${round_dir}/.mail-after" && ! -L "${round_dir}/.mail-after" ]]; then
    val="$(tr -d '[:space:]' <"${round_dir}/.mail-after" 2>/dev/null)" || val=""
    if [[ "${val}" =~ ^[0-9]+$ ]]; then
      printf '%s\n' "${val}"
      return 0
    fi
  fi
  if [[ -f "${lanes_file}" ]]; then
    while IFS= read -r raw_line; do
      [[ "${raw_line}" == \#* ]] || continue
      IFS=' ' read -r -a hdr_words <<<"${raw_line#\#}"
      for word in ${hdr_words[@]+"${hdr_words[@]}"}; do
        case "${word}" in
          mail_after=*)
            val="${word#mail_after=}"
            if [[ "${val}" =~ ^[0-9]+$ ]]; then
              printf '%s\n' "${val}"
              return 0
            fi
            ;;
        esac
      done
    done <"${lanes_file}"
  fi
  return 0
}

# Run watch-round inside a subshell so signal/EXIT traps and optional
# AGENT_MAIL_VALIDATOR_BIN never alter the caller shell's traps or environment.
ntm_coord::cmd_watch_round() (
  local round_dir="" lead="" swarm="" lanes_csv="" interval="10" heartbeat="0" timeout="2400"
  local validator="" front_door="" allow_non_high=0 allow_unmanaged_round=0 watch_only="" mail_after=""
  while (($# > 0)); do
    case "$1" in
      --round-dir)
        (($# >= 2)) || { ntm_coord::err "--round-dir requires a value"; exit 64; }
        round_dir="$2"; shift 2 ;;
      --lead)
        (($# >= 2)) || { ntm_coord::err "--lead requires a value"; exit 64; }
        lead="$2"; shift 2 ;;
      --swarm)
        (($# >= 2)) || { ntm_coord::err "--swarm requires a value"; exit 64; }
        swarm="$2"; shift 2 ;;
      --lanes)
        (($# >= 2)) || { ntm_coord::err "--lanes requires SLUG:LANE:%N[@EFFORT],..."; exit 64; }
        lanes_csv="$2"; shift 2 ;;
      --allow-non-high-effort)
        allow_non_high=1; shift ;;
      --allow-unmanaged-round)
        allow_unmanaged_round=1; shift ;;
      --interval)
        (($# >= 2)) || { ntm_coord::err "--interval requires seconds"; exit 64; }
        interval="$2"; shift 2 ;;
      --heartbeat)
        (($# >= 2)) || { ntm_coord::err "--heartbeat requires seconds"; exit 64; }
        heartbeat="$2"; shift 2 ;;
      --heartbeat=*)
        heartbeat="${1#--heartbeat=}"; shift ;;
      --timeout)
        (($# >= 2)) || { ntm_coord::err "--timeout requires seconds"; exit 64; }
        timeout="$2"; shift 2 ;;
      --only)
        (($# >= 2)) || { ntm_coord::err "--only requires a filter spec"; exit 64; }
        watch_only="$2"; shift 2 ;;
      --only=*)
        watch_only="${1#--only=}"; shift ;;
      --mail-after)
        (($# >= 2)) || { ntm_coord::err "--mail-after requires a cursor integer"; exit 64; }
        mail_after="$2"; shift 2 ;;
      --mail-after=*)
        mail_after="${1#--mail-after=}"; shift ;;
      --validator)
        (($# >= 2)) || { ntm_coord::err "--validator requires a path"; exit 64; }
        validator="$2"; shift 2 ;;
      --front-door)
        (($# >= 2)) || { ntm_coord::err "--front-door requires a path"; exit 64; }
        front_door="$2"; shift 2 ;;
      *)
        ntm_coord::err "unknown watch-round flag: $1"
        exit 64 ;;
    esac
  done

  if [[ -z "${round_dir}" || -z "${lead}" || -z "${swarm}" ]]; then
    ntm_coord::err "watch-round requires --round-dir, --lead, and --swarm"
    exit 64
  fi
  if [[ ! "${interval}" =~ ^[1-9][0-9]*$ ]]; then
    ntm_coord::err "--interval must be positive whole seconds: ${interval}"
    exit 64
  fi
  if [[ ! "${heartbeat}" =~ ^[0-9]+$ ]]; then
    ntm_coord::err "--heartbeat must be non-negative whole seconds (0 disables heartbeats): ${heartbeat}"
    exit 64
  fi
  if [[ ! "${timeout}" =~ ^[0-9]+$ ]]; then
    ntm_coord::err "--timeout must be non-negative whole seconds: ${timeout}"
    exit 64
  fi
  if [[ -n "${mail_after}" && ! "${mail_after}" =~ ^[0-9]+$ ]]; then
    ntm_coord::err "--mail-after must be a non-negative integer cursor: ${mail_after}"
    exit 64
  fi
  # R3-M01: Reject symlinked ROUND_DIR or any symlink ancestor before touching
  # files inside ROUND_DIR or computing the policy lookup key.
  if ntm_coord::_round_dir_has_symlink_component "${round_dir}"; then
    printf '[%s] TREE-VERIFY-FAILED dir=%s reason=round_dir_symlink\n' \
      "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "${round_dir}"
    exit 6
  fi
  if [[ ! -d "${round_dir}" ]]; then
    ntm_coord::err "round directory not found: ${round_dir}"
    exit 66
  fi
  front_door="$(ntm_coord::resolve_front_door "${front_door}")" || exit $?

  local require_tree_verify=0 expected_baseline_sha="" policy_fail_reason=""
  local managed_policy=0 strict_review=0 expected_lanes_sha="" expected_lanes_meta_sha=""
  local watch_lanes_file="${round_dir}/lanes.txt" watch_meta_file=""
  local abs_round_dir="" round_key="" state_root="" round_state_dir="" policy_file="" auth_lanes_file="" auth_meta_file=""
  abs_round_dir="$(cd -P -- "${round_dir}" && pwd -P)" || exit 1
  round_key="$(ntm_coord::_sha256_str "${abs_round_dir}")" || exit 1
  state_root="$(ntm_coord::_coord_state_root)"
  round_state_dir="${state_root}/${round_key}"
  policy_file="${round_state_dir}/policy.env"
  auth_lanes_file="${round_state_dir}/lanes.authoritative.txt"
  auth_meta_file="${round_state_dir}/lanes-meta.authoritative.tsv"

  # R2-M06 / R3-M01 / R3-M12: Enforce coordinator-private authoritative policy
  # and lanes snapshot by default; never silently fall back to lane-writable
  # ROUND_DIR/lanes.txt unless --allow-unmanaged-round is explicitly set.
  if ntm_coord::_coord_state_has_symlink_component "${state_root}" "${round_state_dir}" "${policy_file}" "${auth_lanes_file}" "${auth_meta_file}"; then
    require_tree_verify=1
    policy_fail_reason="coord_state_symlink"
  elif [[ -e "${policy_file}" ]]; then
    local cur_uid="" dir_um="" pol_um="" lanes_um="" meta_um=""
    cur_uid="$(id -u)" || cur_uid=""
    if [[ ! -f "${policy_file}" || ! -r "${policy_file}" ]]; then
      require_tree_verify=1
      policy_fail_reason="coord_policy_unreadable"
    elif ! dir_um="$(ntm_coord::_path_uid_mode "${round_state_dir}")" \
      || ! pol_um="$(ntm_coord::_path_uid_mode "${policy_file}")" \
      || [[ -z "${cur_uid}" || "${dir_um}" != "${cur_uid} 700" || "${pol_um}" != "${cur_uid} 600" ]]; then
      require_tree_verify=1
      policy_fail_reason="coord_policy_permissions_invalid"
    else
      local p_key="" p_val="" p_version="" p_round_dir="" p_swarm="" p_round="" p_schema="" p_strict="" p_req="" p_sha="" p_lanes_sha="" p_lanes_meta_sha=""
      while IFS='=' read -r p_key p_val; do
        case "${p_key}" in
          version) p_version="${p_val}" ;;
          round_dir) p_round_dir="${p_val}" ;;
          swarm) p_swarm="${p_val}" ;;
          round) p_round="${p_val}" ;;
          schema) p_schema="${p_val}" ;;
          strict_review) p_strict="${p_val}" ;;
          require_tree_verify) p_req="${p_val}" ;;
          tree_baseline_sha256) p_sha="${p_val}" ;;
          lanes_sha256) p_lanes_sha="${p_val}" ;;
          lanes_meta_sha256) p_lanes_meta_sha="${p_val}" ;;
        esac
      done <"${policy_file}"
      if [[ "${p_version}" != "1" || "${p_round_dir}" != "${abs_round_dir}" || "${p_swarm}" != "${swarm}" ]] \
        || [[ ! "${p_round}" =~ ^[1-9][0-9]*$ ]] \
        || [[ "${p_schema}" != "review" && "${p_schema}" != "report" ]] \
        || [[ "${p_req}" != "0" && "${p_req}" != "1" ]] \
        || [[ "${p_strict}" != "0" && "${p_strict}" != "1" ]] \
        || [[ "${p_schema}" == "review" && "${p_strict}" != "1" ]]; then
        require_tree_verify=1
        policy_fail_reason="coord_policy_invalid"
      else
        local auth_lanes_actual_sha="" live_lanes_sha="" auth_meta_actual_sha="" live_meta_sha=""
        if [[ ! "${p_lanes_sha}" =~ ^[0-9a-f]{64}$ ]] \
          || [[ ! -f "${auth_lanes_file}" || ! -r "${auth_lanes_file}" ]] \
          || ! lanes_um="$(ntm_coord::_path_uid_mode "${auth_lanes_file}")" \
          || [[ "${lanes_um}" != "${cur_uid} 600" ]] \
          || ! auth_lanes_actual_sha="$(ntm_coord::_sha256_file "${auth_lanes_file}" 2>/dev/null)" \
          || [[ "${auth_lanes_actual_sha}" != "${p_lanes_sha}" ]]; then
          require_tree_verify=1
          policy_fail_reason="coord_policy_lanes_invalid"
        elif [[ ! "${p_lanes_meta_sha}" =~ ^[0-9a-f]{64}$ ]] \
          || [[ ! -f "${auth_meta_file}" || ! -r "${auth_meta_file}" ]] \
          || ! meta_um="$(ntm_coord::_path_uid_mode "${auth_meta_file}")" \
          || [[ "${meta_um}" != "${cur_uid} 600" ]] \
          || ! auth_meta_actual_sha="$(ntm_coord::_sha256_file "${auth_meta_file}" 2>/dev/null)" \
          || [[ "${auth_meta_actual_sha}" != "${p_lanes_meta_sha}" ]]; then
          require_tree_verify=1
          policy_fail_reason="coord_policy_lanes_invalid"
        elif [[ -L "${round_dir}/lanes.txt" || ! -f "${round_dir}/lanes.txt" || ! -r "${round_dir}/lanes.txt" ]] \
          || ! live_lanes_sha="$(ntm_coord::_sha256_file "${round_dir}/lanes.txt" 2>/dev/null)" \
          || [[ "${live_lanes_sha}" != "${p_lanes_sha}" ]]; then
          require_tree_verify=1
          policy_fail_reason="lanes_tampered"
        elif [[ -L "${round_dir}/lanes-meta.tsv" || ! -f "${round_dir}/lanes-meta.tsv" || ! -r "${round_dir}/lanes-meta.tsv" ]] \
          || ! live_meta_sha="$(ntm_coord::_sha256_file "${round_dir}/lanes-meta.tsv" 2>/dev/null)" \
          || [[ "${live_meta_sha}" != "${p_lanes_meta_sha}" ]]; then
          require_tree_verify=1
          policy_fail_reason="lanes_meta_tampered"
        else
          managed_policy=1
          expected_lanes_sha="${p_lanes_sha}"
          expected_lanes_meta_sha="${p_lanes_meta_sha}"
          watch_lanes_file="${auth_lanes_file}"
          watch_meta_file="${auth_meta_file}"
          strict_review="${p_strict}"
          if [[ "${p_req}" == "1" || "${p_schema}" == "review" ]]; then
            require_tree_verify=1
            if [[ "${p_sha}" =~ ^[0-9a-f]{64}$ ]]; then
              expected_baseline_sha="${p_sha}"
            else
              policy_fail_reason="coord_policy_invalid_digest"
            fi
          else
            require_tree_verify=0
            if [[ -e "${round_dir}/.tree-baseline.manifest" || -L "${round_dir}/.tree-baseline.manifest" ]]; then
              require_tree_verify=1
              if [[ "${p_sha}" =~ ^[0-9a-f]{64}$ ]]; then
                expected_baseline_sha="${p_sha}"
              else
                policy_fail_reason="missing_baseline_digest"
              fi
            fi
          fi
        fi
      fi
    fi
  elif ((allow_unmanaged_round == 0)); then
    require_tree_verify=1
    policy_fail_reason="coord_policy_missing"
  else
    # Explicit --allow-unmanaged-round opt-in for manual/synthetic rounds without dispatch-round.
    local req_tree_hdr="" hdr_baseline_sha=""
    req_tree_hdr="$(ntm_coord::_read_lanes_header_value "${round_dir}/lanes.txt" "require_tree_verify")"
    hdr_baseline_sha="$(ntm_coord::_read_lanes_header_value "${round_dir}/lanes.txt" "tree_baseline_sha256")"
    if [[ "${req_tree_hdr}" == "1" || "${req_tree_hdr}" == "true" || -n "${hdr_baseline_sha}" ]] \
      || [[ -e "${round_dir}/.tree-baseline.manifest" || -L "${round_dir}/.tree-baseline.manifest" ]]; then
      require_tree_verify=1
      if [[ "${hdr_baseline_sha}" =~ ^[0-9a-f]{64}$ ]]; then
        expected_baseline_sha="${hdr_baseline_sha}"
      else
        policy_fail_reason="missing_baseline_digest"
      fi
    fi
  fi

  local event_log="${round_dir}/events.log"
  if [[ -n "${policy_fail_reason}" ]]; then
    printf '[%s] TREE-VERIFY-FAILED dir=%s reason=%s\n' \
      "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "${round_dir}" "${policy_fail_reason}" | tee -a "${event_log}"
    exit 6
  fi

  if [[ -n "${lanes_csv}" ]]; then
    ntm_coord::parse_lanes_csv "${lanes_csv}" "${NTM_COORD_DEFAULT_EFFORT}" "${allow_non_high}" || exit $?
    ntm_coord::hydrate_nonces_from_lanes_file "${watch_lanes_file}" "${watch_meta_file}"
  else
    ntm_coord::load_lanes_from_file "${watch_lanes_file}" "${watch_meta_file}" || exit $?
  fi
  if [[ -n "${watch_only}" ]]; then
    watch_only="$(ntm_coord::normalize_watch_only "${watch_only}")" || exit $?
  else
    watch_only="${NTM_COORD_DEFAULT_WATCH_ONLY}"
  fi
  if [[ -z "${mail_after}" ]]; then
    local allow_dot_mail_after=1
    if ((managed_policy == 1)); then
      allow_dot_mail_after=0
    fi
    mail_after="$(ntm_coord::_read_default_mail_after "${round_dir}" "${watch_lanes_file}" "${allow_dot_mail_after}")"
  fi
  if [[ -n "${validator}" ]]; then
    if [[ "${validator}" != /* ]]; then
      local val_dir
      val_dir="$(cd "$(dirname "${validator}")" && pwd -P)" || exit 69
      validator="${val_dir}/$(basename "${validator}")"
    fi
    export AGENT_MAIL_VALIDATOR_BIN="${validator}"
  fi
  local fifo_dir="" fifo="" watcher_pid="" hb_pid="" baseline_copy="" watch_rc=0
  fifo_dir="$(mktemp -d "${round_dir}/.watch-fifo.XXXXXX")" || exit 1
  fifo="${fifo_dir}/stream"
  mkfifo "${fifo}" || { rm -rf -- "${fifo_dir}"; exit 1; }

  # shellcheck disable=SC2329 # invoked indirectly via trap
  cleanup_subshell_watch() {
    local ec=$?
    trap - INT TERM EXIT
    if [[ -n "${hb_pid}" ]]; then
      ntm_coord::kill_descendants "${hb_pid}" TERM
      wait "${hb_pid}" 2>/dev/null || true
      hb_pid=""
    fi
    if [[ -n "${watcher_pid}" ]]; then
      ntm_coord::kill_descendants "${watcher_pid}" TERM
      wait "${watcher_pid}" 2>/dev/null || true
      watcher_pid=""
    fi
    if [[ -n "${baseline_copy}" && -e "${baseline_copy}" ]]; then
      rm -f -- "${baseline_copy}"
      baseline_copy=""
    fi
    if [[ -n "${fifo_dir}" && -d "${fifo_dir}" ]]; then
      rm -rf -- "${fifo_dir}"
      fifo_dir=""
    fi
    exit "${ec}"
  }
  trap 'cleanup_subshell_watch' INT TERM EXIT

  printf '[%s] MONITOR-START swarm=%s dir=%s interval=%ss heartbeat=%ss effort=%s\n' \
    "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "${swarm}" "${round_dir}" "${interval}" "${heartbeat}" "${_COORD_EFFORTS[0]:-${NTM_COORD_DEFAULT_EFFORT}}" \
    | tee -a "${event_log}"

  local -a watch_cmd=(
    "${front_door}" watch "${round_dir}"
    --lead "${lead}"
    --swarm "${swarm}"
    --format lines
    --interval "${interval}"
    --timeout "${timeout}"
  )
  if [[ -n "${watch_only}" ]]; then
    watch_cmd+=(--only "${watch_only}")
  fi
  if [[ -n "${mail_after}" ]]; then
    watch_cmd+=(--mail-after "${mail_after}")
  fi
  if ((managed_policy == 1)); then
    watch_cmd+=(--lanes-file "${watch_lanes_file}")
    if [[ -n "${watch_meta_file}" ]]; then
      watch_cmd+=(--lanes-meta "${watch_meta_file}")
    fi
    if ((strict_review == 1)); then
      watch_cmd+=(--strict-review)
    fi
  fi

  # RUNTIME_COMMAND_ALLOW: ntm-swarm.sh
  "${watch_cmd[@]}" >"${fifo}" 2>&1 &
  watcher_pid=$!

  if ((heartbeat > 0)); then
    (
      while kill -0 "${watcher_pid}" 2>/dev/null; do
        sleep "${heartbeat}" || break
        kill -0 "${watcher_pid}" 2>/dev/null || break
        printf '[%s] STATUS-HEARTBEAT %s\n' \
          "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$(ntm_coord::heartbeat_summary "${round_dir}")" \
          | tee -a "${event_log}"
      done
    ) &
    hb_pid=$!
  fi

  local line decorated
  while IFS= read -r line; do
    decorated="$(ntm_coord::decorate_watch_line "${line}")"
    printf '[%s] %s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "${decorated}" | tee -a "${event_log}"
  done <"${fifo}"

  if wait "${watcher_pid}"; then
    watch_rc=0
  else
    watch_rc=$?
  fi
  watcher_pid=""
  if [[ -n "${hb_pid}" ]]; then
    ntm_coord::kill_descendants "${hb_pid}" TERM
    wait "${hb_pid}" 2>/dev/null || true
    hb_pid=""
  fi
  # R3-m01: Verify every armed round even on non-zero watcher exit (timeout,
  # WATCH-BLOCKED, or NACK exhaustion) so a lane cannot skip tree attestation
  # by stalling. Re-verify ROUND_DIR was not swapped for a symlink mid-round.
  if ntm_coord::_round_dir_has_symlink_component "${round_dir}"; then
    printf '[%s] TREE-VERIFY-FAILED dir=%s reason=round_dir_symlink watch_rc=%s\n' \
      "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "${round_dir}" "${watch_rc}"
    exit 6
  fi
  if ((require_tree_verify == 1)) || [[ -e "${round_dir}/.tree-baseline.manifest" || -L "${round_dir}/.tree-baseline.manifest" ]]; then
    local baseline_file="${round_dir}/.tree-baseline.manifest"
    local actual_baseline_sha="" verify_err="" verify_rc=0
    if [[ ! "${expected_baseline_sha}" =~ ^[0-9a-f]{64}$ ]]; then
      printf '[%s] TREE-VERIFY-FAILED dir=%s reason=missing_baseline_digest watch_rc=%s\n' \
        "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "${round_dir}" "${watch_rc}" | tee -a "${event_log}"
      ((watch_rc == 0)) && watch_rc=6
    elif [[ -L "${baseline_file}" || ! -f "${baseline_file}" || ! -r "${baseline_file}" ]]; then
      printf '[%s] TREE-VERIFY-FAILED dir=%s reason=baseline_missing_or_unreadable watch_rc=%s\n' \
        "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "${round_dir}" "${watch_rc}" | tee -a "${event_log}"
      ((watch_rc == 0)) && watch_rc=6
    elif ! baseline_copy="$(umask 077 && mktemp "${TMPDIR:-/tmp}/ntm-coord-baseline.XXXXXX")" \
      || ! cat -- "${baseline_file}" >"${baseline_copy}"; then
      printf '[%s] TREE-VERIFY-FAILED dir=%s reason=baseline_copy_failed watch_rc=%s\n' \
        "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "${round_dir}" "${watch_rc}" | tee -a "${event_log}"
      ((watch_rc == 0)) && watch_rc=6
    elif ! actual_baseline_sha="$(ntm_coord::_sha256_file "${baseline_copy}" 2>/dev/null)" \
      || [[ "${actual_baseline_sha}" != "${expected_baseline_sha}" ]]; then
      printf '[%s] TREE-VIOLATION dir=%s reason=baseline_digest_mismatch expected=%s actual=%s watch_rc=%s\n' \
        "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "${round_dir}" "${expected_baseline_sha}" "${actual_baseline_sha:-unreadable}" "${watch_rc}" \
        | tee -a "${event_log}"
      watch_rc=5
    else
      if verify_err="$(ntm_coord::cmd_tree_verify "${baseline_copy}" 2>&1 >/dev/null)"; then
        verify_rc=0
      else
        verify_rc=$?
      fi
      if ((verify_rc == 0)); then
        printf '[%s] TREE-VERIFY-OK dir=%s watch_rc=%s\n' \
          "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "${round_dir}" "${watch_rc}" | tee -a "${event_log}"
      elif ((verify_rc == 1)); then
        printf '[%s] TREE-VIOLATION dir=%s watch_rc=%s\n%s\n' \
          "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "${round_dir}" "${watch_rc}" "${verify_err}" | tee -a "${event_log}"
        watch_rc=5
      else
        printf '[%s] TREE-VERIFY-FAILED dir=%s reason=snapshot_error rc=%s watch_rc=%s\n%s\n' \
          "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "${round_dir}" "${verify_rc}" "${watch_rc}" "${verify_err}" | tee -a "${event_log}"
        ((watch_rc == 0)) && watch_rc=6
      fi
    fi
    if [[ -n "${baseline_copy}" ]]; then
      rm -f -- "${baseline_copy}"
      baseline_copy=""
    fi
  fi
  if ((managed_policy == 1)) && [[ -n "${expected_lanes_sha}" ]]; then
    local post_lanes_sha=""
    if [[ -L "${round_dir}/lanes.txt" || ! -f "${round_dir}/lanes.txt" || ! -r "${round_dir}/lanes.txt" ]] \
      || ! post_lanes_sha="$(ntm_coord::_sha256_file "${round_dir}/lanes.txt" 2>/dev/null)" \
      || [[ "${post_lanes_sha}" != "${expected_lanes_sha}" ]]; then
      printf '[%s] TREE-VERIFY-FAILED dir=%s reason=lanes_tampered watch_rc=%s\n' \
        "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "${round_dir}" "${watch_rc}" | tee -a "${event_log}"
      ((watch_rc == 0)) && watch_rc=6
    fi
  fi
  if ((managed_policy == 1)) && [[ -n "${expected_lanes_meta_sha}" ]]; then
    local post_meta_sha=""
    if [[ -L "${round_dir}/lanes-meta.tsv" || ! -f "${round_dir}/lanes-meta.tsv" || ! -r "${round_dir}/lanes-meta.tsv" ]] \
      || ! post_meta_sha="$(ntm_coord::_sha256_file "${round_dir}/lanes-meta.tsv" 2>/dev/null)" \
      || [[ "${post_meta_sha}" != "${expected_lanes_meta_sha}" ]]; then
      printf '[%s] TREE-VERIFY-FAILED dir=%s reason=lanes_meta_tampered watch_rc=%s\n' \
        "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "${round_dir}" "${watch_rc}" | tee -a "${event_log}"
      ((watch_rc == 0)) && watch_rc=6
    fi
  fi
  printf '[%s] FINAL-STATUS %s\n' \
    "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$(ntm_coord::heartbeat_summary "${round_dir}")" \
    | tee -a "${event_log}"
  printf '[%s] MONITOR-EXIT dir=%s effort=%s rc=%s\n' \
    "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "${round_dir}" "${_COORD_EFFORTS[0]:-${NTM_COORD_DEFAULT_EFFORT}}" "${watch_rc}" \
    | tee -a "${event_log}"
  exit "${watch_rc}"
)

ntm_coord::latest_round_dir() {
  local swarm_dir="$1"
  local best_dir="" best_num=0 d base num
  for d in "${swarm_dir}"/r*; do
    [[ -d "${d}" ]] || continue
    base="${d##*/}"
    if [[ "${base}" =~ ^r([1-9][0-9]*)$ ]]; then
      num=$((10#${BASH_REMATCH[1]}))
      if ((num > best_num)); then
        best_num="${num}"
        best_dir="${d}"
      fi
    fi
  done
  if [[ -z "${best_dir}" ]]; then
    ntm_coord::err "no valid round directory (r<N>) found under ${swarm_dir}"
    return 66
  fi
  printf '%s\n' "${best_dir}"
}

# Render the selected Markdown checklist from one read per refresh. The
# checklist describes planned work. Pane and watcher evidence is independent.
ntm_coord::render_plan() {
  local plan="$1"
  if [[ ! -f "${plan}" || ! -r "${plan}" ]]; then
    ntm_coord::err "--plan requires a readable regular file"
    return 66
  fi
  awk '
    {
      sub(/\r$/, "")
      # Accept indented fences. Only flush-left bullets belong to the plan.
      line = $0
      sub(/^ ? ? ?/, "", line)
      if (match(line, /^`+|^~+/) && RLENGTH >= 3) {
        marker = substr(line, 1, 1)
        if (!fence) { fence = marker; width = RLENGTH }
        else if (marker == fence && RLENGTH >= width && substr(line, RLENGTH+1) ~ /^[[:space:]]*$/) fence = ""
        next
      }
      if (fence) next
      if (sub(/^##[[:space:]]+/, "")) {
        gsub(/[[:cntrl:]]/, " ")
        phase = $0
        next
      }
      if (!sub(/^[-*+][[:blank:]]+\[/, "") || !match($0, /^[ xX~!]\][[:blank:]]+/)) next
      state = substr($0, 1, 1)
      title = substr($0, RLENGTH+1)
      gsub(/[[:cntrl:]]/, " ", title)
      if (title !~ /[^[:space:]]/) next
      label = (phase == "" ? "" : phase " / ") title
      if (state == "x" || state == "X") done++
      else if (state == "~") active[++nactive] = label
      else if (state == "!") blocked[++nblocked] = label
      else { if (!pending) next_task = label; pending++ }
    }
    END {
      total = done + nactive + nblocked + pending
      printf "PLAN  %d/%d checked  |  %d in progress  |  %d pending  |  %d blocked\n", done, total, nactive, pending, nblocked
      for (i = 1; i <= nactive; i++) print "Current  " active[i]
      for (i = 1; i <= nblocked; i++) print "Blocked  " blocked[i]
      if (pending) print "Next     " next_task
    }
  ' <"${plan}" || return 66
}

ntm_coord::render_status_once() {
  local front_door="$1"
  local session="$2"
  local swarm_dir="$3"
  local lanes_csv="$4"
  local allow_non_high="${5:-0}"
  local plan="${6:-}"
  local board="${7:-0}"
  local rdir event_log ts status_json sess_state
  ts="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
  if [[ -n "${plan}" ]]; then
    ntm_coord::render_plan "${plan}" || return $?
  fi

  # RUNTIME_COMMAND_ALLOW: ntm-swarm.sh
  if ! status_json="$("${front_door}" --session "${session}" status 2>/dev/null)"; then
    printf '[%s] session=%s status=unavailable\n' "${ts}" "${session}"
    return 1
  fi
  sess_state="$(jq -r '.status // "unknown"' <<<"${status_json}")"
  if [[ "${sess_state}" == "cleaned_up" || "${sess_state}" == "stopped" ]]; then
    printf '[%s] session=%s status=%s — exiting status monitor\n' "${ts}" "${session}" "${sess_state}"
    return 2
  fi

  if ((board == 1)); then
    jq -r '
      if (.pane_view | type) != "array" then "Session attention unavailable (no pane observations)"
      else .pane_view[]
      | select(.pane_id | strings | test("^%[0-9]+$"))
      | (if .pane_alive == false then "pane gone"
         elif .generation_matches_record == false then "pane generation changed"
         elif .cli_running == false then "CLI stopped"
         elif .trust_screen == true then "workspace trust prompt"
         elif (.dialog | type) == "string" and .dialog != "" and .dialog != "none" then
           "dialog: " + (if (.dialog | test("^[A-Za-z0-9_-]{1,64}$")) then .dialog else "unclassified" end)
         elif .cli_running == null and .pane_alive == null and .working == null then "pane state unknown"
         else empty end) as $reason
      | "Session attention  " + .pane_id + "  " + $reason
      end
    ' <<<"${status_json}" || return 1
  fi

  if ! rdir="$(ntm_coord::latest_round_dir "${swarm_dir}" 2>/dev/null)"; then
    printf '[%s] session=%s state=%s round=none\n' "${ts}" "${session}" "${sess_state}"
    return 0
  fi
  event_log="${rdir}/events.log"

  if [[ -n "${lanes_csv}" ]]; then
    ntm_coord::parse_lanes_csv "${lanes_csv}" "${NTM_COORD_DEFAULT_EFFORT}" "${allow_non_high}" || return 1
    ntm_coord::hydrate_nonces_from_lanes_file "${rdir}/lanes.txt"
  elif [[ -f "${rdir}/lanes.txt" ]]; then
    ntm_coord::load_lanes_from_file "${rdir}/lanes.txt" || return 1
  else
    return 0
  fi

  printf '\n=== [%s] NTM SWARM STATUS (session=%s round=%s state=%s) ===\n' \
    "${ts}" "${session}" "${rdir##*/}" "${sess_state}"
  printf '%-5s %-17s %-10s %-14s %-10s %-5s %-7s %-18s\n' \
    "PANE" "NAME" "EFFORT" "MAIL" "PANE_STATE" "ACK" "DONE" "FILES (.md/.json)"
  printf '%-5s %-17s %-10s %-14s %-10s %-5s %-7s %-18s\n' \
    "----" "----------------" "---------" "-------------" "----------" "---" "------" "-----------------"

  local i slug lane pane cname eff nonce mail pstate ack done_state md_b js_b
  for ((i = 0; i < ${#_COORD_SLUGS[@]}; i++)); do
    slug="${_COORD_SLUGS[i]}"
    lane="${_COORD_LANES[i]}"
    pane="${_COORD_PANES[i]}"
    cname="$(ntm_coord::canonical_name "${lane}" "${pane}")"
    eff="$(ntm_coord::derive_agent_effort "${status_json}" "${pane}" "${_COORD_EFFORTS[i]:-${NTM_COORD_DEFAULT_EFFORT}}")"
    nonce="${_COORD_NONCES[i]:-}"
    mail="$(jq -r --arg p "${pane}" '([.agents[]? | select(.present == true and .pane_id == $p) | .mail_name] | first) // "-"' <<<"${status_json}")"
    pstate="$(jq -r --arg p "${pane}" '
      ([.pane_view[]? | select(.pane_id == $p)
        | if .working.is_working == true then "working"
          elif .working.is_idle == true then "idle"
          else "unknown" end] | first) // "unknown"' <<<"${status_json}")"

    IFS=$'\t' read -r ack done_state _ <<<"$(ntm_coord::lane_event_state "${event_log}" "${lane}" "${nonce}")"
    if [[ -f "${event_log}" && "${pstate}" == "idle" ]] && awk -v l="${lane}" '
      $0 ~ ("DIALOG " l " ") { dlg=1 }
      $0 ~ ("DIALOG-CLEARED " l " ") { dlg=0 }
      END { exit !dlg }' "${event_log}"; then
      pstate="DIALOG!"
    fi

    md_b="0B"
    [[ -f "${rdir}/${slug}.md" ]] && md_b="$(wc -c <"${rdir}/${slug}.md" | tr -d '[:space:]')B"
    js_b="0B"
    [[ -f "${rdir}/${slug}.manifest.json" ]] && js_b="$(wc -c <"${rdir}/${slug}.manifest.json" | tr -d '[:space:]')B"

    printf '%-5s %-17s %-10s %-14s %-10s %-5s %-7s %-18s\n' \
      "${pane}" "${cname}" "${eff}" "${mail}" "${pstate}" "${ack}" "${done_state}" "${md_b}/${js_b}"
  done
  return 0
}

ntm_coord::run_monitor_dialog_sweep() {
  local front_door="$1"
  local session="$2"
  local lanes_csv="$3"
  local allow_non_high="${4:-0}"
  if [[ -n "${lanes_csv}" ]]; then
    ntm_coord::parse_lanes_csv "${lanes_csv}" "${NTM_COORD_DEFAULT_EFFORT}" "${allow_non_high}" || return 0
    ntm_coord::cmd_answer_dialogs --session "${session}" --approve-permissions --front-door "${front_door}" "${_COORD_PANES[@]}" || true
  else
    ntm_coord::cmd_answer_dialogs --session "${session}" --approve-permissions --front-door "${front_door}" || true
  fi
}

ntm_coord::_status_digest() {
  local rendered="$1" normalized
  normalized="$(printf '%s' "${rendered}" | sed -E 's/\[[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z\]/[TS]/g')"
  ntm_coord::_sha256_str "${normalized}"
}

ntm_coord::cmd_status_monitor() (
  local session="${NTM_SWARM_SESSION:-}" swarm_dir="" lanes_csv="" interval="12" auto_answer=0 once=0 front_door="" allow_non_high=0
  local mon_dlg_dir="" plan="" board=0
  trap '[[ -n "${mon_dlg_dir}" && -d "${mon_dlg_dir}" ]] && rm -rf -- "${mon_dlg_dir}"' EXIT
  while (($# > 0)); do
    case "$1" in
      --session)
        (($# >= 2)) || { ntm_coord::err "--session requires a value"; exit 64; }
        session="$2"; shift 2 ;;
      --session=*)
        session="${1#--session=}"; shift ;;
      --swarm-dir)
        (($# >= 2)) || { ntm_coord::err "--swarm-dir requires a value"; exit 64; }
        swarm_dir="$2"; shift 2 ;;
      --lanes)
        (($# >= 2)) || { ntm_coord::err "--lanes requires SLUG:LANE:%N[@EFFORT],..."; exit 64; }
        lanes_csv="$2"; shift 2 ;;
      --allow-non-high-effort)
        allow_non_high=1; shift ;;
      --interval)
        (($# >= 2)) || { ntm_coord::err "--interval requires seconds"; exit 64; }
        interval="$2"; shift 2 ;;
      --auto-answer-dialogs)
        auto_answer=1; shift ;;
      --once)
        once=1; shift ;;
      --board)
        board=1
        shift
        ;;
      --plan)
        if [[ -z "${2:-}" || "$2" == --* ]]; then
          ntm_coord::err "--plan requires a file"
          exit 64
        fi
        plan="$2"
        board=1
        shift 2
        ;;
      --front-door)
        (($# >= 2)) || { ntm_coord::err "--front-door requires a path"; exit 64; }
        front_door="$2"; shift 2 ;;
      *)
        ntm_coord::err "unknown status-monitor flag: $1"
        exit 64 ;;
    esac
  done

  if [[ -z "${session}" || -z "${swarm_dir}" ]]; then
    ntm_coord::err "status-monitor requires --session and --swarm-dir"
    exit 64
  fi
  if [[ ! "${interval}" =~ ^[1-9][0-9]*$ ]]; then
    ntm_coord::err "--interval must be positive whole seconds: ${interval}"
    exit 64
  fi
  if [[ -n "${lanes_csv}" ]]; then
    ntm_coord::parse_lanes_csv "${lanes_csv}" "${NTM_COORD_DEFAULT_EFFORT}" "${allow_non_high}" || exit $?
  fi
  front_door="$(ntm_coord::resolve_front_door "${front_door}")" || exit $?
  if ((once == 1)); then
    local once_rc=0
    ntm_coord::render_status_once "${front_door}" "${session}" "${swarm_dir}" "${lanes_csv}" "${allow_non_high}" "${plan}" "${board}" || once_rc=$?
    if ((once_rc == 2)); then
      exit 0
    fi
    exit "${once_rc}"
  fi
  if ((auto_answer == 1)) && [[ -z "${NTM_COORD_DIALOG_STATE_DIR:-}" ]]; then
    mon_dlg_dir="$(umask 077 && mktemp -d "${TMPDIR:-/tmp}/ntm-coord-mon-dlg.XXXXXX" 2>/dev/null || true)"
    if [[ -n "${mon_dlg_dir}" ]]; then
      export NTM_COORD_DIALOG_STATE_DIR="${mon_dlg_dir}"
    fi
  fi
  rm -f -- "${swarm_dir}/STOP_STATUS_MONITOR"

  local rc sub_ticks sub_step sleep_chunk rendered="" status_digest="" last_status_digest=""
  while [[ ! -f "${swarm_dir}/STOP_STATUS_MONITOR" ]]; do
    rc=0
    rendered="$(ntm_coord::render_status_once "${front_door}" "${session}" "${swarm_dir}" "${lanes_csv}" "${allow_non_high}" "${plan}" "${board}")" || rc=$?
    if ((rc == 66)); then exit 66; fi
    if ((rc == 2)); then
      [[ -n "${rendered}" ]] && printf '%s\n' "${rendered}"
      exit 0
    fi
    if [[ -n "${rendered}" ]]; then
      status_digest="$(ntm_coord::_status_digest "${rendered}")" || status_digest=""
      if [[ -z "${status_digest}" || "${status_digest}" != "${last_status_digest}" ]]; then
        printf '%s\n' "${rendered}"
        last_status_digest="${status_digest}"
      fi
    fi
    if ((rc == 0 && auto_answer == 1)); then
      ntm_coord::run_monitor_dialog_sweep "${front_door}" "${session}" "${lanes_csv}" "${allow_non_high}"
    fi
    if ((interval < 3)); then
      sleep_chunk="${interval}"
    else
      sleep_chunk=3
    fi
    sub_ticks=$((interval / sleep_chunk))
    ((sub_ticks < 1)) && sub_ticks=1
    for ((sub_step = 0; sub_step < sub_ticks; sub_step++)); do
      sleep "${sleep_chunk}" || break
      [[ ! -f "${swarm_dir}/STOP_STATUS_MONITOR" ]] || break
      if ((auto_answer == 1)); then
        ntm_coord::run_monitor_dialog_sweep "${front_door}" "${session}" "${lanes_csv}" "${allow_non_high}"
      fi
    done
  done
  printf '[%s] STOP_STATUS_MONITOR received — exiting cleanly.\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)"
)

ntm_coord::dispatch() {
  local sub="${1:-help}"
  if (($# > 0)); then
    shift
  fi
  if [[ "${1:-}" == "--help" || "${1:-}" == "-h" ]]; then
    ntm_coord::usage
    return 0
  fi
  if [[ "${1:-}" == "--version" ]]; then
    printf 'ntm-coordinator %s\n' "${NTM_COORD_VERSION}"
    return 0
  fi
  case "${sub}" in
    tree-capture) ntm_coord::cmd_tree_capture "$@" ;;
    tree-verify) ntm_coord::cmd_tree_verify "$@" ;;
    hashline-anchor) ntm_coord::cmd_hashline_anchor "$@" ;;
    answer-dialogs) ntm_coord::cmd_answer_dialogs "$@" ;;
    dispatch-round) ntm_coord::cmd_dispatch_round "$@" ;;
    watch-round) ntm_coord::cmd_watch_round "$@" ;;
    status-monitor) ntm_coord::cmd_status_monitor "$@" ;;
    --version | version) printf 'ntm-coordinator %s\n' "${NTM_COORD_VERSION}" ;;
    --help | -h | help) ntm_coord::usage ;;
    *)
      ntm_coord::err "unknown coordinator subcommand: ${sub}"
      ntm_coord::usage >&2
      return 64
      ;;
  esac
}
