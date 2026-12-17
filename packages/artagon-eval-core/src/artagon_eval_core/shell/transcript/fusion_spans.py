"""Derive root, OTel, hook-lifecycle, subagent, and tool spans for a fused trial trace."""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from dataclasses import dataclass

from expression import NOTHING, Option, Some
from rpds import HashTrieMap

from artagon_eval_core.domain.errors import EvalResult
from artagon_eval_core.domain.primitives import RedactedJsonValue
from artagon_eval_core.domain.trace_models import (
    HookEventRecord,
    SpanKind,
    SpanRecord,
    SpanSourceLayer,
    SpanStatus,
    ToolCallRecord,
)
from artagon_eval_core.ports.effects import SecretScrubberPort
from artagon_eval_core.shell.transcript.common import (
    DecodedReasoning,
    build_model,
    sequence_results,
)
from artagon_eval_core.shell.transcript.fusion_hooks import TrialIdentity, lifecycle_key
from artagon_eval_core.shell.transcript.otel_reducer import ReducedSpan

_TOOL_EVENTS = frozenset({"pretooluse", "posttooluse"})
_MAX_REASONING_SPANS = 256


@dataclass(frozen=True, slots=True)
class _SpanSpec:
    span_id: str
    kind: SpanKind
    layer: SpanSourceLayer
    start: int
    end: int
    status: SpanStatus
    parent: Option[str]
    tool_name: Option[str] = NOTHING
    tool_use_id: Option[str] = NOTHING


def root_span_id(identity: TrialIdentity) -> str:
    return f"root-{identity.trial_id}"


def _base(identity: TrialIdentity) -> dict[str, object]:
    return {
        "trial_id": identity.trial_id,
        "campaign_id": identity.campaign_id,
        "arm_id": identity.arm_id,
        "task_id": identity.task_id,
        "harness": identity.harness,
    }


def _from_spec(
    identity: TrialIdentity,
    spec: _SpanSpec,
    scrubber: SecretScrubberPort,
    name: str,
    extra: Mapping[str, object] | None = None,
) -> EvalResult[SpanRecord]:
    return build_model(
        SpanRecord,
        {
            **(extra or {}),
            **_base(identity),
            "trace_id": f"tr-{identity.trial_id}",
            "span_id": spec.span_id,
            "parent_span_id": spec.parent,
            "span_kind": spec.kind,
            "name": scrubber.scrub(name),
            "source_layer": spec.layer,
            "start_wall_ns": spec.start,
            "end_wall_ns": max(spec.start, spec.end),
            "duration_ms": max(0, spec.end - spec.start) / 1_000_000,
            "status": spec.status,
            "tool_name": spec.tool_name,
            "tool_use_id": spec.tool_use_id,
        },
    )


def root_span(
    identity: TrialIdentity, scrubber: SecretScrubberPort, *, otel_present: bool
) -> EvalResult[SpanRecord]:
    attributes: HashTrieMap[str, RedactedJsonValue] = HashTrieMap(
        {
            "auth_mode": scrubber.scrub(identity.auth_mode),
            "execution_mode": scrubber.scrub(identity.execution_mode),
        }
    )
    spec = _SpanSpec(
        root_span_id(identity),
        "invoke_agent",
        "otel" if otel_present else "supervisor",
        identity.started_wall_ns,
        identity.ended_wall_ns,
        "ok" if identity.status == "completed" else "error",
        NOTHING,
    )
    name = f"trial:{identity.harness}:{identity.arm_id}"
    extra = {"model": identity.model, "attributes": attributes}
    return _from_spec(identity, spec, scrubber, name, extra)


def degraded_span(
    identity: TrialIdentity, scrubber: SecretScrubberPort, faults: tuple[str, ...]
) -> EvalResult[SpanRecord]:
    """Supervisor span that flags dropped telemetry; `faults` are static names, never content."""
    spec = _SpanSpec(
        f"degraded-{identity.trial_id}",
        "supervisor",
        "supervisor",
        identity.ended_wall_ns,
        identity.ended_wall_ns,
        "error",
        Some(root_span_id(identity)),
    )
    return _from_spec(identity, spec, scrubber, "telemetry_degraded " + " ".join(faults))


