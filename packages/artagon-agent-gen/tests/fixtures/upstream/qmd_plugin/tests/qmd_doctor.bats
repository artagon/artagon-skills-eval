#!/usr/bin/env bats
# shellcheck disable=SC2016 # Literal $ in stub script bodies.
# Offline Bats tests for plugins/artagon-qmd/skills/qmd-setup/scripts/qmd-doctor.sh.
# Uses stubbed qmd/curl/launchctl/sysctl/uname inside $BATS_TEST_TMPDIR;
# never touches live host configs, caches, LaunchAgents, or external networks.

setup() {
  PLUGIN="$(cd -- "${BATS_TEST_DIRNAME}/.." && pwd -P)"
  DOCTOR="${PLUGIN}/skills/qmd-setup/scripts/qmd-doctor.sh"
  TARGET_BASH="${QMD_DOCTOR_BASH:-/bin/bash}"

  TEST_ROOT="${BATS_TEST_TMPDIR}/qmd-doctor-case"
  BIN="${TEST_ROOT}/bin"
  FAKE_HOME="${TEST_ROOT}/home"
  FAKE_CFG="${FAKE_HOME}/.config/qmd"
  mkdir -p "${BIN}" "${FAKE_CFG}"

  ln -s "$(command -v jq)" "${BIN}/jq"
  ln -s "$(command -v tr)" "${BIN}/tr"
  ln -s "$(command -v id)" "${BIN}/id"
  ln -s "$(command -v env)" "${BIN}/env"
  ln -s "$(command -v readlink)" "${BIN}/readlink"

  # Default stubbed Darwin host (32 GiB RAM -> tier 2)
  cat >"${BIN}/uname" <<'STUB'
#!/bin/sh
printf '%s\n' "${STUB_UNAME:-Darwin}"
STUB
  chmod 0755 "${BIN}/uname"

  cat >"${BIN}/sysctl" <<'STUB'
#!/bin/sh
if [ "${1:-}" = "-n" ] && [ "${2:-}" = "hw.memsize" ]; then
  printf '%s\n' "${STUB_MEMSIZE:-34359738368}"
  exit 0
fi
exit 1
STUB
  chmod 0755 "${BIN}/sysctl"

  # Default stubbed qmd v2.9.0 asserting CI and QMD_METAL_KEEP_RESIDENCY are unset
  cat >"${BIN}/qmd" <<'STUB'
#!/bin/sh
if [ -n "${CI:-}" ]; then
  printf 'ERROR: ambient CI leaked into qmd\n' >&2
  exit 91
fi
if [ -n "${QMD_METAL_KEEP_RESIDENCY:-}" ]; then
  printf 'ERROR: ambient QMD_METAL_KEEP_RESIDENCY leaked into qmd\n' >&2
  exit 92
fi
case "${1:-}" in
  --version)
    printf 'qmd 2.9.0\n'
    exit 0
    ;;
  status)
    printf 'Collections: 1, Indexed: 42, Pending: 0\n'
    exit "${STUB_QMD_STATUS_RC:-0}"
    ;;
  doctor)
    printf 'OK: Metal GPU active, GGML_METAL_NO_RESIDENCY=1\n'
    exit "${STUB_QMD_DOCTOR_RC:-0}"
    ;;
  *)
    printf 'unexpected qmd verb: %s\n' "${1:-}" >&2
    exit 64
    ;;
esac
STUB
  chmod 0755 "${BIN}/qmd"

  # Default stubbed curl returning HTTP 200 strictly on 127.0.0.1:<port>/health
  # and asserting --noproxy '*' is passed so ambient proxies never hijack loopback probes.
  cat >"${BIN}/curl" <<'STUB'
#!/bin/sh
url=""
saw_noproxy=0
prev=""
for arg in "$@"; do
  if [ "${prev}" = "--noproxy" ] && [ "${arg}" = "*" ]; then
    saw_noproxy=1
  fi
  prev="${arg}"
  url="${arg}"
done
if [ "${saw_noproxy}" -ne 1 ]; then
  printf 'MISSING_NOPROXY_FLAG\n' >&2
  exit 98
fi
case "${url}" in
  http://127.0.0.1:*/health)
    ;;
  *)
    printf 'FORBIDDEN_NON_LOOPBACK_URL: %s\n' "${url}" >&2
    exit 99
    ;;
