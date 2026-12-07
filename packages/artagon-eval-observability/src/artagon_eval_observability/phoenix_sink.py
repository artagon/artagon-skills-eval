"""Export scrubbed trial summaries as OpenInference OTLP JSON."""

from __future__ import annotations

import importlib
from collections.abc import Callable
from typing import Literal
from urllib.parse import urlsplit, urlunsplit

from expression import Error, Ok
from google.protobuf.json_format import ParseError

from artagon_eval_core.domain.errors import EvalResult, SchemaUsageError
from artagon_eval_core.domain.primitives import static_redacted_literal
from artagon_eval_core.plugins.contracts import (
    AdapterRuntimeDeps,
    TelemetryExportReceipt,
    TelemetryExportRequest,
)
from artagon_eval_core.store.otlp_transport import send_otlp
from artagon_eval_observability._export import (
    PreparedTraces,
    complete_export,
    invalid_sink,
    prepare_traces,
)
from artagon_eval_observability._otlp import encode_summaries
from artagon_eval_observability._phoenix_dataset import (
    export_curated_dataset as export_curated_dataset,
    require_sdk_namespace,
    sdk_unavailable,
)

type Dispatch = Callable[[str, bytes, bool], EvalResult[None]]


def _validate_endpoint(endpoint: str) -> EvalResult[None]:
    try:
        url = urlsplit(endpoint)
    except ValueError:
        url = None
    if url is None or url.path not in ("", "/", "/v1/traces") or url.query:
        return Error(
            SchemaUsageError(
                reason_code="phoenix_endpoint_invalid",
                message=static_redacted_literal("Phoenix endpoint path or query is not allowed"),
            )
        )
    return Ok(None)


def _send(prepared: PreparedTraces, endpoint: str, allow_remote: bool) -> EvalResult[None]:
    try:
        body = encode_summaries(prepared, "application/x-protobuf", openinference=True)
    except (ImportError, ValueError, TypeError, OverflowError, ParseError):
        return Error(
            SchemaUsageError(
                reason_code="invalid_otlp_trace",
                message=static_redacted_literal("Cannot encode OTLP trace"),
            )
        )
    url = urlsplit(endpoint)
    path = "/v1/traces" if url.path in ("", "/") else url.path
    target = urlunsplit((url.scheme, url.netloc, path, url.query, ""))
    return send_otlp(
        target,
        body,
        "application/x-protobuf",
        allow_remote_export=allow_remote,
        bearer_token=None,
    )


def _sdk_send(prepared: PreparedTraces, endpoint: str, allow_remote: bool) -> EvalResult[None]:
    """Require the optional Phoenix SDK while retaining the hardened HTTP transport."""
    try:
        require_sdk_namespace()
        _ = importlib.import_module("phoenix.otel")
        _ = importlib.import_module("phoenix.client")
        _ = importlib.import_module("openinference.semconv.trace")
    except (ImportError, ValueError):
        return Error(sdk_unavailable())
    return _send(prepared, endpoint, allow_remote)


def export_traces(
    request: TelemetryExportRequest,
    deps: AdapterRuntimeDeps,
    *,
    transport: Dispatch | Literal["sdk"] | None = None,
) -> EvalResult[TelemetryExportReceipt]:
    """Export summaries, using the core no-proxy, no-redirect transport by default."""
    if request.sink_name != "phoenix":
        return Error(invalid_sink())
    policy = request.endpoint.default_value(None)
    if policy is not None:
        valid = _validate_endpoint(policy.endpoint_url)
        if isinstance(valid, Error):
            return Error(valid.error)
    needs_json = request.out_path.is_some() or callable(transport)

    def export(prepared: PreparedTraces) -> EvalResult[TelemetryExportReceipt]:
        body = (
            encode_summaries(prepared, "application/json", openinference=True)
            if needs_json
            else b""
        )
        return complete_export(request, deps, prepared, body, _dispatch(prepared, transport))

    return prepare_traces(request, deps).bind(export)


def _dispatch(prepared: PreparedTraces, transport: Dispatch | Literal["sdk"] | None) -> Dispatch:
    if callable(transport):
        return transport
    if transport == "sdk":
        return lambda endpoint, _body, remote: _sdk_send(prepared, endpoint, remote)
    return lambda endpoint, _body, remote: _send(prepared, endpoint, remote)
