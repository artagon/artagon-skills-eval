#!/usr/bin/env bash
# ast-grep-doctor.sh [PROJECT_ROOT] — read-only health report for ast-grep.
#
# Prints one JSON object: the active ast-grep and its version, every other
# ast-grep or sg on PATH, shadowed Homebrew kegs, which Java grammar the active
# binary uses (Valhalla or stock), whether PROJECT_ROOT/sgconfig.yml loads,
# and the MCP routes: the managed ast-grep-mcp-server (MCP_AST_GREP_COMMAND, then
# PATH) with the mcp-proxy that wraps it (MCP_PROXY_BIN, then PATH), and uvx
# for the upstream fallback. mcp.route is managed (server and proxy both
# found), fallback (uvx), or none.
#
# Exit codes: 0 the active binary runs; 69 no ast-grep runs; 64 bad usage.
# Writes no file. Bash 3.2+; needs jq.
set -euo pipefail

readonly AST_GREP_DOCTOR_EX_USAGE=64
readonly AST_GREP_DOCTOR_EX_UNAVAILABLE=69
readonly AST_GREP_DOCTOR_INSTALL='brew install artagon/aitools/ast-grep-valhalla'
# Parses cleanly only with the Valhalla grammar (stock gives an ERROR node).
readonly AST_GREP_DOCTOR_VALHALLA_PROBE='value record P(int x) {}'

ast_grep_doctor::usage() {
  sed -n '2,10p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'
}

# ast_grep_doctor::physical PATH — the path with every symlink resolved.
ast_grep_doctor::physical() {
  local path="$1" link n=0
  while [[ -L "${path}" ]] && ((n < 40)); do
    link="$(readlink "${path}")" || break
    case "${link}" in
      /*) path="${link}" ;;
      *) path="${path%/*}/${link}" ;;
    esac
    n=$((n + 1))
  done
  if [[ -d "${path%/*}" ]]; then
    printf '%s/%s\n' "$(cd "${path%/*}" && pwd -P)" "${path##*/}"
  else
    printf '%s\n' "${path}"
  fi
}

# ast_grep_doctor::others ACTIVE — every other ast-grep or sg on PATH, one per
# line. Skips empty PATH entries and an sg that lives beside the active binary
# (the same installation).
ast_grep_doctor::others() {
  local active="$1" dir name candidate seen=" " active_dir=""
  [[ -z "${active}" ]] || active_dir="$(ast_grep_doctor::physical "${active}")"
  active_dir="${active_dir%/*}"
  local IFS=:
  for dir in ${PATH}; do
    [[ -n "${dir}" ]] || continue
    for name in ast-grep sg; do
      candidate="${dir}/${name}"
      [[ -x "${candidate}" && ! -d "${candidate}" ]] || continue
      [[ "${candidate}" != "${active}" ]] || continue
      if [[ -n "${active_dir}" ]]; then
        local real
        real="$(ast_grep_doctor::physical "${candidate}")"
        [[ "${real%/*}" != "${active_dir}" ]] || continue
      fi
      case "${seen}" in *" ${candidate} "*) continue ;; esac
      seen+="${candidate} "
      printf '%s\n' "${candidate}"
    done
  done
}

# ast_grep_doctor::cellar — the Homebrew Cellar directory, or nothing.
ast_grep_doctor::cellar() {
  local cellar="${HOMEBREW_CELLAR:-}"
  if [[ -z "${cellar}" ]]; then
    if [[ -n "${HOMEBREW_PREFIX:-}" ]]; then
      cellar="${HOMEBREW_PREFIX}/Cellar"
    elif command -v brew >/dev/null 2>&1; then
      cellar="$(brew --cellar 2>/dev/null)" || cellar=""
    fi
  fi
  [[ -n "${cellar}" && -d "${cellar}" ]] || return 0
  (cd "${cellar}" && pwd -P)
}

# ast_grep_doctor::kegs CELLAR — "formula version" for each installed ast-grep keg.
ast_grep_doctor::kegs() {
  local cellar="$1" formula version
  [[ -n "${cellar}" ]] || return 0
  for formula in ast-grep ast-grep-valhalla; do
    [[ -d "${cellar}/${formula}" ]] || continue
    for version in "${cellar}/${formula}"/*; do
      [[ -d "${version}" ]] && printf '%s %s\n' "${formula}" "${version##*/}"
    done
  done
}

