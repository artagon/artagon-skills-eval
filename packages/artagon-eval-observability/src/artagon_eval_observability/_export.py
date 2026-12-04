"""Shared custody, endpoint validation, and export receipt for trace sinks."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from ipaddress import ip_address
from typing import TypedDict
from urllib.parse import SplitResult, urlsplit, urlunsplit

from expression import Error, Ok

from artagon_eval_core.domain.errors import EvalResult, IsolationTamperError, SchemaUsageError
from artagon_eval_core.domain.primitives import Sha256Hex, static_redacted_literal
from artagon_eval_core.plugins.contracts import (
    AdapterRuntimeDeps,
    ExportEndpointPolicy,
    TelemetryExportReceipt,
    TelemetryExportRequest,
)
from artagon_eval_core.ports.effects import TrialTraceSummary
from artagon_eval_core.runtime.jcs import jcs_bytes
from artagon_eval_core.store.holdout_hash import ExportRefused, ExportText, refused


class PreparedTrace(TypedDict):
    span_key: Sha256Hex
    campaign_id: str
    arm_id: str
    trial_id: str
    task_id: str
    harness: str
    status: str
    final_output_text: str
    redaction_applied: bool
    duration_ms: float
    start_time_unix_nano: int
    end_time_unix_nano: int


@dataclass(frozen=True, slots=True)
class PreparedTraces:
    traces: tuple[PreparedTrace, ...]
    holdout_payloads_hashed: bool


def invalid_sink() -> SchemaUsageError:
    return SchemaUsageError(
        reason_code="observability_sink_mismatch",
        message=static_redacted_literal("Request targets a different observability sink"),
    )


def missing_destination() -> SchemaUsageError:
    return SchemaUsageError(
        reason_code="missing_observability_destination",
        message=static_redacted_literal("An observability export destination is required"),
    )


def _unsafe_endpoint() -> IsolationTamperError:
    return IsolationTamperError(
        reason_code="unsafe_observability_endpoint",
        message=static_redacted_literal("Observability endpoint refused by export policy"),
    )


def validated_endpoint(policy: ExportEndpointPolicy) -> EvalResult[str]:
    if any(ch in "#\\" or not 33 <= ord(ch) <= 126 for ch in policy.endpoint_url):
        return Error(_unsafe_endpoint())
    try:
        url = urlsplit(policy.endpoint_url)
        host = url.hostname
        if host is None or not _is_http(url, host):
            return Error(_unsafe_endpoint())
        port = url.port
    except ValueError:
        return Error(_unsafe_endpoint())
    return _endpoint_with_host(url, host, port, policy.allow_remote_export)


def _is_http(url: SplitResult, host: str) -> bool:
    return url.scheme in ("http", "https") and url.username is None and "%" not in host


def _authority(host: str, port: int | None) -> str:
    bare = f"[{host}]" if ":" in host else host
    return bare if port is None else f"{bare}:{port}"


def _is_loopback(host: str) -> bool:
    try:
        return ip_address(host).is_loopback
    except ValueError:
        return False


def _endpoint_with_host(
    url: SplitResult,
    host: str,
    port: int | None,
    allow_remote_export: bool,
) -> EvalResult[str]:
    # Reject authority that urlsplit can partially parse, such as [::1]suffix.
    if url.netloc.casefold() != _authority(host, port):
        return Error(_unsafe_endpoint())
    host = "127.0.0.1" if host == "localhost" else host
    if not allow_remote_export and not _is_loopback(host):
        return Error(_unsafe_endpoint())
    return Ok(urlunsplit((url.scheme, _authority(host, port), url.path, url.query, "")))


def _summary_fields(
    trace: TrialTraceSummary, text: ExportText, end_ns: int, span_key: Sha256Hex
) -> PreparedTrace:
    # Summaries provide elapsed time. Anchor the synthetic span at export time.
    duration_ns = int(min(trace.duration_ms * 1_000_000, end_ns - 1))
    return PreparedTrace(
        span_key=span_key,
        campaign_id=text.render(trace.campaign_id),
        arm_id=text.render(trace.arm_id),
        trial_id=text.render(trace.trial_id),
        task_id=text.render(trace.task_id),
        harness=text.scrubber.scrub(trace.harness),
        status=text.scrubber.scrub(trace.status),
        final_output_text=trace.final_output_text.map(text.render).default_value(""),
        redaction_applied=trace.redaction_applied,
        duration_ms=trace.duration_ms,
        start_time_unix_nano=end_ns - duration_ns,
        end_time_unix_nano=end_ns,
    )


def _span_key(trace: TrialTraceSummary, text: ExportText) -> EvalResult[Sha256Hex]:
    custody, key = text.custody, text.key_id
    if custody is None or key is None:
        return Error(refused())
    # Keep identifiers stable even when the visible identifiers redact to the same string.
    return jcs_bytes(
        ("artagon-observability-span/v1", trace.campaign_id, trace.arm_id, trace.trial_id)
    ).bind(lambda evidence: custody.sign_canonical_payload(key, evidence))


def prepare_traces(
    request: TelemetryExportRequest, deps: AdapterRuntimeDeps
) -> EvalResult[PreparedTraces]:
    if not request.traces:
        return Ok(PreparedTraces((), False))
    key_id = request.hmac_key_id.default_value(None)
    # TrialTraceSummary carries no split proof. Apply the unknown-split policy.
    if not request.hash_holdout_payloads or key_id is None:
        return Error(
            IsolationTamperError(
                reason_code="observability_holdout_hmac_required",
                message=static_redacted_literal("Unknown trace split requires custody HMAC"),
            )
        )
    if any(trace.campaign_id != request.campaign_id for trace in request.traces):
        return Error(
            IsolationTamperError(
                reason_code="observability_campaign_mismatch",
                message=static_redacted_literal("Trace belongs to a different campaign"),
            )
        )
    text = ExportText(deps.scrubber, True, deps.custody, key_id)
    return _render_summaries(request.traces, text, max(deps.clock.wall_ns(), 1))


def _render_summaries(
    traces: tuple[TrialTraceSummary, ...], text: ExportText, end_ns: int
) -> EvalResult[PreparedTraces]:
    rows: list[PreparedTrace] = []
    try:
        for trace in traces:
            signature = _span_key(trace, text)
            if isinstance(signature, Error):
                return Error(signature.error)
            rows.append(_summary_fields(trace, text, end_ns, signature.ok))
    except ExportRefused as exc:
        return Error(exc.error)
    except UnicodeError:
        return Error(
            SchemaUsageError(
                reason_code="invalid_observability_trace_text",
                message=static_redacted_literal("Trace text is not valid Unicode"),
            )
        )
    return Ok(PreparedTraces(tuple(rows), True))


def complete_export(
    request: TelemetryExportRequest,
    deps: AdapterRuntimeDeps,
    prepared: PreparedTraces,
    body: bytes,
    dispatch: Callable[[str, bytes, bool], EvalResult[None]],
) -> EvalResult[TelemetryExportReceipt]:
    policy = request.endpoint.default_value(None)
    if policy is None and request.out_path.is_none():
        return Error(missing_destination())
    if policy is None:
        exported = _write_artifact(request, deps, body)
    else:
        exported = validated_endpoint(policy).bind(
            lambda endpoint: _write_artifact(request, deps, body).bind(
                lambda _: dispatch(endpoint, body, policy.allow_remote_export).map(
                    lambda _: endpoint
                )
            )
        )
    return exported.map(
        lambda destination: TelemetryExportReceipt(
            sink_name=request.sink_name,
            exported_trial_count=len(prepared.traces),
            holdout_payloads_hashed=prepared.holdout_payloads_hashed,
            destination=deps.scrubber.scrub(destination),
        )
    )


def _write_artifact(
    request: TelemetryExportRequest, deps: AdapterRuntimeDeps, body: bytes
) -> EvalResult[str]:
    if request.out_path.is_none():
        return Ok("")
    path = request.out_path.value.child_rel(f"{request.sink_name}.json")
    return deps.fs.atomic_write_0600(path, body).map(lambda _: str(path))
