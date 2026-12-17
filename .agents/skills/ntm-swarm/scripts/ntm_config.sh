#!/usr/bin/env bash
# artagon-ntm/ntm_config_sh/v2: scoped NTM diagnostics and Kimi/Copilot template install or restore.
#
# Drop-in replacement for the retired ntm_config.py (same operations, arguments,
# JSON output, exit codes, and files), plus opt-in Copilot template management:
#   ntm_config.sh doctor          --config CONFIG
#   ntm_config.sh install-kimi    --config CONFIG [--apply] [--replace]
#   ntm_config.sh restore-kimi    --config CONFIG --backup BACKUP [--apply]
#   ntm_config.sh doctor-copilot  --config CONFIG
#   ntm_config.sh install-copilot --config CONFIG [--apply] [--replace]
#   ntm_config.sh restore-copilot --config CONFIG --backup BACKUP [--apply]
#
# Runs on Bash 3.2 with jq and POSIX coreutils. TOML validity is checked by NTM
# itself: `ntm --config COPY spawn --help` runs on a private 0700 copy and its
# output is discarded; without ntm on PATH the state is `unverified`. The
# diagnostics are fixed codes. Config bytes, NTM output, and OS error text are
# never printed. Exit 0 means success or no change, 2 invalid arguments, a
# conflict, or an unsafe path, and 1 a dependency or I/O failure.
#
# Every path component is checked for symlinks before use. Writes use
# exclusive creation and a link or rename inside the agents directory. Unlike
# the Python helper there is no directory descriptor, flock, or fsync: a writer
# that races between the check and the write is not excluded, and durability
# depends on the file system. Cooperating helpers take a mkdir lock
# (`agents/.<profile>.lock` holding the owner pid); a lock whose owner is gone is
# broken once.

readonly NTM_CONFIG_AGENTS='agents'
readonly NTM_CONFIG_KIMI_TARGET='kimi.toml'
readonly NTM_CONFIG_KIMI_LOCK_NAME='.kimi.lock'
readonly NTM_CONFIG_KIMI_TEMPLATE_RELATIVE='assets/ntm-agents/kimi.toml'
readonly NTM_CONFIG_KIMI_BACKUP_PREFIX='kimi.toml.backup-'
readonly NTM_CONFIG_KIMI_BACKUP_RE='^kimi\.toml\.backup-[0-9a-f]{32}$'
readonly NTM_CONFIG_KIMI_TMP_PREFIX='.kimi-'
readonly NTM_CONFIG_KIMI_FLAG_RE='(^|[[:space:]])--kimi([[:space:]=]|$)'
readonly NTM_CONFIG_COPILOT_TARGET='copilot.toml'
readonly NTM_CONFIG_COPILOT_LOCK_NAME='.copilot.lock'
readonly NTM_CONFIG_COPILOT_TEMPLATE_RELATIVE='assets/ntm-agents/copilot.toml'
readonly NTM_CONFIG_COPILOT_BACKUP_PREFIX='copilot.toml.backup-'
readonly NTM_CONFIG_COPILOT_BACKUP_RE='^copilot\.toml\.backup-[0-9a-f]{32}$'
readonly NTM_CONFIG_COPILOT_TMP_PREFIX='.copilot-'
readonly NTM_CONFIG_COPILOT_FLAG_RE='(^|[[:space:]])--(copilot|cop)([[:space:]=]|$)'
readonly NTM_CONFIG_HEX32_RE='^[0-9a-f]{32}$'
readonly NTM_CONFIG_SHA256_RE='^[0-9a-f]{64}$'
readonly NTM_CONFIG_DIGITS_RE='^[0-9]+$'
readonly NTM_CONFIG_LOAD_FAILED_RE='[Cc]onfig [Ll]oad [Ff]ailed'
readonly NTM_CONFIG_MODE_MASK=4095   # 0o7777
readonly NTM_CONFIG_PRIVATE_MODE=384 # 0o600
# Provenance sidecar validation (the checksum itself is verified separately).
# shellcheck disable=SC2016  # $name, $sha, and $mode are jq variables.
readonly NTM_CONFIG_PROVENANCE_FILTER='
  def int: type == "number" and (tojson | test("^-?[0-9]+$"));
  type == "object"
  and (keys == ["backup", "backup_mode", "backup_sha256", "checksum", "installed_mode", "installed_sha256", "version"])
  and (.version | int) and .version == 1
  and .backup == $name
  and (.backup_sha256 | type == "string") and .backup_sha256 == $sha
  and (.backup_mode | int) and .backup_mode == $mode
  and (.installed_mode | int) and .installed_mode >= 0 and .installed_mode <= 4095
  and (.installed_sha256 | type == "string") and (.installed_sha256 | test("^[0-9a-f]{64}$"))
  and (.checksum | type == "string")'
# Python json.dumps(sort_keys=True) spacing, so callers that compare bytes see no change.
readonly NTM_CONFIG_PY_FORMAT='
  def py:
    if type == "object" then "{" + ([to_entries | sort_by(.key)[] | "\(.key | tojson): \(.value | py)"] | join(", ")) + "}"
    elif type == "array" then "[" + ([.[] | py] | join(", ")) + "]"
    else tojson end;
  py'

NTM_CONFIG_PROFILE='kimi'
NTM_CONFIG_TARGET="${NTM_CONFIG_KIMI_TARGET}"
NTM_CONFIG_LOCK_NAME="${NTM_CONFIG_KIMI_LOCK_NAME}"
NTM_CONFIG_TEMPLATE_RELATIVE="${NTM_CONFIG_KIMI_TEMPLATE_RELATIVE}"
NTM_CONFIG_BACKUP_PREFIX="${NTM_CONFIG_KIMI_BACKUP_PREFIX}"
NTM_CONFIG_BACKUP_RE="${NTM_CONFIG_KIMI_BACKUP_RE}"
NTM_CONFIG_TMP_PREFIX="${NTM_CONFIG_KIMI_TMP_PREFIX}"
NTM_CONFIG_AGENT_FLAG_RE="${NTM_CONFIG_KIMI_FLAG_RE}"
NTM_CONFIG_EXISTING_CONFLICT='existing_kimi_conflict'
NTM_CONFIG_INVALID_REG='invalid_kimi_registration'
NTM_CONFIG_REG_KEY='kimi_registration'
NTM_CONFIG_ERROR=''
NTM_CONFIG_RESULT=''
NTM_CONFIG_BACKUP_PATH=''
NTM_CONFIG_STAT_FLAVOR=''
NTM_CONFIG_SHA_CMD=''
NTM_CONFIG_PROBE_ROOT=''
NTM_CONFIG_PROBE_COUNT=0
NTM_CONFIG_BASELINE_STATE=''
NTM_CONFIG_BASELINE_AGENT=0
NTM_CONFIG_BASELINE_AGENT_LINE=''
NTM_CONFIG_LOCK_DIR=''
NTM_CONFIG_CREATED_DIR=''
NTM_CONFIG_CREATED_INODE=''