esac
if [ -n "${STUB_CURL_LOG:-}" ]; then
  printf '%s\n' "${url}" >>"${STUB_CURL_LOG}"
fi
if [ "${STUB_CURL_RC:-0}" -ne 0 ]; then
  printf '\n000'
  exit "${STUB_CURL_RC}"
fi
printf '%s\n%s' "${STUB_HEALTH_BODY:-{\"status\":\"ok\",\"uptime\":12}}" "${STUB_HEALTH_CODE:-200}"
exit 0
STUB
  chmod 0755 "${BIN}/curl"

  # Default stubbed launchctl reporting healthy running mcp + loaded refresh
  # including real macOS nested resource/jetsam coalition blocks (`state = active`).
  cat >"${BIN}/launchctl" <<'STUB'
#!/bin/sh
if [ -n "${STUB_LAUNCHCTL_LOG:-}" ]; then
  printf '%s %s\n' "${1:-}" "${2:-}" >>"${STUB_LAUNCHCTL_LOG}"
fi
target="${2:-}"
case "${target}" in
  */com.artagon.qmd-mcp)
    if [ "${STUB_MCP_LOADED:-1}" -eq 0 ]; then
      printf 'Could not find service "%s"\n' "${target}" >&2
      exit 113
    fi
    printf '%s = {\n' "${target}"
    printf '\tstate = running\n'
    printf '\tpid = 4242\n'
    printf '\tlast exit code = 0\n'
    printf '\tresource coalition = {\n'
    printf '\t\tID = 9001\n'
    printf '\t\tstate = active\n'
    printf '\t}\n'
    printf '\tjetsam coalition = {\n'
    printf '\t\tID = 9002\n'
    printf '\t\tstate = active\n'
    printf '\t}\n'
    printf '\tenvironment = {\n'
    if [ -n "${STUB_MCP_ENV_HAZARD:-}" ]; then
      printf '\t\t%s => 1\n' "${STUB_MCP_ENV_HAZARD}"
    fi
    printf '\t\tQMD_HOST => 127.0.0.1\n'
    printf '\t}\n'
    printf '}\n'
    exit 0
    ;;
  */com.artagon.qmd-refresh)
    if [ "${STUB_REFRESH_LOADED:-1}" -eq 0 ]; then
      printf 'Could not find service "%s"\n' "${target}" >&2
      exit 113
    fi
    printf '%s = {\n' "${target}"
    printf '\tstate = not running\n'
    printf '\tlast exit code = 0\n'
    printf '\tresource coalition = {\n'
    printf '\t\tID = 9003\n'
    printf '\t\tstate = active\n'
    printf '\t}\n'
    printf '\tjetsam coalition = {\n'
    printf '\t\tID = 9004\n'
    printf '\t\tstate = active\n'
    printf '\t}\n'
    printf '\tenvironment = {\n'
    printf '\t\tQMD_LLAMA_GPU => metal\n'
    printf '\t}\n'
    printf '}\n'
    exit 0
    ;;
  *)
    exit 113
    ;;
esac
STUB
  chmod 0755 "${BIN}/launchctl"

  # Default clean index.yml
  cat >"${FAKE_CFG}/index.yml" <<'YAML'
collections:
  wiki:
    path: ~/projects/wiki
    pattern: "**/*.md"
    includeByDefault: true
  safe-docs-like:
    path: ~/Documents-archive
    pattern: "**/*.md"
YAML
}

run_doctor() {
  env -i \
    PATH="${BIN}" \
    HOME="${FAKE_HOME}" \
    XDG_CONFIG_HOME="${FAKE_HOME}/.config" \
    STUB_UNAME="${STUB_UNAME:-Darwin}" \
    STUB_MEMSIZE="${STUB_MEMSIZE:-34359738368}" \
    STUB_QMD_STATUS_RC="${STUB_QMD_STATUS_RC:-0}" \
    STUB_QMD_DOCTOR_RC="${STUB_QMD_DOCTOR_RC:-0}" \
    STUB_CURL_RC="${STUB_CURL_RC:-0}" \
    STUB_CURL_LOG="${STUB_CURL_LOG:-}" \
    STUB_HEALTH_BODY="${STUB_HEALTH_BODY:-{\"status\":\"ok\",\"uptime\":12}}" \
    STUB_HEALTH_CODE="${STUB_HEALTH_CODE:-200}" \
    STUB_MCP_LOADED="${STUB_MCP_LOADED:-1}" \
    STUB_REFRESH_LOADED="${STUB_REFRESH_LOADED:-1}" \
    STUB_MCP_ENV_HAZARD="${STUB_MCP_ENV_HAZARD:-}" \
    STUB_LAUNCHCTL_LOG="${STUB_LAUNCHCTL_LOG:-}" \
    "${TARGET_BASH}" "${DOCTOR}" "$@"
}

