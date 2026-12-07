"""Validated generator receipts and source records."""

from __future__ import annotations

from typing import Annotated, Final, Literal

from pydantic import Field, StringConstraints

from artagon_eval_core.domain.primitives import (
    ContractVersion,
    NonNegInt,
    RedactedStr,
    RelativeRepoPath,
    Sha256Hex,
    TaskSplit,
)
from artagon_eval_core.domain.types import FrozenModel
from artagon_eval_skills.contracts._assertions import ExecutionAssertionSpec

V1: Final[ContractVersion] = "artagon/skill-evals/v1"
V2: Final[ContractVersion] = "artagon/skill-evals/v2"

type Tier = Literal["plan", "execution"]
type Text = Annotated[str, StringConstraints(pattern=r"\S")]
type CaseId = (
    Annotated[int, Field(gt=0)]
    | Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]*$")]
)


class EmittedArtifact(FrozenModel):
    rel_path: RelativeRepoPath
    content_sha256: Sha256Hex
    content_bytes: NonNegInt


class DriftEntry(FrozenModel):
    rel_path: RelativeRepoPath
    kind: Literal["missing", "modified", "unexpected"]


class GenerationReceipt(FrozenModel):
    repo_root: RedactedStr
    check_only: bool
    skills_processed: NonNegInt
    files_written: tuple[RelativeRepoPath, ...]
    files_unchanged: tuple[RelativeRepoPath, ...]
    drifted: tuple[DriftEntry, ...]
    ok: bool


class Fixture(FrozenModel):
    path: RelativeRepoPath
    content: str | None = None


class ResolvedFixture(Fixture):
    content_sha256: Sha256Hex


class Metadata(FrozenModel):
    contract_version: ContractVersion | None = None
    source_schema: ContractVersion | None = Field(None, alias="schema")
    evaluation_tier: Tier | None = None
    rubric_version: str | None = None


class CaseRow(Metadata):
    id: CaseId
    split: str | None = None
    task_family: Text | None = None
    critical: bool = False
    prompt: Text
    expected_output: Text | None = None
    expectations: Annotated[tuple[Text, ...], Field(min_length=1)]
    files: tuple[RelativeRepoPath | Fixture, ...] = ()
    verifier_cmd: Text | None = None
    trace_assertions: tuple[ExecutionAssertionSpec, ...] = ()


class CaseDocument(Metadata):
    skill_name: str
    evals: Annotated[tuple[CaseRow, ...], Field(min_length=1)]


class TriggerRow(Metadata):
    id: CaseId | None = None
    query: Text
    should_trigger: bool
    split: str | None = None
    task_family: Text | None = None
    critical: bool = False


type TriggerRows = Annotated[tuple[TriggerRow, ...], Field(min_length=1)]


class TriggerDocument(Metadata):
    skill_name: str | None = None
    triggers: TriggerRows = Field(validation_alias="queries")


class Case(FrozenModel):
    task_id: str
    id: CaseId
    tier: Tier
    split: TaskSplit
    task_family: str
    critical: bool
    prompt: str
    expected_output: str
    expectations: tuple[str, ...]
    files: tuple[ResolvedFixture, ...]
    verifier_cmd: Text | None = None
    trace_assertions: tuple[ExecutionAssertionSpec, ...] = ()


class Trigger(FrozenModel):
    query: str
    should_trigger: bool
    split: TaskSplit
    task_family: str | None = None


class Rubric(FrozenModel):
    version: str
    tier: Tier
    rules: tuple[str, ...]
    note: str


class Sources(FrozenModel):
    plugin_name: str
    cases: tuple[Case, ...]
    triggers: tuple[Trigger, ...]
