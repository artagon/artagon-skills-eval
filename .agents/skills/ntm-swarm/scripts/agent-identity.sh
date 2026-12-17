#!/usr/bin/env bash
# scripts/agent-identity.sh: front door for the agent CLI catalog in
# scripts/lib/agent_identity.sh (CLI versions, flags, mode flags, model IDs).
# Bash 3.2+ compatible.

set -euo pipefail

script_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)"
# shellcheck source=plugins/artagon-ntm-swarm/scripts/lib/agent_identity.sh
source "${script_dir}/lib/agent_identity.sh"

usage() {
  cat <<EOF
Usage:
  agent-identity.sh version CLI                 installed version of CLI
  agent-identity.sh flags CLI [--live]          top-level --help flags (catalog, or --live)
  agent-identity.sh models CLI [--live]         model IDs (catalog, or --live from the CLI)
  agent-identity.sh has-model CLI MODEL         exit 0 when MODEL is a recorded model ID
  agent-identity.sh native-types CLI            catalog-backed candidate JSON; not readiness
  agent-identity.sh native-resolve CLI TYPE MODEL VERSION RECEIPT
                                                catalog/assertion checks; not execution proof
  agent-identity.sh has-flag CLI FLAG           exit 0 when FLAG is a recorded flag
  agent-identity.sh catalog record [--scope user|project] [CLI...]
                                                record each CLI under its version
  agent-identity.sh catalog check [CLI...]      compare installed CLIs with the catalog
                                                (exit 1 mode flag missing, 3 catalog out of date)
  agent-identity.sh catalog show [CLI [FIELD]]  print the catalog, a CLI, or a field
  agent-identity.sh catalog path [--scope user|project]

CLI: ${AGENT_IDENTITY_CATALOG_CLIS} (aliases: claude cc codex cod agy grok).
FIELD: version binary mode_key flags models models_source mode_flags
       missing_mode_tokens recorded_on
Catalog: ~/.artagon/ntm/agent-cli-catalog.json (user) or
         <project>/.artagon/ntm/agent-cli-catalog.json (project; used when it exists).
         AGENT_IDENTITY_CATALOG overrides the choice when no --scope is given.
EOF
}

die_usage() {
  printf 'agent-identity: error: %s\n' "$1" >&2
  return 64
}

# live_or_catalog — run the live or the catalog reader for flags or models.
# Args: FIELD CLI [--live].
live_or_catalog() {
  local field="$1" cli="${2:-}" live="${3:-}"
  [[ -n "${cli}" ]] || die_usage "${field} requires CLI" || return
  case "${live}" in
    "") ;;
    --live) ;;
    *) die_usage "unknown ${field} option: ${live}" || return ;;
  esac
  cli="$(agent_identity::catalog_cli "${cli}")" || return
  if [[ "${live}" == --live ]]; then
    if [[ "${field}" == flags ]]; then
      agent_identity::cli_flags "${cli}"
    else
      agent_identity::models "${cli}"
    fi
  elif [[ "${field}" == flags ]]; then
    agent_identity::catalog_show "${cli}" flags | jq -r '.[]'
  else
    agent_identity::known_models "${cli}"
  fi
}

catalog_command() {
  local sub="${1:-}" scope=""
  shift || true
  case "${sub}" in
    record) agent_identity::catalog_record "$@" ;;
    check) agent_identity::catalog_check "$@" ;;
    show)
      (($# <= 2)) || die_usage 'catalog show accepts [CLI [FIELD]]' || return
      agent_identity::catalog_show "$@"
      ;;
    path)
      case "${1:-}" in
        "") ;;
        --scope) scope="${2:-}" ;;
        --scope=*) scope="${1#--scope=}" ;;
        *) die_usage "unknown catalog path option: $1" || return ;;
      esac
      [[ "${1:-}" != --scope || -n "${scope}" ]] || die_usage '--scope requires user or project' || return
      agent_identity::catalog_path "${scope}"
      ;;
    *) die_usage "unknown catalog command: ${sub:-<none>} (use record, check, show, or path)" ;;
  esac
}

main() {
  local command="${1:-}"
  shift || true
  case "${command}" in
    version)
      (($# == 1)) || die_usage 'version requires CLI' || return
      agent_identity::cli_version "$1"
      ;;
    flags | models) live_or_catalog "${command}" "$@" ;;
    native-types)
      (($# == 1)) || die_usage 'native-types requires CLI' || return
      agent_identity::native_types "$1"
      ;;
    native-resolve)
      (($# == 5)) || die_usage 'native-resolve requires CLI TYPE MODEL VERSION RECEIPT' || return
      agent_identity::native_resolve "$@"
      ;;
    has-model)
      (($# == 2)) || die_usage 'has-model requires CLI MODEL' || return
      agent_identity::is_known_model "$1" "$2"
      ;;
    has-flag)
      (($# == 2)) || die_usage 'has-flag requires CLI FLAG' || return
      agent_identity::supports_flag "$1" "$2"
      ;;
    catalog) catalog_command "$@" ;;
    -h | --help | help | "") usage ;;
    *)
      usage >&2
      die_usage "unknown command: ${command}"
      ;;
  esac
}

main "$@"
