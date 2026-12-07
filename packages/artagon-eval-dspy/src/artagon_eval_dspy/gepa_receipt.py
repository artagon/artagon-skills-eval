"""Build and persist the GEPA candidate receipt."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from expression import Option

from artagon_eval_core.domain.errors import EvalResult
from artagon_eval_core.domain.pareto import ParetoFrontierSnapshot, make_candidate_sha256
from artagon_eval_core.domain.primitives import NonNegInt
from artagon_eval_core.plugins.contracts import (
    AdapterRuntimeDeps,
    OptimizerReceipt,
    OptimizerRequest,
)
from artagon_eval_dspy.dspy_module import PromptProgram, SkillDocument
from artagon_eval_dspy.quarantine import QuarantinedDatasetView
from artagon_eval_dspy.receipts import receipt_json, write_receipt


def _receipt(
    request: OptimizerRequest,
    view: QuarantinedDatasetView,
    program: PromptProgram,
    winner: Option[SkillDocument],
    patch_rel: Option[str],
    launches_used: NonNegInt,
) -> OptimizerReceipt:
    return OptimizerReceipt(
        adapter_name=request.adapter_name,
        promotion_status="unpromoted_candidate" if patch_rel.is_some() else "no_viable_candidate",
        skill_id=view.skill_id,
        harness=request.harness,
        seed_sha256=make_candidate_sha256(program.seed.render()),
        candidate_sha256=winner.map(lambda doc: make_candidate_sha256(doc.render())),
        candidate_patch_rel=patch_rel,
        launches_used=launches_used,
        max_cli_launches=request.max_cli_launches,
        train_count=len(view.train),
        val_count=len(view.val),
        test_quarantined_count=view.test_quarantined_count,
        os_sandbox_active=request.os_sandbox_active,
    )


def store_receipt(
    run_dir: Path,
    request: OptimizerRequest,
    deps: AdapterRuntimeDeps,
    view: QuarantinedDatasetView,
    program: PromptProgram,
    snapshot: ParetoFrontierSnapshot,
    winner: Option[SkillDocument],
    patch_rel: Option[str],
    launches_used: Callable[[], NonNegInt],
) -> EvalResult[OptimizerReceipt]:
    receipt = _receipt(request, view, program, winner, patch_rel, launches_used())
    return write_receipt(deps.fs, run_dir, receipt_json(receipt, snapshot)).map(lambda _: receipt)
