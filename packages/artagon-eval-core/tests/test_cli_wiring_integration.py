"""Integration tests for root `cli/app.py` wiring, live services, and default trace fusion."""

from __future__ import annotations

import hmac
import io
import json
import os
import re
import signal
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Final

import pytest
from expression import Error, Ok, Some
from rpds import HashTrieMap
from typer.testing import CliRunner

from artagon_eval_core import __version__, shell, shims
from artagon_eval_core.cli import wiring_trace
from artagon_eval_core.cli.app import VersionPayload, app as root_app, emit_cli_result
from artagon_eval_core.cli.overlays import OverlayTarget
from artagon_eval_core.cli.services import CliServices, RunRequest, TraceExportOptions
from artagon_eval_core.cli.wiring import build_live_services
from artagon_eval_core.cli.wiring_io import load_hmac_custody
from artagon_eval_core.domain.auth import ApiKeyAuth, CampaignBudget, SubscriptionAuth
from artagon_eval_core.domain.errors import EvalResult, MutationScope
from artagon_eval_core.domain.planner_models import PinnedBinaryIdentity, TrialPlan
from artagon_eval_core.domain.primitives import (
    HmacKeyId,
    parse_arm_id,
    parse_campaign_id,
    parse_task_id,
    parse_trial_id,
    static_redacted_literal,
)
from artagon_eval_core.domain.protocol import ArmSpec, DraftProtocol, ProtocolTaskSpec
from artagon_eval_core.domain.trace_models import FourLayerTrialTrace, TrialRecord
from artagon_eval_core.plugins.contracts import (
    AdapterRuntimeDeps,
    OfflineScoringReceipt,
    OfflineScoringRequest,
    TelemetryExportReceipt,
    TelemetryExportRequest,
    TelemetrySinkAdapter,
)
from artagon_eval_core.plugins.registry import PluginRegistry
from artagon_eval_core.ports.effects import (
    KeyringProjectionLease,
    KeyringProjectionSpec,
    SecretScrubberPort,
    SubprocessRequest,
    SubprocessResult,
)
from artagon_eval_core.ports.fakes import FakeClockPort, FakeKeyringPort
from artagon_eval_core.runtime.latch import CampaignAbortLatch
from artagon_eval_core.runtime.logging import configure_stderr_logger
from artagon_eval_core.runtime.redact import SecretVault
from artagon_eval_core.shell.custody_fs import PosixFilesystemPort, tamper
from artagon_eval_core.shell.materializer import MaterializerDeps
from artagon_eval_core.shell.materializer_auth import AuthProbe
from artagon_eval_core.shell.trial_executor import (
    TrialDeps,
    TrialIdentity,
    TrialSession,
    TrialSpec,
    execute_trial,
    open_trial,
)
from artagon_eval_core.shell.trial_subprocess import PosixSubprocessPort, SystemClockPort
from artagon_eval_core.shell.workspace import resolve_eval_base_dir
from artagon_eval_core.store.duckdb_query import DuckDbTraceStore

# Synthetic export key: 32 distinct bytes, so the low-entropy guard accepts it.
_KEY_HEX: Final[str] = bytes(range(0x40, 0x60)).hex()


def _write_protocol(
    path: Path,
    *,
    auth: SubscriptionAuth | ApiKeyAuth | None = None,
    harness: str = "copilot",
    model: str = "gpt-5.4",
) -> None:
    chosen = SubscriptionAuth() if auth is None else auth
    draft = DraftProtocol.model_validate(
        {
            "campaign_id": "camp-wire",
            "seed": 11,
            "budget": CampaignBudget(max_wall_seconds=30),
            "tasks": (ProtocolTaskSpec(task_id="task-1", prompt="ping"),),
            "arms": (
                ArmSpec.model_validate(
                    {
                        "arm_id": "arm-a",
                        "harness": harness,
                        "auth": chosen,
                        "model": model,
                    }
                ),
            ),
        }
    )
    _ = path.write_text(draft.model_dump_json(), encoding="utf-8")


def _sample_trace(trial_id: str, split: str | None, arm: str = "arm-a") -> FourLayerTrialTrace:
    trial = TrialRecord(
        trial_id=parse_trial_id(trial_id),
        campaign_id=parse_campaign_id("camp-wire"),
        arm_id=parse_arm_id(arm),
        task_id=parse_task_id("task-1"),
        harness="copilot",
        split=Some(split)
        if split in ("train", "val", "test")
        else Some("test")
        if split == "test"
        else TrialRecord.model_fields["split"].default,
        auth_mode="subscription",
        execution_mode="headless",
        status="completed",
        exit_code=Some(0),
        verified_success=Some(True),
        started_wall_ns=1_000,
        ended_wall_ns=2_000,
        duration_ms=1.0,
        layers_present=("supervisor",),
    )
    return FourLayerTrialTrace(trial=trial, final_output_text=Some(SecretVault().scrub("ok")))


