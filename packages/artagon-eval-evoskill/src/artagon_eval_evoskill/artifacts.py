"""Publish immutable candidate patches and atomically replace the canonical receipt."""

from __future__ import annotations

from hashlib import sha256
from pathlib import Path

from expression import NOTHING, Error, Option, Some

from artagon_eval_core.domain.errors import EvalResult
from artagon_eval_core.plugins.contracts import (
    AdapterRuntimeDeps,
    OptimizerReceipt,
    OptimizerRequest,
)
from artagon_eval_core.runtime.jcs import jcs_bytes
from artagon_eval_core.runtime.latch import LaunchBudget
from artagon_eval_core.runtime.patch import render_unified_skill_patch, stage_promotion_patch
from artagon_eval_core.shell.cassette_io import parse_json_text
from artagon_eval_evoskill._common import tamper


def _digest(text: str) -> str:
    return sha256(text.encode("utf-8")).hexdigest()


def load_seed(request: OptimizerRequest, deps: AdapterRuntimeDeps, root: Path) -> EvalResult[str]:
    parts = Path(request.skill_rel_dir).parts
    if parts != ("skills", request.corpus.skill_id) and not (
        len(parts) == 4
        and parts[0] == "plugins"
        and not parts[1].startswith(".")
        and parts[2:] == ("skills", request.corpus.skill_id)
    ):
        return Error(tamper("invalid_seed_target"))
    return deps.fs.resolve_contained(root, f"{request.skill_rel_dir}/SKILL.md").bind(
        lambda path: deps.fs.read_regular_utf8(path, max_bytes=1_048_576)
    )


def _receipt(
    request: OptimizerRequest, seed: str, winner: str, budget: LaunchBudget, patch_rel: Option[str]
) -> OptimizerReceipt:
    corpus = request.corpus
    return OptimizerReceipt(
        adapter_name="evoskill",
        promotion_status="unpromoted_candidate" if patch_rel.is_some() else "no_viable_candidate",
        skill_id=corpus.skill_id,
        harness=request.harness,
        seed_sha256=_digest(seed),
        candidate_sha256=patch_rel.map(lambda _: _digest(winner)),
        candidate_patch_rel=patch_rel,
        launches_used=request.max_cli_launches - budget.remaining,
        max_cli_launches=request.max_cli_launches,
        train_count=len(corpus.train_tasks),
        val_count=len(corpus.val_tasks),
        test_quarantined_count=corpus.test_quarantined_count,
        os_sandbox_active=request.os_sandbox_active,
    )


def publish(
    request: OptimizerRequest,
    deps: AdapterRuntimeDeps,
    budget: LaunchBudget,
    seed: str,
    winner: str,
) -> EvalResult[OptimizerReceipt]:
    fs, run = deps.fs, request.run_dir
    root = run.path.parents[2]
    rel: Option[str] = NOTHING
    if seed != winner:
        staged = render_unified_skill_patch(
            fs, root, f"{request.skill_rel_dir}/SKILL.md", seed, winner
        ).bind(
            lambda patch: stage_promotion_patch(
                fs, root, run, patch, filename=f"evoskill-{_digest(patch.diff)}.patch"
            )
        )
        if isinstance(staged, Error):
            return Error(staged.error)
        rel = Some(staged.ok.relative_to(root).as_posix())
    receipt = _receipt(request, seed, winner, budget, rel)
    data = parse_json_text(receipt.model_dump_json()).bind(jcs_bytes)
    if isinstance(data, Error):
        return Error(data.error)
    return (
        fs.confine_scratch_dir(root, run.path)
        .bind(lambda directory: fs.resolve_contained(directory.path, "evoskill-receipt.json"))
        .bind(lambda path: fs.atomic_write_0600(path, data.ok))
        .map(lambda _: receipt)
    )
