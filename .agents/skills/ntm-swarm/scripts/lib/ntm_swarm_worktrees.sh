#!/usr/bin/env bash
# Native workspace evidence shared by the front door and state helper. Bash 3.2.
# This library never removes a worktree, deletes a branch, or merges results.

ntm_workspace::error() {
  printf 'ntm_swarm: worktrees: %s\n' "$*" >&2
  return 3
}

# The coordination root is the main checkout, even when called inside a lane.
ntm_workspace::canonical_root() {
  local root="$1" common
  common="$(git -C "$root" rev-parse --git-common-dir 2>/dev/null)" || return 1
  case "$common" in /*) ;; *) common="${root}/${common}" ;; esac
  common="$(cd "$common" && pwd -P)" || return 1
  [[ "$common" == */.git ]] || return 1
  printf '%s\n' "${common%/.git}"
}

ntm_workspace::common_dir() {
  local root="$1" common
  common="$(git -C "$root" rev-parse --git-common-dir)" || return 1
  case "$common" in /*) ;; *) common="${root}/${common}" ;; esac
  (cd "$common" && pwd -P)
}

ntm_workspace::sha256() {
  local sum
  if command -v shasum >/dev/null 2>&1; then
    sum="$(shasum -a 256)" || return 1
  else
    sum="$(sha256sum)" || return 1
  fi
  printf '%s\n' "${sum%% *}"
}

# Record the effective native policy source without treating it as enforced.
# Native NTM checks the home policy before a project policy.
ntm_workspace::policy() {
  ntm_workspace::_policy "$1" "$HOME"
}

ntm_workspace::_policy() {
  local root="$1" policy_home="$2" authority=default digest=''
  if [[ -e "${policy_home}/.ntm/policy.yaml" || -L "${policy_home}/.ntm/policy.yaml" ]]; then
    [[ -f "${policy_home}/.ntm/policy.yaml" ]] || {
      ntm_workspace::error 'home policy is not a readable regular file'
      return 3
    }
    authority=home
    digest="$(ntm_workspace::sha256 <"${policy_home}/.ntm/policy.yaml")" || return 3
  elif [[ -e "${root}/.ntm/policy.yaml" ]]; then
    authority=project
  fi
  jq -nc --arg authority "$authority" --arg digest "$digest" '{authority:$authority,sha256:$digest}'
}

# Reject symlinks at every existing component, including parents of new files
# and the literal prefix of a glob. Logical Mail paths remain project-relative.
ntm_workspace::safe_path() {
  local root="$1" path="$2" part current="${1}" rest="$2" links
  [[ -n "$path" && "$path" != /* && "$path" != *$'\n'* && "$path" != *$'\t'* ]] \
    || {
      ntm_workspace::error 'invalid relative path'
      return 3
    }
  [[ -d "$root" && ! -L "$root" && "$(cd "$root" && pwd -P)" == "$root" ]] \
    || {
      ntm_workspace::error 'root is absent or not physical'
      return 3
    }
  case "/${path}/" in */../* | */./* | *//*)
    ntm_workspace::error 'non-canonical relative path'
    return 3
    ;;
  esac
  while [[ -n "$rest" ]]; do
    part="${rest%%/*}"
    if [[ "$rest" == */* ]]; then rest="${rest#*/}"; else rest=""; fi
    case "$part" in '' | . | ..)
      ntm_workspace::error 'non-canonical relative path'
      return 3
      ;;
    esac
    case "$part" in
      *\** | *\?* | *\[*)
        if [[ -d "$current" ]]; then
          links="$(find "$current" -type l -print)" || return 3
          [[ -z "$links" ]] || {
            ntm_workspace::error 'symlink below glob reservation prefix'
            return 3
          }
        fi
        break
        ;;
    esac
    current="${current}/${part}"
    [[ ! -L "$current" ]] || {
      ntm_workspace::error 'symlink in workspace path'
      return 3
    }
  done
}