# ntm_config::select_profile PROFILE — configure active target constants for kimi or copilot.
ntm_config::select_profile() {
  NTM_CONFIG_BASELINE_STATE=''
  NTM_CONFIG_BASELINE_AGENT=0
  NTM_CONFIG_BASELINE_AGENT_LINE=''
  case "$1" in
    copilot)
      NTM_CONFIG_PROFILE='copilot'
      NTM_CONFIG_TARGET="${NTM_CONFIG_COPILOT_TARGET}"
      NTM_CONFIG_LOCK_NAME="${NTM_CONFIG_COPILOT_LOCK_NAME}"
      NTM_CONFIG_TEMPLATE_RELATIVE="${NTM_CONFIG_COPILOT_TEMPLATE_RELATIVE}"
      NTM_CONFIG_BACKUP_PREFIX="${NTM_CONFIG_COPILOT_BACKUP_PREFIX}"
      NTM_CONFIG_BACKUP_RE="${NTM_CONFIG_COPILOT_BACKUP_RE}"
      NTM_CONFIG_TMP_PREFIX="${NTM_CONFIG_COPILOT_TMP_PREFIX}"
      NTM_CONFIG_AGENT_FLAG_RE="${NTM_CONFIG_COPILOT_FLAG_RE}"
      NTM_CONFIG_EXISTING_CONFLICT='existing_copilot_conflict'
      NTM_CONFIG_INVALID_REG='invalid_copilot_registration'
      NTM_CONFIG_REG_KEY='copilot_registration'
      ;;
    *)
      NTM_CONFIG_PROFILE='kimi'
      NTM_CONFIG_TARGET="${NTM_CONFIG_KIMI_TARGET}"
      NTM_CONFIG_LOCK_NAME="${NTM_CONFIG_KIMI_LOCK_NAME}"
      NTM_CONFIG_TEMPLATE_RELATIVE="${NTM_CONFIG_KIMI_TEMPLATE_RELATIVE}"
      NTM_CONFIG_BACKUP_PREFIX="${NTM_CONFIG_KIMI_BACKUP_PREFIX}"
      NTM_CONFIG_BACKUP_RE="${NTM_CONFIG_KIMI_BACKUP_RE}"
      NTM_CONFIG_TMP_PREFIX="${NTM_CONFIG_KIMI_TMP_PREFIX}"
      NTM_CONFIG_AGENT_FLAG_RE="${NTM_CONFIG_KIMI_FLAG_RE}"
      NTM_CONFIG_EXISTING_CONFLICT='existing_kimi_conflict'
      NTM_CONFIG_INVALID_REG='invalid_kimi_registration'
      NTM_CONFIG_REG_KEY='kimi_registration'
      ;;
  esac
}

# ntm_config::fail CODE — record the fixed diagnostic code and return failure.
ntm_config::fail() {
  NTM_CONFIG_ERROR="$1"
  return 1
}

# ntm_config::init — detect the stat flavor and the SHA-256 tool once.
ntm_config::init() {
  if stat -c '%h' / >/dev/null 2>&1; then
    NTM_CONFIG_STAT_FLAVOR=gnu
  else
    NTM_CONFIG_STAT_FLAVOR=bsd
  fi
  if command -v shasum >/dev/null 2>&1; then
    NTM_CONFIG_SHA_CMD=shasum
  elif command -v sha256sum >/dev/null 2>&1; then
    NTM_CONFIG_SHA_CMD=sha256sum
  else
    ntm_config::fail io_failure
    return 1
  fi
}

# ntm_config::parent PATH — NTM_CONFIG_PARENT is the directory part of an absolute path.
ntm_config::parent() {
  NTM_CONFIG_PARENT="${1%/*}"
  [[ -n "${NTM_CONFIG_PARENT}" ]] || NTM_CONFIG_PARENT=/
}

# ntm_config::absolute VALUE — NTM_CONFIG_ABS is the normalized absolute path.
# Empty values and `..` components are unsafe, as in the Python helper.
ntm_config::absolute() {
  local value="$1" rest='' part='' out='' cwd=''
  if [[ -z "${value}" ]]; then
    ntm_config::fail unsafe_path
    return 1
  fi
  if [[ "${value}" != /* ]]; then
    cwd="$(pwd -P)" || { ntm_config::fail io_failure; return 1; }
    value="${cwd}/${value}"
  fi
  rest="${value#/}"
  while [[ -n "${rest}" ]]; do
    part="${rest%%/*}"
    if [[ "${rest}" == */* ]]; then
      rest="${rest#*/}"
    else
      rest=''
    fi
    case "${part}" in
      '' | .) continue ;;
      ..)
        ntm_config::fail unsafe_path
        return 1
        ;;
    esac
    out="${out}/${part}"
  done
  [[ -n "${out}" ]] || out=/
  NTM_CONFIG_ABS="${out}"
}

