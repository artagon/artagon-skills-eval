"""Trial identity plus hook-event normalization and Pre/Post tool-call pairing."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from functools import partial
from types import MappingProxyType
from typing import Self

from expression import NOTHING, Ok
from pydantic import model_validator
from rpds import HashTrieMap

from artagon_eval_core.domain.errors import EvalResult
from artagon_eval_core.domain.fp import NullableOption
from artagon_eval_core.domain.primitives import (
    ArmId,
    BlockId,
    CampaignId,
    EffortLevel,
    ExecutionMode,
    HarnessName,
    ModelId,
    NonNegInt,
    RedactedJsonValue,
    TaskId,
    TaskSplit,
    TrialId,
    UnitFloat,
)
from artagon_eval_core.domain.trace_models import (
    HookEventRecord,
    SpanStatus,
    TraceAuthMode,
    TraceWireStatus,
)
from artagon_eval_core.domain.types import FrozenModel
from artagon_eval_core.ports.effects import SecretScrubberPort
from artagon_eval_core.shell.transcript.common import (
    FaultLog,
    JsonObject,
    attempt,
    build_model,
    get_int,
    get_obj,
    get_str,
    is_object,
    opt,
    to_json_value,
)

_LIFECYCLE: Mapping[str, str] = MappingProxyType(
    {
        "pretooluse": "tool_start",
        "posttooluse": "tool_end",
        "sessionstart": "session_start",
        "sessionend": "session_end",
        "stop": "session_end",
        "userpromptsubmit": "prompt",
        "subagentstart": "subagent_start",
        "subagentstop": "subagent_end",
        "preinvocation": "invocation_start",
        "postinvocation": "invocation_end",
        "precompact": "compact",
        "notification": "notification",
    }
)
_TRANSPORTS = frozenset({"unix_socket", "hmac_append"})
_ARG_KEYS = ("tool_input", "toolArgs", "args", "arguments", "input")


class TrialIdentity(FrozenModel):
    """Supervisor-owned trial facts that seed the `trials` row and the root span."""

    trial_id: TrialId
    campaign_id: CampaignId
    arm_id: ArmId
    task_id: TaskId
    harness: HarnessName
    auth_mode: TraceAuthMode
    execution_mode: ExecutionMode
    status: TraceWireStatus
    started_wall_ns: NonNegInt
    ended_wall_ns: NonNegInt
    model: NullableOption[ModelId] = NOTHING
    block_id: NullableOption[BlockId] = NOTHING
    split: NullableOption[TaskSplit] = NOTHING
    effort: NullableOption[EffortLevel] = NOTHING
    exit_code: NullableOption[int] = NOTHING
    verified_success: NullableOption[bool] = NOTHING
    judge_score: NullableOption[UnitFloat] = NOTHING

    @model_validator(mode="after")
    def _validate_window(self) -> Self:
        if self.ended_wall_ns < self.started_wall_ns:
            msg = "TrialIdentity.ended_wall_ns must be >= started_wall_ns"
            raise ValueError(msg)
        return self


def lifecycle_key(event_name: str) -> str:
    return event_name.replace("_", "").replace("-", "").lower()


def _hook_status(name_key: str, payload: JsonObject) -> SpanStatus | None:
    if name_key != "posttooluse":
        return None
    failed = (
        payload.get("is_error") is True
        or payload.get("success") is False
        or payload.get("error") not in (None, "", False)
        or get_int(payload, "exit_code") not in (None, 0)
    )
    return "error" if failed else "ok"


def _event_fields(identity: TrialIdentity, event: JsonObject, index: int) -> dict[str, object]:
    payload = get_obj(event, "payload")
    name = get_str(event, "event_name", "hook_event_name") or "unknown"
    key = lifecycle_key(name)
    transport = get_str(event, "transport")
    return {
        "trial_id": identity.trial_id,
        "campaign_id": identity.campaign_id,
        "arm_id": identity.arm_id,
        "task_id": identity.task_id,
        "harness": identity.harness,
        "event_index": index,
        "event_name": name,
        "lifecycle_kind": opt(_LIFECYCLE.get(key)),
        "recv_wall_ns": get_int(event, "recv_wall_ns") or 0,
        "recv_mono_ns": get_int(event, "recv_mono_ns") or 0,
        "pid": opt(get_int(event, "pid")),
        "ppid": opt(get_int(event, "ppid")),
        "transport": transport if transport in _TRANSPORTS else "unknown",
        "truncated": event.get("truncated") is True,
        "tool_name": opt(get_str(event, "tool_name") or get_str(payload, "tool_name", "toolName")),
        "tool_use_id": opt(
            get_str(event, "tool_use_id")
            or get_str(payload, "tool_use_id", "toolCallId", "toolUseId")
        ),
        "turn_id": opt(get_str(event, "turn_id") or get_str(payload, "turn_id")),
        "agent_id": opt(get_str(event, "agent_id") or get_str(payload, "agent_id")),
        "session_id": opt(get_str(event, "session_id") or get_str(payload, "session_id")),
        "status": opt(_hook_status(key, payload)),
    }


def _sort_key(item: tuple[int, JsonObject]) -> tuple[int, int, int]:
    index, event = item
    return (get_int(event, "recv_mono_ns") or 0, get_int(event, "recv_wall_ns") or 0, index)


def _hook_record(
    identity: TrialIdentity, scrubber: SecretScrubberPort, event: JsonObject, position: int
) -> EvalResult[HookEventRecord]:
    return build_model(
        HookEventRecord,
        {
            **_event_fields(identity, event, position),
            "payload": scrubber.scrub_json(to_json_value(event.get("payload"))),
        },
    )


def normalize_hook_events(
    identity: TrialIdentity,
    raw_events: tuple[object, ...],
    scrubber: SecretScrubberPort,
    log: FaultLog | None = None,
) -> EvalResult[tuple[HookEventRecord, ...]]:
    """Order, attribute, and pre-redact hook deliveries; foreign-trial events are dropped.

    Degrades per record: an event that raises or fails validation is dropped and tallied in
    `log`, and the surviving events keep a contiguous `event_index`.
    """
    owned = [
        (index, event)
        for index, event in enumerate(raw_events)
        if is_object(event) and get_str(event, "trial_id") in (None, identity.trial_id)
    ]
    kept: list[HookEventRecord] = []
    for _, event in sorted(owned, key=_sort_key):
        build = partial(_hook_record, identity, scrubber, event, len(kept))
        kept.extend(attempt(build, "hook", log).to_list())
    return Ok(tuple(kept))


@dataclass(frozen=True, slots=True)
class HookToolCall:
    """A tool invocation bracketed by PreToolUse/PostToolUse hook deliveries."""

    tool_use_id: str | None
    tool_name: str
    start_wall_ns: int | None
    end_wall_ns: int | None
    status: SpanStatus | None
    arguments: RedactedJsonValue


def _arguments(payload: RedactedJsonValue) -> RedactedJsonValue:
    if not isinstance(payload, HashTrieMap):
        return None
    for key in _ARG_KEYS:
        if key in payload:
            return payload[key]
    return None


def pair_hook_tool_calls(events: tuple[HookEventRecord, ...]) -> tuple[HookToolCall, ...]:
    """Pair Pre/Post events by tool_use_id, falling back to FIFO order per tool name."""
    calls: list[HookToolCall] = []
    open_calls: dict[str, int] = {}
    for event in events:
        key = lifecycle_key(event.event_name)
        name = event.tool_name.default_value("")
        if key not in ("pretooluse", "posttooluse") or not name:
            continue
        match_key = event.tool_use_id.default_value(f"name:{name}")
        if key == "pretooluse":
            open_calls[match_key] = len(calls)
            calls.append(
                HookToolCall(
                    event.tool_use_id.default_value(None) or None,
                    name,
                    event.recv_wall_ns,
                    None,
                    None,
                    _arguments(event.payload),
                )
            )
            continue
        calls = _close(calls, open_calls.pop(match_key, None), event, name)
    return tuple(calls)


def _close(
    calls: list[HookToolCall], index: int | None, post: HookEventRecord, name: str
) -> list[HookToolCall]:
    status = post.status.default_value(None)
    if index is None:
        tool_use_id = post.tool_use_id.default_value("") or None
        calls.append(HookToolCall(tool_use_id, name, None, post.recv_wall_ns, status, None))
        return calls
    opened = calls[index]
    calls[index] = HookToolCall(
        opened.tool_use_id, name, opened.start_wall_ns, post.recv_wall_ns, status, opened.arguments
    )
    return calls
