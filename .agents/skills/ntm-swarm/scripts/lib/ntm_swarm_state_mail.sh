#!/usr/bin/env bash
# Agent Mail domain for ntm_swarm_state.sh. Bash 3.2; source without changing options.

readonly NTM_SWARM_MAIL_MAX_BYTES=4194304
readonly NTM_SWARM_MAIL_PROTOCOL='2024-11-05'
readonly NTM_SWARM_MAIL_HEADER_PROTOCOL='2025-06-18'

# Errors are values until the command boundary: callers must be able to compensate.
ntm_swarm_state::_am_error() {
  ntm_am_error="$2"
  return "$1"
}

ntm_swarm_state::_am_log() {
  ntm_swarm_state::eprint "$(ntm_swarm_state::sanitize "$1")"
}

# Never source config.env, or pass its contents to an external program's argv.
ntm_swarm_state::agent_mail_config() {
  local path mode
  path="${NTM_SWARM_AM_CONFIG:-${XDG_CONFIG_HOME:-${HOME}/.config}/mcp-agent-mail/config.env}"
  if [[ ! -e "$path" && ! -L "$path" ]]; then
    printf '{}\n'
    return 0
  fi
  if [[ ! -f "$path" || -L "$path" || ! -O "$path" ]]; then
    printf '%s\n' 'ntm_swarm: error: Agent Mail config.env must be a regular owner-only (0600) file owned by you' >&2
    return 6
  fi
  if mode=$(stat -f '%Lp' "$path" 2>/dev/null); then
    :
  else
    mode=$(stat -c '%a' "$path") || return 6
  fi
  if [[ ! "$mode" =~ ^[0-7]+$ ]] || (((8#${mode} & 077) != 0)); then
    printf '%s\n' 'ntm_swarm: error: Agent Mail config.env must be a regular owner-only (0600) file owned by you' >&2
    return 6
  fi
  # Canonical validator parity, including disabled logging and the storage DB.
  # jq errors contain only fixed key names, never the supplied values.
  local config validation_error
  if config=$(jq -Rsc '
    try (
    def trim: gsub("^\\s+|\\s+$"; "");
    def value:
      trim | if length >= 2 and ((startswith("\u0027") and endswith("\u0027"))
        or (startswith("\"") and endswith("\""))) then .[1:-1] else . end;
    [split("\n")[] | select(test("^\\s*(?:export\\s+)?[A-Z][A-Z0-9_]*\\s*="))
      | capture("^\\s*(?:export\\s+)?(?<key>[A-Z][A-Z0-9_]*)\\s*=(?<value>.*)$")
      | .value |= value] as $entries
    | ["STORAGE_ROOT", "DATABASE_URL", "HTTP_HOST", "HTTP_PORT", "HTTP_PATH",
       "HTTP_BEARER_TOKEN", "HTTP_RBAC_DEFAULT_ROLE", "TOOLS_LOG_ENABLED",
       "HTTP_REQUEST_LOG_ENABLED", "LOG_INCLUDE_TRACE"] as $keys
    | reduce $keys[] as $k ({};
        [$entries[] | select(.key == $k)] as $v
        | if ($v|length) != 1 then error($k + " must appear exactly once")
          else .[$k] = $v[0].value end)
    | . as $c
    | (.STORAGE_ROOT | split("/") | map(select(. != "" and . != ".")) | join("/")) as $root
    | (if (.STORAGE_ROOT|startswith("//")) and (.STORAGE_ROOT|startswith("///")|not)
       then "//" elif (.STORAGE_ROOT|startswith("/")) then "/" else "" end) as $prefix
    | ($prefix + $root + (if $root == "" then "" else "/" end) + "storage.sqlite3") as $db
    | if (.HTTP_BEARER_TOKEN|test("^[A-Za-z0-9._~-]+$")|not)
      then error("HTTP_BEARER_TOKEN is empty or contains unsupported characters") else . end
    | {DATABASE_URL: ("sqlite:///" + $db), HTTP_HOST:"127.0.0.1", HTTP_PORT:"8765",
       HTTP_PATH:"/mcp/", HTTP_RBAC_DEFAULT_ROLE:"writer", TOOLS_LOG_ENABLED:"false",
       HTTP_REQUEST_LOG_ENABLED:"false", LOG_INCLUDE_TRACE:"false"} as $desired
    | reduce ($desired|keys[]) as $k (.;
        if $c[$k] != $desired[$k] then error($k + " does not match the managed runtime") else . end)
    | {HTTP_HOST, HTTP_PORT, HTTP_PATH, HTTP_BEARER_TOKEN}
    ) catch {__ntm_config_error:.}
  ' "$path" 2>/dev/null); then
    if printf '%s\n' "$config" | jq -e 'has("__ntm_config_error")' >/dev/null; then
      # Only these fixed diagnostics may leave the parser. Unknown jq errors
      # are replaced, since they can quote fragments of a secret-bearing file.
      validation_error=$(printf '%s\n' "$config" | jq -r '.__ntm_config_error
        | if test("^(STORAGE_ROOT|DATABASE_URL|HTTP_HOST|HTTP_PORT|HTTP_PATH|HTTP_BEARER_TOKEN|HTTP_RBAC_DEFAULT_ROLE|TOOLS_LOG_ENABLED|HTTP_REQUEST_LOG_ENABLED|LOG_INCLUDE_TRACE) (must appear exactly once|does not match the managed runtime|is empty or contains unsupported characters)$")
          then . else "invalid managed settings" end')
      printf 'ntm_swarm: error: Agent Mail config.env failed canonical validation: %s\n' "$validation_error" >&2
      return 6
    fi
    printf '%s\n' "$config"
  else
    printf '%s\n' 'ntm_swarm: error: Agent Mail config.env failed canonical validation' >&2
    return 6
  fi
}

ntm_swarm_state::agent_mail_tokens() {
  local value config
  for value in "${AGENT_MAIL_BEARER_TOKEN:-}" "${HTTP_BEARER_TOKEN:-}" "${AGENT_MAIL_TOKEN:-}" "${AGENT_MAIL_SENDER_TOKEN:-}"; do
    [[ -z "$value" ]] || printf '%s\n' "$value"
  done
  if config=$(ntm_swarm_state::agent_mail_config 2>/dev/null); then
    printf '%s\n' "$config" | jq -r '.HTTP_BEARER_TOKEN // empty'
  fi
  return 0
}

ntm_swarm_state::_am_config() {
  if [[ -z "${ntm_am_config:-}" ]]; then
    ntm_am_config=$(ntm_swarm_state::agent_mail_config) || return 6
  fi
}

ntm_swarm_state::_am_token() {
  local name value
  ntm_am_token='' ntm_am_token_source=''
  for name in AGENT_MAIL_BEARER_TOKEN HTTP_BEARER_TOKEN AGENT_MAIL_TOKEN; do
    value="${!name:-}"
    if [[ -n "$value" ]]; then
      ntm_am_token="$value" ntm_am_token_source="$name"
      return 0
    fi
  done
  ntm_swarm_state::_am_config || return $?
  ntm_am_token=$(printf '%s\n' "$ntm_am_config" | jq -r '.HTTP_BEARER_TOKEN // ""') || return 6
  [[ -z "$ntm_am_token" ]] || ntm_am_token_source='config.env'
  return 0
}

ntm_swarm_state::_am_url() {
  if [[ -n "${NTM_SWARM_AM_URL:-}" ]]; then
    ntm_am_url="$NTM_SWARM_AM_URL"
  else
    ntm_swarm_state::_am_config || return $?
    ntm_am_url=$(printf '%s\n' "$ntm_am_config" | jq -r '
      if .HTTP_HOST and .HTTP_PORT then "http://" + .HTTP_HOST + ":" + .HTTP_PORT + (.HTTP_PATH // "/mcp/")
      else "http://127.0.0.1:8765/mcp/" end') || return 6
  fi
  ntm_swarm_state::_am_validate_url "$ntm_am_url"
}

ntm_swarm_state::_am_validate_url() {
  local url="$1" authority host port='' part scheme
  scheme=$(printf '%s' "${url%%:*}" | tr '[:upper:]' '[:lower:]')
  case "$scheme" in
    http | https) ;;
    *)
      ntm_swarm_state::_am_error 6 'Agent Mail URL must use http or https'
      return $?
      ;;
  esac
  authority="${url#*://}" authority="${authority%%[/?#]*}"
  if [[ "$authority" == *@* || "$url" == *$'\n'* || "$url" == *$'\r'* || "$url" == *\\* ]]; then
    ntm_swarm_state::_am_error 6 'Agent Mail URL must not embed credentials or control characters'
    return $?
  fi
  case "$authority" in
    \[*\]*)
      host="${authority#\[}" host="${host%%\]*}"
      part="${authority#*\]}"
      [[ -z "$part" || "$part" == :* ]] || {
        ntm_swarm_state::_am_error 6 'invalid Agent Mail URL'
        return $?
      }
      port="${part#:}"
      # IPv6 loopback, including its unabbreviated form. Zone IDs do not
      # designate another interface for ::1; reject them instead of guessing.
      if ! printf '%s\n' "$host" | jq -Re '
        test("^[0:]*1$") and (split("::")|length) <= 2
        and (if contains("::") then (split(":")|map(select(. != ""))|length) < 8
             else (split(":")|length) == 8 end)
        and all(split(":")[]; length <= 4)' >/dev/null; then
        ntm_swarm_state::_am_error 6 'Agent Mail URL must point to a loopback host'
        return $?
      fi
      ;;
    *)
      host="${authority%%:*}"
      [[ "$authority" != *:* ]] || port="${authority#*:}"
      if ! printf '%s\n' "$host" | jq -Re '
        ascii_downcase == "localhost" or
        (test("^127\\.[0-9]+\\.[0-9]+\\.[0-9]+$") and
         all(split(".")[]; (test("^0[0-9]")|not) and (tonumber <= 255)))' >/dev/null; then
        ntm_swarm_state::_am_error 6 'Agent Mail URL must point to a loopback host'
        return $?
      fi
      ;;
  esac
  if [[ -n "$port" ]] && { [[ ! "$port" =~ ^[0-9]+$ ]] || ((${#port} > 5)) || ((10#${port} > 65535)); }; then
    ntm_swarm_state::_am_error 6 'Agent Mail URL has an invalid port'
    return $?
  fi
  ntm_am_health_url="${scheme}://${authority}/healthz"
}

ntm_swarm_state::_am_number() {
  local name="$1" default="$2" zero="$3" raw value
  raw="${!name-${default}}"
  if value=$(printf '%s\n' "$raw" | jq -Rer --arg zero "$zero" '
      gsub("^\\s+|\\s+$"; "") | tonumber
      | select(isfinite and (if $zero == "yes" then . >= 0 else . > 0 end))' 2>/dev/null); then
    printf '%s\n' "$value"
  else
    [[ "$zero" != yes ]] || default='a non-negative number'
    [[ "$zero" == yes ]] || default='a positive number'
    ntm_swarm_state::_am_log "error: ${name} must be ${default}"
    return 64
  fi
}

# curl's config parser receives all sensitive data through stdin. -q disables
# ~/.curlrc, and explicit proxy/redirect/protocol options keep the request local.
ntm_swarm_state::_am_curl_option() {
  local value="$2"
  value="${value//\\/\\\\}" value="${value//\"/\\\"}"
  value="${value//$'\n'/\\n}" value="${value//$'\r'/\\r}" value="${value//$'\t'/\\t}"
  printf '%s = "%s"\n' "$1" "$value"
}

ntm_swarm_state::_am_curl_config() {
  ntm_swarm_state::_am_curl_option url "$1"
  if [[ "$2" != health ]]; then
    ntm_swarm_state::_am_curl_option header 'Content-Type: application/json'
    ntm_swarm_state::_am_curl_option header 'Accept: application/json, text/event-stream'
    ntm_swarm_state::_am_curl_option header "Authorization: Bearer ${ntm_am_token}"
    [[ -z "$ntm_am_session" ]] || ntm_swarm_state::_am_curl_option header "Mcp-Session-Id: ${ntm_am_session}"
    if [[ -n "$ntm_am_protocol" && ! "$ntm_am_protocol" < "$NTM_SWARM_MAIL_HEADER_PROTOCOL" ]]; then
      ntm_swarm_state::_am_curl_option header "MCP-Protocol-Version: ${ntm_am_protocol}"
    fi
    ntm_swarm_state::_am_curl_option data "$2"
  fi
  return 0
}

ntm_swarm_state::_am_sse_event() {
  local event="$1" want="$2" messages
  if ! messages=$(printf '%s' "$event" | jq -sc '
    if length != 1 then error("not one JSON value") else .[0] end
    | if type == "array" then . else [.] end | map(select(type == "object"))' 2>/dev/null); then
    ntm_swarm_state::_am_error 6 'Agent Mail HTTP reply was not valid JSON'
    return $?
  fi
  ntm_am_messages=$(printf '%s\n%s\n' "$ntm_am_messages" "$messages" | jq -sc '.[0] + .[1]') || return 6
  if [[ "$want" != null ]] && printf '%s\n' "$messages" | jq -e --argjson id "$want" 'any(.[]; .id == $id)' >/dev/null; then
    ntm_am_stream_matched=1
  fi
}

# Consume curl incrementally: SSE may keep the connection open after the answer.
# read -n is bounded on Bash 3.2; LC_ALL=C makes its limit a byte limit.
ntm_swarm_state::_am_read_http() {
  local want="$1" cap="$2" health="${3:-0}" line='' fragment='' bytes=0 headers=1 content_type='' body='' event='' status=0 part
  local LC_ALL=C
  ntm_am_messages='[]' ntm_am_stream_matched=0
  while :; do
    line=''
    if IFS= read -r -n 65536 line; then status=0; else status=$?; fi
    bytes=$((bytes + ${#line}))
    # A full -n chunk has not consumed a newline; EOF has no delimiter either.
    if ((status == 0 && ${#line} < 65536)); then bytes=$((bytes + 1)); fi
    if ((bytes > cap)); then
      ntm_swarm_state::_am_error 6 'Agent Mail HTTP reply exceeded the size limit'
      return $?
    fi
    fragment="${fragment}${line}"
    if ((${#line} == 65536)) && ((status == 0)); then continue; fi
    line="${fragment%$'\r'}" fragment=''
    if ((headers)); then
      case "$line" in
        HTTP/*)
          part="${line#* }" ntm_am_http_status="${part%% *}"
          ;;
        '')
          if [[ "$ntm_am_http_status" == 1?? ]]; then
            content_type=''
            continue
          fi
          case "$ntm_am_http_status" in
            2??)
              headers=0
              bytes=0
              ;;
            401 | 403)
              ntm_swarm_state::_am_error 6 "Agent Mail rejected the bearer token (HTTP ${ntm_am_http_status}); set AGENT_MAIL_BEARER_TOKEN"
              return $?
              ;;
            *)
              ntm_swarm_state::_am_error 6 "Agent Mail HTTP error ${ntm_am_http_status:-unknown}"
              return $?
              ;;
          esac
          ;;
        *:*)
          part="${line%%:*}"
          part=$(printf '%s' "$part" | tr '[:upper:]' '[:lower:]')
          case "$part" in
            content-type)
              content_type=$(printf '%s' "${line#*:}" | tr '[:upper:]' '[:lower:]')
              ;;
            mcp-session-id)
              part="${line#*:}"
              part="${part#"${part%%[![:space:]]*}"}"
              [[ -z "$part" ]] || ntm_am_session="$part"
              ;;
          esac
          ;;
      esac
    elif [[ "$content_type" == *text/event-stream* && "$health" == 0 ]]; then
      case "$line" in
        data:*)
          part="${line#data:}" part="${part#"${part%%[![:space:]]*}"}"
          event="${event}${part}"$'\n'
          ;;
        '')
          if [[ -n "$event" ]]; then
            ntm_swarm_state::_am_sse_event "$event" "$want" || return $?
            event=''
            ((ntm_am_stream_matched == 0)) || return 0
          fi
          ;;
      esac
    else
      body="${body}${line}"
      ((status != 0)) || body="$body"$'\n'
    fi
    ((status == 0)) || break
  done
  if ((headers)); then
    ntm_swarm_state::_am_error 6 'Agent Mail HTTP transport failed'
    return $?
  fi
  if [[ "$content_type" == *text/event-stream* && "$health" == 0 ]]; then
    [[ -z "$event" ]] || ntm_swarm_state::_am_sse_event "$event" "$want" || return $?
  elif [[ "$health" == 1 ]]; then
    ntm_am_messages=$(printf '%s' "$body" | jq -sc 'if length == 1 and (.[0]|type) == "object" then . else [] end' 2>/dev/null) || return 6
  elif ! ntm_am_messages=$(printf '%s' "$body" | jq -sc '
      if length == 0 then [] elif length != 1 then error("not one JSON value")
      else .[0] | if type == "array" then . else [.] end | map(select(type == "object")) end'); then
    ntm_swarm_state::_am_error 6 'Agent Mail HTTP reply was not valid JSON'
    return $?
  fi
}

ntm_swarm_state::_am_stop_child() {
  local curl_pid=''
  if [[ "${ntm_am_http_active:-0}" == 1 && -f "${ntm_am_tmp}/curl.pid" ]]; then
    curl_pid=$(<"${ntm_am_tmp}/curl.pid")
    if [[ "$curl_pid" =~ ^[1-9][0-9]*$ ]]; then
      kill -TERM "$curl_pid" 2>/dev/null || :
      kill -KILL "$curl_pid" 2>/dev/null || :
    fi
  fi
  if [[ -n "${ntm_am_child_pid:-}" ]]; then
    kill -TERM "$ntm_am_child_pid" 2>/dev/null || :
    kill -KILL "$ntm_am_child_pid" 2>/dev/null || :
    wait "$ntm_am_child_pid" 2>/dev/null || :
    ntm_am_child_pid=''
  fi
  if [[ -n "${ntm_am_timer_pid:-}" ]]; then
    kill -TERM "$ntm_am_timer_pid" 2>/dev/null || :
    wait "$ntm_am_timer_pid" 2>/dev/null || :
    ntm_am_timer_pid=''
  fi
  ntm_am_http_active=0
}

ntm_swarm_state::_am_http_post() {
  local payload="$1" timeout="$ntm_am_timeout" cap="$NTM_SWARM_MAIL_MAX_BYTES" url="$ntm_am_url" want='null' rc=0 curl_rc=0 health=0
  if [[ "$payload" == health ]]; then
    cap=65536 url="$ntm_am_health_url" timeout="${2:-3}" health=1
  else
    want=$(printf '%s\n' "$payload" | jq -c '.id // null') || return 6
  fi
  command -v curl >/dev/null || {
    ntm_swarm_state::_am_error 6 'curl not found on PATH'
    return $?
  }
  ntm_am_http_status=''
  # An anonymous pipe avoids named-FIFO open races between successive MCP
  # exchanges on Bash 3.2. curl still reads -K - from a private stdin file.
  ntm_swarm_state::_am_curl_config "$url" "$payload" >"${ntm_am_tmp}/curl.config" || return 6
  chmod 600 "${ntm_am_tmp}/curl.config" || return 6
  rm -f -- "${ntm_am_tmp}/curl.pid" "${ntm_am_tmp}/curl.status" "${ntm_am_tmp}/timed-out"
  ntm_am_http_active=1
  exec 9< <(
    local worker_pid='' worker_rc=0
    trap '[[ -z "${worker_pid}" ]] || kill -TERM "${worker_pid}" 2>/dev/null; exit 143' TERM INT HUP
    unset AGENT_MAIL_BEARER_TOKEN HTTP_BEARER_TOKEN AGENT_MAIL_TOKEN AGENT_MAIL_SENDER_TOKEN
    curl -q -K - --silent --show-error --include --no-buffer --globoff \
      --noproxy '*' --proxy '' --proto '=http,https' --proto-redir '=http,https' \
      --max-redirs 0 --connect-timeout "$timeout" --max-time "$timeout" \
      --max-filesize "$cap" <"${ntm_am_tmp}/curl.config" 2>"${ntm_am_tmp}/curl.err" &
    worker_pid=$!
    printf '%s\n' "$worker_pid" >"${ntm_am_tmp}/curl.pid"
    wait "$worker_pid" 2>/dev/null || worker_rc=$?
    printf '%s\n' "$worker_rc" >"${ntm_am_tmp}/curl.status"
  )
  ntm_am_child_pid=$!
  # Also bound a wedged curl executable and a streaming reader, independently
  # of curl's own --max-time implementation.
  ntm_swarm_state::_am_watchdog "$ntm_am_child_pid" "$timeout" "${ntm_am_tmp}/timed-out" &
  ntm_am_timer_pid=$!
  ntm_swarm_state::_am_read_http "$want" "$cap" "$health" <&9 || rc=$?
  exec 9<&-
  if ((rc != 0 || ntm_am_stream_matched)); then
    ntm_swarm_state::_am_stop_child
  else
    # Bash 3.2 cannot wait for process-substitution PIDs. EOF follows the
    # worker's status write, so use its explicit receipt instead.
    if [[ -f "${ntm_am_tmp}/curl.status" ]]; then curl_rc=$(<"${ntm_am_tmp}/curl.status"); else curl_rc=1; fi
    ntm_am_child_pid=''
    ntm_am_http_active=0
    ntm_swarm_state::_am_stop_child
  fi
  if [[ -e "${ntm_am_tmp}/timed-out" ]] || ((curl_rc == 28)); then
    ntm_swarm_state::_am_error 6 'Agent Mail HTTP exchange exceeded its deadline'
    return $?
  fi
  ((rc == 0)) || return "$rc"
  if ((curl_rc != 0)); then
    ntm_swarm_state::_am_error 6 'Agent Mail HTTP transport failed'
    return $?
  fi
}

ntm_swarm_state::_am_request() {
  local method="$1" params="$2" payload message
  ntm_am_next_id=$((ntm_am_next_id + 1))
  payload=$(printf '%s\n' "$params" | jq -c --arg method "$method" --argjson id "$ntm_am_next_id" \
    '{jsonrpc:"2.0",id:$id,method:$method,params:.}') || return 1
  ntm_swarm_state::_am_http_post "$payload" || return $?
  if ! message=$(printf '%s\n' "$ntm_am_messages" | jq -ce --argjson id "$ntm_am_next_id" '[.[] | select(.id == $id)][0] // empty'); then
    ntm_swarm_state::_am_error 6 'Agent Mail HTTP reply had no matching JSON-RPC response'
    return $?
  fi
  if printf '%s\n' "$message" | jq -e 'has("error")' >/dev/null; then
    message=$(printf '%s\n' "$message" | jq -r '
      (.error | if type == "object" then . else {} end)
      | "Agent Mail JSON-RPC error \(.code // "None"): \(.message // "")"')
    ntm_swarm_state::_am_error 1 "$message"
    return $?
  fi
  ntm_am_result=$(printf '%s\n' "$message" | jq -c '.result')
}

ntm_swarm_state::_am_http_call() {
  local tool="$1" arguments="$2" params text text_json
  if ((ntm_am_initialized == 0)); then
    params=$(jq -nc --arg version "$NTM_SWARM_MAIL_PROTOCOL" \
      '{protocolVersion:$version,capabilities:{},clientInfo:{name:"ntm-swarm",version:"2"}}') || return 1
    ntm_swarm_state::_am_request initialize "$params" || return $?
    ntm_am_protocol=$(printf '%s\n' "$ntm_am_result" | jq -r '
      if type == "object" and (.protocolVersion|type) == "string" then .protocolVersion else "" end') || return 1
    ntm_swarm_state::_am_http_post '{"jsonrpc":"2.0","method":"notifications/initialized"}' || return $?
    ntm_am_initialized=1
  fi
  params=$(printf '%s\n' "$arguments" | jq -c --arg tool "$tool" '{name:$tool,arguments:.}') || return 1
  ntm_swarm_state::_am_request tools/call "$params" || return $?
  if ! printf '%s\n' "$ntm_am_result" | jq -e 'type == "object"' >/dev/null; then
    ntm_swarm_state::_am_error 1 "Agent Mail tool ${tool} returned no result"
    return $?
  fi
  if ! text_json=$(printf '%s\n' "$ntm_am_result" | jq -c '[.content[]? | select(type == "object" and .type == "text") | .text // ""] | join("\n")' 2>/dev/null); then
    ntm_swarm_state::_am_error 1 "Agent Mail tool ${tool} returned invalid text content"
    return $?
  fi
  if printf '%s\n' "$ntm_am_result" | jq -e '.isError' >/dev/null; then
    text=$(printf '%s\n' "$text_json" | jq -r .)
    ntm_swarm_state::_am_error 1 "Agent Mail tool ${tool} failed: ${text}"
    return $?
  fi
  if printf '%s\n' "$ntm_am_result" | jq -e 'has("structuredContent")' >/dev/null; then
    ntm_am_result=$(printf '%s\n' "$ntm_am_result" | jq -c '.structuredContent
      | if type == "object" and keys == ["result"] then .result else . end') || return 1
  else
    ntm_am_result=$(printf '%s\n' "$text_json" | jq -c '. as $text | try fromjson catch {text:$text}') || return 1
  fi
}

# Bound CLI/HCOM subprocesses without requiring GNU timeout on macOS.
ntm_swarm_state::_am_watchdog() {
  local child="$1" timeout="$2" marker="$3" sleeper=''
  trap '[[ -z "${sleeper}" ]] || kill "${sleeper}" 2>/dev/null; exit 0' TERM INT HUP
  sleep "$timeout" &
  sleeper=$!
  wait "$sleeper" || exit 0
  : >"$marker"
  kill -TERM "$child" 2>/dev/null || exit 0
  sleep 1 &
  sleeper=$!
  wait "$sleeper" || exit 0
  kill -KILL "$child" 2>/dev/null || :
}

ntm_swarm_state::_am_run_child() {
  local timeout="$1" sender_env="$2" rc=0
  shift 2
  rm -f -- "${ntm_am_tmp}/timed-out"
  (
    unset AGENT_MAIL_BEARER_TOKEN HTTP_BEARER_TOKEN AGENT_MAIL_TOKEN
    [[ "$sender_env" == keep ]] || unset AGENT_MAIL_SENDER_TOKEN
    # RUNTIME_COMMAND_ALLOW: am
    exec "$@"
  ) >"${ntm_am_tmp}/stdout" 2>"${ntm_am_tmp}/stderr" </dev/null &
  ntm_am_child_pid=$!
  ntm_swarm_state::_am_watchdog "$ntm_am_child_pid" "$timeout" "${ntm_am_tmp}/timed-out" &
  ntm_am_timer_pid=$!
  wait "$ntm_am_child_pid" || rc=$?
  ntm_am_child_pid=''
  ntm_swarm_state::_am_stop_child
  if [[ -e "${ntm_am_tmp}/timed-out" ]]; then return 124; fi
  return "$rc"
}

ntm_swarm_state::_am_cli_call() {
  local tool="$1" arguments="$2" value rc=0 output error
  local -a argv=(am)
  case "$tool" in
    register_agent)
      argv+=(agents register)
      for value in project_key program model task_description; do
        case "$value" in project_key) argv+=(--project) ;; task_description) argv+=(--task) ;; *) argv+=("--${value}") ;; esac
        argv+=("$(printf '%s\n' "$arguments" | jq -r --arg k "$value" '.[$k]')")
      done
      argv+=(--json)
      value=$(printf '%s\n' "$arguments" | jq -r '.name // ""')
      [[ -z "$value" ]] || argv+=(--name "$value")
      ;;
    file_reservation_paths | release_file_reservations | renew_file_reservations)
      case "$tool" in
        file_reservation_paths) argv+=(file_reservations reserve) ;;
        release_file_reservations) argv+=(file_reservations release) ;;
        renew_file_reservations) argv+=(file_reservations renew) ;;
      esac
      argv+=("$(printf '%s\n' "$arguments" | jq -r '.project_key')" "$(printf '%s\n' "$arguments" | jq -r '.agent_name')")
      if [[ "$tool" == file_reservation_paths ]]; then
        while IFS= read -r value; do argv+=("$value"); done < <(printf '%s\n' "$arguments" | jq -r '.paths[]')
        argv+=(--ttl "$(printf '%s\n' "$arguments" | jq -r '.ttl_seconds')")
        if printf '%s\n' "$arguments" | jq -e '.exclusive' >/dev/null; then argv+=(--exclusive); fi
        value=$(printf '%s\n' "$arguments" | jq -r '.reason // ""')
        [[ -z "$value" ]] || argv+=(--reason "$value")
      else
        if [[ "$tool" == renew_file_reservations ]]; then
          argv+=(--extend-seconds "$(printf '%s\n' "$arguments" | jq -r '.extend_seconds')")
        fi
        while IFS= read -r value; do argv+=(--ids "$value"); done < <(printf '%s\n' "$arguments" | jq -r '.file_reservation_ids[]?')
        while IFS= read -r value; do argv+=(--paths "$value"); done < <(printf '%s\n' "$arguments" | jq -r '.paths[]?')
      fi
      ;;
    send_message)
      if printf '%s\n' "$arguments" | jq -e '.body_md | contains("\u0000")' >/dev/null; then
        ntm_swarm_state::_am_error 1 'mail body contains a NUL byte that the am CLI cannot accept'
        return $?
      fi
      argv+=(mail send --project "$(printf '%s\n' "$arguments" | jq -r '.project_key')"
      --from "$(printf '%s\n' "$arguments" | jq -r '.sender_name')"
      --to "$(printf '%s\n' "$arguments" | jq -r '.to | join(",")')"
      --subject "$(printf '%s\n' "$arguments" | jq -r '.subject')")
      value=$(printf '%s\n' "$arguments" | jq -r '.thread_id // ""')
      [[ -z "$value" ]] || argv+=(--thread-id "$value")
      value=$(printf '%s\n' "$arguments" | jq -r '.importance // ""')
      [[ -z "$value" ]] || argv+=(--importance "$value")
      if printf '%s\n' "$arguments" | jq -e '.ack_required == true' >/dev/null; then argv+=(--ack-required); fi
      # Preserve trailing newlines in the body (command substitution normally strips them).
      value=$(printf '%s\n' "$arguments" | jq -jr '.body_md, "\u0001"')
      argv+=(--body "${value%?}")
      ;;
    acknowledge_message)
      argv+=(mail ack --project "$(printf '%s\n' "$arguments" | jq -r '.project_key')"
      --agent "$(printf '%s\n' "$arguments" | jq -r '.agent_name')"
      "$(printf '%s\n' "$arguments" | jq -r '.message_id')")
      ;;
    fetch_inbox)
      argv+=(inbox --project "$(printf '%s\n' "$arguments" | jq -r '.project_key')"
      --agent "$(printf '%s\n' "$arguments" | jq -r '.agent_name')" --json)
      ;;
    *)
      ntm_swarm_state::_am_error 1 "no CLI mapping for Agent Mail tool ${tool}"
      return $?
      ;;
  esac
  command -v am >/dev/null || {
    ntm_swarm_state::_am_error 6 'am CLI not found on PATH'
    return $?
  }
  ntm_swarm_state::_am_run_child "$ntm_am_timeout" keep "${argv[@]}" || rc=$?
  if ((rc == 124)); then
    ntm_swarm_state::_am_error 6 "am ${tool} timed out after ${ntm_am_timeout}s"
    return $?
  fi
  if ((rc != 0)); then
    error=$(<"${ntm_am_tmp}/stderr")
    if [[ "$error" == *'mailbox activity lock is busy'* ]]; then
      ntm_swarm_state::_am_error 6 'Agent Mail storage is owned by a running server; use the HTTP transport (NTM_SWARM_AM_TRANSPORT=http with AGENT_MAIL_BEARER_TOKEN)'
    else
      ntm_swarm_state::_am_error 1 "am ${tool} failed (exit ${rc}): ${error}"
    fi
    return $?
  fi
  output=$(<"${ntm_am_tmp}/stdout")
  if ntm_am_result=$(printf '%s' "$output" | jq -sc 'if length == 0 then {} elif length == 1 then .[0] else error("not one JSON value") end' 2>/dev/null); then
    return 0
  fi
  if [[ "$tool" == release_file_reservations || "$tool" == acknowledge_message ]]; then
    output=$(ntm_swarm_state::sanitize "$output")
    ntm_am_result=$(printf '%s' "$output" | jq -Rsc '{text:.}')
  else
    ntm_swarm_state::_am_error 1 "am ${tool} returned output that is not JSON"
    return $?
  fi
}

# Public integration points used by release-all in the shared core. Calls set
# ntm_am_result and retain the MCP session in this shell; errors set ntm_am_error.
ntm_swarm_state::make_transport() {
  ntm_am_mode="${NTM_SWARM_AM_TRANSPORT-auto}"
  ntm_am_timeout=$(ntm_swarm_state::_am_number NTM_SWARM_AM_TIMEOUT 30 no) || return $?
  case "$ntm_am_mode" in
    cli) return 0 ;;
    http | auto) ;;
    *)
      ntm_swarm_state::_am_error 1 'NTM_SWARM_AM_TRANSPORT must be auto, http, or cli'
      return $?
      ;;
  esac
  ntm_swarm_state::_am_url || return $?
  if [[ "$ntm_am_mode" == auto ]]; then
    local timeout
    timeout=$(printf '%s\n' "$ntm_am_timeout" | jq -c 'if . < 3 then . else 3 end')
    if ! ntm_swarm_state::_am_http_post health "$timeout" || ! printf '%s\n' "$ntm_am_messages" | jq -e '.[0].status == "alive"' >/dev/null; then
      ntm_swarm_state::_am_error 6 "Agent Mail HTTP service is not reachable; start the controller-owned service with \`scripts/mcp.sh -m agent-mail start\`, or set NTM_SWARM_AM_TRANSPORT=cli only when no server owns the mailbox"
      return $?
    fi
  fi
  ntm_swarm_state::_am_token || return $?
  if [[ -z "$ntm_am_token" ]]; then
    ntm_swarm_state::_am_error 6 'Agent Mail HTTP server is running but no bearer token is set (config.env HTTP_BEARER_TOKEN, or AGENT_MAIL_BEARER_TOKEN)'
    return $?
  fi
  if [[ "$ntm_am_token" == *$'\r'* || "$ntm_am_token" == *$'\n'* ]]; then
    ntm_swarm_state::_am_error 6 'Agent Mail bearer token contains unsupported header characters'
    return $?
  fi
  ntm_am_mode=http
}

ntm_swarm_state::transport_call() {
  ntm_am_error=''
  if [[ "$ntm_am_mode" == cli ]]; then
    ntm_swarm_state::_am_cli_call "$@"
  else
    ntm_swarm_state::_am_http_call "$@"
  fi
}

ntm_swarm_state::_am_call_with_replay() {
  local tool="$1" arguments="$2" hint="$3" rc=0
  ntm_swarm_state::transport_call "$tool" "$arguments" || rc=$?
  ((rc != 0)) || return 0
  if ((rc != 6)) || ! printf '%s\n' "$arguments" | jq -e 'has("idempotency_key")' >/dev/null; then return "$rc"; fi
  ntm_swarm_state::_am_log "${tool} reply was lost; replaying the same idempotency key once"
  if ntm_swarm_state::transport_call "$tool" "$arguments"; then return 0; fi
  ntm_swarm_state::_am_error 6 "${tool} outcome is unknown after a lost reply; ${hint}"
}

ntm_swarm_state::classify_reservation() {
  printf '%s\n%s\n' "$1" "$2" | jq -sc '
    .[0] as $r | .[1] as $expected
    | if ($r|type) != "object" then {outcome:"malformed",ids:[],paths:[],without_ids:0}
      elif (($r.granted // [])|type) != "array" or (($r.conflicts // [])|type) != "array"
        or ($r|has("granted") and .granted == null) or ($r|has("conflicts") and .conflicts == null)
      then {outcome:"malformed",ids:[],paths:[],without_ids:0}
      else [$r.granted[]? | select(type == "object")] as $grants
      | [$grants[] | .id | select(type == "number" and floor == .)] as $ids
      | [$grants[] | .path_pattern | select(type == "string")] as $paths
      | (($grants|length) - ($ids|length)) as $without
      | {ids:$ids,paths:$paths,without_ids:$without,
          outcome:(if (($r.conflicts // [])|length) > 0 then "conflict"
            elif any($expected[]; . as $p | ($paths|index($p)) == null) then "missing_grants"
            elif $without > 0 then "grants_without_ids" else "ok" end)} end'
}

# Resolve links component by component without GNU-only readlink -f. Like
# pathlib.resolve(strict=False), a dangling link may still resolve inside root.
ntm_swarm_state::_am_realpath() {
  local todo="$1" resolved='' component link links=0
  [[ "$todo" == /* ]] || todo="${PWD}/${todo}"
  while [[ -n "$todo" ]]; do
    component="${todo%%/*}"
    if [[ "$todo" == */* ]]; then todo="${todo#*/}"; else todo=''; fi
    case "$component" in
      '' | .) continue ;;
      ..)
        resolved="${resolved%/*}"
        continue
        ;;
    esac
    if [[ -L "${resolved}/${component}" ]]; then
      links=$((links + 1))
      if ((links > 40)); then
        ntm_swarm_state::_am_log 'error: reservation path contains a symlink loop'
        return 1
      fi
      link=$(readlink "${resolved}/${component}") || return 1
      [[ "$link" != /* ]] || resolved=''
      todo="${link}${todo:+/${todo}}"
    else
      resolved="${resolved}/${component}"
    fi
  done
  printf '%s\n' "${resolved:-/}"
}

ntm_swarm_state::_am_canonical_path() {
  local path="$1" root="$2" normalized real real_root
  if [[ -z "$path" || "$path" == /* || "$path" == *$'\n'* ]]; then
    ntm_swarm_state::_am_log 'error: reservation paths must be non-empty and project-relative'
    return 1
  fi
  normalized=$(printf '%s' "$path" | jq -Rsr '
    split("/") | reduce .[] as $p ([];
      if $p == "" or $p == "." then .
      elif $p == ".." and length > 0 and .[-1] != ".." then .[:-1]
      else . + [$p] end) | join("/")') || return 1
  if [[ -z "$normalized" || "$normalized" == .. || "$normalized" == ../* ]]; then
    ntm_swarm_state::_am_log 'error: reservation paths must stay inside the project'
    return 1
  fi
  case "$normalized" in
    *\** | *\?* | *\[*) ;;
    *)
      if [[ -e "${root}/${normalized}" || -L "${root}/${normalized}" ]]; then
        real_root=$(ntm_swarm_state::_am_realpath "$root") || return 1
        real=$(ntm_swarm_state::_am_realpath "${root}/${normalized}") || return 1
        if [[ "$real" == "$real_root" ]]; then
          normalized='.'
        elif [[ "$real" == "${real_root%/}/"* ]]; then
          normalized="${real#"${real_root%/}/"}"
        else
          ntm_swarm_state::_am_log 'error: reservation path resolves outside the project'
          return 1
        fi
      fi
      ;;
  esac
  printf '%s\n' "$normalized"
}

ntm_swarm_state::_am_paths() {
  local path canonical all='' root lane_root='' pane workspace
  root=$(printf '%s\n' "$ntm_am_record" | jq -r '.project_root') || return 1
  workspace="$(ntm_workspace::load "${ntm_am_file}")" || return
  if [[ "${workspace}" != null ]]; then
    pane="$(printf '%s\n' "${ntm_am_agent}" | jq -er '.pane_id')" || return 3
    lane_root="$(ntm_swarm_state::cmd_workspace_root --file "${ntm_am_file}" --pane "${pane}")" || return
  fi
  while IFS= read -r -d '' path; do
    if [[ -n "${lane_root}" ]]; then
      ntm_workspace::safe_path "${root}" "${path}" || return
      ntm_workspace::safe_path "${lane_root}" "${path}" || return
    fi
    canonical=$(ntm_swarm_state::_am_canonical_path "$path" "$root") || return $?
    all="${all}${canonical}"$'\n'
  done < <(printf '%s\n' "$ntm_am_paths" | jq -j '.[] | ., "\u0000"')
  ntm_am_paths=$(printf '%s' "$all" | jq -Rsc 'split("\n")[:-1] | unique')
}

ntm_swarm_state::_am_lock_lifecycle() {
  ntm_swarm_state::lock "$ntm_am_file" .lifecycle || return $?
  ntm_am_lifecycle_locked=1
}

ntm_swarm_state::_am_unlock_lifecycle() {
  if ((ntm_am_lifecycle_locked)); then
    ntm_swarm_state::unlock "$ntm_am_file" .lifecycle || return $?
    ntm_am_lifecycle_locked=0
  fi
}

ntm_swarm_state::_am_lock_record() {
  ntm_swarm_state::lock "$ntm_am_file" .lock || return $?
  ntm_am_record_locked=1
}

ntm_swarm_state::_am_unlock_record() {
  if ((ntm_am_record_locked)); then
    ntm_swarm_state::unlock "$ntm_am_file" .lock || return $?
    ntm_am_record_locked=0
  fi
}

ntm_swarm_state::_am_require_lease_status() {
  local status workspace
  ntm_am_record=$(ntm_swarm_state::load_record "$ntm_am_file") || return $?
  workspace="$(ntm_workspace::load "${ntm_am_file}")" || return
  if [[ "${workspace}" != null && "$(printf '%s\n' "${workspace}" | jq -r '.phase')" != bound ]]; then
    ntm_swarm_state::_am_error 3 'workspace outcome requires reconciliation before new identities or leases'
    return 3
  fi
  status=$(printf '%s\n' "$ntm_am_record" | jq -r '.status // "None"') || return 1
  case "$status" in running | partial) return 0 ;; esac
  ntm_swarm_state::_am_error 3 "session status is ${status}; new leases and identities are refused"
}

ntm_swarm_state::_am_load_agent() {
  ntm_am_record=$(ntm_swarm_state::load_record "$ntm_am_file") || return $?
  ntm_am_agent=$(ntm_swarm_state::resolve_agent "$ntm_am_file" "$1" "$ntm_am_table") || return $?
  ntm_am_project=$(printf '%s\n' "$ntm_am_record" | jq -r '.project_key') || return 1
  ntm_am_slot=$(printf '%s\n' "$ntm_am_agent" | jq -r '.slot') || return 1
}

ntm_swarm_state::_am_require_mail_name() {
  ntm_am_name=$(printf '%s\n' "$ntm_am_agent" | jq -r '.mail_name // ""') || return 1
  if [[ -z "$ntm_am_name" ]]; then
    ntm_swarm_state::_am_error 4 "agent ${ntm_am_slot} has no Agent Mail identity; run register-agents"
    return $?
  fi
  if [[ "$(printf '%s\n' "$ntm_am_record" | jq -r '.workspace_mode // "shared"')" == native ]]; then
    local workspace
    workspace="$(ntm_workspace::load "${ntm_am_file}")" || return
    printf '%s\n' "$ntm_am_agent" | jq -e --argjson workspace "$workspace" \
      '.mail_project_id != null and .mail_project_id == $workspace.mail_project_id' >/dev/null \
      || { ntm_swarm_state::_am_error 3 'Mail identity project is unverified; reconcile registration'; return 3; }
  fi
}

ntm_swarm_state::_am_record_reservations() {
  local grants="$1" fresh updated rc=0
  ntm_swarm_state::_am_lock_record || return $?
  if fresh=$(ntm_swarm_state::load_record "$ntm_am_file"); then :; else rc=$?; fi
  if ((rc == 0)); then
    if ! printf '%s\n' "$fresh" | jq -e --arg slot "$ntm_am_slot" '.agents[$slot] != null' >/dev/null; then
      ntm_am_error='agent slot vanished from the ownership record'
      rc=1
    elif updated=$(printf '%s\n%s\n' "$fresh" "$grants" | jq -sc --arg slot "$ntm_am_slot" '
        .[1] as $grants | .[0]
        | .agents[$slot].reservations //= {}
        | reduce $grants[] as $g (.;
          if ($g|type) == "object" and ($g.id|type) == "number" and ($g.id|floor) == $g.id
          then .agents[$slot].reservations[($g.id|tostring)] =
            {path_pattern:($g.path_pattern // ""),expires_ts:($g.expires_ts // "")} else . end)'); then
      printf '%s\n' "$updated" | ntm_swarm_state::write_record "$ntm_am_file" || rc=$?
    else rc=1; fi
  fi
  ntm_swarm_state::_am_unlock_record || return $?
  return "$rc"
}

ntm_swarm_state::forget_reservations() {
  local name="$1" paths="$2" fresh updated rc=0
  ntm_swarm_state::_am_lock_record || return $?
  if fresh=$(ntm_swarm_state::load_record "$ntm_am_file"); then
    if updated=$(printf '%s\n' "$fresh" | jq -c --arg name "$name" --argjson paths "$paths" '
      .agents |= with_entries(
        if .value.mail_name == $name then
          .value.reservations = ((.value.reservations // {}) | with_entries(
            select($paths != null and (.value.path_pattern as $p | ($paths|index($p)) == null))))
        else . end)'); then
      printf '%s\n' "$updated" | ntm_swarm_state::write_record "$ntm_am_file" || rc=$?
    else rc=1; fi
  else rc=$?; fi
  ntm_swarm_state::_am_unlock_record || return $?
  return "$rc"
}

ntm_swarm_state::_am_release_grants() {
  local ids="$1" arguments
  [[ "$ids" != '[]' ]] || return 0
  arguments=$(jq -nc --arg project "$ntm_am_project" --arg name "$ntm_am_name" --argjson ids "$ids" \
    '{project_key:$project,agent_name:$name,file_reservation_ids:$ids}') || return 1
  ntm_swarm_state::transport_call release_file_reservations "$arguments"
}

ntm_swarm_state::_am_compensate() {
  local ids="$1" reason saved_error="$ntm_am_error" grants
  [[ "$ids" != '[]' ]] || return 0
  if ntm_swarm_state::_am_release_grants "$ids"; then
    ntm_am_error="$saved_error"
    return 0
  fi
  reason="$ntm_am_error"
  grants=$(printf '%s\n' "$ids" | jq -c '[.[] | {id:.,path_pattern:"",expires_ts:""}]') || return 1
  # A subshell turns a lock failure's die into a failed attempt, so the
  # unrecorded ids are still reported (as the Python helper does). The lock
  # dies only before it is held, so no lock is left behind.
  if (ntm_swarm_state::_am_record_reservations "$grants"); then
    ntm_swarm_state::_am_log "error: lease ids ${ids} for ${ntm_am_name} could not be released (${reason}); they are recorded in the session; ${ntm_am_hint}"
  else
    ntm_swarm_state::_am_log "error: lease ids ${ids} for ${ntm_am_name} could not be released (${reason}) and were NOT recorded; ${ntm_am_hint} (release covers every lease of ${ntm_am_name})"
  fi
  ntm_am_error="$saved_error"
}

ntm_swarm_state::_am_without_ids() {
  ntm_swarm_state::_am_error 1 "Agent Mail granted $1 reservation(s) without ids; they were NOT released. Release them explicitly for ${ntm_am_name} after checking \`am reservations\`"
}

ntm_swarm_state::_am_recover_interrupted() {
  local classification without
  [[ -n "$ntm_am_pending" ]] || return 0
  if ! printf '%s\n' "$ntm_am_pending" | jq -e 'has("idempotency_key")' >/dev/null; then
    ntm_swarm_state::_am_log "error: the interrupted reservation's outcome is unknown (the CLI transport cannot replay it); check \`am reservations\`, then ${ntm_am_hint}"
  elif ntm_swarm_state::transport_call file_reservation_paths "$ntm_am_pending"; then
    classification=$(ntm_swarm_state::classify_reservation "$ntm_am_result" "$ntm_am_paths") || return 1
    ntm_am_inflight=$(printf '%s\n' "$classification" | jq -c '.ids') || return 1
    without=$(printf '%s\n' "$classification" | jq -r '.without_ids') || return 1
    if ((without)); then
      ntm_swarm_state::_am_without_ids "$without" || :
      ntm_swarm_state::_am_log "error: ${ntm_am_error}"
    fi
  else
    ntm_swarm_state::_am_log "error: could not replay the interrupted reservation (${ntm_am_error}); its outcome is unknown; check \`am reservations\`, then ${ntm_am_hint}"
  fi
  ntm_am_pending=''
}

ntm_swarm_state::_am_interrupt() {
  local code="$1"
  trap '' TERM INT HUP
  ntm_swarm_state::_am_stop_child
  ntm_swarm_state::_am_recover_interrupted || :
  exit "$code"
}

ntm_swarm_state::_am_exit() {
  local rc="$1"
  trap - EXIT
  trap '' TERM INT HUP
  ntm_swarm_state::_am_stop_child
  if [[ "$ntm_am_inflight" != '[]' ]]; then
    ntm_swarm_state::_am_unlock_record || :
    ntm_swarm_state::_am_compensate "$ntm_am_inflight" || :
    ntm_am_inflight='[]'
  fi
  ntm_swarm_state::_am_unlock_record || :
  ntm_swarm_state::_am_unlock_lifecycle || :
  # Only this private mktemp directory is removed. Never a caller-supplied path.
  [[ -z "$ntm_am_tmp" ]] || rm -rf -- "$ntm_am_tmp"
  exit "$rc"
}

ntm_swarm_state::_am_do_register() {
  local arguments urn name fresh updated now workspace project_id=null existing_id ensure_id='' identity_error=''
  ntm_swarm_state::_am_lock_lifecycle || return $?
  ntm_swarm_state::_am_require_lease_status || return $?
  ntm_swarm_state::_am_load_agent "$ntm_am_identifier" || return $?
  urn=$(printf '%s\n' "$ntm_am_agent" | jq -r '.urn // ("agent://" + .cli + "/" + .model + "/" + .role)') || return 1
  arguments=$(printf '%s\n' "$ntm_am_agent" | jq -c --arg project "$ntm_am_project" --arg task "[${urn}] ${ntm_am_task}" '
    {project_key:$project,program:.cli,model:.model,task_description:$task}
    + (if (.mail_name | type) == "string" and (.mail_name | length) > 0 then {name:.mail_name} else {} end)') || return 1
  # jq treats "" as true; an empty name must be omitted so the server assigns one.
  ntm_swarm_state::make_transport || return $?
  if [[ "$ntm_am_mode" == http ]]; then
    ntm_swarm_state::transport_call ensure_project "$(jq -nc --arg project "$ntm_am_project" '{human_key:$project}')" || return $?
    ensure_id="$(printf '%s\n' "$ntm_am_result" | jq -r '.id // empty')" || return 1
    arguments=$(printf '%s\n%s\n' "$arguments" "$ntm_am_agent" | jq -sc '.[0] + (if .[1].pane_id then {pane_id:.[1].pane_id} else {} end)') || return 1
  fi
  ntm_swarm_state::transport_call register_agent "$arguments" || return $?
  if ! name=$(printf '%s\n' "$ntm_am_result" | jq -er 'select(type == "object") | .name | select(type == "string" and length > 0)'); then
    ntm_swarm_state::_am_error 1 'Agent Mail registration returned no agent name'
    return $?
  fi
  ntm_swarm_state::_am_lock_record || return $?
  workspace="$(ntm_workspace::load "${ntm_am_file}")" || return
  if [[ "${workspace}" != null ]]; then
    project_id="$(printf '%s\n' "${ntm_am_result}" | jq -er '.project_id | select(type == "number" and . > 0 and floor == .)')" \
      || { project_id=null; identity_error='native workspace registration needs an observed Mail project id'; }
    existing_id="$(printf '%s\n' "${workspace}" | jq -r '.mail_project_id // empty')" || return 3
    if [[ ( -n "${existing_id}" && "${existing_id}" != "${project_id}" ) \
      || ( -n "${ensure_id}" && "${ensure_id}" != "${project_id}" ) ]]; then
      identity_error='Mail project id changed; retain identity and leases for reconciliation'
    fi
    if [[ -z "${identity_error}" ]]; then
      printf '%s\n' "${workspace}" | jq --argjson id "${project_id}" '.mail_project_id=$id' \
        | ntm_swarm_state::write_record "$(ntm_workspace::file "${ntm_am_file}")" || return
    fi
  fi
  fresh=$(ntm_swarm_state::load_record "$ntm_am_file") || return $?
  now=$(ntm_swarm_state::now) || return 1
  updated=$(printf '%s\n' "$fresh" | jq -c --arg slot "$ntm_am_slot" --arg name "$name" --argjson project_id "$project_id" \
    --arg task "[${urn}] ${ntm_am_task}" --arg now "$now" '
      .agents[$slot] += {mail_name:$name,task_description:$task,registered_at:$now}
      | if .workspace_mode == "native" then .agents[$slot].mail_project_id=$project_id else . end') || return 1
  printf '%s\n' "$updated" | ntm_swarm_state::write_record "$ntm_am_file" || return $?
  ntm_swarm_state::_am_unlock_record || return $?
  ntm_swarm_state::_am_unlock_lifecycle || return $?
  if [[ -n "${identity_error}" ]]; then
    ntm_swarm_state::_am_error 3 "${identity_error}; registration receipt retained"
    return 3
  fi
  printf '%s\n' "$name"
}

ntm_swarm_state::_am_nonce() {
  local nonce
  nonce=$(od -An -N12 -tx1 /dev/urandom) || return 1
  nonce="${nonce//[[:space:]]/}"
  [[ ${#nonce} == 24 ]] || return 1
  printf '%s\n' "$nonce"
}

ntm_swarm_state::_am_reserve_attempt() {
  local arguments="$1" classification without grants rc=0 result
  ntm_swarm_state::_am_lock_lifecycle || return $?
  ntm_swarm_state::_am_require_lease_status || return $?
  ntm_am_hint=$(printf '%s\n' "$ntm_am_record" | jq -r --arg slot "$ntm_am_slot" \
    '"run `ntm-swarm.sh --session " + .session + " release " + $slot + "` or `ntm-swarm.sh cleanup " + .session + "`"') || return 1
  ntm_am_pending="$arguments"
  ntm_swarm_state::_am_call_with_replay file_reservation_paths "$arguments" "check \`am reservations\`, then ${ntm_am_hint}" || rc=$?
  # Keep pending through classification: a signal after the reply but before
  # inflight IDs are assigned must still recover that grant by replay.
  if ((rc != 0)); then
    ntm_am_pending=''
    return "$rc"
  fi
  result="$ntm_am_result"
  classification=$(ntm_swarm_state::classify_reservation "$result" "$ntm_am_paths") || return 1
  ntm_am_outcome=$(printf '%s\n' "$classification" | jq -r '.outcome') || return 1
  ntm_am_inflight=$(printf '%s\n' "$classification" | jq -c '.ids') || return 1
  ntm_am_pending=''
  ntm_am_grant_count=$(printf '%s\n' "$classification" | jq -r '.ids|length') || return 1
  without=$(printf '%s\n' "$classification" | jq -r '.without_ids') || return 1
  if [[ "$ntm_am_outcome" == ok ]]; then
    grants=$(printf '%s\n' "$result" | jq -c '.granted // []') || return 1
    ntm_swarm_state::_am_record_reservations "$grants" || return $?
    ntm_am_inflight='[]'
  else
    ntm_swarm_state::_am_release_grants "$ntm_am_inflight" || return $?
    ntm_am_inflight='[]'
    if ((without)); then
      ntm_swarm_state::_am_without_ids "$without"
      return $?
    fi
  fi
  ntm_am_result="$result"
  ntm_swarm_state::_am_unlock_lifecycle
}

ntm_swarm_state::_am_do_reserve() {
  local scale attempt=1 delay=1 jitter wait arguments nonce
  ntm_swarm_state::_am_load_agent "$ntm_am_identifier" || return $?
  ntm_swarm_state::_am_require_mail_name || return $?
  ntm_swarm_state::_am_paths || return $?
  if ! printf '%s\n' "$ntm_am_retries" | jq -e '. >= 1 and . <= 20' >/dev/null; then
    ntm_swarm_state::_am_error 1 'NTM_SWARM_MAX_RETRIES must be an integer from 1 to 20'
    return $?
  fi
  scale=$(ntm_swarm_state::_am_number NTM_SWARM_BACKOFF_SCALE 1 yes) || return $?
  ntm_swarm_state::make_transport || return $?
  while ((attempt <= ntm_am_retries)); do
    arguments=$(jq -nc --arg project "$ntm_am_project" --arg name "$ntm_am_name" \
      --argjson paths "$ntm_am_paths" --argjson ttl "$ntm_am_ttl" --arg reason "$ntm_am_reason" \
      '{project_key:$project,agent_name:$name,paths:$paths,ttl_seconds:$ttl,exclusive:true,reason:$reason}') || return 1
    if [[ "$ntm_am_mode" == http ]]; then
      nonce=$(ntm_swarm_state::_am_nonce) || return 1
      arguments=$(printf '%s\n' "$arguments" | jq -c --arg key "ntm-swarm-${nonce}" '.idempotency_key=$key') || return 1
    fi
    ntm_swarm_state::_am_reserve_attempt "$arguments" || return $?
    if [[ "$ntm_am_outcome" == ok ]]; then
      printf '%s\n' "$ntm_am_result" | jq -cS .
      return $?
    fi
    if [[ "$ntm_am_outcome" != conflict ]]; then
      ntm_swarm_state::_am_error 1 "reservation failed closed (${ntm_am_outcome}); this attempt's grants were released"
      return $?
    fi
    ((attempt < ntm_am_retries)) || break
    jitter=$(od -An -N1 -tu1 /dev/urandom) || return 1
    jitter=$((jitter % 3 + 1))
    wait=$(jq -nc --argjson scale "$scale" --argjson seconds "$((delay + jitter))" '$scale * $seconds') || return 1
    ntm_swarm_state::_am_log "reservation conflict on attempt ${attempt}/${ntm_am_retries} for ${ntm_am_name}; released ${ntm_am_grant_count} grant(s); backing off $((delay + jitter))s (jitter ${jitter}s)"
    # No lifecycle lock is held during the backoff; cleanup may fence the retry.
    sleep "$wait" || return $?
    delay=$((delay * 2)) attempt=$((attempt + 1))
  done
  ntm_swarm_state::_am_error 7 "reservation conflict persisted after ${ntm_am_retries} attempts for ${ntm_am_name}"
}

ntm_swarm_state::_am_do_release() {
  local arguments paths=null
  ntm_swarm_state::_am_lock_lifecycle || return $?
  ntm_am_record=$(ntm_swarm_state::load_record "$ntm_am_file") || return $?
  if [[ "$(printf '%s\n' "$ntm_am_record" | jq -r '.workspace_mode // "shared"')" == native ]]; then
    ntm_swarm_state::_am_error 3 'native workspace release requires independent writer/child reconciliation; leases retained'
    return 3
  fi
  if [[ -n "$ntm_am_mail_name" ]]; then
    ntm_am_name="$ntm_am_mail_name"
    if ! printf '%s\n' "$ntm_am_record" | jq -e --arg name "$ntm_am_name" \
      '(.agents | if type == "object" then . else {} end) | any(.[]; .mail_name == $name)' >/dev/null; then
      ntm_swarm_state::_am_error 4 'mail name is not recorded in this session'
      return $?
    fi
  else
    ntm_swarm_state::_am_load_agent "$ntm_am_identifier" || return $?
    ntm_swarm_state::_am_require_mail_name || return $?
  fi
  ntm_am_project=$(printf '%s\n' "$ntm_am_record" | jq -r '.project_key') || return 1
  if [[ "$ntm_am_paths" != '[]' ]]; then
    ntm_swarm_state::_am_paths || return $?
    paths="$ntm_am_paths"
  fi
  arguments=$(jq -nc --arg project "$ntm_am_project" --arg name "$ntm_am_name" --argjson paths "$paths" '
    {project_key:$project,agent_name:$name} + (if $paths == null then {} else {paths:$paths} end)') || return 1
  ntm_swarm_state::make_transport || return $?
  ntm_swarm_state::transport_call release_file_reservations "$arguments" || return $?
  ntm_swarm_state::forget_reservations "$ntm_am_name" "$paths" || return $?
  ntm_swarm_state::_am_unlock_lifecycle || return $?
  printf '%s\n' "$ntm_am_result" | jq -cS .
}

ntm_swarm_state::_am_do_renew() {
  local held arguments renewed fresh updated missing
  if ! printf '%s\n' "$ntm_am_extend" | jq -e '. >= 60 and . <= 86400' >/dev/null; then
    ntm_swarm_state::_am_error 1 '--extend must be 60-86400 seconds'
    return $?
  fi
  ntm_swarm_state::_am_lock_lifecycle || return $?
  ntm_swarm_state::_am_require_lease_status || return $?
  ntm_swarm_state::_am_load_agent "$ntm_am_identifier" || return $?
  ntm_swarm_state::_am_require_mail_name || return $?
  if [[ "$(printf '%s\n' "$ntm_am_record" | jq -r '.workspace_mode // "shared"')" == native ]]; then
    ntm_am_paths="$(printf '%s\n' "$ntm_am_agent" | jq -c '[.reservations[]?.path_pattern]')" || return 1
    ntm_swarm_state::_am_paths || return
  fi
  held=$(printf '%s\n' "$ntm_am_agent" | jq -c '(.reservations // {}) | keys | map(tonumber) | sort') || return 1
  if [[ "$held" == '[]' ]]; then
    ntm_swarm_state::_am_error 4 "agent ${ntm_am_slot} has no recorded reservation ids to renew"
    return $?
  fi
  arguments=$(jq -nc --arg project "$ntm_am_project" --arg name "$ntm_am_name" --argjson ids "$held" --argjson extend "$ntm_am_extend" \
    '{project_key:$project,agent_name:$name,file_reservation_ids:$ids,extend_seconds:$extend}') || return 1
  ntm_swarm_state::make_transport || return $?
  ntm_swarm_state::transport_call renew_file_reservations "$arguments" || return $?
  renewed=$(printf '%s\n' "$ntm_am_result" | jq -c 'if type == "object" then .file_reservations // [] else [] end') || return 1
  ntm_swarm_state::_am_lock_record || return $?
  fresh=$(ntm_swarm_state::load_record "$ntm_am_file") || return $?
  updated=$(printf '%s\n%s\n' "$fresh" "$renewed" | jq -sc --arg slot "$ntm_am_slot" '
    .[1] as $renewed | .[0] | .agents[$slot].reservations //= {}
    | reduce $renewed[] as $r (.;
        if ($r|type) == "object" and (.agents[$slot].reservations|has($r.id|tostring)) then
          .agents[$slot].reservations[($r.id|tostring)].expires_ts = ($r.new_expires_ts // "") else . end)') || return 1
  printf '%s\n' "$updated" | ntm_swarm_state::write_record "$ntm_am_file" || return $?
  ntm_swarm_state::_am_unlock_record || return $?
  ntm_swarm_state::_am_unlock_lifecycle || return $?
  printf '%s\n' "$ntm_am_result" | jq -cS .
  missing=$(printf '%s\n' "$renewed" | jq -c --argjson held "$held" '$held - [.[] | select(type == "object") | .id]') || return 1
  if [[ "$missing" != '[]' ]]; then
    ntm_swarm_state::_am_error 1 "reservations ${missing} were not renewed; stop writing those paths and reserve again"
    return $?
  fi
}

ntm_swarm_state::_am_validate_targets() {
  if ! printf '%s\n' "$ntm_am_notify" | jq -e 'all(.[]; test("^@[A-Za-z0-9._:-]{1,64}$"))' >/dev/null; then
    ntm_swarm_state::_am_error 1 '--notify targets must look like @name'
    return $?
  fi
}

ntm_swarm_state::_am_notify() {
  local sender="$1" message_id="$2" target timeout failures=0 rc error
  timeout=$(ntm_swarm_state::_am_number NTM_SWARM_HCOM_TIMEOUT 30 no) || return $?
  while IFS= read -r target; do
    rc=0
    ntm_swarm_state::_am_run_child "$timeout" strip "${NTM_SWARM_HCOM_COMMAND:-hcom}" send "$target" \
      --from "$sender" --intent inform -- "[${sender}, ${message_id}]" || rc=$?
    if ((rc == 124)); then
      failures=$((failures + 1))
      ntm_swarm_state::_am_log "hcom notify to ${target} did not finish within ${timeout}s"
    elif ((rc != 0)); then
      failures=$((failures + 1)) error=$(<"${ntm_am_tmp}/stderr")
      ntm_swarm_state::_am_log "hcom notify to ${target} failed (exit ${rc}): ${error}"
    fi
  done < <(printf '%s\n' "$ntm_am_notify" | jq -r '.[]')
  if ((failures)); then
    ntm_swarm_state::_am_log "mail sent id=${message_id}; hcom notify failed for ${failures} target(s); retry with: ntm-swarm.sh notify SENDER ${message_id} @name"
    return 75
  fi
}

ntm_swarm_state::_am_message_id() {
  printf '%s\n' "$1" | jq -r '
    if type == "object" then
      [.id, (if (.message|type) == "object" then .message.id else null end),
       (if (.deliveries|type) == "array" and (.deliveries[0]|type) == "object"
        and (.deliveries[0].payload|type) == "object" then .deliveries[0].payload.id else null end)]
      | map(select(. != null)) | if length > 0 then .[0]|tostring else "unknown" end
    else "unknown" end'
}

ntm_swarm_state::_am_do_send() {
  local sender body arguments nonce message_id recipients
  ntm_swarm_state::_am_load_agent "$ntm_am_sender" || return $?
  ntm_swarm_state::_am_require_mail_name || return $?
  sender="$ntm_am_name"
  # Recipients: the --recipient agent of this session (resolved by the record),
  # then each --to mail name, in order and once each.
  recipients='[]'
  if ((ntm_am_recipient_set)); then
    ntm_swarm_state::_am_load_agent "$ntm_am_recipient" || return $?
    ntm_swarm_state::_am_require_mail_name || return $?
    recipients=$(jq -nc --arg r "$ntm_am_name" '[$r]') || return 1
  fi
  recipients=$(printf '%s\n' "$recipients" | jq -c --argjson to "$ntm_am_to" \
    'reduce $to[] as $n (.; if index([$n]) then . else . + [$n] end)') || return 1
  ntm_swarm_state::_am_validate_targets || return $?
  body=$(jq -Rsc .) || return 1
  if ! printf '%s\n' "$body" | jq -e 'test("[^\\s]")' >/dev/null; then
    ntm_swarm_state::_am_error 1 'mail body (stdin) is empty'
    return $?
  fi
  ntm_swarm_state::make_transport || return $?
  arguments=$(printf '%s\n' "$body" | jq -c --arg project "$ntm_am_project" --arg sender "$sender" \
    --argjson to "$recipients" --arg subject "$ntm_am_subject" --arg thread "$ntm_am_thread" \
    --arg importance "$ntm_am_importance" --argjson ack "$ntm_am_ack_required" \
    '{project_key:$project,sender_name:$sender,to:$to,subject:$subject,body_md:.}
     + (if $thread == "" then {} else {thread_id:$thread} end)
     + (if $importance == "" then {} else {importance:$importance} end)
     + (if $ack == 1 then {ack_required:true} else {} end)') || return 1
  # A caller key (an event_id or message_op_id) makes a resend replay the first
  # delivery; the am CLI has no key option, so readers dedupe by the body's id.
  if [[ -n "$ntm_am_idempotency_key" ]]; then
    arguments=$(printf '%s\n' "$arguments" | jq -c --arg key "$ntm_am_idempotency_key" '.idempotency_key=$key') || return 1
  elif [[ "$ntm_am_mode" == http ]]; then
    nonce=$(ntm_swarm_state::_am_nonce) || return 1
    arguments=$(printf '%s\n' "$arguments" | jq -c --arg key "ntm-swarm-mail-${nonce}" '.idempotency_key=$key') || return 1
  fi
  ntm_swarm_state::_am_call_with_replay send_message "$arguments" 'check the recipient inbox before sending again' || return $?
  printf '%s\n' "$ntm_am_result" | jq -cS .
  if [[ "$ntm_am_notify" != '[]' ]]; then
    message_id=$(ntm_swarm_state::_am_message_id "$ntm_am_result") || return 1
    ntm_swarm_state::_am_notify "$sender" "$message_id" || return $?
  fi
}

ntm_swarm_state::_am_do_notify() {
  ntm_swarm_state::_am_load_agent "$ntm_am_sender" || return $?
  ntm_swarm_state::_am_require_mail_name || return $?
  ntm_swarm_state::_am_validate_targets || return $?
  ntm_swarm_state::_am_notify "$ntm_am_name" "$ntm_am_message_id"
}

ntm_swarm_state::_am_do_ack() {
  local arguments
  ntm_swarm_state::_am_load_agent "$ntm_am_identifier" || return $?
  ntm_swarm_state::make_transport || return $?
  ntm_swarm_state::_am_require_mail_name || return $?
  arguments=$(jq -nc --arg project "$ntm_am_project" --arg name "$ntm_am_name" --argjson id "$ntm_am_message_id" \
    '{project_key:$project,agent_name:$name,message_id:$id}') || return 1
  ntm_swarm_state::transport_call acknowledge_message "$arguments" || return $?
  printf '%s\n' "$ntm_am_result" | jq -cS .
}

ntm_swarm_state::_am_do_inbox() {
  local arguments
  ntm_swarm_state::_am_load_agent "$ntm_am_identifier" || return $?
  ntm_swarm_state::make_transport || return $?
  ntm_swarm_state::_am_require_mail_name || return $?
  arguments=$(jq -nc --arg project "$ntm_am_project" --arg name "$ntm_am_name" \
    '{project_key:$project,agent_name:$name,mark_read:false}') || return 1
  ntm_swarm_state::transport_call fetch_inbox "$arguments" || return $?
  printf '%s\n' "$ntm_am_result" | jq -S --indent 2 .
}

ntm_swarm_state::_am_do_ping() {
  local type
  ntm_swarm_state::make_transport || return $?
  if [[ "$ntm_am_mode" != http ]]; then
    ntm_swarm_state::_am_error 6 'am-ping needs a live Agent Mail HTTP server'
    return $?
  fi
  ntm_swarm_state::transport_call health_check '{}' || return $?
  type=$(printf '%s\n' "$ntm_am_result" | jq -r '
    type as $t | if $t == "object" then "dict" elif $t == "array" then "list" elif $t == "null" then "NoneType"
    elif $t == "boolean" then "bool" elif $t == "string" then "str" elif floor == . then "int" else "float" end') || return 1
  jq -ncS --arg protocol "$ntm_am_protocol" --arg session "$ntm_am_session" --arg type "$type" \
    '{transport:"http",protocol_version:(if $protocol == "" then null else $protocol end),session_id_present:($session != ""),result_type:$type}'
}

ntm_swarm_state::_am_do_health() {
  local alive=down transport=unavailable
  ntm_swarm_state::_am_url || return $?
  if ntm_swarm_state::_am_http_post health 3 && printf '%s\n' "$ntm_am_messages" | jq -e '.[0].status == "alive"' >/dev/null; then alive=alive; fi
  ntm_am_error=''
  ntm_swarm_state::_am_token || return $?
  if [[ "${NTM_SWARM_AM_TRANSPORT:-auto}" == cli ]]; then
    transport=cli
  elif [[ "$alive" == alive ]]; then transport=http; fi
  jq -ncS --arg server "$alive" --arg source "$ntm_am_token_source" --arg transport "$transport" \
    '{server:$server,token_source:(if $source == "" then null else $source end),transport:$transport}'
}

ntm_swarm_state::_am_parse() {
  local command="$1" key value allowed base=' file table ' number
  local -a paths=()
  shift
  case "$command" in
    register) allowed=' identifier task ' ;;
    reserve) allowed=' identifier ttl reason max-retries ' ;;
    release) allowed=' identifier mail-name ' ;;
    renew) allowed=' identifier extend ' ;;
    send) allowed=' sender recipient subject notify to thread importance ack-required idempotency-key ' ;;
    notify) allowed=' sender message-id notify ' ;;
    ack) allowed=' identifier message-id ' ;;
    inbox) allowed=' identifier ' ;;
    health | ping) allowed='' base='' ;;
    release_all) allowed='' base=' file ' ;;
    *)
      ntm_swarm_state::_am_error 2 'unknown Agent Mail command'
      return $?
      ;;
  esac
  while (($#)); do
    case "$1" in
      --help | -h)
        printf 'usage: ntm_swarm_state.sh am-%s [options]\n' "$command"
        exit 0
        ;;
      --)
        shift
        while (($#)); do
          paths+=("$1")
          shift
        done
        break
        ;;
      --ack-required)
        # The only valueless option (am-send); other commands reject it below.
        key=ack-required value=true
        shift
        ;;
      --*=*)
        key="${1%%=*}" key="${key#--}" value="${1#*=}"
        shift
        ;;
      --*)
        key="${1#--}"
        if (($# < 2)) || [[ "$2" == --* ]]; then
          ntm_swarm_state::_am_error 2 "argument --${key}: expected one argument"
          return $?
        fi
        value="$2"
        shift 2
        ;;
      -*)
        ntm_swarm_state::_am_error 2 "unrecognized argument: $1"
        return $?
        ;;
      *)
        paths+=("$1")
        shift
        continue
        ;;
    esac
    if [[ "${base}${allowed}" != *" ${key} "* ]]; then
      ntm_swarm_state::_am_error 2 "unrecognized argument: --${key}"
      return $?
    fi
    case "$key" in
      file) ntm_am_file="$value" ;;
      table) ntm_am_table="$value" ;;
      identifier) ntm_am_identifier="$value" ntm_am_identifier_set=1 ;;
      mail-name) ntm_am_mail_name="$value" ntm_am_mail_name_set=1 ;;
      task) ntm_am_task="$value" ;;
      ttl | max-retries | extend)
        if [[ ! "$value" =~ ^[+-]?[0-9]+$ ]]; then
          ntm_swarm_state::_am_error 2 "argument --${key}: invalid int value"
          return $?
        fi
        number=$(printf '%s' "$value" | jq -Rr 'tonumber') || return 2
        case "$key" in ttl) ntm_am_ttl="$number" ;; max-retries) ntm_am_retries="$number" ;; extend) ntm_am_extend="$number" ;; esac
        ;;
      reason) ntm_am_reason="$value" ;;
      sender) ntm_am_sender="$value" ntm_am_sender_set=1 ;;
      recipient) ntm_am_recipient="$value" ntm_am_recipient_set=1 ;;
      to)
        # A raw Agent Mail name (the coordinator may live outside this session); repeatable.
        if [[ ! "$value" =~ ^[A-Za-z][A-Za-z0-9_-]{0,63}$ ]]; then
          ntm_swarm_state::_am_error 2 "argument --to: not an Agent Mail name: ${value}"
          return $?
        fi
        ntm_am_to=$(printf '%s\n' "$ntm_am_to" | jq -c --arg v "$value" 'if index([$v]) then . else . + [$v] end') || return 1
        ;;
      thread)
        if [[ ! "$value" =~ ^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$ ]]; then
          ntm_swarm_state::_am_error 2 "argument --thread: invalid thread id: ${value}"
          return $?
        fi
        ntm_am_thread="$value"
        ;;
      importance)
        case "$value" in
          low | normal | high | urgent) ntm_am_importance="$value" ;;
          *)
            ntm_swarm_state::_am_error 2 'argument --importance: use low, normal, high, or urgent'
            return $?
            ;;
        esac
        ;;
      ack-required) ntm_am_ack_required=1 ;;
      idempotency-key)
        if [[ -z "$value" || ${#value} -gt 256 || "$value" == *[[:cntrl:]]* ]]; then
          ntm_swarm_state::_am_error 2 'argument --idempotency-key: 1 to 256 printable characters'
          return $?
        fi
        ntm_am_idempotency_key="$value"
        ;;
      subject) ntm_am_subject="$value" ntm_am_subject_set=1 ;;
      notify) ntm_am_notify=$(printf '%s\n' "$ntm_am_notify" | jq -c --arg v "$value" '. + [$v]') || return 1 ;;
      message-id)
        if [[ "$command" == ack ]]; then
          if [[ ! "$value" =~ ^[+-]?[0-9]+$ ]]; then
            ntm_swarm_state::_am_error 2 'argument --message-id: invalid int value'
            return $?
          fi
          value=$(printf '%s' "$value" | jq -Rr 'tonumber') || return 2
        fi
        ntm_am_message_id="$value" ntm_am_message_id_set=1
        ;;
    esac
  done
  if [[ "$base" == *' file '* && -z "$ntm_am_file" ]]; then
    ntm_swarm_state::_am_error 2 'the following argument is required: --file'
    return $?
  fi
  case "$command" in
    register | reserve | renew | ack | inbox)
      if ((ntm_am_identifier_set == 0)); then
        ntm_swarm_state::_am_error 2 'the following argument is required: --identifier'
        return $?
      fi
      ;;
    release)
      if ((ntm_am_identifier_set + ntm_am_mail_name_set != 1)); then
        ntm_swarm_state::_am_error 2 'exactly one of --identifier and --mail-name is required'
        return $?
      fi
      ;;
    send)
      if ((ntm_am_sender_set * ntm_am_subject_set == 0)) || { ((ntm_am_recipient_set == 0)) && [[ "$ntm_am_to" == '[]' ]]; }; then
        ntm_swarm_state::_am_error 2 '--sender, --recipient and --subject are required'
        return $?
      fi
      ;;
    notify)
      if ((ntm_am_sender_set == 0)) || [[ "$ntm_am_notify" == '[]' ]]; then
        ntm_swarm_state::_am_error 2 '--sender and --notify are required'
        return $?
      fi
      ;;
  esac
  if [[ "$command" == ack || "$command" == notify ]] && ((ntm_am_message_id_set == 0)); then
    ntm_swarm_state::_am_error 2 '--message-id is required'
    return $?
  fi
  if ((${#paths[@]})); then
    if [[ "$command" != reserve && "$command" != release ]]; then
      ntm_swarm_state::_am_error 2 'unrecognized positional arguments'
      return $?
    fi
    ntm_am_paths=$(printf '%s\0' "${paths[@]}" | jq -Rsc 'split("\u0000")[:-1]') || return 1
  elif [[ "$command" == reserve ]]; then
    ntm_swarm_state::_am_error 2 'the following argument is required: paths'
    return $?
  fi
}

# A complete release-all adapter is exposed for the core owner. It accepts the
# same --file contract and owns lifecycle locking, remote calls and final status.
ntm_swarm_state::_am_do_release_all() {
  local names name arguments failures=0 fresh updated now
  ntm_swarm_state::_am_lock_lifecycle || return $?
  ntm_am_record=$(ntm_swarm_state::load_record "$ntm_am_file") || return $?
  if ! printf '%s\n' "$ntm_am_record" | jq -e '.status == "stopping"' >/dev/null; then
    ntm_swarm_state::_am_error 3 'record is not stopping; refusing release-all'
    return $?
  fi
  ntm_am_project=$(printf '%s\n' "$ntm_am_record" | jq -r '.project_key') || return 1
  names=$(printf '%s\n' "$ntm_am_record" | jq -c '(.agents | if type == "object" then . else {} end)
    | [.[] | .mail_name | select(type == "string" and length > 0)] | unique') || return 1
  if [[ "$names" != '[]' ]]; then ntm_swarm_state::make_transport || return $?; fi
  while IFS= read -r name; do
    ntm_swarm_state::_am_log "releasing reservations for ${name}"
    arguments=$(jq -nc --arg name "$name" --arg project "$ntm_am_project" '{project_key:$project,agent_name:$name}') || return 1
    if ntm_swarm_state::transport_call release_file_reservations "$arguments" && ntm_swarm_state::forget_reservations "$name" null; then
      :
    else
      failures=$((failures + 1))
      ntm_swarm_state::_am_log "error: release for ${name} failed: ${ntm_am_error}"
    fi
  done < <(printf '%s\n' "$names" | jq -r '.[]')
  ntm_swarm_state::_am_lock_record || return $?
  fresh=$(ntm_swarm_state::load_record "$ntm_am_file") || return $?
  now=$(ntm_swarm_state::now) || return 1
  updated=$(printf '%s\n' "$fresh" | jq -c --arg now "$now" --argjson failures "$failures" \
    '.status_at=$now | .status=(if $failures == 0 then "stopped" else "lease_release_failed" end)') || return 1
  printf '%s\n' "$updated" | ntm_swarm_state::write_record "$ntm_am_file" || return $?
  ntm_swarm_state::_am_unlock_record || return $?
  ntm_swarm_state::_am_unlock_lifecycle || return $?
  if ((failures)); then
    ntm_swarm_state::_am_error 1 "${failures} lease release(s) failed; rerun cleanup"
    return $?
  fi
}

ntm_swarm_state::_am_main() {
  local command="$1" rc=0
  # Dynamic locals are shared by the domain functions, never exported. The
  # command wrappers below isolate traps and options from a sourcing caller.
  local ntm_am_tmp='' ntm_am_error='' ntm_am_config='' ntm_am_token='' ntm_am_token_source=''
  local ntm_am_url='' ntm_am_health_url='' ntm_am_mode='' ntm_am_timeout=30
  local ntm_am_session='' ntm_am_protocol='' ntm_am_initialized=0 ntm_am_next_id=0
  local ntm_am_messages='[]' ntm_am_result='null' ntm_am_http_status='' ntm_am_stream_matched=0
  local ntm_am_child_pid='' ntm_am_timer_pid='' ntm_am_http_active=0 ntm_am_lifecycle_locked=0 ntm_am_record_locked=0
  local ntm_am_record='' ntm_am_agent='' ntm_am_project='' ntm_am_slot='' ntm_am_name=''
  local ntm_am_pending='' ntm_am_inflight='[]' ntm_am_hint='' ntm_am_outcome='' ntm_am_grant_count=0
  local ntm_am_file='' ntm_am_table='' ntm_am_identifier='' ntm_am_mail_name='' ntm_am_paths='[]'
  local ntm_am_task='Swarm participant' ntm_am_ttl=900 ntm_am_reason='ntm-swarm reservation' ntm_am_retries=5 ntm_am_extend=900
  local ntm_am_sender='' ntm_am_recipient='' ntm_am_subject='' ntm_am_notify='[]' ntm_am_message_id=''
  local ntm_am_to='[]' ntm_am_thread='' ntm_am_importance='' ntm_am_idempotency_key='' ntm_am_ack_required=0
  local ntm_am_identifier_set=0 ntm_am_mail_name_set=0 ntm_am_sender_set=0 ntm_am_recipient_set=0 ntm_am_subject_set=0 ntm_am_message_id_set=0
  shift
  if ntm_swarm_state::_am_parse "$command" "$@"; then :; else
    rc=$?
    ntm_swarm_state::_am_log "error: ${ntm_am_error}"
    exit "$rc"
  fi
  umask 077
  ntm_am_tmp=$(mktemp -d "${TMPDIR:-/tmp}/ntm-mail.XXXXXXXX") || exit 1
  trap 'ntm_swarm_state::_am_exit "$?"' EXIT
  trap 'ntm_swarm_state::_am_interrupt 143' TERM
  trap 'ntm_swarm_state::_am_interrupt 130' INT
  trap 'ntm_swarm_state::_am_interrupt 129' HUP
  "ntm_swarm_state::_am_do_${command}" || rc=$?
  if ((rc != 0)) && [[ -n "$ntm_am_error" ]]; then ntm_swarm_state::_am_log "error: ${ntm_am_error}"; fi
  exit "$rc"
}

# In executable mode the signal handler must live in the CLI PID itself, not a
# foreground subshell whose parent could exit before grant recovery completes.
# Sourced library calls still isolate options, traps and the exit boundary.
ntm_swarm_state::_am_entry() {
  if [[ "${0##*/}" == ntm_swarm_state.sh ]]; then
    ntm_swarm_state::_am_main "$@"
  else
    (ntm_swarm_state::_am_main "$@")
  fi
}

ntm_swarm_state::cmd_am_register() { ntm_swarm_state::_am_entry register "$@"; }
ntm_swarm_state::cmd_am_reserve() { ntm_swarm_state::_am_entry reserve "$@"; }
ntm_swarm_state::cmd_am_release() { ntm_swarm_state::_am_entry release "$@"; }
ntm_swarm_state::cmd_am_renew() { ntm_swarm_state::_am_entry renew "$@"; }
ntm_swarm_state::cmd_am_send() { ntm_swarm_state::_am_entry send "$@"; }
ntm_swarm_state::cmd_am_notify() { ntm_swarm_state::_am_entry notify "$@"; }
ntm_swarm_state::cmd_am_ack() { ntm_swarm_state::_am_entry ack "$@"; }
ntm_swarm_state::cmd_am_inbox() { ntm_swarm_state::_am_entry inbox "$@"; }
ntm_swarm_state::cmd_am_ping() { ntm_swarm_state::_am_entry ping "$@"; }
ntm_swarm_state::cmd_am_health() { ntm_swarm_state::_am_entry health "$@"; }
ntm_swarm_state::am_release_all() { ntm_swarm_state::_am_entry release_all "$@"; }
