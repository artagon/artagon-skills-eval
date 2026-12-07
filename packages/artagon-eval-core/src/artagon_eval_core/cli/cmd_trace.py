"""Read-only trace queries and holdout-safe exports through injected storage ports."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated, Final

import typer
from expression import Error, Ok, Some

from artagon_eval_core.cli.overlays import load_model, protocol_digest, write_private
from artagon_eval_core.cli.services import (
    CampaignDir,
    CampaignStatus,
    CliRuntimeContext,
    TraceExportOptions,
    complete,
    get_runtime_context,
    invalid,
    standalone_app,
    unavailable,
)
from artagon_eval_core.domain.errors import (
    EvalError,
    EvalResult,
    IsolationTamperError,
    NormativeExitCode,
    QuotaCensoredError,
    VerifierCassetteError,
    parse_model,
)
from artagon_eval_core.domain.primitives import (
    ArmId,
    BlockId,
    CampaignId,
    TrialId,
    static_redacted_literal,
)
from artagon_eval_core.domain.protocol import (
    FrozenManifest,
    ResolvedProtocol,
    is_confounded_billing_campaign,
)
from artagon_eval_core.domain.schedule import CampaignSchedule, ScheduleSlot, build_abba_schedule
from artagon_eval_core.domain.stats import analyze_campaign
from artagon_eval_core.domain.stats_inference import (
    CampaignAnalysis,
    CampaignAnalysisPolicy,
    TrialScoreSample,
)
from artagon_eval_core.domain.types import FrozenModel
from artagon_eval_core.plugins.contracts import TelemetryExportReceipt

_FROZEN_NAME: Final = "manifest.frozen.json"


def trace_query(
    ctx: typer.Context, campaign_dir: CampaignDir, sql: Annotated[str, typer.Option("--sql")]
) -> None:
    """Query campaign traces through a read-only database connection."""
    runtime = get_runtime_context(ctx)
    service = runtime.services.trace
    if not sql.strip() or "\0" in sql:
        complete(runtime, "trace-query", Error(invalid("invalid_sql_query")))
    if service is None:
        complete(runtime, "trace-query", Error(unavailable("trace-store")))
    complete(runtime, "trace-query", service.query_readonly_sql(campaign_dir, sql))


def holdout_hash_required() -> EvalError:
    """Exit 5: an unhashed export needs proof that the campaign holds no holdout trace."""
    return IsolationTamperError(
        reason_code="holdout_hash_required",
        message=static_redacted_literal("Holdout trace export requires --hash-holdout-payloads"),
    )


def export_campaign(
    runtime: CliRuntimeContext, options: TraceExportOptions
) -> EvalResult[TelemetryExportReceipt]:
    if not options.export_format.strip():
        return Error(invalid("invalid_export_format"))
    service = runtime.services.trace
    hashed = options.hash_holdout_payloads
    if service is None:
        return Error(unavailable("trace-exporter") if hashed else holdout_hash_required())
    holdout: EvalResult[bool] = (
        Ok(False) if hashed else service.contains_holdout(options.campaign_dir)
    )
    if isinstance(holdout, Error):
        return Error(holdout.error)
    return Error(holdout_hash_required()) if holdout.ok else service.export_traces(options)


def trace_export(
    ctx: typer.Context,
    campaign_dir: CampaignDir,
    export_format: Annotated[str, typer.Option("--format")],
    out: Annotated[Path | None, typer.Option("--out")] = None,
    endpoint: Annotated[str | None, typer.Option("--endpoint")] = None,
    arm: Annotated[str | None, typer.Option("--arm")] = None,
    require_workspaces: bool = False,
    mlflow_experiment_id: Annotated[str | None, typer.Option("--mlflow-experiment-id")] = None,
    project_name: str = "artagon-harness-eval",
    allow_unsplit_v1: bool = False,
    hash_holdout_payloads: bool = False,
    hmac_key_file: Annotated[Path | None, typer.Option("--hmac-key-file")] = None,
    allow_remote_export: bool = False,
) -> None:
    """Export redacted traces through an isolated OTLP or sink service."""
    runtime = get_runtime_context(ctx)
    options = TraceExportOptions(
        campaign_dir=campaign_dir,
        export_format=export_format,
        out=out,
        endpoint=endpoint,
        arm=arm,
        require_workspaces=require_workspaces,
        mlflow_experiment_id=mlflow_experiment_id,
        project_name=project_name,
        allow_unsplit_v1=allow_unsplit_v1,
        hash_holdout_payloads=hash_holdout_payloads,
        hmac_key_file=hmac_key_file,
        allow_remote_export=allow_remote_export,
        repo_root=runtime.target.repo_root,
    )
    result = export_campaign(runtime, options)
    wrote = out is not None and result.is_ok()
    from artagon_eval_core.cli.app import complete_cli  # lazy: `app` imports this module

    complete_cli(runtime, "trace-export", result, "campaign_artifacts" if wrote else "none")


def register_trace_commands(app: typer.Typer) -> None:
    _ = app.command("trace-query")(trace_query)
    _ = app.command("trace-export")(trace_export)


def create_trace_app() -> typer.Typer:
    return standalone_app(register_trace_commands)


def verify_manifest(manifest: FrozenManifest) -> EvalResult[FrozenManifest]:
    resolved = parse_model(ResolvedProtocol, dict(manifest.core_items(), arms=manifest.arms))
    digest = resolved.bind(protocol_digest)
    if isinstance(digest, Error):
        return Error(digest.error)
    if digest.ok != manifest.manifest_sha256:
        return Error(
            IsolationTamperError(
                reason_code="manifest_sha256_mismatch",
                message=static_redacted_literal(
                    "Frozen manifest digest does not match its payload"
                ),
            )
        )
    return Ok(manifest)


def persist_model[T: FrozenModel](value: T, path: Path | None) -> EvalResult[T]:
    if path is None:
        return Ok(value)
    data = (value.model_dump_json(indent=2) + "\n").encode()
    return write_private(path, data).map(lambda _: value)


class AnalysisSamples(FrozenModel):
    samples: tuple[TrialScoreSample, ...]


def _score_slot(
    slot: ScheduleSlot, sample: TrialScoreSample | None
) -> EvalResult[TrialScoreSample]:
    unit = Some(slot.randomization_unit_id)
    if sample is None:
        return Ok(
            TrialScoreSample(
                trial_id=TrialId(slot.trial_id),
                block_id=BlockId(slot.block_id),
                arm_id=ArmId(slot.arm_id),
                randomization_unit_id=unit,
                status="failed",
            )
        )
    if sample.block_id != slot.block_id or sample.arm_id != slot.arm_id:
        return Error(invalid("analysis_sample_slot_mismatch"))
    return Ok(
        TrialScoreSample(
            trial_id=sample.trial_id,
            block_id=sample.block_id,
            arm_id=sample.arm_id,
            randomization_unit_id=unit,
            status=sample.status,
            exit_code=sample.exit_code,
            verified_success=sample.verified_success,
            judge_score=sample.judge_score,
            cassette_miss=sample.cassette_miss,
        )
    )


def _project_scores(
    schedule: CampaignSchedule, samples: tuple[TrialScoreSample, ...]
) -> EvalResult[tuple[TrialScoreSample, ...]]:
    by_trial = {sample.trial_id: sample for sample in samples}
    if len(by_trial) != len(samples):
        return Error(invalid("analysis_sample_duplicate"))
    scores: list[TrialScoreSample] = []
    for slot in schedule.slots():
        score = _score_slot(slot, by_trial.pop(TrialId(slot.trial_id), None))
        if isinstance(score, Error):
            return Error(score.error)
        scores.append(score.ok)
    if by_trial:
        return Error(invalid("analysis_sample_unscheduled"))
    return Ok(tuple(scores))


def _analyze(
    manifest: FrozenManifest, samples: tuple[TrialScoreSample, ...]
) -> EvalResult[CampaignAnalysis]:
    scores = build_abba_schedule(manifest).bind(lambda schedule: _project_scores(schedule, samples))
    if isinstance(scores, Error):
        return Error(scores.error)
    return analyze_campaign(
        campaign_id=CampaignId(manifest.campaign_id),
        arm_ids=tuple(a.spec.arm_id for a in manifest.arms),
        seed=manifest.seed,
        samples=scores.ok,
        policy=CampaignAnalysisPolicy(
            cassette_miss_threshold=manifest.cassette_miss_threshold,
            confounded_billing_path=is_confounded_billing_campaign(manifest),
        ),
    )


def analyze(
    ctx: typer.Context,
    campaign_dir: CampaignDir,
    samples: Annotated[Path | None, typer.Option("--samples")] = None,
) -> None:
    """Calculate paired ITT, bootstrap intervals, and Holm-adjusted comparisons."""
    runtime = get_runtime_context(ctx)
    service = runtime.services.campaign
    manifest = load_model(campaign_dir / _FROZEN_NAME, FrozenManifest).bind(verify_manifest)
    result = manifest.bind(
        lambda f: (
            service.analyze_samples(campaign_dir, f)
            if samples is None and service is not None
            else load_model(samples or campaign_dir / "samples.json", AnalysisSamples).map(
                lambda data: data.samples
            )
        ).bind(lambda scores: _analyze(f, scores))
    )
    complete(
        runtime,
        "analyze",
        result.bind(lambda data: persist_model(data, campaign_dir / "summary.json")).bind(
            _analysis_verdict
        ),
    )


def _analysis_verdict(data: CampaignAnalysis) -> EvalResult[CampaignAnalysis]:
    if data.recommended_exit_code == NormativeExitCode.QUOTA_CENSORED:
        return Error(
            QuotaCensoredError(
                reason_code="quota_censored",
                message=static_redacted_literal("Too many paired blocks were quota-censored"),
            )
        )
    if data.recommended_exit_code == NormativeExitCode.VERIFIER_CASSETTE:
        return Error(
            VerifierCassetteError(
                reason_code="cassette_threshold_exceeded",
                message=static_redacted_literal("The cassette miss threshold was exceeded"),
            )
        )
    return Ok(data)


def status(ctx: typer.Context, campaign_dir: CampaignDir) -> None:
    """Read campaign progress."""
    runtime = get_runtime_context(ctx)
    service = runtime.services.campaign
    result = (
        service.status(campaign_dir)
        if service is not None
        else load_model(campaign_dir / _FROZEN_NAME, FrozenManifest)
        .bind(verify_manifest)
        .bind(build_abba_schedule)
        .map(
            lambda schedule: CampaignStatus(
                campaign_id=schedule.campaign_id,
                planned_trials=len(schedule.slots()),
                recorded_traces=None,
            )
        )
    )
    complete(runtime, "status", result)
