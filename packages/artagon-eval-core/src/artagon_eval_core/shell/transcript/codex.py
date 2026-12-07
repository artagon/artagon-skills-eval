"""Codex `exec --json` stream and session-rollout JSONL transcript decoders."""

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
    build_model,
    get_int,
    get_obj,
    get_str,
    iter_json_objects,
    load_json,
    opt,
)

_ITEM_EVENTS = frozenset({"item.started", "item.updated", "item.completed"})
_CALL_PAYLOADS = frozenset({"function_call", "custom_tool_call", "local_shell_call"})
_OUTPUT_PAYLOADS = frozenset({"function_call_output", "custom_tool_call_output"})


def codex_usage(usage: JsonObject) -> DecodedUsage:
    return DecodedUsage(
        input_tokens=opt(get_int(usage, "input_tokens")),
        output_tokens=opt(get_int(usage, "output_tokens")),
        cache_read_tokens=opt(get_int(usage, "cached_input_tokens", "cache_read_tokens")),
        reasoning_tokens=opt(get_int(usage, "reasoning_output_tokens", "reasoning_tokens")),
    )


def _item_status(item: JsonObject) -> ToolCallStatus:
    status = get_str(item, "status")
    if status == "failed" or item.get("error") is not None:
        return "error"
    if status != "completed":
        return "unknown"
    exit_code = item.get("exit_code")
    return "ok" if exit_code in (0, None) else "error"


def _item_tool_name(item: JsonObject) -> str | None:
    match get_str(item, "type"):
        case "command_execution":
            return "shell"
        case "file_change":
            return "apply_patch"
        case "web_search":
            return "web_search"
        case "mcp_tool_call":
            return f"mcp__{get_str(item, 'server') or 'unknown'}__{get_str(item, 'tool') or 'tool'}"
        case _:
            return None


def _item_arguments(item: JsonObject) -> object:
    for key in ("arguments", "command", "changes", "query"):
        if key in item:
            return item.get(key)
    return None


def _exec_item(acc: TranscriptAccumulator, item: JsonObject) -> None:
    if get_str(item, "type") == "agent_message":
        acc.observe_text(get_str(item, "text"))
        return
    name = _item_tool_name(item)
    if name is None:
        return
    item_id = get_str(item, "id")
    acc.upsert_call(item_id, name, _item_arguments(item), _item_status(item))
    output = get_str(item, "aggregated_output")
    if output is not None:
        acc.set_result(item_id, _item_status(item), output)


def decode_codex_exec(text: str, scrubber: SecretScrubberPort) -> EvalResult[DecodedTranscript]:
    """Decode `codex exec --json` events (items, turn usage, agent messages)."""
    events, skipped = iter_json_objects(text)
    acc = TranscriptAccumulator("codex", "codex_exec", skipped_lines=skipped)
    for event in events:
        acc.absorb(partial(_exec_event, acc, event), None)
    return acc.build(scrubber)


def _exec_event(acc: TranscriptAccumulator, event: JsonObject) -> None:
    kind = get_str(event, "type") or ""
    if kind in _ITEM_EVENTS:
        _exec_item(acc, get_obj(event, "item"))
    elif kind == "turn.completed":
        acc.add_usage(codex_usage(get_obj(event, "usage")))
    acc.observe_model(get_str(event, "model"))


def _parsed_arguments(payload: JsonObject) -> object:
    raw = payload.get("arguments", payload.get("input"))
    if isinstance(raw, str) and raw.lstrip().startswith(("{", "[")):
        return load_json(raw).default_value(raw)
    return raw


def _rollout_payload(acc: TranscriptAccumulator, payload: JsonObject) -> None:
    kind = get_str(payload, "type") or ""
    call_id = get_str(payload, "call_id", "id")
    if kind in _CALL_PAYLOADS:
        acc.upsert_call(call_id, get_str(payload, "name") or "shell", _parsed_arguments(payload))
    elif kind in _OUTPUT_PAYLOADS:
        acc.set_result(call_id, "ok", text_of(payload.get("output")))
    elif kind == "message" and get_str(payload, "role") == "assistant":
        acc.observe_text(text_of(payload.get("content")))


def decode_codex_rollout(text: str, scrubber: SecretScrubberPort) -> EvalResult[DecodedTranscript]:
    """Decode `$CODEX_HOME/sessions/**/rollout-*.jsonl` (canonical `call_*` identifiers)."""
    events, skipped = iter_json_objects(text)
    acc = TranscriptAccumulator("codex", "codex_rollout", skipped_lines=skipped)
    last_total: JsonObject | None = None
    for event in events:
        last_total = acc.absorb(partial(_rollout_event, acc, event), None) or last_total
    if last_total is not None:
        acc.add_usage(codex_usage(last_total))  # cumulative totals: keep only the last
    return acc.build(scrubber)


def _rollout_event(acc: TranscriptAccumulator, event: JsonObject) -> JsonObject | None:
    """Apply one rollout event; return its cumulative token totals when it reports them."""
    payload = get_obj(event, "payload")
    kind = get_str(event, "type")
    if kind == "response_item":
        _rollout_payload(acc, payload)
    elif kind == "turn_context":
        acc.observe_model(get_str(payload, "model"))
    elif kind == "event_msg" and get_str(payload, "type") == "token_count":
        return get_obj(get_obj(payload, "info"), "total_token_usage") or None
    return None


def merge_codex_transcripts(
    stream: DecodedTranscript, rollout: DecodedTranscript
) -> EvalResult[DecodedTranscript]:
    """Prefer canonical rollout call ids; keep stream usage and final text when present.

    The exec stream re-reports each delegated command under an `item_*` id, so a trial with
    both sources keeps only the rollout calls to avoid double counting one tool invocation.
    """
    return build_model(
        DecodedTranscript,
        {
            "harness": "codex",
            "source_format": "codex_exec",
            "tool_calls": rollout.tool_calls or stream.tool_calls,
            "usage": stream.usage if stream.usage != DecodedUsage() else rollout.usage,
            "observed_model": stream.observed_model.or_else(rollout.observed_model),
            "final_output_text": stream.final_output_text.or_else(rollout.final_output_text),
            "event_count": stream.event_count + rollout.event_count,
            "skipped_lines": stream.skipped_lines + rollout.skipped_lines,
        },
    )
