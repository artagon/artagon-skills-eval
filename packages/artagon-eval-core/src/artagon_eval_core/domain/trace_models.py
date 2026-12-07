"""Frozen pre-redacted record models for the six 4-layer trace tables (DuckDB/Parquet)."""

from __future__ import annotations

from typing import Final, Literal, Self

from expression import NOTHING
from pydantic import Field, model_validator
from rpds import HashTrieMap

from artagon_eval_core.domain.fp import NullableOption
from artagon_eval_core.domain.primitives import (
    ArmId,
    BlockId,
    CampaignId,
    EffortLevel,
    ExecutionMode,
    HarnessName,
    ModelId,
    NonEmptyStr,
    NonNegFloat,
    NonNegInt,
    RedactedJsonValue,
    RedactedStr,
    RelativeRepoPath,
    Sha256Hex,
    TaskId,
    TaskSplit,
    TrialId,
    UnitFloat,
)
from artagon_eval_core.domain.types import FrozenModel, PersistentMap

TraceWireStatus = Literal[
    "completed",
    "failed",
    "timeout",
    "quota_censored",
    "billing_violation",
    "isolation_failed",
    "cassette_miss_failed",
    "multiplexer_failed",
]
TRACE_WIRE_STATUSES: Final[tuple[TraceWireStatus, ...]] = (
    "completed",
    "failed",
    "timeout",
    "quota_censored",
    "billing_violation",
    "isolation_failed",
    "cassette_miss_failed",
    "multiplexer_failed",
)
TraceTableName = Literal["trials", "spans", "tool_calls", "mcp_calls", "file_diffs", "hook_events"]
TRACE_TABLE_NAMES: Final[tuple[TraceTableName, ...]] = (
    "trials",
    "spans",
    "tool_calls",
    "mcp_calls",
    "file_diffs",
    "hook_events",
)

TraceLayer = Literal["hook", "otel", "transcript", "supervisor"]
SpanSourceLayer = Literal["hook", "otel", "transcript", "supervisor", "fused"]
ToolCallSourceLayer = Literal["hook", "otel", "transcript", "fused"]
SpanKind = Literal[
    "invoke_agent", "chat", "execute_tool", "mcp_rpc", "hook_lifecycle", "subagent", "supervisor"
]
SpanStatus = Literal["ok", "error", "unset"]
ToolCallStatus = Literal["ok", "error", "unknown"]
McpMatchTier = Literal["protocol", "exact", "normalized", "match_keys", "default_response", "miss"]
FileChangeKind = Literal["added", "modified", "deleted"]
HookTransport = Literal["unix_socket", "hmac_append", "unknown"]
TraceAuthMode = Literal["subscription", "api_key"]


def _empty_attributes() -> HashTrieMap[str, RedactedJsonValue]:
    return HashTrieMap()


class _TrialScoped(FrozenModel):
    trial_id: TrialId  # every trace row joins to `trials.trial_id`


class _ArmScoped(_TrialScoped):
    campaign_id: CampaignId
    arm_id: ArmId
    task_id: TaskId
    harness: HarnessName


class _UsageColumns(FrozenModel):
    input_tokens: NullableOption[NonNegInt] = NOTHING
    output_tokens: NullableOption[NonNegInt] = NOTHING
    cache_read_tokens: NullableOption[NonNegInt] = NOTHING
    reasoning_tokens: NullableOption[NonNegInt] = NOTHING
    cost_usd: NullableOption[NonNegFloat] = NOTHING
    ttft_ms: NullableOption[NonNegFloat] = NOTHING