# ntm_config::lstat PATH — NTM_CONFIG_ST_MODE (decimal permission bits), NTM_CONFIG_ST_NLINK,
# NTM_CONFIG_ST_INODE from lstat. Returns 1 when the path cannot be read.
ntm_config::lstat() {
  local out='' raw='' nlink='' inode=''
  if [[ "${NTM_CONFIG_STAT_FLAVOR}" == bsd ]]; then
    out="$(stat -f '%p %l %i' -- "$1" 2>/dev/null)" || return 1
  else
    out="$(stat -c '%f %h %i' -- "$1" 2>/dev/null)" || return 1
  fi
  read -r raw nlink inode <<<"${out}"
  [[ -n "${raw}" && -n "${nlink}" && -n "${inode}" ]] || return 1
  if [[ "${NTM_CONFIG_STAT_FLAVOR}" == bsd ]]; then
    NTM_CONFIG_ST_MODE=$((8#${raw} & NTM_CONFIG_MODE_MASK))
  else
    NTM_CONFIG_ST_MODE=$((16#${raw} & NTM_CONFIG_MODE_MASK))
  fi
  NTM_CONFIG_ST_NLINK="${nlink}"
  NTM_CONFIG_ST_INODE="${inode}"
}

# ntm_config::chain DIR — every component must be a real, searchable directory.
# Returns 0 when it is, 1 with unsafe_path or io_failure, and 2 when a component is missing.
ntm_config::chain() {
  local rest="${1#/}" part='' current=''
  while [[ -n "${rest}" ]]; do
    part="${rest%%/*}"
    if [[ "${rest}" == */* ]]; then
      rest="${rest#*/}"
    else
      rest=''
    fi
    [[ -n "${part}" ]] || continue
    current="${current}/${part}"
    if [[ -L "${current}" ]]; then
      ntm_config::fail unsafe_path
      return 1
    fi
    if [[ ! -e "${current}" ]]; then
      return 2
    fi
    if [[ ! -d "${current}" ]]; then
      ntm_config::fail unsafe_path
      return 1
    fi
    if [[ ! -r "${current}" || ! -x "${current}" ]]; then
      ntm_config::fail io_failure
      return 1
    fi
  done
  return 0
}

# ntm_config::digest FILE — NTM_CONFIG_DIGEST is the hex SHA-256 of the file bytes.
ntm_config::digest() {
  local out=''
  if [[ "${NTM_CONFIG_SHA_CMD}" == shasum ]]; then
    out="$(shasum -a 256 <"$1" 2>/dev/null)" || { ntm_config::fail io_failure; return 1; }
  else
    out="$(sha256sum <"$1" 2>/dev/null)" || { ntm_config::fail io_failure; return 1; }
  fi
  out="${out%% *}"
  if [[ ! "${out}" =~ ${NTM_CONFIG_SHA256_RE} ]]; then
    ntm_config::fail io_failure
    return 1
  fi
  NTM_CONFIG_DIGEST="${out}"
}

# ntm_config::digest_text TEXT — NTM_CONFIG_DIGEST is the hex SHA-256 of the text (no newline).
ntm_config::digest_text() {
  local out=''
  if [[ "${NTM_CONFIG_SHA_CMD}" == shasum ]]; then
    out="$(printf '%s' "$1" | shasum -a 256 2>/dev/null)" || { ntm_config::fail io_failure; return 1; }
  else
    out="$(printf '%s' "$1" | sha256sum 2>/dev/null)" || { ntm_config::fail io_failure; return 1; }
  fi
  out="${out%% *}"
  if [[ ! "${out}" =~ ${NTM_CONFIG_SHA256_RE} ]]; then
    ntm_config::fail io_failure
    return 1
  fi
  NTM_CONFIG_DIGEST="${out}"
}

# ntm_config::snapshot DIR NAME ALLOW_HARDLINKS — NTM_CONFIG_SNAP_PRESENT, NTM_CONFIG_SNAP_SHA,
# NTM_CONFIG_SNAP_MODE describe a regular, single-link, non-symlink file; absent is not a failure.
ntm_config::snapshot() {
  local path="$1/$2" allow="${3:-0}"
  NTM_CONFIG_SNAP_PRESENT=0
  NTM_CONFIG_SNAP_SHA=''
  NTM_CONFIG_SNAP_MODE=''
  if [[ -L "${path}" ]]; then
    ntm_config::fail unsafe_path
    return 1
  fi
  if [[ ! -e "${path}" ]]; then
    return 0
  fi
  if [[ ! -f "${path}" ]]; then
    ntm_config::fail unsafe_path
    return 1
  fi
  ntm_config::lstat "${path}" || { ntm_config::fail io_failure; return 1; }
  if [[ "${allow}" != 1 && "${NTM_CONFIG_ST_NLINK}" != 1 ]]; then
    ntm_config::fail unsafe_path
    return 1
  fi
  if [[ ! -r "${path}" ]]; then
    ntm_config::fail io_failure
    return 1
  fi
  ntm_config::digest "${path}" || return 1
  NTM_CONFIG_SNAP_PRESENT=1
  NTM_CONFIG_SNAP_SHA="${NTM_CONFIG_DIGEST}"
  NTM_CONFIG_SNAP_MODE="${NTM_CONFIG_ST_MODE}"
}

# ntm_config::nonce — NTM_CONFIG_NONCE is 32 random hex characters.
ntm_config::nonce() {
  local hex=''
  hex="$(od -An -N16 -tx1 /dev/urandom 2>/dev/null | tr -d ' \n')" || hex=''
  if [[ ! "${hex}" =~ ${NTM_CONFIG_HEX32_RE} ]]; then
    ntm_config::fail io_failure
    return 1
  fi
  NTM_CONFIG_NONCE="${hex}"
}

# ntm_config::exclusive DST SRC MODE — create DST exclusively (0600), copy the bytes of SRC,
# then set MODE. An existing DST is never touched; a partial DST is removed.
ntm_config::exclusive() {
  local dst="$1" src="$2" mode="$3" octal='' existed=0
  [[ -e "${dst}" || -L "${dst}" ]] && existed=1
  octal="$(printf '%o' "${mode}")"
  if ! (umask 077 && set -o noclobber && cat -- "${src}" >"${dst}") 2>/dev/null; then
    if ((existed == 0)) && [[ -f "${dst}" && ! -L "${dst}" ]]; then
      rm -f -- "${dst}" 2>/dev/null
    fi
    ntm_config::fail io_failure
    return 1
  fi
  if ! chmod "${octal}" "${dst}" 2>/dev/null; then
    rm -f -- "${dst}" 2>/dev/null
    ntm_config::fail io_failure
    return 1
  fi
}

# ntm_config::ntm_available — ntm is on PATH.
ntm_config::ntm_available() {
  command -v ntm >/dev/null 2>&1
}

# ntm_config::probe_setup — create the private probe root once (removed at exit).
ntm_config::probe_setup() {
  local root=''
  [[ -z "${NTM_CONFIG_PROBE_ROOT}" ]] || return 0
  root="$(mktemp -d "${TMPDIR:-/tmp}/ntm-config.XXXXXX" 2>/dev/null)" || { ntm_config::fail io_failure; return 1; }
  if ! chmod 700 "${root}" 2>/dev/null; then
    rm -rf -- "${root}" 2>/dev/null
    ntm_config::fail io_failure
    return 1
  fi
  NTM_CONFIG_PROBE_ROOT="${root}"
}

# ntm_config::probe CONFIG_SRC AGENT_SRC — run `ntm --config COPY spawn --help` against private
# copies (an empty CONFIG_SRC means an empty config; an empty AGENT_SRC means no agents directory).
# Sets NTM_CONFIG_PROBE_REJECTED, NTM_CONFIG_PROBE_AGENT, and NTM_CONFIG_PROBE_AGENT_LINE.
ntm_config::probe() {
  local config_src="$1" agent_src="$2" dir='' rc=0 text='' line=''
  ntm_config::probe_setup || return 1
  NTM_CONFIG_PROBE_COUNT=$((NTM_CONFIG_PROBE_COUNT + 1))
  dir="${NTM_CONFIG_PROBE_ROOT}/probe-${NTM_CONFIG_PROBE_COUNT}"
  mkdir -m 700 -- "${dir}" 2>/dev/null || { ntm_config::fail io_failure; return 1; }
  if [[ -n "${config_src}" ]]; then
    cp -- "${config_src}" "${dir}/config.toml" 2>/dev/null || { ntm_config::fail io_failure; return 1; }
  else
    : >"${dir}/config.toml" || { ntm_config::fail io_failure; return 1; }
  fi
  chmod 600 "${dir}/config.toml" 2>/dev/null || { ntm_config::fail io_failure; return 1; }
  if [[ -n "${agent_src}" ]]; then
    mkdir -m 700 -- "${dir}/${NTM_CONFIG_AGENTS}" 2>/dev/null || { ntm_config::fail io_failure; return 1; }
    cp -- "${agent_src}" "${dir}/${NTM_CONFIG_AGENTS}/${NTM_CONFIG_TARGET}" 2>/dev/null \
      || { ntm_config::fail io_failure; return 1; }
    chmod 600 "${dir}/${NTM_CONFIG_AGENTS}/${NTM_CONFIG_TARGET}" 2>/dev/null \
      || { ntm_config::fail io_failure; return 1; }
  fi
  NO_COLOR=1 ntm --config "${dir}/config.toml" spawn --help </dev/null >"${dir}/stdout" 2>"${dir}/stderr" || rc=$?
  NTM_CONFIG_PROBE_REJECTED=0
  NTM_CONFIG_PROBE_AGENT=0
  NTM_CONFIG_PROBE_AGENT_LINE=''
  if ((rc != 0)); then
    NTM_CONFIG_PROBE_REJECTED=1
  fi
  if [[ -r "${dir}/stderr" ]]; then
    text="$(<"${dir}/stderr")"
    if [[ "${text}" =~ ${NTM_CONFIG_LOAD_FAILED_RE} ]]; then
      NTM_CONFIG_PROBE_REJECTED=1
    fi
  fi
  if [[ -r "${dir}/stdout" ]]; then
    while IFS= read -r line || [[ -n "${line}" ]]; do
      if [[ "${line}" =~ ${NTM_CONFIG_AGENT_FLAG_RE} ]]; then
        NTM_CONFIG_PROBE_AGENT=1
        NTM_CONFIG_PROBE_AGENT_LINE="${line}"
        break
      fi
    done <"${dir}/stdout"
  fi
  rm -rf -- "${dir}" 2>/dev/null
  return 0
}

# ntm_config::baseline — probe NTM once with an empty config. A rejected baseline means NTM
# itself cannot run here, which is an I/O failure rather than a configuration verdict.
ntm_config::baseline() {
  case "${NTM_CONFIG_BASELINE_STATE}" in
    ok) return 0 ;;
    failed)
      ntm_config::fail io_failure
      return 1
      ;;
  esac
  if ! ntm_config::probe '' ''; then
    NTM_CONFIG_BASELINE_STATE=failed
    return 1
  fi
  if ((NTM_CONFIG_PROBE_REJECTED == 1)); then
    NTM_CONFIG_BASELINE_STATE=failed
    ntm_config::fail io_failure
    return 1
  fi
  NTM_CONFIG_BASELINE_STATE=ok
  NTM_CONFIG_BASELINE_AGENT="${NTM_CONFIG_PROBE_AGENT}"
  NTM_CONFIG_BASELINE_AGENT_LINE="${NTM_CONFIG_PROBE_AGENT_LINE}"
}

# ntm_config::validate_config FILE — NTM_CONFIG_VALIDITY is valid, invalid_toml, or unverified.
ntm_config::validate_config() {
  NTM_CONFIG_VALIDITY=unverified
  ntm_config::ntm_available || return 0
  ntm_config::baseline || return 1
  ntm_config::probe "$1" '' || return 1
  if ((NTM_CONFIG_PROBE_REJECTED == 1)); then
    NTM_CONFIG_VALIDITY=invalid_toml
  else
    NTM_CONFIG_VALIDITY=valid
  fi
}

# ntm_config::validate_template FILE — NTM_CONFIG_VALIDITY is valid, invalid_toml, or unverified.
# The packaged template only has to load; registration is the doctor's concern.
ntm_config::validate_template() {
  NTM_CONFIG_VALIDITY=unverified
  ntm_config::ntm_available || return 0
  ntm_config::baseline || return 1
  ntm_config::probe '' "$1" || return 1
  if ((NTM_CONFIG_PROBE_REJECTED == 1)); then
    NTM_CONFIG_VALIDITY=invalid_toml
  else
    NTM_CONFIG_VALIDITY=valid
  fi
}

# ntm_config::validate_agent FILE — NTM_CONFIG_VALIDITY is parsed, invalid_toml,
# invalid_<profile>_registration, or unverified. The agent counts as registered when NTM lists a
# profile spawn flag it did not list without the file (or lists a changed one).
ntm_config::validate_agent() {
  NTM_CONFIG_VALIDITY=unverified
  ntm_config::ntm_available || return 0
  ntm_config::baseline || return 1
  ntm_config::probe '' "$1" || return 1
  if ((NTM_CONFIG_PROBE_REJECTED == 1)); then
    NTM_CONFIG_VALIDITY=invalid_toml
    return 0
  fi
  if ((NTM_CONFIG_PROBE_AGENT == 0)); then
    NTM_CONFIG_VALIDITY="${NTM_CONFIG_INVALID_REG}"
    return 0
  fi
  if ((NTM_CONFIG_BASELINE_AGENT == 1)) && [[ "${NTM_CONFIG_PROBE_AGENT_LINE}" == "${NTM_CONFIG_BASELINE_AGENT_LINE}" ]]; then
    NTM_CONFIG_VALIDITY=unverified
    return 0
  fi
  NTM_CONFIG_VALIDITY=parsed
}

# ntm_config::script_dir — NTM_CONFIG_SCRIPT_DIR is the physical directory of this script.
ntm_config::script_dir() {
  local source="${BASH_SOURCE[0]}" dir='' target='' guard=0
  while [[ -L "${source}" ]] && ((guard < 40)); do
    guard=$((guard + 1))
    case "${source}" in
      */*) dir="${source%/*}" ;;
      *) dir=. ;;
    esac
    dir="$(cd -P -- "${dir}" 2>/dev/null && pwd -P)" || { ntm_config::fail io_failure; return 1; }
    target="$(readlink -- "${source}")" || { ntm_config::fail io_failure; return 1; }
    if [[ "${target}" == /* ]]; then
      source="${target}"
    else
      source="${dir}/${target}"
    fi
  done
  case "${source}" in
    */*) dir="${source%/*}" ;;
    *) dir=. ;;
  esac
  dir="$(cd -P -- "${dir}" 2>/dev/null && pwd -P)" || { ntm_config::fail io_failure; return 1; }
  NTM_CONFIG_SCRIPT_DIR="${dir}"
}

# ntm_config::template — NTM_CONFIG_TEMPLATE_FILE and NTM_CONFIG_TEMPLATE_SHA describe the packaged
# asset. A read-only packaged asset may be hard-linked by an installer; symlinks stay refused.
ntm_config::template() {
  local asset='' dir='' rc=0
  ntm_config::script_dir || return 1
  ntm_config::parent "${NTM_CONFIG_SCRIPT_DIR}"
  asset="${NTM_CONFIG_PARENT}/${NTM_CONFIG_TEMPLATE_RELATIVE}"
  ntm_config::parent "${asset}"
  dir="${NTM_CONFIG_PARENT}"
  ntm_config::chain "${dir}" || rc=$?
  if ((rc == 2)); then
    ntm_config::fail io_failure
    return 1
  fi
  ((rc == 0)) || return 1
  ntm_config::snapshot "${dir}" "${asset##*/}" 1 || return 1
  if ((NTM_CONFIG_SNAP_PRESENT == 0)); then
    ntm_config::fail io_failure
    return 1
  fi
  NTM_CONFIG_TEMPLATE_FILE="${asset}"
  NTM_CONFIG_TEMPLATE_SHA="${NTM_CONFIG_SNAP_SHA}"
  ntm_config::validate_template "${asset}" || return 1
  if [[ "${NTM_CONFIG_VALIDITY}" == invalid_toml ]]; then
    ntm_config::fail invalid_toml
    return 1
  fi
}

# ntm_config::provenance DIR NAME SAVED_SHA SAVED_MODE — NTM_CONFIG_PROV_PRESENT, NTM_CONFIG_PROV_SHA,
# NTM_CONFIG_PROV_MODE come from the backup's `.json` sidecar when it exists and validates.
ntm_config::provenance() {
  local dir="$1" name="$2" saved_sha="$3" saved_mode="$4" meta='' canonical='' checksum=''
  meta="${dir}/${name}.json"
  NTM_CONFIG_PROV_PRESENT=0
  NTM_CONFIG_PROV_SHA=''
  NTM_CONFIG_PROV_MODE=''
  ntm_config::snapshot "${dir}" "${name}.json" 0 || return 1
  ((NTM_CONFIG_SNAP_PRESENT == 1)) || return 0
  if ((NTM_CONFIG_SNAP_MODE != NTM_CONFIG_PRIVATE_MODE)); then
    ntm_config::fail invalid_provenance
    return 1
  fi
  if ! jq -e --arg name "${name}" --arg sha "${saved_sha}" --argjson mode "${saved_mode}" \
    "${NTM_CONFIG_PROVENANCE_FILTER}" "${meta}" >/dev/null 2>&1; then
    ntm_config::fail invalid_provenance
    return 1
  fi
  checksum="$(jq -r '.checksum' "${meta}" 2>/dev/null)" || { ntm_config::fail invalid_provenance; return 1; }
  canonical="$(jq -S -c -j 'del(.checksum)' "${meta}" 2>/dev/null)" || { ntm_config::fail invalid_provenance; return 1; }
  ntm_config::digest_text "${canonical}" || return 1
  if [[ "${checksum}" != "${NTM_CONFIG_DIGEST}" ]]; then
    ntm_config::fail invalid_provenance
    return 1
  fi
  NTM_CONFIG_PROV_SHA="$(jq -r '.installed_sha256' "${meta}" 2>/dev/null)" || { ntm_config::fail invalid_provenance; return 1; }
  NTM_CONFIG_PROV_MODE="$(jq -r '.installed_mode' "${meta}" 2>/dev/null)" || { ntm_config::fail invalid_provenance; return 1; }
  NTM_CONFIG_PROV_PRESENT=1
}

# ntm_config::lock DIR — take the mkdir lock inside the agents directory. A lock whose recorded
# owner is gone is broken once; a lock without an owner yet is treated as held.
ntm_config::lock() {
  local dir="$1/${NTM_CONFIG_LOCK_NAME}" owner='' attempt=0
  while ((attempt < 2)); do
    attempt=$((attempt + 1))
    if mkdir -m 700 -- "${dir}" 2>/dev/null; then
      if ! printf '%s\n' "$$" >"${dir}/pid" 2>/dev/null; then
        rmdir -- "${dir}" 2>/dev/null
        ntm_config::fail io_failure
        return 1
      fi
      NTM_CONFIG_LOCK_DIR="${dir}"
      return 0
    fi
    if [[ -L "${dir}" || ! -d "${dir}" ]]; then
      ntm_config::fail concurrent_change
      return 1
    fi
    owner=''
    if [[ -f "${dir}/pid" && -r "${dir}/pid" ]]; then
      owner="$(<"${dir}/pid")"
    fi
    if [[ -z "${owner}" ]]; then
      ntm_config::fail concurrent_change
      return 1
    fi
    if [[ "${owner}" =~ ${NTM_CONFIG_DIGITS_RE} ]] && kill -0 "${owner}" 2>/dev/null; then
      ntm_config::fail concurrent_change
      return 1
    fi
    rm -f -- "${dir}/pid" "${dir}/meta.json" 2>/dev/null
    if ! rmdir -- "${dir}" 2>/dev/null; then
      ntm_config::fail concurrent_change
      return 1
    fi
  done
  ntm_config::fail concurrent_change
  return 1
}

# ntm_config::unlock — release the lock taken by ntm_config::lock, if any.
ntm_config::unlock() {
  [[ -n "${NTM_CONFIG_LOCK_DIR}" ]] || return 0
  rm -f -- "${NTM_CONFIG_LOCK_DIR}/pid" "${NTM_CONFIG_LOCK_DIR}/meta.json" 2>/dev/null
  rmdir -- "${NTM_CONFIG_LOCK_DIR}" 2>/dev/null
  NTM_CONFIG_LOCK_DIR=''
  return 0
}

# ntm_config::cleanup_created — remove an agents directory this run created, only while it is
# still the same empty directory.
ntm_config::cleanup_created() {
  [[ -n "${NTM_CONFIG_CREATED_DIR}" ]] || return 0
  if [[ ! -L "${NTM_CONFIG_CREATED_DIR}" ]] && ntm_config::lstat "${NTM_CONFIG_CREATED_DIR}" \
    && [[ "${NTM_CONFIG_ST_INODE}" == "${NTM_CONFIG_CREATED_INODE}" ]]; then
    rmdir -- "${NTM_CONFIG_CREATED_DIR}" 2>/dev/null
  fi
  NTM_CONFIG_CREATED_DIR=''
  return 0
}

# ntm_config::cleanup_exit — EXIT trap: release the lock and remove the probe root.
ntm_config::cleanup_exit() {
  ntm_config::unlock
  if [[ -n "${NTM_CONFIG_PROBE_ROOT}" ]]; then
    rm -rf -- "${NTM_CONFIG_PROBE_ROOT}" 2>/dev/null
    NTM_CONFIG_PROBE_ROOT=''
  fi
  return 0
}

# ntm_config::rollback DIR SRC MODE — put the previous bytes and mode back after a failed rename.
ntm_config::rollback() {
  local dir="$1" src="$2" mode="$3" tmp_path=''
  ntm_config::nonce || return 1
  tmp_path="${dir}/${NTM_CONFIG_TMP_PREFIX}${NTM_CONFIG_NONCE}.tmp"
  ntm_config::exclusive "${tmp_path}" "${src}" "${mode}" || return 1
  if ! mv -f -- "${tmp_path}" "${dir}/${NTM_CONFIG_TARGET}" 2>/dev/null; then
    rm -f -- "${tmp_path}" 2>/dev/null
    return 1
  fi
}

# ntm_config::publish DIR EXPECTED_PRESENT EXPECTED_SHA EXPECTED_MODE EXPECTED_SRC DESIRED_SRC MODE
# Write DESIRED_SRC as the target through a private temporary file. An absent target is published
# with a hard link so a newly appearing file is never clobbered; a present one is replaced by
# rename only when it still matches the snapshot. A failure after publication is rolled back from
# EXPECTED_SRC (the backup written just before).
ntm_config::publish() {
  local dir="$1" exp_present="$2" exp_sha="$3" exp_mode="$4" exp_src="$5" desired="$6" mode="$7"
  local target='' tmp_path='' tmp_inode=''
  target="${dir}/${NTM_CONFIG_TARGET}"
  ntm_config::nonce || return 1
  tmp_path="${dir}/${NTM_CONFIG_TMP_PREFIX}${NTM_CONFIG_NONCE}.tmp"
  ntm_config::exclusive "${tmp_path}" "${desired}" "${mode}" || return 1
  if ! ntm_config::snapshot "${dir}" "${NTM_CONFIG_TARGET}" 0; then
    rm -f -- "${tmp_path}" 2>/dev/null
    return 1
  fi
  if [[ "${NTM_CONFIG_SNAP_PRESENT}" != "${exp_present}" ]] \
    || { ((exp_present == 1)) && [[ "${NTM_CONFIG_SNAP_SHA}" != "${exp_sha}" || "${NTM_CONFIG_SNAP_MODE}" != "${exp_mode}" ]]; }; then
    rm -f -- "${tmp_path}" 2>/dev/null
    ntm_config::fail concurrent_change
    return 1
  fi
  if [[ -L "${dir}" || ! -d "${dir}" ]]; then
    rm -f -- "${tmp_path}" 2>/dev/null
    ntm_config::fail unsafe_path
    return 1
  fi
  if ((exp_present == 0)); then
    if ! ln -- "${tmp_path}" "${target}" 2>/dev/null; then
      rm -f -- "${tmp_path}" 2>/dev/null
      ntm_config::fail io_failure
      return 1
    fi
    if ! rm -- "${tmp_path}" 2>/dev/null; then
      rm -f -- "${target}" 2>/dev/null
      rm -f -- "${tmp_path}" 2>/dev/null
      ntm_config::fail io_failure
      return 1
    fi
    return 0
  fi
  if ! ntm_config::lstat "${tmp_path}"; then
    rm -f -- "${tmp_path}" 2>/dev/null
    ntm_config::fail io_failure
    return 1
  fi
  tmp_inode="${NTM_CONFIG_ST_INODE}"
  if mv -f -- "${tmp_path}" "${target}" 2>/dev/null; then
    return 0
  fi
  if [[ -e "${tmp_path}" ]]; then
    rm -f -- "${tmp_path}" 2>/dev/null
    ntm_config::fail io_failure
    return 1
  fi
  if ntm_config::lstat "${target}" && [[ "${NTM_CONFIG_ST_INODE}" == "${tmp_inode}" ]]; then
    ntm_config::rollback "${dir}" "${exp_src}" "${exp_mode}" || true
  fi
  ntm_config::fail io_failure
  return 1
}

# ntm_config::write_provenance DIR BACKUP BACKUP_SHA BACKUP_MODE INSTALLED_SHA INSTALLED_MODE
# Write the 0600 `.json` sidecar beside the backup (sorted compact JSON with a record checksum).
ntm_config::write_provenance() {
  local dir="$1" backup="$2" backup_sha="$3" backup_mode="$4" installed_sha="$5" installed_mode="$6"
  local record='' final='' staging=''
  record="$(jq -n -c -S --arg backup "${backup}" --arg bsha "${backup_sha}" --argjson bmode "${backup_mode}" \
    --arg isha "${installed_sha}" --argjson imode "${installed_mode}" \
    '{version: 1, backup: $backup, backup_sha256: $bsha, backup_mode: $bmode, installed_sha256: $isha, installed_mode: $imode}')" \
    || { ntm_config::fail io_failure; return 1; }
  ntm_config::digest_text "${record}" || return 1
  final="$(printf '%s' "${record}" | jq -S -c -j --arg checksum "${NTM_CONFIG_DIGEST}" '. + {checksum: $checksum}')" \
    || { ntm_config::fail io_failure; return 1; }
  staging="${NTM_CONFIG_LOCK_DIR}/meta.json"
  if ! (umask 077 && printf '%s' "${final}" >"${staging}") 2>/dev/null; then
    ntm_config::fail io_failure
    return 1
  fi
  ntm_config::exclusive "${dir}/${backup}.json" "${staging}" "${NTM_CONFIG_PRIVATE_MODE}" || return 1
  rm -f -- "${staging}" 2>/dev/null
  return 0
}

# ntm_config::mutate_locked OPERATION AGENT_DIR APPLY REPLACE BACKUP_ARG — the install or restore
# decision and write under the directory lock.
ntm_config::mutate_locked() {
  local operation="$1" agent_dir="$2" apply="$3" replace="$4" backup_arg="$5"
  local cur_present=0 cur_sha='' cur_mode='' saved_sha='' saved_mode='' src_name='' src_dir=''
  local desired_file='' desired_sha='' exp_sha='' exp_mode='' mode='' action='' backup='' backup_path=''
  ntm_config::lock "${agent_dir}" || return 1
  ntm_config::snapshot "${agent_dir}" "${NTM_CONFIG_TARGET}" 0 || return 1
  cur_present="${NTM_CONFIG_SNAP_PRESENT}"
  cur_sha="${NTM_CONFIG_SNAP_SHA}"
  cur_mode="${NTM_CONFIG_SNAP_MODE}"
  if [[ "${operation}" == restore-* ]]; then
    ntm_config::absolute "${backup_arg}" || return 1
    ntm_config::parent "${NTM_CONFIG_ABS}"
    src_dir="${NTM_CONFIG_PARENT}"
    src_name="${NTM_CONFIG_ABS##*/}"
    if [[ "${src_dir}" != "${agent_dir}" ]] || [[ ! "${src_name}" =~ ${NTM_CONFIG_BACKUP_RE} ]]; then
      ntm_config::fail unsafe_backup
      return 1
    fi
    ntm_config::snapshot "${agent_dir}" "${src_name}" 0 || return 1
    if ((NTM_CONFIG_SNAP_PRESENT == 0)); then
      ntm_config::fail missing_backup
      return 1
    fi
    saved_sha="${NTM_CONFIG_SNAP_SHA}"
    saved_mode="${NTM_CONFIG_SNAP_MODE}"
    ntm_config::provenance "${agent_dir}" "${src_name}" "${saved_sha}" "${saved_mode}" || return 1
    desired_file="${agent_dir}/${src_name}"
    desired_sha="${saved_sha}"
    mode="${saved_mode}"
    if ((cur_present == 1)) && [[ "${cur_sha}" == "${saved_sha}" && "${cur_mode}" == "${saved_mode}" ]]; then
      NTM_CONFIG_RESULT='{"ok":true,"action":"no_change","applied":false}'
      return 0
    fi
    if ((NTM_CONFIG_PROV_PRESENT == 1)); then
      exp_sha="${NTM_CONFIG_PROV_SHA}"
      exp_mode="${NTM_CONFIG_PROV_MODE}"
    else
      # Legacy backups can only recognize the currently packaged template.
      exp_sha="${NTM_CONFIG_TEMPLATE_SHA}"
      exp_mode="${saved_mode}"
    fi
    if ((cur_present == 1)) && [[ "${cur_sha}" != "${exp_sha}" || "${cur_mode}" != "${exp_mode}" ]]; then
      ntm_config::fail restore_conflict
      return 1
    fi
    action=restore
  else
    if ((cur_present == 1)) && [[ "${cur_sha}" == "${NTM_CONFIG_TEMPLATE_SHA}" ]]; then
      NTM_CONFIG_RESULT='{"ok":true,"action":"no_change","applied":false}'
      return 0
    fi
    if ((cur_present == 1)) && ((replace == 0)); then
      ntm_config::fail "${NTM_CONFIG_EXISTING_CONFLICT}"
      return 1
    fi
    if ((cur_present == 1)); then
      mode="${cur_mode}"
      action=replace
    else
      mode="${NTM_CONFIG_PRIVATE_MODE}"
      action=install
    fi
    desired_file="${NTM_CONFIG_TEMPLATE_FILE}"
    desired_sha="${NTM_CONFIG_TEMPLATE_SHA}"
  fi
  if ((apply == 0)); then
    NTM_CONFIG_RESULT="$(jq -n -c --arg action "${action}" '{ok: true, action: $action, applied: false}')" \
      || { ntm_config::fail io_failure; return 1; }
    return 0
  fi
  if ((cur_present == 1)); then
    ntm_config::nonce || return 1
    backup="${NTM_CONFIG_BACKUP_PREFIX}${NTM_CONFIG_NONCE}"
    backup_path="${agent_dir}/${backup}"
    ntm_config::exclusive "${backup_path}" "${agent_dir}/${NTM_CONFIG_TARGET}" "${cur_mode}" || return 1
    ntm_config::digest "${backup_path}" || return 1
    if [[ "${NTM_CONFIG_DIGEST}" != "${cur_sha}" ]]; then
      # The target changed between the snapshot and the copy; the copy is not a faithful backup.
      rm -f -- "${backup_path}" 2>/dev/null
      ntm_config::fail concurrent_change
      return 1
    fi
    NTM_CONFIG_BACKUP_PATH="${backup_path}"
    ntm_config::write_provenance "${agent_dir}" "${backup}" "${cur_sha}" "${cur_mode}" "${desired_sha}" "${mode}" \
      || return 1
  fi
  ntm_config::publish "${agent_dir}" "${cur_present}" "${cur_sha}" "${cur_mode}" "${backup_path}" \
    "${desired_file}" "${mode}" || return 1
  NTM_CONFIG_RESULT="$(jq -n -c --arg action "${action}" --arg backup "${backup_path}" \
    '{ok: true, action: $action, applied: true} + (if $backup == "" then {} else {backup: $backup} end)')" \
    || { ntm_config::fail io_failure; return 1; }
  return 0
}

# ntm_config::mutate OPERATION CONFIG_ARG APPLY REPLACE BACKUP_ARG — install-kimi or restore-kimi.
# NTM_CONFIG_RESULT holds the success JSON; a failure leaves NTM_CONFIG_ERROR set.
ntm_config::mutate() {
  local operation="$1" config_arg="$2" apply="$3" replace="$4" backup_arg="$5"
  local config='' dir='' name='' agent_dir='' rc=0
  ntm_config::absolute "${config_arg}" || return 1
  config="${NTM_CONFIG_ABS}"
  ntm_config::parent "${config}"
  dir="${NTM_CONFIG_PARENT}"
  name="${config##*/}"
  ntm_config::chain "${dir}" || rc=$?
  if ((rc == 2)); then
    ntm_config::fail io_failure
    return 1
  fi
  ((rc == 0)) || return 1
  ntm_config::snapshot "${dir}" "${name}" 0 || return 1
  if ((NTM_CONFIG_SNAP_PRESENT == 1)); then
    ntm_config::validate_config "${config}" || return 1
    if [[ "${NTM_CONFIG_VALIDITY}" == invalid_toml ]]; then
      ntm_config::fail invalid_toml
      return 1
    fi
  fi
  ntm_config::template || return 1
  agent_dir="${dir}/${NTM_CONFIG_AGENTS}"
  if [[ -L "${agent_dir}" ]] || { [[ -e "${agent_dir}" ]] && [[ ! -d "${agent_dir}" ]]; }; then
    ntm_config::fail unsafe_path
    return 1
  fi
  if [[ ! -e "${agent_dir}" ]]; then
    if [[ "${operation}" == restore-* ]]; then
      ntm_config::fail missing_target
      return 1
    fi
    if ((apply == 0)); then
      NTM_CONFIG_RESULT='{"ok":true,"action":"install","applied":false}'
      return 0
    fi
    mkdir -m 700 -- "${agent_dir}" 2>/dev/null || { ntm_config::fail io_failure; return 1; }
    ntm_config::lstat "${agent_dir}" || { ntm_config::fail io_failure; return 1; }
    NTM_CONFIG_CREATED_DIR="${agent_dir}"
    NTM_CONFIG_CREATED_INODE="${NTM_CONFIG_ST_INODE}"
  fi
  rc=0
  ntm_config::chain "${agent_dir}" || rc=$?
  if ((rc == 2)); then
    ntm_config::fail io_failure
    rc=1
  fi
  if ((rc == 0)); then
    ntm_config::mutate_locked "${operation}" "${agent_dir}" "${apply}" "${replace}" "${backup_arg}" || rc=1
  fi
  ntm_config::unlock
  if ((rc != 0)); then
    ntm_config::cleanup_created
    return 1
  fi
  NTM_CONFIG_CREATED_DIR=''
  return 0
}

# ntm_config::doctor_probe KEY CONFIG_ARG — one doctor key (config or <profile>_registration).
# NTM_CONFIG_VALIDITY carries the state on success; a failure leaves NTM_CONFIG_ERROR set.
ntm_config::doctor_probe() {
  local key="$1" config_arg="$2" path='' dir='' base='' rc=0
  NTM_CONFIG_VALIDITY=absent
  ntm_config::absolute "${config_arg}" || return 1
  if [[ "${key}" == config ]]; then
    path="${NTM_CONFIG_ABS}"
  else
    ntm_config::parent "${NTM_CONFIG_ABS}"
    path="${NTM_CONFIG_PARENT}/${NTM_CONFIG_AGENTS}/${NTM_CONFIG_TARGET}"
  fi
  ntm_config::parent "${path}"
  dir="${NTM_CONFIG_PARENT}"
  base="${path##*/}"
  ntm_config::chain "${dir}" || rc=$?
  if ((rc == 2)); then
    return 0
  fi
  ((rc == 0)) || return 1
  ntm_config::snapshot "${dir}" "${base}" 0 || return 1
  ((NTM_CONFIG_SNAP_PRESENT == 1)) || return 0
  if [[ "${key}" == config ]]; then
    ntm_config::validate_config "${path}" || return 1
    if [[ "${NTM_CONFIG_VALIDITY}" == invalid_toml ]]; then
      ntm_config::fail invalid_toml
      return 1
    fi
  else
    ntm_config::validate_agent "${path}" || return 1
    case "${NTM_CONFIG_VALIDITY}" in
      invalid_toml | "${NTM_CONFIG_INVALID_REG}")
        ntm_config::fail "${NTM_CONFIG_VALIDITY}"
        return 1
        ;;
    esac
  fi
  return 0
}

