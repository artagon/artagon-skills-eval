#!/usr/bin/env bash
# scripts/lib/ntm_swarm_state.sh: ownership, identity, and Agent Mail state
# helper for scripts/lib/ntm_swarm.sh, in Bash 3.2 + jq (no Python): the
# record schema is ntm-swarm-ownership/v2, records are mode 0600 in 0700 dirs.
#
#   Run:    bash ntm_swarm_state.sh SUBCOMMAND [ARGS]
#   Source: defines the ntm_swarm_state::* functions; changes no shell option.
#
# SUBCOMMAND maps to ntm_swarm_state::cmd_<SUBCOMMAND with - as _>. The
# commands live in the domain files next to this one, sourced when present:
# ntm_swarm_state_record.sh, ntm_swarm_state_config.sh, ntm_swarm_state_mail.sh.
#
# Exit codes:
#   0  success
#   1  error (malformed data, failed call, invalid input)
#   2  usage error
#   3  ownership refused (no record, wrong project, active record, unproven panes)
#   4  unknown identifier or missing mail name
#   5  ambiguous identifier
#   6  Agent Mail transport unavailable or unauthorized
#   7  reservation conflict persisted after all retries
#   64 bad numeric environment setting
#   75 mail sent but HCOM notification failed
#
# Locks: ntm_swarm_state::lock PATH SUFFIX creates the directory PATH+SUFFIX
# (mkdir is atomic) and then its "pid" file (O_EXCL) with the owner pid on
# line 1 and the owner's `ps -o lstart=` start time on line 2. A waiter breaks
# the lock when that pid is gone or now names a different process, or when the
# directory has had no readable pid file for NTM_SWARM_STATE_LOCK_ORPHAN_GRACE
# seconds. Lock order is always .lifecycle, then .lock. Take locks in the main
# shell, never inside $(...): the EXIT trap of the executable releases them.
# A test holds a lock with: mkdir -m 700 REC.lifecycle && printf '%s\n' PID
# >REC.lifecycle/pid, using a live PID, and releases it with rm -rf.
#
# Durability gap: the Python helper fsyncs the record and its directory. Shell
# has no portable fsync, so a record write is a 0600 temp file created
# exclusively in the same directory, then mv (atomic rename, not crash-durable).
#
# Bash 3.2+ compatible. Requires jq 1.6+ and POSIX coreutils.

if [[ "${NTM_SWARM_STATE_LIB_LOADED:-}" == "1" ]] \
  && declare -F ntm_swarm_state::main >/dev/null 2>&1; then
  return 0
fi

