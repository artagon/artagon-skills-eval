"""Phoenix wire format and offline transport contract."""

from __future__ import annotations

import json
from importlib.machinery import ModuleSpec
from pathlib import Path

import pytest
from expression import Ok, Some
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest

from artagon_eval_core.domain.errors import (
    AdapterUnavailableError,
    EvalResult,
    map_error_to_exit_code,
)
from artagon_eval_core.domain.primitives import (
    ArmId,
    CampaignId,
    ConfinedScratchPath,
    TaskId,
    TrialId,
)
from artagon_eval_core.plugins.contracts import (
    AdapterRuntimeDeps,
    ExportEndpointPolicy,
    TelemetryExportRequest,
)
from artagon_eval_core.ports.effects import TrialTraceSummary
from artagon_eval_core.ports.fakes import (
    FakeClockPort,
    FakeFilesystemPort,
    FakeHmacCustodyPort,
    FakeKeyringPort,
    FakeSubprocessPort,
)
from artagon_eval_core.runtime.redact import SecretVault
from artagon_eval_observability import _phoenix_dataset
from artagon_eval_observability.phoenix_sink import export_traces


def _setup(
    tmp_path: Path, *, endpoint: bool = False
) -> tuple[TelemetryExportRequest, AdapterRuntimeDeps]:
    campaign = CampaignId("campaign")
    custody = FakeHmacCustodyPort()
    key = custody.mint_campaign_key(campaign)
    assert key.is_ok()
    fs = FakeFilesystemPort()
    deps = AdapterRuntimeDeps(
        subprocess=FakeSubprocessPort(),
        fs=fs,
        keyring=FakeKeyringPort(),
        custody=custody,
        clock=FakeClockPort(2_000_000_000),
        scrubber=SecretVault(),
    )
    trace = TrialTraceSummary(
        trial_id=TrialId("trial"),
        campaign_id=campaign,
        arm_id=ArmId("arm"),
        task_id=TaskId("task"),
        harness="claude",
        status="completed",
        duration_ms=12.0,
        final_output_text=Some(deps.scrubber.scrub("private output")),
    )
    scratch = ConfinedScratchPath.from_validated(
        tmp_path, tmp_path / "scratch" / "skill-eval" / "campaign", campaign
    )
    request = TelemetryExportRequest(
        sink_name="phoenix",
        campaign_id=campaign,
        traces=(trace,),
        hmac_key_id=Some(key.ok),
        out_path=Some(scratch),
        endpoint=Some(ExportEndpointPolicy(endpoint_url="http://127.0.0.1:6006/v1/traces"))
        if endpoint
        else None,
    )
    return request, deps


def test_offline_export_is_otlp_and_does_not_import_sdk_or_dispatch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    request, deps = _setup(tmp_path)

    def fail_import(name: str) -> None:
        raise AssertionError(name)

    monkeypatch.setattr(
        "artagon_eval_observability.phoenix_sink.importlib.import_module", fail_import
    )
    result = export_traces(request, deps, transport="sdk")
    assert result.is_ok()
    assert result.ok.exported_trial_count == 1
    assert result.ok.holdout_payloads_hashed
    fs = deps.fs
    assert isinstance(fs, FakeFilesystemPort)
    body = next(iter(fs.files.values()))
    assert b"private output" not in body
    payload = json.loads(body)
    span = payload["resourceSpans"][0]["scopeSpans"][0]["spans"][0]
    assert len(span["traceId"]) == 32
    assert int(span["traceId"], 16) > 0
    assert len(span["spanId"]) == 16
    assert int(span["spanId"], 16) > 0
    assert span["startTimeUnixNano"] == "1988000000"
    assert span["endTimeUnixNano"] == "2000000000"
    attrs = {item["key"]: item["value"] for item in span["attributes"]}
    assert attrs["openinference.span.kind"] == {"stringValue": "CHAIN"}
    assert attrs["input.value"] == {"stringValue": ""}
    assert attrs["output.value"]["stringValue"].startswith("hmac-sha256:")
    assert attrs["artagon.campaign_id"]["stringValue"].startswith("hmac-sha256:")
    assert attrs["artagon.arm_id"]["stringValue"].startswith("hmac-sha256:")
    assert attrs["artagon.trial_id"]["stringValue"].startswith("hmac-sha256:")
    assert attrs["artagon.harness"] == {"stringValue": "claude"}
    assert attrs["artagon.status"] == {"stringValue": "completed"}


def test_injected_transport_receives_otlp(tmp_path: Path) -> None:
    request, deps = _setup(tmp_path, endpoint=True)
    sent: list[tuple[str, bytes, bool]] = []

    def send(endpoint: str, body: bytes, allow_remote: bool) -> EvalResult[None]:
        sent.append((endpoint, body, allow_remote))
        return Ok(None)

    result = export_traces(request, deps, transport=send)
    assert result.is_ok()
    assert len(sent) == 1
    assert sent[0][0] == "http://127.0.0.1:6006/v1/traces"
    assert sent[0][2] is False
    assert json.loads(sent[0][1])["resourceSpans"]


def test_explicit_sdk_reports_missing_extra(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    request, deps = _setup(tmp_path, endpoint=True)

    def missing(name: str) -> None:
        raise ModuleNotFoundError(name)

    monkeypatch.setattr("artagon_eval_observability.phoenix_sink.importlib.import_module", missing)
    result = export_traces(request, deps, transport="sdk")
    assert result.is_error()
    assert isinstance(result.error, AdapterUnavailableError)
    assert result.error.install_extra == "phoenix"
    assert map_error_to_exit_code(result.error) == 69


def test_sdk_never_imports_through_a_regular_phoenix_package(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    request, deps = _setup(tmp_path, endpoint=True)
    spec = ModuleSpec("phoenix", loader=None, origin="/untrusted/phoenix/__init__.py")
    monkeypatch.setattr(_phoenix_dataset, "find_spec", lambda _: spec)

    def unexpected_import(name: str) -> None:
        raise AssertionError(name)

    monkeypatch.setattr(
        "artagon_eval_observability.phoenix_sink.importlib.import_module", unexpected_import
    )
    result = export_traces(request, deps, transport="sdk")
    assert result.is_error()
    assert isinstance(result.error, AdapterUnavailableError)


def test_default_transport_sends_protobuf(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    request, deps = _setup(tmp_path, endpoint=True)
    sent: list[tuple[str, bytes, str, bool, str | None]] = []

    def send(
        endpoint: str,
        body: bytes,
        content_type: str,
        *,
        allow_remote_export: bool,
        bearer_token: str | None,
    ) -> EvalResult[None]:
        sent.append((endpoint, body, content_type, allow_remote_export, bearer_token))
        return Ok(None)

    monkeypatch.setattr("artagon_eval_observability.phoenix_sink.send_otlp", send)
    result = export_traces(request, deps)
    assert result.is_ok()
    assert len(sent) == 1
    assert sent[0][2:] == ("application/x-protobuf", False, None)
    message = ExportTraceServiceRequest.FromString(sent[0][1])
    span = message.resource_spans[0].scope_spans[0].spans[0]
    assert len(span.trace_id) == 16
    assert len(span.span_id) == 8
    assert span.start_time_unix_nano == 1_988_000_000
    assert span.end_time_unix_nano == 2_000_000_000
