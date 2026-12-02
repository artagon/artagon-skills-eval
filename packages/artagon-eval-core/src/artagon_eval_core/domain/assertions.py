"""Frozen eval assertion specs and their pure evaluation against pre-resolved trial evidence."""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Annotated, Final, Literal, Self, assert_never

from expression import NOTHING, Option, Some
from pydantic import Field, StringConstraints, TypeAdapter, ValidationError, model_validator

from artagon_eval_core.domain.fp import NullableOption
from artagon_eval_core.domain.primitives import (
    NonNegInt,
    RedactedStr,
    RelativeRepoPath,
    SafeId,
)
from artagon_eval_core.domain.types import FrozenModel, JsonScalar, JsonValue

JSON_PATH_PATTERN: Final[str] = r"^\$(?:\.[A-Za-z_][A-Za-z0-9_-]*|\[\d+\])*$"
MAX_REGEX_PATTERN_LENGTH: Final[int] = 2048

NonBlankText = Annotated[str, StringConstraints(min_length=1)]
RegexPattern = Annotated[str, StringConstraints(min_length=1, max_length=MAX_REGEX_PATTERN_LENGTH)]
JsonPath = Annotated[str, StringConstraints(pattern=JSON_PATH_PATTERN)]
ProcessExitCode = Annotated[int, Field(ge=0, le=255)]
AssertionKind = Literal["contains", "regex", "json_path", "exit_code", "file_exists"]
AssertionReason = Literal["matched", "not_matched", "exit_code_unavailable", "invalid_json"]

_JSON_VALUE_ADAPTER: Final[TypeAdapter[JsonValue]] = TypeAdapter(JsonValue)


class _AssertionBase(FrozenModel):
    assertion_id: SafeId
    negate: bool = False  # a negated assertion passes when the probe does not match


class ContainsAssertion(_AssertionBase):
    """The output text contains `needle`."""

    kind: Literal["contains"] = "contains"
    needle: NonBlankText
    case_sensitive: bool = True


class RegexAssertion(_AssertionBase):
    """`re.search(pattern)` finds a match in the output text."""

    kind: Literal["regex"] = "regex"
    pattern: RegexPattern
    ignore_case: bool = False
    multiline: bool = False

    @model_validator(mode="after")
    def _validate_pattern_compiles(self) -> Self:
        try:
            _ = re.compile(self.pattern)
        except re.error as err:
            msg = "RegexAssertion.pattern is not a valid regular expression"
            raise ValueError(msg) from err
        return self


class JsonPathAssertion(_AssertionBase):
    """The output text is JSON and `path` (`$.key[0].name`) exists or equals `expected`."""

    kind: Literal["json_path"] = "json_path"
    path: JsonPath
    mode: Literal["exists", "equals"] = "exists"
    expected: JsonScalar = None


class ExitCodeAssertion(_AssertionBase):
    """The subject process exit code equals `expected`."""

    kind: Literal["exit_code"] = "exit_code"
    expected: ProcessExitCode = 0


class FileExistsAssertion(_AssertionBase):
    """The workspace-relative file exists after the trial."""

    kind: Literal["file_exists"] = "file_exists"
    path: RelativeRepoPath


AssertionSpec = Annotated[
    ContainsAssertion
    | RegexAssertion
    | JsonPathAssertion
    | ExitCodeAssertion
    | FileExistsAssertion,
    Field(discriminator="kind"),
]


class AssertionEvidence(FrozenModel):
    """Pre-resolved facts of one trial; the shell lists `existing_files` (no disk access here)."""

    output_text: RedactedStr
    exit_code: NullableOption[int] = NOTHING
    existing_files: frozenset[RelativeRepoPath] = frozenset()


class AssertionVerdict(FrozenModel):
    """Result of one assertion; `reason_code` describes the probe before `negate` is applied."""

    assertion_id: SafeId
    kind: AssertionKind
    passed: bool
    reason_code: AssertionReason


class AssertionReport(FrozenModel):
    """Verdicts of one assertion set; an empty set never counts as passed (fail closed)."""

    verdicts: tuple[AssertionVerdict, ...]
    passed_count: NonNegInt
    failed_count: NonNegInt
    all_passed: bool

    @model_validator(mode="after")
    def _validate_counts(self) -> Self:
        passed = sum(1 for verdict in self.verdicts if verdict.passed)
        if (self.passed_count, self.failed_count) != (passed, len(self.verdicts) - passed):
            msg = "AssertionReport counts must match its verdicts"
            raise ValueError(msg)
        if self.all_passed != (passed > 0 and passed == len(self.verdicts)):
            msg = "AssertionReport.all_passed requires a non-empty, fully passed verdict set"
            raise ValueError(msg)
        return self


