"""Read canonical JSON through the confined tree and normalize legacy and v2 sources."""

from __future__ import annotations

import hashlib
from pathlib import PurePath

from expression import Error
from pydantic import TypeAdapter

from artagon_eval_core.domain.primitives import (
    ContractVersion,
    SkillId,
    TaskSplit,
    parse_task_split,
)

from .filesystem import ConfinedTree
from .models import (
    V1,
    V2,
    Case,
    CaseDocument,
    CaseRow,
    Fixture,
    Metadata,
    ResolvedFixture,
    Rubric,
    Sources,
    Trigger,
    TriggerDocument,
    TriggerRow,
    TriggerRows,
)
from .rubrics import execution_rubric, plan_rubric


class SourceError(ValueError):
    """A canonical source violated the generator contract."""


class InvalidSplitSourceError(SourceError):
    """A source declares a split outside the closed split vocabulary."""


class HoldoutContaminationSourceError(SourceError):
    """A task or prompt collides across quarantined splits."""


def _metadata(row: Metadata, rubric: Rubric, version: ContractVersion) -> None:
    pairs = (
        (row.contract_version, version),
        (row.source_schema, version),
        (row.evaluation_tier, rubric.tier),
        (row.rubric_version, rubric.version),
    )
    if any(actual is not None and actual != expected for actual, expected in pairs):
        msg = "Inconsistent suite metadata"
        raise SourceError(msg)


def _split(row: CaseRow | TriggerRow, fallback: TaskSplit | None) -> TaskSplit:
    if "split" not in row.model_fields_set and fallback is not None:
        return fallback
    parsed = parse_task_split(row.split)
    if isinstance(parsed, Error):
        msg = "Invalid task split"
        raise InvalidSplitSourceError(msg)
    return parsed.ok


def _legacy_split(index: int, count: int) -> TaskSplit:
    if count >= 3 and index == count - 1:
        return "test"
    if count >= 3 and index == count - 2:
        return "val"
    return "train"


def _fixture(tree: ConfinedTree, folder: PurePath, item: str | Fixture) -> ResolvedFixture:
    fixture = Fixture(path=item) if isinstance(item, str) else item
    data: bytes | None
    if fixture.content is not None:
        data = fixture.content.encode("utf-8")
    else:
        data = tree.read_optional(folder / fixture.path)
    if data is None:
        msg = "Missing execution fixture"
        raise SourceError(msg)
    return ResolvedFixture(
        path=fixture.path, content=fixture.content, content_sha256=hashlib.sha256(data).hexdigest()
    )


def _case(
    row: CaseRow,
    rubric: Rubric,
    prefix: str,
    split: TaskSplit,
    fixtures: tuple[ResolvedFixture, ...],
) -> Case:
    suffix = f"{row.id:02d}" if isinstance(row.id, int) else row.id
    task_id = f"{prefix}-{suffix}"
    if len({item.path for item in fixtures}) != len(fixtures):
        msg = "Duplicate fixture path"
        raise SourceError(msg)
    return Case(
        task_id=task_id,
        id=row.id,
        tier=rubric.tier,
        split=split,
        task_family=row.task_family or task_id,
        critical=row.critical,
        prompt=row.prompt,
        expected_output=row.expected_output or "; ".join(row.expectations),
        expectations=row.expectations,
        files=fixtures,
        verifier_cmd=row.verifier_cmd,
        trace_assertions=row.trace_assertions,
    )


def _cases(
    tree: ConfinedTree, folder: PurePath, doc: CaseDocument, rubric: Rubric, prefix: str
) -> tuple[Case, ...]:
    version = doc.contract_version or V1
    _metadata(doc, rubric, version)
    if doc.skill_name != folder.parent.name:
        msg = "Source skill name does not match its directory"
        raise SourceError(msg)
    _check_ids(doc)
    rows: list[Case] = []
    for index, row in enumerate(doc.evals):
        _check_row(row, rubric, version)
        fallback = _legacy_split(index, len(doc.evals)) if version == V1 else None
        fixtures = tuple(_fixture(tree, folder, item) for item in row.files)
        rows.append(_case(row, rubric, prefix, _split(row, fallback), fixtures))
    return tuple(rows)


def _check_ids(doc: CaseDocument) -> None:
    if len({str(row.id) for row in doc.evals}) != len(doc.evals):
        msg = "Duplicate case ID"
        raise SourceError(msg)


def _check_row(row: CaseRow, rubric: Rubric, version: ContractVersion) -> None:
    _metadata(row, rubric, version)
    if rubric.tier == "plan" and (row.files or row.verifier_cmd or row.trace_assertions):
        msg = "Plan cases cannot declare execution files or verifiers"
        raise SourceError(msg)
    if version == V2 and not row.task_family:
        msg = "A v2 case requires a task family"
        raise SourceError(msg)


def _trigger(row: TriggerRow, version: ContractVersion) -> Trigger:
    _metadata(row, plan_rubric(), version)
    return Trigger(
        query=row.query,
        should_trigger=row.should_trigger,
        task_family=row.task_family,
        split=_split(row, "train" if version == V1 else None),
    )


def _row_version(rows: TriggerRows) -> ContractVersion:
    for row in rows:
        if row.contract_version is not None:
            return row.contract_version
    return V1


def _triggers(raw: bytes, skill: str, behavior: ContractVersion | None) -> tuple[Trigger, ...]:
    source = TypeAdapter[TriggerRows | TriggerDocument](TriggerRows | TriggerDocument)
    parsed = source.validate_json(raw)
    version: ContractVersion
    if isinstance(parsed, TriggerDocument):
        version = V2
        _metadata(parsed, plan_rubric(), version)
        if parsed.skill_name is not None and parsed.skill_name != skill:
            msg = "Trigger skill name does not match its directory"
            raise SourceError(msg)
        rows = parsed.triggers
    else:
        rows = parsed
        version = behavior or _row_version(rows)
    if behavior is not None and version != behavior:
        msg = "Trigger and behavior contract versions disagree"
        raise SourceError(msg)
    return tuple(_trigger(row, version) for row in rows)


def _case_sources(
    tree: ConfinedTree, folder: PurePath, skill: str, plan: bytes | None, execution: bytes | None
) -> tuple[tuple[Case, ...], ContractVersion | None]:
    cases: tuple[Case, ...] = ()
    version: ContractVersion | None = None
    if plan is not None:
        doc = CaseDocument.model_validate_json(plan)
        version = doc.contract_version or V1
        cases = _cases(tree, folder, doc, plan_rubric(), skill)
    if execution is not None:
        execution_doc = CaseDocument.model_validate_json(execution)
        execution_version = execution_doc.contract_version or V1
        if version is not None and execution_version != version:
            msg = "Plan and execution contract versions disagree"
            raise SourceError(msg)
        version = execution_version
        prefix = skill if plan is None else f"{skill}-exec"
        cases += _cases(tree, folder, execution_doc, execution_rubric(), prefix)
    return cases, version


def load_sources(tree: ConfinedTree, folder: PurePath, *, skill: str, project: str) -> Sources:
    plan = tree.read_optional(folder / "evals.json")
    execution = tree.read_optional(folder / "execution-evals.json")
    trigger = tree.read_optional(folder / "trigger-evals.json")
    if any(source is not None for source in (plan, execution, trigger)):
        _ = TypeAdapter[SkillId](SkillId).validate_python(skill)
    cases, version = _case_sources(tree, folder, skill, plan, execution)
    triggers = () if trigger is None else _triggers(trigger, skill, version)
    return Sources(plugin_name=project, cases=cases, triggers=triggers)
