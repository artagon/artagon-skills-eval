"""Export redacted summaries to the MLflow OTLP HTTP endpoint."""

from __future__ import annotations

import importlib
from typing import Protocol
from urllib.parse import parse_qsl, urlsplit, urlunsplit

from expression import Error, Ok

from artagon_eval_core.domain.errors import (
    AdapterUnavailableError,
    EvalResult,
    IsolationTamperError,
    SchemaUsageError,
)
from artagon_eval_core.domain.primitives import static_redacted_literal
from artagon_eval_core.plugins.contracts import (
    AdapterRuntimeDeps,
    ExportEndpointPolicy,
    TelemetryExportReceipt,
    TelemetryExportRequest,
)
from artagon_eval_core.store.otlp_transport import send_otlp
from artagon_eval_observability._curation import export_curated_dataset as export_curated_dataset
from artagon_eval_observability._export import (
    complete_export,
    invalid_sink,
    prepare_traces,
    validated_endpoint,
)
from artagon_eval_observability._otlp import encode_summaries


class MLflowClient(Protocol):
    """Injected transport; receives the policy-validated endpoint and encoded OTLP body."""

    def send(self, endpoint: str, body: bytes, allow_remote: bool) -> EvalResult[None]: ...


def _experiment(query_string: str) -> str:
    query = parse_qsl(query_string, keep_blank_values=True, strict_parsing=True)
    if len(query) != 1 or query[0][0] != "mlflow_experiment_id":
        raise ValueError
    experiment = query[0][1]
    if not experiment.isascii() or not experiment.isdecimal() or len(experiment) > 32:
        raise ValueError
    return experiment


def _target(endpoint: str, allow_remote: bool) -> tuple[str, str]:
    validated = validated_endpoint(
        ExportEndpointPolicy(endpoint_url=endpoint, allow_remote_export=allow_remote)
    )
    match validated:
        case Ok(ok=target):
            url = urlsplit(target)
        case Error():
            raise ValueError
    if url.path not in ("", "/", "/v1/traces"):
        raise ValueError
    return urlunsplit((url.scheme, url.netloc, "/v1/traces", "", "")), _experiment(url.query)


def _send(endpoint: str, body: bytes, allow_remote: bool) -> EvalResult[None]:
    try:
        target, experiment = _target(endpoint, allow_remote)
        _ = importlib.import_module("mlflow")
    except ImportError:
        return Error(
            AdapterUnavailableError(
                reason_code="mlflow_sdk_unavailable",
                message=static_redacted_literal("MLflow SDK is unavailable"),
                adapter_name="mlflow",
                install_extra="mlflow",
            )
        )
    except (OSError, ValueError, TypeError):
        return Error(
            IsolationTamperError(
                reason_code="mlflow_export_failed",
                message=static_redacted_literal("MLflow request refused or failed"),
            )
        )
    return send_otlp(
        target,
        body,
        "application/json",
        allow_remote_export=allow_remote,
        bearer_token=None,
        extra_headers={"x-mlflow-experiment-id": experiment},
    )


def _validate_before_write(request: TelemetryExportRequest) -> EvalResult[None]:
    endpoint = request.endpoint.default_value(None)
    if endpoint is None:
        return Ok(None)
    try:
        _ = _target(endpoint.endpoint_url, endpoint.allow_remote_export)
    except (ValueError, TypeError):
        return Error(
            SchemaUsageError(
                reason_code="mlflow_endpoint_invalid",
                message=static_redacted_literal(
                    "MLflow endpoint or experiment selector is invalid"
                ),
            )
        )
    return Ok(None)


def export_traces(
    request: TelemetryExportRequest,
    deps: AdapterRuntimeDeps,
    *,
    client: MLflowClient | None = None,
) -> EvalResult[TelemetryExportReceipt]:
    """Write summaries or send them with an explicit MLflow experiment selector."""
    if request.sink_name != "mlflow":
        return Error(invalid_sink())
    dispatch = _send if client is None else client.send
    return (
        _validate_before_write(request)
        .bind(lambda _: prepare_traces(request, deps))
        .bind(
            lambda prepared: complete_export(
                request,
                deps,
                prepared,
                encode_summaries(prepared, "application/json", openinference=False),
                dispatch,
            )
        )
    )
