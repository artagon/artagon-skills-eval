#!/usr/bin/env bash
# scripts/lib/project_base.sh — Reusable project root and base discovery library.
# Conforms to Google Shell Style and Artagon Shell skills.

if [[ "${BASH_SOURCE[0]:-}" == "${0}" ]]; then
  printf 'project_base.sh: source this file, do not execute\n' >&2
  exit 64
fi

# Idempotent source check
if [[ "${PROJECT_BASE_LIB_LOADED:-}" == "1" ]] \
  && declare -F project_base::root >/dev/null 2>&1; then
  return 0
fi
readonly PROJECT_BASE_LIB_LOADED=1

_project_base_dir="$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")" && pwd -P)"
if [[ -f "${_project_base_dir}/project.sh" ]]; then
  # shellcheck source=plugins/artagon-ntm-swarm/scripts/lib/project.sh
  source "${_project_base_dir}/project.sh"
fi
unset _project_base_dir

# project_base::root — print the canonical root for the repository or project.
# Args: optional start directory (defaults to PWD).
# Order: project::root when project.sh is loaded (git top level, then the
# nearest .project-root/.git/.hg/.svn, openspec/config.yaml, or build-manifest
# marker, then the start directory); otherwise the git top level, then the
# physical start directory.
# Returns: 0 and canonical path, or non-zero on error.
project_base::root() {
  local start_dir="${1:-${PWD:-.}}"
  if declare -F project::root >/dev/null 2>&1; then
    project::root "${start_dir}"
    return $?
  fi

  local canonical_start=""
  canonical_start="$(cd -P -- "${start_dir}" 2>/dev/null && pwd -P)" || return 64

  if command -v git >/dev/null 2>&1; then
    local git_root=""
    if git_root="$(unset GIT_DIR GIT_WORK_TREE; git -C "${canonical_start}" rev-parse --show-toplevel 2>/dev/null)"; then
      if [[ -d "${git_root}" ]]; then
        (cd -P -- "${git_root}" 2>/dev/null && pwd -P)
        return 0
      fi
    fi
  fi

  printf '%s\n' "${canonical_start}"
}

# project_base::name — print the project folder name.
# Args: optional start directory.
project_base::name() {
  local root=""
  root="$(project_base::root "${1:-}")" || return $?
  printf '%s\n' "${root##*/}"
}

# project_base::base — print the base directory containing the project.
# Checks NTM_PROJECTS_BASE environment variable first; otherwise uses parent of root.
project_base::base() {
  if [[ -n "${NTM_PROJECTS_BASE:-}" && -d "${NTM_PROJECTS_BASE}" ]]; then
    (cd -P -- "${NTM_PROJECTS_BASE}" 2>/dev/null && pwd -P)
    return 0
  fi

  local root=""
  root="$(project_base::root "${1:-}")" || return $?
  local parent="${root%/*}"
  [[ -n "${parent}" ]] || parent="/"
  (cd -P -- "${parent}" 2>/dev/null && pwd -P)
}

# project_base::export_env — exports PROJECT_ROOT, PROJECT_NAME, PROJECT_BASE,
# and NTM_PROJECTS_BASE (PROJECT_BASE and NTM_PROJECTS_BASE hold the same path).
project_base::export_env() {
  local start_dir="${1:-${PWD:-.}}"
  local root=""
  local base=""
  local name=""

  root="$(project_base::root "${start_dir}")" || return $?
  base="$(project_base::base "${start_dir}")" || return $?
  name="$(project_base::name "${start_dir}")" || return $?

  export PROJECT_ROOT="${root}"
  export PROJECT_NAME="${name}"
  export PROJECT_BASE="${base}"
  export NTM_PROJECTS_BASE="${base}"
}
