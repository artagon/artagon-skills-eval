#!/usr/bin/env bash
# Project-contained RESOURCE INVENTORY, never execution readiness.
# Bash 3.2 is a project requirement. Every critical operation checks its status;
# options and cleanup traps belong to the compiler subshell, never its caller.

ntm_worker_resources::_canonical() {
  local path="${1-}"
  [[ -n "$path" && ${#path} -le 4096 ]] || return 1
  [[ ! "$path" =~ [[:cntrl:]] ]] || return 1
  case "/${path}/" in
    *'//'* | *'/./'* | *'/../'* | *'*'* | *'?'* | *'['* | *']'* | *"\\"*) return 1 ;;
  esac
}

# Dynamic compiler locals are private to _compile and its helpers.
ntm_worker_resources::_physical() {
  local path="${1}" part current="$inventory_root"
  [[ -d "$inventory_root" && ! -L "$inventory_root" ]] || return 1
  ntm_worker_resources::_canonical "$path" || return 1
  while [[ -n "$path" ]]; do
    part="${path%%/*}"
    current="${current}/${part}"
    [[ ! -L "$current" && -e "$current" ]] || return 1
    if [[ "$path" == */* ]]; then
      [[ -d "$current" ]] || return 1
      path="${path#*/}"
    else
      path=''
    fi
  done
}

ntm_worker_resources::_stat() {
  if [[ "$stat_style" == bsd ]]; then
    stat -f '%Lp %z' "${1}"
  else
    stat -c '%a %s' -- "${1}"
  fi
}

ntm_worker_resources::_sha256() {
  local result
  if [[ "$sha_tool" == shasum ]]; then
    result=$(shasum -a 256 -- "${1}") || return 1
  else
    result=$(sha256sum -- "${1}") || return 1
  fi
  result="${result%% *}"
  [[ "$result" =~ ^[0-9a-f]{64}$ ]] || return 1
  printf '%s\n' "$result"
}

# Copy at most limit+1 bytes. Reading live files never trusts the Git index,
# assume-unchanged/skip-worktree flags, filters, or a caller-supplied cache.
ntm_worker_resources::_snapshot() {
  local path="${1}" destination="${2}" limit="${3}"
  local before after mode size actual
  ntm_worker_resources::_physical "$path" || return 1
  [[ -f "${inventory_root}/${path}" ]] || return 1
  before=$(ntm_worker_resources::_stat "${inventory_root}/${path}") || return 1
  IFS=' ' read -r mode size <<<"$before"
  [[ "$mode" == 644 || "$mode" == 755 ]] || return 1
  [[ "$size" =~ ^[0-9]+$ && ${#size} -le 9 ]] || return 1
  [[ "$size" -le "$limit" ]] || return 1
  head -c "$((limit + 1))" "${inventory_root}/${path}" >"$destination" || return 1
  actual=$(wc -c <"$destination") || return 1
  [[ "$actual" -eq "$size" && "$actual" -le "$limit" ]] || return 1
  ntm_worker_resources::_physical "$path" || return 1
  [[ -f "${inventory_root}/${path}" ]] || return 1
  after=$(ntm_worker_resources::_stat "${inventory_root}/${path}") || return 1
  [[ "$before" == "$after" ]] || return 1
  resource_mode="0${mode}"
  resource_size="$size"
}

ntm_worker_resources::_read() {
  local path="${1}" purpose="${2}" limit="${3:-4194304}"
  local index tree_index=-1 found=-1 blob
  for ((index = 0; index < ${#resource_paths[@]}; index++)); do
    if [[ "${resource_paths[index]}" == "$path" ]]; then
      found="$index"
      break
    fi
  done
  if [[ "$found" -lt 0 ]]; then
    [[ ${#resource_paths[@]} -lt 2048 ]] || return 1
    for ((index = 0; index < ${#tree_paths[@]}; index++)); do
      if [[ "${tree_paths[index]}" == "$path" ]]; then
        [[ "$tree_index" -lt 0 ]] || return 1
        tree_index="$index"
      fi
    done
    [[ "$tree_index" -ge 0 ]] || return 1
    [[ "${tree_modes[tree_index]}" == 100644 || "${tree_modes[tree_index]}" == 100755 ]] || return 1
    found="${#resource_paths[@]}"
    resource_file="${inventory_tmp}/data.${found}"
    ntm_worker_resources::_snapshot "$path" "$resource_file" "$limit" || return 1
    [[ "100${resource_mode#0}" == "${tree_modes[tree_index]}" ]] || return 1
    blob=$(git -C "$inventory_root" hash-object --no-filters -- "$resource_file") || return 1
    [[ "$blob" == "${tree_oids[tree_index]}" ]] || return 1
    resource_sha=$(ntm_worker_resources::_sha256 "$resource_file") || return 1
    total_bytes=$((total_bytes + resource_size))
    [[ "$total_bytes" -le 33554432 ]] || return 1
    resource_paths[found]="$path"
    resource_modes[found]="$resource_mode"
    resource_shas[found]="$resource_sha"
    resource_blobs[found]="$blob"
  else
    resource_file="${inventory_tmp}/data.${found}"
    resource_mode="${resource_modes[found]}"
    resource_sha="${resource_shas[found]}"
  fi
  jq -cn --arg path "$path" --arg mode "$resource_mode" \
    --arg sha "$resource_sha" --arg blob "${resource_blobs[found]}" --arg purpose "$purpose" \
    '{path:$path,mode:$mode,sha256:$sha,git_blob:$blob,purposes:[$purpose]}' \
    >>"${inventory_tmp}/records" || return 1
}

# jq normally accepts duplicate keys. Streaming paths retain those occurrences.
# Track newly entered paths and container exits before ordinary JSON parsing.
ntm_worker_resources::_json() {
  jq -en --stream '
    reduce inputs as $e ({seen:{},active:[],roots:0};
      if ($e|length)==2 then
        $e[0] as $p |
        if ($p|length)>64 or any($p[];type=="string" and length>256)
          then error("depth or key") else . end |
        if ($p|length)==0 then .roots+=1 else . end |
        reduce range(1;($p|length)+1) as $n (.;
          ($p[0:$n]|tojson) as $k |
          if ($k|length)>4096 then error("path size")
          elif $n<($p|length) and .active[0:$n]==$p[0:$n] then .
          elif .seen[$k] then error("duplicate")
          else .seen[$k]=true end) |
        .active=$p[0:-1] |
        if (.seen|length)>65536 then error("entries") else . end
      else .active=$e[0][0:-2] end) | true
  ' "${1}" >/dev/null || return 1
  jq -es 'length==1' "${1}" >/dev/null || return 1
}

ntm_worker_resources::_walk() {
  local root="${1}" path relative mode size count=0 directories=0
  ntm_worker_resources::_physical "$root" || return 1
  [[ -d "${inventory_root}/${root}" ]] || return 1
  # The stream itself is capped before it reaches disk. pipefail detects find
  # failures, including traversal errors and an over-limit broken pipe.
  find "${inventory_root}/${root}" -path "${inventory_root}/${root}/evals" -prune -o -print0 \
    | head -c 1048577 >"${inventory_tmp}/walk" || return 1
  size=$(wc -c <"${inventory_tmp}/walk") || return 1
  [[ "$size" -le 1048576 ]] || return 1
  : >"${inventory_tmp}/actual" || return 1
  while IFS= read -r -d '' path; do
    count=$((count + 1))
    [[ "$count" -le 4096 && ! -L "$path" ]] || return 1
    if [[ "$path" != "${inventory_root}/${root}" ]]; then
      relative="${path#"${inventory_root}/${root}/"}"
      ntm_worker_resources::_canonical "$relative" || return 1
    fi
    if [[ -d "$path" ]]; then
      directories=$((directories + 1))
      [[ "$directories" -le 256 ]] || return 1
    else
      [[ -f "$path" ]] || return 1
      relative="${path#"${inventory_root}/${root}/"}"
      ntm_worker_resources::_canonical "$relative" || return 1
      jq -cn --arg path "$relative" '$path' >>"${inventory_tmp}/actual" || return 1
    fi
  done <"${inventory_tmp}/walk"
  jq -es --slurpfile expected "${inventory_tmp}/expected" \
    'sort==($expected[0]|sort)' "${inventory_tmp}/actual" >/dev/null || return 1
}

ntm_worker_resources::_skill() {
  local node="${1}" root discovery parent target path map plugin manifest map_file manifest_file
  local source destination expected_mode expected_sha upstream upstream_file
  root=$(jq -er --arg node "$node" '.skills[$node].root' "${inventory_tmp}/profile") || return 1
  discovery=$(jq -er --arg node "$node" '.skills[$node].discovery' "${inventory_tmp}/profile") || return 1
  ntm_worker_resources::_physical "$root" || return 1
  [[ -d "${inventory_root}/${root}" ]] || return 1
  parent="${discovery%/*}"
  [[ "$parent" != "$discovery" ]] || return 1
  ntm_worker_resources::_physical "$parent" || return 1
  target=$(cd -- "${inventory_root}/${discovery}" && pwd -P) || return 1
  [[ "$target" == "${inventory_root}/${root}" ]] || return 1
  jq -c --arg node "$node" '.skills[$node].authored' "${inventory_tmp}/profile" \
    >"${inventory_tmp}/expected" || return 1
  if jq -e --arg node "$node" '.skills[$node]|has("bundles")' "${inventory_tmp}/profile" >/dev/null; then
    map=$(jq -er --arg node "$node" '.skills[$node].bundles.runtime_map' "${inventory_tmp}/profile") || return 1
    plugin=$(jq -er --arg node "$node" '.skills[$node].bundles.plugin' "${inventory_tmp}/profile") || return 1
    manifest=$(jq -er --arg node "$node" '.skills[$node].bundles.manifest' "${inventory_tmp}/profile") || return 1
    ntm_worker_resources::_read "$map" provenance || return 1
    map_file="$resource_file"
    ntm_worker_resources::_json "$map_file" || return 1
    ntm_worker_resources::_read "$manifest" provenance || return 1
    manifest_file="$resource_file"
    ntm_worker_resources::_json "$manifest_file" || return 1
    # A map bundle applies to every generated skill in that plugin. Only rows
    # for this selected skill are compared, then checked against live sources.
    jq -e --arg node "$node" --arg plugin "$plugin" --slurpfile manifest "$manifest_file" \
      "$jq_defs"'
      .plugins[$plugin] as $map | $manifest[0] as $m |
      ($map|type)=="object" and ($map.root|path) and
      ($map.skill_bundles|type)=="array" and ($map.skill_bundles|length)<=512 and
      all($map.skill_bundles[]; exact(["source","destination","mode"];[]) and
        (.source|path) and (.destination|path) and (.mode=="0644" or .mode=="0755")) and
      ($m.bundles|type)=="array" and ($m.bundles|length)<=4096 and
      ($m.skills|type)=="array" and ($m.skills|length)<=256 and
      ([$m.skills[]|select(.name==$node)]|length)==1 and
      all($m.bundles[]|select(.skill==$node); exact(["skill","source","destination","mode","sha256"];[]) and
        (.source|path) and (.destination|path) and (.sha256|sha) and (.mode=="0644" or .mode=="0755")) and
      ([$map.skill_bundles[].destination]|unique|length)==($map.skill_bundles|length) and
      ([$m.bundles[]|select(.skill==$node)|.destination]|unique|length)==([$m.bundles[]|select(.skill==$node)]|length) and
      ([$map.skill_bundles[]|{source,destination,mode}]|sort_by(.destination))==
      ([$m.bundles[]|select(.skill==$node)|{source,destination,mode}]|sort_by(.destination))
    ' "$map_file" >/dev/null || return 1
    ntm_worker_resources::_read "${root}/SKILL.md" resource || return 1
    jq -e --arg node "$node" --arg sha "$resource_sha" \
      '[.skills[]|select(.name==$node)][0].sha256==$sha' "$manifest_file" >/dev/null || return 1
    jq -r --arg node "$node" --arg plugin "$plugin" --slurpfile map "$map_file" \
      '.bundles[]|select(.skill==$node)|[$map[0].plugins[$plugin].root+"/"+.source,.destination,.mode,.sha256]|@tsv' \
      "$manifest_file" >"${inventory_tmp}/bundles" || return 1
    while IFS=$'\t' read -r source destination expected_mode expected_sha; do
      ntm_worker_resources::_read "$source" provenance || return 1
      [[ "$resource_sha" == "$expected_sha" && "$resource_mode" == "$expected_mode" ]] || return 1
      ntm_worker_resources::_read "${root}/${destination}" resource || return 1
      [[ "$resource_sha" == "$expected_sha" && "$resource_mode" == "$expected_mode" ]] || return 1
    done <"${inventory_tmp}/bundles"
    jq -c --arg node "$node" --slurpfile manifest "$manifest_file" \
      '.+[$manifest[0].bundles[]|select(.skill==$node)|.destination] |
      if length==(unique|length) then . else error("overlap") end' \
      "${inventory_tmp}/expected" >"${inventory_tmp}/expected.next" || return 1
    mv -- "${inventory_tmp}/expected.next" "${inventory_tmp}/expected" || return 1
  fi
  ntm_worker_resources::_walk "$root" || return 1
  jq -r '.[]' "${inventory_tmp}/expected" >"${inventory_tmp}/authored" || return 1
  while IFS= read -r path; do
    ntm_worker_resources::_read "${root}/${path}" resource || return 1
  done <"${inventory_tmp}/authored"
  if jq -e --arg node "$node" '.skills[$node]|has("upstream")' "${inventory_tmp}/profile" >/dev/null; then
    upstream=$(jq -er --arg node "$node" '.skills[$node].upstream' "${inventory_tmp}/profile") || return 1
    ntm_worker_resources::_read "$upstream" provenance || return 1
    upstream_file="$resource_file"
    ntm_worker_resources::_json "$upstream_file" || return 1
    jq -e "$jq_defs"'
      (.files|type)=="array" and (.files|length)<=4096 and
      all(.files[]; (.path|path) and (.sha256|sha)) and
      ([.files[].path]|unique|length)==(.files|length)
    ' "$upstream_file" >/dev/null || return 1
    jq -r --arg root "${root}/" '.files[]|
      ("plugins/artagon-ripwire/"+.path) as $p|select($p|startswith($root))|[$p,.sha256]|@tsv' \
      "$upstream_file" >"${inventory_tmp}/upstream" || return 1
    [[ -s "${inventory_tmp}/upstream" ]] || return 1
    while IFS=$'\t' read -r path expected_sha; do
      ntm_worker_resources::_read "$path" resource || return 1
      [[ "$resource_sha" == "$expected_sha" ]] || return 1
    done <"${inventory_tmp}/upstream"
  fi
}

ntm_worker_resources::_support() {
  local node="${1}" path map manifest plugin source map_file manifest_file expected_mode expected_sha
  path=$(jq -er --arg node "$node" '.support[$node]' "${inventory_tmp}/profile") || return 1
  ntm_worker_resources::_read "$path" resource || return 1
  if ! jq -e --arg node "$node" 'any(.generated_support[]?;.node==$node)' "${inventory_tmp}/profile" >/dev/null; then
    return 0
  fi
  jq -c --arg node "$node" '.generated_support[]|select(.node==$node)' \
    "${inventory_tmp}/profile" >"${inventory_tmp}/binding" || return 1
  map=$(jq -er '.runtime_map' "${inventory_tmp}/binding") || return 1
  manifest=$(jq -er '.manifest' "${inventory_tmp}/binding") || return 1
  plugin=$(jq -er '.plugin' "${inventory_tmp}/binding") || return 1
  source=$(jq -er '.source' "${inventory_tmp}/binding") || return 1
  ntm_worker_resources::_read "$map" provenance || return 1
  map_file="$resource_file"
  ntm_worker_resources::_json "$map_file" || return 1
  ntm_worker_resources::_read "$manifest" provenance || return 1
  manifest_file="$resource_file"
  ntm_worker_resources::_json "$manifest_file" || return 1
  jq -e --arg plugin "$plugin" --arg source "$source" --arg target "$path" \
    --slurpfile manifest "$manifest_file" "$jq_defs"'
    .plugins[$plugin] as $map | $manifest[0] as $m |
    ($map.root|path) and ($map.entries|type)=="array" and ($map.entries|length)<=4096 and
    ($m.entries|type)=="array" and ($m.entries|length)<=4096 and
    ([$map.entries[]|select(.source==$source and ($map.root+"/"+.destination)==$target)]|length)==1 and
    ([$m.entries[]|select(.source==$source and ($map.root+"/"+.destination)==$target)]|length)==1 and
    ([$map.entries[]|select(.source==$source and ($map.root+"/"+.destination)==$target)][0] as $r |
    [$m.entries[]|select(.source==$source and ($map.root+"/"+.destination)==$target)][0] as $pin |
    ($r|exact(["source","destination","mode"];[]) and (.source|path) and (.destination|path) and
      (.mode=="0644" or .mode=="0755")) and
    ($pin|exact(["source","destination","mode","sha256"];[]) and (.sha256|sha)) and
    ($map.root+"/"+$r.destination)==$target and
    ($r==($pin|{source,destination,mode})))
  ' "$map_file" >/dev/null || return 1
  expected_mode=$(jq -er --arg source "$source" --arg target "$path" --arg plugin "$plugin" \
    --slurpfile map "$map_file" '.entries[]|select(.source==$source and
      ($map[0].plugins[$plugin].root+"/"+.destination)==$target)|.mode' "$manifest_file") || return 1
  expected_sha=$(jq -er --arg source "$source" --arg target "$path" --arg plugin "$plugin" \
    --slurpfile map "$map_file" '.entries[]|select(.source==$source and
      ($map[0].plugins[$plugin].root+"/"+.destination)==$target)|.sha256' "$manifest_file") || return 1
  ntm_worker_resources::_read "$source" provenance || return 1
  [[ "$resource_sha" == "$expected_sha" && "$resource_mode" == "$expected_mode" ]] || return 1
  ntm_worker_resources::_read "$path" resource || return 1
  [[ "$resource_sha" == "$expected_sha" && "$resource_mode" == "$expected_mode" ]] || return 1
}

ntm_worker_resources::_compile() (
  set -o pipefail
  export LC_ALL=C
  # Ignore caller overrides that could redirect read-only Git commands elsewhere.
  unset GIT_DIR GIT_WORK_TREE GIT_INDEX_FILE GIT_OBJECT_DIRECTORY GIT_ALTERNATE_OBJECT_DIRECTORIES
  unset GIT_CONFIG_COUNT GIT_CONFIG_PARAMETERS GIT_COMMON_DIR GIT_NAMESPACE
  export GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_NOSYSTEM=1 GIT_NO_REPLACE_OBJECTS=1
  local inventory_root="${1-}" profile="${2-}" audience="${3-}" role="${4-}"
  [[ "$#" -ge 4 && "$#" -le 68 ]] || return 1
  shift 4
  [[ "$inventory_root" == /* && "$inventory_root" != / && ! "$inventory_root" =~ [[:cntrl:]] ]] || return 1
  local physical head final_head top inventory_tmp stat_style sha_tool
  local entry metadata path mode kind oid index node count=0 total_bytes=0
  local resource_file resource_mode resource_size resource_sha blob closure
  local -a tree_paths=() tree_modes=() tree_oids=()
  local -a resource_paths=() resource_modes=() resource_shas=() resource_blobs=()
  physical=$(cd -- "$inventory_root" && pwd -P) || return 1
  [[ "$physical" == "$inventory_root" ]] || return 1
  ntm_worker_resources::_canonical "$profile" || return 1
  command -v jq >/dev/null || return 1
  command -v git >/dev/null || return 1
  if command -v shasum >/dev/null; then
    sha_tool=shasum
  elif command -v sha256sum >/dev/null; then
    sha_tool=sha256sum
  else return 1; fi
  if stat -f '%Lp %z' "$inventory_root" >/dev/null 2>&1; then
    stat_style=bsd
  elif stat -c '%a %s' -- "$inventory_root" >/dev/null 2>&1; then
    stat_style=gnu
  else return 1; fi
  top=$(git -C "$inventory_root" rev-parse --show-toplevel) || return 1
  [[ "$top" == "$inventory_root" ]] || return 1
  head=$(git -C "$inventory_root" rev-parse --verify HEAD) || return 1
  [[ "$head" =~ ^[0-9a-f]{40}$ || "$head" =~ ^[0-9a-f]{64}$ ]] || return 1
  inventory_tmp=$(mktemp -d "${TMPDIR:-/tmp}/ntm-worker-resources.XXXXXXXX") || return 1
  # Only this freshly created private directory is ever cleaned up.
  trap 'rm -rf -- "${inventory_tmp:?}"' EXIT
  git -C "$inventory_root" ls-tree -rz --full-tree "$head" \
    | head -c 16777217 >"${inventory_tmp}/tree" || return 1
  count=$(wc -c <"${inventory_tmp}/tree") || return 1
  [[ "$count" -le 16777216 ]] || return 1
  while IFS= read -r -d '' entry; do
    index="${#tree_paths[@]}"
    [[ "$index" -lt 65536 && "$entry" == *$'\t'* ]] || return 1
    metadata="${entry%%$'\t'*}"
    path="${entry#*$'\t'}"
    IFS=' ' read -r mode kind oid <<<"$metadata"
    [[ "$oid" =~ ^[0-9a-f]+$ && ${#oid} -eq ${#head} ]] || return 1
    tree_paths[index]="$path"
    if [[ "$kind" == blob ]]; then
      tree_modes[index]="$mode"
    else tree_modes[index]=invalid; fi
    tree_oids[index]="$oid"
  done <"${inventory_tmp}/tree"
  : >"${inventory_tmp}/records" || return 1
  ntm_worker_resources::_read "$profile" provenance 131072 || return 1
  cp -- "$resource_file" "${inventory_tmp}/profile" || return 1
  ntm_worker_resources::_json "${inventory_tmp}/profile" || return 1
  # jq owns these variable expansions; the shell must pass them literally.
  # shellcheck disable=SC2016
  local jq_defs='
    def exact($required;$optional): type=="object" and
      (($required-keys)|length)==0 and ((keys-$required-$optional)|length)==0;
    def id: type=="string" and test("^[a-z][a-z0-9-]{0,63}$");
    def path: type=="string" and length>0 and length<=4096 and
      (test("^/|/$|//|(^|/)\\.\\.?(/|$)|[\\\\*?\\[\\]\u0000-\u001f\u007f]")|not);
    def sha: type=="string" and test("^[0-9a-f]{64}$");
    def unique_array: type=="array" and length==(unique|length);
    def ids: unique_array and length<=128 and all(.[];id);
    def paths: unique_array and length<=512 and all(.[];path);
    def selection: type=="object" and length<=128 and all(to_entries[];(.key|id) and (.value|ids));
    def visit($p;$node):
      if .active[$node] then error("cycle")
      elif .done[$node] then .
      elif ($p.dependencies|has($node)|not) then error("dependency")
      else .active[$node]=true |
        reduce $p.dependencies[$node][] as $d (.;visit($p;$d)) |
        .active[$node]=false | .done[$node]=true end;
    def closure($p;$roots):
      reduce $roots[] as $n ({done:{},active:{}};visit($p;$n))|.done|keys;
  '
  jq -e "$jq_defs"'
    exact(["schema","skills","base","audiences","roles","domains","instructions","dependencies","support","capabilities"];["generated_support"]) and
    .schema=="artagon/ntm-worker-resources/v1" and
    (.skills|type)=="object" and (.skills|length)>0 and (.skills|length)<=128 and
    all(.skills|to_entries[]; (.key|id) and (.value|
      exact(["root","authored","discovery"];["bundles","upstream"]) and
      (.root|path) and (.discovery|path) and (.authored|paths) and (.authored|index("SKILL.md"))!=null and
      (if has("upstream") then (.upstream|path) else true end) and
      (if has("bundles") then (.bundles|exact(["runtime_map","plugin","manifest"];[]) and
        (.runtime_map|path) and (.plugin|id) and (.manifest|path)) else true end))) and
    (.base|ids) and (.base|length)>0 and (.audiences|selection) and (.audiences|keys)==["leaf","parent"] and
    (.roles|selection) and (.roles|length)>0 and (.domains|selection) and
    (.instructions|paths) and (.instructions|length)>0 and
    (.dependencies|selection) and (.support|type)=="object" and (.support|length)<=128 and
    all(.support|to_entries[];(.key|id) and (.value|path)) and
    ([.skills|keys[]]+[.support|keys[]]|length)==([.skills|keys[]]+[.support|keys[]]|unique|length) and
    (.dependencies|keys)==([.skills|keys[]]+[.support|keys[]]|sort) and
    (. as $p | all(.base[],.audiences[][],.roles[][],.domains[][],.dependencies[][];
      . as $node|$p.dependencies|has($node))) and
    (if has("generated_support") then . as $p |
      (.generated_support|type)=="array" and (.generated_support|length)<=128 and
      all(.generated_support[];exact(["node","runtime_map","plugin","manifest","source"];[]) and
        (.node|id) and (.plugin|id) and (.runtime_map|path) and (.manifest|path) and (.source|path) and
        (.node as $n|$p.support|has($n))) and
      ([.generated_support[].node]|unique|length)==(.generated_support|length)
      else true end) and
    (.capabilities|exact(["direct_shell","native_mcp","external_runtime_inputs","execution_authority"];[]) and
      .execution_authority==false and
      (.direct_shell|unique_array) and (.direct_shell|length)<=64 and
      all(.direct_shell[];type=="string" and length>0 and length<=128 and test("^[A-Za-z0-9._/-]+$")) and
      (.native_mcp|unique_array) and (.native_mcp|length)<=128 and
      all(.native_mcp[];type=="string" and length>0 and length<=256 and test("^[A-Za-z0-9._/-]+$")) and
      (.external_runtime_inputs|unique_array) and (.external_runtime_inputs|length)<=32 and
      all(.external_runtime_inputs[];type=="string" and length>0 and length<=1024 and (test("[\u0000-\u001f\u007f]")|not)))
  ' "${inventory_tmp}/profile" >/dev/null || return 1
  for node in "$@"; do
    [[ "$node" =~ ^[a-z][a-z0-9-]{0,63}$ ]] || return 1
  done
  printf '%s\n' "$@" | jq -Rsc 'split("\n")|map(select(length>0))|unique' \
    >"${inventory_tmp}/domains" || return 1
  jq -e --arg audience "$audience" --arg role "$role" --slurpfile domains "${inventory_tmp}/domains" \
    "$jq_defs"'
    . as $p | ($audience=="parent" or $audience=="leaf") and ($role|id) and
    (.roles|has($role)) and all($domains[0][]; . as $d|id and ($p.domains|has($d)))
  ' "${inventory_tmp}/profile" >/dev/null || return 1
  # Validate every declared edge and cycle, then compute the selected closure.
  jq -c --arg audience "$audience" --arg role "$role" --slurpfile domains "${inventory_tmp}/domains" \
    "$jq_defs"'
    . as $p | closure($p;(.dependencies|keys)) |
    [$p.base[],$p.audiences[$audience][],$p.roles[$role][],($domains[0][] as $d|$p.domains[$d][])] |
    closure($p;.)
  ' "${inventory_tmp}/profile" >"${inventory_tmp}/selected" || return 1
  jq -r '.[]' "${inventory_tmp}/selected" >"${inventory_tmp}/nodes" || return 1
  while IFS= read -r node; do
    if jq -e --arg node "$node" '.skills|has($node)' "${inventory_tmp}/profile" >/dev/null; then
      ntm_worker_resources::_skill "$node" || return 1
    else
      ntm_worker_resources::_support "$node" || return 1
    fi
  done <"${inventory_tmp}/nodes"
  jq -r '.instructions[]' "${inventory_tmp}/profile" >"${inventory_tmp}/instructions" || return 1
  while IFS= read -r path; do
    ntm_worker_resources::_read "$path" instruction || return 1
  done <"${inventory_tmp}/instructions"
  jq -cS -s 'sort_by(.path)|group_by(.path)|map(.[0]+{purposes:([.[].purposes[]]|unique)})' \
    "${inventory_tmp}/records" >"${inventory_tmp}/resources.line" || return 1
  # Canonical compact JSON has no trailing LF in the closure hash.
  jq -cjS '.' "${inventory_tmp}/resources.line" >"${inventory_tmp}/resources" || return 1
  closure=$(ntm_worker_resources::_sha256 "${inventory_tmp}/resources") || return 1
  for ((index = 0; index < ${#resource_paths[@]}; index++)); do
    ntm_worker_resources::_snapshot "${resource_paths[index]}" "${inventory_tmp}/recheck" 4194304 || return 1
    [[ "$resource_mode" == "${resource_modes[index]}" ]] || return 1
    blob=$(git -C "$inventory_root" hash-object --no-filters -- "${inventory_tmp}/recheck") || return 1
    [[ "$blob" == "${resource_blobs[index]}" ]] || return 1
  done
  physical=$(cd -- "$inventory_root" && pwd -P) || return 1
  [[ "$physical" == "$inventory_root" ]] || return 1
  final_head=$(git -C "$inventory_root" rev-parse --verify HEAD) || return 1
  [[ "$final_head" == "$head" ]] || return 1
  jq -cnS --arg head "$head" --arg root "$inventory_root" --arg audience "$audience" \
    --arg role "$role" --arg closure "$closure" --slurpfile domains "${inventory_tmp}/domains" \
    --slurpfile nodes "${inventory_tmp}/selected" --slurpfile resources "${inventory_tmp}/resources" \
    --slurpfile profile "${inventory_tmp}/profile" '
    {schema:"artagon/ntm-worker-resource-inventory/v1",authority:"resource-inventory-only",
     head:$head,physical_root:$root,audience:$audience,role:$role,domains:$domains[0],
     selected_nodes:$nodes[0],resources:$resources[0],closure_sha256:$closure,
     declared_capabilities:$profile[0].capabilities,readiness_proven:false}' || return 1
)

# Public API: ROOT PROFILE AUDIENCE ROLE [DOMAIN ...]. PROFILE is root-relative.
# Nothing is emitted on stdout until the complete inventory has passed checks.
ntm_worker_resources::compile() {
  if ntm_worker_resources::_compile "$@" 2>/dev/null; then
    return 0
  fi
  printf '%s\n' 'resource inventory refused' >&2
  return 1
}