# ntm_config::doctor CONFIG_ARG — read-only diagnostics; NTM_CONFIG_RESULT holds the JSON and the
# return value is the exit code.
ntm_config::doctor() {
  local config_arg="$1" name='' value='' key='' state='' deps='' config_state='' reg_state=''
  local error='' code=0 ok=false
  local dep_ntm=false dep_tmux=false dep_claude=false dep_codex=false dep_agy=false
  local dep_copilot=false dep_grok=false dep_kimi=false
  for name in ntm tmux claude codex agy copilot grok kimi; do
    value=false
    if command -v "${name}" >/dev/null 2>&1; then
      value=true
    fi
    case "${name}" in
      ntm) dep_ntm="${value}" ;;
      tmux) dep_tmux="${value}" ;;
      claude) dep_claude="${value}" ;;
      codex) dep_codex="${value}" ;;
      agy) dep_agy="${value}" ;;
      copilot) dep_copilot="${value}" ;;
      grok) dep_grok="${value}" ;;
      kimi) dep_kimi="${value}" ;;
    esac
  done
  if [[ "${NTM_CONFIG_PROFILE}" == copilot ]]; then
    deps="$(jq -n -c --argjson ntm "${dep_ntm}" --argjson tmux "${dep_tmux}" --argjson claude "${dep_claude}" \
      --argjson codex "${dep_codex}" --argjson agy "${dep_agy}" --argjson copilot "${dep_copilot}" \
      --argjson grok "${dep_grok}" --argjson kimi "${dep_kimi}" \
      '{ntm: $ntm, tmux: $tmux, claude: $claude, codex: $codex, agy: $agy, copilot: $copilot, grok: $grok, kimi: $kimi}')" \
      || { ntm_config::fail io_failure; return 1; }
  else
    deps="$(jq -n -c --argjson ntm "${dep_ntm}" --argjson tmux "${dep_tmux}" --argjson claude "${dep_claude}" \
      --argjson codex "${dep_codex}" --argjson agy "${dep_agy}" --argjson grok "${dep_grok}" --argjson kimi "${dep_kimi}" \
      '{ntm: $ntm, tmux: $tmux, claude: $claude, codex: $codex, agy: $agy, grok: $grok, kimi: $kimi}')" \
      || { ntm_config::fail io_failure; return 1; }
  fi
  for key in config "${NTM_CONFIG_REG_KEY}"; do
    NTM_CONFIG_ERROR=''
    if ntm_config::doctor_probe "${key}" "${config_arg}"; then
      state="${NTM_CONFIG_VALIDITY}"
    else
      state="${NTM_CONFIG_ERROR:-io_failure}"
      if [[ -z "${error}" ]]; then
        error="${state}"
        if [[ "${error}" == io_failure ]]; then
          code=1
        else
          code=2
        fi
      fi
      if [[ "${key}" == "${NTM_CONFIG_REG_KEY}" && "${state}" != unsafe_path && "${state}" != io_failure ]]; then
        state=invalid
      fi
    fi
    if [[ "${key}" == config ]]; then
      config_state="${state}"
    else
      reg_state="${state}"
    fi
  done
  if [[ -z "${error}" ]]; then
    if [[ "${dep_ntm}" == true && "${dep_tmux}" == true ]]; then
      code=0
    else
      code=1
    fi
  fi
  if ((code == 0)); then
    ok=true
  fi
  NTM_CONFIG_RESULT="$(jq -n -c --arg config "${config_state}" --arg reg_key "${NTM_CONFIG_REG_KEY}" \
    --arg reg "${reg_state}" --argjson deps "${deps}" --argjson ok "${ok}" --arg error "${error}" \
    '{config: $config, ($reg_key): $reg, dependencies: $deps, ok: $ok, readiness: "unverified"}
     + (if $error == "" then {} else {error: $error} end)')" \
    || { ntm_config::fail io_failure; return 1; }
  return "${code}"
}

