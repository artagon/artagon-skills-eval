"""eval-v2 suite parsers and explicit file loaders (pure parse boundary; no import-time I/O)."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from expression import Error, Ok

from artagon_eval_core.domain.errors import EvalResult
from artagon_eval_core.domain.primitives import ContractVersion
from artagon_eval_skills.contracts._assertions import ExecutionAssertionSpec
from artagon_eval_skills.contracts._common import (
    is_json_array,
    is_json_object,
    normalize_row_splits,
    schema_error,
    validate_json_model,
)
from artagon_eval_skills.contracts._invariants import SplitRecord, check_split_invariants
from artagon_eval_skills.contracts._io import read_json_file
from artagon_eval_skills.contracts._suite_models import (
    CONTRACT_V1,
    CONTRACT_V2,
    EvalCaseV2,
    ExecutionEvalCase,
    ExecutionEvalSuite,
    FixtureFile,
    InlineFixture,
    SkillEvalSuiteV2,
    TriggerEvalItem,
    TriggerEvalSuite,
    fixture_sha256,
)

__all__ = [
    "CONTRACT_V1",
    "CONTRACT_V2",
    "EvalCaseV2",
    "ExecutionAssertionSpec",
    "ExecutionEvalCase",
    "ExecutionEvalSuite",
    "FixtureFile",
    "InlineFixture",
    "SkillEvalSuiteV2",
    "SuiteExpectations",
    "TriggerEvalItem",
    "TriggerEvalSuite",
    "check_suite_pair",
    "fixture_sha256",
    "load_eval_suite",
    "load_execution_suite",
    "load_trigger_suite",
    "parse_eval_suite",
    "parse_execution_suite",
    "parse_trigger_suite",
]


@dataclass(frozen=True, slots=True)
class SuiteExpectations:
    """Optional caller-side bindings: the owning skill directory name and rubric version."""

    skill: str | None = None
    rubric_version: str | None = None


_NO_EXPECTATIONS = SuiteExpectations()


class _SuiteFacts(Protocol):
    @property
    def contract_version(self) -> ContractVersion: ...

    def declared_skill(self) -> str | None: ...

    def rubric_versions(self) -> frozenset[str]: ...

    def split_records(self) -> tuple[SplitRecord, ...]: ...


def _check_expectations[S: _SuiteFacts](suite: S, expect: SuiteExpectations) -> EvalResult[S]:
    declared = suite.declared_skill()
    if expect.skill is not None and declared is not None and declared != expect.skill:
        return Error(schema_error("skill_name_mismatch"))
    wanted = expect.rubric_version
    if wanted is not None and suite.rubric_versions() - {wanted}:
        return Error(schema_error("unsupported_rubric_version"))
    return Ok(suite)


def _post_checks[S: _SuiteFacts](suite: S, expect: SuiteExpectations) -> EvalResult[S]:
    return check_split_invariants(
        is_v2=suite.contract_version == CONTRACT_V2, records=suite.split_records()
    ).bind(lambda _: _check_expectations(suite, expect))


def _parse_rows[S: _SuiteFacts](
    model: Callable[[object], EvalResult[S]],
    document: object,
    rows_key: str,
    expect: SuiteExpectations,
) -> EvalResult[S]:
    return (
        normalize_row_splits(document, rows_key)
        .bind(model)
        .bind(lambda suite: _post_checks(suite, expect))
    )


def _eval_model(doc: object) -> EvalResult[SkillEvalSuiteV2]:
    return validate_json_model(SkillEvalSuiteV2, doc)


def _execution_model(doc: object) -> EvalResult[ExecutionEvalSuite]:
    return validate_json_model(ExecutionEvalSuite, doc)


def _trigger_model(doc: object) -> EvalResult[TriggerEvalSuite]:
    return validate_json_model(TriggerEvalSuite, doc)


def parse_eval_suite(
    raw: object, *, expect: SuiteExpectations = _NO_EXPECTATIONS
) -> EvalResult[SkillEvalSuiteV2]:
    """Parse evals.json; invalid split -> SplitDataError (65), shape -> SchemaUsageError (2)."""
    return _parse_rows(_eval_model, raw, "evals", expect)


def parse_execution_suite(
    raw: object, *, expect: SuiteExpectations = _NO_EXPECTATIONS
) -> EvalResult[ExecutionEvalSuite]:
    """Parse execution-evals.json with confined fixture paths and closed assertions."""
    return _parse_rows(_execution_model, _wrap_trace_assertions(raw), "evals", expect)


def _wrap_trace_assertions(raw: object) -> object:
    """Accept the legacy single-object `trace_assertions` form as a one-item list."""
    if not is_json_object(raw):
        return raw
    rows = raw.get("evals")
    if not is_json_array(rows):
        return raw
    wrapped = [
        {**row, "trace_assertions": [row["trace_assertions"]]}
        if is_json_object(row) and is_json_object(row.get("trace_assertions"))
        else row
        for row in rows
    ]
    return {**raw, "evals": wrapped}


def _declared_versions(rows: tuple[object, ...]) -> set[object]:
    return {
        row["contract_version"] for row in rows if is_json_object(row) and "contract_version" in row
    }


def _trigger_array_document(rows: tuple[object, ...]) -> dict[str, object]:
    version = CONTRACT_V2 if _declared_versions(rows) == {CONTRACT_V2} else CONTRACT_V1
    return {"contract_version": version, "triggers": list(rows)}


def _trigger_object_document(raw: dict[object, object]) -> EvalResult[object]:
    if raw.get("contract_version", CONTRACT_V2) != CONTRACT_V2:
        return Error(schema_error("trigger_object_requires_v2"))
    if "triggers" in raw and "queries" in raw:
        return Error(schema_error("ambiguous_trigger_rows"))
    rows = raw.pop("queries") if "queries" in raw else raw.pop("triggers", None)
    return Ok({**raw, "contract_version": CONTRACT_V2, "triggers": rows})


def _trigger_document(raw: object) -> EvalResult[object]:
    if is_json_array(raw):
        return Ok(_trigger_array_document(tuple(raw)))
    if is_json_object(raw):
        return _trigger_object_document(dict(raw))
    return Error(schema_error("trigger_suite_not_object_or_array"))


def parse_trigger_suite(
    raw: object, *, expect: SuiteExpectations = _NO_EXPECTATIONS
) -> EvalResult[TriggerEvalSuite]:
    """Parse trigger-evals.json in array (v1/v2 rows) or object (v2) form."""
    return _trigger_document(raw).bind(
        lambda doc: _parse_rows(_trigger_model, doc, "triggers", expect)
    )


def check_suite_pair(
    evals: SkillEvalSuiteV2 | ExecutionEvalSuite, triggers: TriggerEvalSuite
) -> EvalResult[None]:
    """Cross-file v2 checks: matching contracts plus shared task_family/split isolation."""
    if evals.contract_version != triggers.contract_version:
        return Error(schema_error("suite_contract_version_mismatch"))
    return check_split_invariants(
        is_v2=evals.contract_version == CONTRACT_V2,
        records=(*evals.split_records(), *triggers.split_records()),
    )


def _expect_for(path: Path, expect: SuiteExpectations) -> SuiteExpectations:
    if expect.skill is not None or path.parent.name != "evals":
        return expect
    return SuiteExpectations(skill=path.parent.parent.name, rubric_version=expect.rubric_version)


def load_eval_suite(
    path: Path, *, expect: SuiteExpectations = _NO_EXPECTATIONS
) -> EvalResult[SkillEvalSuiteV2]:
    """Read and parse `<skill>/evals/evals.json`, binding skill_name to the skill directory."""
    bound = _expect_for(path, expect)
    return read_json_file(path).bind(lambda raw: parse_eval_suite(raw, expect=bound))


def load_trigger_suite(
    path: Path, *, expect: SuiteExpectations = _NO_EXPECTATIONS
) -> EvalResult[TriggerEvalSuite]:
    """Read and parse `<skill>/evals/trigger-evals.json`."""
    bound = _expect_for(path, expect)
    return read_json_file(path).bind(lambda raw: parse_trigger_suite(raw, expect=bound))


def load_execution_suite(
    path: Path, *, expect: SuiteExpectations = _NO_EXPECTATIONS
) -> EvalResult[ExecutionEvalSuite]:
    """Read and parse `<skill>/evals/execution-evals.json` (fixture bytes are not read)."""
    bound = _expect_for(path, expect)
    return read_json_file(path).bind(lambda raw: parse_execution_suite(raw, expect=bound))