def test_barrels_and_root_cli_help_expose_all_phase2_surfaces() -> None:
    assert __version__ == "0.2.0"
    assert shims.HOOK_SINK_MODULE == "artagon_eval_core.shims.hook_sink"
    assert shims.TRAMPOLINE_MODULE == "artagon_eval_core.shims.trampoline"
    assert callable(shell.execute_trial)
    assert callable(shell.fuse_headless_trial)
    assert callable(shell.run_ntm_trial)

    runner = CliRunner()
    help_res = runner.invoke(
        root_app,
        ["--help"],
        env={"NO_COLOR": "1", "TERM": "dumb", "COLUMNS": "120"},
    )
    assert help_res.exit_code == 0, help_res.output
    plain_help = re.sub(r"\x1b\[[0-9;]*m", "", help_res.output)
    for name in (
        "version",
        "adapters",
        "auth",
        "preflight",
        "probe",
        "freeze",
        "run",
        "analyze",
        "status",
        "trace-query",
        "trace-export",
        "schema",
        "nix-check",
        "nix-shell",
        "waza-import",
        "waza-export",
        "optimize-gepa",
    ):
        assert name in plain_help
    for opt in (
        "--repo-root",
        "--config-dir",
        "--skills-dir",
        "--work-dir",
        "--cli-overlay",
        "--operator-cache",
    ):
        assert opt in plain_help
    # R2-F08: shell completion is off, so the root CLI offers no completion installer.
    assert "completion" not in plain_help

    ver = runner.invoke(root_app, ["version"])
    assert ver.exit_code == 0
    assert json.loads(ver.stdout)["data"]["version"] == __version__


def test_root_cli_freeze_status_query_and_otlp_export_with_live_services(tmp_path: Path) -> None:
    root = Path(os.path.realpath(tmp_path))
    _write_protocol(root / "protocol.json")
    campaign_dir = root / "campaign"
    campaign_dir.mkdir()
    frozen_path = campaign_dir / "manifest.frozen.json"

    runner = CliRunner()
    froze = runner.invoke(
        root_app,
        [
            "--repo-root",
            str(root),
            "freeze",
            "--manifest",
            "protocol.json",
            "--allow-host-pin",
            "--out",
            str(frozen_path),
        ],
    )
    assert froze.exit_code == 0, froze.output

    vault = SecretVault()
    store = DuckDbTraceStore(scrubber=vault)
    train_trace = _sample_trace("trl-0000-s00-arm-a", "train")
    assert store.write_trial_trace(campaign_dir, train_trace).is_ok()
    assert store.compact_campaign(campaign_dir, (train_trace,)).is_ok()

    status_res = runner.invoke(root_app, ["status", "--campaign-dir", str(campaign_dir)])
    assert status_res.exit_code == 0, status_res.output
    status_data = json.loads(status_res.stdout)["data"]
    assert status_data["planned_trials"] == 1
    assert status_data["recorded_traces"] == 1

    query_res = runner.invoke(
        root_app,
        [
            "trace-query",
            "--campaign-dir",
            str(campaign_dir),
            "--sql",
            "SELECT COUNT(*) AS n FROM trials",
        ],
    )
    assert query_res.exit_code == 0, query_res.output
    assert json.loads(query_res.stdout)["data"]["rows"] == [[1]]

    out_otlp = root / "export.otlp.json"
    export_res = runner.invoke(
        root_app,
        [
            "trace-export",
            "--campaign-dir",
            str(campaign_dir),
            "--format",
            "otlp-json",
            "--out",
            str(out_otlp),
        ],
    )
    assert export_res.exit_code == 0, export_res.output
    assert out_otlp.is_file()
    assert json.loads(out_otlp.read_text(encoding="utf-8"))["resourceSpans"]
    # FABLE-09: an export that wrote `--out` reports the mutation, not "none".
    assert json.loads(export_res.stdout)["mutations"] == "campaign_artifacts"

    analyze_res = runner.invoke(root_app, ["analyze", "--campaign-dir", str(campaign_dir)])
    assert analyze_res.exit_code == 0, analyze_res.output


def test_live_trace_service_enforces_holdout_hmac_and_missing_sink(tmp_path: Path) -> None:
    root = Path(os.path.realpath(tmp_path))
    vault = SecretVault()
    services = build_live_services(scrubber=vault, env={"HOME": str(root)}, system_name="Darwin")
    assert services.trace is not None

    campaign_dir = root / "holdout-camp"
    store = DuckDbTraceStore(scrubber=vault)
    holdout_trace = _sample_trace("trl-holdout-1", "test")
    assert store.write_trial_trace(campaign_dir, holdout_trace).is_ok()

    assert services.trace.contains_holdout(campaign_dir) == Ok(True)

    unhashed = services.trace.export_traces(
        TraceExportOptions(
            campaign_dir=campaign_dir,
            export_format="otlp-json",
            out=root / "blocked.json",
            hash_holdout_payloads=False,
        )
    )
    assert isinstance(unhashed, Error)
    assert unhashed.error.reason_code == "holdout_hash_required"

    unkeyed = services.trace.export_traces(
        TraceExportOptions(
            campaign_dir=campaign_dir,
            export_format="otlp-json",
            out=root / "unkeyed.json",
            hash_holdout_payloads=True,
            hmac_key_file=None,
        )
    )
    assert isinstance(unkeyed, Error)
    assert unkeyed.error.reason_code == "unsafe_trace_export"
    assert int(unkeyed.error.exit_code) == 5

    key_file = root / "export.key"
    _ = key_file.write_text(_KEY_HEX, encoding="utf-8")
    key_file.chmod(0o600)
    hashed_out = root / "hashed.otlp.json"
    hashed = services.trace.export_traces(
        TraceExportOptions(
            campaign_dir=campaign_dir,
            export_format="otlp-json",
            out=hashed_out,
            hash_holdout_payloads=True,
            hmac_key_file=key_file,
        )
    )
    assert isinstance(hashed, Ok), hashed
    assert "hmac-sha256:" in hashed_out.read_text(encoding="utf-8")

    bad_mode = root / "bad.key"
    _ = bad_mode.write_text(_KEY_HEX, encoding="utf-8")
    bad_mode.chmod(0o644)
    refused = services.trace.export_traces(
        TraceExportOptions(
            campaign_dir=campaign_dir,
            export_format="otlp-json",
            out=root / "nope.json",
            hash_holdout_payloads=True,
            hmac_key_file=bad_mode,
        )
    )
    assert isinstance(refused, Error)
    assert refused.error.reason_code == "hmac_key_permissions"

    missing_sink = services.trace.export_traces(
        TraceExportOptions(
            campaign_dir=campaign_dir,
            export_format="langfuse-otlp",
            hash_holdout_payloads=True,
        )
    )
    assert isinstance(missing_sink, Error)
    assert int(missing_sink.error.exit_code) == 69

    _assert_live_sink_exports(services, root, campaign_dir, key_file)