# Recognized non-input runtime files only; no directory-wide cache exemption.
# These files stay in the canonical tree and are never hydrated into a worker.
ntm_workspace::runtime_file() {
  local path="$1"
  case "$path" in
    .beads/beads.db | .beads/beads.db-journal | .beads/beads.db-shm | \
      .beads/beads.db-wal | .beads/beads.db-wal-cert | .beads/beads.db-wal-cert-head | \
      .beads/beads.db-fsqlite-ns-gate | .beads/beads.db-fsqlite-ns-use | \
      .beads/.write.lock | .beads/.sync.lock | .beads/.bv.lock | \
      .beads/daemon.lock | .beads/daemon.log | .beads/daemon.pid | \
      .beads/last-touched | .beads/sync-state.json | .beads/sync_base.jsonl)
      return 0
      ;;
    .tgrep/index.bin | .tgrep/lookup.bin | .tgrep/files.bin | .tgrep/files-extra.bin | .tgrep/serve.lock | \
      .tgrep/filestamps.json | .tgrep/meta.json | .tgrep/.dirty | \
      .tgrep/.index-started | .tgrep/.indexing | .tgrep/.last_refresh | \
      .tgrep/.refresh.lock/owner | .tgrep/.refresh.lock.reclaim/owner)
      return 0
      ;;
    .ck/manifest.json | .ck/.lock | .ck/embeddings.json | .ck/ann_index.bin | \
      .ck/tantivy_index/meta.json)
      return 0
      ;;
  esac
  # Default issues export history, including fractional timestamps, collision
  # suffixes and metadata pairs (beads_rust src/sync/history.rs).
  [[ "$path" =~ ^\.beads/\.br_history/issues\.[0-9]{8}_[0-9]{6}(_[0-9]{1,9})?(\.[0-9]+)?\.jsonl(\.meta\.json)?$ ]] \
    || [[ "$path" =~ ^\.ck/tantivy_index/[a-fA-F0-9-]+\.seg$ ]]
}

# CK 0.8.1 mirrors SOURCE as .ck/SOURCE.ck. Membership is checked in one
# committed regular-blob inventory, never by trusting the cache payload.
ntm_workspace::ck_mirrors() {
  local root="$1" base="$2" ignored="$3" inventory path source rest part current
  inventory="$(
    set -o pipefail
    git -C "$root" ls-tree -rz --full-tree "$base" | jq -Rsc '
      reduce (split("\u0000")[] | select(length > 0)
        | if test("^[0-9]+ [^ ]+ [^\\t]+\\t[^\\n]+$") then
            capture("^(?<mode>[0-9]+) (?<kind>[^ ]+) (?<oid>[^\\t]+)\\t(?<path>.*)$")
          else error("invalid committed inventory") end) as $entry
        ({}; if ($entry.kind == "blob" and ($entry.mode == "100644" or $entry.mode == "100755"))
          then .[$entry.path] = true else . end)'
  )" || {
    ntm_workspace::error 'cannot inventory committed CK mirror sources'
    return 3
  }
  (
    set -o pipefail
    {
      printf '%s\n' "$inventory"
      printf '%s' "$ignored" | jq -Rsc 'split("\n") | map(select(startswith(".ck/") and endswith(".ck")))' || exit 3
    } | jq -se '.[0] as $sources | .[1] | all(.[];
      ltrimstr(".ck/") | rtrimstr(".ck") |
      . as $source | length > 0 and
      (test("[[:cntrl:]*?\\[\\]\\\\]") | not) and
      (split("/") | all(.[]; length > 0 and (startswith(".") | not))) and
      $sources[$source] == true)' >/dev/null
  ) || {
    ntm_workspace::error 'unrecognized CK mirror source'
    return 3
  }
  # Builtin metadata checks: no Git, pwd, dirname or other subprocess per cache.
  while IFS= read -r path; do
    case "$path" in .ck/*.ck)
      source="${path#.ck/}"
      source="${source%.ck}"
      rest="$source"
      current="$root"
      while [[ -n "$rest" ]]; do
        part="${rest%%/*}"
        if [[ "$rest" == */* ]]; then rest="${rest#*/}"; else rest=''; fi
        current="${current}/${part}"
        if [[ -L "$current" ]] || { [[ -n "$rest" ]] && [[ ! -d "$current" ]]; }; then
          ntm_workspace::error 'CK mirror source ancestry is not regular'
          return 3
        fi
      done
      [[ -f "$current" && -f "${root}/${path}" && ! -L "${root}/${path}" ]] || {
        ntm_workspace::error 'CK mirror or source is not a regular file'
        return 3
      }
      ;;
    esac
  done <<<"$ignored"
}