# The directory of this file, absolute, found without forking a process.
_ntm_swarm_state_lib_dir="${BASH_SOURCE[0]}"
case "${_ntm_swarm_state_lib_dir}" in
  */*) _ntm_swarm_state_lib_dir="${_ntm_swarm_state_lib_dir%/*}" ;;
  *) _ntm_swarm_state_lib_dir=. ;;
esac
if [[ -z "${_ntm_swarm_state_lib_dir}" ]]; then
  _ntm_swarm_state_lib_dir=/
fi
case "${_ntm_swarm_state_lib_dir}" in
  /*) ;;
  *) _ntm_swarm_state_lib_dir="${PWD}/${_ntm_swarm_state_lib_dir}" ;;
esac
readonly NTM_SWARM_STATE_LIB_LOADED=1
readonly NTM_SWARM_STATE_LIB_DIR="${_ntm_swarm_state_lib_dir}"
unset _ntm_swarm_state_lib_dir
# shellcheck source=plugins/artagon-ntm-swarm/scripts/lib/ntm_swarm_worktrees.sh
source "${NTM_SWARM_STATE_LIB_DIR}/ntm_swarm_worktrees.sh" || return 1

readonly NTM_SWARM_STATE_SCHEMA="ntm-swarm-ownership/v2"
# Explicit character lists keep the patterns independent of locale collation.
readonly NTM_SWARM_STATE_ALNUM="ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789"
readonly NTM_SWARM_STATE_SESSION_RE="^[${NTM_SWARM_STATE_ALNUM}][${NTM_SWARM_STATE_ALNUM}._-]{0,127}\$"
readonly NTM_SWARM_STATE_MODEL_RE="^[${NTM_SWARM_STATE_ALNUM}._@:-]{1,64}\$"
readonly NTM_SWARM_STATE_AGENT_KEYS="cc cod agy agyx cop"
# A lane role (--agents KEY=N[:MODEL]#ROLE) names a persona file of this plugin.
readonly NTM_SWARM_STATE_ROLE_RE='^[a-z][a-z0-9-]{0,31}$'
readonly NTM_SWARM_STATE_PERSONA_DIR="${NTM_SWARM_STATE_PERSONA_DIR:-${NTM_SWARM_STATE_LIB_DIR%/scripts/lib}/assets/personas}"
_ntm_swarm_state_personas_py="${NTM_SWARM_STATE_PERSONAS_PY:-${NTM_SWARM_STATE_LIB_DIR}/ntm_personas.py}"
if [[ ! -f "${_ntm_swarm_state_personas_py}" && -f "${NTM_SWARM_STATE_LIB_DIR%/plugins/*}/scripts/lib/ntm_personas.py" ]]; then
  _ntm_swarm_state_personas_py="${NTM_SWARM_STATE_LIB_DIR%/plugins/*}/scripts/lib/ntm_personas.py"
fi
readonly NTM_SWARM_STATE_PERSONAS_PY="${_ntm_swarm_state_personas_py}"
unset _ntm_swarm_state_personas_py
readonly NTM_SWARM_STATE_DEFAULT_AGENTS_SPEC="cc=1,cod=1,agy=1"
readonly NTM_SWARM_STATE_TOKEN_ENV_NAMES="AGENT_MAIL_BEARER_TOKEN HTTP_BEARER_TOKEN AGENT_MAIL_TOKEN"
readonly NTM_SWARM_STATE_SANITIZE_LIMIT=400
readonly NTM_SWARM_STATE_LOCK_POLL_SECONDS="0.05"
# Seconds a lock directory may lack a readable pid file before it is broken.
_ntm_swarm_state_grace="${NTM_SWARM_STATE_LOCK_ORPHAN_GRACE:-30}"
if [[ ! "${_ntm_swarm_state_grace}" =~ ^[0-9]{1,6}$ ]]; then
  _ntm_swarm_state_grace=30
fi
readonly NTM_SWARM_STATE_LOCK_ORPHAN_GRACE="${_ntm_swarm_state_grace}"
unset _ntm_swarm_state_grace

# jq definitions shared by every filter; prepend to a program as
# "${NTM_SWARM_STATE_JQ_LIB} <program>".
#   truthy           Python truthiness (null, false, 0, "", [], {} are false)
#   pystr            Python str() of a JSON value
#   slugify          agent_identity::_sanitize_slug_part
#   encode_identity  {urn, slug} for CLI MODEL ROLE
#   parse_table      agent_identity::table TSV -> {clis: {CLI: [MODEL, ROLE]}, aliases}
#   table_normalize  alias -> CLI through a parsed table (null table: identity)
#   agents_of        the record's agents object, or {}
#   resolve_agent    {code: 0, agent} | {code: 4|5, message}
#   pydumps          Python json.dumps(value) (", " and ": ", ensure_ascii)
# shellcheck disable=SC2016  # jq source, not a shell expansion.
readonly NTM_SWARM_STATE_JQ_LIB='
def truthy: . != null and . != false and . != 0 and . != "" and . != [] and . != {};
def pystr:
  if type == "string" then .
  elif . == null then "None"
  elif . == true then "True"
  elif . == false then "False"
  else tojson end;
def slugify: gsub("[^A-Za-z0-9._-]"; "-") | gsub("-{2,}"; "-");
def encode_identity($cli; $model; $role):
  ($cli | pystr) as $c | ($model | pystr) as $m | ($role | pystr) as $r
  | {urn: "agent://\($c)/\($m)/\($r)",
     slug: "\($c | slugify)--\($m | slugify)--\($r | slugify)"};
def parse_table:
  reduce (split("\n")[] | rtrimstr("\r") | split("\t")) as $p ({clis: {}, aliases: {}};
    if $p[0] == "cli" and ($p | length) == 4 then .clis[$p[1]] = [$p[2], $p[3]]
    elif $p[0] == "alias" and ($p | length) == 3 then .aliases[$p[1]] = $p[2]
    else . end);
def table_normalize($t):
  if $t == null then . else . as $raw | ($t.aliases[$raw | ascii_downcase] // $raw) end;
def agents_of: if type == "object" and (.agents | type) == "object" then .agents else {} end;
def resolve_agent($id; $t):
  [agents_of[] | select(type == "object")] as $agents
  | [$agents[] | select($id != "" and (.slot == $id or .pane_id == $id or .mail_name == $id))] as $exact
  | if ($exact | length) == 1 then {code: 0, agent: $exact[0]}
    else
      ($id | table_normalize($t)) as $norm
      | (if ($exact | length) > 0 then $exact
         else [$agents[] | select(.type == $id or .slug == $id or .urn == $id or .cli == $norm)]
         end) as $matches
      | if ($matches | length) == 0 then
          {code: 4, message: "unknown agent identifier for this session"}
        elif ($matches | length) > 1 then
          {code: 5, message: "ambiguous agent identifier; use a slot (\([$matches[] | .slot | pystr] | sort | join(", ")))"}
        else {code: 0, agent: $matches[0]} end
    end;
def hex4:
  . as $n | [4096, 256, 16, 1] | map(($n / . | floor) % 16) | map("0123456789abcdef"[.:(. + 1)]) | add;
def ascii_escape:
  [explode[]
    | if . < 128 then [.] | implode
      elif . < 65536 then "\\u" + hex4
      else (. - 65536) as $v
        | "\\u" + ((55296 + ($v / 1024 | floor)) | hex4) + "\\u" + ((56320 + ($v % 1024)) | hex4)
      end] | join("");
def pydumps:
  def walk_dump:
    if type == "object" then
      "{" + ([to_entries[] | (.key | tojson) + ": " + (.value | walk_dump)] | join(", ")) + "}"
    elif type == "array" then "[" + (map(walk_dump) | join(", ")) + "]"
    else tojson end;
  walk_dump | ascii_escape;
'

# Lock directories this process holds, released by unlock or the EXIT trap.
_NTM_SWARM_STATE_HELD_LOCKS=()
# Positional arguments of the last ntm_swarm_state::parse_opts call.
NTM_SWARM_STATE_POSITIONAL=()
# The subcommand being run (for usage errors).
NTM_SWARM_STATE_COMMAND=""
# Start-time cache for this process: "PID<TAB>LSTART".
_NTM_SWARM_STATE_STAMP_CACHE=""
# Results of the fork-free helpers (_parent, _proc_stamp, _read_owner,
# load_record_var, now_var).
_NTM_SWARM_STATE_RECORD=""
_NTM_SWARM_STATE_NOW=""
_NTM_SWARM_STATE_PARENT=""
_NTM_SWARM_STATE_STAMP=""
_NTM_SWARM_STATE_OWNER_PID=""
_NTM_SWARM_STATE_OWNER_STAMP=""

# ---------------------------------------------------------------------------
# Diagnostics
# ---------------------------------------------------------------------------

# ntm_swarm_state::eprint MSG — print "ntm_swarm: MSG" to stderr. MSG is not
# sanitized here; sanitize the untrusted parts first.
ntm_swarm_state::eprint() {
  printf 'ntm_swarm: %s\n' "$*" >&2
}

# ntm_swarm_state::_token_values — print the Agent Mail token values that
# sanitize removes, one per line: the token environment variables plus
# whatever ntm_swarm_state::agent_mail_tokens (mail lane) reports.
ntm_swarm_state::_token_values() {
  local name value extra
  for name in ${NTM_SWARM_STATE_TOKEN_ENV_NAMES}; do
    value="${!name-}"
    if [[ -n "${value}" ]]; then
      printf '%s\n' "${value}"
    fi
  done
  # The guard stops die -> sanitize -> agent_mail_tokens -> die recursion.
  if [[ -z "${_NTM_SWARM_STATE_IN_SANITIZE:-}" ]] \
    && declare -F ntm_swarm_state::agent_mail_tokens >/dev/null 2>&1; then
    extra="$(
      _NTM_SWARM_STATE_IN_SANITIZE=1
      ntm_swarm_state::agent_mail_tokens 2>/dev/null
    )" || extra=""
    if [[ -n "${extra}" ]]; then
      printf '%s\n' "${extra}"
    fi
  fi
}

# ntm_swarm_state::sanitize TEXT [LIMIT] — print TEXT as one bounded line:
# every Agent Mail token value and any "Bearer <16+ chars>" replaced,
# control-character runs collapsed to one space, trimmed, cut to LIMIT
# (default 400) characters plus "...". Tokens reach jq through its
# environment, never its argv. Never exits.
ntm_swarm_state::sanitize() {
  local text="${1-}"
  local limit="${2:-${NTM_SWARM_STATE_SANITIZE_LIMIT}}"
  local tokens out token rest
  if [[ ! "${limit}" =~ ^[0-9]+$ ]]; then
    limit="${NTM_SWARM_STATE_SANITIZE_LIMIT}"
  fi
  tokens="$(ntm_swarm_state::_token_values)" || tokens=""
  # shellcheck disable=SC2016  # jq program, not a shell expansion.
  if out="$(printf '%s' "${text}" \
    | _NTM_SWARM_STATE_SANITIZE_TOKENS="${tokens}" jq -Rrs --argjson limit "${limit}" '
      ($ENV._NTM_SWARM_STATE_SANITIZE_TOKENS // "" | split("\n") | map(select(length > 0))) as $tokens
      | reduce $tokens[] as $t (.; split($t) | join("[redacted]"))
      | gsub("(?i)bearer\\s+[A-Za-z0-9._~+/=-]{16,}"; "Bearer [redacted]")
      | gsub("[\u0000-\u001f\u007f]+"; " ")
      | sub("^\\s+"; "") | sub("\\s+$"; "")
      | if length > $limit then .[0:$limit] + "..." else . end' 2>/dev/null)"; then
    printf '%s\n' "${out}"
    return 0
  fi
  # jq failed: redact literally in shell, then flatten and cut by bytes.
  rest="${tokens}"
  while [[ -n "${rest}" ]]; do
    token="${rest%%$'\n'*}"
    if [[ "${rest}" == *$'\n'* ]]; then rest="${rest#*$'\n'}"; else rest=""; fi
    if [[ -n "${token}" ]]; then
      text="${text//"${token}"/[redacted]}"
    fi
  done
  text="$(printf '%s' "${text}" | LC_ALL=C tr -s '\000-\037\177' ' ')"
  text="${text#"${text%%[![:space:]]*}"}"
  text="${text%"${text##*[![:space:]]}"}"
  if ((${#text} > limit)); then
    text="${text:0:${limit}}..."
  fi
  printf '%s\n' "${text}"
}

# ntm_swarm_state::die CODE MSG — print "ntm_swarm: error: <sanitized MSG>"
# and exit CODE. Inside $(...) it exits only that subshell; propagate with
# `|| exit "$?"`.
ntm_swarm_state::die() {
  local code="${1:-1}"
  shift || true
  if [[ ! "${code}" =~ ^[0-9]+$ ]]; then
    code=1
  fi
  ntm_swarm_state::eprint "error: $(ntm_swarm_state::sanitize "$*")"
  exit "${code}"
}

# ntm_swarm_state::usage_error MSG — print a usage error and exit 2.
ntm_swarm_state::usage_error() {
  local prefix=""
  if [[ -n "${NTM_SWARM_STATE_COMMAND}" ]]; then
    prefix="${NTM_SWARM_STATE_COMMAND}: "
  fi
  ntm_swarm_state::eprint "error: ${prefix}$(ntm_swarm_state::sanitize "$*")"
  exit 2
}

# ---------------------------------------------------------------------------
# Small utilities
# ---------------------------------------------------------------------------

# ntm_swarm_state::now — UTC time as YYYY-MM-DDTHH:MM:SSZ.
ntm_swarm_state::now() {
  date -u '+%Y-%m-%dT%H:%M:%SZ'
}

# ntm_swarm_state::now_var — set _NTM_SWARM_STATE_NOW to ntm_swarm_state::now.
ntm_swarm_state::now_var() {
  _NTM_SWARM_STATE_NOW="$(date -u '+%Y-%m-%dT%H:%M:%SZ')"
}

# ntm_swarm_state::random_hex [BYTES] — BYTES (default 8) random bytes as
# lowercase hex (secrets.token_hex).
ntm_swarm_state::random_hex() {
  local bytes="${1:-8}"
  local out=""
  if [[ ! "${bytes}" =~ ^[1-9][0-9]{0,3}$ ]]; then
    return 1
  fi
  out="$(od -An -N "${bytes}" -tx1 /dev/urandom 2>/dev/null)" || return 1
  out="${out//[[:space:]]/}"
  if ((${#out} != bytes * 2)); then
    return 1
  fi
  printf '%s\n' "${out}"
}

# ntm_swarm_state::_parent PATH — set _NTM_SWARM_STATE_PARENT to the pathlib
# parent of PATH ("." for a bare name) without forking.
ntm_swarm_state::_parent() {
  local path="${1-}"
  while [[ "${path}" == */ && "${path}" != / ]]; do
    path="${path%/}"
  done
  case "${path}" in
    */*)
      path="${path%/*}"
      while [[ "${path}" == */ ]]; do
        path="${path%/}"
      done
      if [[ -z "${path}" ]]; then
        path=/
      fi
      ;;
    *) path=. ;;
  esac
  _NTM_SWARM_STATE_PARENT="${path}"
}