def _assert_live_sink_exports(
    services: CliServices,
    root: Path,
    campaign_dir: Path,
    key_file: Path,
) -> None:
    installed = set(services.registry.list_sinks())
    _assert_live_waza_export(services, root, campaign_dir, key_file, "waza-outcome" in installed)
    _assert_live_phoenix_export(services, root, campaign_dir, key_file, "phoenix" in installed)
    _assert_live_mlflow_export(services, root, campaign_dir, key_file, "mlflow" in installed)


def _assert_live_waza_export(
    services: CliServices, root: Path, campaign_dir: Path, key_file: Path, installed: bool
) -> None:
    assert services.trace is not None
    no_key = services.trace.export_traces(
        TraceExportOptions(
            campaign_dir=campaign_dir, export_format="waza-outcome", hash_holdout_payloads=True
        )
    )
    assert isinstance(no_key, Error)
    if not installed:
        assert int(no_key.error.exit_code) == 69
        return
    assert int(no_key.error.exit_code) == 5
    out_dir = root / "scratch" / "skill-eval" / "waza-live"
    ok_res = services.trace.export_traces(
        TraceExportOptions(
            campaign_dir=campaign_dir,
            export_format="waza-outcome",
            out=out_dir,
            hash_holdout_payloads=True,
            hmac_key_file=key_file,
            repo_root=root,
        )
    )
    assert isinstance(ok_res, Ok), ok_res
    assert ok_res.ok.exported_trial_count == 1
    assert ok_res.ok.holdout_payloads_hashed is True
    arm_file = out_dir / "arm-a.waza-outcome.json"
    assert (out_dir / "index.json").is_file()
    assert arm_file.is_file()
    assert arm_file.stat().st_mode & 0o777 == 0o600
    assert "hmac-sha256:" in arm_file.read_text(encoding="utf-8")


def _assert_live_phoenix_export(
    services: CliServices, root: Path, campaign_dir: Path, key_file: Path, installed: bool
) -> None:
    assert services.trace is not None
    out_dir = root / "scratch" / "skill-eval" / "phoenix-live"
    res = services.trace.export_traces(
        TraceExportOptions(
            campaign_dir=campaign_dir,
            export_format="phoenix",
            out=out_dir,
            hash_holdout_payloads=True,
            hmac_key_file=key_file,
            repo_root=root,
        )
    )
    if not installed:
        assert isinstance(res, Error)
        assert int(res.error.exit_code) == 69
        return
    assert isinstance(res, Ok), res
    assert res.ok.exported_trial_count == 1
    assert res.ok.holdout_payloads_hashed is True
    artifact = out_dir / "phoenix.json"
    assert artifact.is_file()
    assert artifact.stat().st_mode & 0o777 == 0o600
    body = artifact.read_text(encoding="utf-8")
    assert "hmac-sha256:" in body
    assert "openinference.span.kind" in body


def _assert_live_mlflow_export(
    services: CliServices, root: Path, campaign_dir: Path, key_file: Path, installed: bool
) -> None:
    assert services.trace is not None
    out_dir = root / "scratch" / "skill-eval" / "mlflow-live"
    res = services.trace.export_traces(
        TraceExportOptions(
            campaign_dir=campaign_dir,
            export_format="mlflow",
            out=out_dir,
            mlflow_experiment_id="42",
            hash_holdout_payloads=True,
            hmac_key_file=key_file,
            repo_root=root,
        )
    )
    if not installed:
        assert isinstance(res, Error)
        assert int(res.error.exit_code) == 69
        return
    assert isinstance(res, Ok), res
    artifact = out_dir / "mlflow.json"
    assert artifact.is_file()
    assert artifact.stat().st_mode & 0o777 == 0o600
    assert "hmac-sha256:" in artifact.read_text(encoding="utf-8")
    # Forwarded --mlflow-experiment-id passes _target() validation before lazy SDK import check.
    live_ep = services.trace.export_traces(
        TraceExportOptions(
            campaign_dir=campaign_dir,
            export_format="mlflow",
            endpoint="http://127.0.0.1:5000",
            mlflow_experiment_id="42",
            hash_holdout_payloads=True,
            hmac_key_file=key_file,
            repo_root=root,
        )
    )
    assert isinstance(live_ep, Error)
    assert live_ep.error.reason_code == "mlflow_sdk_unavailable"
    assert int(live_ep.error.exit_code) == 69


