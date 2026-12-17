#!/usr/bin/env bash
# scripts/lib/agent_identity.sh — structural agent identity labels and the
# agent CLI catalog.
#
# Identities have the form agent://<cli>/<model>/<role> plus a slug
# <cli>--<model>--<role>. They are labels, not authentication.
# This file is the single source of the CLI alias, default model, and default
# role tables; agent_identity::table exports them for ntm_swarm_state.sh.
# The CLI catalog records, per CLI version, the top-level flags, the
# permission-mode flags, and the model IDs (see "CLI catalog" below).
# JSON work uses jq. Bash 3.2+ compatible. Source this file; it does not
# change shell options.

if [[ "${BASH_SOURCE[0]:-}" == "${0}" ]]; then
  printf 'agent_identity.sh: source this file, do not execute\n' >&2
  exit 64
fi

if [[ "${AGENT_IDENTITY_LIB_LOADED:-}" == "1" ]] \
  && declare -F agent_identity::encode_urn >/dev/null 2>&1; then
  return 0
fi
readonly AGENT_IDENTITY_LIB_LOADED=1
readonly AGENT_IDENTITY_CLIS="claude-code codex-cli antigravity copilot-cli grok-cli kimi"
readonly AGENT_IDENTITY_ALIASES="claude cc claude-code codex cod codex-cli agy agyx antigravity gemini copilot cop copilot-cli grok grok-cli kimi km"
readonly AGENT_IDENTITY_MODEL_RE='^[A-Za-z0-9._@:-]{1,64}$'
readonly AGENT_IDENTITY_CATALOG_SCHEMA='artagon/agent-cli-catalog/v1'
# The CLIs that the catalog records. Copilot and Kimi are not recorded.
readonly AGENT_IDENTITY_CATALOG_CLIS="claude-code codex-cli antigravity grok-cli"
# agent_identity::catalog_check exit code when the catalog is out of date.
readonly AGENT_IDENTITY_EX_DRIFT=3
_agent_identity_lib_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)" || return 1
readonly AGENT_IDENTITY_MODE_SCRIPT="${_agent_identity_lib_dir%/*}/ntm-agent-mode.sh"
readonly AGENT_IDENTITY_NATIVE_ASSETS="${_agent_identity_lib_dir%/scripts/lib}/assets/native-agents"
unset _agent_identity_lib_dir

# agent_identity::normalize_cli — map an alias to its canonical CLI name.
agent_identity::normalize_cli() {
  local raw="${1:-}"
  local lowered
  lowered="$(printf '%s' "${raw}" | tr '[:upper:]' '[:lower:]')"
  case "${lowered}" in
    claude | claude-code | cc) printf 'claude-code\n' ;;
    codex | codex-cli | cod) printf 'codex-cli\n' ;;
    agy | agyx | antigravity | gemini) printf 'antigravity\n' ;;
    copilot | copilot-cli | cop) printf 'copilot-cli\n' ;;
    grok | grok-cli) printf 'grok-cli\n' ;;
    kimi | km) printf 'kimi\n' ;;
    *) printf '%s\n' "${raw}" ;;
  esac
}

# agent_identity::default_model — model label for a CLI.
# Returns AGENT_IDENTITY_MODEL_<CLI> (for example AGENT_IDENTITY_MODEL_CODEX_CLI)
# when set to a safe value; otherwise "default", meaning the CLI's own
# configured model. It never claims a specific model it has not been told.
agent_identity::default_model() {
  local cli_norm key value
  cli_norm="$(agent_identity::normalize_cli "${1:-}")"
  key="AGENT_IDENTITY_MODEL_$(printf '%s' "${cli_norm}" | tr '[:lower:]-' '[:upper:]_')"
  if [[ "${key}" =~ ^[A-Z0-9_]+$ ]]; then
    value="${!key:-}"
    if [[ -n "${value}" ]]; then
      if [[ "${value}" =~ ${AGENT_IDENTITY_MODEL_RE} ]]; then
        printf '%s\n' "${value}"
        return 0
      fi
      printf 'agent_identity: warning: ignoring unsafe %s\n' "${key}" >&2
    fi
  fi
  printf 'default\n'
}

# agent_identity::default_role — swarm role for a CLI.
agent_identity::default_role() {
  local cli_norm
  cli_norm="$(agent_identity::normalize_cli "${1:-}")"
  case "${cli_norm}" in
    claude-code) printf 'implementer\n' ;;
    codex-cli) printf 'test-engineer\n' ;;
    antigravity) printf 'adversarial-reviewer\n' ;;
    copilot-cli) printf 'reviewer\n' ;;
    grok-cli) printf 'stress-tester\n' ;;
    kimi) printf 'edge-prober\n' ;;
    *) printf 'participant\n' ;;
  esac
}

