"""Register standalone `skill-eval` workflow commands."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

import typer
from expression import Error, Ok

from artagon_eval_core.cli.app import emit_cli_result
from artagon_eval_core.domain.billing import enforce_subscription_no_metered_env
from artagon_eval_core.domain.errors import (
    EvalResult,
    MutationScope,
    parse_model,
)
from artagon_eval_core.domain.primitives import SafeId
from artagon_eval_core.domain.protocol import DraftProtocol
from artagon_eval_core.domain.types import FrozenModel
from artagon_eval_core.runtime.latch import CampaignAbortLatch, LaunchBudget
from artagon_eval_core.runtime.logging import configure_stderr_logger
from artagon_eval_core.runtime.redact import SecretVault
from artagon_eval_core.shell.custody_fs import tamper
from artagon_eval_skills.cli.cmd_lint_ext import LintRunner, register_lint_ext_commands, tier0_lint
from artagon_eval_skills.cli.workflow_hooks import WorkflowHooks, register_workflow_hooks
from artagon_eval_skills.workflows.application import (
    GateInputs,
    WorkflowServices,
    WorkflowTarget,
    execute_gate,
    load_document,
    verify_gate,
)
from artagon_eval_skills.workflows.gate import GateTarget
from artagon_eval_skills.workflows.gate_receipt import GateRecord, read_gate
from artagon_eval_skills.workflows.lanes_build import lanes_build
from artagon_eval_skills.workflows.lanes_run import lanes_run
from artagon_eval_skills.workflows.lanes_score import LaneScores, lanes_score, read_scores
from artagon_eval_skills.workflows.ntm_lab import LabExperiment, ntm_lab
from artagon_eval_skills.workflows.promote import promote
from artagon_eval_skills.workflows.purge import purge
from artagon_eval_skills.workflows.report import CampaignReport, report
from artagon_eval_skills.workflows.support import confine_run

__all__ = ["WorkflowHooks", "register_workflow_commands"]

RepoRoot = Annotated[Path, typer.Option("--repo-root")]
RunDir = Annotated[Path, typer.Option("--run-dir")]
RunnerArgv = Annotated[
    list[str] | None, typer.Option("--runner-cmd", help="Repeat once per runner argv element.")
]


def _gate_mutations(verify_only: bool, result: EvalResult[FrozenModel]) -> MutationScope:
    if verify_only:
        return "none"
    if isinstance(result, Error):
        return "campaign_artifacts" if result.error.kind == "gate_rejected" else "none"
    return "campaign_artifacts"


def _finish[T: FrozenModel](
    command: SafeId,
    result: EvalResult[T],
    vault: SecretVault,
    *,
    mutations: MutationScope = "none",
) -> None:
    code = emit_cli_result(
        command, result, logger=configure_stderr_logger(vault), mutations=mutations
    )
    raise typer.Exit(code=code)


def _read_gate_if_present(
    services: WorkflowServices, target: WorkflowTarget
) -> EvalResult[GateRecord | None]:
    confined = confine_run(services.fs, target.repo_root, target.run_dir)
    if isinstance(confined, Error):
        return Error(confined.error)
    run = confined.ok
    try:
        _ = (run.path / "gate.json").lstat()
    except FileNotFoundError:
        return Ok(None)
    except OSError:
        return Error(tamper("gate_receipt_stat_failed"))
    return services.custody_port().bind(lambda custody: read_gate(services.fs, custody, run))


def _report(
    services: WorkflowServices, target: WorkflowTarget, vault: SecretVault
) -> EvalResult[CampaignReport]:
    return (
        confine_run(services.fs, target.repo_root, target.run_dir)
        .bind(lambda run: read_scores(services.fs, run.path / "lane-scores.json"))
        .bind(
            lambda scores: _read_gate_if_present(services, target).bind(
                lambda gate: report(scores, gate, vault)
            )
        )
    )


def _register_lanes(app: typer.Typer, services: WorkflowServices) -> None:
    @app.command("lanes-build")
    def build(
        run_dir: RunDir,
        protocol: Annotated[Path, typer.Option("--protocol")],
        allow_host_pin: Annotated[bool, typer.Option("--allow-host-pin")] = False,
        repo_root: RepoRoot = Path("."),
    ) -> None:
        """Build a train and validation lane plan."""
        build_result = (
            enforce_subscription_no_metered_env(services.environment)
            .bind(lambda _: load_document(services.fs, repo_root, protocol, DraftProtocol))
            .bind(
                lambda draft: lanes_build(
                    services.fs,
                    repo_root,
                    run_dir,
                    draft,
                    env=services.environment,
                    allow_host_pin=allow_host_pin,
                )
            )
        )
        _finish(
            "lanes-build",
            build_result,
            SecretVault(),
            mutations="campaign_artifacts" if build_result.is_ok() else "none",
        )

    @app.command("lanes-run")
    def run(
        run_dir: RunDir,
        runner_cmd: RunnerArgv = None,
        max_cli_launches: Annotated[int, typer.Option("--max-cli-launches", min=1)] = 128,
        repo_root: RepoRoot = Path("."),
    ) -> None:
        """Execute the lane plan through an explicit subscription runner."""
        vault = SecretVault()
        output = lanes_run(
            services.fs,
            repo_root,
            run_dir,
            tuple(runner_cmd or ()),
            env=services.environment,
            runner=services.runner,
            scrubber=vault,
            latch=CampaignAbortLatch(),
            budget=LaunchBudget(max_cli_launches),
        )
        _finish(
            "lanes-run",
            output,
            vault,
            mutations="campaign_artifacts" if output.is_ok() else "none",
        )

    @app.command("lanes-score")
    def score(
        run_dir: RunDir,
        scores: Annotated[Path | None, typer.Option("--scores")] = None,
        repo_root: RepoRoot = Path("."),
    ) -> None:
        """Merge lane scores from a completed run or an explicit score batch."""
        if scores is None:
            output = lanes_score(services.fs, repo_root, run_dir)
        else:
            output = load_document(services.fs, repo_root, scores, LaneScores).bind(
                lambda rows: lanes_score(services.fs, repo_root, run_dir, rows)
            )
        _finish(
            "lanes-score",
            output,
            SecretVault(),
            mutations="campaign_artifacts" if output.is_ok() else "none",
        )


def _register_gate(app: typer.Typer, services: WorkflowServices) -> None:
    @app.command("gate")
    def execute(
        run_dir: RunDir,
        protocol: Annotated[Path | None, typer.Option("--protocol")] = None,
        skill: Annotated[str | None, typer.Option("--skill")] = None,
        skill_path: Annotated[str | None, typer.Option("--skill-path")] = None,
        candidate_path: Annotated[str, typer.Option("--candidate-path")] = "candidate.SKILL.md",
        runner_cmd: RunnerArgv = None,
        verify_only: Annotated[bool, typer.Option("--verify-only")] = False,
        repo_root: RepoRoot = Path("."),
    ) -> None:
        """Evaluate paired holdout cases or verify an existing signed gate outcome."""
        vault = SecretVault()
        target = WorkflowTarget(repo_root, run_dir)
        if verify_only:
            result = verify_gate(services, target)
        else:
            result = (
                enforce_subscription_no_metered_env(services.environment)
                .bind(
                    lambda _: parse_model(
                        GateTarget,
                        {
                            "skill_id": skill,
                            "skill_path": skill_path,
                            "candidate_path": candidate_path,
                        },
                    )
                )
                .bind(
                    lambda selected: execute_gate(
                        services,
                        target,
                        GateInputs(protocol, selected, tuple(runner_cmd or ())),
                        vault,
                    )
                )
            )
        _finish("gate", result, vault, mutations=_gate_mutations(verify_only, result))

    @app.command("promote")
    def stage(run_dir: RunDir, repo_root: RepoRoot = Path(".")) -> None:
        """Stage a patch from a signed accepted gate outcome."""
        result = services.custody_port().bind(
            lambda custody: promote(services.fs, custody, repo_root, run_dir)
        )
        _finish(
            "promote",
            result,
            SecretVault(),
            mutations="promotion_patch" if result.is_ok() else "none",
        )


def register_workflow_commands(
    app: typer.Typer,
    *,
    services: WorkflowServices | None = None,
    hooks: WorkflowHooks | None = None,
) -> None:
    runtime = services if services is not None else WorkflowServices()
    _register_lanes(app, runtime)
    _register_gate(app, runtime)
    register_workflow_hooks(app, hooks if hooks is not None else WorkflowHooks(), _finish)

    @app.command("report")
    def summarize(run_dir: RunDir, repo_root: RepoRoot = Path(".")) -> None:
        """Render a redacted campaign report."""
        vault = SecretVault()
        _finish("report", _report(runtime, WorkflowTarget(repo_root, run_dir), vault), vault)

    @app.command("purge")
    def remove(run_dir: RunDir, repo_root: RepoRoot = Path(".")) -> None:
        """Remove a confined skill evaluation run directory."""
        result = purge(runtime.fs, repo_root, run_dir)
        _finish(
            "purge",
            result,
            SecretVault(),
            mutations="campaign_artifacts" if result.is_ok() else "none",
        )

    @app.command("ntm-lab")
    def analyze(
        experiment: Annotated[Path, typer.Option("--experiment")],
        repo_root: RepoRoot = Path("."),
    ) -> None:
        """Analyze paired NTM lab evidence and lane health."""
        result = (
            enforce_subscription_no_metered_env(runtime.environment)
            .bind(lambda _: load_document(runtime.fs, repo_root, experiment, LabExperiment))
            .bind(lambda contract: ntm_lab(contract, env=runtime.environment))
        )
        _finish("ntm-lab", result, SecretVault())


def create_skill_eval_app(
    *,
    services: WorkflowServices | None = None,
    hooks: WorkflowHooks | None = None,
    lint_runner: LintRunner = tier0_lint,
) -> typer.Typer:
    app = typer.Typer(name="skill-eval", add_completion=False, no_args_is_help=True)
    register_workflow_commands(app, services=services, hooks=hooks)
    register_lint_ext_commands(
        app, runner=lint_runner, command_name="lint", envelope_command="skill-eval-lint"
    )
    return app