class _RecordingSink:
    name = "mlflow"
    install_extra = "mlflow"

    def __init__(self) -> None:
        self.requests: list[TelemetryExportRequest] = []
        self.tags: list[str] = []

    def export_traces(
        self, request: TelemetryExportRequest, deps: AdapterRuntimeDeps
    ) -> EvalResult[TelemetryExportReceipt]:
        self.requests.append(request)
        key = request.hmac_key_id.default_value(None)
        if key is not None:
            signed = deps.custody.sign_canonical_payload(key, b"probe")
            assert isinstance(signed, Ok)
            self.tags.append(signed.ok)
        return Ok(
            TelemetryExportReceipt(
                sink_name=request.sink_name,
                exported_trial_count=len(request.traces),
                holdout_payloads_hashed=request.hash_holdout_payloads,
                destination=static_redacted_literal("recorded"),
            )
        )

    def score_offline(
        self, request: OfflineScoringRequest, deps: AdapterRuntimeDeps
    ) -> EvalResult[OfflineScoringReceipt]:
        del request, deps
        return Error(tamper("unused"))


@dataclass(frozen=True, slots=True)
class _StubSinkRegistry(PluginRegistry):
    sink: TelemetrySinkAdapter

    def get_sink(self, name: str) -> EvalResult[TelemetrySinkAdapter]:
        if name == "mlflow":
            return Ok(self.sink)
        return PluginRegistry.get_sink(self, name)


def test_live_trace_service_sink_handoff_forwards_custody_out_and_mlflow_selector(
    tmp_path: Path,
) -> None:
    root = Path(os.path.realpath(tmp_path))
    vault = SecretVault()
    sink = _RecordingSink()
    services = build_live_services(
        scrubber=vault,
        env={"HOME": str(root)},
        system_name="Darwin",
        registry=_StubSinkRegistry(sink),
    )
    assert services.trace is not None

    campaign_dir = root / "handoff-camp"
    store = DuckDbTraceStore(scrubber=vault)
    assert store.write_trial_trace(campaign_dir, _sample_trace("trl-h1", "test")).is_ok()

    key_hex = _KEY_HEX
    key_file = root / "handoff.key"
    _ = key_file.write_text(key_hex, encoding="utf-8")
    key_file.chmod(0o600)
    out_dir = root / "scratch" / "skill-eval" / "handoff-run"

    ok = services.trace.export_traces(
        TraceExportOptions(
            campaign_dir=campaign_dir,
            export_format="mlflow",
            out=out_dir,
            endpoint="http://127.0.0.1:5000",
            mlflow_experiment_id="42",
            hash_holdout_payloads=True,
            hmac_key_file=key_file,
            repo_root=root,
        )
    )
    assert isinstance(ok, Ok), ok
    assert len(sink.requests) == 1
    req = sink.requests[0]
    assert req.hmac_key_id == Some(HmacKeyId("export-key"))
    assert req.out_path.is_some()
    assert req.out_path.value.path == out_dir
    assert req.endpoint.is_some()
    assert req.endpoint.value.endpoint_url == "http://127.0.0.1:5000?mlflow_experiment_id=42"
    expected_tag = hmac.digest(bytes.fromhex(key_hex), b"probe", "sha256").hex()
    assert sink.tags == [expected_tag]

    outside = services.trace.export_traces(
        TraceExportOptions(
            campaign_dir=campaign_dir,
            export_format="mlflow",
            out=root / "outside-dir",
            hash_holdout_payloads=True,
            hmac_key_file=key_file,
            repo_root=root,
        )
    )
    assert isinstance(outside, Error)
    assert outside.error.reason_code == "run_dir_outside_scratch"

    bad_exp = services.trace.export_traces(
        TraceExportOptions(
            campaign_dir=campaign_dir,
            export_format="mlflow",
            endpoint="http://127.0.0.1:5000",
            mlflow_experiment_id="bad-exp",
            hash_holdout_payloads=True,
            hmac_key_file=key_file,
            repo_root=root,
        )
    )
    assert isinstance(bad_exp, Error)
    assert bad_exp.error.reason_code == "invalid_mlflow_experiment_id"

    conflict = services.trace.export_traces(
        TraceExportOptions(
            campaign_dir=campaign_dir,
            export_format="mlflow",
            endpoint="http://127.0.0.1:5000?mlflow_experiment_id=7",
            mlflow_experiment_id="42",
            hash_holdout_payloads=True,
            hmac_key_file=key_file,
            repo_root=root,
        )
    )
    assert isinstance(conflict, Error)
    assert conflict.error.reason_code == "conflicting_mlflow_experiment_id"


