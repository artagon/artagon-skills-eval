#!/usr/bin/env bash
set -Eeuo pipefail
if ((BASH_VERSINFO[0] > 4 || (BASH_VERSINFO[0] == 4 && BASH_VERSINFO[1] >= 4))); then
  shopt -s inherit_errexit
fi
IFS=$'\n\t'
# shellcheck disable=SC2155  # Bash builtin read; keep file constants readonly at declaration.
readonly ORIGINAL_UMASK="$(umask)"
umask 077

readonly EX_NOINPUT=66
readonly EX_UNAVAILABLE=69
readonly EX_CONFIG=78

script_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
readonly script_dir

hcom_coordinator::error() {
  printf 'hcom-coordinator: %s\n' "$*" >&2
}

hcom_coordinator::project_root() {
  local root="${HCOM_PROJECT_ROOT:-}"

  if [[ -z "$root" ]]; then
    if command -v git >/dev/null 2>&1; then
      root="$(git -C "$PWD" rev-parse --show-toplevel 2>/dev/null || true)"
    fi
    if [[ -z "$root" ]]; then
      root="$PWD"
    fi
  fi
  if [[ ! -d "$root" ]]; then
    hcom_coordinator::error "project root is not a directory: ${root}"
    return "$EX_NOINPUT"
  fi
  cd -- "$root" || return "$EX_NOINPUT"
  pwd -P
}

hcom_coordinator::template() {
  local candidate
  for candidate in \
    "${script_dir}/templates/hcom.config.toml" \
    "${script_dir}/../templates/hcom.config.toml"; do
    if [[ -f "$candidate" ]]; then
      printf '%s\n' "$candidate"
      return 0
    fi
  done
  hcom_coordinator::error "generic HCOM profile template is missing"
  return "$EX_CONFIG"
}

hcom_coordinator::init() {
  local project_root="$1"
  local config_dir="${project_root}/.hcom"
  local config_file="${config_dir}/config.toml"
  local template
  local temporary=""

  if [[ -f "$config_file" ]]; then
    printf 'hcom-coordinator: profile already exists: %s\n' "$config_file" >&2
    return 0
  fi
  template="$(hcom_coordinator::template)" || return "$?"
  mkdir -p -- "$config_dir" || return "$EX_CONFIG"
  temporary="$(mktemp "${config_dir}/.config.toml.XXXXXX")" || return "$EX_CONFIG"
  if ! cp -- "$template" "$temporary"; then
    rm -f -- "$temporary"
    return "$EX_CONFIG"
  fi
  if ! mv -- "$temporary" "$config_file"; then
    rm -f -- "$temporary"
    return "$EX_CONFIG"
  fi
  printf 'hcom-coordinator: initialized profile: %s\n' "$config_file" >&2
}

hcom_coordinator::main() {
  local project_root
  local config_file
  local codex_home="${HCOM_CODEX_HOME:-}"
  local hcom_bin="${HCOM_BIN:-hcom}"
  local hcom_bin_dir=""

  project_root="$(hcom_coordinator::project_root)" || return "$?"
  if [[ "${1:-}" == "init" ]]; then
    if [[ $# -ne 1 ]]; then
      hcom_coordinator::error "usage: hcom-coordinator.sh init"
      return 64
    fi
    hcom_coordinator::init "$project_root"
    return "$?"
  fi

  config_file="${project_root}/.hcom/config.toml"
  if [[ ! -f "$config_file" ]]; then
    hcom_coordinator::error "profile missing: ${config_file}; run hcom-coordinator.sh init"
    return "$EX_CONFIG"
  fi
  if [[ "$hcom_bin" == */* && "$hcom_bin" != /* ]]; then
    hcom_bin_dir="${hcom_bin%/*}"
    if [[ ! -d "$hcom_bin_dir" ]]; then
      hcom_coordinator::error "HCOM executable not found: ${hcom_bin}"
      return "$EX_UNAVAILABLE"
    fi
    hcom_bin_dir="$(cd -- "$hcom_bin_dir" && pwd -P)" || return "$EX_UNAVAILABLE"
    hcom_bin="${hcom_bin_dir}/${hcom_bin##*/}"
  fi
  if [[ "$hcom_bin" == */* ]]; then
    if [[ ! -x "$hcom_bin" ]]; then
      hcom_coordinator::error "HCOM executable not found: ${hcom_bin}"
      return "$EX_UNAVAILABLE"
    fi
  elif ! command -v "$hcom_bin" >/dev/null 2>&1; then
    hcom_coordinator::error "HCOM executable not found: ${hcom_bin}"
    return "$EX_UNAVAILABLE"
  fi

  if [[ -n "$codex_home" ]]; then
    export CODEX_HOME="$codex_home"
  fi

  export HCOM_DIR="${project_root}/.hcom"
  cd -- "$project_root" || return "$EX_NOINPUT"
  umask "$ORIGINAL_UMASK"
  # RUNTIME_COMMAND_ALLOW: hcom
  exec "$hcom_bin" "$@"
}

hcom_coordinator::main "$@"
