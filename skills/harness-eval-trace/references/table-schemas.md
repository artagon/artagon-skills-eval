# Campaign table schemas

Compaction places Parquet files and DuckDB catalogs under the campaign's `tables/` directory. The CLI queries `public.duckdb`, or `public.sqlite` when the fallback is available. Only training and validation trials enter the public catalog. Child rows join to `trials` on `trial_id`. Timestamps ending in `_ns` are nanoseconds. Durations ending in `_ms` are milliseconds.

## `trials`

One row per recorded trial. Check the split, verifier outcome, requested and observed model, and usage completeness before comparing arms.

| DuckDB type | Columns |
| --- | --- |
| VARCHAR | `trial_id`, `campaign_id`, `arm_id`, `task_id`, `harness`, `block_id`, `split`, `model`, `observed_model`, `effort`, `auth_mode`, `execution_mode`, `status`, `layers_present_json`, `final_output_text` |
| BIGINT | `input_tokens`, `output_tokens`, `cache_read_tokens`, `reasoning_tokens`, `exit_code`, `redacted_count`, `started_wall_ns`, `ended_wall_ns`, `tool_call_count`, `mcp_call_count`, `mcp_cassette_miss_count`, `file_diff_count`, `hook_event_count`, `otel_span_count` |
| DOUBLE | `cost_usd`, `ttft_ms`, `judge_score`, `duration_ms` |
| BOOLEAN | `verified_success`, `redaction_applied`, `usage_complete`, `cost_complete` |

## `spans`

One row per operation. Reconstruct a waterfall with trace, span, and parent span identifiers. Check the source layer when two systems observe the same operation.

| DuckDB type | Columns |
| --- | --- |
| VARCHAR | `trial_id`, `campaign_id`, `arm_id`, `task_id`, `harness`, `schema_version`, `trace_id`, `span_id`, `parent_span_id`, `span_kind`, `name`, `source_layer`, `status`, `model`, `tool_name`, `tool_use_id`, `attributes_json` |
| BIGINT | `input_tokens`, `output_tokens`, `cache_read_tokens`, `reasoning_tokens`, `start_wall_ns`, `end_wall_ns` |
| DOUBLE | `cost_usd`, `ttft_ms`, `duration_ms` |
| BOOLEAN | `redaction_applied` |

## `tool_calls`

One row per native tool invocation. Group by tool name and status for failures. Correlate an invocation with hook events when a tool-use ID is present.

| DuckDB type | Columns |
| --- | --- |
| VARCHAR | `trial_id`, `tool_use_id`, `tool_name`, `source_layer`, `status`, `arguments_json`, `result_summary` |
| BIGINT | `call_index`, `start_wall_ns`, `end_wall_ns` |
| DOUBLE | `duration_ms` |
| BOOLEAN | `redaction_applied` |

## `mcp_calls`

One row per MCP exchange. Inspect exact and normalized request digests, the match tier, and the miss flag when investigating a cassette.

| DuckDB type | Columns |
| --- | --- |
| VARCHAR | `trial_id`, `schema_version`, `server_name`, `jsonrpc_id`, `method`, `tool_name`, `exact_jcs_sha256`, `normalized_jcs_sha256`, `match_tier`, `request_params_json`, `response_summary_json` |
| BIGINT | `seq`, `recv_wall_ns`, `recv_mono_ns` |
| DOUBLE | `duration_ms` |
| BOOLEAN | `cassette_miss`, `is_error`, `redaction_applied` |

## `file_diffs`

One row per workspace file change. Added files lack a before digest and deleted files lack an after digest. A digest identifies a change but cannot identify which tool caused it.

| DuckDB type | Columns |
| --- | --- |
| VARCHAR | `trial_id`, `rel_path`, `change_kind`, `before_sha256`, `after_sha256` |
| BIGINT | `before_size`, `after_size` |
| BOOLEAN | `redaction_applied` |

## `hook_events`

One row per hook delivery. Use event_index for trial-local ordering, lifecycle_kind for grouping, and agent_id for subagent activity. Check truncated before interpreting the payload.

| DuckDB type | Columns |
| --- | --- |
| VARCHAR | `trial_id`, `campaign_id`, `arm_id`, `task_id`, `harness`, `event_name`, `lifecycle_kind`, `transport`, `tool_name`, `tool_use_id`, `turn_id`, `agent_id`, `session_id`, `status`, `payload_json` |
| BIGINT | `event_index`, `recv_wall_ns`, `recv_mono_ns`, `pid`, `ppid` |
| BOOLEAN | `truncated`, `redaction_applied` |

Fields ending in `_json` contain serialized values. The `redaction_applied` flag marks pre-redacted rows. Use `redacted_count` on the trial to inspect the number of replacements.