def test_root_cli_trace_export_forwards_repo_root_to_live_sinks(tmp_path: Path) -> None:
    root = Path(os.path.realpath(tmp_path))
    vault = SecretVault()
    campaign_dir = root / "cli-camp"
    assert (
        DuckDbTraceStore(scrubber=vault)
        .write_trial_trace(campaign_dir, _sample_trace("trl-cli-1", "test"))
        .is_ok()
    )
    key_file = root / "cli.key"
    _ = key_file.write_text(_KEY_HEX, encoding="utf-8")
    key_file.chmod(0o600)
    out_rel = Path("scratch/skill-eval/cli-waza")

    runner = CliRunner()
    res = runner.invoke(
        root_app,
        [
            "--repo-root",
            str(root),
            "trace-export",
            "--campaign-dir",
            str(campaign_dir),
            "--format",
            "waza-outcome",
            "--out",
            str(out_rel),
            "--hash-holdout-payloads",
            "--hmac-key-file",
            str(key_file),
        ],
    )
    if "waza-outcome" in set(PluginRegistry().list_sinks()):
        assert res.exit_code == 0, res.output
        assert (root / out_rel / "index.json").is_file()
        assert "hmac-sha256:" in (root / out_rel / "arm-a.waza-outcome.json").read_text(
            encoding="utf-8"
        )
    else:
        assert res.exit_code == 69, res.output


def test_live_preflight_and_campaign_run_with_stub_runner(tmp_path: Path) -> None:
    root = Path(os.path.realpath(tmp_path))
    vault = SecretVault()
    fake_bin = root / "bin" / "copilot"
    fake_bin.parent.mkdir(parents=True)
    _ = fake_bin.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    fake_bin.chmod(0o700)

    class _StubRunner:
        def which(self, executable: str, *, path_env: str | None = None) -> Ok[Path]:
            del executable, path_env
            return Ok(fake_bin)

        def run(self, request: SubprocessRequest) -> Ok[SubprocessResult]:
            del request
            stdout = (
                json.dumps(
                    {
                        "type": "tool.execution_start",
                        "data": {"toolCallId": "tc-1", "toolName": "read", "arguments": {}},
                    }
                )
                + "\n"
                + json.dumps(
                    {
                        "type": "tool.execution_complete",
                        "data": {"toolCallId": "tc-1", "success": True, "result": "done"},
                    }
                )
                + "\n"
                + json.dumps({"type": "assistant.message", "data": {"content": "hello"}})
                + "\n"
            )
            return Ok(
                SubprocessResult(
                    returncode=0, stdout=stdout, stderr="", timed_out=False, duration_ms=5.0
                )
            )

        def terminate_active_groups(self) -> int:
            return 0

    env = {
        "HOME": str(root),
        "COPILOT_GITHUB_TOKEN": "synthetic-copilot-token-123",
        "PATH": str(fake_bin.parent),
    }
    services = build_live_services(
        scrubber=vault,
        env=env,
        system_name="Darwin",
        runner=_StubRunner(),
        clock=FakeClockPort(100),
    )
    assert services.preflight is not None
    assert services.campaign is not None

    _write_protocol(root / "protocol.json")
    draft = DraftProtocol.model_validate_json((root / "protocol.json").read_text(encoding="utf-8"))
    resolved = draft.resolve(allow_host_pin=True)
    assert isinstance(resolved, Ok), resolved

    pre = services.preflight.check(resolved.ok, OverlayTarget(repo_root=root), run_canaries=True)
    assert isinstance(pre, Ok), pre

    frozen = resolved.ok.freeze("a" * 64, "2026-12-02T00:00:00+00:00")
    assert isinstance(frozen, Ok), frozen
    camp_dir = root / "run-camp"
    status = services.campaign.run(
        RunRequest(
            manifest=frozen.ok,
            campaign_dir=camp_dir,
            target=OverlayTarget(repo_root=root, work_dir=root / "work"),
        )
    )
    assert isinstance(status, Ok), status
    assert status.ok.recorded_traces == 1
    assert (camp_dir / "tables" / "public.duckdb").is_file()