# ntm_swarm_state::_dirname PATH — print the pathlib parent of PATH.
ntm_swarm_state::_dirname() {
  ntm_swarm_state::_parent "${1-}"
  printf '%s\n' "${_NTM_SWARM_STATE_PARENT}"
}

# ntm_swarm_state::_basename PATH — the last component of PATH.
ntm_swarm_state::_basename() {
  local path="${1-}"
  while [[ "${path}" == */ && "${path}" != / ]]; do
    path="${path%/}"
  done
  printf '%s\n' "${path##*/}"
}

# ntm_swarm_state::realpath PATH — os.path.realpath(PATH): absolute, with
# symlinks resolved in the longest existing directory prefix and the rest
# normalized lexically. An empty PATH is the working directory.
ntm_swarm_state::realpath() {
  local path="${1-}"
  local head tail="" part resolved
  if [[ -z "${path}" ]]; then
    path=.
  fi
  if [[ "${path}" != /* ]]; then
    path="$(pwd -P)/${path}"
  fi
  head="${path}"
  while [[ "${head}" != / && ! -d "${head}" ]]; do
    part="${head##*/}"
    head="${head%/*}"
    if [[ -z "${head}" ]]; then
      head=/
    fi
    tail="${part}${tail:+/${tail}}"
  done
  resolved="$(cd -P -- "${head}" 2>/dev/null && pwd -P)" || resolved="${head}"
  while [[ -n "${tail}" ]]; do
    part="${tail%%/*}"
    if [[ "${tail}" == */* ]]; then tail="${tail#*/}"; else tail=""; fi
    case "${part}" in
      "" | .) ;;
      ..)
        resolved="${resolved%/*}"
        if [[ -z "${resolved}" ]]; then
          resolved=/
        fi
        ;;
      *)
        if [[ "${resolved}" == / ]]; then
          resolved="/${part}"
        else
          resolved="${resolved}/${part}"
        fi
        ;;
    esac
  done
  printf '%s\n' "${resolved}"
}

# ntm_swarm_state::same_realpath A B — succeed when realpath(A) == realpath(B).
ntm_swarm_state::same_realpath() {
  local left right
  left="$(ntm_swarm_state::realpath "${1-}")" || return 1
  right="$(ntm_swarm_state::realpath "${2-}")" || return 1
  [[ "${left}" == "${right}" ]]
}

# ntm_swarm_state::read_json_stdin — print stdin as one compact JSON value;
# fail (status 1, no output) unless stdin holds exactly one JSON value.
ntm_swarm_state::read_json_stdin() {
  jq -c -s 'if length == 1 then .[0] else error("not one JSON value") end' 2>/dev/null
}

# ntm_swarm_state::json_raw JSON FILTER [JQ_ARG...] — print the string that
# FILTER yields for JSON exactly (trailing newlines kept), with no newline
# added. FILTER runs after NTM_SWARM_STATE_JQ_LIB and must yield one string.
ntm_swarm_state::json_raw() {
  local json="${1-}" filter="${2-}" out
  shift 2 || return 1
  out="$(printf '%s\n' "${json}" \
    | jq -r "$@" "${NTM_SWARM_STATE_JQ_LIB} (${filter}) | if type == \"string\" then . + \".\" else error(\"not a string\") end")" \
    || return 1
  printf '%s' "${out%.}"
}

# ---------------------------------------------------------------------------
# Argument parsing (argparse-compatible subset)
# ---------------------------------------------------------------------------

# ntm_swarm_state::_negative_number_like ARG — argparse's negative-number test.
ntm_swarm_state::_negative_number_like() {
  [[ "${1-}" =~ ^-[0-9]+$ || "${1-}" =~ ^-[0-9]*\.[0-9]+$ ]]
}

# ntm_swarm_state::_looks_like_option ARG — would argparse read ARG as an option?
ntm_swarm_state::_looks_like_option() {
  local value="${1-}"
  if [[ "${value}" != -* || "${value}" == - || "${value}" == *" "* ]]; then
    return 1
  fi
  if ntm_swarm_state::_negative_number_like "${value}"; then
    return 1
  fi
  return 0
}

# ntm_swarm_state::_opts_help COMMAND SPEC — print a usage line to stdout.
ntm_swarm_state::_opts_help() {
  local command="$1" spec="$2" token line
  line="usage: ntm_swarm_state.sh ${command}"
  for token in ${spec}; do
    case "${token}" in
      @) line+=" [ARG ...]" ;;
      *!) line+=" --${token%!} VALUE" ;;
      *+) line+=" [--${token%+}]" ;;
      *) line+=" [--${token} VALUE]" ;;
    esac
  done
  printf '%s\n' "${line}"
}

