"""Rubric and skill-eval inventory contracts with lazy packaged-default loaders."""

from __future__ import annotations

from pathlib import Path
from typing import Final, Literal, Self

from expression import NOTHING, Option, Some
from pydantic import Field, model_validator

from artagon_eval_core.domain.errors import EvalResult
from artagon_eval_core.domain.fp import NullableOption
from artagon_eval_core.domain.primitives import (
    ContractVersion,
    NonEmptyStr,
    RelativeRepoPath,
    SafeId,
)
from artagon_eval_core.domain.types import FrozenModel, PersistentMap, empty_persistent_map
from artagon_eval_skills.contracts._common import ProvenanceToken, validate_json_model
from artagon_eval_skills.contracts._io import read_json_file, read_packaged_json

__all__ = [
    "EXECUTION_RUBRIC_RESOURCE",
    "RUBRIC_RESOURCE",
    "EvalFormatSpec",
    "EvalTier",
    "ExecutionRubricSpec",
    "RubricDimension",
    "RubricSpec",
    "SkillEvalInventory",
    "SkillInventoryEntry",
    "UnsupportedSource",
    "load_inventory",
    "load_packaged_execution_rubric",
    "load_packaged_rubric",
    "parse_execution_rubric",
    "parse_inventory",
    "parse_rubric",
]

RUBRIC_RESOURCE: Final[str] = "skill_eval_rubric.json"
EXECUTION_RUBRIC_RESOURCE: Final[str] = "skill_eval_execution_rubric.json"

type EvalTier = Literal["plan", "execution", "discovery"]


class _RubricFields(FrozenModel):
    schema_id: Literal["artagon/skill-eval-rubric/v1"] = Field(alias="schema")
    version: ProvenanceToken
    rules: tuple[NonEmptyStr, ...] = Field(min_length=1)

    def rubric_text(self, contract_version: ContractVersion) -> str:
        """Render the judge-facing rubric preamble plus one rule per line."""
        header = f"Evaluation tier: {self.tier_name()}; rubric: {self.version}; "
        return f"{header}contract: {contract_version}\n" + "\n".join(self.rules)

    def tier_name(self) -> str:
        raise NotImplementedError


class RubricSpec(_RubricFields):
    """Plan-tier rubric (`configs/skill_eval_rubric.json`)."""

    tier: Literal["plan"]
    plan_note: NonEmptyStr

    def tier_name(self) -> str:
        return self.tier


class ExecutionRubricSpec(_RubricFields):
    """Execution-tier rubric (`configs/skill_eval_execution_rubric.json`)."""

    tier: Literal["execution"]
    execution_note: NonEmptyStr

    def tier_name(self) -> str:
        return self.tier


class RubricDimension(FrozenModel):
    """Inventory capability flag for one evaluation tier (plan, execution, discovery)."""

    supported: bool
    evidence: NullableOption[NonEmptyStr] = NOTHING
    requires: NullableOption[NonEmptyStr] = NOTHING


class EvalFormatSpec(FrozenModel):
    """Registered eval source file format (`evals.json`, `trigger-evals.json`, ...)."""

    kind: Literal["behavior", "trigger", "execution"]
    reader: NonEmptyStr
    tier: EvalTier
    rubric: NullableOption[RelativeRepoPath] = NOTHING


class UnsupportedSource(FrozenModel):
    reason: NonEmptyStr


class SkillInventoryEntry(FrozenModel):
    """Adapter roster entry: the tier it evaluates and the plugins (or `*`) it covers."""

    tier: EvalTier
    plugins: tuple[NonEmptyStr, ...] = Field(min_length=1)


class SkillEvalInventory(FrozenModel):
    """`configs/skill_eval_inventory.json` contract (artagon/skill-eval-inventory/v1)."""

    schema_id: Literal["artagon/skill-eval-inventory/v1"] = Field(alias="schema")
    contract_version: ContractVersion
    accepted_contract_versions: tuple[ContractVersion, ...] = ()
    rubric: RelativeRepoPath
    formats: PersistentMap[NonEmptyStr, EvalFormatSpec]
    generated_json: tuple[NonEmptyStr, ...] = ()
    unsupported_sources: PersistentMap[NonEmptyStr, UnsupportedSource] = Field(
        default_factory=empty_persistent_map
    )
    unknown_formats: Literal["reject"] = "reject"
    tiers: PersistentMap[EvalTier, RubricDimension]
    adapters: PersistentMap[SafeId, SkillInventoryEntry] = Field(
        default_factory=empty_persistent_map
    )

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        if self.contract_version not in self.accepted_versions():
            msg = "contract_version must be listed in accepted_contract_versions"
            raise ValueError(msg)
        if len(set(self.accepted_contract_versions)) != len(self.accepted_contract_versions):
            msg = "duplicate accepted_contract_versions entry"
            raise ValueError(msg)
        if not self.formats:
            msg = "inventory formats must be non-empty"
            raise ValueError(msg)
        return self

    def accepted_versions(self) -> tuple[ContractVersion, ...]:
        """Declared accepted versions, defaulting to `(contract_version,)` when omitted."""
        return self.accepted_contract_versions or (self.contract_version,)

    def tier_supported(self, tier: EvalTier) -> bool:
        """Read the explicit capability flag; an undeclared tier is unsupported."""
        dimension = self.tiers.get(tier)
        return dimension is not None and dimension.supported

    def adapter_plugins(self, adapter: str) -> Option[tuple[str, ...]]:
        entry = self.adapters.get(adapter)
        return NOTHING if entry is None else Some(entry.plugins)


def parse_rubric(raw: object) -> EvalResult[RubricSpec]:
    return validate_json_model(RubricSpec, raw, "invalid_plan_rubric")


def parse_execution_rubric(raw: object) -> EvalResult[ExecutionRubricSpec]:
    return validate_json_model(ExecutionRubricSpec, raw, "invalid_execution_rubric")


def parse_inventory(raw: object) -> EvalResult[SkillEvalInventory]:
    return validate_json_model(SkillEvalInventory, raw, "invalid_skill_eval_inventory")


def load_packaged_rubric() -> EvalResult[RubricSpec]:
    """Lazily read the packaged plan rubric via importlib.resources."""
    return read_packaged_json(RUBRIC_RESOURCE).bind(parse_rubric)


def load_packaged_execution_rubric() -> EvalResult[ExecutionRubricSpec]:
    """Lazily read the packaged execution rubric via importlib.resources."""
    return read_packaged_json(EXECUTION_RUBRIC_RESOURCE).bind(parse_execution_rubric)


def load_inventory(path: Path) -> EvalResult[SkillEvalInventory]:
    return read_json_file(path).bind(parse_inventory)