def test_trial_executor_default_fusion_fuses_transcript_and_hooks(tmp_path: Path) -> None:
    root = Path(os.path.realpath(tmp_path))
    fs = PosixFilesystemPort()
    home = root / "op-home"
    home.mkdir()
    probe = AuthProbe(
        env={"COPILOT_GITHUB_TOKEN": "synthetic-token-fusion-999"},
        system_name="Darwin",
        operator_home=home,
        read_eval_token=lambda _name: Error(tamper("no_token")),
    )
    keyring = FakeKeyringPort()
    keyring.leases[
        KeyringProjectionSpec(auth_mode="subscription", harness="copilot", require_dbus_proxy=False)
    ] = KeyringProjectionLease(projected_env=HashTrieMap())
    deps = TrialDeps(
        fs=fs,
        runner=PosixSubprocessPort(),
        clock=SystemClockPort(),
        scrubber=SecretVault(),
        keyring=keyring,
        materializer=MaterializerDeps(fs, probe, lambda _ref: Error(tamper("no_key"))),
        latch=CampaignAbortLatch(),
    )
    base = resolve_eval_base_dir(fs, preferred=root / "base", verify_ancestors=False)
    assert isinstance(base, Ok)
    session = open_trial(deps, base.ok, "trial-fuse-1", enable_otlp=False)
    assert isinstance(session, Ok)

    # Pre-stage synthetic Pre/Post tool hook events in the trial trace directory.
    hook_pre = {
        "trial_id": "trial-fuse-1",
        "event_name": "PreToolUse",
        "transport": "unix_socket",
        "recv_wall_ns": 1_000,
        "recv_mono_ns": 10,
        "tool_name": "bash",
        "tool_use_id": "call-1",
        "payload": {"tool_name": "bash", "tool_use_id": "call-1"},
    }
    hook_post = {
        "trial_id": "trial-fuse-1",
        "event_name": "PostToolUse",
        "transport": "unix_socket",
        "recv_wall_ns": 2_000,
        "recv_mono_ns": 20,
        "tool_name": "bash",
        "tool_use_id": "call-1",
        "payload": {"tool_name": "bash", "tool_use_id": "call-1", "success": True},
    }
    _ = (session.ok.layout.trace / "hook-events.jsonl").write_text(
        json.dumps(hook_pre) + "\n" + json.dumps(hook_post) + "\n", encoding="utf-8"
    )

    emit_code = (
        "import json; "
        "print(json.dumps({'type':'tool.execution_start','data':{'toolCallId':'call-1','toolName':'bash','arguments':{}}})); "
        "print(json.dumps({'type':'tool.execution_complete','data':{'toolCallId':'call-1','success':True,'result':'ok'}}))"
    )

    def build_spec(active: TrialSession) -> Ok[TrialSpec]:
        layout = active.layout
        plan = TrialPlan(
            trial_id=layout.trial_id,
            harness="copilot",
            binary=PinnedBinaryIdentity(
                real_binary=sys.executable,
                sha256="b" * 64,
                size=1,
                mtime_ns=1,
                effective_pin_mode="none",
            ),
            argv=(sys.executable, "-c", emit_code),
            cwd=str(layout.workspace),
            env=HashTrieMap({"HOME": str(layout.home), "PATH": "/usr/bin:/bin"}),
            secret_env_keys=("COPILOT_GITHUB_TOKEN",),
            scrubbed_env_keys=(),
        )
        return Ok(
            TrialSpec(
                identity=TrialIdentity(
                    parse_campaign_id("camp-wire"),
                    parse_arm_id("arm-a"),
                    parse_task_id("task-1"),
                    "copilot",
                ),
                plan=plan,
                auth=SubscriptionAuth(),
                timeout_seconds=20.0,
            )
        )

    outcome = execute_trial(deps, session.ok, build_spec)
    assert isinstance(outcome, Ok), outcome
    assert outcome.ok.trace.trial.tool_call_count == 1
    assert outcome.ok.trace.trial.hook_event_count == 2
    assert "transcript" in outcome.ok.trace.trial.layers_present
    assert "hook" in outcome.ok.trace.trial.layers_present
    assert len(outcome.ok.trace.spans) >= 2


# --- R2-F12: HMAC key-file custody ---


def _key_at(root: Path, text: str = _KEY_HEX, mode: int = 0o600, name: str = "k.key") -> Path:
    path = root / name
    _ = path.write_bytes(text.encode("utf-8"))
    path.chmod(mode)
    return path


def _symlinked_key(root: Path) -> Path:
    link = root / "link.key"
    link.symlink_to(_key_at(root))
    return link


def _hard_linked_key(root: Path) -> Path:
    path = _key_at(root)
    os.link(path, root / "second-name.key")
    return path


def _fifo_key(root: Path) -> Path:
    path = root / "fifo.key"
    os.mkfifo(path, 0o600)
    return path


def _directory_key(root: Path) -> Path:
    path = root / "dir.key"
    path.mkdir(mode=0o700)
    return path


_SEVEN_DISTINCT: Final[str] = (bytes(range(0x21, 0x28)) * 5)[:32].hex()
_EIGHT_DISTINCT: Final[str] = (bytes(range(0x21, 0x29)) * 4).hex()
_ONE_SPACE: Final[str] = _KEY_HEX[:20] + " " + _KEY_HEX[20:63]
_BAD_KEYS: Final[tuple[tuple[str, Callable[[Path], Path], str], ...]] = (
    ("absent", lambda root: root / "absent.key", "hmac_key_missing"),
    ("parent-is-a-file", lambda root: _key_at(root) / "child", "hmac_key_missing"),
    ("symlink", _symlinked_key, "hmac_key_permissions"),
    ("fifo", _fifo_key, "hmac_key_permissions"),
    ("directory", _directory_key, "hmac_key_permissions"),
    ("hard-link", _hard_linked_key, "hmac_key_permissions"),
    ("group-read", lambda root: _key_at(root, mode=0o640), "hmac_key_permissions"),
    ("other-read", lambda root: _key_at(root, mode=0o604), "hmac_key_permissions"),
    ("owner-exec", lambda root: _key_at(root, mode=0o700), "hmac_key_permissions"),
    ("oversize", lambda root: _key_at(root, _KEY_HEX + "\n" * 300), "invalid_hmac_key"),
    ("short", lambda root: _key_at(root, _KEY_HEX[:-1]), "invalid_hmac_key"),
    ("long", lambda root: _key_at(root, _KEY_HEX + "ab"), "invalid_hmac_key"),
    ("non-hex", lambda root: _key_at(root, "zz" + _KEY_HEX[2:]), "invalid_hmac_key"),
    ("inner-space", lambda root: _key_at(root, _ONE_SPACE), "invalid_hmac_key"),
    ("non-ascii", lambda root: _key_at(root, chr(0xE9) * 64), "invalid_hmac_key"),
    ("empty", lambda root: _key_at(root, ""), "invalid_hmac_key"),
    ("all-zero", lambda root: _key_at(root, "00" * 32), "hmac_key_low_entropy"),
    ("alternating", lambda root: _key_at(root, "0001" * 16), "hmac_key_low_entropy"),
    ("seven-distinct", lambda root: _key_at(root, _SEVEN_DISTINCT), "hmac_key_low_entropy"),
)