# ntm_swarm_state::parse_opts COMMAND SPEC [ARG...] — parse ARGs like argparse.
# SPEC lists option names without "--", separated by spaces: NAME takes an
# optional value, NAME! a required value, NAME+ is a boolean flag (set to 1),
# and "@" allows positional arguments. Each NAME is stored with printf -v in
# the caller's variable opt_NAME (dashes as underscores), so declare those
# locals (with defaults) first. "--NAME=VALUE", "--", -h/--help, and a value
# that is a negative number or contains a space are handled as argparse does.
# Positionals go to NTM_SWARM_STATE_POSITIONAL. Errors exit 2.
ntm_swarm_state::parse_opts() {
  local command="${1-}" spec="${2-}"
  shift 2 || ntm_swarm_state::die 1 "parse_opts needs COMMAND and SPEC"
  local arg name value kind token explicit missing="" seen=" "
  local only_positional=0 positional_ok=0
  NTM_SWARM_STATE_COMMAND="${command}"
  NTM_SWARM_STATE_POSITIONAL=()
  for token in ${spec}; do
    if [[ "${token}" == @ ]]; then
      positional_ok=1
    fi
  done
  while (($# > 0)); do
    arg="$1"
    shift
    if ((only_positional == 0)); then
      case "${arg}" in
        --)
          only_positional=1
          continue
          ;;
        -h | --help)
          ntm_swarm_state::_opts_help "${command}" "${spec}"
          exit 0
          ;;
        --?*)
          name="${arg#--}"
          value=""
          explicit=0
          if [[ "${name}" == *=* ]]; then
            value="${name#*=}"
            name="${name%%=*}"
            explicit=1
          fi
          kind=""
          for token in ${spec}; do
            case "${token}" in
              "${name}") kind=value ;;
              "${name}!") kind=value ;;
              "${name}+") kind=flag ;;
            esac
          done
          if [[ -z "${kind}" || ! "${name}" =~ ^[a-z][a-z0-9-]*$ ]]; then
            ntm_swarm_state::usage_error "unrecognized arguments: ${arg}"
          fi
          if [[ "${kind}" == flag ]]; then
            if ((explicit == 1)); then
              ntm_swarm_state::usage_error "argument --${name}: ignored explicit argument '${value}'"
            fi
            value=1
          elif ((explicit == 0)); then
            if (($# == 0)) || ntm_swarm_state::_looks_like_option "$1"; then
              ntm_swarm_state::usage_error "argument --${name}: expected one argument"
            fi
            value="$1"
            shift
          fi
          printf -v "opt_${name//-/_}" '%s' "${value}"
          seen+="${name} "
          continue
          ;;
        -?*)
          if [[ "${arg}" != *" "* ]] && ! ntm_swarm_state::_negative_number_like "${arg}"; then
            ntm_swarm_state::usage_error "unrecognized arguments: ${arg}"
          fi
          ;;
      esac
    fi
    if ((positional_ok == 0)); then
      ntm_swarm_state::usage_error "unrecognized arguments: ${arg}"
    fi
    NTM_SWARM_STATE_POSITIONAL+=("${arg}")
  done
  for token in ${spec}; do
    if [[ "${token}" == *! && "${seen}" != *" ${token%!} "* ]]; then
      missing+="${missing:+, }--${token%!}"
    fi
  done
  if [[ -n "${missing}" ]]; then
    ntm_swarm_state::usage_error "the following arguments are required: ${missing}"
  fi
}

# ntm_swarm_state::parse_int OPTION VALUE — print VALUE as a canonical
# integer the way argparse type=int (Python int()) reads it: surrounding
# blanks, one sign, "_" between digits, and leading zeros are accepted.
# Anything else is a usage error (exit 2).
ntm_swarm_state::parse_int() {
  local option="${1-}" raw="${2-}"
  local value sign=""
  value="${raw#"${raw%%[![:space:]]*}"}"
  value="${value%"${value##*[![:space:]]}"}"
  case "${value}" in
    [+-]*)
      sign="${value:0:1}"
      value="${value:1}"
      ;;
  esac
  if [[ ! "${value}" =~ ^[0-9]+(_[0-9]+)*$ ]]; then
    ntm_swarm_state::usage_error "argument --${option}: invalid int value: '${raw}'"
  fi
  value="${value//_/}"
  while [[ "${value}" == 0?* ]]; do
    value="${value#0}"
  done
  if [[ "${sign}" == - && "${value}" != 0 ]]; then
    value="-${value}"
  fi
  printf '%s\n' "${value}"
}

# ---------------------------------------------------------------------------
# Sessions and agents specs
# ---------------------------------------------------------------------------

# ntm_swarm_state::validate_session NAME — exit 1 unless NAME is a safe
# session name (A-Z a-z 0-9 . _ -, at most 128, first alphanumeric, no "..").
ntm_swarm_state::validate_session() {
  local session="${1-}"
  if [[ ! "${session}" =~ ${NTM_SWARM_STATE_SESSION_RE} || "${session}" == *..* ]]; then
    ntm_swarm_state::die 1 "invalid session name (allowed: A-Z a-z 0-9 . _ -, max 128, no '..')"
  fi
}

# ntm_swarm_state::_is_stage1_spec SPEC — return 0 when SPEC uses Stage-1
# stacked (#REF+REF) or namespace-qualified (#plugin:|#user:|#project:) refs.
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

ntm_swarm_state::_require_personas_py() {
  if [[ ! -f "${NTM_SWARM_STATE_PERSONAS_PY}" || -L "${NTM_SWARM_STATE_PERSONAS_PY}" ]]; then
    ntm_swarm_state::die 1 "persona compiler helper is missing: ${NTM_SWARM_STATE_PERSONAS_PY}"
  fi
  if ! command -v python3 >/dev/null 2>&1; then
    ntm_swarm_state::die 1 "Stage-1 persona composition requires python3 >= 3.10"
  fi
}