# agent_identity::table — TSV rows consumed by ntm_swarm_state.sh:
#   cli<TAB><cli><TAB><model><TAB><role>
#   alias<TAB><alias><TAB><cli>
agent_identity::table() {
  local cli alias_name
  for cli in ${AGENT_IDENTITY_CLIS}; do
    printf 'cli\t%s\t%s\t%s\n' "${cli}" \
      "$(agent_identity::default_model "${cli}")" "$(agent_identity::default_role "${cli}")"
  done
  for alias_name in ${AGENT_IDENTITY_ALIASES}; do
    printf 'alias\t%s\t%s\n' "${alias_name}" "$(agent_identity::normalize_cli "${alias_name}")"
  done
}

# agent_identity::_sanitize_slug_part — replace runs outside [A-Za-z0-9._-] with '-'.
agent_identity::_sanitize_slug_part() {
  printf '%s' "${1:-}" | LC_ALL=C tr -cs 'a-zA-Z0-9._-' '-'
}

# agent_identity::encode_urn — agent://<cli>/<model>/<role>.
agent_identity::encode_urn() {
  local cli_norm model role
  cli_norm="$(agent_identity::normalize_cli "${1:-}")"
  model="${2:-$(agent_identity::default_model "${cli_norm}")}"
  role="${3:-$(agent_identity::default_role "${cli_norm}")}"
  printf 'agent://%s/%s/%s\n' "${cli_norm}" "${model}" "${role}"
}

# agent_identity::encode_slug — <cli>--<model>--<role>, sanitized.
agent_identity::encode_slug() {
  local cli_norm model role
  cli_norm="$(agent_identity::normalize_cli "${1:-}")"
  model="${2:-$(agent_identity::default_model "${cli_norm}")}"
  role="${3:-$(agent_identity::default_role "${cli_norm}")}"
  printf '%s--%s--%s\n' \
    "$(agent_identity::_sanitize_slug_part "${cli_norm}")" \
    "$(agent_identity::_sanitize_slug_part "${model}")" \
    "$(agent_identity::_sanitize_slug_part "${role}")"
}

# agent_identity::format_task_description — "[<urn>] <summary>" for Agent Mail.
agent_identity::format_task_description() {
  local cli_norm model role summary urn
  cli_norm="$(agent_identity::normalize_cli "${1:-}")"
  model="${2:-$(agent_identity::default_model "${cli_norm}")}"
  role="${3:-$(agent_identity::default_role "${cli_norm}")}"
  summary="${4:-Swarm participant}"
  urn="$(agent_identity::encode_urn "${cli_norm}" "${model}" "${role}")"
  printf '[%s] %s\n' "${urn}" "${summary}"
}