ast_grep_doctor::main() {
  local root="${1:-$PWD}" active="" version="" grammar=unknown config=null uvx=missing probe_rc=0 summary
  local others='[]' kegs='[]' line cellar="" active_real="" keg_formula="" keg_version="" rest
  case "${root}" in
    -h | --help)
      ast_grep_doctor::usage
      return 0
      ;;
    -*)
      printf 'ast-grep-doctor: unknown option: %s\n' "${root}" >&2
      return "${AST_GREP_DOCTOR_EX_USAGE}"
      ;;
  esac
  (($# <= 1)) || {
    printf 'ast-grep-doctor: takes at most one PROJECT_ROOT\n' >&2
    return "${AST_GREP_DOCTOR_EX_USAGE}"
  }
  command -v jq >/dev/null 2>&1 || {
    printf 'ast-grep-doctor: jq is required\n' >&2
    return "${AST_GREP_DOCTOR_EX_UNAVAILABLE}"
  }
  [[ -d "${root}" ]] || {
    printf 'ast-grep-doctor: not a directory: %s\n' "${root}" >&2
    return "${AST_GREP_DOCTOR_EX_USAGE}"
  }
  active="$(command -v ast-grep 2>/dev/null || :)"
  cellar="$(ast_grep_doctor::cellar)"
  # The keg the active binary resolves into, so a keg with the same version
  # but another formula still counts as shadowed.
  if [[ -n "${active}" && -n "${cellar}" ]]; then
    active_real="$(ast_grep_doctor::physical "${active}")"
    case "${active_real}" in
      "${cellar}"/*/*/*)
        rest="${active_real#"${cellar}"/}"
        keg_formula="${rest%%/*}"
        rest="${rest#*/}"
        keg_version="${rest%%/*}"
        ;;
    esac
  fi
  if [[ -n "${active}" ]]; then
    version="$("${active}" --version 2>/dev/null | sed -n 's/^ast-grep \([0-9][0-9.]*\).*/\1/p' | head -n 1)" || version=""
  fi
  while IFS= read -r line; do
    [[ -n "${line}" ]] || continue
    others="$(jq -c --arg p "${line}" '. + [$p]' <<<"${others}")"
  done <<<"$(ast_grep_doctor::others "${active}")"
  while IFS=' ' read -r line probe_rc; do
    [[ -n "${line}" ]] || continue
    kegs="$(jq -c --arg f "${line}" --arg v "${probe_rc}" '. + [{formula: $f, version: $v}]' <<<"${kegs}")"
  done <<<"$(ast_grep_doctor::kegs "${cellar}")"
  if [[ -z "${version}" ]]; then
    jq -nc --arg install "${AST_GREP_DOCTOR_INSTALL}" --argjson others "${others}" --argjson kegs "${kegs}" \
      '{active: null, others: $others, shadowed_kegs: $kegs, java_grammar: "unknown", sgconfig: null,
        mcp: null, fix: $install}'
    printf 'ast-grep-doctor: no working ast-grep on PATH; install it: %s\n' "${AST_GREP_DOCTOR_INSTALL}" >&2
    return "${AST_GREP_DOCTOR_EX_UNAVAILABLE}"
  fi
  # -k ERROR exits 1 when no node matched: the grammar parsed the probe.
  probe_rc=0
  printf '%s\n' "${AST_GREP_DOCTOR_VALHALLA_PROBE}" | "${active}" run -l java -k ERROR --stdin >/dev/null 2>&1 ||
    probe_rc=$?
  case "${probe_rc}" in
    1) grammar=valhalla ;;
    0) grammar=stock ;;
  esac
  local cfg=""
  if [[ -f "${root}/sgconfig.yml" ]]; then
    cfg=sgconfig.yml
  elif [[ -f "${root}/sgconfig.yaml" ]]; then
    cfg=sgconfig.yaml
  fi
  if [[ -n "${cfg}" ]]; then
    # --hint lowers every rule to hint, so a rule that matches the config file
    # itself cannot fail the load check; only a config or rule error does.
    if summary="$(cd "${root}" && "${active}" scan --config "${cfg}" --hint --inspect summary "${cfg}" 2>&1 >/dev/null)"; then
      config="$(jq -nc --arg path "${root}/${cfg}" --arg s "${summary}" '{path: $path, accepted: true,
        rules: ($s | capture("effectiveRuleCount=(?<n>[0-9]+)").n // null | if . == null then null else tonumber end)}')"
    else
      config="$(jq -nc --arg path "${root}/${cfg}" --arg e "$(printf '%s\n' "${summary}" | head -n 1 | cut -c1-200)" \
        '{path: $path, accepted: false, error: $e}')"
    fi
  fi
  command -v uvx >/dev/null 2>&1 && uvx=present
  local managed="${MCP_AST_GREP_COMMAND:-}" proxy route=none
  [[ -n "${managed}" && -x "${managed}" ]] || managed="$(command -v ast-grep-mcp-server 2>/dev/null || :)"
  proxy="${MCP_PROXY_BIN:-}"
  [[ -n "${proxy}" && -x "${proxy}" ]] || proxy="$(command -v mcp-proxy 2>/dev/null || :)"
  # The controller wraps the server in mcp-proxy, so the managed route needs both.
  if [[ -n "${managed}" && -n "${proxy}" ]]; then
    route=managed
  elif [[ "${uvx}" == present ]]; then
    route=fallback
  fi
  jq -nc --arg path "${active}" --arg version "${version}" --argjson others "${others}" --argjson kegs "${kegs}" \
    --arg kf "${keg_formula}" --arg kv "${keg_version}" \
    --arg grammar "${grammar}" --argjson config "${config}" --arg uvx "${uvx}" \
    --arg managed "${managed}" --arg proxy "${proxy}" --arg route "${route}" \
    '{active: {path: $path, version: $version},
      others: $others,
      shadowed_kegs: [$kegs[] | select(.formula != $kf or .version != $kv)],
      active_keg: (if $kf == "" then null else {formula: $kf, version: $kv} end),
      java_grammar: $grammar,
      sgconfig: $config,
      mcp: {route: $route,
        managed_server: (if $managed == "" then null else $managed end),
        proxy: (if $proxy == "" then null else $proxy end),
        uvx: $uvx}}'
}

ast_grep_doctor::main "$@"