# ntm_swarm_state::agents_spec_entries SPEC — validate an agents spec
# (KEY=COUNT[:MODEL][#ROLE],...; empty means the default ensemble) and print
# one "KEY<TAB>COUNT<TAB>MODEL<TAB>ROLE" line per entry in spec order, COUNT
# canonical, ROLE empty when the entry names none. A key may repeat with a
# different model (NTM accumulates repeated agent flags); the same key and
# model twice is refused, whatever their roles, because NTM could not tell the
# panes apart. ROLE must name assets/personas/ROLE.md of this plugin (or
# compile through ntm_personas.py for Stage-1 #REF+REF / qualified refs).
# Invalid specs exit 1 with the Python helper's messages.
ntm_swarm_state::agents_spec_entries() {
  local spec="${1-}"
  local rest item key value count model role known seen=$'\n' rows=""
  local key_has_empty=$'\n' key_has_explicit=$'\n' key_first_role=$'\n'
  if [[ -z "${spec}" ]]; then
    spec="${NTM_SWARM_STATE_DEFAULT_AGENTS_SPEC}"
  fi
  if ntm_swarm_state::_is_stage1_spec "${spec}"; then
    ntm_swarm_state::_require_personas_py
    local entries_json repo_root="${NTM_SWARM_REPO_ROOT:-${PWD}}"
    local -a py_args=(
      compile
      --output-mode entries
      --spec "${spec}"
      --plugin-personas-dir "${NTM_SWARM_STATE_PERSONA_DIR}"
      --repo-root "${repo_root}"
    )
    if [[ "${NTM_SWARM_ALLOW_PROJECT_PERSONAS:-0}" == "1" ]]; then
      py_args+=(--allow-project-personas)
    fi
    # RUNTIME_COMMAND_ALLOW: python3
    entries_json="$(python3 -B "${NTM_SWARM_STATE_PERSONAS_PY}" "${py_args[@]}")" || exit "$?"
    jq -r '.[] | "\(.key)\t\(.count)\t\(.model)\t\(.role)"' <<<"${entries_json}"
    return 0
  fi
  rest="${spec}"
  while :; do
    item="${rest%%,*}"
    item="${item#"${item%%[![:space:]]*}"}"
    item="${item%"${item##*[![:space:]]}"}"
    key="${item%%=*}"
    known=0
    for value in ${NTM_SWARM_STATE_AGENT_KEYS}; do
      if [[ "${key}" == "${value}" ]]; then
        known=1
      fi
    done
    if [[ "${item}" != *=* ]] || ((known == 0)); then
      ntm_swarm_state::die 1 "agents spec entry must be KEY=COUNT[:MODEL] with KEY in cc, cod, agy, agyx, cop"
    fi
    value="${item#*=}"
    role=""
    if [[ "${value}" == *#* ]]; then
      role="${value#*#}"
      value="${value%%#*}"
      if [[ "${role}" == "none" ]]; then
        ntm_swarm_state::die 1 "agents spec role none is reserved"
      fi
      if [[ ! "${role}" =~ ${NTM_SWARM_STATE_ROLE_RE} ]]; then
        ntm_swarm_state::die 1 "agents spec role for ${key} must match ${NTM_SWARM_STATE_ROLE_RE}"
      fi
      if [[ ! -f "${NTM_SWARM_STATE_PERSONA_DIR}/${role}.md" || -L "${NTM_SWARM_STATE_PERSONA_DIR}/${role}.md" ]] \
        || (($(LC_ALL=C wc -c <"${NTM_SWARM_STATE_PERSONA_DIR}/${role}.md") > 4096)); then
        ntm_swarm_state::die 1 "agents spec role ${role} has no persona file (assets/personas/${role}.md, a regular file of at most 4096 bytes)"
      fi
    fi
    count="${value%%:*}"
    model=""
    if [[ "${value}" == *:* ]]; then
      model="${value#*:}"
    fi
    if [[ "${seen}" == *$'\n'"${key}"$'\t'"${model%%@*}"$'\n'* ]]; then
      if [[ -n "${model}" ]]; then
        ntm_swarm_state::die 1 "agents spec repeats ${key} with model ${model}"
      fi
      ntm_swarm_state::die 1 "agents spec repeats ${key}"
    fi
    if [[ ! "${count}" =~ ^[0-9]+$ ]]; then
      ntm_swarm_state::die 1 "agents spec count for ${key} must be 1-4"
    fi
    while [[ "${count}" == 0?* ]]; do
      count="${count#0}"
    done
    if [[ ! "${count}" =~ ^[1-4]$ ]]; then
      ntm_swarm_state::die 1 "agents spec count for ${key} must be 1-4"
    fi
    if [[ -n "${model}" && "${key}" == agy ]]; then
      ntm_swarm_state::die 1 "agy model is pinned by NTM; omit the model"
    fi
    if [[ -n "${model}" && ! "${model}" =~ ${NTM_SWARM_STATE_MODEL_RE} ]]; then
      ntm_swarm_state::die 1 "agents spec model for ${key} has invalid characters"
    fi
    if [[ -z "${model}" ]]; then
      key_has_empty+="${key}"$'\n'
    else
      key_has_explicit+="${key}"$'\n'
    fi
    if [[ "${key_first_role}" != *$'\n'"${key}:"* ]]; then
      key_first_role+="${key}:${role}"$'\n'
    elif [[ "${key_first_role}" != *$'\n'"${key}:${role}"$'\n'* ]]; then
      key_first_role+="${key}:DIFF"$'\n'
    fi
    if [[ "${key_has_empty}" == *$'\n'"${key}"$'\n'* && "${key_has_explicit}" == *$'\n'"${key}"$'\n'* && "${key_first_role}" == *$'\n'"${key}:DIFF"$'\n'* ]]; then
      ntm_swarm_state::die 1 "cannot mix default-model and explicit-model entries on '${key}' with different personas"
    fi
    rows+="${key}"$'\t'"${count}"$'\t'"${model}"$'\t'"${role}"$'\n'
    seen+="${key}"$'\t'"${model%%@*}"$'\n'
    if [[ "${rest}" != *,* ]]; then
      break
    fi
    rest="${rest#*,}"
  done
  printf '%s' "${rows}"
}

# ntm_swarm_state::canonical_agents_spec SPEC — the validated spec as
# "KEY=COUNT[:MODEL][#ROLE],..." (what init stores in agents_spec).
ntm_swarm_state::canonical_agents_spec() {
  if ntm_swarm_state::_is_stage1_spec "${1-}"; then
    ntm_swarm_state::_require_personas_py
    local repo_root="${NTM_SWARM_REPO_ROOT:-${PWD}}"
    local -a py_args=(
      compile
      --output-mode canonical-spec
      --spec "${1-}"
      --plugin-personas-dir "${NTM_SWARM_STATE_PERSONA_DIR}"
      --repo-root "${repo_root}"
    )
    if [[ "${NTM_SWARM_ALLOW_PROJECT_PERSONAS:-0}" == "1" ]]; then
      py_args+=(--allow-project-personas)
    fi
    # RUNTIME_COMMAND_ALLOW: python3
    python3 -B "${NTM_SWARM_STATE_PERSONAS_PY}" "${py_args[@]}" || exit "$?"
    return 0
  fi
  local entries line key count model role out=""
  entries="$(ntm_swarm_state::agents_spec_entries "${1-}")" || exit "$?"
  while IFS= read -r line; do
    # Split by hand: read with a tab IFS would merge an empty model field.
    key="${line%%$'\t'*}" line="${line#*$'\t'}"
    count="${line%%$'\t'*}" line="${line#*$'\t'}"
    model="${line%%$'\t'*}" role="${line#*$'\t'}"
    out+="${out:+,}${key}=${count}${model:+:${model}}${role:+#${role}}"
  done <<EOF
${entries}
EOF
  printf '%s\n' "${out}"
}

# ---------------------------------------------------------------------------
# Identity table and encoding
# ---------------------------------------------------------------------------

# ntm_swarm_state::identity_table — print agent_identity::table (TSV rows
# "cli<TAB>CLI<TAB>MODEL<TAB>ROLE" and "alias<TAB>ALIAS<TAB>CLI").
ntm_swarm_state::identity_table() {
  if ! declare -F agent_identity::table >/dev/null 2>&1; then
    # shellcheck source=plugins/artagon-ntm-swarm/scripts/lib/agent_identity.sh
    source "${NTM_SWARM_STATE_LIB_DIR}/agent_identity.sh" || return 1
  fi
  agent_identity::table
}

# ntm_swarm_state::table_json TABLE_TSV — print a --table argument as JSON
# {"clis": {CLI: [MODEL, ROLE]}, "aliases": {ALIAS: CLI}}; exit 1 when it has
# no cli row ("identity table is empty").
ntm_swarm_state::table_json() {
  local out
  # shellcheck disable=SC2016  # jq program, not a shell expansion.
  out="$(jq -rn --arg text "${1-}" "${NTM_SWARM_STATE_JQ_LIB}"'
    $text | parse_table | if (.clis | length) == 0 then "EMPTY" else tojson end')" \
    || ntm_swarm_state::die 1 "identity table could not be parsed"
  if [[ "${out}" == EMPTY ]]; then
    ntm_swarm_state::die 1 "identity table is empty"
  fi
  printf '%s\n' "${out}"
}

# ntm_swarm_state::slugify PART — replace each character outside
# [A-Za-z0-9._-] with "-" and squeeze "-" runs (agent_identity's slug rule).
ntm_swarm_state::slugify() {
  jq -rn --arg part "${1-}" "${NTM_SWARM_STATE_JQ_LIB}"' $part | slugify'
}

# ntm_swarm_state::encode_identity CLI MODEL ROLE — print the URN
# agent://CLI/MODEL/ROLE on line 1 and the slug CLI--MODEL--ROLE on line 2.
ntm_swarm_state::encode_identity() {
  jq -rn --arg cli "${1-}" --arg model "${2-}" --arg role "${3-}" "${NTM_SWARM_STATE_JQ_LIB}"'
    encode_identity($cli; $model; $role) | .urn, .slug'
}

# ---------------------------------------------------------------------------
# Locks
# ---------------------------------------------------------------------------

# ntm_swarm_state::_proc_stamp PID — set _NTM_SWARM_STATE_STAMP to the start
# time ps reports for PID ("" when unknown). The value for this process is
# cached, so a command pays for one ps.
ntm_swarm_state::_proc_stamp() {
  local pid="${1-}" stamp=""
  if [[ -n "${pid}" && "${_NTM_SWARM_STATE_STAMP_CACHE%%$'\t'*}" == "${pid}" ]]; then
    _NTM_SWARM_STATE_STAMP="${_NTM_SWARM_STATE_STAMP_CACHE#*$'\t'}"
    return 0
  fi
  stamp="$(LC_ALL=C ps -o lstart= -p "${pid}" 2>/dev/null)" || stamp=""
  stamp="${stamp#"${stamp%%[![:space:]]*}"}"
  _NTM_SWARM_STATE_STAMP="${stamp%"${stamp##*[![:space:]]}"}"
}

# ntm_swarm_state::pid_alive PID — succeed when process PID exists (also when
# it belongs to another user, which kill -0 reports as a failure).
ntm_swarm_state::pid_alive() {
  local pid="${1-}"
  if [[ ! "${pid}" =~ ^[1-9][0-9]{0,9}$ ]]; then
    return 1
  fi
  if kill -0 "${pid}" 2>/dev/null; then
    return 0
  fi
  ps -p "${pid}" >/dev/null 2>&1
}

# ntm_swarm_state::_sleep_poll — wait one lock poll interval (bypasses any
# test stub named sleep on PATH).
ntm_swarm_state::_sleep_poll() {
  if [[ -x /bin/sleep ]]; then
    /bin/sleep "${NTM_SWARM_STATE_LOCK_POLL_SECONDS}"
  else
    command sleep "${NTM_SWARM_STATE_LOCK_POLL_SECONDS}"
  fi
}

# ntm_swarm_state::_read_owner FILE — set _NTM_SWARM_STATE_OWNER_PID and
# _NTM_SWARM_STATE_OWNER_STAMP from a pid file ("" when it is missing).
ntm_swarm_state::_read_owner() {
  _NTM_SWARM_STATE_OWNER_PID=""
  _NTM_SWARM_STATE_OWNER_STAMP=""
  {
    IFS= read -r _NTM_SWARM_STATE_OWNER_PID || true
    IFS= read -r _NTM_SWARM_STATE_OWNER_STAMP || true
  } 2>/dev/null <"${1-}" || true
}

# ntm_swarm_state::_write_owner FILE PID STAMP — create FILE exclusively
# (noclobber is O_EXCL) with the owner record.
ntm_swarm_state::_write_owner() {
  local file="$1" pid="$2" stamp="$3"
  local rc=0 set_noclobber=0
  case "$-" in
    *C*) ;;
    *)
      set_noclobber=1
      set -C
      ;;
  esac
  { printf '%s\n%s\n' "${pid}" "${stamp}" >"${file}"; } 2>/dev/null || rc=$?
  if ((set_noclobber == 1)); then
    set +C
  fi
  return "${rc}"
}

# ntm_swarm_state::_self_pid — resolve the current shell or subshell PID on
# Bash 3.2+ into _NTM_SWARM_STATE_SELF_PID without relying on BASHPID alone.
_NTM_SWARM_STATE_SELF_PID=""
ntm_swarm_state::_self_pid() {
  if ((BASH_VERSINFO[0] >= 4)) && [[ -n "${BASHPID:-}" ]]; then
    _NTM_SWARM_STATE_SELF_PID="${BASHPID}"
  else
    # shellcheck disable=SC2016
    _NTM_SWARM_STATE_SELF_PID="$(exec bash -c 'printf "%s\n" "$PPID"')"
  fi
}

# ntm_swarm_state::_break_lock LOCK_DIR SEEN_PID SEEN_STAMP — remove a stale
# lock whose pid file still holds what the caller saw. The pid file is
# renamed first (only one breaker can win the rename); a record that changed
# meanwhile belongs to a live owner and is put back.
ntm_swarm_state::_break_lock() {
  local lock_dir="$1" seen_pid="$2" seen_stamp="$3"
  local moved
  ntm_swarm_state::_self_pid
  moved="${lock_dir}/pid.stale.${_NTM_SWARM_STATE_SELF_PID}"
  if mv -f -- "${lock_dir}/pid" "${moved}" 2>/dev/null; then
    ntm_swarm_state::_read_owner "${moved}"
    if [[ "${_NTM_SWARM_STATE_OWNER_PID}" != "${seen_pid}" \
      || "${_NTM_SWARM_STATE_OWNER_STAMP}" != "${seen_stamp}" ]]; then
      mv -f -- "${moved}" "${lock_dir}/pid" 2>/dev/null || rm -f -- "${moved}"
      return 0
    fi
    rm -f -- "${moved}"
  fi
  rmdir -- "${lock_dir}" 2>/dev/null || true
}

# ntm_swarm_state::lock PATH SUFFIX — take the exclusive lock PATH+SUFFIX
# (SUFFIX .lock for short record writes, .lifecycle for Agent Mail side
# effects; take .lifecycle first). Creates PATH's directory (0700) and refuses
# (exit 3) when it or its parent is a symlink, as the Python helper does.
# Waits until the holder releases it or is gone; NTM_SWARM_STATE_LOCK_WAIT
# (seconds, default 0 = forever) bounds the wait (exit 1 on timeout).
ntm_swarm_state::lock() {
  local path="${1-}" suffix="${2-}"
  local parent grand dir lock_dir owner stamp held pid pid_stamp
  local orphan_since=-1 next_stamp_check=0 deadline=0 vanished=0 write_failures=0
  local wait_limit="${NTM_SWARM_STATE_LOCK_WAIT:-0}"
  if [[ -z "${path}" || -z "${suffix}" ]]; then
    ntm_swarm_state::die 1 "lock needs a path and a suffix"
  fi
  ntm_swarm_state::_parent "${path}"
  parent="${_NTM_SWARM_STATE_PARENT}"
  # shellcheck disable=SC2174  # Like Path.mkdir(mode=0o700, parents=True): the leaf gets 0700.
  if [[ ! -d "${parent}" ]] && ! mkdir -p -m 700 -- "${parent}" 2>/dev/null; then
    ntm_swarm_state::die 1 "cannot create the ownership directory $(ntm_swarm_state::_basename "${parent}")"
  fi
  ntm_swarm_state::_parent "${parent}"
  grand="${_NTM_SWARM_STATE_PARENT}"
  for dir in "${parent}" "${grand}"; do
    if [[ -L "${dir}" ]]; then
      ntm_swarm_state::die 3 "ownership directory $(ntm_swarm_state::_basename "${dir}") is a symlink; refusing"
    fi
  done
  lock_dir="${path}${suffix}"
  for held in ${_NTM_SWARM_STATE_HELD_LOCKS[@]+"${_NTM_SWARM_STATE_HELD_LOCKS[@]}"}; do
    if [[ "${held}" == "${lock_dir}" ]]; then
      ntm_swarm_state::die 1 "lock $(ntm_swarm_state::_basename "${lock_dir}") is already held by this process"
    fi
  done
  ntm_swarm_state::_self_pid
  owner="${_NTM_SWARM_STATE_SELF_PID}"
  ntm_swarm_state::_proc_stamp "${owner}"
  stamp="${_NTM_SWARM_STATE_STAMP}"
  _NTM_SWARM_STATE_STAMP_CACHE="${owner}"$'\t'"${stamp}"
  if [[ ! "${wait_limit}" =~ ^[0-9]+$ ]]; then
    wait_limit=0
  fi
  if ((wait_limit > 0)); then
    deadline=$((SECONDS + wait_limit))
  fi
  while :; do
    if mkdir -m 700 -- "${lock_dir}" 2>/dev/null; then
      if ntm_swarm_state::_write_owner "${lock_dir}/pid" "${owner}" "${stamp}"; then
        _NTM_SWARM_STATE_HELD_LOCKS+=("${lock_dir}")
        return 0
      fi
      # Another process owns this directory now (an orphan break removed
      # ours first), or the disk refused the write.
      write_failures=$((write_failures + 1))
      if ((write_failures >= 20)); then
        ntm_swarm_state::die 1 "cannot write the owner of lock $(ntm_swarm_state::_basename "${lock_dir}")"
      fi
      continue
    fi
    if [[ -L "${lock_dir}" ]] || { [[ -e "${lock_dir}" ]] && [[ ! -d "${lock_dir}" ]]; }; then
      if [[ ! -L "${lock_dir}" && -f "${lock_dir}" && ! -s "${lock_dir}" ]]; then
        # An empty regular file is the flock file of the former Python helper.
        rm -f -- "${lock_dir}"
        continue
      fi
      ntm_swarm_state::die 1 "lock $(ntm_swarm_state::_basename "${lock_dir}") is not a directory; refusing"
    fi
    if [[ ! -e "${lock_dir}" ]]; then
      # Released between mkdir and this check, or mkdir cannot work here.
      vanished=$((vanished + 1))
      if ((vanished >= 200)); then
        ntm_swarm_state::die 1 "cannot create lock $(ntm_swarm_state::_basename "${lock_dir}")"
      fi
      continue
    fi
    ntm_swarm_state::_read_owner "${lock_dir}/pid"
    pid="${_NTM_SWARM_STATE_OWNER_PID}"
    pid_stamp="${_NTM_SWARM_STATE_OWNER_STAMP}"
    if [[ ! "${pid}" =~ ^[1-9][0-9]{0,9}$ ]]; then
      # No owner yet (it is being written) or an owner that died first.
      if ((orphan_since < 0)); then
        orphan_since=${SECONDS}
      elif ((SECONDS - orphan_since >= NTM_SWARM_STATE_LOCK_ORPHAN_GRACE)); then
        ntm_swarm_state::_break_lock "${lock_dir}" "${pid}" "${pid_stamp}"
        orphan_since=-1
        continue
      fi
    else
      orphan_since=-1
      if ! ntm_swarm_state::pid_alive "${pid}"; then
        ntm_swarm_state::_break_lock "${lock_dir}" "${pid}" "${pid_stamp}"
        continue
      fi
      if [[ -n "${pid_stamp}" && "${pid}" != "${owner}" ]] && ((SECONDS >= next_stamp_check)); then
        next_stamp_check=$((SECONDS + 1))
        ntm_swarm_state::_proc_stamp "${pid}"
        if [[ -n "${_NTM_SWARM_STATE_STAMP}" && "${_NTM_SWARM_STATE_STAMP}" != "${pid_stamp}" ]]; then
          # The pid was reused by a different process: the holder is gone.
          ntm_swarm_state::_break_lock "${lock_dir}" "${pid}" "${pid_stamp}"
          continue
        fi
      fi
    fi
    if ((deadline > 0 && SECONDS >= deadline)); then
      ntm_swarm_state::die 1 "timed out after ${wait_limit}s waiting for lock $(ntm_swarm_state::_basename "${lock_dir}")"
    fi
    ntm_swarm_state::_sleep_poll
  done
}

# ntm_swarm_state::_unlock_dir LOCK_DIR — release LOCK_DIR if this process owns it.
ntm_swarm_state::_unlock_dir() {
  local lock_dir="${1-}" held
  local kept=()
  ntm_swarm_state::_read_owner "${lock_dir}/pid"
  ntm_swarm_state::_self_pid
  if [[ "${_NTM_SWARM_STATE_OWNER_PID}" == "${_NTM_SWARM_STATE_SELF_PID}" ]]; then
    # A breaker never touches a live owner's lock, so only our pid file is in it.
    rm -rf -- "${lock_dir}"
  fi
  for held in ${_NTM_SWARM_STATE_HELD_LOCKS[@]+"${_NTM_SWARM_STATE_HELD_LOCKS[@]}"}; do
    if [[ "${held}" != "${lock_dir}" ]]; then
      kept+=("${held}")
    fi
  done
  _NTM_SWARM_STATE_HELD_LOCKS=(${kept[@]+"${kept[@]}"})
}

# ntm_swarm_state::unlock PATH SUFFIX — release a lock taken with lock.
ntm_swarm_state::unlock() {
  ntm_swarm_state::_unlock_dir "${1-}${2-}"
}

# ntm_swarm_state::release_held_locks — release every held lock, newest first.
ntm_swarm_state::release_held_locks() {
  local count
  count=${#_NTM_SWARM_STATE_HELD_LOCKS[@]}
  while ((count > 0)); do
    ntm_swarm_state::_unlock_dir "${_NTM_SWARM_STATE_HELD_LOCKS[count - 1]}"
    count=${#_NTM_SWARM_STATE_HELD_LOCKS[@]}
  done
}

# ---------------------------------------------------------------------------
# Ownership records
# ---------------------------------------------------------------------------

# ntm_swarm_state::load_record_var PATH — set _NTM_SWARM_STATE_RECORD to the
# record as one compact JSON line (no fork for the caller). Exit 3 when it is
# missing or has another schema, 1 when it is not valid JSON.
ntm_swarm_state::load_record_var() {
  local path="${1-}" out=""
  if [[ ! -e "${path}" ]]; then
    ntm_swarm_state::die 3 "no ownership record for this session"
  fi
  # shellcheck disable=SC2016  # jq program, not a shell expansion.
  if [[ -d "${path}" ]] || ! out="$(jq -r -s --arg schema "${NTM_SWARM_STATE_SCHEMA}" '
      if length != 1 then "INVALID"
      elif (.[0] | type) == "object" and .[0].schema == $schema then .[0] | tojson
      else "SCHEMA" end' 2>/dev/null <"${path}")"; then
    ntm_swarm_state::die 1 "ownership record is not valid JSON"
  fi
  case "${out}" in
    "{"*) _NTM_SWARM_STATE_RECORD="${out}" ;;
    SCHEMA) ntm_swarm_state::die 3 "ownership record has an unknown schema" ;;
    *) ntm_swarm_state::die 1 "ownership record is not valid JSON" ;;
  esac
}

# ntm_swarm_state::load_record PATH — print the record as one compact JSON
# line. Exit 3 when it is missing or has another schema, 1 when it is not
# valid JSON.
ntm_swarm_state::load_record() {
  ntm_swarm_state::load_record_var "${1-}"
  printf '%s\n' "${_NTM_SWARM_STATE_RECORD}"
}

# ntm_swarm_state::write_record PATH — write the JSON object on stdin to PATH
# as json.dump(indent=2, sort_keys=True) does (jq -S -a --indent 2): a 0600
# temp file created exclusively in the same directory, then mv. Creates the
# directory (0700). Runs in a subshell, so its umask stays local.
ntm_swarm_state::write_record() (
  local path="${1-}" dir tmp attempts=0 self_pid
  if [[ -z "${path}" ]]; then
    ntm_swarm_state::die 1 "write_record needs a path"
  fi
  ntm_swarm_state::_parent "${path}"
  dir="${_NTM_SWARM_STATE_PARENT}"
  # shellcheck disable=SC2174  # Like Path.mkdir(mode=0o700, parents=True): the leaf gets 0700.
  if [[ ! -d "${dir}" ]] && ! mkdir -p -m 700 -- "${dir}" 2>/dev/null; then
    ntm_swarm_state::die 1 "cannot create the ownership directory $(ntm_swarm_state::_basename "${dir}")"
  fi
  if [[ -d "${path}" ]]; then
    ntm_swarm_state::die 1 "ownership record path is a directory; refusing"
  fi
  ntm_swarm_state::_self_pid
  self_pid="${_NTM_SWARM_STATE_SELF_PID}"
  umask 077
  set -C
  while :; do
    tmp="${dir}/.ownership.${self_pid}.${RANDOM}${RANDOM}"
    if { : >"${tmp}"; } 2>/dev/null; then
      break
    fi
    attempts=$((attempts + 1))
    if ((attempts >= 20)); then
      ntm_swarm_state::die 1 "cannot create a temporary ownership record"
    fi
  done
  set +C
  if ! jq -S -a --indent 2 -s \
    'if length == 1 and (.[0] | type) == "object" then .[0] else error("not one JSON object") end' \
    >"${tmp}" 2>/dev/null; then
    rm -f -- "${tmp}"
    ntm_swarm_state::die 1 "refusing to write an ownership record that is not one JSON object"
  fi
  if ! mv -f -- "${tmp}" "${path}"; then
    rm -f -- "${tmp}"
    ntm_swarm_state::die 1 "cannot replace the ownership record"
  fi
)

# ntm_swarm_state::resolve_agent_json RECORD_JSON ID [TABLE_TSV] — print the
# one agent ID names (slot, pane id, or mail name first; then type, slug, URN,
# or CLI alias through TABLE_TSV) as compact JSON. Exit 4 unknown, 5 ambiguous.
ntm_swarm_state::resolve_agent_json() {
  local record="${1-}" identifier="${2-}" table="${3-}" table_json=null out code
  if [[ -n "${table}" ]]; then
    table_json="$(ntm_swarm_state::table_json "${table}")" || exit "$?"
  fi
  out="$(ntm_swarm_state::_resolve_raw "${record}" "${identifier}" "${table_json}")" \
    || ntm_swarm_state::die 1 "cannot resolve the agent identifier"
  code="${out%%$'\n'*}"
  if [[ "${code}" != 0 ]]; then
    ntm_swarm_state::die "${code}" "${out#*$'\n'}"
  fi
  printf '%s\n' "${out#*$'\n'}"
}

# ntm_swarm_state::_resolve_raw RECORD_JSON ID TABLE_JSON — print the exit
# code on line 1 and the agent JSON (code 0) or the error message on line 2.
ntm_swarm_state::_resolve_raw() {
  # shellcheck disable=SC2016  # jq program, not a shell expansion.
  printf '%s\n' "${1-}" | jq -r --arg id "${2-}" --argjson table "${3:-null}" "${NTM_SWARM_STATE_JQ_LIB}"'
    resolve_agent($id; $table)
    | if .code == 0 then "0", (.agent | tojson) else (.code | tostring), (.message | tostring) end'
}

# ntm_swarm_state::resolve_agent RECORD_FILE ID [TABLE_TSV] — load RECORD_FILE
# and resolve ID in it (see resolve_agent_json).
ntm_swarm_state::resolve_agent() {
  ntm_swarm_state::load_record_var "${1-}"
  ntm_swarm_state::resolve_agent_json "${_NTM_SWARM_STATE_RECORD}" "${2-}" "${3-}"
}

# ---------------------------------------------------------------------------
# Dispatcher
# ---------------------------------------------------------------------------

# ntm_swarm_state::_commands — print the available subcommands, sorted.
ntm_swarm_state::_commands() {
  local line name
  while IFS= read -r line; do
    name="${line##* }"
    case "${name}" in
      ntm_swarm_state::cmd_*)
        name="${name#ntm_swarm_state::cmd_}"
        printf '%s\n' "${name//_/-}"
        ;;
    esac
  done <<EOF
$(declare -F)
EOF
}

