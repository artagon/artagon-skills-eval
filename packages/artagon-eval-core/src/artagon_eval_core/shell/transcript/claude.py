"""Claude Code `--output-format stream-json` transcript decoder."""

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
    ReasoningKind,
    get_float,
    get_int,
    get_obj,
    get_seq,
    get_str,
    is_object,
    iter_json_objects,
    opt,
)


def claude_usage(usage: JsonObject, cost: float | None = None) -> DecodedUsage:
    return DecodedUsage(
        input_tokens=opt(get_int(usage, "input_tokens")),
        output_tokens=opt(get_int(usage, "output_tokens")),
        cache_read_tokens=opt(get_int(usage, "cache_read_input_tokens", "cache_read_tokens")),
        reasoning_tokens=opt(get_int(usage, "reasoning_tokens", "thinking_tokens")),
        cost_usd=opt(cost),
    )


def _assistant(acc: TranscriptAccumulator, message: JsonObject) -> None:
    acc.observe_model(get_str(message, "model"))
    for block in get_seq(message, "content"):
        if not is_object(block):
            continue
        kind = get_str(block, "type")
        if kind == "tool_use":
            acc.upsert_call(get_str(block, "id"), get_str(block, "name"), block.get("input"))
        elif kind == "text":
            acc.observe_text(get_str(block, "text"))
        elif kind == "thinking":
            text = get_str(block, "thinking", "text")
            reasoning_kind: ReasoningKind = "thinking" if text is not None else "encrypted"
            acc.upsert_reasoning(
                get_str(block, "id"),
                reasoning_kind,
                text,
                encrypted_present=bool(get_str(block, "signature")),
            )
        elif kind == "redacted_thinking":
            acc.upsert_reasoning(get_str(block, "id"), "encrypted", None, encrypted_present=True)


def _user(acc: TranscriptAccumulator, message: JsonObject) -> None:
    for block in get_seq(message, "content"):
        if is_object(block) and get_str(block, "type") == "tool_result":
            status: ToolCallStatus = "error" if block.get("is_error") is True else "ok"
            acc.set_result(get_str(block, "tool_use_id"), status, text_of(block.get("content")))


def _result(acc: TranscriptAccumulator, event: JsonObject) -> None:
    acc.observe_text(get_str(event, "result"))
    usage = get_obj(event, "usage")
    cost = get_float(event, "total_cost_usd", "cost_usd")
    if usage or cost is not None:
        acc.add_usage(claude_usage(usage, cost))


def _event(acc: TranscriptAccumulator, event: JsonObject) -> None:
    kind = get_str(event, "type")
    if kind == "system":
        acc.observe_model(get_str(event, "model"))
    elif kind == "assistant":
        _assistant(acc, get_obj(event, "message"))
    elif kind == "user":
        _user(acc, get_obj(event, "message"))
    elif kind == "result":
        _result(acc, event)


def decode_claude(text: str, scrubber: SecretScrubberPort) -> EvalResult[DecodedTranscript]:
    """Decode Claude stream-json JSONL; malformed lines are counted, never raised."""
    events, skipped = iter_json_objects(text)
    acc = TranscriptAccumulator("claude", "claude_stream", skipped_lines=skipped)
    for event in events:
        acc.absorb(partial(_event, acc, event), None)
    return acc.build(scrubber)
