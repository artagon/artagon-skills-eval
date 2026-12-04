"""Stage the unapplied 0600 candidate patch and the search report inside the confined run dir."""

from __future__ import annotations

from pathlib import Path
from typing import Final

from expression import Error, Ok, Option
from rpds import HashTrieMap

from artagon_eval_core.domain.errors import EvalResult
from artagon_eval_core.domain.primitives import (
    ConfinedScratchPath,
    RelativeRepoPath,
    static_redacted_literal,
)
from artagon_eval_core.domain.types import JsonValue, PersistentMap
from artagon_eval_core.plugins.contracts import OptimizerReceipt, OptimizerRequest
from artagon_eval_core.ports.filesystem import FilesystemPort
from artagon_eval_core.runtime.jcs import jcs_bytes
from artagon_eval_core.runtime.patch import render_unified_skill_patch, stage_promotion_patch
from artagon_eval_skillspec._common import tamper
from artagon_eval_skillspec.phase1_models import IntentScore

SKILL_FILE: Final = "SKILL.md"
REPORT_SCHEMA: Final = "artagon-skillspec-phase1-search/v1"


def _repo_relative(repo_root: Path, path: Path) -> EvalResult[RelativeRepoPath]:
    try:
        return Ok(path.relative_to(repo_root).as_posix())
    except ValueError:
        return Error(
            tamper(
                "staged_path_outside_repo",
                static_redacted_literal("Staged artifact path escaped the repository root"),
            )
        )


def stage_candidate_patch(
    fs: FilesystemPort,
    repo_root: Path,
    request: OptimizerRequest,
    seed_skill_md: str,
    candidate_skill_md: str,
    filename: RelativeRepoPath,
) -> EvalResult[RelativeRepoPath]:
    """Render and write the candidate diff. The source skill directory is never written."""
    target = f"{request.skill_rel_dir}/{SKILL_FILE}"
    return (
        render_unified_skill_patch(fs, repo_root, target, seed_skill_md, candidate_skill_md)
        .bind(
            lambda patch: stage_promotion_patch(
                fs, repo_root, request.run_dir, patch, filename=filename
            )
        )
        .bind(lambda path: _repo_relative(repo_root, path))
    )


def _optional(value: Option[str]) -> JsonValue:
    return value.default_value(None)


def _score_entry(score: IntentScore) -> PersistentMap[str, JsonValue]:
    entries: dict[str, JsonValue] = {
        "intent": score.intent,
        "status": score.status,
        "repeat_gains": score.repeat_gains,
        "candidate_sha256": _optional(score.candidate_sha256),
    }
    return HashTrieMap(entries)


def build_search_report(
    receipt: OptimizerReceipt,
    winning_intent: Option[str],
    pooled_net_gain: int,
    scores: tuple[IntentScore, ...],
) -> PersistentMap[str, JsonValue]:
    """Build the audit report. It holds identifiers, digests, and gains only."""
    entries: dict[str, JsonValue] = {
        "schema": REPORT_SCHEMA,
        "adapter_name": receipt.adapter_name,
        "skill_id": receipt.skill_id,
        "promotion_status": receipt.promotion_status,
        "winning_intent": _optional(winning_intent),
        "pooled_net_gain": pooled_net_gain,
        "seed_sha256": receipt.seed_sha256,
        "candidate_sha256": _optional(receipt.candidate_sha256),
        "candidate_patch_rel": _optional(receipt.candidate_patch_rel),
        "launches_used": receipt.launches_used,
        "max_cli_launches": receipt.max_cli_launches,
        "train_count": receipt.train_count,
        "val_count": receipt.val_count,
        "test_executions": receipt.test_executions,
        "intents": tuple(_score_entry(score) for score in scores),
    }
    return HashTrieMap(entries)


def write_search_report(
    fs: FilesystemPort,
    repo_root: Path,
    run_dir: ConfinedScratchPath,
    report: PersistentMap[str, JsonValue],
    filename: RelativeRepoPath,
) -> EvalResult[RelativeRepoPath]:
    """Write the canonical JSON report as a 0600 file strictly inside the scratch run dir."""

    def write(payload: bytes) -> EvalResult[Path]:
        return (
            fs.confine_scratch_dir(repo_root, run_dir.path, create=True)
            .bind(lambda confined: fs.resolve_contained(confined.path, filename))
            .bind(lambda path: fs.atomic_write_0600(path, payload + b"\n").map(lambda _: path))
        )

    return jcs_bytes(report).bind(write).bind(lambda path: _repo_relative(repo_root, path))