# ntm_config::parse_args OPERATION [OPTIONS] — the argparse-compatible surface: --config PATH (required),
# --apply (install and restore), --replace (install), --backup PATH (restore, required).
ntm_config::parse_args() {
  local operation="${1:-}" arg='' have_config=0 have_backup=0
  NTM_CONFIG_OP=''
  NTM_CONFIG_ARG_CONFIG=''
  NTM_CONFIG_ARG_APPLY=0
  NTM_CONFIG_ARG_REPLACE=0
  NTM_CONFIG_ARG_BACKUP=''
  case "${operation}" in
    doctor | install-kimi | restore-kimi)
      ntm_config::select_profile kimi
      ;;
    doctor-copilot | install-copilot | restore-copilot)
      ntm_config::select_profile copilot
      ;;
    *)
      ntm_config::fail invalid_arguments
      return 1
      ;;
  esac
  shift
  NTM_CONFIG_OP="${operation}"
  while (($# > 0)); do
    arg="$1"
    shift
    case "${arg}" in
      --config)
        if (($# == 0)) || [[ "$1" == -* ]]; then
          ntm_config::fail invalid_arguments
          return 1
        fi
        NTM_CONFIG_ARG_CONFIG="$1"
        have_config=1
        shift
        ;;
      --config=*)
        NTM_CONFIG_ARG_CONFIG="${arg#--config=}"
        have_config=1
        ;;
      --backup)
        if [[ "${operation}" != restore-* ]] || (($# == 0)) || [[ "$1" == -* ]]; then
          ntm_config::fail invalid_arguments
          return 1
        fi
        NTM_CONFIG_ARG_BACKUP="$1"
        have_backup=1
        shift
        ;;
      --backup=*)
        if [[ "${operation}" != restore-* ]]; then
          ntm_config::fail invalid_arguments
          return 1
        fi
        NTM_CONFIG_ARG_BACKUP="${arg#--backup=}"
        have_backup=1
        ;;
      --apply)
        if [[ "${operation}" == doctor* ]]; then
          ntm_config::fail invalid_arguments
          return 1
        fi
        NTM_CONFIG_ARG_APPLY=1
        ;;
      --replace)
        if [[ "${operation}" != install-* ]]; then
          ntm_config::fail invalid_arguments
          return 1
        fi
        NTM_CONFIG_ARG_REPLACE=1
        ;;
      *)
        ntm_config::fail invalid_arguments
        return 1
        ;;
    esac
  done
  if ((have_config == 0)) || { [[ "${operation}" == restore-* ]] && ((have_backup == 0)); }; then
    ntm_config::fail invalid_arguments
    return 1
  fi
  return 0
}

