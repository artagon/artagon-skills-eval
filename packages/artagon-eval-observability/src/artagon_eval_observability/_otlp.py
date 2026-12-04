"""Project scrubbed trial summaries into the shared OTLP span wire format."""

from __future__ import annotations

from artagon_eval_core.store.otlp_proto import encode
from artagon_eval_observability._export import PreparedTrace, PreparedTraces


def _attribute(key: str, value: str | int | bool | float) -> dict[str, object]:
    if isinstance(value, bool):
        wire: dict[str, object] = {"boolValue": value}
    elif isinstance(value, int):
        wire = {"intValue": str(value)}
    elif isinstance(value, float):
        wire = {"doubleValue": value}
    else:
        wire = {"stringValue": value}
    return {"key": key, "value": wire}


def _span(row: PreparedTrace, *, openinference: bool) -> dict[str, object]:
    digest = row["span_key"]
    attributes = [
        _attribute("artagon.campaign_id", row["campaign_id"]),
        _attribute("artagon.arm_id", row["arm_id"]),
        _attribute("artagon.trial_id", row["trial_id"]),
        _attribute("artagon.task_id", row["task_id"]),
        _attribute("artagon.harness", row["harness"]),
        _attribute("artagon.status", row["status"]),
        _attribute("artagon.duration_ms", row["duration_ms"]),
        _attribute("artagon.redaction_applied", row["redaction_applied"]),
    ]
    if openinference:
        attributes.extend(
            (
                _attribute("openinference.span.kind", "CHAIN"),
                _attribute("input.value", ""),
                _attribute("output.value", row["final_output_text"]),
            )
        )
    else:
        attributes.append(_attribute("artagon.final_output_text", row["final_output_text"]))
    return {
        "traceId": digest[:32],
        "spanId": digest[32:48],
        "name": "trial",
        "kind": 1,
        "startTimeUnixNano": str(row["start_time_unix_nano"]),
        "endTimeUnixNano": str(row["end_time_unix_nano"]),
        "attributes": attributes,
    }


def encode_summaries(prepared: PreparedTraces, content_type: str, *, openinference: bool) -> bytes:
    return encode(
        [[_span(row, openinference=openinference) for row in prepared.traces]], content_type
    )
