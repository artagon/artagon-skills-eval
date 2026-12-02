"""Default effects and document entry points for the workflow CLI."""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from time import monotonic

from expression import Error, Ok

from artagon_eval_core.domain.billing import enforce_subscription_no_metered_env
from artagon_eval_core.domain.errors import EvalResult
from artagon_eval_core.domain.outcome import gate_verdict_to_result
from artagon_eval_core.domain.primitives import PositiveInt, SafeId, static_redacted_literal
from artagon_eval_core.domain.protocol import DraftProtocol
from artagon_eval_core.domain.types import FrozenModel
from artagon_eval_core.ports.effects import (
    FilesystemPort,
    HmacCustodyPort,
    SecretScrubberPort,
    SubprocessPort,
)
from artagon_eval_core.runtime.latch import CampaignAbortLatch, LaunchBudget
from artagon_eval_core.shell.custody_fs import PosixFilesystemPort
from artagon_eval_core.shell.custody_hmac import PosixHmacCustodyPort, default_custody_dir
from artagon_eval_core.shell.trial_subprocess import PosixSubprocessPort
from artagon_eval_skills.workflows.gate import GateTarget, gate
from artagon_eval_skills.workflows.gate_receipt import GateRecord, read_gate
from artagon_eval_skills.workflows.lanes_run import subscription_child_env
from artagon_eval_skills.workflows.runner import PairedSubprocessEvaluator
from artagon_eval_skills.workflows.support import confine_run, guard_protocol, invalid, read_model


@dataclass(frozen=True, slots=True)
class WorkflowServices:
    fs: FilesystemPort = field(default_factory=PosixFilesystemPort)
    runner: SubprocessPort = field(default_factory=PosixSubprocessPort)
    custody: HmacCustodyPort | None = None
    environment: Mapping[str, str] = field(default_factory=lambda: os.environ)

    def custody_port(self) -> EvalResult[HmacCustodyPort]:
        if self.custody is not None:
            return Ok(self.custody)
        return default_custody_dir(self.environment).map(
            lambda path: PosixHmacCustodyPort(self.fs, state_dir=path)
        )


@dataclass(frozen=True, slots=True)
class WorkflowTarget:
    repo_root: Path
    run_dir: Path


class GateSummary(FrozenModel):
    run_id: SafeId
    holdout_count: PositiveInt
    lift: float
    p_value: float


@dataclass(frozen=True, slots=True)
class GateInputs:
    protocol: Path | None
    skill: GateTarget
    argv: tuple[str, ...]


def _summary(record: GateRecord) -> EvalResult[GateSummary]:
    return gate_verdict_to_result(record.verdict).map(
        lambda proof: GateSummary(
            run_id=record.run_id,
            holdout_count=record.holdout_count,
            lift=proof.lift,
            p_value=proof.p_value,
        )
    )


def load_document[T: FrozenModel](
    fs: FilesystemPort, repo: Path, source: Path, model: type[T]
) -> EvalResult[T]:
    if source.is_absolute():
        return read_model(fs, source, model)
    return fs.resolve_contained(repo, source.as_posix()).bind(
        lambda path: read_model(fs, path, model)
    )


def _holdout(
    services: WorkflowServices,
    target: WorkflowTarget,
    inputs: GateInputs,
    skill: GateTarget,
    draft: DraftProtocol,
    scrubber: SecretScrubberPort,
) -> EvalResult[GateRecord]:
    checked = guard_protocol(services.environment, draft).bind(
        lambda _: subscription_child_env(services.environment, inputs.argv)
    )
    if isinstance(checked, Error):
        return Error(checked.error)
    confined = confine_run(services.fs, target.repo_root, target.run_dir)
    if isinstance(confined, Error):
        return Error(confined.error)
    latch = CampaignAbortLatch()
    latch.register_termination_hook(services.runner.terminate_active_groups)
    evaluator = PairedSubprocessEvaluator(
        runner=services.runner,
        scrubber=scrubber,
        argv=inputs.argv,
        cwd=confined.ok.path,
        env=checked.ok,
        deadline=monotonic() + draft.budget.max_wall_seconds,
        latch=latch,
        budget=LaunchBudget(draft.budget.max_calls.default_value(len(draft.tasks))),
    )
    return services.custody_port().bind(
        lambda custody: gate(
            services.fs,
            custody,
            target.repo_root,
            target.run_dir,
            skill,
            draft,
            env=services.environment,
            evaluate=evaluator,
        )
    )


def execute_gate(
    services: WorkflowServices,
    target: WorkflowTarget,
    inputs: GateInputs,
    scrubber: SecretScrubberPort,
) -> EvalResult[GateSummary]:
    checked = enforce_subscription_no_metered_env(services.environment)
    if isinstance(checked, Error):
        return Error(checked.error)
    protocol = inputs.protocol
    if protocol is None:
        return invalid(
            "missing_gate_inputs", static_redacted_literal("Gate needs a protocol and skill target")
        )
    return (
        load_document(services.fs, target.repo_root, protocol, DraftProtocol)
        .bind(lambda draft: _holdout(services, target, inputs, inputs.skill, draft, scrubber))
        .bind(_summary)
    )


def verify_gate(services: WorkflowServices, target: WorkflowTarget) -> EvalResult[GateSummary]:
    return (
        enforce_subscription_no_metered_env(services.environment)
        .bind(lambda _: confine_run(services.fs, target.repo_root, target.run_dir))
        .bind(
            lambda run: services.custody_port().bind(
                lambda custody: read_gate(services.fs, custody, run)
            )
        )
        .bind(_summary)
    )