# agent_identity::parse_task_description — JSON {valid, urn, cli, model, role, summary},
# or {valid: false, raw} when DESC holds no [agent://cli/model/role] label.
agent_identity::parse_task_description() {
  jq -nc --arg desc "${1:-}" '
    ([$desc | capture("\\[agent://(?<cli>[^/\\]]+)/(?<model>[^/\\]]+)/(?<role>[^\\]]+)\\](?:\\s*(?<summary>.*))?")]
      | .[0]) as $m
    | if $m then
        {valid: true, urn: "agent://\($m.cli)/\($m.model)/\($m.role)", cli: $m.cli, model: $m.model,
         role: $m.role, summary: (($m.summary // "") | sub("^\\s+"; "") | sub("\\s+$"; ""))}
      else {valid: false, raw: $desc} end'
}

# agent_identity::build_record — JSON identity record.
# Args: CLI [MODEL] [ROLE] [SLOT] [PANE_ID] [MAIL_NAME] [SESSION] [SUMMARY]
agent_identity::build_record() {
  local cli_norm model role urn slug task_desc slot="${4:-0}"
  cli_norm="$(agent_identity::normalize_cli "${1:-}")"
  model="${2:-$(agent_identity::default_model "${cli_norm}")}"
  role="${3:-$(agent_identity::default_role "${cli_norm}")}"
  if [[ ! "${slot}" =~ ^[0-9]+$ ]]; then
    printf 'agent_identity: error: slot must be a non-negative integer\n' >&2
    return 64
  fi
  urn="$(agent_identity::encode_urn "${cli_norm}" "${model}" "${role}")"
  slug="$(agent_identity::encode_slug "${cli_norm}" "${model}" "${role}")"
  task_desc="$(agent_identity::format_task_description "${cli_norm}" "${model}" "${role}" "${8:-Swarm agent}")"
  jq -n --arg urn "${urn}" --arg slug "${slug}" --arg cli "${cli_norm}" --arg model "${model}" \
    --arg role "${role}" --arg slot "${slot}" --arg pane_id "${5:-}" --arg mail_name "${6:-}" \
    --arg session "${7:-}" --arg task_description "${task_desc}" \
    --arg encoded_at "$(date -u +%Y-%m-%dT%H:%M:%SZ)" \
    '{urn: $urn, slug: $slug, cli: $cli, model: $model, role: $role, slot: ($slot | tonumber),
      pane_id: $pane_id, mail_name: $mail_name, session: $session,
      task_description: $task_description, encoded_at: $encoded_at}'
}

# agent_identity::validate — succeed when JSON holds a complete identity record.
agent_identity::validate() {
  local verdict
  verdict="$(jq -r '
    def blank: . == null or . == false or . == "" or . == 0 or . == [] or . == {};
    if type != "object" then "identity must be a JSON object"
    else ([("urn", "slug", "cli", "model", "role") as $key | select(.[$key] | blank) | $key]) as $missing
      | if ($missing | length) > 0 then "missing required identity fields: \($missing | join(", "))"
        elif ((.urn | tostring) | startswith("agent://") | not) then "urn must start with agent://"
        else "ok" end
    end' <<<"${1:-}" 2>/dev/null)" || verdict="invalid json"
  if [[ "${verdict}" != ok ]]; then
    printf 'error: %s\n' "${verdict}" >&2
    return 1
  fi
}

# --- CLI catalog ---------------------------------------------------------------
# The catalog records, for each catalog CLI and each version of it: the
# long flags in its top-level --help, the flags of each permission mode (from
# scripts/ntm-agent-mode.sh), the mode flags that --help does not list, and
# the model IDs. File: ~/.artagon/ntm/agent-cli-catalog.json (user scope) or
# <project root>/.artagon/ntm/agent-cli-catalog.json (project scope).
# Shape: {schema, clis: {CLI: {binary, mode_key, current_version,
#   versions: {VERSION: {flags, models, models_source, mode_flags,
#   missing_mode_tokens, recorded_on}}}}}

agent_identity::_err() {
  printf 'agent_identity: error: %s\n' "$*" >&2
}

agent_identity::_require_jq() {
  if ! command -v jq >/dev/null 2>&1; then
    agent_identity::_err 'jq is required for the CLI catalog'
    return 1
  fi
}

# agent_identity::_lines_json — print the lines on stdin as a JSON string array.
agent_identity::_lines_json() {
  jq -R . | jq -sc .
}

# agent_identity::catalog_cli — print the canonical name of a catalog CLI.
agent_identity::catalog_cli() {
  local cli_norm
  cli_norm="$(agent_identity::normalize_cli "${1:-}")"
  case " ${AGENT_IDENTITY_CATALOG_CLIS} " in
    *" ${cli_norm} "*)
      if [[ -n "${cli_norm}" ]]; then
        printf '%s\n' "${cli_norm}"
        return 0
      fi
      ;;
  esac
  agent_identity::_err "'${1:-}' is not a catalog CLI (use: ${AGENT_IDENTITY_CATALOG_CLIS})"
  return 64
}

# agent_identity::cli_binary — print the executable of a CLI.
agent_identity::cli_binary() {
  case "$(agent_identity::normalize_cli "${1:-}")" in
    claude-code) printf 'claude\n' ;;
    codex-cli) printf 'codex\n' ;;
    antigravity) printf 'agy\n' ;;
    copilot-cli) printf 'copilot\n' ;;
    grok-cli) printf 'grok\n' ;;
    kimi) printf 'kimi\n' ;;
    *) return 1 ;;
  esac
}

# agent_identity::mode_key — print the scripts/ntm-agent-mode.sh key of a CLI.
agent_identity::mode_key() {
  case "$(agent_identity::normalize_cli "${1:-}")" in
    claude-code) printf 'cc\n' ;;
    codex-cli) printf 'cod\n' ;;
    antigravity) printf 'agy\n' ;;
    copilot-cli) printf 'cop\n' ;;
    grok-cli) printf 'grok\n' ;;
    kimi) printf 'kimi\n' ;;
    *) return 1 ;;
  esac
}

# agent_identity::_installed_binary — print the binary of catalog CLI, or fail
# when it is not on PATH.
agent_identity::_installed_binary() {
  local cli bin
  cli="$(agent_identity::catalog_cli "${1:-}")" || return
  bin="$(agent_identity::cli_binary "${cli}")"
  if ! command -v "${bin}" >/dev/null 2>&1; then
    agent_identity::_err "${bin} is not on PATH"
    return 1
  fi
  printf '%s\n' "${bin}"
}