@test "script is executable (0755) and --help prints usage with exit 0" {
  [ -x "${DOCTOR}" ]
  run "${DOCTOR}" --help
  [ "${status}" -eq 0 ]
  [[ "${output}" == *"--json"* ]]
  [[ "${output}" == *"--port PORT"* ]]
  [[ "${output}" == *"69"* ]]
}

@test "bad usage exits 64 with actionable error" {
  run run_doctor --unknown-flag
  [ "${status}" -eq 64 ]
  [[ "${output}" == *"failed:"* ]]
  [[ "${output}" == *"Recovery:"* ]]

  run run_doctor --port
  [ "${status}" -eq 64 ]

  run run_doctor --port 0
  [ "${status}" -eq 64 ]

  run run_doctor --port 70000
  [ "${status}" -eq 64 ]

  run run_doctor --port notanumber
  [ "${status}" -eq 64 ]

  # Leading-zero octal and 64-bit overflow ports must be rejected with exit 64
  run run_doctor --port 08
  [ "${status}" -eq 64 ]

  run run_doctor --port 0100
  [ "${status}" -eq 64 ]

  run run_doctor --port 18446744073709551617
  [ "${status}" -eq 64 ]

  run run_doctor extra-positional
  [ "${status}" -eq 64 ]
}

@test "missing qmd exits 69 with attested Homebrew recovery and writes zero files" {
  rm -f "${BIN}/qmd"
  local before after
  before="$(find "${FAKE_HOME}" | LC_ALL=C sort)"

  run run_doctor --json
  [ "${status}" -eq 69 ]
  [[ "${output}" == *"HOMEBREW_VERIFY_ATTESTATIONS=1 brew install artagon/aitools/qmd"* ]]

  local json_line
  json_line="$(printf '%s\n' "${output}" | head -n 1)"
  jq -e '.overall == "error" and .qmd.found == false and .qmd.path == null and .mutations == "none"' <<<"${json_line}" >/dev/null

  after="$(find "${FAKE_HOME}" | LC_ALL=C sort)"
  [ "${before}" = "${after}" ]
}

@test "healthy macOS 32 GiB setup exits 0 with overall ok and zero file writes" {
  local before after
  before="$(find "${FAKE_HOME}" | LC_ALL=C sort)"

  run run_doctor --json
  [ "${status}" -eq 0 ] || {
    printf '%s\n' "${output}" >&3
    false
  }
  jq -e '
    .overall == "ok" and
    .os == "Darwin" and
    .qmd.found == true and
    .qmd.version == "qmd 2.9.0" and
    .environment.ci_hazard == false and
    .environment.metal_keep_residency_hazard == false and
    .host.ram_gib == 32 and
    .host.recommended_embed_parallelism == 2 and
    .host.tier == "24-48 GiB" and
    .index_config.tcc_applicable == true and
    .index_config.tcc_status == "ok" and
    .index_config.collection_paths_checked == 2 and
    (.index_config.tcc_findings | length) == 0 and
    .qmd_status.status == "ok" and
    .qmd_doctor.status == "ok" and
    .health.url == "http://127.0.0.1:8181/health" and
    .health.status == "ok" and
    .health.http_status == 200 and
    .launchd.applicable == true and
    .launchd.services["com.artagon.qmd-mcp"].status == "running" and
    .launchd.services["com.artagon.qmd-mcp"].state == "running" and
    .launchd.services["com.artagon.qmd-mcp"].pid == 4242 and
    .launchd.services["com.artagon.qmd-refresh"].status == "loaded" and
    .launchd.services["com.artagon.qmd-refresh"].state == "not running" and
    (.warnings | length) == 0 and
    .mutations == "none"
  ' <<<"${output}" >/dev/null

  after="$(find "${FAKE_HOME}" | LC_ALL=C sort)"
  [ "${before}" = "${after}" ]
}