@pytest.mark.parametrize(
    ("build", "reason"),
    [(build, reason) for _, build, reason in _BAD_KEYS],
    ids=[name for name, _, _ in _BAD_KEYS],
)
def test_hmac_key_file_fails_closed_without_leaking_key_material(
    tmp_path: Path, build: Callable[[Path], Path], reason: str
) -> None:
    root = Path(os.path.realpath(tmp_path))
    started = time.monotonic()
    loaded = load_hmac_custody(PosixFilesystemPort(), build(root))
    assert time.monotonic() - started < 5.0  # a FIFO must not block the open
    assert isinstance(loaded, Error)
    assert (loaded.error.reason_code, int(loaded.error.exit_code)) == (reason, 5)
    shown = repr(loaded.error) + loaded.error.model_dump_json()
    for material in (_KEY_HEX[:16], _KEY_HEX[-16:], "00" * 8, "0001" * 4, _SEVEN_DISTINCT[:16]):
        assert material not in shown


def test_hmac_key_file_owned_by_another_user_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _key_at(Path(os.path.realpath(tmp_path)))
    foreign = path.stat().st_uid + 1
    monkeypatch.setattr(os, "getuid", lambda: foreign)
    loaded = load_hmac_custody(PosixFilesystemPort(), path)
    assert isinstance(loaded, Error)
    assert loaded.error.reason_code == "hmac_key_permissions"


@pytest.mark.parametrize(
    "text", [_KEY_HEX, _KEY_HEX.upper() + "\n", "  " + _EIGHT_DISTINCT + "\r\n"]
)
def test_hmac_key_file_accepts_a_private_64_hex_key(tmp_path: Path, text: str) -> None:
    loaded = load_hmac_custody(
        PosixFilesystemPort(), _key_at(Path(os.path.realpath(tmp_path)), text)
    )
    assert isinstance(loaded, Ok), loaded
    custody, key_id = loaded.ok
    assert custody is not None
    assert key_id == HmacKeyId("export-key")
    expected = hmac.digest(bytes.fromhex(text.strip()), b"probe", "sha256").hex()
    assert custody.sign_canonical_payload(key_id, b"probe") == Ok(expected)


# --- FABLE-09 / FABLE-OPT-06: trace-export fails closed, reads once, reports mutations ---


def test_trace_export_fails_closed_when_the_campaign_dir_is_missing(tmp_path: Path) -> None:
    root = Path(os.path.realpath(tmp_path))
    services = build_live_services(
        scrubber=SecretVault(), env={"HOME": str(root)}, system_name="Darwin"
    )
    assert services.trace is not None
    absent, out, key = root / "no-such-campaign", root / "never.json", _key_at(root)

    held = services.trace.contains_holdout(absent)
    assert isinstance(held, Error)
    assert (held.error.reason_code, int(held.error.exit_code)) == ("campaign_dir_missing", 2)
    exported = services.trace.export_traces(
        TraceExportOptions(
            campaign_dir=absent,
            export_format="otlp-json",
            out=out,
            hash_holdout_payloads=True,
            hmac_key_file=key,
        )
    )
    assert isinstance(exported, Error)
    assert exported.error.reason_code == "campaign_dir_missing"

    args = ["trace-export", "--campaign-dir", str(absent), "--format", "otlp-json"]
    cli = CliRunner().invoke(
        root_app, [*args, "--out", str(out), "--hash-holdout-payloads", "--hmac-key-file", str(key)]
    )
    assert cli.exit_code == 2, cli.output
    envelope = json.loads(cli.stdout)
    assert (envelope["reason_code"], envelope["mutations"]) == ("campaign_dir_missing", "none")
    assert not out.exists()


