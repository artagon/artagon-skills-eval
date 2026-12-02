"""Promoted skill-eval result contract validated by the canonical schema plus strict models."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Literal, Self, TypeGuard

from expression import Error, Ok, Option, Some
from pydantic import Field, ValidationError, model_validator

from artagon_eval_core.domain.errors import EvalResult
from artagon_eval_core.domain.fp import NullableOption
from artagon_eval_core.domain.types import FrozenModel, PersistentMap
from artagon_eval_skills.contracts._common import (
    ProvenanceToken,
    has_control_chars,
    is_json_document,
    is_json_object,
    schema_error,
    validate_json_model,
)
from artagon_eval_skills.contracts._io import read_core_schema, read_json_file
from artagon_eval_skills.contracts._result_parts import (
    UNKNOWN_PROVENANCE_TOKENS,
    ArtifactRef,
    CaseResult,
    LaneCli,
    LaneKey,
    LaneRecord,
    PluginName,
)
from artagon_eval_skills.contracts.inventory import (
    RubricSpec,
    SkillEvalInventory,
    load_packaged_rubric,
)

if TYPE_CHECKING:
    from jsonschema.protocols import Validator

__all__ = [
    "ArtifactRef",
    "CaseResult",
    "LaneCli",
    "LaneRecord",
    "PromotedResultBundle",
    "SkillEvalResultRecord",
    "bundle_results",
    "load_skill_eval_result",
    "validate_skill_eval_result",
]

type ResultTier = Literal["plan", "discovery", "execution", "unknown"]


def _attribution_ok(token: Option[str]) -> bool:
    match token:
        case Some(value):
            return value.casefold() not in UNKNOWN_PROVENANCE_TOKENS
        case _:
            return False


class SkillEvalResultRecord(FrozenModel):
    """`artagon/skill-eval-result/v1` summary; metadata only, never proof of native execution."""

    schema_id: Literal["artagon/skill-eval-result/v1"] = Field(alias="schema")
    plugin: PluginName
    run_id: NullableOption[ProvenanceToken]
    source: NullableOption[ArtifactRef]
    cases: NullableOption[ArtifactRef]
    rubric_version: NullableOption[ProvenanceToken]
    adapter_version: NullableOption[ProvenanceToken]
    evaluation_tier: ResultTier
    partial: bool
    legacy: bool
    legacy_reason: NullableOption[str]
    eligible_for_scoring: bool
    lanes: PersistentMap[LaneKey, LaneRecord]
    results: PersistentMap[LaneKey, tuple[CaseResult, ...]]
    evidence_refs: tuple[ArtifactRef, ...]

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        problems = (
            self._eligibility_problem(),
            self._lane_problem(),
            self._digest_problem(),
            not self.legacy and not self._provenance_complete(),
        )
        if any(problems):
            msg = "inconsistent skill-eval result record"
            raise ValueError(msg)
        return self

    def _eligibility_problem(self) -> bool:
        blocked = self.legacy or self.partial or self.evaluation_tier != "plan"
        reason_mismatch = self.legacy != self.legacy_reason.is_some()
        return (self.eligible_for_scoring and blocked) or reason_mismatch

    def _lane_problem(self) -> bool:
        if not self.lanes or set(self.results.keys()) != set(self.lanes.keys()):
            return True
        return any(
            not rows or len({row.case_id for row in rows}) != len(rows)
            for rows in self.results.values()
        )

    def _digest_problem(self) -> bool:
        bindings: dict[str, str] = {}
        for artifact in self.all_artifacts():
            if bindings.setdefault(artifact.ref, artifact.sha256) != artifact.sha256:
                return True
        return False

    def _provenance_complete(self) -> bool:
        """Non-legacy records need known attribution, anchors, and evidence for every case."""
        return self._anchored() and self._attributed()

    def _anchored(self) -> bool:
        rows = tuple(row for table in self.results.values() for row in table)
        anchors = (self.source.is_some(), self.cases.is_some(), bool(self.evidence_refs))
        return (
            self.evaluation_tier != "unknown"
            and all(anchors)
            and all(row.evidence_refs for row in rows)
        )

    def _attributed(self) -> bool:
        tokens: list[Option[str]] = [self.run_id, self.rubric_version, self.adapter_version]
        for lane in self.lanes.values():
            tokens.extend((lane.cli.map(str), lane.requested_model, lane.observed_model))
        return all(_attribution_ok(token) for token in tokens)

    def all_artifacts(self) -> tuple[ArtifactRef, ...]:
        """Every artifact reference: summary evidence, source, cases, and per-case evidence."""
        anchors = tuple(ref.value for ref in (self.source, self.cases) if isinstance(ref, Some))
        per_case = tuple(
            ref for rows in self.results.values() for row in rows for ref in row.evidence_refs
        )
        return (*self.evidence_refs, *anchors, *per_case)


class PromotedResultBundle(FrozenModel):
    """All promoted result records of one plugin with unique non-legacy run ids."""

    plugin: PluginName
    records: tuple[SkillEvalResultRecord, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def _one_plugin(self) -> Self:
        if any(record.plugin != self.plugin for record in self.records):
            msg = "bundle mixes plugins"
            raise ValueError(msg)
        run_ids = [r.run_id.default_value("") for r in self.records if not r.legacy]
        if len(set(run_ids)) != len(run_ids):
            msg = "duplicate run_id in bundle"
            raise ValueError(msg)
        return self

    def eligible_records(self) -> tuple[SkillEvalResultRecord, ...]:
        return tuple(record for record in self.records if record.eligible_for_scoring)


def _is_schema_document(value: object) -> TypeGuard[Mapping[str, object]]:
    return is_json_object(value) and all(isinstance(key, str) for key in value)


def _compile_schema(schema: Mapping[str, object]) -> Validator:
    # Deferred: jsonschema loads its bundled metaschemas from disk when first imported.
    from jsonschema import Draft202012Validator

    return Draft202012Validator(schema)


def _schema_check(schema: object, raw: object) -> EvalResult[object]:
    if not _is_schema_document(schema):
        return Error(schema_error("result_schema_unavailable"))
    if not is_json_document(raw) or not _compile_schema(schema).is_valid(raw):
        return Error(schema_error("result_schema_validation_failed"))
    return Ok(raw)


def _check_plan_rubric(
    record: SkillEvalResultRecord, rubric: RubricSpec | None
) -> EvalResult[SkillEvalResultRecord]:
    if record.legacy or record.evaluation_tier != "plan":
        return Ok(record)
    canonical = Ok(rubric) if rubric is not None else load_packaged_rubric()
    return canonical.bind(
        lambda spec: (
            Ok(record)
            if record.rubric_version == Some(spec.version)
            else Error(schema_error("plan_rubric_version_mismatch"))
        )
    )


def _check_tier_support(
    record: SkillEvalResultRecord, inventory: SkillEvalInventory | None
) -> EvalResult[SkillEvalResultRecord]:
    tier = record.evaluation_tier
    if inventory is None or not record.eligible_for_scoring or tier == "unknown":
        return Ok(record)
    if inventory.tier_supported(tier):
        return Ok(record)
    return Error(schema_error("evaluation_tier_unsupported_for_scoring"))


def validate_skill_eval_result(
    raw: object,
    *,
    rubric: RubricSpec | None = None,
    inventory: SkillEvalInventory | None = None,
) -> EvalResult[SkillEvalResultRecord]:
    """Validate canonical schema, strict model, plan rubric version, and tier capability.

    `rubric` defaults to the packaged plan rubric (loaded lazily, only for non-legacy plan
    records); `inventory`, when given, rejects eligible records for unsupported tiers.
    """
    if has_control_chars(raw):
        return Error(schema_error("control_characters_in_result"))
    return (
        read_core_schema("skill-eval-result")
        .bind(lambda schema: _schema_check(schema, raw))
        .bind(lambda doc: validate_json_model(SkillEvalResultRecord, doc, "invalid_result"))
        .bind(lambda record: _check_plan_rubric(record, rubric))
        .bind(lambda record: _check_tier_support(record, inventory))
    )


def load_skill_eval_result(
    path: Path,
    *,
    rubric: RubricSpec | None = None,
    inventory: SkillEvalInventory | None = None,
) -> EvalResult[SkillEvalResultRecord]:
    """Read one promoted summary (artifact bytes are not fetched or re-hashed here)."""
    return read_json_file(path).bind(
        lambda raw: validate_skill_eval_result(raw, rubric=rubric, inventory=inventory)
    )


def bundle_results(
    records: tuple[SkillEvalResultRecord, ...],
) -> EvalResult[PromotedResultBundle]:
    """Group validated records of a single plugin into a PromotedResultBundle."""
    if not records:
        return Error(schema_error("empty_result_bundle"))
    try:
        return Ok(PromotedResultBundle(plugin=records[0].plugin, records=records))
    except ValidationError:
        return Error(schema_error("invalid_result_bundle"))