# ntm_config::emit JSON — print one JSON line with Python's json.dumps(sort_keys=True) spacing.
ntm_config::emit() {
  printf '%s\n' "$1" | jq -r "${NTM_CONFIG_PY_FORMAT}"
}

# ntm_config::emit_failure — print the failure JSON; backup appears only once a backup was created.
ntm_config::emit_failure() {
  local json=''
  json="$(jq -n -c --arg error "${NTM_CONFIG_ERROR:-io_failure}" --arg backup "${NTM_CONFIG_BACKUP_PATH}" \
    '{ok: false, error: $error} + (if $backup == "" then {} else {backup: $backup} end)')" \
    || json='{"ok":false,"error":"io_failure"}'
  ntm_config::emit "${json}"
}

# ntm_config::main ARGS — dispatch, print the JSON result, return the exit code.
ntm_config::main() {
  local code=0
  if ! command -v jq >/dev/null 2>&1; then
    printf '{"error": "jq_required", "ok": false}\n'
    return 1
  fi
  trap ntm_config::cleanup_exit EXIT
  if ! ntm_config::init; then
    ntm_config::emit_failure
    return 1
  fi
  if ! ntm_config::parse_args "$@"; then
    ntm_config::emit_failure
    return 2
  fi
  if [[ "${NTM_CONFIG_OP}" == doctor* ]]; then
    code=0
    ntm_config::doctor "${NTM_CONFIG_ARG_CONFIG}" || code=$?
    if [[ -z "${NTM_CONFIG_RESULT}" ]]; then
      ntm_config::emit_failure
      return 1
    fi
    ntm_config::emit "${NTM_CONFIG_RESULT}"
    return "${code}"
  fi
  if ntm_config::mutate "${NTM_CONFIG_OP}" "${NTM_CONFIG_ARG_CONFIG}" "${NTM_CONFIG_ARG_APPLY}" \
    "${NTM_CONFIG_ARG_REPLACE}" "${NTM_CONFIG_ARG_BACKUP}"; then
    ntm_config::emit "${NTM_CONFIG_RESULT}"
    return 0
  fi
  ntm_config::emit_failure
  if [[ "${NTM_CONFIG_ERROR:-io_failure}" == io_failure ]]; then
    return 1
  fi
  return 2
}

if [[ "${BASH_SOURCE[0]}" == "$0" ]]; then
  set -euo pipefail
  code=0
  ntm_config::main "$@" || code=$?
  exit "${code}"
fi