# agent_identity::cli_version — print the installed version of a CLI (the
# first line of `BINARY --version`).
agent_identity::cli_version() {
  local bin line=""
  bin="$(agent_identity::_installed_binary "${1:-}")" || return
  # RUNTIME_COMMAND_ALLOW: claude
  IFS= read -r line < <("${bin}" --version 2>/dev/null) || true
  if [[ -z "${line}" ]]; then
    agent_identity::_err "${bin} --version printed nothing"
    return 1
  fi
  printf '%s\n' "${line}"
}

# agent_identity::cli_flags — print each long flag in the CLI's top-level
# --help once, sorted. Subcommand flags are not included.
agent_identity::cli_flags() {
  local bin help
  bin="$(agent_identity::_installed_binary "${1:-}")" || return
  # RUNTIME_COMMAND_ALLOW: claude
  help="$("${bin}" --help 2>&1)" || true
  printf '%s\n' "${help}" | grep -oE -- '--[A-Za-z][A-Za-z0-9-]*' | LC_ALL=C sort -u || true
}

# agent_identity::models_source — print where the model IDs of a CLI come from.
agent_identity::models_source() {
  case "$(agent_identity::normalize_cli "${1:-}")" in
    claude-code) printf 'ntm config models.claude and models.default_claude\n' ;;
    codex-cli) printf '%s\n' 'CODEX_HOME/models_cache.json (.models[].slug)' ;;
    antigravity) printf 'agy models\n' ;;
    grok-cli) printf 'grok models\n' ;;
    *) return 1 ;;
  esac
}

# agent_identity::_models_raw — print the model IDs of catalog CLI, unsorted.
agent_identity::_models_raw() {
  local line cache id
  case "$1" in
    claude-code)
      # Claude Code has no model list; NTM's [models.claude] aliases name them.
      if ! command -v ntm >/dev/null 2>&1; then
        agent_identity::_err 'ntm is not on PATH; Claude model IDs come from its [models.claude] table'
        return 1
      fi
      ntm config get models.claude --json 2>/dev/null | jq -r '.value | objects | .[] | strings'
      ntm config get models.default_claude --json 2>/dev/null | jq -r '.value | strings | select(. != "")'
      ;;
    codex-cli)
      cache="${CODEX_HOME:-${HOME}/.codex}/models_cache.json"
      if [[ ! -r "${cache}" ]]; then
        agent_identity::_err "no Codex model cache at ${cache}; start codex once to fetch it"
        return 1
      fi
      jq -r '.models[]? | .slug | strings' "${cache}"
      ;;
    antigravity)
      # Rows are "ID<TAB>Display name"; the first line is a progress message.
      agy models 2>/dev/null | while IFS=$'\t' read -r id line; do
        [[ "${id}" =~ ^[A-Za-z0-9][A-Za-z0-9._-]*$ ]] && printf '%s\n' "${id}"
      done
      ;;
    grok-cli)
      # Rows are "  * ID (default)" or "  - ID".
      grok models 2>/dev/null | while IFS= read -r line; do
        if [[ "${line}" =~ ^[[:space:]]*[*-][[:space:]]+([A-Za-z0-9][A-Za-z0-9._-]*) ]]; then
          printf '%s\n' "${BASH_REMATCH[1]}"
        fi
      done
      ;;
  esac
}

# agent_identity::models — print the model IDs that a CLI offers now, sorted.
# Sources: agent_identity::models_source. Fails when none is found.
agent_identity::models() {
  local cli models
  cli="$(agent_identity::catalog_cli "${1:-}")" || return
  agent_identity::_require_jq || return 1
  if [[ "${cli}" == antigravity || "${cli}" == grok-cli ]]; then
    agent_identity::_installed_binary "${cli}" >/dev/null || return
  fi
  models="$(agent_identity::_models_raw "${cli}" | LC_ALL=C sort -u)" || return 1
  if [[ -z "${models}" ]]; then
    agent_identity::_err "no model IDs from $(agent_identity::models_source "${cli}")"
    return 1
  fi
  printf '%s\n' "${models}"
}

# agent_identity::mode_flags_json — print {"MODE": [FLAG...], ...} for a CLI,
# from `scripts/ntm-agent-mode.sh --table` (AGENT_IDENTITY_MODE_COMMAND
# overrides the script).
agent_identity::mode_flags_json() {
  local key table script="${AGENT_IDENTITY_MODE_COMMAND:-${AGENT_IDENTITY_MODE_SCRIPT}}"
  key="$(agent_identity::mode_key "${1:-}")" || return 64
  table="$(bash "${script}" --table "${key}")" || return 1
  jq -Rnc '[inputs | split("\t") | {(.[0]): (.[1] // "" | if . == "" then [] else split(" ") end)}] | add' \
    <<<"${table}"
}