def test_trace_export_reads_the_campaign_once_and_proves_holdout_over_every_arm(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = Path(os.path.realpath(tmp_path))
    vault = SecretVault()
    store = DuckDbTraceStore(scrubber=vault)
    campaign_dir = root / "two-arm-camp"
    assert store.write_trial_trace(campaign_dir, _sample_trace("trl-train-a", "train")).is_ok()

    reads: list[Path] = []
    real_load = wiring_trace.load_campaign_traces

    def counting(
        where: Path, scrubber: SecretScrubberPort, *, arm: str | None = None, require_dir: bool
    ) -> EvalResult[tuple[FourLayerTrialTrace, ...]]:
        reads.append(where)
        return real_load(where, scrubber, arm=arm, require_dir=require_dir)

    monkeypatch.setattr(wiring_trace, "load_campaign_traces", counting)
    args = ["trace-export", "--campaign-dir", str(campaign_dir), "--format", "otlp-json"]
    unhashed = CliRunner().invoke(root_app, [*args, "--out", str(root / "train.json")])
    assert unhashed.exit_code == 0, unhashed.output
    assert reads == [campaign_dir]  # the holdout proof and the export share one read

    # A holdout trace in another arm blocks an unhashed export of the train-only arm.
    holdout = _sample_trace("trl-test-b", "test", arm="arm-b")
    assert store.write_trial_trace(campaign_dir, holdout).is_ok()
    services = build_live_services(scrubber=vault, env={"HOME": str(root)}, system_name="Darwin")
    assert services.trace is not None
    arm_out = root / "arm-a.json"
    refused = services.trace.export_traces(
        TraceExportOptions(
            campaign_dir=campaign_dir, export_format="otlp-json", out=arm_out, arm="arm-a"
        )
    )
    assert isinstance(refused, Error)
    assert refused.error.reason_code == "holdout_hash_required"
    assert not arm_out.exists()
    hashed = services.trace.export_traces(
        TraceExportOptions(
            campaign_dir=campaign_dir,
            export_format="otlp-json",
            out=arm_out,
            arm="arm-a",
            hash_holdout_payloads=True,
            hmac_key_file=_key_at(root),
        )
    )
    assert isinstance(hashed, Ok), hashed
    assert hashed.ok.exported_trial_count == 1


@pytest.mark.parametrize("scope", ["none", "campaign_artifacts", "state_ledger"])
def test_emit_cli_result_writes_the_declared_mutation_scope_on_both_envelopes(
    scope: MutationScope,
) -> None:
    logger = configure_stderr_logger(SecretVault())
    ok_out, err_out, default_out = io.StringIO(), io.StringIO(), io.StringIO()
    done: EvalResult[VersionPayload] = Ok(VersionPayload())
    failed: EvalResult[VersionPayload] = Error(tamper("probe_reason"))
    assert emit_cli_result("version", done, logger=logger, stdout=ok_out, mutations=scope) == 0
    assert emit_cli_result("version", failed, logger=logger, stdout=err_out, mutations=scope) == 5
    assert emit_cli_result("version", done, logger=logger, stdout=default_out) == 0
    scopes = [json.loads(buf.getvalue())["mutations"] for buf in (ok_out, err_out, default_out)]
    assert scopes == [scope, scope, "none"]


# --- R2-F13: the harness manifest `banned_model_regex` is enforced at `freeze` ---


@pytest.mark.parametrize(
    ("model", "override", "exit_code"),
    [
        ("argon-pro", None, 2),
        ("gemini-3-pro", "arm-a=Argon-2", 2),
        ("gemini-3-pro", None, 0),
    ],
    ids=["banned-in-protocol", "banned-by-arm-override", "allowed"],
)
def test_freeze_enforces_the_agy_banned_model_regex_on_the_resolved_model(
    tmp_path: Path, model: str, override: str | None, exit_code: int
) -> None:
    root = Path(os.path.realpath(tmp_path))
    _write_protocol(root / "protocol.json", harness="agy", model=model)
    frozen = root / "frozen.json"
    args = ["--repo-root", str(root), "freeze", "--manifest", "protocol.json", "--allow-host-pin"]
    extra = [] if override is None else ["--arm-override", override]
    res = CliRunner().invoke(root_app, [*args, "--out", str(frozen), *extra])
    assert res.exit_code == exit_code, res.output
    assert frozen.exists() == (exit_code == 0)
    if exit_code:
        assert json.loads(res.stdout)["reason_code"] == "forbidden_model"


# --- R2-F03 / R2-F14: a signal during a live campaign ends it with exit 8 ---


@dataclass(slots=True)
class _InterruptedRunner:
    """Harness stand-in: the operator presses Ctrl-C while the trial runs."""

    binary: Path
    stopped: threading.Event = field(default_factory=threading.Event)

    def which(self, executable: str, *, path_env: str | None = None) -> Ok[Path]:
        del executable, path_env
        return Ok(self.binary)

    def run(self, request: SubprocessRequest) -> Ok[SubprocessResult]:
        del request
        os.kill(os.getpid(), signal.SIGINT)
        assert self.stopped.wait(10.0)  # the latch hook runs on the watcher thread
        return Ok(
            SubprocessResult(
                returncode=-signal.SIGTERM, stdout="", stderr="", timed_out=False, duration_ms=1.0
            )
        )

    def terminate_active_groups(self) -> int:
        self.stopped.set()
        return 1


def test_sigint_during_a_live_campaign_stops_groups_and_returns_signal_interrupted(
    tmp_path: Path,
) -> None:
    root = Path(os.path.realpath(tmp_path))
    fake_bin = root / "bin" / "copilot"
    fake_bin.parent.mkdir(parents=True)
    _ = fake_bin.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    fake_bin.chmod(0o700)
    runner = _InterruptedRunner(fake_bin)
    env = {
        "HOME": str(root),
        "COPILOT_GITHUB_TOKEN": "synthetic-copilot-token-123",
        "PATH": str(fake_bin.parent),
    }
    services = build_live_services(
        scrubber=SecretVault(),
        env=env,
        system_name="Darwin",
        runner=runner,
        clock=FakeClockPort(100),
    )
    assert services.campaign is not None
    _write_protocol(root / "protocol.json")
    draft = DraftProtocol.model_validate_json((root / "protocol.json").read_text(encoding="utf-8"))
    frozen = draft.resolve(allow_host_pin=True).bind(
        lambda resolved: resolved.freeze("a" * 64, "2026-12-02T00:00:00+00:00")
    )
    assert isinstance(frozen, Ok), frozen

    before = signal.getsignal(signal.SIGINT)
    status = services.campaign.run(
        RunRequest(
            manifest=frozen.ok,
            campaign_dir=root / "run-camp",
            target=OverlayTarget(repo_root=root, work_dir=root / "work"),
        )
    )
    assert signal.getsignal(signal.SIGINT) is before
    assert runner.stopped.is_set()
    assert isinstance(status, Error), status
    assert (status.error.reason_code, int(status.error.exit_code)) == ("signal_interrupted", 8)