def _hit(matched: bool) -> AssertionReason:
    return "matched" if matched else "not_matched"


def _parse_json(text: str) -> Option[JsonValue]:
    try:
        return Some(_JSON_VALUE_ADAPTER.validate_json(text))
    except ValidationError:
        return NOTHING


def _segments(path: str) -> tuple[str | int, ...]:
    parts = path[1:].replace("[", ".[").split(".")[1:]
    return tuple(int(part[1:-1]) if part.startswith("[") else part for part in parts)


def _step(node: JsonValue, segment: str | int) -> Option[JsonValue]:
    if isinstance(segment, int):
        return Some(node[segment]) if isinstance(node, tuple) and segment < len(node) else NOTHING
    if isinstance(node, Mapping) and segment in node:
        return Some(node[segment])
    return NOTHING


def resolve_json_path(root: JsonValue, path: JsonPath) -> Option[JsonValue]:
    """Resolve a validated `$.key[0]` path; `Some(None)` is a present JSON null."""
    current: Option[JsonValue] = Some(root)
    for segment in _segments(path):
        current = _advance(current, segment)
    return current


def _advance(current: Option[JsonValue], segment: str | int) -> Option[JsonValue]:
    return current.bind(lambda node: _step(node, segment))


def _json_equal(actual: JsonValue, expected: JsonScalar) -> bool:
    if isinstance(expected, str):
        return isinstance(actual, str) and actual == expected
    if isinstance(expected, bool) or expected is None:
        return actual is expected
    number = isinstance(actual, (int, float)) and not isinstance(actual, bool)
    return number and actual == expected


def _probe_json(spec: JsonPathAssertion, text: str) -> AssertionReason:
    match _parse_json(text):
        case Some(document):
            found = resolve_json_path(document, spec.path)
            if spec.mode == "exists":
                return _hit(found.is_some())
            return _hit(
                found.map(lambda value: _json_equal(value, spec.expected)).default_value(False)
            )
        case _:
            return "invalid_json"


def _probe_exit_code(spec: ExitCodeAssertion, evidence: AssertionEvidence) -> AssertionReason:
    match evidence.exit_code:
        case Some(code):
            return _hit(code == spec.expected)
        case _:
            return "exit_code_unavailable"


def _probe_contains(spec: ContainsAssertion, text: str) -> AssertionReason:
    if spec.case_sensitive:
        return _hit(spec.needle in text)
    return _hit(spec.needle.casefold() in text.casefold())


def _probe_regex(spec: RegexAssertion, text: str) -> AssertionReason:
    flags = (re.IGNORECASE if spec.ignore_case else re.NOFLAG) | (
        re.MULTILINE if spec.multiline else re.NOFLAG
    )
    return _hit(re.search(spec.pattern, text, flags) is not None)


def _probe(spec: AssertionSpec, evidence: AssertionEvidence) -> AssertionReason:
    text = str(evidence.output_text)
    match spec:
        case ContainsAssertion():
            return _probe_contains(spec, text)
        case RegexAssertion():
            return _probe_regex(spec, text)
        case JsonPathAssertion():
            return _probe_json(spec, text)
        case ExitCodeAssertion():
            return _probe_exit_code(spec, evidence)
        case FileExistsAssertion():
            return _hit(spec.path in evidence.existing_files)
    assert_never(spec)


def evaluate_assertion(spec: AssertionSpec, evidence: AssertionEvidence) -> AssertionVerdict:
    """Evaluate one assertion; an indeterminate probe fails even when `negate` is set."""
    reason = _probe(spec, evidence)
    determinate = reason in ("matched", "not_matched")
    return AssertionVerdict(
        assertion_id=spec.assertion_id,
        kind=spec.kind,
        passed=determinate and ((reason == "matched") != spec.negate),
        reason_code=reason,
    )


def evaluate_assertions(
    specs: tuple[AssertionSpec, ...], evidence: AssertionEvidence
) -> AssertionReport:
    """Evaluate every assertion in order and aggregate the fail-closed report."""
    verdicts = tuple(evaluate_assertion(spec, evidence) for spec in specs)
    passed = sum(1 for verdict in verdicts if verdict.passed)
    return AssertionReport(
        verdicts=verdicts,
        passed_count=passed,
        failed_count=len(verdicts) - passed,
        all_passed=passed > 0 and passed == len(verdicts),
    )
