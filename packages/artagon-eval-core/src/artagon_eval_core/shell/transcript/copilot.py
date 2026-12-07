"""GitHub Copilot CLI JSONL event-log and per-model usage-file decoders."""

from __future__ import annotations

from functools import partial

from artagon_eval_core.domain.errors import EvalResult
from artagon_eval_core.domain.trace_models import ToolCallStatus
from artagon_eval_core.ports.effects import SecretScrubberPort
from artagon_eval_core.shell.transcript.builder import TranscriptAccumulator, text_of
from artagon_eval_core.shell.transcript.common import (
    EMPTY_OBJECT,
    DecodedTranscript,
    DecodedUsage,
    JsonObject,
    get_int,
    get_obj,
    get_str,
    is_object,
    iter_json_objects,
    load_json,
    opt,
    sum_usage,
)


def copilot_usage(usage: JsonObject) -> DecodedUsage:
    return DecodedUsage(
        input_tokens=opt(get_int(usage, "inputTokens", "input_tokens")),
        output_tokens=opt(get_int(usage, "outputTokens", "output_tokens")),
        cache_read_tokens=opt(get_int(usage, "cacheReadTokens", "cache_read_tokens")),
        reasoning_tokens=opt(get_int(usage, "reasoningTokens", "reasoning_tokens")),
    )


def decode_copilot_usage_file(text: str) -> DecodedUsage:
    """Sum the `{"models": {<model>: {inputTokens, ...}}}` usage summary (malformed -> empty)."""
    doc = load_json(text).default_value(None)
    models = get_obj(doc, "models") if is_object(doc) else EMPTY_OBJECT
    return sum_usage(copilot_usage(entry) for entry in models.values() if is_object(entry))


def _tool_complete(acc: TranscriptAccumulator, data: JsonObject) -> None:
    success = data.get("success")
    status: ToolCallStatus = "error" if success is False or data.get("error") is not None else "ok"
    result = data.get("result")
    text = text_of(get_obj(data, "result").get("content")) if is_object(result) else text_of(result)
    acc.set_result(get_str(data, "toolCallId"), status, text)


def _event(acc: TranscriptAccumulator, kind: str, data: JsonObject) -> None:
    if kind in ("session.start", "session.model_change"):
        acc.observe_model(get_str(data, "model", "newModel", "selectedModel"))
    elif kind == "tool.execution_start":
        acc.upsert_call(
            get_str(data, "toolCallId"),
            get_str(data, "toolName"),
            data.get("arguments"),
        )
    elif kind == "tool.execution_complete":
        _tool_complete(acc, data)
    elif kind == "assistant.message":
        acc.observe_text(text_of(data.get("content")))
    elif kind == "assistant.usage":
        acc.add_usage(copilot_usage(data))


def decode_copilot(
    text: str,
    scrubber: SecretScrubberPort,
    *,
    usage_file_text: str | None = None,
) -> EvalResult[DecodedTranscript]:
    """Decode Copilot `--output-format json` events; a usage file overrides event usage."""
    events, skipped = iter_json_objects(text)
    acc = TranscriptAccumulator("copilot", "copilot_events", skipped_lines=skipped)
    for event in events:
        kind, data = get_str(event, "type") or "", get_obj(event, "data")
        acc.absorb(partial(_event, acc, kind, data), None)
    if usage_file_text is not None:
        file_usage = decode_copilot_usage_file(usage_file_text)
        if file_usage != DecodedUsage():
            acc.replace_usage(file_usage)
    return acc.build(scrubber)
