"""Encode the same ResourceSpans as hex-ID OTLP JSON or an OTLP protobuf request."""

from __future__ import annotations

import base64
import json
from collections.abc import Callable

from artagon_eval_core.store.drivers import symbol
from artagon_eval_core.store.otlp_spans import WireMap


def _resource(spans: list[WireMap]) -> WireMap:
    return {"scopeSpans": [{"scope": {"name": "artagon-eval-core"}, "spans": spans}]}


def _base64_ids(span: WireMap) -> WireMap:
    result = span.copy()
    for key in ("traceId", "spanId", "parentSpanId"):
        value = result.get(key)
        if isinstance(value, str):
            result[key] = base64.b64encode(bytes.fromhex(value)).decode("ascii")
    return result


def encode(
    resources: list[list[WireMap]],
    content_type: str,
    accessor: Callable[[object, str], object] = getattr,
) -> bytes:
    if content_type == "application/json":
        return json.dumps(
            {"resourceSpans": [_resource(spans) for spans in resources]},
            ensure_ascii=False,
            allow_nan=False,
            separators=(",", ":"),
        ).encode()
    if content_type != "application/x-protobuf":
        raise ValueError
    parse = symbol("google.protobuf.json_format", "ParseDict")
    resource = symbol("opentelemetry.proto.trace.v1.trace_pb2", "ResourceSpans")
    messages = [
        parse(_resource([_base64_ids(s) for s in spans]), resource()) for spans in resources
    ]
    request = symbol(
        "opentelemetry.proto.collector.trace.v1.trace_service_pb2", "ExportTraceServiceRequest"
    )(resource_spans=messages)
    serialize = accessor(request, "SerializeToString")
    if not callable(serialize):
        raise TypeError
    result: object = serialize(deterministic=True)
    if not isinstance(result, bytes):
        raise TypeError
    return result
