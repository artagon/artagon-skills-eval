"""Offline MLflow transport and redaction contract tests."""

from __future__ import annotations

import json
from types import ModuleType

import pytest
from expression import Error, Ok, Some

from artagon_eval_core.domain.errors import (
    AdapterUnavailableError,
    EvalResult,
    map_error_to_exit_code,
)
from artagon_eval_core.domain.primitives import (
    parse_arm_id,
    parse_campaign_id,
    parse_task_id,
    parse_trial_id,
)
from artagon_eval_core.plugins.contracts import (
    AdapterRuntimeDeps,
    ExportEndpointPolicy,
    TelemetryExportRequest,
)
from artagon_eval_core.ports.effects import TrialTraceSummary
from artagon_eval_core.ports.fakes import make_fake_runtime_deps
from artagon_eval_core.runtime.redact import SecretVault
from artagon_eval_observability import mlflow_sink


class FakeClient:
    def __init__(self) -> None:
        self.calls: list[tuple[str, bytes, bool]] = []

    def send(self, endpoint: str, body: bytes, allow_remote: bool) -> EvalResult[None]:
        self.calls.append((endpoint, body, allow_remote))
        return Ok(None)


def test_export_scrubs_and_hashes_before_dispatch() -> None:
    ports = make_fake_runtime_deps()
    vault = SecretVault()
    vault.register_exact_secrets(("secret-canary",))
    deps = AdapterRuntimeDeps(
        subprocess=ports.subprocess,
        fs=ports.fs,
        keyring=ports.keyring,
        custody=ports.custody,
        clock=ports.clock,
        scrubber=vault,
    )
    campaign = parse_campaign_id("campaign")
    key = ports.custody.mint_campaign_key(campaign)
    assert isinstance(key, Ok)
    trace = TrialTraceSummary(
        campaign_id=campaign,
        trial_id=parse_trial_id("trial-1"),
        arm_id=parse_arm_id("arm-1"),
        task_id=parse_task_id("task-1"),
        harness="copilot",
        status="completed",
        final_output_text=Some(vault.scrub("secret-canary")),
    )
    request = TelemetryExportRequest(
        sink_name="mlflow",
        campaign_id=campaign,
        traces=(trace,),
        endpoint=Some(
            ExportEndpointPolicy(
                endpoint_url="http://localhost:5000/v1/traces?mlflow_experiment_id=1"
            )
        ),
        hmac_key_id=Some(key.ok),
    )
    client = FakeClient()
    result = mlflow_sink.export_traces(request, deps, client=client)
    assert isinstance(result, Ok)
    assert result.ok.exported_trial_count == 1
    assert result.ok.holdout_payloads_hashed
    assert len(client.calls) == 1
    body = client.calls[0][1]
    assert b"secret-canary" not in body
    spans = json.loads(body)["resourceSpans"][0]["scopeSpans"][0]["spans"]
    assert len(spans) == 1
    assert spans[0]["name"] == "trial"
    assert spans[0]["startTimeUnixNano"] == "1"


def test_target_requires_explicit_experiment_and_strips_selector() -> None:
    assert mlflow_sink._target("http://localhost:5000?mlflow_experiment_id=23", False) == (
        "http://127.0.0.1:5000/v1/traces",
        "23",
    )


@pytest.mark.parametrize(
    "url",
    [
        "file:///tmp/mlruns?mlflow_experiment_id=1",
        "http://127.0.0.1:5000/v1/traces",
        "http://127.0.0.1:5000?mlflow_experiment_id=1&mlflow_experiment_id=2",
        "http://127.0.0.1:5000?mlflow_experiment_id=1%0Aheader",
        "http://example.com?mlflow_experiment_id=1",
        "http://user@127.0.0.1?mlflow_experiment_id=1",
    ],
)
def test_target_refuses_unsafe_destinations(url: str) -> None:
    with pytest.raises(ValueError, match=r".*"):
        mlflow_sink._target(url, False)


def test_missing_sdk_is_typed_and_lazy(monkeypatch: pytest.MonkeyPatch) -> None:
    def missing(name: str) -> ModuleType:
        assert name == "mlflow"
        raise ModuleNotFoundError(name)

    monkeypatch.setattr(mlflow_sink.importlib, "import_module", missing)
    result = mlflow_sink._send("http://localhost:5000?mlflow_experiment_id=1", b"{}", False)
    assert isinstance(result, Error)
    assert isinstance(result.error, AdapterUnavailableError)
    assert result.error.install_extra == "mlflow"
    assert map_error_to_exit_code(result.error) == 69


def test_sender_strips_experiment_selector(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str, bytes, str, bool, str | None, dict[str, str]]] = []

    def send(
        target: str,
        body: bytes,
        content_type: str,
        *,
        allow_remote_export: bool,
        bearer_token: str | None,
        extra_headers: dict[str, str] | None = None,
    ) -> EvalResult[None]:
        calls.append(
            (target, body, content_type, allow_remote_export, bearer_token, extra_headers or {})
        )
        return Ok(None)

    monkeypatch.setattr(mlflow_sink.importlib, "import_module", lambda _: ModuleType("mlflow"))
    monkeypatch.setattr(mlflow_sink, "send_otlp", send)
    result = mlflow_sink._send("http://localhost:5000?mlflow_experiment_id=12", b"{}", False)
    assert isinstance(result, Ok)
    assert calls == [
        (
            "http://127.0.0.1:5000/v1/traces",
            b"{}",
            "application/json",
            False,
            None,
            {"x-mlflow-experiment-id": "12"},
        )
    ]