class TrialRecord(_ArmScoped, _UsageColumns):
    """One `trials` row: identity, outcome, wall-clock window, and per-trial counters."""

    block_id: NullableOption[BlockId] = NOTHING
    split: NullableOption[TaskSplit] = NOTHING
    model: NullableOption[ModelId] = NOTHING
    observed_model: NullableOption[ModelId] = NOTHING
    effort: NullableOption[EffortLevel] = NOTHING
    auth_mode: TraceAuthMode
    execution_mode: ExecutionMode
    status: TraceWireStatus
    exit_code: NullableOption[int] = NOTHING
    verified_success: NullableOption[bool] = NOTHING
    judge_score: NullableOption[UnitFloat] = NOTHING
    redaction_applied: Literal[True] = True
    redacted_count: NonNegInt = 0
    started_wall_ns: NonNegInt
    ended_wall_ns: NonNegInt
    duration_ms: NonNegFloat
    usage_complete: bool = False
    cost_complete: bool = False
    tool_call_count: NonNegInt = 0
    mcp_call_count: NonNegInt = 0
    mcp_cassette_miss_count: NonNegInt = 0
    file_diff_count: NonNegInt = 0
    hook_event_count: NonNegInt = 0
    otel_span_count: NonNegInt = 0
    layers_present: tuple[TraceLayer, ...] = ()

    @model_validator(mode="after")
    def _validate_wall_window(self) -> Self:
        if self.ended_wall_ns < self.started_wall_ns:
            msg = "TrialRecord.ended_wall_ns must be >= started_wall_ns"
            raise ValueError(msg)
        if len(frozenset(self.layers_present)) != len(self.layers_present):
            msg = "TrialRecord.layers_present must not repeat a layer"
            raise ValueError(msg)
        return self


class SpanRecord(_ArmScoped, _UsageColumns):
    """One `spans` row: a fused hook/OTel/transcript/supervisor span with redacted attributes."""

    schema_version: Literal["harness-eval-span/v1"] = "harness-eval-span/v1"
    trace_id: NonEmptyStr
    span_id: NonEmptyStr
    parent_span_id: NullableOption[NonEmptyStr] = NOTHING
    span_kind: SpanKind
    name: RedactedStr
    source_layer: SpanSourceLayer
    start_wall_ns: NonNegInt
    end_wall_ns: NonNegInt
    duration_ms: NonNegFloat
    status: SpanStatus
    model: NullableOption[ModelId] = NOTHING
    tool_name: NullableOption[NonEmptyStr] = NOTHING
    tool_use_id: NullableOption[NonEmptyStr] = NOTHING
    attributes: PersistentMap[str, RedactedJsonValue] = Field(default_factory=_empty_attributes)
    redaction_applied: Literal[True] = True

    @model_validator(mode="after")
    def _validate_span_window(self) -> Self:
        if self.end_wall_ns < self.start_wall_ns:
            msg = "SpanRecord.end_wall_ns must be >= start_wall_ns"
            raise ValueError(msg)
        if self.parent_span_id.map(lambda parent: parent == self.span_id).default_value(False):
            msg = "SpanRecord.parent_span_id must differ from span_id"
            raise ValueError(msg)
        return self


class ToolCallRecord(_TrialScoped):
    """One `tool_calls` row: a native tool invocation with redacted arguments and summary."""

    call_index: NonNegInt
    tool_use_id: NullableOption[NonEmptyStr] = NOTHING
    tool_name: NonEmptyStr
    source_layer: ToolCallSourceLayer
    start_wall_ns: NullableOption[NonNegInt] = NOTHING
    end_wall_ns: NullableOption[NonNegInt] = NOTHING
    duration_ms: NullableOption[NonNegFloat] = NOTHING
    status: ToolCallStatus
    arguments: RedactedJsonValue = None
    result_summary: NullableOption[RedactedStr] = NOTHING
    redaction_applied: Literal[True] = True


class McpCallRecord(_TrialScoped):
    """One `mcp_calls` row: a proxied JSON-RPC exchange with its cassette match evidence."""

    schema_version: Literal["harness-eval-mcp-call/v1"] = "harness-eval-mcp-call/v1"
    server_name: NonEmptyStr
    seq: NonNegInt
    jsonrpc_id: NullableOption[NonEmptyStr] = NOTHING
    recv_wall_ns: NonNegInt
    recv_mono_ns: NonNegInt
    duration_ms: NonNegFloat
    method: NonEmptyStr
    tool_name: NullableOption[NonEmptyStr] = NOTHING
    exact_jcs_sha256: NullableOption[Sha256Hex] = NOTHING
    normalized_jcs_sha256: NullableOption[Sha256Hex] = NOTHING
    match_tier: McpMatchTier
    cassette_miss: bool
    is_error: bool
    request_params: RedactedJsonValue = None
    response_summary: RedactedJsonValue = None
    redaction_applied: Literal[True] = True

    @model_validator(mode="after")
    def _validate_miss_consistency(self) -> Self:
        if self.cassette_miss and self.match_tier != "miss":
            msg = "McpCallRecord.cassette_miss requires match_tier == 'miss'"
            raise ValueError(msg)
        return self


