"""Canonical (RFC 8785 JCS) search receipt written 0600 inside the confined run directory."""

from __future__ import annotations

from pathlib import Path
from typing import Final

from expression import Option, Some
from rpds import HashTrieMap

from artagon_eval_core.domain.errors import EvalResult
from artagon_eval_core.domain.pareto import ParetoFrontierSnapshot
from artagon_eval_core.domain.types import JsonValue
from artagon_eval_core.plugins.contracts import OptimizerReceipt
from artagon_eval_core.ports.effects import FilesystemPort
from artagon_eval_core.runtime.jcs import jcs_bytes

__all__ = ["RECEIPT_FILENAME", "receipt_json", "write_receipt"]

RECEIPT_FILENAME: Final[str] = "candidate-bundle.json"


def _nullable[T: (str, int)](value: Option[T]) -> T | None:
    match value:
        case Some(item):
            return item
        case _:
            return None


def _snapshot_json(snapshot: ParetoFrontierSnapshot) -> JsonValue:
    fields: dict[str, JsonValue] = {
        "frontier_type": snapshot.frontier_type.value,
        "policy_kind": snapshot.policy_kind,
        "objectives": snapshot.objectives,
        "total_candidates": snapshot.total_candidates,
        "feasible_count": snapshot.feasible_count,
        "non_dominated_indices": snapshot.non_dominated_indices,
        "dominated_indices": snapshot.dominated_indices,
        "selected_index": _nullable(snapshot.selected_index),
        "tier0_filtered": snapshot.tier0_filtered,
    }
    return HashTrieMap(fields)


def receipt_json(receipt: OptimizerReceipt, snapshot: ParetoFrontierSnapshot) -> JsonValue:
    """Receipt fields plus Pareto telemetry; holds hashes and counts, never task text."""
    fields: dict[str, JsonValue] = {
        "schema_version": receipt.schema_version,
        "adapter_name": receipt.adapter_name,
        "promotion_status": receipt.promotion_status,
        "skill_id": receipt.skill_id,
        "harness": receipt.harness,
        "seed_sha256": receipt.seed_sha256,
        "candidate_sha256": _nullable(receipt.candidate_sha256),
        "candidate_patch_rel": _nullable(receipt.candidate_patch_rel),
        "launches_used": receipt.launches_used,
        "max_cli_launches": receipt.max_cli_launches,
        "train_count": receipt.train_count,
        "val_count": receipt.val_count,
        "test_quarantined_count": receipt.test_quarantined_count,
        "test_executions": receipt.test_executions,
        "os_sandbox_active": receipt.os_sandbox_active,
        "pareto": _snapshot_json(snapshot),
    }
    return HashTrieMap(fields)


def write_receipt(fs: FilesystemPort, run_dir: Path, document: JsonValue) -> EvalResult[Path]:
    return fs.resolve_contained(run_dir, RECEIPT_FILENAME).bind(
        lambda path: (
            jcs_bytes(document)
            .bind(lambda data: fs.atomic_write_0600(path, data))
            .map(lambda _: path)
        )
    )
