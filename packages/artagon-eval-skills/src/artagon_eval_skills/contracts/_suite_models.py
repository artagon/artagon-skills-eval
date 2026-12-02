"""Frozen eval-v2 suite models for evals.json, trigger-evals.json, and execution-evals.json."""

from __future__ import annotations

import hashlib
from collections import Counter
from typing import Final, Literal, Self

from expression import NOTHING, Some
from pydantic import Field, model_validator

from artagon_eval_core.domain.fp import NullableOption
from artagon_eval_core.domain.primitives import (
    ContractVersion,
    NonEmptyStr,
    RelativeRepoPath,
    SafeId,
    SkillId,
    TaskSplit,
)
from artagon_eval_core.domain.types import FrozenModel
from artagon_eval_skills.contracts._assertions import ExecutionAssertionSpec
from artagon_eval_skills.contracts._common import CaseId
from artagon_eval_skills.contracts._invariants import (
    SplitRecord,
    case_digest,
    query_digest,
    task_id,
)

__all__ = [
    "CONTRACT_V1",
    "CONTRACT_V2",
    "EvalCaseV2",
    "ExecutionEvalCase",
    "ExecutionEvalSuite",
    "FixtureFile",
    "InlineFixture",
    "SkillEvalSuiteV2",
    "TriggerEvalItem",
    "TriggerEvalSuite",
    "fixture_sha256",
]

CONTRACT_V1: Final[ContractVersion] = "artagon/skill-evals/v1"
CONTRACT_V2: Final[ContractVersion] = "artagon/skill-evals/v2"


class InlineFixture(FrozenModel):
    """Inline fixture staged at a confined relative path inside the trial workspace."""

    path: RelativeRepoPath
    content: str


type FixtureFile = RelativeRepoPath | InlineFixture


def _fixture_path(entry: FixtureFile) -> str:
    return entry.path if isinstance(entry, InlineFixture) else entry


def _fixture_item(entry: FixtureFile) -> str:
    if isinstance(entry, InlineFixture):
        digest = hashlib.sha256(entry.content.encode("utf-8")).hexdigest()
        return f"{entry.path}\0inline:{digest}"
    return f"{entry}\0ref"


def fixture_sha256(files: tuple[FixtureFile, ...]) -> str:
    """Order-independent fixture descriptor digest; '' when the case has no fixtures."""
    if not files:
        return ""
    payload = "\n".join(sorted(_fixture_item(entry) for entry in files))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


class _RowFields(FrozenModel):
    split: NullableOption[TaskSplit] = NOTHING
    task_family: NullableOption[NonEmptyStr] = NOTHING
    critical: bool = False
    contract_version: NullableOption[ContractVersion] = NOTHING
    rubric_version: NullableOption[NonEmptyStr] = NOTHING


class _CaseFields(_RowFields):
    id: CaseId
    prompt: NonEmptyStr
    expected_output: NullableOption[NonEmptyStr] = NOTHING
    expectations: tuple[NonEmptyStr, ...] = Field(min_length=1)


class EvalCaseV2(_CaseFields):
    """Plan-tier behavior case; file-backed fixtures are rejected (`files` must be empty)."""

    evaluation_tier: Literal["plan"] = "plan"
    files: tuple[NonEmptyStr, ...] = Field(default=(), max_length=0)


class ExecutionEvalCase(_CaseFields):
    """Execution-tier case with confined fixtures, verifier command, and Stage-1b assertions."""

    evaluation_tier: Literal["execution"] = "execution"
    files: tuple[FixtureFile, ...] = ()
    verifier_cmd: NullableOption[NonEmptyStr] = NOTHING
    trace_assertions: tuple[ExecutionAssertionSpec, ...] = ()

    @model_validator(mode="after")
    def _unique_fixture_paths(self) -> Self:
        if _has_duplicates(tuple(_fixture_path(entry) for entry in self.files)):
            msg = "duplicate files entry"
            raise ValueError(msg)
        return self


class TriggerEvalItem(_RowFields):
    """One should/should-not trigger query."""

    id: NullableOption[SafeId] = NOTHING
    query: NonEmptyStr
    should_trigger: bool
    evaluation_tier: Literal["plan"] = "plan"


def _has_duplicates(values: tuple[str, ...]) -> bool:
    return any(count > 1 for count in Counter(values).values())


