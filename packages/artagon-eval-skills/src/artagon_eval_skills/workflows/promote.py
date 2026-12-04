"""Stage a verified patch without modifying the target skill."""

from __future__ import annotations

from pathlib import Path

from expression import Error

from artagon_eval_core.domain.errors import EvalResult
from artagon_eval_core.domain.outcome import GateAccepted, GateVerdict, gate_verdict_to_result
from artagon_eval_core.domain.primitives import ConfinedScratchPath, SafeId
from artagon_eval_core.domain.types import FrozenModel
from artagon_eval_core.ports.effects import FilesystemPort, HmacCustodyPort
from artagon_eval_core.runtime.patch import (
    render_unified_skill_patch,
    stage_promotion_patch,
)
from artagon_eval_core.shell.custody_fs import tamper
from artagon_eval_skills.workflows.gate import GateTarget, check_skill_target
from artagon_eval_skills.workflows.gate_receipt import GateRecord, read_gate
from artagon_eval_skills.workflows.support import confine_run, content_digest


class PromoteReceipt(FrozenModel):
    run_id: SafeId
    patch: str = "promotion.patch"
    target_mode: str = "100644"


def _stage(
    fs: FilesystemPort,
    repo_root: Path,
    run: ConfinedScratchPath,
    target: GateTarget,
    proof: GateAccepted,
    before: str,
    after: str,
) -> EvalResult[PromoteReceipt]:
    if (target.skill_id, content_digest(before), content_digest(after)) != (
        proof.skill_id,
        proof.baseline_sha256,
        proof.candidate_sha256,
    ):
        return Error(tamper("promotion_input_mismatch"))
    return (
        render_unified_skill_patch(fs, repo_root, target.skill_path, before, after)
        .bind(lambda patch: stage_promotion_patch(fs, repo_root, run, patch))
        .map(lambda _: PromoteReceipt(run_id=run.run_id))
    )


def _from_proof(
    fs: FilesystemPort,
    repo_root: Path,
    run: ConfinedScratchPath,
    target: GateTarget,
    proof: GateAccepted,
) -> EvalResult[PromoteReceipt]:
    return (
        check_skill_target(target)
        .bind(
            lambda _: fs.resolve_contained(repo_root, target.skill_path).bind(fs.read_regular_utf8)
        )
        .bind(
            lambda before: (
                fs.resolve_contained(run.path, target.candidate_path)
                .bind(fs.read_regular_utf8)
                .bind(lambda after: _stage(fs, repo_root, run, target, proof, before, after))
            )
        )
    )


def promote_verdict(
    fs: FilesystemPort,
    repo_root: Path,
    run_dir: Path,
    target: GateTarget,
    verdict: GateVerdict,
) -> EvalResult[PromoteReceipt]:
    """Stage from an in-process decision provided by a trusted gate caller."""
    return gate_verdict_to_result(verdict).bind(
        lambda proof: confine_run(fs, repo_root, run_dir).bind(
            lambda run: _from_proof(fs, repo_root, run, target, proof)
        )
    )


def _from_record(
    fs: FilesystemPort, repo_root: Path, run: ConfinedScratchPath, record: GateRecord
) -> EvalResult[PromoteReceipt]:
    return gate_verdict_to_result(record.verdict).bind(
        lambda proof: _from_proof(
            fs,
            repo_root,
            run,
            GateTarget(
                skill_id=proof.skill_id,
                skill_path=record.skill_path,
                candidate_path=record.candidate_path,
            ),
            proof,
        )
    )


def promote(
    fs: FilesystemPort, custody: HmacCustodyPort, repo_root: Path, run_dir: Path
) -> EvalResult[PromoteReceipt]:
    confined = confine_run(fs, repo_root, run_dir)
    if isinstance(confined, Error):
        return Error(confined.error)
    run = confined.ok
    with fs.exclusive_lock(run.path / ".holdout.lock") as locked:
        return locked.bind(lambda _: read_gate(fs, custody, run)).bind(
            lambda record: _from_record(fs, repo_root, run, record)
        )
