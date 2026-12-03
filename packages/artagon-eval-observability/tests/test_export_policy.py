"""The shared endpoint and custody policy applies before either sink can write."""

from __future__ import annotations

from ipaddress import IPv4Address
from pathlib import Path
from typing import Literal

import pytest
from expression import NOTHING, Error, Ok, Some
from hypothesis import given, strategies as st

from artagon_eval_core.domain.errors import IsolationTamperError, SchemaUsageError
from artagon_eval_core.domain.primitives import ArmId, CampaignId, HmacKeyId, TaskId, TrialId
from artagon_eval_core.plugins.contracts import (
    AdapterRuntimeDeps,
    ExportEndpointPolicy,
    TelemetryExportRequest,
)
from artagon_eval_core.ports.effects import TrialTraceSummary
from artagon_eval_core.ports.fakes import make_fake_runtime_deps
from artagon_eval_core.runtime.redact import SecretVault
from artagon_eval_observability._export import prepare_traces, validated_endpoint
from artagon_eval_observability.plugin import (
    create_mlflow_sink_adapter,
    create_phoenix_sink_adapter,
)


@pytest.mark.property
@given(st.ip_addresses(v=4))
def test_ip_literal_obeys_loopback_policy(address: IPv4Address) -> None:
    endpoint = f"http://{address}:1234/v1/traces"
    implicit = validated_endpoint(ExportEndpointPolicy(endpoint_url=endpoint))
    explicit = validated_endpoint(
        ExportEndpointPolicy(endpoint_url=endpoint, allow_remote_export=True)
    )
    assert isinstance(implicit, Ok) is address.is_loopback
    assert isinstance(explicit, Ok)
    assert explicit.ok == endpoint


@pytest.mark.parametrize(
    ("url", "normalized"),
    [
        ("https://localhost:1234", "https://127.0.0.1:1234"),
        ("http://[::1]:1234", "http://[::1]:1234"),
        ("http://127.2.3.4", "http://127.2.3.4"),
    ],
)
def test_supported_loopback_hosts(url: str, normalized: str) -> None:
    result = validated_endpoint(ExportEndpointPolicy(endpoint_url=url))
    assert isinstance(result, Ok)
    assert result.ok == normalized


@pytest.mark.parametrize(
    "url",
    [
        "file:///tmp/mlruns",
        "ftp://127.0.0.1",
        "http://user:password@127.0.0.1",
        "http://user@127.0.0.1",
        "http://127.0.0.1/path#fragment",
        "http://127.0.0.1/path#",
        "http://127.0.0.1/pa\nth",
        "http://127.0.0.1/pa\x00th",
        "http://[::1]unexpected",
        "http://[::1%12]",
        "http://127.0.0.1\\@remote.invalid",
    ],
)
def test_remote_opt_in_still_rejects_malformed_and_credential_uris(url: str) -> None:
    result = validated_endpoint(ExportEndpointPolicy(endpoint_url=url, allow_remote_export=True))
    assert isinstance(result, Error)
    assert isinstance(result.error, IsolationTamperError)


@pytest.mark.parametrize(("hashed", "has_key"), [(False, True), (True, False), (True, True)])
def test_unknown_split_requires_usable_custody(hashed: bool, has_key: bool) -> None:
    ports = make_fake_runtime_deps()
    trace = TrialTraceSummary(
        trial_id=TrialId("trial"),
        campaign_id=CampaignId("campaign"),
        arm_id=ArmId("arm"),
        task_id=TaskId("task"),
        harness="codex",
        status="completed",
    )
    deps = AdapterRuntimeDeps(
        ports.subprocess, ports.fs, ports.keyring, ports.custody, ports.clock, SecretVault()
    )
    request = TelemetryExportRequest(
        sink_name="phoenix",
        campaign_id=trace.campaign_id,
        traces=(trace,),
        hash_holdout_payloads=hashed,
        hmac_key_id=Some(HmacKeyId("unavailable")) if has_key else NOTHING,
    )
    result = prepare_traces(request, deps)
    assert isinstance(result, Error)
    assert isinstance(result.error, IsolationTamperError)


@pytest.mark.parametrize("name", ["phoenix", "mlflow"])
def test_plugin_uses_confined_artifact_and_refuses_other_sink(
    name: Literal["phoenix", "mlflow"], tmp_path: Path
) -> None:
    ports = make_fake_runtime_deps()
    root = ports.fs.confine_scratch_dir(tmp_path, "scratch/skill-eval/campaign")
    assert isinstance(root, Ok)
    scrubber = SecretVault()
    scrubber.register_exact_secrets((tmp_path.name,))
    deps = AdapterRuntimeDeps(
        ports.subprocess, ports.fs, ports.keyring, ports.custody, ports.clock, scrubber
    )
    request = TelemetryExportRequest(
        sink_name=name,
        campaign_id=CampaignId("campaign"),
        traces=(),
        out_path=Some(root.ok),
    )
    phoenix, mlflow = create_phoenix_sink_adapter(), create_mlflow_sink_adapter()
    right, wrong = (phoenix, mlflow) if name == "phoenix" else (mlflow, phoenix)
    error = wrong.export_traces(request, deps)
    assert isinstance(error, Error)
    assert isinstance(error.error, SchemaUsageError)
    assert not ports.fs.files
    result = right.export_traces(request, deps)
    assert isinstance(result, Ok)
    assert result.ok.sink_name == name
    assert result.ok.exported_trial_count == 0
    assert not result.ok.holdout_payloads_hashed
    assert tmp_path.name not in result.ok.destination
    assert tuple(ports.fs.files) == (root.ok.path / f"{name}.json",)
