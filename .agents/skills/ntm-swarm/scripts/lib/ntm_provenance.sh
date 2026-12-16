#!/usr/bin/env bash
# Source observations for cooperating workers; Bash 3.2. All output is JSON.
# ntm-scoped-tree-v1 hashes the format name and NUL followed by records sorted
# by LC_ALL=C path. Each is TYPE NUL PATH NUL EXEC NUL PAYLOAD NUL. TYPE is F,
# D, L or M (missing explicit scope); EXEC is 1 when any file execute bit is
# set, 0 otherwise, and '-' for non-files;
# PAYLOAD is lowercase SHA-256 of file bytes or link target, or '-' for D/M.
# Paths and link targets outside printable ASCII are reported as unsupported.

ntm_provenance::_sha() {
  local sum
  if command -v shasum >/dev/null 2>&1; then
    sum="$(shasum -a 256)" || return 1
  else sum="$(sha256sum)" || return 1; fi
  printf '%s' "${sum%% *}"
}

ntm_provenance::_reason() {
  _np_reasons="$(printf '%s\n' "$_np_reasons" | jq -c --arg r "$1" 'if index($r) then . else .+[$r] end')" || return 1
  [[ "$_np_state" == unstable ]] || _np_state=partial
}

ntm_provenance::_git() {
  git --no-optional-locks --no-lazy-fetch -c core.fsmonitor=false -c core.untrackedCache=false -C "$_np_root" "$@"
}

ntm_provenance::_stat() {
  local output
  output="$(stat -f '%d:%i:%z:%m:%c:%p' "$1" 2>/dev/null)" || output="$(stat -c '%d:%i:%s:%Y:%Z:%f' "$1" 2>/dev/null)" || return 1
  printf '%s\n' "$output"
}

ntm_provenance::_mode() {
  local output
  output="$(stat -f '%Lp' "$1" 2>/dev/null)" || output="$(stat -c '%a' "$1" 2>/dev/null)" || return 1
  printf '%s\n' "$output"
}

ntm_provenance::_size() {
  local output
  output="$(stat -f '%z' "$1" 2>/dev/null)" || output="$(stat -c '%s' "$1" 2>/dev/null)" || return 1
  printf '%s\n' "$output"
}

# Avoid processing control/non-ASCII bytes before JSON and line sorting.
ntm_provenance::_ascii() {
  [[ "$1" != *[!\ -\~]* ]]
}