# ntm_swarm_state::usage — print the top-level usage.
ntm_swarm_state::usage() {
  local commands
  commands="$(ntm_swarm_state::_commands | LC_ALL=C sort | tr '\n' ' ')"
  printf 'usage: ntm_swarm_state.sh SUBCOMMAND [ARGS]\nsubcommands: %s\n' "${commands% }"
}

# ntm_swarm_state::main SUBCOMMAND [ARGS] — run one subcommand.
ntm_swarm_state::main() {
  local command="${1-}" fn
  if (($# == 0)); then
    ntm_swarm_state::usage >&2
    ntm_swarm_state::eprint "error: a subcommand is required"
    return 2
  fi
  shift
  case "${command}" in
    -h | --help)
      ntm_swarm_state::usage
      return 0
      ;;
  esac
  if ! command -v jq >/dev/null 2>&1; then
    ntm_swarm_state::eprint "error: jq is required"
    return 1
  fi
  fn="ntm_swarm_state::cmd_${command//-/_}"
  if [[ ! "${command}" =~ ^[a-z][a-z0-9-]*$ ]] || ! declare -F "${fn}" >/dev/null 2>&1; then
    ntm_swarm_state::usage >&2
    ntm_swarm_state::eprint "error: invalid choice: '$(ntm_swarm_state::sanitize "${command}" 64)'"
    return 2
  fi
  NTM_SWARM_STATE_COMMAND="${command}"
  "ntm_swarm_state::cmd_${command//-/_}" "$@"
}

# ntm_swarm_state::_on_exit — EXIT trap of the executable: release locks.
ntm_swarm_state::_on_exit() {
  ntm_swarm_state::release_held_locks
}

for _ntm_swarm_state_part in record config mail; do
  if [[ -f "${NTM_SWARM_STATE_LIB_DIR}/ntm_swarm_state_${_ntm_swarm_state_part}.sh" ]]; then
    # shellcheck source=/dev/null
    if ! source "${NTM_SWARM_STATE_LIB_DIR}/ntm_swarm_state_${_ntm_swarm_state_part}.sh"; then
      printf 'ntm_swarm: error: cannot load ntm_swarm_state_%s.sh\n' "${_ntm_swarm_state_part}" >&2
      unset _ntm_swarm_state_part
      # shellcheck disable=SC2317  # exit runs when the file is executed, not sourced.
      return 1 2>/dev/null || exit 1
    fi
  fi
done
unset _ntm_swarm_state_part

if [[ "${BASH_SOURCE[0]:-}" == "${0}" ]]; then
  set -euo pipefail
  trap 'ntm_swarm_state::_on_exit' EXIT
  trap 'exit 130' INT
  trap 'exit 143' TERM
  ntm_swarm_state::main "$@"
  exit "$?"
fi
