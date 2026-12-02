"""Target-repo rubric/inventory overlays over packaged defaults (fail closed on bad overlays).

An absent overlay file selects the packaged default. A present overlay file that is
unreadable, a symlink, malformed JSON, missing required fields, or carrying unknown keys
returns `Error(SchemaUsageError)` (exit 2) and never falls back to packaged defaults.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Final, Literal

from expression import NOTHING, Error, Ok, Option, Some
from rpds import HashTrieMap

from artagon_eval_core.domain.errors import EvalResult
from artagon_eval_core.domain.fp import NullableOption
from artagon_eval_core.domain.types import FrozenModel, PersistentMap
from artagon_eval_skills.contracts._common import schema_error
from artagon_eval_skills.contracts._io import read_json_file
from artagon_eval_skills.contracts.inventory import (
    EXECUTION_RUBRIC_RESOURCE,
    RUBRIC_RESOURCE,
    ExecutionRubricSpec,
    RubricSpec,
    SkillEvalInventory,
    load_packaged_execution_rubric,
    load_packaged_rubric,
    parse_execution_rubric,
    parse_inventory,
    parse_rubric,
)

__all__ = [
    "INVENTORY_RESOURCE",
    "OverlayLayer",
    "SkillRepoOverlays",
    "load_skill_repo_overlays",
]

INVENTORY_RESOURCE: Final[str] = "skill_eval_inventory.json"

type OverlayLayer = Literal["packaged", "repo_overlay"]


class SkillRepoOverlays(FrozenModel):
    """Resolved rubrics, optional inventory, and the winning layer per resource name."""

    rubric: RubricSpec
    execution_rubric: ExecutionRubricSpec
    inventory: NullableOption[SkillEvalInventory] = NOTHING
    provenance: PersistentMap[str, OverlayLayer]


def _config_root(repo_root: Path, config_dir: Path | None) -> EvalResult[Path | None]:
    root = config_dir if config_dir is not None else repo_root / "configs"
    if root.is_symlink():
        return Error(schema_error("overlay_config_dir_symlink"))
    if not root.exists():
        return Ok(None) if config_dir is None else Error(schema_error("overlay_config_dir_missing"))
    if not root.is_dir():
        return Error(schema_error("overlay_config_dir_not_directory"))
    return Ok(root)


def _overlay_document(root: Path | None, name: str) -> EvalResult[Option[object]]:
    if root is None:
        return Ok(NOTHING)
    path = root / name
    if not path.is_symlink() and not path.exists():
        return Ok(NOTHING)
    return read_json_file(path).map(Some)


def _choose[T](
    found: Option[object],
    parse: Callable[[object], EvalResult[T]],
    packaged: Callable[[], EvalResult[T]],
) -> EvalResult[tuple[T, OverlayLayer]]:
    match found:
        case Some(raw):
            return parse(raw).map(_from_overlay)
        case _:
            return packaged().map(_from_packaged)


def _from_overlay[T](value: T) -> tuple[T, OverlayLayer]:
    return value, "repo_overlay"


def _from_packaged[T](value: T) -> tuple[T, OverlayLayer]:
    return value, "packaged"


def _resolve[T](
    root: Path | None,
    name: str,
    parse: Callable[[object], EvalResult[T]],
    packaged: Callable[[], EvalResult[T]],
) -> EvalResult[tuple[T, OverlayLayer]]:
    return _overlay_document(root, name).bind(lambda found: _choose(found, parse, packaged))


def _parse_inventory_option(raw: object) -> EvalResult[Option[SkillEvalInventory]]:
    return parse_inventory(raw).map(Some)


def _no_inventory() -> EvalResult[Option[SkillEvalInventory]]:
    return Ok(NOTHING)


def _assemble(
    rubric: tuple[RubricSpec, OverlayLayer],
    execution: tuple[ExecutionRubricSpec, OverlayLayer],
    inventory: tuple[Option[SkillEvalInventory], OverlayLayer],
) -> SkillRepoOverlays:
    layers: dict[str, OverlayLayer] = {
        RUBRIC_RESOURCE: rubric[1],
        EXECUTION_RUBRIC_RESOURCE: execution[1],
        INVENTORY_RESOURCE: inventory[1],
    }
    return SkillRepoOverlays(
        rubric=rubric[0],
        execution_rubric=execution[0],
        inventory=inventory[0],
        provenance=HashTrieMap(layers),
    )


def _load_layers(root: Path | None) -> EvalResult[SkillRepoOverlays]:
    return _resolve(root, RUBRIC_RESOURCE, parse_rubric, load_packaged_rubric).bind(
        lambda rubric: _resolve(
            root, EXECUTION_RUBRIC_RESOURCE, parse_execution_rubric, load_packaged_execution_rubric
        ).bind(
            lambda execution: _resolve(
                root, INVENTORY_RESOURCE, _parse_inventory_option, _no_inventory
            ).map(lambda inventory: _assemble(rubric, execution, inventory))
        )
    )


def load_skill_repo_overlays(
    repo_root: Path, *, config_dir: Path | None = None
) -> EvalResult[SkillRepoOverlays]:
    """Resolve `<repo_root>/configs` (or explicit `config_dir`) overlays over packaged data.

    An implicit `configs/` directory may be absent; an explicit `config_dir` must exist.
    """
    return _config_root(repo_root, config_dir).bind(_load_layers)