class FileDiffRecord(_TrialScoped):
    """One `file_diffs` row: a workspace-relative content change keyed by before/after digests."""

    rel_path: RelativeRepoPath
    change_kind: FileChangeKind
    before_sha256: NullableOption[Sha256Hex] = NOTHING
    after_sha256: NullableOption[Sha256Hex] = NOTHING
    before_size: NullableOption[NonNegInt] = NOTHING
    after_size: NullableOption[NonNegInt] = NOTHING

    @model_validator(mode="after")
    def _validate_digest_presence(self) -> Self:
        if self.change_kind != "added" and self.before_sha256.is_none():
            msg = "FileDiffRecord.before_sha256 is required unless change_kind == 'added'"
            raise ValueError(msg)
        if self.change_kind != "deleted" and self.after_sha256.is_none():
            msg = "FileDiffRecord.after_sha256 is required unless change_kind == 'deleted'"
            raise ValueError(msg)
        return self


class HookEventRecord(_ArmScoped):
    """One `hook_events` row: a normalized lifecycle hook delivery with a redacted payload."""

    event_index: NonNegInt
    event_name: NonEmptyStr
    lifecycle_kind: NullableOption[NonEmptyStr] = NOTHING
    recv_wall_ns: NonNegInt
    recv_mono_ns: NonNegInt
    pid: NullableOption[NonNegInt] = NOTHING
    ppid: NullableOption[NonNegInt] = NOTHING
    transport: HookTransport = "unknown"
    truncated: bool = False
    tool_name: NullableOption[NonEmptyStr] = NOTHING
    tool_use_id: NullableOption[NonEmptyStr] = NOTHING
    turn_id: NullableOption[NonEmptyStr] = NOTHING
    agent_id: NullableOption[NonEmptyStr] = NOTHING
    session_id: NullableOption[NonEmptyStr] = NOTHING
    status: NullableOption[SpanStatus] = NOTHING
    payload: RedactedJsonValue = None
    redaction_applied: Literal[True] = True


class FourLayerTrialTrace(FrozenModel):
    """Complete pre-redacted trace of one trial across all six tables."""

    schema_version: Literal["harness-eval-trace/v1"] = "harness-eval-trace/v1"
    trial: TrialRecord
    spans: tuple[SpanRecord, ...] = ()
    tool_calls: tuple[ToolCallRecord, ...] = ()
    mcp_calls: tuple[McpCallRecord, ...] = ()
    file_diffs: tuple[FileDiffRecord, ...] = ()
    hook_events: tuple[HookEventRecord, ...] = ()
    final_output_text: NullableOption[RedactedStr] = NOTHING
    redaction_applied: Literal[True] = True

    @model_validator(mode="after")
    def _validate_row_ownership(self) -> Self:
        rows = (*self.spans, *self.tool_calls, *self.mcp_calls, *self.file_diffs, *self.hook_events)
        if any(row.trial_id != self.trial.trial_id for row in rows):
            msg = "FourLayerTrialTrace rows must all share trial.trial_id"
            raise ValueError(msg)
        if len(frozenset(span.span_id for span in self.spans)) != len(self.spans):
            msg = "FourLayerTrialTrace.spans must have unique span_id values"
            raise ValueError(msg)
        return self


def trace_row_counts(trace: FourLayerTrialTrace) -> HashTrieMap[TraceTableName, int]:
    """Per-table row counts of one trace, keyed in `TRACE_TABLE_NAMES` order."""
    child_counts = (
        len(trace.spans),
        len(trace.tool_calls),
        len(trace.mcp_calls),
        len(trace.file_diffs),
        len(trace.hook_events),
    )
    return HashTrieMap(zip(TRACE_TABLE_NAMES, (1, *child_counts), strict=True))