@test "RAM tiers map <24 GiB -> 1, 24-48 GiB -> 2, >48 GiB -> 3" {
  # 16 GiB -> 1
  STUB_MEMSIZE=17179869184 run run_doctor --json
  [ "${status}" -eq 0 ]
  jq -e '.host.ram_gib == 16 and .host.recommended_embed_parallelism == 1 and .host.tier == "<24 GiB"' <<<"${output}" >/dev/null

  # 24 GiB -> 2
  STUB_MEMSIZE=25769803776 run run_doctor --json
  [ "${status}" -eq 0 ]
  jq -e '.host.ram_gib == 24 and .host.recommended_embed_parallelism == 2 and .host.tier == "24-48 GiB"' <<<"${output}" >/dev/null

  # 48 GiB -> 2
  STUB_MEMSIZE=51539607552 run run_doctor --json
  [ "${status}" -eq 0 ]
  jq -e '.host.ram_gib == 48 and .host.recommended_embed_parallelism == 2 and .host.tier == "24-48 GiB"' <<<"${output}" >/dev/null

  # 64 GiB -> 3
  STUB_MEMSIZE=68719476736 run run_doctor --json
  [ "${status}" -eq 0 ]
  jq -e '.host.ram_gib == 64 and .host.recommended_embed_parallelism == 3 and .host.tier == ">48 GiB"' <<<"${output}" >/dev/null
}

@test "ambient CI and QMD_METAL_KEEP_RESIDENCY hazards are flagged while unsetting them for qmd probes" {
  run env -i \
    PATH="${BIN}" \
    HOME="${FAKE_HOME}" \
    XDG_CONFIG_HOME="${FAKE_HOME}/.config" \
    CI=1 \
    QMD_METAL_KEEP_RESIDENCY=1 \
    STUB_UNAME="Darwin" \
    STUB_MEMSIZE="34359738368" \
    "${TARGET_BASH}" "${DOCTOR}" --json
  [ "${status}" -eq 0 ]
  jq -e '
    .overall == "warn" and
    .environment.ci_set == true and
    .environment.ci_hazard == true and
    .environment.metal_keep_residency_set == true and
    .environment.metal_keep_residency_hazard == true and
    .qmd_status.status == "ok" and
    .qmd_doctor.status == "ok" and
    (.warnings | length) >= 2
  ' <<<"${output}" >/dev/null
}

@test "macOS index.yml TCC audit flags Documents, Desktop, Downloads, traversal, and home/root ancestors" {
  cat >"${FAKE_CFG}/index.yml" <<'YAML'
collections:
  ok_wiki:
    path: ~/projects/wiki
  ok_prefix:
    path: ~/Documents-archive
  bad_docs:
    path: "~/Documents/notes" # inline comment
  bad_desktop:
    path: ~/Desktop
  bad_downloads:
    path: '~/Downloads/inbox'
  bad_traversal:
    path: ~/projects/../Documents
  bad_tilde:
    path: "~"
  bad_home_var:
    path: $HOME
  bad_root:
    path: /
YAML

  run run_doctor --json
  [ "${status}" -eq 0 ]
  jq -e '
    .overall == "warn" and
    .index_config.tcc_status == "warn" and
    .index_config.collection_paths_checked == 9 and
    (.index_config.tcc_findings | length) == 7 and
    ([.index_config.tcc_findings[] | select(.reason == "tcc_protected_dir")] | length) == 4 and
    ([.index_config.tcc_findings[] | select(.reason == "ancestor_of_home")] | length) == 3
  ' <<<"${output}" >/dev/null
}

@test "custom --port probes only loopback 127.0.0.1:PORT/health and handles daemon down" {
  local log="${TEST_ROOT}/curl.log"
  STUB_CURL_LOG="${log}" STUB_CURL_RC=7 run run_doctor --json --port 9191
  [ "${status}" -eq 0 ]
  jq -e '
    .overall == "warn" and
    .health.url == "http://127.0.0.1:9191/health" and
    .health.port == 9191 and
    .health.reachable == false and
    .health.status == "down"
  ' <<<"${output}" >/dev/null
  [ "$(cat "${log}")" = "http://127.0.0.1:9191/health" ]
}

