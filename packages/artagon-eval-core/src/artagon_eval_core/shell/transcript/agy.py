"""Antigravity (`agy`) stream-json and brain `transcript_full.jsonl` decoders."""

from __future__ import annotations

from functools import partial

from artagon_eval_core.domain.errors import EvalResult
from artagon_eval_core.domain.trace_models import ToolCallStatus
from artagon_eval_core.ports.effects import SecretScrubberPort
from artagon_eval_core.shell.transcript.builder import TranscriptAccumulator, text_of
from artagon_eval_core.shell.transcript.common import (
    DecodedTranscript,
    DecodedUsage,
    JsonObject,
    get_int,
    get_obj,
    get_seq,
    get_str,
    is_object,
    iter_json_objects,
    opt,
)

_OK_STATES = frozenset({"success", "done", "ok", "completed"})
_ERROR_STATES = frozenset({"error", "failed", "failure", "cancelled"})


def agy_usage(usage: JsonObject) -> DecodedUsage:
    return DecodedUsage(
        input_tokens=opt(get_int(usage, "input_tokens", "inputTokens")),
        output_tokens=opt(get_int(usage, "output_tokens", "outputTokens")),
        cache_read_tokens=opt(get_int(usage, "cache_read_tokens", "cached_tokens")),
        reasoning_tokens=opt(get_int(usage, "thinking_tokens", "reasoning_tokens")),
    )


def _status(raw: str | None) -> ToolCallStatus:
    low = (raw or "").lower()
    if low in _OK_STATES:
        return "ok"
    return "error" if low in _ERROR_STATES else "unknown"


def _stream_event(acc: TranscriptAccumulator, kind: str, event: JsonObject) -> None:
    body = get_obj(event, kind)
    if kind == "init":
        acc.observe_model(get_str(body, "model"))
    elif kind == "result":
        acc.add_usage(agy_usage(get_obj(body, "usage") or get_obj(event, "stats")))
        acc.observe_text(get_str(body, "response", "text"))
    elif kind == "tool_use":
        acc.upsert_call(
            get_str(event, "tool_id", "id"),
            get_str(event, "tool_name", "name"),
            event.get("parameters", event.get("args")),
        )
    elif kind == "tool_result":
        tool_id = get_str(event, "tool_id", "id")
        acc.set_result(tool_id, _status(get_str(event, "status")), text_of(event.get("output")))
    elif kind == "message" and get_str(event, "role") == "assistant":
        acc.observe_text(text_of(event.get("content")))


def decode_agy_stream(text: str, scrubber: SecretScrubberPort) -> EvalResult[DecodedTranscript]:
    """Decode `agy --output-format stream-json` (`event` or `type` discriminated)."""
    events, skipped = iter_json_objects(text)
    acc = TranscriptAccumulator("agy", "agy_stream", skipped_lines=skipped)
    for event in events:
        kind = get_str(event, "event", "type") or ""
        acc.absorb(partial(_stream_event, acc, kind, event), None)
    return acc.build(scrubber)


def _brain_step(acc: TranscriptAccumulator, step: JsonObject) -> None:
    for call in get_seq(step, "tool_calls"):
        if is_object(call):
            call_id = get_str(call, "id")
            acc.upsert_call(call_id, get_str(call, "name"), call.get("args"))
            acc.set_result(call_id, _status(get_str(step, "status")), None)
    result_id = get_str(step, "tool_call_id")
    if result_id is not None:
        acc.set_result(result_id, _status(get_str(step, "status")), text_of(step.get("output")))
    if get_str(step, "type") == "PLANNER_RESPONSE":
        acc.observe_text(get_str(step, "response", "text"))
    acc.observe_model(get_str(step, "model"))


def decode_agy_brain(text: str, scrubber: SecretScrubberPort) -> EvalResult[DecodedTranscript]:
    """Decode the agy brain `.system_generated/logs/transcript_full.jsonl` step log."""
    steps, skipped = iter_json_objects(text)
    acc = TranscriptAccumulator("agy", "agy_brain", skipped_lines=skipped)
    for step in steps:
        acc.absorb(partial(_brain_step, acc, step), None)
    return acc.build(scrubber)
