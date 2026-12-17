"""Codex `exec --json` stream and session-rollout JSONL transcript decoders."""

from __future__ import annotations

from functools import partial

from artagon_eval_core.domain.errors import EvalResult
from artagon_eval_core.domain.trace_models import ToolCallStatus
from artagon_eval_core.ports.effects import SecretScrubberPort
from artagon_eval_core.shell.transcript.builder import TranscriptAccumulator, text_of
from artagon_eval_core.shell.transcript.codex_merge import (
    dedupe_rollout_reasoning,
    merge_codex_reasoning,
    merge_codex_usage,
    reconcile_codex_tool_calls,
)
from artagon_eval_core.shell.transcript.common import (
    DecodedTranscript,
    DecodedUsage,
    JsonObject,
    ReasoningKind,
    build_model,
    get_int,
    get_obj,
    get_str,
    is_object,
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


def _has_failure_flag(obj: JsonObject) -> bool:
    status = get_str(obj, "status")
    exit_code = obj.get("exit_code")
    nonzero = isinstance(exit_code, int) and not isinstance(exit_code, bool) and exit_code != 0
    return (
        status == "failed" or obj.get("is_error") is True or obj.get("error") is not None or nonzero
    )


def _rollout_output_status(payload: JsonObject) -> ToolCallStatus:
    if _has_failure_flag(payload) or _has_failure_flag(get_obj(payload, "metadata")):
        return "error"
    raw_out = payload.get("output")
    if isinstance(raw_out, str) and raw_out.lstrip().startswith("{"):
        parsed = load_json(raw_out).default_value(None)
        if is_object(parsed) and (
            _has_failure_flag(parsed) or _has_failure_flag(get_obj(parsed, "metadata"))
        ):
            return "error"
    return "ok"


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


def _absorb_reasoning(acc: TranscriptAccumulator, obj: JsonObject) -> None:
    """Record reasoning summary text and boolean `encrypted_content` presence (never its value)."""
    text = text_of(obj.get("summary")) or get_str(obj, "text")
    encrypted = bool(get_str(obj, "encrypted_content"))
    kind: ReasoningKind = "summary" if text is not None else "encrypted"
    acc.upsert_reasoning(get_str(obj, "id"), kind, text, encrypted_present=encrypted)


def _exec_item(acc: TranscriptAccumulator, item: JsonObject) -> None:
    item_type = get_str(item, "type")
    if item_type == "agent_message":
        text = get_str(item, "text") or text_of(item.get("content"))
        if get_str(item, "phase") == "commentary":
            acc.upsert_reasoning(get_str(item, "id"), "commentary", text)
        else:
            acc.observe_text(text)
        return
    if item_type == "reasoning":
        _absorb_reasoning(acc, item)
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
    """Decode `codex exec --json` events (items, turn usage, reasoning, agent messages)."""
    events, skipped = iter_json_objects(text)
    acc = TranscriptAccumulator("codex", "codex_exec", skipped_lines=skipped)
    for event in events:
        acc.absorb(partial(_exec_event, acc, event), None)
    return acc.build(scrubber)


def _exec_event(acc: TranscriptAccumulator, event: JsonObject) -> None:
    kind = get_str(event, "type") or ""
    if kind == "thread.started":
        acc.observe_session_id(get_str(event, "thread_id"))
    elif kind in _ITEM_EVENTS:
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
        acc.set_result(call_id, _rollout_output_status(payload), text_of(payload.get("output")))
    elif kind == "reasoning":
        _absorb_reasoning(acc, payload)
    elif kind == "message" and get_str(payload, "role") == "assistant":
        text = text_of(payload.get("content"))
        if get_str(payload, "phase") == "commentary":
            acc.upsert_reasoning(get_str(payload, "id"), "commentary", text)
        else:
            acc.observe_text(text)


def _dedupe_transcript_reasoning(tx: DecodedTranscript) -> DecodedTranscript:
    deduped = dedupe_rollout_reasoning(tx.reasoning_items)
    if len(deduped) == len(tx.reasoning_items):
        return tx
    return DecodedTranscript(
        harness=tx.harness,
        source_format=tx.source_format,
        session_id=tx.session_id,
        observed_model=tx.observed_model,
        tool_calls=tx.tool_calls,
        reasoning_items=deduped,
        usage=tx.usage,
        final_output_text=tx.final_output_text,
        event_count=tx.event_count,
        skipped_lines=tx.skipped_lines,
    )


def decode_codex_rollout(text: str, scrubber: SecretScrubberPort) -> EvalResult[DecodedTranscript]:
    """Decode `$CODEX_HOME/sessions/**/rollout-*.jsonl` (canonical `call_*` identifiers)."""
    events, skipped = iter_json_objects(text)
    acc = TranscriptAccumulator("codex", "codex_rollout", skipped_lines=skipped)
    last_total: JsonObject | None = None
    for event in events:
        last_total = acc.absorb(partial(_rollout_event, acc, event), None) or last_total
    if last_total is not None:
        acc.add_usage(codex_usage(last_total))  # cumulative totals: keep only the last
    return acc.build(scrubber).map(_dedupe_transcript_reasoning)


def _rollout_event(acc: TranscriptAccumulator, event: JsonObject) -> JsonObject | None:
    """Apply one rollout event; return its cumulative token totals when it reports them."""
    payload = get_obj(event, "payload")
    kind = get_str(event, "type")
    if kind == "session_meta":
        acc.observe_session_id(get_str(payload, "id", "session_id", "thread_id"))
    elif kind == "response_item":
        _rollout_payload(acc, payload)
    elif kind == "turn_context":
        acc.observe_model(get_str(payload, "model"))
    elif kind == "event_msg":
        sub = get_str(payload, "type")
        if sub == "token_count":
            return get_obj(get_obj(payload, "info"), "total_token_usage") or None
        if sub == "agent_reasoning":
            text = get_str(payload, "text", "message") or text_of(payload.get("content"))
            acc.upsert_reasoning(get_str(payload, "id"), "summary", text)
    return None


def merge_codex_transcripts(
    stream: DecodedTranscript, rollout: DecodedTranscript
) -> EvalResult[DecodedTranscript]:
    """Reconcile stream and rollout calls, field-merge usage, reasoning, model, and final text."""
    return build_model(
        DecodedTranscript,
        {
            "harness": "codex",
            "source_format": "codex_exec",
            "session_id": stream.session_id.or_else(rollout.session_id),
            "tool_calls": reconcile_codex_tool_calls(stream.tool_calls, rollout.tool_calls),
            "reasoning_items": merge_codex_reasoning(
                rollout.reasoning_items, stream.reasoning_items
            ),
            "usage": merge_codex_usage(stream.usage, rollout.usage),
            "observed_model": stream.observed_model.or_else(rollout.observed_model),
            "final_output_text": stream.final_output_text.or_else(rollout.final_output_text),
            "event_count": stream.event_count + rollout.event_count,
            "skipped_lines": stream.skipped_lines + rollout.skipped_lines,
        },
    )