# agent_identity::missing_mode_tokens_json — print, as a JSON array, the mode
# flags and values that the CLI's --help does not list
# (scripts/ntm-agent-mode.sh --verify).
agent_identity::missing_mode_tokens_json() {
  local key out rc=0 script="${AGENT_IDENTITY_MODE_COMMAND:-${AGENT_IDENTITY_MODE_SCRIPT}}"
  key="$(agent_identity::mode_key "${1:-}")" || return 64
  out="$(bash "${script}" --verify "${key}")" || rc=$?
  case "${out}" in
    ok\ *) printf '[]\n' ;;
    FAIL\ *'does not list: '*)
      printf '%s\n' "${out#*does not list: }" | tr ' ' '\n' | agent_identity::_lines_json
      ;;
    *)
      agent_identity::_err "ntm-agent-mode.sh --verify ${key} failed (exit ${rc})"
      return 1
      ;;
  esac
}

# agent_identity::catalog_path — print the catalog file. Args: [user|project].
# Without a scope: AGENT_IDENTITY_CATALOG when set, else the project catalog
# when it exists, else the user catalog.
agent_identity::catalog_path() {
  local scope="${1:-}" root project user
  user="${HOME}/.artagon/ntm/agent-cli-catalog.json"
  root="$(git -C "${PWD}" rev-parse --show-toplevel 2>/dev/null)" || root="$(pwd -P)"
  project="${root}/.artagon/ntm/agent-cli-catalog.json"
  case "${scope}" in
    project) printf '%s\n' "${project}" ;;
    user) printf '%s\n' "${user}" ;;
    "")
      if [[ -n "${AGENT_IDENTITY_CATALOG:-}" ]]; then
        printf '%s\n' "${AGENT_IDENTITY_CATALOG}"
      elif [[ -f "${project}" ]]; then
        printf '%s\n' "${project}"
      else
        printf '%s\n' "${user}"
      fi
      ;;
    *)
      agent_identity::_err "unknown catalog scope: ${scope} (use user or project)"
      return 64
      ;;
  esac
}

# agent_identity::catalog_entry — print the live facts of one catalog CLI as
# JSON: {binary, mode_key, version, flags, models, models_source, mode_flags,
# missing_mode_tokens}. Model IDs that cannot be read are recorded as [].
agent_identity::catalog_entry() {
  local cli bin key version flags models modes missing
  cli="$(agent_identity::catalog_cli "${1:-}")" || return
  agent_identity::_require_jq || return 1
  bin="$(agent_identity::_installed_binary "${cli}")" || return
  key="$(agent_identity::mode_key "${cli}")"
  version="$(agent_identity::cli_version "${cli}")" || return 1
  flags="$(agent_identity::cli_flags "${cli}" | agent_identity::_lines_json)" || return 1
  models="$(agent_identity::models "${cli}")" || models=""
  models="$(printf '%s' "${models}" | agent_identity::_lines_json)" || return 1
  modes="$(agent_identity::mode_flags_json "${cli}")" || return 1
  missing="$(agent_identity::missing_mode_tokens_json "${cli}")" || return 1
  jq -nc --arg bin "${bin}" --arg key "${key}" --arg version "${version}" --argjson flags "${flags}" \
    --argjson models "${models}" --arg source "$(agent_identity::models_source "${cli}")" \
    --argjson modes "${modes}" --argjson missing "${missing}" \
    '{binary: $bin, mode_key: $key, version: $version, flags: $flags, models: $models,
      models_source: $source, mode_flags: $modes, missing_mode_tokens: $missing}'
}