ntm_provenance::_walk() {
  local pass="$1" scope_path item relative base parent part rest current flag payload
  local before after size target rc nested mode gitmode gitblob snap_size count=0 bytes=0 enumerated=0
  : >"$_np_work/records.$pass" || return 1
  : >"$_np_work/git.$pass" || return 1
  : >"$_np_work/list.$pass" || return 1
  while IFS= read -r scope_path; do
    scope_path="${scope_path%/}"
    [[ -n "$scope_path" && "$scope_path" != /* && "$scope_path" != *\\* ]] || {
      ntm_provenance::_reason invalid_scope
      continue
    }
    case "/$scope_path/" in */../* | */./* | *//*)
      ntm_provenance::_reason invalid_scope
      continue
      ;;
    esac
    ntm_provenance::_ascii "$scope_path" || {
      ntm_provenance::_reason unsupported_name
      continue
    }
    current="$_np_root"
    rest="$scope_path"
    parent=''
    while [[ "$rest" == */* ]]; do
      part="${rest%%/*}"
      rest="${rest#*/}"
      current="$current/$part"
      if [[ -L "$current" ]]; then
        parent=bad
        break
      fi
    done
    [[ "$parent" != bad ]] || {
      ntm_provenance::_reason symlink_ancestor
      continue
    }
    if ((enumerated >= _np_max_entries)); then
      ntm_provenance::_reason entry_limit
      break
    fi
    enumerated=$((enumerated + 1))
    printf '%s\0' "$_np_root/$scope_path" >>"$_np_work/list.$pass" || return 1
    size="$(wc -c <"$_np_work/list.$pass")" || return 1
    if ((size > 1048576)); then
      ntm_provenance::_reason traversal_limit
      break
    fi
  done < <(printf '%s\n' "$_np_scope" | jq -r '.[]')
  # NUL read is supported by Bash 3.2; newline-delimited sorting is safe only
  # after the strict printable-ASCII check. Duplicate paths are removed later.
  # The queue has separate read and append descriptors; only admitted children
  # are appended and the entry limit bounds growth. This is intentional.
  # shellcheck disable=SC2094
  while IFS= read -r -d '' item; do
    relative="${item#"$_np_root/"}"
    ntm_provenance::_ascii "$relative" || {
      ntm_provenance::_reason unsupported_name
      continue
    }
    case "/$relative/" in */.git/* | */.env/* | */.env.*/*)
      ntm_provenance::_reason excluded_sensitive
      continue
      ;;
    esac
    base="${relative##*/}"
    case "$base" in .git | .env | .env.*)
      ntm_provenance::_reason excluded_sensitive
      continue
      ;;
    esac
    # Ignore policy is applied before reading source content. Non-repositories
    # have unknown ignore coverage and cannot produce a complete fingerprint.
    if [[ "$_np_git_ok" == 1 ]]; then
      if ntm_provenance::_git check-ignore --no-index -q -- "$relative" 2>/dev/null; then
        ntm_provenance::_reason ignored_scope
        continue
      else
        rc=$?
        ((rc == 1)) || {
          ntm_provenance::_reason ignore_unavailable
          continue
        }
      fi
    else
      ntm_provenance::_reason ignore_unavailable
      continue
    fi
    # Skip nested repositories without examining their contents. A walk may
    # already have enumerated names; no file bytes have been read at this point.
    current="$_np_root"
    rest="$relative"
    nested=0
    parent=''
    while [[ "$rest" == */* ]]; do
      part="${rest%%/*}"
      rest="${rest#*/}"
      current="$current/$part"
      if [[ -L "$current" ]]; then
        parent=bad
        break
      fi
      if [[ -e "$current/.git" || -L "$current/.git" ]]; then
        nested=1
        break
      fi
    done
    [[ "$parent" != bad ]] || {
      ntm_provenance::_reason symlink_ancestor
      continue
    }
    if [[ -d "$item" && (-e "$item/.git" || -L "$item/.git") ]]; then nested=1; fi
    ((nested == 0)) || {
      ntm_provenance::_reason nested_repository
      continue
    }
    if [[ -L "$item" ]]; then
      before="$(ntm_provenance::_stat "$item")" || {
        ntm_provenance::_reason unreadable
        continue
      }
      readlink -n "$item" >"$_np_work/link" || {
        ntm_provenance::_reason unreadable
        continue
      }
      size="$(wc -c <"$_np_work/link")" || return 1
      ((size <= _np_max_bytes - _np_consumed)) || {
        ntm_provenance::_reason byte_limit
        break
      }
      _np_consumed=$((_np_consumed + size))
      target="$(cat "$_np_work/link")" || return 1
      ((${#target} == size)) || {
        ntm_provenance::_reason unsupported_link
        continue
      }
      ntm_provenance::_ascii "$target" || {
        ntm_provenance::_reason unsupported_link
        continue
      }
      payload="$(printf '%s' "$target" | ntm_provenance::_sha)" || return 1
      gitblob="$(ntm_provenance::_git hash-object --stdin --no-filters <"$_np_work/link" 2>/dev/null)" || _np_index_ok=0
      gitmode=120000
      bytes=$((bytes + size))
      after="$(ntm_provenance::_stat "$item")" || after=''
      [[ "$before" == "$after" ]] || _np_state=unstable
      kind=L
      flag=-
    elif [[ -f "$item" ]]; then
      before="$(ntm_provenance::_stat "$item")" || {
        ntm_provenance::_reason unreadable
        continue
      }
      size="$(ntm_provenance::_size "$item")" || {
        ntm_provenance::_reason unreadable
        continue
      }
      [[ "$size" =~ ^[0-9]+$ ]] || {
        ntm_provenance::_reason unreadable
        continue
      }
      ((size <= _np_max_bytes - _np_consumed)) || {
        ntm_provenance::_reason byte_limit
        break
      }
      if ((size == 0)); then
        : <"$item" >"$_np_work/bytes"
      else head -c "$size" "$item" >"$_np_work/bytes"; fi || {
        ntm_provenance::_reason unreadable
        continue
      }
      _np_consumed=$((_np_consumed + size))
      snap_size="$(wc -c <"$_np_work/bytes")" || return 1
      if ((snap_size != size)); then
        _np_state=unstable
        continue
      fi
      payload="$(ntm_provenance::_sha <"$_np_work/bytes")" || return 1
      gitblob="$(ntm_provenance::_git hash-object --stdin --no-filters <"$_np_work/bytes" 2>/dev/null)" || _np_index_ok=0
      after="$(ntm_provenance::_stat "$item")" || after=''
      [[ "$before" == "$after" ]] || _np_state=unstable
      mode="$(ntm_provenance::_mode "$item")" || {
        ntm_provenance::_reason unreadable
        continue
      }
      [[ "$mode" =~ ^[0-7]+$ ]] || {
        ntm_provenance::_reason unreadable
        continue
      }
      flag=0
      (((8#$mode & 8#111) != 0)) && flag=1
      if (((8#$mode & 8#100) != 0)); then gitmode=100755; else gitmode=100644; fi
      bytes=$((bytes + size))
      kind=F
    elif [[ -d "$item" ]]; then
      kind=D
      flag=-
      payload=-
      # Only list immediate children after this directory passed all exclusion
      # checks. Appending to the NUL queue bounds the entire traversal.
      rm -f "$_np_work/enumeration-limit"
      if ! find "$item" -mindepth 1 -maxdepth 1 -print0 \
        | (
          while IFS= read -r -d '' parent; do
            if ((enumerated >= _np_max_entries)); then
              : >"$_np_work/enumeration-limit"
              break
            fi
            enumerated=$((enumerated + 1))
            printf '%s\0' "$parent" || exit 1
          done
          printf '%s\n' "$enumerated" >"$_np_work/enumerated"
        ) >>"$_np_work/list.$pass"; then
        [[ -e "$_np_work/enumeration-limit" ]] || {
          ntm_provenance::_reason unreadable
          continue
        }
      fi
      enumerated="$(cat "$_np_work/enumerated")" || return 1
      [[ ! -e "$_np_work/enumeration-limit" ]] || ntm_provenance::_reason entry_limit
      size="$(wc -c <"$_np_work/list.$pass")" || return 1
      if ((size > 1048576)); then
        ntm_provenance::_reason traversal_limit
        break
      fi
    elif [[ ! -e "$item" ]]; then
      kind=M
      flag=-
      payload=-
    else
      ntm_provenance::_reason unsupported_type
      continue
    fi
    if ((count >= _np_max_entries)); then
      ntm_provenance::_reason entry_limit
      break
    fi
    count=$((count + 1))
    printf '%s\t%s\t%s\t%s\n' "$kind" "$relative" "$flag" "$payload" >>"$_np_work/records.$pass" || return 1
    if [[ "$kind" == F || "$kind" == L ]]; then
      printf '%s\t%s\t%s\n' "$relative" "$gitmode" "$gitblob" >>"$_np_work/git.$pass" || return 1
    fi
  done <"$_np_work/list.$pass"
  sort -t "$(printf '\t')" -k2,2 -u "$_np_work/records.$pass" >"$_np_work/sorted.$pass" || return 1
  _np_count=$count
  _np_bytes=$bytes
  {
    printf 'ntm-scoped-tree-v1\0'
    while IFS="$(printf '\t')" read -r kind relative flag payload; do
      printf '%s\0%s\0%s\0%s\0' "$kind" "$relative" "$flag" "$payload"
    done <"$_np_work/sorted.$pass"
  } | ntm_provenance::_sha
}

# Avoid worktree-reading Git status; compare index to HEAD and enumerate only
# untracked names. This cannot establish unstaged state, which remains null.
ntm_provenance::_git_flags() {
  local size rc
  _np_flag_staged=null
  _np_flag_untracked=null
  if ntm_provenance::_git --literal-pathspecs diff --cached --quiet --no-ext-diff --no-textconv -- "${scope_args[@]}" 2>/dev/null; then
    _np_flag_staged=false
  else
    rc=$?
    ((rc == 1)) || return 1
    _np_flag_staged=true
  fi
  ntm_provenance::_git --literal-pathspecs ls-files --others --exclude-standard -z -- "${scope_args[@]}" 2>/dev/null | head -c 1048577 >"$_np_work/untracked" || return 1
  size="$(wc -c <"$_np_work/untracked")" || return 1
  ((size <= 1048576)) || return 1
  if ((size == 0)); then _np_flag_untracked=false; else _np_flag_untracked=true; fi
}

ntm_provenance::_index_inventory() {
  local destination="$1" size entry header path mode oid stage count=0
  ntm_provenance::_git --literal-pathspecs ls-files --stage -z -- "${scope_args[@]}" 2>/dev/null | head -c 1048577 >"$_np_work/index.raw" || return 1
  size="$(wc -c <"$_np_work/index.raw")" || return 1
  ((size <= 1048576)) || return 1
  : >"$destination" || return 1
  while IFS= read -r -d '' entry; do
    [[ "$entry" == *$'\t'* ]] || return 1
    header="${entry%%$'\t'*}"
    path="${entry#*$'\t'}"
    ntm_provenance::_ascii "$path" || return 1
    mode="${header%% *}"
    header="${header#* }"
    oid="${header%% *}"
    stage="${header#* }"
    [[ "$mode" =~ ^(100644|100755|120000)$ && "$oid" =~ ^([0-9a-f]{40}|[0-9a-f]{64})$ && "$stage" == 0 ]] || return 1
    count=$((count + 1))
    ((count <= _np_max_entries)) || return 1
    printf '%s\t%s\t%s\n' "$path" "$mode" "$oid" >>"$destination" || return 1
  done <"$_np_work/index.raw"
  # Skip-worktree, assume-unchanged and other special index flags change Git's
  # worktree semantics. Do not infer ordinary status for those entries.
  ntm_provenance::_git --literal-pathspecs ls-files -v -z -- "${scope_args[@]}" 2>/dev/null | head -c 1048577 >"$_np_work/index.flags" || return 1
  size="$(wc -c <"$_np_work/index.flags")" || return 1
  ((size <= 1048576)) || return 1
  count=0
  while IFS= read -r -d '' entry; do
    [[ "$entry" == 'H '* ]] || return 1
    count=$((count + 1))
    ((count <= _np_max_entries)) || return 1
  done <"$_np_work/index.flags"
}

# Raw blob comparisons are not equivalent to Git conversion when these
# attributes or autocrlf are active. Report unknown rather than a false status.
ntm_provenance::_raw_attributes() {
  local path="$1" name attr value size count=0
  ntm_provenance::_git check-attr -z filter text eol working-tree-encoding ident -- "$path" 2>/dev/null | head -c 16385 >"$_np_work/attributes" || return 1
  size="$(wc -c <"$_np_work/attributes")" || return 1
  ((size <= 16384)) || return 1
  while IFS= read -r -d '' name; do
    IFS= read -r -d '' attr || return 1
    IFS= read -r -d '' value || return 1
    case "$attr" in filter | text | eol | working-tree-encoding | ident) ;; *) return 1 ;; esac
    [[ "$name" == "$path" && ("$value" == unspecified || "$value" == unset) ]] || return 1
    count=$((count + 1))
  done <"$_np_work/attributes"
  ((count == 5))
}

ntm_provenance::_unstaged() {
  local path mode oid actual_path actual_mode actual_oid found autocrlf filemode symlinks rc empty_oid
  autocrlf="$(ntm_provenance::_git config --get core.autocrlf 2>/dev/null)" || {
    rc=$?
    ((rc == 1)) || return 1
    autocrlf=false
  }
  case "$autocrlf" in false | no | off | 0) ;; *) return 1 ;; esac
  filemode="$(ntm_provenance::_git config --get --bool core.filemode 2>/dev/null)" || {
    rc=$?
    ((rc == 1)) || return 1
    filemode=true
  }
  [[ "$filemode" == true || "$filemode" == false ]] || return 1
  symlinks="$(ntm_provenance::_git config --get --bool core.symlinks 2>/dev/null)" || {
    rc=$?
    ((rc == 1)) || return 1
    symlinks=true
  }
  [[ "$symlinks" == true || "$symlinks" == false ]] || return 1
  # Intent-to-add entries can carry the empty-blob OID but need different
  # status semantics. Avoid a false clean result without reading Git internals.
  empty_oid="$(ntm_provenance::_git hash-object --stdin --no-filters </dev/null 2>/dev/null)" || return 1
  _np_flag_unstaged=false
  while IFS=$'\t' read -r path mode oid; do
    [[ "$oid" != "$empty_oid" ]] || return 1
    [[ "$mode" != 120000 || "$symlinks" == true ]] || return 1
    ntm_provenance::_raw_attributes "$path" || return 1
    found=0
    while IFS=$'\t' read -r actual_path actual_mode actual_oid; do
      [[ "$path" == "$actual_path" ]] || continue
      found=1
      [[ "$oid" == "$actual_oid" ]] || _np_flag_unstaged=true
      if [[ "$mode" != "$actual_mode" ]]; then
        if [[ "$filemode" != false || ("$mode" != 100644 && "$mode" != 100755) || ("$actual_mode" != 100644 && "$actual_mode" != 100755) ]]; then
          _np_flag_unstaged=true
        fi
      fi
      break
    done <"$_np_work/git.2"
    ((found == 1)) || _np_flag_unstaged=true
  done <"$_np_work/index.before"
}

ntm_provenance::_collect() {
  local top common head='' branch='' head_state=unknown comparison=unknown
  local staged=null unstaged=null untracked=null before after scope_path head_after branch_after
  local _np_flag_staged _np_flag_unstaged _np_flag_untracked _np_index_ok=1
  local -a scope_args
  local repository=null fingerprint=null timestamp output_size
  set -o pipefail
  _np_state=complete
  _np_reasons='[]'
  _np_count=0
  _np_bytes=0
  _np_consumed=0
  _np_git_ok=0
  scope_args=()
  if [[ "$_np_invalid_scope" == 0 ]]; then
    while IFS= read -r scope_path; do scope_args+=("$scope_path"); done < <(printf '%s\n' "$_np_scope" | jq -r '.[]')
  else ntm_provenance::_reason unsupported_scope; fi
  top="$(ntm_provenance::_git rev-parse --show-toplevel 2>/dev/null)" || top=''
  if [[ -n "$top" && "$(cd "$top" && pwd -P)" == "$_np_root" ]]; then
    _np_git_ok=1
    common="$(ntm_provenance::_git rev-parse --git-common-dir 2>/dev/null)" || common=''
    case "$common" in /* | '') ;; *) common="$_np_root/$common" ;; esac
    if [[ -n "$common" && -d "$common" ]]; then
      common="$(cd "$common" && pwd -P)" || common=''
      [[ -z "$common" ]] || repository="\"$(printf '%s' "$common" | ntm_provenance::_sha)\""
    fi
    head="$(ntm_provenance::_git rev-parse --verify 'HEAD^{commit}' 2>/dev/null)" || head=''
    branch="$(ntm_provenance::_git symbolic-ref --quiet --short HEAD 2>/dev/null)" || branch=''
    if [[ -n "$branch" && -n "$head" ]]; then
      head_state=branch
    elif [[ -n "$branch" ]]; then
      head_state=unborn
    elif [[ -n "$head" ]]; then head_state=detached; fi
    if [[ -n "$head" ]]; then
      if [[ "$head" == "$_np_revision" ]]; then comparison=match; else comparison=mismatch; fi
    fi
    if [[ "$_np_invalid_scope" == 0 ]] && ntm_provenance::_git_flags; then
      staged="$_np_flag_staged"
      untracked="$_np_flag_untracked"
    else ntm_provenance::_reason git_status_unavailable; fi
    if [[ "$_np_invalid_scope" != 0 ]] || ! ntm_provenance::_index_inventory "$_np_work/index.before"; then _np_index_ok=0; fi
  else ntm_provenance::_reason git_unavailable; fi
  if [[ "$_np_invalid_scope" == 0 ]]; then
    ntm_provenance::_walk 1 >"$_np_work/hash.1" || ntm_provenance::_reason traversal_failed
    before="$(cat "$_np_work/hash.1")" || return 1
    ntm_provenance::_walk 2 >"$_np_work/hash.2" || ntm_provenance::_reason traversal_failed
    after="$(cat "$_np_work/hash.2")" || return 1
    if [[ "$_np_state" == complete && "$before" != "$after" ]]; then _np_state=unstable; fi
  fi
  if [[ "$_np_git_ok" == 1 && "$_np_invalid_scope" == 0 && "$staged" != null ]]; then
    head_after="$(ntm_provenance::_git rev-parse --verify 'HEAD^{commit}' 2>/dev/null)" || head_after=''
    branch_after="$(ntm_provenance::_git symbolic-ref --quiet --short HEAD 2>/dev/null)" || branch_after=''
    [[ "$head" == "$head_after" && "$branch" == "$branch_after" ]] || _np_state=unstable
    if ntm_provenance::_git_flags; then
      [[ "$staged" == "$_np_flag_staged" && "$untracked" == "$_np_flag_untracked" ]] || _np_state=unstable
    else ntm_provenance::_reason git_status_unavailable; fi
    if [[ "$_np_index_ok" == 1 ]]; then
      if ntm_provenance::_index_inventory "$_np_work/index.after"; then
        cmp -s "$_np_work/index.before" "$_np_work/index.after" || _np_state=unstable
      else _np_index_ok=0; fi
    fi
  fi
  if [[ "$_np_git_ok" == 1 && "$_np_index_ok" == 1 && "$_np_state" == complete ]] && ntm_provenance::_unstaged; then
    unstaged="$_np_flag_unstaged"
  else
    _np_reasons="$(printf '%s\n' "$_np_reasons" | jq -c 'if index("unstaged_unavailable") then . else .+["unstaged_unavailable"] end')" || return 1
  fi
  if [[ "$_np_state" == unstable ]]; then
    _np_reasons="$(printf '%s\n' "$_np_reasons" | jq -c 'if index("observed_change") then . else .+["observed_change"] end')" || return 1
  elif [[ "$_np_state" == complete ]]; then
    fingerprint="$(jq -nc --argjson scope "$_np_scope" --arg value "$after" '{algorithm:"sha256",format:"ntm-scoped-tree-v1",scope:$scope,value:$value}')" || return 1
  fi
  timestamp="$(date -u '+%Y-%m-%dT%H:%M:%SZ')" || return 1
  jq -nc --arg state "$_np_state" --arg phase "$_np_phase" --argjson assignment "$_np_assignment" \
    --arg root "$_np_root_hash" --argjson repository "$repository" --argjson scope "$_np_scope" \
    --arg captured "$timestamp" --arg head "$head" --arg branch "$branch" --arg head_state "$head_state" \
    --argjson staged "$staged" --argjson unstaged "$unstaged" --argjson untracked "$untracked" \
    --arg revision "$_np_revision" --arg comparison "$comparison" --argjson fingerprint "$fingerprint" \
    --argjson entries "$_np_count" --argjson bytes "$_np_bytes" --argjson reasons "$_np_reasons" \
    '{state:$state,phase:$phase,assignment:$assignment,root_sha256:$root,repository_sha256:$repository,
      repository_alias:null,worktree_alias:null,scope:$scope,captured_at:$captured,collector:"ntm-source/1",
      git:{head:($head|if . == "" then null else . end),branch:($branch|if . == "" then null else . end),
        head_state:$head_state,staged:$staged,unstaged:$unstaged,untracked:$untracked},fingerprint:$fingerprint,
      expected:{revision:$revision,revision_comparison:$comparison,snapshot_comparison:"not_comparable"},
      counts:{entries:$entries,bytes:$bytes},limitations:$reasons}' >"$_np_work/result" || return 1
  output_size="$(wc -c <"$_np_work/result")" || return 1
  ((output_size <= _np_max_output)) || return 1
}

ntm_provenance::_prepare() {
  local assignment_size
  head -c 65537 "$1" >"$_np_work/assignment" || return 65
  assignment_size="$(wc -c <"$_np_work/assignment")" || return 70
  ((assignment_size <= 65536)) || return 65
  _np_root_hash="$(printf '%s' "$_np_root" | ntm_provenance::_sha)" || return 70
  _np_scope="$(jq -ce '.scope | select(type == "array" and length > 0 and length <= 30 and all(.[]; type == "string" and length > 0 and length <= 512))' "$_np_work/assignment")" || return 65
  _np_invalid_scope=0
  printf '%s\n' "$_np_scope" | jq -e 'all(.[]; test("^[ -~]+$") and (test("^/|//|(^|/)\\.\\.?(/|$)|\\\\") | not))' >/dev/null || _np_invalid_scope=1
  _np_assignment="$(jq -ce '{run_id,lane,round,nonce} | select((.run_id|type)=="string" and (.lane|type)=="string" and (.round|type)=="number" and (.nonce|test("^[0-9a-f]{32}$")))' "$_np_work/assignment")" || return 65
  _np_revision="$(jq -er '.source.revision | select(test("^([0-9a-f]{40}|[0-9a-f]{64})$"))' "$_np_work/assignment")" || return 65
  jq -nc --arg phase "$_np_phase" --argjson assignment "$_np_assignment" --arg root "$_np_root_hash" \
    --argjson scope "$_np_scope" --arg revision "$_np_revision" \
    '{phase:$phase,assignment:$assignment,root_sha256:$root,scope:$scope,revision:$revision}' >"$_np_work/header.tmp" || return 70
  mv "$_np_work/header.tmp" "$_np_work/header" || return 70
  ntm_provenance::_collect
}

# Public entry point. A private subshell owns its process group and scratch.
ntm_provenance::capture() (
  local file="${1:-}" _np_root="${2:-}" _np_phase="${3:-}" _np_work=''
  local _np_scope _np_invalid_scope _np_assignment _np_revision _np_root_hash _np_state _np_reasons
  local _np_count _np_bytes _np_consumed _np_git_ok _np_max_entries=1000 _np_max_bytes=67108864
  local _np_max_output=262144 timeout=60 value name max child timer rc=0 tmpbase
  [[ $# == 3 && ("$_np_phase" == start || "$_np_phase" == finish) ]] || return 64
  [[ -f "$file" && -d "$_np_root" ]] || return 65
  _np_root="$(cd "$_np_root" && pwd -P)" || return 65
  for name in ENTRIES BYTES OUTPUT TIMEOUT; do
    case "$name" in
      ENTRIES)
        value="${NTM_PROVENANCE_TEST_MAX_ENTRIES:-$_np_max_entries}"
        max=$_np_max_entries
        ;;
      BYTES)
        value="${NTM_PROVENANCE_TEST_MAX_BYTES:-$_np_max_bytes}"
        max=$_np_max_bytes
        ;;
      OUTPUT)
        value="${NTM_PROVENANCE_TEST_MAX_OUTPUT:-$_np_max_output}"
        max=$_np_max_output
        ;;
      TIMEOUT)
        value="${NTM_PROVENANCE_TEST_TIMEOUT:-$timeout}"
        max=$timeout
        ;;
    esac
    [[ "$value" =~ ^[0-9]+$ ]] && ((value > 0 && value <= max)) || return 65
    case "$name" in ENTRIES) _np_max_entries=$value ;; BYTES) _np_max_bytes=$value ;; OUTPUT) _np_max_output=$value ;; TIMEOUT) timeout=$value ;; esac
  done
  unset GIT_DIR GIT_WORK_TREE GIT_INDEX_FILE GIT_COMMON_DIR GIT_OBJECT_DIRECTORY \
    GIT_ALTERNATE_OBJECT_DIRECTORIES GIT_CONFIG_PARAMETERS GIT_CONFIG_COUNT \
    GIT_CEILING_DIRECTORIES GIT_DISCOVERY_ACROSS_FILESYSTEM GIT_NAMESPACE \
    GIT_EXTERNAL_DIFF GIT_DIFF_OPTS GIT_PREFIX GIT_SHALLOW_FILE GIT_GRAFT_FILE \
    GIT_QUARANTINE_PATH
  export GIT_OPTIONAL_LOCKS=0 GIT_TERMINAL_PROMPT=0 GIT_NO_LAZY_FETCH=1 LC_ALL=C
  tmpbase="$(cd "${TMPDIR:-/tmp}" && pwd -P)" || return 70
  [[ "$_np_root" != / ]] || return 65
  case "$tmpbase/" in "$_np_root/"*) return 65 ;; esac
  _np_work="$(mktemp -d "$tmpbase/ntm-provenance.XXXXXXXX")" || return 70
  _np_work="$(cd "$_np_work" && pwd -P)" || return 70
  trap 'rm -rf -- "$_np_work"' EXIT
  case "$_np_work/" in "$_np_root/"*) return 65 ;; esac
  set -m
  (
    set +m
    ntm_provenance::_prepare "$file"
  ) >"$_np_work/stdout" 2>"$_np_work/stderr" &
  child=$!
  (
    set +m
    sleep "$timeout" || exit 0
    : >"$_np_work/timeout"
    kill -TERM -- "-$child" 2>/dev/null || :
    sleep 1 || exit 0
    kill -KILL -- "-$child" 2>/dev/null || :
  ) >/dev/null 2>&1 &
  timer=$!
  set +m
  wait "$child" 2>/dev/null || rc=$?
  if [[ -e "$_np_work/timeout" ]]; then
    wait "$timer" 2>/dev/null || :
  else
    kill -TERM -- "-$timer" 2>/dev/null || :
    wait "$timer" 2>/dev/null || :
  fi
  if [[ -e "$_np_work/timeout" ]]; then
    # Timeout retains binding and marks all observed values unknown.
    [[ -f "$_np_work/header" ]] || {
      printf '%s\n' 'ntm provenance: capture timed out before binding' >&2
      return 70
    }
    jq -c --arg captured "$(date -u '+%Y-%m-%dT%H:%M:%SZ')" \
      '. as $h | {state:"unknown",phase:$h.phase,assignment:$h.assignment,root_sha256:$h.root_sha256,
       repository_sha256:null,repository_alias:null,worktree_alias:null,scope:$h.scope,captured_at:$captured,
       collector:"ntm-source/1",git:{head:null,branch:null,head_state:"unknown",staged:null,unstaged:null,untracked:null},
       fingerprint:null,expected:{revision:$h.revision,revision_comparison:"unknown",snapshot_comparison:"not_comparable"},
       counts:{entries:0,bytes:0},limitations:["timeout"]}' "$_np_work/header" >"$_np_work/result" || return 70
  elif ((rc != 0)); then return "$rc"; fi
  (($(wc -c <"$_np_work/result") <= _np_max_output)) || return 70
  cat "$_np_work/result"
)