# Resolve committed final-component links without allowing symlinked parents.
# Each link and the final regular file is pinned independently.
ntm_workspace::resource_chain() {
  local root="$1" base="$2" path="$3" entry mode blob actual target parent seen='[]' resources='[]' hops=0
  [[ -d "$root" && ! -L "$root" && "$(cd "$root" && pwd -P)" == "$root" ]] || return 3
  [[ -n "$path" && "$path" != /* ]] || return 3
  case "/${path}/" in */../* | */./* | *//*) return 3 ;; esac
  printf '%s' "$path" | jq -Rse 'select(test("[[:cntrl:]]") | not)' >/dev/null || return 3
  while :; do
    [[ "$path" != *\** && "$path" != *\?* && "$path" != *\[* ]] || return 3
    parent="${path%/*}"
    if [[ "$parent" == "$path" ]]; then parent=''; fi
    if [[ -n "$parent" ]]; then ntm_workspace::safe_path "$root" "$parent" || return 3; fi
    [[ "$(printf '%s\n' "$seen" | jq -r --arg path "$path" 'index($path) != null')" == false ]] || return 3
    seen="$(printf '%s\n' "$seen" | jq -c --arg path "$path" '. + [$path]')" || return 3
    entry="$(git -C "$root" ls-tree "$base" -- ":(literal)${path}")" || return 3
    mode="${entry%% *}"
    case "$mode" in 100644 | 100755 | 120000) ;; *) return 3 ;; esac
    blob="$(git -C "$root" rev-parse --verify "${base}:${path}")" || return 3
    if [[ "$mode" == 120000 ]]; then
      [[ -L "${root}/${path}" ]] || return 3
      actual="$(
        set -o pipefail
        readlink -n "${root}/${path}" | git -C "$root" hash-object --stdin
      )" || return 3
      [[ "$actual" == "$blob" ]] || return 3
      target="$(git -C "$root" cat-file blob "$blob" | jq -Rse 'select(length > 0 and (startswith("/") | not) and (test("[[:cntrl:]]") | not))')" || return 3
      target="$(printf '%s\n' "$target" | jq -r '.')" || return 3
      # Do not erase a component before checking its filesystem semantics.
      # Leading parent traversals are safe; an internal name/.. may hide a link
      # or a missing/non-directory component and is intentionally unsupported.
      # A trailing /. requires a directory and cannot resolve to a regular file.
      printf '%s' "$target" | jq -Rse 'select((endswith("/") | not) and
        (endswith("/.") | not) and
        (split("/") | reduce .[] as $p ({named:false,ok:true};
          if $p == ".." then .ok = (.ok and (.named | not))
          elif $p == "" or $p == "." then . else .named = true end) | .ok))' >/dev/null || return 3
    else
      [[ -f "${root}/${path}" && ! -L "${root}/${path}" && -s "${root}/${path}" ]] || return 3
      actual="$(git -C "$root" hash-object --no-filters -- "$path")" || return 3
      [[ "$actual" == "$blob" ]] || return 3
    fi
    resources="$(printf '%s\n' "$resources" | jq -c --arg path "$path" --arg blob "$blob" '. + [{path:$path,blob:$blob}]')" || return 3
    if [[ "$mode" != 120000 ]]; then break; fi
    hops=$((hops + 1))
    [[ "$hops" -le 40 ]] || return 3
    path="$(jq -nr --arg parent "$parent" --arg target "$target" '
      (($parent + "/" + $target) | split("/"))
      | reduce .[] as $p ([]; if $p == "" or $p == "." then .
          elif $p == ".." then if length == 0 then error("escape") else .[:-1] end
          else . + [$p] end)
      | select(length > 0) | join("/")')" || return 3
    [[ -n "$path" ]] || return 3
  done
  printf '%s\n' "$resources"
}

# Committed resources are checked when provided. An optional manifest lists
# extra resources; no copy/hydration of a running worker is performed.
ntm_workspace::inputs() {
  local root="$1" base="$2" manifest='.ntm/worktree-inputs.json' paths='[]' path chain resources='[]' dirty ignored tracked runtime special
  dirty="$(git -C "$root" status --porcelain --untracked-files=all)" || return 1
  [[ -z "$dirty" ]] || {
    ntm_workspace::error 'dirty or untracked inputs; commit reviewed inputs before --worktrees (snapshot mode is unsupported)'
    return 3
  }
  # Status can hide source changes behind index flags or submodule settings.
  # Refuse those inputs instead of mutating the caller's index to inspect them.
  tracked="$(git -C "$root" ls-files -v)" || return 1
  while IFS= read -r path; do
    case "$path" in '' | 'H '*) ;;
    *)
      ntm_workspace::error 'hidden index state (assume-unchanged or skip-worktree) is unsupported'
      return 3
      ;;
    esac
  done <<<"$tracked"
  tracked="$(git -C "$root" ls-files --stage)" || return 1
  while IFS= read -r path; do
    case "$path" in '160000 '*)
      ntm_workspace::error 'submodule inputs require an unsupported prelaunch resource barrier'
      return 3
      ;;
    esac
  done <<<"$tracked"
  # Git's ignored listing can omit sockets/FIFOs. Inspect metadata only, never
  # contents, and fail without printing potentially sensitive runtime names.
  for runtime in .beads .tgrep .ck; do
    if [[ -e "${root}/${runtime}" || -L "${root}/${runtime}" ]]; then
      ntm_workspace::safe_path "$root" "$runtime" || return 3
      special="$(find "${root}/${runtime}" ! -type d ! -type f -print)" || return 3
      [[ -z "$special" ]] || {
        ntm_workspace::error 'runtime tree contains a symlink or special file'
        return 3
      }
    fi
  done
  # Git status omits ignored source/skill links. Only classified non-input runtime
  # files and existing workspace/scratch roots are excluded; never print an
  # ignored name because it may identify local secret configuration.
  ignored="$(git -C "$root" ls-files --others --ignored --exclude-standard)" || return 1
  ntm_workspace::ck_mirrors "$root" "$base" "$ignored" || return 3
  while IFS= read -r path; do
    case "$path" in '' | scratch/* | .ntm/worktrees/* | .ntm/wt/*) ;;
    .ck/*.ck) ;; # Batch membership and live metadata verified above.
    *)
      if ntm_workspace::runtime_file "$path"; then
        ntm_workspace::safe_path "$root" "$path" || return 3
        [[ -f "${root}/${path}" ]] || {
          ntm_workspace::error 'classified runtime path is not a regular file'
          return 3
        }
      else
        ntm_workspace::error 'ignored inputs outside approved runtime directories; committed-input launch refused'
        return 3
      fi
      ;;
    esac
  done <<<"$ignored"
  ntm_workspace::safe_path "$root" "$manifest" || return
  if [[ -e "${root}/${manifest}" ]]; then
    paths="$(jq -ce 'select(.schema == "ntm-worktree-inputs/v1" and (keys | sort) == ["required_paths","schema"])
    | .required_paths | select(type == "array" and length > 0
      and all(.[]; type == "string" and length > 0 and (test("[[:cntrl:]]") | not)))
    | select(any(.[]; test("(^|/)skills/[^/]+/SKILL\\.md$")))' "${root}/${manifest}")" || {
      ntm_workspace::error 'invalid committed resource manifest (include required skills)'
      return 3
    }
    paths="$(printf '%s\n' "$paths" | jq -c --arg path "$manifest" '. + [$path] | unique')" || return 1
  fi
  for path in AGENTS.md .ntm/policy.yaml; do
    if [[ -e "${root}/${path}" || -L "${root}/${path}" ]]; then
      paths="$(printf '%s\n' "$paths" | jq -c --arg path "$path" '. + [$path] | unique')" || return 1
    fi
  done
  while IFS= read -r path; do
    [[ -n "$path" ]] || continue
    chain="$(ntm_workspace::resource_chain "$root" "$base" "$path")" || {
      ntm_workspace::error "resource is not a committed regular file or safe committed symlink: ${path}"
      return 3
    }
    resources="$(printf '%s\n' "$resources" | jq -c --argjson chain "$chain" '. + $chain | unique_by(.path)')" || return 1
  done <<<"$(printf '%s\n' "$paths" | jq -r '.[]')"
  printf '%s\n' "$resources"
}

ntm_workspace::plan() {
  local root="$1" session="$2" entries="$3" base common resources lanes key branch path policy
  [[ "$session" =~ ^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$ ]] || return 3
  [[ "$(ntm_workspace::canonical_root "$root")" == "$root" ]] || return 3
  base="$(git -C "$root" rev-parse --verify 'HEAD^{commit}')" || return 1
  common="$(ntm_workspace::common_dir "$root")" || return 1
  ntm_workspace::safe_path "$root" ".ntm/worktrees/${session}/planned" || return
  resources="$(ntm_workspace::inputs "$root" "$base")" || return
  policy="$(ntm_workspace::policy "$root")" || return
  # Native keys count by provider, independently of front-door slot/model/label.
  lanes="$(printf '%s\n' "$entries" | jq -c --arg root "$root" --arg session "$session" '
    reduce .[] as $e ({counts:{},lanes:[]};
      (if $e.key == "cop" then "copilot" else $e.key end) as $nkey
      | reduce range(0;$e.count) as $i (.; .counts[$nkey] = ((.counts[$nkey] // 0) + 1)
        | ($nkey + "_" + (.counts[$nkey]|tostring)) as $key
        | .lanes += [{native_key:$key,execution_root:($root+"/.ntm/worktrees/"+$session+"/"+$key),
          branch:("ntm/"+$session+"/"+$key)}])) | .lanes')" || return 1
  [[ "$lanes" != '[]' ]] || return 3
  while IFS=$'\t' read -r key path branch; do
    ntm_workspace::safe_path "$root" ".ntm/worktrees/${session}/${key}" || return
    [[ ! -e "$path" ]] || {
      ntm_workspace::error "checkout already exists: ${key}; reconcile retained provisioning"
      return 3
    }
    if git -C "$root" show-ref --verify --quiet "refs/heads/${branch}"; then
      ntm_workspace::error "branch already exists: ${key}; reuse is unsupported"
      return 3
    fi
  done <<<"$(printf '%s\n' "$lanes" | jq -r '.[] | [.native_key,.execution_root,.branch] | @tsv')"
  jq -nc --arg root "$root" --arg common "$common" --arg session "$session" --arg base "$base" \
    --argjson resources "$resources" --argjson lanes "$lanes" --argjson policy "$policy" \
    '{schema:"ntm-swarm-workspaces/v1",mode:"native",project_root:$root,project_key:$root,
      common_dir:$common,session:$session,base_sha:$base,resources:$resources,lanes:$lanes,
      optional_presence:{agents:any($resources[]; .path == "AGENTS.md"),
        policy:any($resources[]; .path == ".ntm/policy.yaml"),
        manifest:any($resources[]; .path == ".ntm/worktree-inputs.json")},
      input_mode:"committed",reuse:false,policy_authority:$policy.authority,
      policy_sha256:$policy.sha256,policy_semantics:"unverified"}'
}

ntm_workspace::file() { printf '%s.workspaces.json\n' "$1"; }

ntm_workspace::plan_digest() {
  jq -cS 'del(.run_id,.phase,.created_at,.observations,.writers,.mail_project_id,.recovery)
    | .lanes |= map(del(.generation,.pane_id,.pane_started_at,.launch_sha256))' | ntm_workspace::sha256
}

# Missing companion state must not silently downgrade a native session.
ntm_workspace::load() {
  local file="$1" companion workspace digest
  companion="$(ntm_workspace::file "$file")"
  if [[ "$(jq -r '.workspace_mode // "shared"' "$file")" != native ]]; then
    printf 'null\n'
    return 0
  fi
  [[ -f "$companion" && ! -L "$companion" ]] || {
    ntm_workspace::error 'workspace journal missing or replaced; retain everything'
    return 3
  }
  workspace="$(jq -ce --slurpfile owner "$file" 'select(.schema == "ntm-swarm-workspaces/v1"
    and .run_id == $owner[0].run_id and .session == $owner[0].session
    and .project_root == $owner[0].project_root and .project_key == $owner[0].project_key)' "$companion")" || return 3
  digest="$(printf '%s\n' "$workspace" | ntm_workspace::plan_digest)" || return 3
  [[ "$(jq -r '.workspace_plan_sha256' "$file")" == "$digest" ]] \
    || {
      ntm_workspace::error 'workspace plan integrity failed'
      return 3
    }
  printf '%s\n' "$workspace"
}

ntm_workspace::generation() {
  local root="$1" identity
  identity="$(stat -f '%d:%i' "${root}/.git" 2>/dev/null)" \
    || identity="$(stat -c '%d:%i' "${root}/.git")" || return 1
  printf '%s\n' "$identity"
}

# Check the registration, actual physical root, common Git dir, branch and base.
# Worker commits are permitted after binding; the pinned base must stay ancestor.
ntm_workspace::verify_lane() {
  local workspace="$1" lane="$2" root project common branch base top gitdir generation path blob key session backlink chain policy key_name expected present
  project="$(printf '%s\n' "$workspace" | jq -r '.project_root')"
  common="$(printf '%s\n' "$workspace" | jq -r '.common_dir')"
  base="$(printf '%s\n' "$workspace" | jq -r '.base_sha')"
  root="$(printf '%s\n' "$lane" | jq -r '.execution_root')"
  branch="$(printf '%s\n' "$lane" | jq -r '.branch')"
  key="$(printf '%s\n' "$lane" | jq -r '.native_key')"
  session="$(printf '%s\n' "$workspace" | jq -r '.session')"
  [[ "$key" =~ ^(cc|cod|agy|agyx|copilot)_[1-9][0-9]*$ &&
    "$root" == "${project}/.ntm/worktrees/${session}/${key}" &&
    "$branch" == "ntm/${session}/${key}" ]] || return 3
  ntm_workspace::safe_path "$project" "${root#"${project}/"}" || return
  [[ -f "${root}/.git" && ! -L "${root}/.git" ]] || {
    ntm_workspace::error 'checkout is missing or replaced'
    return 3
  }
  top="$(git -C "$root" rev-parse --show-toplevel)" || return 3
  gitdir="$(ntm_workspace::common_dir "$root")" || return 3
  [[ "$top" == "$root" && "$gitdir" == "$common" &&
    "$(git -C "$root" symbolic-ref --quiet HEAD)" == "refs/heads/${branch}" ]] \
    || {
      ntm_workspace::error 'checkout root, common directory or branch mismatch'
      return 3
    }
  gitdir="$(git -C "$root" rev-parse --absolute-git-dir)" || return 3
  [[ "$gitdir" == "${common}/worktrees/"* && -f "${gitdir}/gitdir" ]] || return 3
  IFS= read -r backlink <"${gitdir}/gitdir" || return 3
  [[ "$backlink" == "${root}/.git" ]] || {
    ntm_workspace::error 'checkout Git registration was replaced'
    return 3
  }
  if [[ "$(printf '%s\n' "$lane" | jq -r '.generation // empty')" == '' ]]; then
    [[ "$(git -C "$root" rev-parse HEAD)" == "$base" ]] \
      || {
        ntm_workspace::error 'new checkout does not match the pinned source commit'
        return 3
      }
  fi
  git -C "$root" merge-base --is-ancestor "$base" HEAD \
    || {
      ntm_workspace::error 'checkout lost its pinned base'
      return 3
    }
  generation="$(ntm_workspace::generation "$root")" || return 3
  [[ "$(printf '%s\n' "$lane" | jq -r '.generation // empty')" == "$generation" ||
  "$(printf '%s\n' "$lane" | jq -r '.generation // empty')" == '' ]] \
    || {
      ntm_workspace::error 'checkout generation changed'
      return 3
    }
  policy="$(ntm_workspace::policy "$project")" || return 3
  printf '%s\n' "$workspace" | jq -e --argjson policy "$policy" \
    '.policy_authority == $policy.authority and (.policy_sha256 // "") == $policy.sha256' >/dev/null || {
    ntm_workspace::error 'effective policy changed after planning'
    return 3
  }
  if printf '%s\n' "$workspace" | jq -e 'has("optional_presence")' >/dev/null; then
    for key_name in agents policy manifest; do
      case "$key_name" in
        agents) path=AGENTS.md ;;
        policy) path=.ntm/policy.yaml ;;
        manifest) path=.ntm/worktree-inputs.json ;;
      esac
      expected="$(printf '%s\n' "$workspace" | jq -r --arg key "$key_name" '.optional_presence[$key]')" || return 3
      present=false
      [[ ! -e "${root}/${path}" && ! -L "${root}/${path}" ]] || present=true
      [[ "$expected" == "$present" ]] || {
        ntm_workspace::error 'optional launch input presence changed in checkout'
        return 3
      }
    done
  fi
  # Required policies/skills are launch inputs, not worker-editable resources.
  while IFS=$'\t' read -r path blob; do
    [[ -n "$path" ]] || continue
    chain="$(ntm_workspace::resource_chain "$root" "$base" "$path")" || {
      ntm_workspace::error 'required resource drift in checkout'
      return 3
    }
    [[ "$(printf '%s\n' "$chain" | jq -r '.[0].blob')" == "$blob" ]] || {
      ntm_workspace::error 'required resource drift in checkout'
      return 3
    }
  done <<<"$(printf '%s\n' "$workspace" | jq -r '.resources[] | [.path,.blob] | @tsv')"
  printf '%s\n' "$generation"
}

# Observe the native key from the pane's actual checkout, never its model/slot.
# tmux's CWD is authoritative here; status working_directory is only the session.
ntm_workspace::observe() {
  local file="$1" status="$2" workspace pane started cwd lane root generation title key session seen='[]' lanes='[]'
  workspace="${3:-}"
  if [[ -z "$workspace" ]]; then workspace="$(ntm_workspace::load "$file")" || return; fi
  [[ "$workspace" != null ]] || {
    printf 'null\n'
    return 0
  }
  session="$(printf '%s\n' "$workspace" | jq -r '.session')"
  [[ "$(printf '%s\n' "$status" | jq -r '.session')" == "$(printf '%s\n' "$workspace" | jq -r '.session')" ]] || return 3
  while IFS=$'\t' read -r pane started; do
    [[ "$pane" =~ ^%[0-9]+$ && -n "$started" ]] || return 3
    cwd="$(env -u AGENT_MAIL_BEARER_TOKEN -u HTTP_BEARER_TOKEN -u AGENT_MAIL_TOKEN -u AGENT_MAIL_SENDER_TOKEN \
      tmux display-message -p -t "$pane" '#{pane_current_path}')" || return 3
    [[ -d "$cwd" && ! -L "$cwd" && "$(cd "$cwd" && pwd -P)" == "$cwd" ]] || return 3
    root="$(git -C "$cwd" rev-parse --show-toplevel)" || return 3
    lane="$(printf '%s\n' "$workspace" | jq -ce --arg root "$root" '[.lanes[] | select(.execution_root == $root)] | select(length == 1) | .[0]')" \
      || {
        ntm_workspace::error 'pane is outside its planned native checkout'
        return 3
      }
    key="$(printf '%s\n' "$lane" | jq -r '.native_key')"
    title="$(printf '%s\n' "$status" | jq -r --arg pane "$pane" '.panes[] | select(.pane_id == $pane) | .title // empty')"
    [[ "$title" == "${session}__${key}" || "$title" == "${session}__${key}_"* ]] \
      || {
        ntm_workspace::error 'native pane title/key does not match its checkout'
        return 3
      }
    if printf '%s\n' "$seen" | jq -e --arg root "$root" 'index($root) != null' >/dev/null; then
      ntm_workspace::error 'two panes resolve to the same native checkout'
      return 3
    fi
    if [[ "$(printf '%s\n' "$lane" | jq -r '.pane_id // empty')" != '' ]]; then
      printf '%s\n' "$lane" | jq -e --arg pane "$pane" --arg started "$started" \
        '.pane_id == $pane and .pane_started_at == $started' >/dev/null \
        || {
          ntm_workspace::error 'pane generation changed without a recovery receipt'
          return 3
        }
    fi
    generation="$(ntm_workspace::verify_lane "$workspace" "$lane")" || return
    seen="$(printf '%s\n' "$seen" | jq -c --arg root "$root" '. + [$root]')" || return 1
    lanes="$(printf '%s\n' "$lanes" | jq -c --argjson lane "$lane" --arg gen "$generation" \
      --arg pane "$pane" --arg started "$started" '. + [$lane + {generation:$gen,pane_id:$pane,pane_started_at:$started}]')" || return 1
  done <<<"$(printf '%s\n' "$status" | jq -r '.panes[] | select(.type != "user") | [.pane_id,.pane_started_at] | @tsv')"
  printf '%s\n' "$workspace" | jq -c --argjson lanes "$lanes" \
    '.lanes |= map(. as $old | (first($lanes[] | select(.native_key == $old.native_key)) // $old))'
}
