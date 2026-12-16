#!/usr/bin/env bash
# scripts/lib/ntm_swarm_trust.sh: the front door's trust command. It records
# folder trust for this project in each CLI's own store, so a spawned pane
# never stops at a folder-trust screen (NTM 1.36 does not classify Agy's).
#
# Sourced by ntm_swarm.sh after its constants and helpers (_trust_root,
# _trust_store, _local_trust, _hook_sources, _sha256, _err). Bash 3.2+.

if [[ "${BASH_SOURCE[0]:-}" == "${0}" ]]; then
  printf 'ntm_swarm_trust.sh: source this file, do not execute\n' >&2
  exit 64
fi

# ntm_swarm::_trust_entry PROVIDER — print the JSON plan entry for one CLI:
# {provider, root, store, entry, local_trust, action (add|none)}. Returns 3
# when the root is refused (empty, relative, /, the home folder, a character
# a TOML or JSON key would need to escape, or not the top of a git checkout)
# and 4 when the store is missing, a symbolic link, malformed, or records the
# folder as untrusted (a choice the user made; never overwritten).
ntm_swarm::_trust_entry() {
  local provider="$1" root home store local_trust action entry
  root="$(ntm_swarm::_trust_root "${provider}")" || root=""
  home="$(cd -P -- "${HOME}" 2>/dev/null && pwd -P)" || home="${HOME}"
  if [[ -z "${root}" || "${root}" != /* || "${root}" == / || "${root}" == "${home}" ]]; then
    ntm_swarm::_err "refusing to trust '${root}': only a project checkout is trusted, never / or the home folder"
    return 3
  fi
  if [[ "${root}" == *[\"\\]* || "${root}" == *$'\n'* ]]; then
    ntm_swarm::_err "refusing to trust a folder whose path holds a quote, backslash, or newline"
    return 3
  fi
  if [[ "$(
    unset GIT_DIR GIT_WORK_TREE
    git -C "${root}" rev-parse --show-toplevel 2>/dev/null
  )" != "${root}" ]]; then
    ntm_swarm::_err "refusing to trust ${root}: it is not the top folder of a git checkout"
    return 3
  fi
  store="$(ntm_swarm::_trust_store "${provider}")" || return 4
  if [[ ! -f "${store}" || -L "${store}" ]]; then
    ntm_swarm::_err "${provider} trust store ${store} is missing or a symbolic link; start ${provider} once, then retry"
    return 4
  fi
  case "${provider}" in
    claude)
      jq -e 'type == "object" and ((.projects // {}) | type) == "object"' "${store}" >/dev/null 2>&1 || {
        ntm_swarm::_err "${store} is not a JSON object with a projects object; nothing was planned"
        return 4
      }
      entry="projects[\"${root}\"].hasTrustDialogAccepted = true"
      ;;
    codex)
      entry="[projects.\"${root}\"] trust_level = \"trusted\""
      ;;
    agy)
      jq -e 'type == "object" and ((.trustedWorkspaces // []) | type) == "array"' "${store}" >/dev/null 2>&1 || {
        ntm_swarm::_err "${store} is not a JSON object with a trustedWorkspaces array; nothing was planned"
        return 4
      }
      entry="trustedWorkspaces += \"${root}\""
      ;;
    copilot)
      ntm_swarm::_copilot_json_body "${store}" 2>/dev/null \
        | jq -e 'type == "object" and ((.trustedFolders // []) | type) == "array"' >/dev/null 2>&1 || {
        ntm_swarm::_err "${store} is not a JSON object with a trustedFolders array; nothing was planned"
        return 4
      }
      entry="trustedFolders += \"${root}\""
      ;;
    *) return 4 ;;
  esac
  local_trust="$(ntm_swarm::_local_trust "${provider}")"
  case "${local_trust}" in
    trusted) action=none ;;
    untrusted)
      ntm_swarm::_err "${provider} records ${root} as untrusted; that choice is never overwritten. Change it in ${store} yourself"
      return 4
      ;;
    *) action=add ;;
  esac
  jq -nc --arg provider "${provider}" --arg root "${root}" --arg store "${store}" --arg entry "${entry}" \
    --arg local "${local_trust}" --arg action "${action}" \
    '{provider: $provider, root: $root, store: $store, entry: $entry, local_trust: $local, action: $action}'
}

# ntm_swarm::_codex_trust_toml ROOT — copy config.toml from stdin to stdout with
# trust_level = "trusted" in table [projects."ROOT"]: replaced in place, added
# at the end of an existing table, or appended in a new table. Every other line
# is kept as it is.
ntm_swarm::_codex_trust_toml() {
  awk -v header="[projects.\"$1\"]" '
    function finish() { if (inside && !done) { print "trust_level = \"trusted\""; done = 1 } }
    /^[[:space:]]*\[/ { finish(); inside = ($0 == header); if (inside) found = 1; print; next }
    inside && /^[[:space:]]*trust_level[[:space:]]*=/ { print "trust_level = \"trusted\""; done = 1; next }
    { print }
    END { finish(); if (!found) { print ""; print header; print "trust_level = \"trusted\"" } }'
}

# ntm_swarm::_trust_kept PROVIDER OLD NEW — succeed when NEW keeps every entry
# of OLD: every top-level key, every Claude project, every Agy folder, and (for
# Codex, where only a trust_level line may be replaced) at least as many lines.
ntm_swarm::_trust_kept() {
  local provider="$1" old="$2" new="$3"
  case "${provider}" in
    claude)
      jq -e -n --slurpfile old "${old}" --slurpfile new "${new}" \
        '((($old[0].projects // {}) | keys) - (($new[0].projects // {}) | keys)) == []
         and (($old[0] | keys) - ($new[0] | keys)) == []' >/dev/null 2>&1
      ;;
    agy)
      jq -e -n --slurpfile old "${old}" --slurpfile new "${new}" \
        '(($old[0].trustedWorkspaces // []) - ($new[0].trustedWorkspaces // [])) == []
         and (($old[0] | keys) - ($new[0] | keys)) == []' >/dev/null 2>&1
      ;;
    copilot)
      local old_json new_json
      old_json="$(ntm_swarm::_copilot_json_body "${old}" 2>/dev/null)" || return 1
      new_json="$(ntm_swarm::_copilot_json_body "${new}" 2>/dev/null)" || return 1
      jq -e -n --argjson old "${old_json}" --argjson new "${new_json}" \
        '(($old.trustedFolders // []) - ($new.trustedFolders // [])) == []
         and (($old | keys) - ($new | keys)) == []' >/dev/null 2>&1 \
        && [[ "$(ntm_swarm::_copilot_json_header "${old}")" == "$(ntm_swarm::_copilot_json_header "${new}")" ]]
      ;;
    codex)
      (($(wc -l <"${new}") >= $(wc -l <"${old}")))
      ;;
    *) return 1 ;;
  esac
}

# ntm_swarm::_trust_write PROVIDER ROOT STORE — add the trust entry to STORE.
# The new content is built in a temporary file in the store's folder (a copy,
# so it keeps the store's mode), checked to keep every existing entry, and
# renamed over the store only while the store's digest still equals the one it
# was built from; a backup STORE.bak-ntm-swarm-<UTC> is taken first. Prints the
# backup path. Returns 75 when the store changed during three attempts (a live
# Claude rewrites ~/.claude.json often) and 1 on a failed step or check.
ntm_swarm::_trust_write() {
  local provider="$1" root="$2" store="$3" dir="${3%/*}" before tmp backup
  for _ in 1 2 3; do
    # Snapshot first: the backup is the input of the edit, so it holds exactly
    # the state the new store was built from, and nothing runs between the last
    # digest check and the move.
    before="$(ntm_swarm::_sha256 <"${store}")" || return 1
    backup="${store}.bak-ntm-swarm-$(date -u +%Y%m%dT%H%M%SZ)"
    cp -p -- "${store}" "${backup}" || return 1
    if [[ "$(ntm_swarm::_sha256 <"${backup}")" != "${before}" ]]; then
      rm -f -- "${backup}"
      continue
    fi
    tmp="$(mktemp "${dir}/.ntm-swarm-trust.XXXXXX")" || { rm -f -- "${backup}"; return 1; }
    if ! cp -p -- "${backup}" "${tmp}"; then
      rm -f -- "${tmp}" "${backup}"
      return 1
    fi
    case "${provider}" in
      claude)
        jq --arg r "${root}" \
          '.projects = ((.projects // {}) | .[$r] = ((.[$r] // {}) + {hasTrustDialogAccepted: true}))' \
          "${backup}" >"${tmp}" || { rm -f -- "${tmp}" "${backup}"; return 1; }
        ;;
      agy)
        jq --arg r "${root}" \
          'if ((.trustedWorkspaces // []) | index($r)) != null then .
           else .trustedWorkspaces = ((.trustedWorkspaces // []) + [$r]) end' \
          "${backup}" >"${tmp}" || { rm -f -- "${tmp}" "${backup}"; return 1; }
        ;;
      copilot)
        {
          ntm_swarm::_copilot_json_header "${backup}"
          ntm_swarm::_copilot_json_body "${backup}" | jq --arg r "${root}" \
            'if ((.trustedFolders // []) | index($r)) != null then .
             else .trustedFolders = ((.trustedFolders // []) + [$r]) end'
        } >"${tmp}" || { rm -f -- "${tmp}" "${backup}"; return 1; }
        ;;
      codex)
        ntm_swarm::_codex_trust_toml "${root}" <"${backup}" >"${tmp}" || { rm -f -- "${tmp}" "${backup}"; return 1; }
        ;;
      *)
        rm -f -- "${tmp}" "${backup}"
        return 1
        ;;
    esac
    if ! ntm_swarm::_trust_kept "${provider}" "${backup}" "${tmp}"; then
      rm -f -- "${tmp}" "${backup}"
      ntm_swarm::_err "the new ${store} would drop an existing entry; nothing was written"
      return 1
    fi
    # Check and move back to back, so the window is one rename; the read-back
    # below catches a later CLI write that drops our entry.
    if [[ "$(ntm_swarm::_sha256 <"${store}")" != "${before}" ]]; then
      rm -f -- "${tmp}" "${backup}"
      continue
    fi
    if ! mv -f -- "${tmp}" "${store}"; then
      rm -f -- "${tmp}"
      return 1
    fi
    if [[ "$(ntm_swarm::_local_trust "${provider}")" != trusted ]]; then
      ntm_swarm::_err "${store} does not read as trusted after the write; restore it from ${backup}"
      return 1
    fi
    printf '%s\n' "${backup}"
    return 0
  done
  ntm_swarm::_err "${store} changed during each of three attempts; nothing was written. Retry when ${provider} is idle"
  return 75
}

# ntm_swarm::trust DRY_RUN(0|1) CONFIRM [PROVIDER...] — record folder trust for
# this project in each CLI's own store (no PROVIDER means claude codex agy), so
# a spawned pane never stops at a trust screen. Like answer, the dry run prints
# each exact entry, the project hook sources the trust enables, and the plan
# token; --confirm PLAN writes only when a fresh plan matches it. Exit: 0
# written or dry run; 3 a root is refused; 4 a provider, store, or hook source
# is refused; 9 stale plan; 64 usage; 75 a store kept changing; 1 a failed write.
ntm_swarm::trust() {
  local dry_run="${1:-0}" confirm="${2:-}" name provider entry entries='[]' hooks plan backup results='[]' rc
  if (($# >= 2)); then shift 2; else set --; fi
  local -a providers=()
  for name in "$@"; do
    if ! provider="$(ntm_swarm::_trust_provider "${name}")"; then
      ntm_swarm::_err "unknown trust provider ${name}; use claude, codex, agy, or copilot"
      return 64
    fi
    [[ " ${providers[*]-} " == *" ${provider} "* ]] || providers+=("${provider}")
  done
  if ((${#providers[@]} == 0)); then
    read -r -a providers <<<"${NTM_SWARM_TRUST_PROVIDERS}"
    local copilot_store
    copilot_store="$(ntm_swarm::_trust_store copilot 2>/dev/null)" || copilot_store=""
    if [[ -n "${copilot_store}" && -f "${copilot_store}" && ! -L "${copilot_store}" ]]; then
      providers+=(copilot)
    fi
  fi
  if ((dry_run == 1)) && [[ -n "${confirm}" ]]; then
    ntm_swarm::_err "trust takes --dry-run or --confirm PLAN, not both"
    return 64
  fi
  if ((dry_run != 1)) && [[ ! "${confirm}" =~ ^[0-9a-f]{64}$ ]]; then
    ntm_swarm::_err "trust requires --dry-run, or --confirm PLAN with the token the dry run printed"
    return 64
  fi
  if ! command -v jq >/dev/null 2>&1; then
    ntm_swarm::_err "jq is required by the trust command"
    return 1
  fi
  for provider in "${providers[@]}"; do
    rc=0
    entry="$(ntm_swarm::_trust_entry "${provider}")" || rc=$?
    ((rc == 0)) || return "${rc}"
    entries="$(printf '%s\n' "${entries}" | jq -c --argjson e "${entry}" '. + [$e]')" || return 1
  done
  hooks="$(ntm_swarm::_hook_sources)" || return
  plan="$(jq -nc -S --argjson entries "${entries}" --argjson hooks "${hooks}" \
    '{entries: [$entries[] | {provider, root, store, entry, action}], hooks: $hooks}' | ntm_swarm::_sha256)" || return 1
  if ((dry_run == 1)); then
    jq -nc --argjson entries "${entries}" --argjson hooks "${hooks}" --arg plan "${plan}" \
      '{dry_run: true, entries: $entries, hooks: $hooks, plan: $plan}'
    return 0
  fi
  if [[ "${confirm}" != "${plan}" ]]; then
    ntm_swarm::_err "the trust plan changed since the dry run (roots, stores, trust state, or hook sources); run --dry-run again, nothing was written"
    return 9
  fi
  while IFS= read -r entry; do
    [[ -n "${entry}" ]] || continue
    provider="$(printf '%s\n' "${entry}" | jq -r '.provider')"
    rc=0
    backup="$(ntm_swarm::_trust_write "${provider}" "$(printf '%s\n' "${entry}" | jq -r '.root')" \
      "$(printf '%s\n' "${entry}" | jq -r '.store')")" || rc=$?
    if ((rc != 0)); then
      printf '%s\n' "${results}" | jq -c '{written: ., failed: true}'
      return "${rc}"
    fi
    results="$(printf '%s\n' "${results}" | jq -c --argjson e "${entry}" --arg b "${backup}" \
      '. + [$e + {action: "added", backup: $b}]')" || return 1
  done <<<"$(printf '%s\n' "${entries}" | jq -c '.[] | select(.action == "add")')"
  printf '%s\n' "${results}" | jq -c --arg plan "${plan}" '{written: ., failed: false, plan: $plan}'
}