def _check_row_versions(suite: ContractVersion, rows: tuple[_RowFields, ...]) -> None:
    if any(row.contract_version not in (NOTHING, Some(suite)) for row in rows):
        msg = "mismatched row contract_version"
        raise ValueError(msg)


def _check_schema(schema_id: NullableOption[ContractVersion], suite: ContractVersion) -> None:
    if schema_id not in (NOTHING, Some(suite)):
        msg = "source schema differs from contract_version"
        raise ValueError(msg)


def _check_case_ids(skill: str, cases: tuple[_CaseFields, ...]) -> None:
    keys = tuple(task_id(skill, case.id) for case in cases)
    raw_ids = tuple(str(case.id) for case in cases)
    if _has_duplicates(keys) or _has_duplicates(raw_ids):
        msg = "duplicate case id"
        raise ValueError(msg)


def _rubric_versions(
    suite: NullableOption[NonEmptyStr], rows: tuple[_RowFields, ...]
) -> frozenset[str]:
    declared = (suite, *(row.rubric_version for row in rows))
    return frozenset(value.value for value in declared if isinstance(value, Some))


def _case_record(case: EvalCaseV2 | ExecutionEvalCase) -> SplitRecord:
    files: tuple[FixtureFile, ...] = case.files
    return SplitRecord(
        kind="case",
        split=case.split.default_value(None),
        task_family=case.task_family.default_value(None),
        digest=case_digest(case.prompt, fixture_sha256(files)),
    )


class _SuiteFields(FrozenModel):
    schema_id: NullableOption[ContractVersion] = Field(default=NOTHING, alias="schema")
    contract_version: ContractVersion = CONTRACT_V1
    rubric_version: NullableOption[NonEmptyStr] = NOTHING


class SkillEvalSuiteV2(_SuiteFields):
    """evals.json behavior suite (accepts artagon/skill-evals/v1 and v2 contracts)."""

    skill_name: SkillId
    evaluation_tier: Literal["plan"] = "plan"
    evals: tuple[EvalCaseV2, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        _check_schema(self.schema_id, self.contract_version)
        _check_row_versions(self.contract_version, self.evals)
        _check_case_ids(self.skill_name, self.evals)
        return self

    def declared_skill(self) -> str | None:
        return self.skill_name

    def rubric_versions(self) -> frozenset[str]:
        return _rubric_versions(self.rubric_version, self.evals)

    def split_records(self) -> tuple[SplitRecord, ...]:
        return tuple(_case_record(case) for case in self.evals)


class ExecutionEvalSuite(_SuiteFields):
    """execution-evals.json opt-in execution suite."""

    skill_name: SkillId
    evaluation_tier: Literal["execution"] = "execution"
    evals: tuple[ExecutionEvalCase, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        _check_schema(self.schema_id, self.contract_version)
        _check_row_versions(self.contract_version, self.evals)
        _check_case_ids(self.skill_name, self.evals)
        return self

    def declared_skill(self) -> str | None:
        return self.skill_name

    def rubric_versions(self) -> frozenset[str]:
        return _rubric_versions(self.rubric_version, self.evals)

    def split_records(self) -> tuple[SplitRecord, ...]:
        return tuple(_case_record(case) for case in self.evals)


class TriggerEvalSuite(_SuiteFields):
    """trigger-evals.json suite; the object form is always artagon/skill-evals/v2."""

    skill_name: NullableOption[SkillId] = NOTHING
    evaluation_tier: Literal["plan"] = "plan"
    triggers: tuple[TriggerEvalItem, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        _check_schema(self.schema_id, self.contract_version)
        _check_row_versions(self.contract_version, self.triggers)
        if _has_duplicates(tuple(item.query for item in self.triggers)):
            msg = "duplicate trigger query"
            raise ValueError(msg)
        return self

    def declared_skill(self) -> str | None:
        return self.skill_name.default_value(None)

    def rubric_versions(self) -> frozenset[str]:
        return _rubric_versions(self.rubric_version, self.triggers)

    def split_records(self) -> tuple[SplitRecord, ...]:
        return tuple(
            SplitRecord(
                kind="trigger",
                split=item.split.default_value(None),
                task_family=item.task_family.default_value(None),
                digest=query_digest(item.query),
            )
            for item in self.triggers
        )
