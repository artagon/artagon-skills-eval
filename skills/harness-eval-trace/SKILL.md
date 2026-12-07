---
name: harness-eval-trace
description: Use when inspecting campaign traces, querying read-only DuckDB data, comparing hook events with workspace changes, or exporting redacted OpenTelemetry spans.
---

# Inspect campaign traces

Use `harness-eval --output json trace-query --campaign CAMPAIGN_DIR --sql "SELECT arm_id, COUNT(*) AS trials FROM trials GROUP BY arm_id"` for a read-only count of recorded training and validation trials.

## Select the evidence

| Capture layer | What it can establish |
| --- | --- |
| Hooks | Tool, session, permission, and subagent observations in `hook_events`. |
| OpenTelemetry | Span relationships, timing, and available usage fields in `spans`. |
| Native transcripts | Harness-reported activity and tool calls in `tool_calls`. |
| Supervisor | Trial outcomes in `trials`, cassette matches in `mcp_calls`, and workspace changes in `file_diffs`. |

Check the layers recorded for each trial. Join child tables by `trial_id`. Aggregate each child table before joining counts to avoid multiplying rows.

## Query or export

1. Select a single read-only `SELECT` or `WITH` statement from the [SQL and export recipes](references/sql-and-export-recipes.md). Use the [six table schemas](references/table-schemas.md) to check field names and types.
2. Trace queries use a read-only public catalog. Unsafe SQL, including external file reads, is rejected with exit 5. A missing campaign store yields a query error. When the operator asks for a query and supplies no campaign, return the SQL alone.
3. To write a local export, select `trace-export --format otlp-json --out spans.json`. Test and unsplit payloads require `--hash-holdout-payloads` together with `--hmac-key-file` pointing to a `0600` private key file; keep key contents out of diagnostics.
4. Send spans only to an authorized destination. The core OTLP transport defaults to loopback. Phoenix and MLflow have separate optional sink adapters. If a sink returns exit 69, report it as unavailable and preserve the campaign artifacts.

Skill marker: `artagon-skills-eval/harness-eval-trace/v1`.
