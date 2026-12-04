"""Create OTLP span fields shared by both encodings."""

from __future__ import annotations

import hashlib
import re

from rpds import HashTrieMap

from artagon_eval_core.domain.trace_models import FourLayerTrialTrace, HookEventRecord, SpanRecord
from artagon_eval_core.store.holdout_hash import ExportText
from artagon_eval_core.store.rows import require_redacted

type WireMap = dict[str, object]


def _id(value: str, size: int) -> str:
    if len(value) == size and re.fullmatch("[0-9a-fA-F]+", value) and int(value, 16):
        return value.lower()
    return hashlib.sha256(value.encode()).hexdigest()[:size]


def _attr(key: str, value: str) -> WireMap:
    return {"key": key, "value": {"stringValue": value}}


def _hook(event: HookEventRecord, policy: ExportText) -> WireMap:
    require_redacted(event.redaction_applied)
    name = policy.render(event.event_name)
    attrs = [_attr("hook.event_name", name), _attr("hook.payload", policy.render(event.payload))]
    for key, value in (
        ("lifecycle_kind", event.lifecycle_kind),
        ("tool_name", event.tool_name),
        ("tool_use_id", event.tool_use_id),
        ("turn_id", event.turn_id),
        ("agent_id", event.agent_id),
        ("session_id", event.session_id),
        ("status", event.status),
    ):
        if value.is_some():
            attrs.append(_attr("hook." + key, policy.render(value.value)))
    return {"name": name, "timeUnixNano": str(event.recv_wall_ns), "attributes": attrs}


def _span_values(span: SpanRecord, policy: ExportText) -> list[WireMap]:
    clean = policy.scrubber.scrub_json(span.attributes)
    if not isinstance(clean, HashTrieMap):
        raise TypeError
    attrs = [_attr(policy.render(k), policy.render(v)) for k, v in sorted(clean.items())]
    attrs.append(_attr("span.kind", span.span_kind))
    return attrs


def _span(span: SpanRecord, trace_id: str, parent: str, policy: ExportText) -> WireMap:
    require_redacted(span.redaction_applied)
    result: WireMap = {
        "traceId": trace_id,
        "spanId": _id(policy.render(span.span_id), 16),
        "name": policy.render(span.name),
        "kind": 1,
        "startTimeUnixNano": str(span.start_wall_ns),
        "endTimeUnixNano": str(span.end_wall_ns),
        "attributes": _span_values(span, policy),
        "status": {"code": {"ok": 1, "error": 2, "unset": 0}[span.status]},
    }
    if parent:
        result["parentSpanId"] = parent
    return result


def _root_fields(trace: FourLayerTrialTrace, policy: ExportText) -> list[WireMap]:
    trial = trace.trial
    attrs = [
        _attr("trial.id", policy.render(trial.trial_id)),
        _attr("campaign.id", policy.render(trial.campaign_id)),
        _attr("arm.id", policy.render(trial.arm_id)),
        _attr("task.id", policy.render(trial.task_id)),
        _attr("harness", trial.harness),
        _attr("trial.status", trial.status),
    ]
    if trace.final_output_text.is_some():
        attrs.append(_attr("gen_ai.completion", policy.render(trace.final_output_text.value)))
    return attrs


def _root(trace: FourLayerTrialTrace) -> SpanRecord | None:
    return next(
        (s for s in trace.spans if s.parent_span_id.is_none() and s.span_kind == "invoke_agent"),
        None,
    )


def spans_for(trace: FourLayerTrialTrace, policy: ExportText) -> list[WireMap]:
    trial = trace.trial
    require_redacted(trace.redaction_applied)
    require_redacted(trial.redaction_applied)
    root = _root(trace)
    identity = policy.render(trial.campaign_id) + "/" + policy.render(trial.trial_id)
    trace_id = _id(policy.render(root.trace_id) if root else identity, 32)
    root_id = _id(policy.render(root.span_id) if root else identity + "/root", 16)
    if root is None:
        root_wire: WireMap = {
            "traceId": trace_id,
            "spanId": root_id,
            "name": "trial",
            "kind": 1,
            "startTimeUnixNano": str(trial.started_wall_ns),
            "endTimeUnixNano": str(trial.ended_wall_ns),
        }
        attrs = _root_fields(trace, policy)
    else:
        root_wire = _span(root, trace_id, "", policy)
        attrs = _span_values(root, policy) + _root_fields(trace, policy)
    root_wire.update(attributes=attrs, events=[_hook(e, policy) for e in trace.hook_events])
    children = [
        _span(
            s,
            trace_id,
            s.parent_span_id.map(lambda p: _id(policy.render(p), 16)).default_value(root_id),
            policy,
        )
        for s in trace.spans
        if s is not root
    ]
    return [root_wire, *children]
