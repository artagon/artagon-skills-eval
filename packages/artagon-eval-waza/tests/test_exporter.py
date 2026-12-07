"""Waza outcome sink: export, redaction, holdout hashing, ingest, offline scoring, plugin routing."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Literal

import pytest
from expression import NOTHING, Error, Ok, Some
from rpds import HashTrieMap

from artagon_eval_core.domain.errors import IsolationTamperError, SchemaUsageError
from artagon_eval_core.domain.primitives import (
    ArmId,
    CampaignId,
    HmacKeyId,
    SafeId,
    TaskId,
    TrialId,
)
from artagon_eval_core.plugins.contracts import (
    AdapterRuntimeDeps,
    BenchmarkRequest,
    OfflineScoringRequest,
    SkillSpecBenchmarkParams,
    TelemetryExportRequest,
)
from artagon_eval_core.ports.effects import TrialTraceSummary
from artagon_eval_core.runtime.redact import SecretVault
from artagon_eval_waza.exporter import ingest_waza_outcome, outcome_to_traces
from artagon_eval_waza.exporter.outcome import build_outcome_documents
from artagon_eval_waza.plugin import create_benchmark_adapter, create_sink_adapter

if TYPE_CHECKING:
    from conftest import WazaEnv

type TraceStatus = Literal[
    "completed",
    "failed",
    "timeout",
    "quota_censored",
    "billing_violation",
    "isolation_failed",
    "cassette_miss_failed",
    "multiplexer_failed",
]
SECRET = "ghp_" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8"


def _trace(
    env: WazaEnv,
    trial: str,
    *,
    task: str = "task-a",
    arm: str = "claude-sub",
    status: TraceStatus = "completed",
    output: str = "",
    campaign: str | None = None,
) -> TrialTraceSummary:
    return TrialTraceSummary(
        trial_id=TrialId(trial),
        campaign_id=CampaignId(campaign or env.CAMPAIGN),
        arm_id=ArmId(arm),
        task_id=TaskId(task),
        harness="claude",
        status=status,
        final_output_text=Some(env.deps.scrubber.scrub(output)) if output else NOTHING,
        duration_ms=12.4,
    )


def _export_request(
    env: WazaEnv, traces: tuple[TrialTraceSummary, ...], **extra: object
) -> TelemetryExportRequest:
    payload: dict[str, object] = {
        "sink_name": "waza-outcome",
        "campaign_id": env.CAMPAIGN,
        "traces": traces,
    } | extra
    return TelemetryExportRequest.model_validate(payload)


def _key(env: WazaEnv) -> HmacKeyId:
    minted = env.ports.custody.mint_campaign_key(CampaignId(env.CAMPAIGN))
    assert isinstance(minted, Ok)
    return minted.ok


def test_export_writes_deterministic_outcome_per_arm(empty_env: WazaEnv) -> None:
    traces = (
        _trace(empty_env, "t2", arm="codex-sub", status="timeout"),
        _trace(empty_env, "t1", output="answer"),
        _trace(empty_env, "t3", task="task-b", status="failed"),
    )
    request = _export_request(
        empty_env, traces, hash_holdout_payloads=False, out_path=empty_env.run_dir
    )
    result = create_sink_adapter().export_traces(request, empty_env.deps)
    assert isinstance(result, Ok), result
    receipt = result.ok
    assert receipt.sink_name == "waza-outcome"
    assert receipt.exported_trial_count == 3
    assert receipt.holdout_payloads_hashed is False
    assert str(receipt.destination) == "[REDACTED_SECRET]"
    files = empty_env.ports.fs.files
    claude = json.loads(files[empty_env.run_dir.path / "claude-sub.waza-outcome.json"])
    codex = json.loads(files[empty_env.run_dir.path / "codex-sub.waza-outcome.json"])
    index = json.loads(files[empty_env.run_dir.path / "index.json"])
    assert index["arms"] == {
        "claude-sub": "claude-sub.waza-outcome.json",
        "codex-sub": "codex-sub.waza-outcome.json",
    }
    assert claude["schemaVersion"] == "1.0"
    assert [task["test_id"] for task in claude["tasks"]] == ["task-a", "task-b"]
    assert [task["status"] for task in claude["tasks"]] == ["passed", "failed"]
    assert claude["summary"]["pass_rate"] == 0.5
    assert claude["tasks"][0]["runs"][0]["final_output"] == "[REDACTED_SECRET]"
    assert codex["tasks"][0]["status"] == "error"
    again = build_outcome_documents(request, empty_env.deps)
    first = build_outcome_documents(request, empty_env.deps)
    assert again == first


def test_export_hashes_holdout_payloads_with_campaign_key(empty_env: WazaEnv) -> None:
    traces = (_trace(empty_env, "t1", output="final answer"),)
    request = _export_request(empty_env, traces, hmac_key_id=_key(empty_env))
    docs = build_outcome_documents(request, empty_env.deps)
    assert isinstance(docs, Ok)
    ((_, doc),) = docs.ok
    tasks = doc.get("tasks")
    assert isinstance(tasks, tuple)
    text = json.dumps(str(tasks))
    assert "hmac-sha256:" in text
    assert "final answer" not in text
    meta = doc.get("metadata")
    assert isinstance(meta, HashTrieMap)
    assert meta.get("holdout_payloads_hashed") is True


def test_export_without_hmac_key_fails_closed(empty_env: WazaEnv) -> None:
    request = _export_request(empty_env, (_trace(empty_env, "t1"),))
    result = create_sink_adapter().export_traces(request, empty_env.deps)
    assert isinstance(result, Error)
    assert isinstance(result.error, IsolationTamperError)
    assert result.error.reason_code == "holdout_split_contaminated"
    assert empty_env.ports.fs.files == {}


def test_export_rejects_cross_campaign_and_empty_traces(empty_env: WazaEnv) -> None:
    mixed = (_trace(empty_env, "t1"), _trace(empty_env, "t2", campaign="other-camp"))
    crossed = create_sink_adapter().export_traces(
        _export_request(empty_env, mixed, hash_holdout_payloads=False), empty_env.deps
    )
    assert isinstance(crossed, Error)
    assert crossed.error.reason_code == "trace_campaign_mismatch"
    empty = create_sink_adapter().export_traces(
        _export_request(empty_env, (), hash_holdout_payloads=False), empty_env.deps
    )
    assert isinstance(empty, Error)
    assert empty.error.reason_code == "empty_campaign_traces"


def test_export_in_memory_destination_is_static_literal(empty_env: WazaEnv) -> None:
    request = _export_request(empty_env, (_trace(empty_env, "t1"),), hash_holdout_payloads=False)
    result = create_sink_adapter().export_traces(request, empty_env.deps)
    assert isinstance(result, Ok)
    assert str(result.ok.destination) == "in-memory waza-outcome documents"
    assert empty_env.ports.fs.files == {}


def test_sink_rejects_foreign_sink_name(empty_env: WazaEnv) -> None:
    request = TelemetryExportRequest.model_validate(
        {"sink_name": "phoenix", "campaign_id": empty_env.CAMPAIGN, "traces": ()}
    )
    result = create_sink_adapter().export_traces(request, empty_env.deps)
    assert isinstance(result, Error)
    assert result.error.reason_code == "sink_name_mismatch"


def test_real_secret_vault_never_leaks_into_exported_bytes(empty_env: WazaEnv) -> None:
    vault = SecretVault(exact_secrets=(SECRET,))
    deps = AdapterRuntimeDeps(
        subprocess=empty_env.ports.subprocess,
        fs=empty_env.ports.fs,
        keyring=empty_env.ports.keyring,
        custody=empty_env.ports.custody,
        clock=empty_env.ports.clock,
        scrubber=vault,
    )
    trace = TrialTraceSummary(
        trial_id=TrialId("t1"),
        campaign_id=CampaignId(empty_env.CAMPAIGN),
        arm_id=ArmId("claude-sub"),
        task_id=TaskId("task-a"),
        harness="claude",
        status="completed",
        final_output_text=Some(vault.scrub(f"token {SECRET}")),
    )
    request = _export_request(
        empty_env, (trace,), hash_holdout_payloads=False, out_path=empty_env.run_dir
    )
    result = create_sink_adapter().export_traces(request, deps)
    assert isinstance(result, Ok), result
    for payload in empty_env.ports.fs.files.values():
        assert SECRET.encode() not in payload


def test_ingest_golden_sample_outcome(waza_env: WazaEnv) -> None:
    text = (waza_env.FIXTURES / "sample_outcome.json").read_text(encoding="utf-8")
    result = ingest_waza_outcome(text)
    assert isinstance(result, Ok), result
    summary = result.ok
    assert summary.schema_version == "1.0"
    assert summary.total_tests == 1
    assert summary.succeeded == 1
    assert summary.pass_rate == 1.0
    traces = outcome_to_traces(
        summary,
        campaign_id=CampaignId(waza_env.CAMPAIGN),
        arm_id=ArmId("copilot-sub"),
        harness="copilot",
        scrubber=waza_env.deps.scrubber,
    )
    assert len(traces) == 1
    assert traces[0].status == "completed"
    assert traces[0].final_output_text == Some(waza_env.deps.scrubber.scrub("x"))


@pytest.mark.parametrize(
    "payload",
    [
        "{}",
        '{"schemaVersion": "1.0"}',
        '{"schemaVersion": "1.1", "tasks": []}',
        '{"schemaVersion": "1.0", "tasks": {}}',
        '{"schemaVersion": "1.0", "tasks": [1]}',
        "[]",
        "not json",
    ],
)
def test_ingest_rejects_malformed_outcomes(payload: str) -> None:
    result = ingest_waza_outcome(payload)
    assert isinstance(result, Error)
    assert isinstance(result.error, SchemaUsageError)
    assert result.error.reason_code == "invalid_waza_outcome"


def test_export_then_ingest_round_trips_statuses(empty_env: WazaEnv) -> None:
    traces = (
        _trace(empty_env, "t1"),
        _trace(empty_env, "t2", task="task-b", status="failed"),
    )
    request = _export_request(
        empty_env, traces, hash_holdout_payloads=False, out_path=empty_env.run_dir
    )
    assert isinstance(create_sink_adapter().export_traces(request, empty_env.deps), Ok)
    raw = empty_env.ports.fs.files[empty_env.run_dir.path / "claude-sub.waza-outcome.json"]
    summary = ingest_waza_outcome(raw.decode("utf-8"))
    assert isinstance(summary, Ok), summary
    rebuilt = outcome_to_traces(
        summary.ok,
        campaign_id=CampaignId(empty_env.CAMPAIGN),
        arm_id=ArmId("claude-sub"),
        harness="claude",
        scrubber=empty_env.deps.scrubber,
    )
    assert tuple(trace.status for trace in rebuilt) == ("completed", "failed")


def test_score_offline_is_deterministic_and_predict_free(empty_env: WazaEnv) -> None:
    traces = (
        _trace(empty_env, "t1"),
        _trace(empty_env, "t2", status="failed"),
        _trace(empty_env, "t3", status="timeout"),
        _trace(empty_env, "t4"),
    )
    request = OfflineScoringRequest(
        sink_name="phoenix",
        traces=traces,
        scorer_ids=(SafeId("task_completion"), SafeId("error_free")),
        hmac_key_id=HmacKeyId(empty_env.CAMPAIGN),
    )
    first = create_sink_adapter().score_offline(request, empty_env.deps)
    second = create_sink_adapter().score_offline(request, empty_env.deps)
    assert isinstance(first, Ok)
    assert first == second
    assert first.ok.predict_fn_used is False
    assert first.ok.scored_count == 4
    assert first.ok.mean_scores["task_completion"] == 0.5
    assert first.ok.mean_scores["error_free"] == 0.75
    assert empty_env.ports.subprocess.requests == []


def test_score_offline_rejects_unknown_scorer(empty_env: WazaEnv) -> None:
    request = OfflineScoringRequest(
        sink_name="phoenix",
        traces=(),
        scorer_ids=(SafeId("llm_judge"),),
        hmac_key_id=HmacKeyId(empty_env.CAMPAIGN),
    )
    result = create_sink_adapter().score_offline(request, empty_env.deps)
    assert isinstance(result, Error)
    assert result.error.reason_code == "unknown_waza_scorer"


def test_benchmark_adapter_rejects_foreign_params(waza_env: WazaEnv) -> None:
    params = SkillSpecBenchmarkParams(
        skill_rel_dir="skills/demo", subcommand="validate", pin_config_rel="configs/pin.json"
    )
    foreign = BenchmarkRequest(
        campaign_id=CampaignId(waza_env.CAMPAIGN), run_dir=waza_env.run_dir, params=params
    )
    result = create_benchmark_adapter().run_benchmark(foreign, waza_env.deps)
    assert isinstance(result, Error)
    assert result.error.reason_code == "benchmark_params_mismatch"


def test_benchmark_adapter_routes_waza_params(waza_env: WazaEnv) -> None:
    result = create_benchmark_adapter().run_benchmark(
        waza_env.request(waza_mode="mock"), waza_env.deps
    )
    assert isinstance(result, Ok), result
    assert result.ok.plumbing_only is True