# agent_identity::_catalog_args — parse [--scope user|project] [CLI...] into
# the globals _AGENT_IDENTITY_SCOPE and _AGENT_IDENTITY_CLIS (default: every
# catalog CLI).
agent_identity::_catalog_args() {
  local cli
  _AGENT_IDENTITY_SCOPE=""
  _AGENT_IDENTITY_CLIS=()
  while (($# > 0)); do
    case "$1" in
      --scope)
        if (($# < 2)); then
          agent_identity::_err '--scope requires user or project'
          return 64
        fi
        _AGENT_IDENTITY_SCOPE="$2"
        shift 2
        ;;
      --scope=*)
        _AGENT_IDENTITY_SCOPE="${1#--scope=}"
        shift
        ;;
      -*)
        agent_identity::_err "unknown option: $1"
        return 64
        ;;
      *)
        cli="$(agent_identity::catalog_cli "$1")" || return
        _AGENT_IDENTITY_CLIS+=("${cli}")
        shift
        ;;
    esac
  done
  if ((${#_AGENT_IDENTITY_CLIS[@]} == 0)); then
    # shellcheck disable=SC2206  # The constant is a space-separated word list.
    _AGENT_IDENTITY_CLIS=(${AGENT_IDENTITY_CATALOG_CLIS})
  fi
}

# agent_identity::_catalog_read — print the catalog JSON of FILE ({} when absent).
agent_identity::_catalog_read() {
  if [[ ! -s "$1" ]]; then
    printf '{}\n'
    return 0
  fi
  if ! jq -ce 'type == "object"' "$1" >/dev/null 2>&1; then
    agent_identity::_err "the CLI catalog is not a JSON object: $1"
    return 1
  fi
  jq -c . "$1"
}

# agent_identity::catalog_record — record the live facts of each CLI under its
# version and make that version current. Args: [--scope user|project] [CLI...].
# A version whose facts did not change keeps its recorded_on date; a CLI that
# is not installed keeps its entries. Returns 1 when a CLI's --help does not
# list a mode flag (the facts are still recorded).
agent_identity::catalog_record() {
  local file catalog cli bin entry missing today tmp failures=0
  agent_identity::_catalog_args "$@" || return
  agent_identity::_require_jq || return 1
  file="$(agent_identity::catalog_path "${_AGENT_IDENTITY_SCOPE}")" || return
  catalog="$(agent_identity::_catalog_read "${file}")" || return 1
  today="$(date -u +%Y-%m-%d)"
  for cli in "${_AGENT_IDENTITY_CLIS[@]}"; do
    bin="$(agent_identity::cli_binary "${cli}")"
    if ! command -v "${bin}" >/dev/null 2>&1; then
      printf 'skip %s: %s is not on PATH; its catalog entries stay\n' "${cli}" "${bin}"
      continue
    fi
    entry="$(agent_identity::catalog_entry "${cli}")" || return 1
    catalog="$(jq -c --arg cli "${cli}" --argjson entry "${entry}" --arg today "${today}" \
      --arg schema "${AGENT_IDENTITY_CATALOG_SCHEMA}" '
      ($entry | del(.binary, .mode_key, .version)) as $facts
      | (.clis[$cli].versions[$entry.version] // null) as $old
      | .schema = $schema
      | .clis[$cli].binary = $entry.binary
      | .clis[$cli].mode_key = $entry.mode_key
      | .clis[$cli].current_version = $entry.version
      | .clis[$cli].versions[$entry.version] =
          (if $old != null and ($old | del(.recorded_on)) == $facts then $old
           else $facts + {recorded_on: $today} end)' <<<"${catalog}")" || return 1
    missing="$(jq -r '.missing_mode_tokens | join(" ")' <<<"${entry}")"
    if [[ -n "${missing}" ]]; then
      printf 'FAIL %s %s: --help does not list mode flags: %s\n' "${cli}" \
        "$(jq -r .version <<<"${entry}")" "${missing}"
      failures=$((failures + 1))
    else
      printf 'recorded %s %s: %s flags, %s models\n' "${cli}" "$(jq -r .version <<<"${entry}")" \
        "$(jq '.flags | length' <<<"${entry}")" "$(jq '.models | length' <<<"${entry}")"
    fi
  done
  mkdir -p -- "$(dirname -- "${file}")" || return 1
  tmp="$(mktemp "${file}.XXXXXX")" || return 1
  if ! jq --arg schema "${AGENT_IDENTITY_CATALOG_SCHEMA}" '.schema = $schema' <<<"${catalog}" >"${tmp}" \
    || ! mv -f -- "${tmp}" "${file}"; then
    rm -f -- "${tmp}"
    agent_identity::_err "cannot write the CLI catalog: ${file}"
    return 1
  fi
  printf 'catalog: %s\n' "${file}"
  ((failures == 0))
}

# agent_identity::catalog_check — compare each installed CLI with the catalog:
# its version, flags, and model IDs; and check that its --help lists every
# mode flag. Args: [CLI...]. Prints one line per finding. Returns 1 when a
# mode flag is missing, AGENT_IDENTITY_EX_DRIFT when the catalog is out of
# date, else 0.
agent_identity::catalog_check() {
  local file catalog cli bin entry findings line version failures=0 drifts=0 drifted
  agent_identity::_catalog_args "$@" || return
  agent_identity::_require_jq || return 1
  file="$(agent_identity::catalog_path)" || return
  catalog="$(agent_identity::_catalog_read "${file}")" || return 1
  for cli in "${_AGENT_IDENTITY_CLIS[@]}"; do
    bin="$(agent_identity::cli_binary "${cli}")"
    if ! command -v "${bin}" >/dev/null 2>&1; then
      printf 'skip %s: %s is not on PATH\n' "${cli}" "${bin}"
      continue
    fi
    entry="$(agent_identity::catalog_entry "${cli}")" || return 1
    version="$(jq -r .version <<<"${entry}")"
    findings="$(jq -r --arg cli "${cli}" --argjson entry "${entry}" '
      (.clis[$cli] // null) as $known
      | ($known.versions[$entry.version] // null) as $pinned
      | (if ($entry.missing_mode_tokens | length) > 0
         then "FAIL --help does not list mode flags: " + ($entry.missing_mode_tokens | join(" "))
         else empty end),
        (if $known == null then "drift not in the catalog"
         elif $pinned == null then "drift version \($entry.version) is not recorded (catalog: \($known.current_version))"
         else
           (if $known.current_version != $entry.version
            then "drift catalog current version is \($known.current_version)" else empty end),
           (($entry.flags - $pinned.flags) | select(length > 0) | "drift flags added: " + join(" ")),
           (($pinned.flags - $entry.flags) | select(length > 0) | "drift flags removed: " + join(" ")),
           (($entry.models - $pinned.models) | select(length > 0) | "drift models added: " + join(" ")),
           (($pinned.models - $entry.models) | select(length > 0) | "drift models removed: " + join(" "))
         end)' <<<"${catalog}")" || return 1
    if [[ -z "${findings}" ]]; then
      printf 'ok %s %s\n' "${cli}" "${version}"
      continue
    fi
    drifted=0
    while IFS= read -r line; do
      printf '%s %s: %s\n' "${line%% *}" "${cli}" "${line#* }"
      case "${line}" in
        FAIL\ *) failures=$((failures + 1)) ;;
        drift\ *) drifted=1 ;;
      esac
    done <<<"${findings}"
    drifts=$((drifts + drifted))
  done
  if ((drifts > 0)); then
    printf 'agent_identity: %s CLI(s) differ from %s; review, then run: scripts/agent-identity.sh catalog record\n' \
      "${drifts}" "${file}" >&2
  fi
  ((failures == 0)) || return 1
  ((drifts == 0)) || return "${AGENT_IDENTITY_EX_DRIFT}"
}

# agent_identity::catalog_show — print the catalog, one CLI's record, or one
# field: version, binary, or mode_key of the record, or flags, models,
# models_source, mode_flags, missing_mode_tokens, or recorded_on of the
# current version. Args: [CLI [FIELD]]. Returns 2 when there is no catalog
# or no entry.
agent_identity::catalog_show() {
  local file cli field
  agent_identity::_require_jq || return 1
  file="$(agent_identity::catalog_path)" || return
  if [[ ! -s "${file}" ]]; then
    agent_identity::_err "no CLI catalog at ${file}; run: scripts/agent-identity.sh catalog record"
    return 2
  fi
  if (($# == 0)); then
    jq . "${file}"
    return
  fi
  cli="$(agent_identity::catalog_cli "$1")" || return
  field="${2:-}"
  if ! jq -e --arg cli "${cli}" '.clis[$cli] != null' "${file}" >/dev/null; then
    agent_identity::_err "${cli} is not in ${file}; run: scripts/agent-identity.sh catalog record ${cli}"
    return 2
  fi
  case "${field}" in
    "") jq --arg cli "${cli}" '.clis[$cli]' "${file}" ;;
    version) jq -r --arg cli "${cli}" '.clis[$cli].current_version' "${file}" ;;
    binary | mode_key) jq -r --arg cli "${cli}" --arg f "${field}" '.clis[$cli][$f]' "${file}" ;;
    flags | models | models_source | mode_flags | missing_mode_tokens | recorded_on)
      jq --arg cli "${cli}" --arg f "${field}" '.clis[$cli] | .versions[.current_version][$f]' "${file}"
      ;;
    *)
      agent_identity::_err "unknown catalog field: ${field}"
      return 64
      ;;
  esac
}

# agent_identity::known_models — print the recorded model IDs of the CLI's
# current catalog version, one per line.
agent_identity::known_models() {
  local json
  json="$(agent_identity::catalog_show "${1:-}" models)" || return
  jq -r '.[]' <<<"${json}"
}

# agent_identity::is_known_model — succeed when MODEL is a recorded model ID
# of CLI. Returns 1 for an unknown model, 2 without a catalog entry.
agent_identity::is_known_model() {
  local models
  models="$(agent_identity::known_models "${1:-}")" || return
  [[ -n "${2:-}" ]] && printf '%s\n' "${models}" | grep -Fqx -- "${2}"
}

# agent_identity::supports_flag — succeed when FLAG is a recorded top-level
# flag of CLI. Returns 1 when it is not, 2 without a catalog entry.
agent_identity::supports_flag() {
  local flags
  flags="$(agent_identity::catalog_show "${1:-}" flags)" || return
  [[ -n "${2:-}" ]] && jq -e --arg flag "${2}" 'index($flag) != null' <<<"${flags}" >/dev/null
}

# native_types CLI: candidate metadata joined to the existing versioned catalog.
# No live model call, availability assertion, or default_model fallback.
agent_identity::native_types() {
  local cli file
  cli="$(agent_identity::catalog_cli "${1:-}")" || return
  agent_identity::_require_jq || return 1
  file="$(agent_identity::catalog_path)" || return
  [[ -r "${file}" ]] || {
    agent_identity::_err 'missing model catalog'
    return 2
  }
  jq -ce --arg cli "${cli}" --arg path "${file}" \
    --slurpfile mappings "${AGENT_IDENTITY_NATIVE_ASSETS}/model-types.json" '
    def text: type == "string" and length > 0;
    if .schema != "artagon/agent-cli-catalog/v1" then error("unsupported catalog schema") else . end
    | .clis[$cli] as $entry
    | $entry.versions[$entry.current_version] as $facts
    | if ($entry.current_version | text | not) or ($facts.models | type) != "array"
      or ($facts.models_source | text | not) or ($facts.recorded_on | text | not)
      then error("missing catalog version/provenance") else . end
    | [$mappings[0].types[] | select(.cli == $cli)] as $types
    | if ($types | length) == 0 then error("unsupported native CLI") else . end
    | {schema:"artagon/ntm-native-types/v1", cli:$cli, catalog_path:$path,
       catalog_version:$entry.current_version, models_source:$facts.models_source,
       recorded_on:$facts.recorded_on, runtime_verified:false,
       types:[$types[] as $t | $t + {candidates:[$facts.models[] | select(test($t.model_pattern))]}]}' "${file}"
}

# native_resolve CLI TYPE MODEL VERSION RECEIPT consumes controller assertions.
# Caller must authenticate receipt storage and bind current attempt/generation.
# VERSION is the exact installed version string, not a semver guess.
# Exit 3: catalog drift; 4: unsupported/unverified selection; 64: bad arguments.
# A successful receipt join is not itself a native execution test.
agent_identity::native_resolve() {
  local listing version="${4:-}" receipt="${5:-}"
  (($# == 5)) || return 64
  listing="$(agent_identity::native_types "$1")" || return
  if ! jq -e --arg version "${version}" '.catalog_version == $version' <<<"${listing}" >/dev/null; then
    agent_identity::_err 'native catalog version drift; refresh and reverify before selection'
    return 3
  fi
  [[ -r "${receipt}" ]] || {
    agent_identity::_err 'native verification receipt missing'
    return 4
  }
  jq -ce --arg kind "$2" --arg model "$3" --slurpfile receipt "${receipt}" '
    . as $catalog
    | [.types[] | select(.type == $kind and (.candidates | index($model)) != null)] as $matches
    | if ($matches | length) != 1 then error("unknown type/model mapping") else $matches[0] end
    | . as $mapping
    | (if .selector == "$model" then $model else .selector end) as $selector
    | $receipt[0] as $r
    | if ($receipt | length) != 1 or ($r | type) != "object"
      or ($r | keys) != (["schema","cli","type","model","catalog_version","models_source",
        "recorded_on","native_selector","route","context_generation","available",
        "selector_supported","runtime_verified","evidence"] | sort)
      or $r.schema != "artagon/ntm-child-selection/v1" or $r.cli != $catalog.cli
      or $r.catalog_version != $catalog.catalog_version or $r.models_source != $catalog.models_source
      or $r.recorded_on != $catalog.recorded_on or $r.model != $model or $r.type != $kind
      or $r.native_selector != $selector or $r.route != $mapping.route
      or $r.available != true or $r.selector_supported != true or $r.runtime_verified != true
      or ($r.evidence | type) != "string" or ($r.evidence | length) == 0
      or ($r.context_generation | type) != "string" or ($r.context_generation | length) == 0
      then error("unavailable, unsupported, or unverified native selection")
      else {schema:"artagon/ntm-native-resolution/v1", assertion:$r,
        cli:$r.cli,type:$r.type,model:$r.model,native_selector:$r.native_selector,
        route:$r.route,runtime_verified:false,catalog_path:$catalog.catalog_path,
        validation_scope:"catalog-membership-and-controller-assertions-only"} end' <<<"${listing}" || return 4
}