@test "Linux marks launchd services and macOS TCC audit as not_applicable with empty tcc_findings" {
  cat >"${FAKE_CFG}/index.yml" <<'YAML'
collections:
  docs:
    path: ~/Documents
YAML
  local llog="${TEST_ROOT}/launchctl.log"
  STUB_UNAME="Linux" STUB_LAUNCHCTL_LOG="${llog}" run run_doctor --json
  [ "${status}" -eq 0 ]
  jq -e '
    .os == "Linux" and
    .launchd.applicable == false and
    .launchd.services["com.artagon.qmd-mcp"].status == "not_applicable" and
    .launchd.services["com.artagon.qmd-refresh"].status == "not_applicable" and
    .index_config.tcc_applicable == false and
    .index_config.tcc_status == "not_applicable" and
    (.index_config.tcc_findings | length) == 0
  ' <<<"${output}" >/dev/null
  [ ! -e "${llog}" ]
}

@test "TCC audit catches symlink-to-Documents, symlinked HOME, case-insensitive ancestor, and relative path" {
  mkdir -p "${FAKE_HOME}/Documents/secret" "${FAKE_HOME}/projects"
  ln -s "${FAKE_HOME}/Documents/secret" "${FAKE_HOME}/projects/link-to-docs"
  ln -s "${FAKE_HOME}" "${TEST_ROOT}/home-link"

  local upper_home
  upper_home="$(printf '%s' "${FAKE_HOME}" | tr '[:lower:]' '[:upper:]')"

  cat >"${FAKE_CFG}/index.yml" <<YAML
collections:
  sym_docs:
    path: ~/projects/link-to-docs
  canon_docs:
    path: ${FAKE_HOME}/Documents/secret
  upper_ancestor:
    path: ${upper_home}
  rel_docs:
    path: ./Documents
YAML

  run bash -c 'cd "$1" && env -i PATH="$2" HOME="$3" XDG_CONFIG_HOME="$4" STUB_UNAME=Darwin STUB_MEMSIZE=34359738368 "$5" "$6" --json' \
    _ "${FAKE_HOME}" "${BIN}" "${TEST_ROOT}/home-link" "${FAKE_HOME}/.config" "${TARGET_BASH}" "${DOCTOR}"
  [ "${status}" -eq 0 ] || {
    printf '%s\n' "${output}" >&3
    false
  }
  jq -e '
    .overall == "warn" and
    .index_config.tcc_status == "warn" and
    .index_config.collection_paths_checked == 4 and
    (.index_config.tcc_findings | length) == 4 and
    ([.index_config.tcc_findings[] | select(.reason == "tcc_protected_dir")] | length) == 3 and
    ([.index_config.tcc_findings[] | select(.reason == "ancestor_of_home")] | length) == 1
  ' <<<"${output}" >/dev/null
}

@test "curl health probe passes --noproxy '*' even when ambient proxy env vars are set" {
  run env -i \
    PATH="${BIN}" \
    HOME="${FAKE_HOME}" \
    XDG_CONFIG_HOME="${FAKE_HOME}/.config" \
    http_proxy="http://proxy.invalid:3128" \
    HTTP_PROXY="http://proxy.invalid:3128" \
    ALL_PROXY="socks5://proxy.invalid:1080" \
    STUB_UNAME="Darwin" \
    STUB_MEMSIZE="34359738368" \
    "${TARGET_BASH}" "${DOCTOR}" --json
  [ "${status}" -eq 0 ]
  jq -e '.overall == "ok" and .health.status == "ok"' <<<"${output}" >/dev/null
}

@test "launchd environment hazard CI and human-readable text mode work cleanly" {
  STUB_MCP_ENV_HAZARD="CI" run run_doctor --json
  [ "${status}" -eq 0 ]
  jq -e '
    .overall == "warn" and
    (.launchd.services["com.artagon.qmd-mcp"].env_hazards | index("CI")) != null
  ' <<<"${output}" >/dev/null

  run run_doctor
  [ "${status}" -eq 0 ]
  [[ "${output}" == *"qmd-doctor summary: overall=ok"* ]]
  [[ "${output}" == *"mutations=none"* ]]
}
