# DuckDB SQL and Trace Export Recipes (`harness-eval-trace`)

## 1. Recorded Trial Pass Rate by Arm, Latency, and Token Summary

```sql
SELECT
  arm_id,
  harness,
  auth_mode,
  COUNT(*) AS trials,
  AVG(CASE WHEN verified_success THEN 1.0 ELSE 0.0 END) AS recorded_pass_rate,
  AVG(duration_ms) AS mean_duration_ms,
  SUM(input_tokens) AS total_input_tokens,
  SUM(cache_read_tokens) AS total_cache_read_tokens,
  SUM(output_tokens) AS total_output_tokens,
  SUM(mcp_cassette_miss_count) AS cassette_misses
FROM trials
GROUP BY arm_id, harness, auth_mode
ORDER BY arm_id
```

## 2. Tool Error Hotspots Across Harnesses

```sql
SELECT
  t.arm_id,
  t.harness,
  c.tool_name,
  COUNT(*) AS calls,
  SUM(CASE WHEN c.status = 'error' THEN 1 ELSE 0 END) AS errors,
  AVG(c.duration_ms) AS avg_ms
FROM tool_calls AS c
JOIN trials AS t ON t.trial_id = c.trial_id
GROUP BY t.arm_id, t.harness, c.tool_name
ORDER BY errors DESC, calls DESC
```

## 3. Find workspace changes in trials without a recorded file-edit tool

```sql
SELECT
  d.trial_id,
  t.arm_id,
  d.rel_path,
  d.change_kind
FROM file_diffs AS d
JOIN trials AS t ON t.trial_id = d.trial_id
WHERE NOT EXISTS (
  SELECT 1
  FROM tool_calls AS c
  WHERE c.trial_id = d.trial_id
    AND c.tool_name IN ('Edit', 'Write', 'MultiEdit', 'apply_patch', 'edit_file', 'write_file')
)
ORDER BY d.trial_id, d.rel_path
```

## 4. Inspect Unmatched MCP Cassette Requests (`cassette_miss`)

```sql
SELECT
  trial_id,
  server_name,
  tool_name,
  normalized_jcs_sha256,
  COUNT(*) AS misses
FROM mcp_calls
WHERE cassette_miss
GROUP BY trial_id, server_name, tool_name, normalized_jcs_sha256
ORDER BY misses DESC
```

## 5. Export redacted OpenTelemetry data

Write a local OTLP JSON file. Campaigns containing test or unsplit trials require `--hash-holdout-payloads` together with `--hmac-key-file` pointing to a `0600` private HMAC key file. Create a 32-byte key as 64 ASCII hexadecimal characters with `openssl rand -hex 32`, then restrict its permissions with `chmod 0600 HMAC_KEY_FILE`.

```sh
harness-eval --output json trace-export --campaign CAMPAIGN_DIR --format otlp-json --hash-holdout-payloads --hmac-key-file HMAC_KEY_FILE --out spans.json
```

To send spans to an authorized local collector that accepts OTLP/HTTP JSON, specify its endpoint as the destination. Inspect the export receipt before reporting delivery.

```sh
harness-eval --output json trace-export --campaign CAMPAIGN_DIR --format otlp-json --hash-holdout-payloads --hmac-key-file HMAC_KEY_FILE --endpoint http://127.0.0.1:4318/v1/traces
```

## 6. Inspect Lifecycle, Compaction, Permission, and Subagent Hook Events

```sql
SELECT
  arm_id,
  harness,
  lifecycle_kind,
  event_name,
  COUNT(*) AS events,
  SUM(CASE WHEN status = 'error' THEN 1 ELSE 0 END) AS error_events,
  COUNT(DISTINCT agent_id) AS distinct_subagents
FROM hook_events
WHERE lifecycle_kind IN ('session', 'compact', 'subagent', 'permission', 'model_request', 'event')
GROUP BY arm_id, harness, lifecycle_kind, event_name
ORDER BY arm_id, lifecycle_kind, events DESC
```

```sql
SELECT
  arm_id,
  harness,
  span_kind,
  name,
  COUNT(*) AS span_count,
  AVG(duration_ms) AS mean_ms,
  MAX(duration_ms) AS max_ms
FROM spans
WHERE span_kind IN ('hook_lifecycle', 'subagent')
GROUP BY arm_id, harness, span_kind, name
ORDER BY arm_id, span_kind, mean_ms DESC
```