def otel_span(
    identity: TrialIdentity, span: ReducedSpan, known: frozenset[str]
) -> EvalResult[SpanRecord]:
    parent = span.parent_span_id.filter(lambda pid: pid in known)
    usage = span.usage
    return build_model(
        SpanRecord,
        {
            **_base(identity),
            "trace_id": span.trace_id,
            "span_id": span.span_id,
            "parent_span_id": parent.or_else(Some(root_span_id(identity))),
            "span_kind": span.span_kind,
            "name": span.name,
            "source_layer": "otel",
            "start_wall_ns": span.start_wall_ns,
            "end_wall_ns": span.end_wall_ns,
            "duration_ms": (span.end_wall_ns - span.start_wall_ns) / 1_000_000,
            "status": span.status,
            "model": span.model,
            "tool_name": span.tool_name,
            "tool_use_id": span.tool_use_id,
            "attributes": span.attributes,
            "input_tokens": usage.input_tokens,
            "output_tokens": usage.output_tokens,
            "cache_read_tokens": usage.cache_read_tokens,
            "reasoning_tokens": usage.reasoning_tokens,
            "cost_usd": usage.cost_usd,
            "ttft_ms": span.ttft_ms,
        },
    )


def _hook_specs(
    identity: TrialIdentity, events: tuple[HookEventRecord, ...]
) -> Iterator[tuple[_SpanSpec, str]]:
    root = Some(root_span_id(identity))
    open_subagents: dict[str, HookEventRecord] = {}
    for event in events:
        key = lifecycle_key(event.event_name)
        if key in _TOOL_EVENTS:
            continue
        agent = event.agent_id.default_value("") or f"idx-{event.event_index}"
        if key == "subagentstart":
            open_subagents[agent] = event
            continue
        opened = open_subagents.pop(agent, event) if key == "subagentstop" else event
        kind: SpanKind = "subagent" if key == "subagentstop" else "hook_lifecycle"
        span_id = (
            f"subagent-{event.event_index}" if kind == "subagent" else f"hook-{event.event_index}"
        )
        spec = _SpanSpec(span_id, kind, "hook", opened.recv_wall_ns, event.recv_wall_ns, "ok", root)
        yield spec, f"hook:{event.event_name}"
    for agent, started in open_subagents.items():
        spec = _SpanSpec(
            f"subagent-{started.event_index}",
            "subagent",
            "hook",
            started.recv_wall_ns,
            started.recv_wall_ns,
            "unset",
            root,
        )
        yield spec, f"subagent:{agent}"


def _tool_specs(
    identity: TrialIdentity, calls: tuple[ToolCallRecord, ...]
) -> Iterator[tuple[_SpanSpec, str]]:
    for call in calls:
        match call.start_wall_ns, call.end_wall_ns:
            case Some(start), Some(end):
                status: SpanStatus = "unset" if call.status == "unknown" else call.status
                spec = _SpanSpec(
                    f"tool-{call.call_index}",
                    "execute_tool",
                    call.source_layer,
                    start,
                    end,
                    status,
                    Some(root_span_id(identity)),
                    Some(call.tool_name),
                    call.tool_use_id,
                )
                yield spec, f"tool:{call.tool_name}"
            case _:
                continue


def derived_spans(
    identity: TrialIdentity,
    events: tuple[HookEventRecord, ...],
    calls: tuple[ToolCallRecord, ...],
    scrubber: SecretScrubberPort,
) -> EvalResult[tuple[SpanRecord, ...]]:
    """Hook lifecycle, subagent, and fused tool spans parented to the trial root span."""
    specs = (*_hook_specs(identity, events), *_tool_specs(identity, calls))
    return sequence_results(_from_spec(identity, spec, scrubber, name) for spec, name in specs)


def _reasoning_attrs(
    item: DecodedReasoning, scrubber: SecretScrubberPort
) -> HashTrieMap[str, RedactedJsonValue]:
    entries: dict[str, RedactedJsonValue] = {
        "reasoning.kind": scrubber.scrub(item.kind),
        "reasoning.source_format": scrubber.scrub(item.source_format),
        "reasoning.encrypted_present": item.encrypted_present,
    }
    if item.item_id.is_some():
        entries["reasoning.item_id"] = item.item_id.value
    if item.text.is_some():
        entries["reasoning.text"] = item.text.value
    return HashTrieMap(entries)


def reasoning_spans(
    identity: TrialIdentity,
    items: tuple[DecodedReasoning, ...],
    scrubber: SecretScrubberPort,
) -> EvalResult[tuple[SpanRecord, ...]]:
    """Emit bounded redacted transcript `chat` spans for decoded reasoning/thinking items."""
    root = Some(root_span_id(identity))
    return sequence_results(
        _from_spec(
            identity,
            _SpanSpec(
                f"reasoning-{index}",
                "chat",
                "transcript",
                identity.started_wall_ns,
                identity.started_wall_ns,
                "ok",
                root,
            ),
            scrubber,
            f"reasoning:{item.kind}",
            {"attributes": _reasoning_attrs(item, scrubber)},
        )
        for index, item in enumerate(items[:_MAX_REASONING_SPANS])
    )
