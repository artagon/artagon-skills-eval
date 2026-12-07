"""Stable analytical schemas, including columns for campaigns with no child rows."""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType
from typing import Final

from artagon_eval_core.domain.trace_models import (
    FileDiffRecord,
    HookEventRecord,
    McpCallRecord,
    SpanRecord,
    ToolCallRecord,
    TraceTableName,
    TrialRecord,
)
from artagon_eval_core.domain.types import FrozenModel

_MODELS: Final[Mapping[TraceTableName, type[FrozenModel]]] = MappingProxyType(
    {
        "trials": TrialRecord,
        "spans": SpanRecord,
        "tool_calls": ToolCallRecord,
        "mcp_calls": McpCallRecord,
        "file_diffs": FileDiffRecord,
        "hook_events": HookEventRecord,
    }
)
NESTED: Final = frozenset(
    ["layers_present", "attributes", "arguments", "request_params", "response_summary", "payload"]
)
_INTS: Final = frozenset(
    [
        "exit_code",
        "redacted_count",
        "input_tokens",
        "output_tokens",
        "cache_read_tokens",
        "reasoning_tokens",
        "seq",
        "pid",
        "ppid",
        "before_size",
        "after_size",
    ]
)
_BOOLS: Final = frozenset(
    [
        "redaction_applied",
        "verified_success",
        "usage_complete",
        "cost_complete",
        "cassette_miss",
        "is_error",
        "truncated",
    ]
)
_FLOATS: Final = frozenset(("judge_score", "duration_ms", "cost_usd", "ttft_ms"))


def column_type(name: str) -> str:
    if name in _INTS or name.endswith(("_ns", "_count", "_index")):
        return "BIGINT"
    if name in _FLOATS:
        return "DOUBLE"
    if name in _BOOLS:
        return "BOOLEAN"
    return "VARCHAR"


def columns(table: TraceTableName) -> tuple[str, ...]:
    fields = tuple(f"{k}_json" if k in NESTED else k for k in _MODELS[table].model_fields)
    if table == "trials":
        return (*fields, "final_output_text")
    if table == "file_diffs":
        return (*fields, "redaction_applied")
    return fields
