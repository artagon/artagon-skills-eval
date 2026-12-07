"""Tier-2 `evals/` suite hygiene for the `artagon/skill-evals/v2` contract."""

from __future__ import annotations

import re
from collections.abc import Iterator, Mapping
from typing import Final

from expression import Some

from artagon_eval_core.domain.model_spec import is_model_sentinel
from artagon_eval_core.domain.primitives import (
    RedactedStr,
    parse_task_split,
    static_redacted_literal,
)
from artagon_eval_skills.lint.models import LintFinding, LintSeverity
from artagon_eval_skills.lint.portability import EVALS_PREFIX, local_path_hits
from artagon_eval_skills.lint.scan import (
    ScannedFile,
    SkillContext,
    is_mapping,
    is_sequence,
    parse_structured,
)
from artagon_eval_skills.lint.security import secret_hit_lines, unicode_findings

type Issue = tuple[LintSeverity, str, RedactedStr]
type _Doc = Mapping[object, object]

CONTRACT_V1: Final[str] = "artagon/skill-evals/v1"
CONTRACT_V2: Final[str] = "artagon/skill-evals/v2"
SUITE_FILES: Final[tuple[str, ...]] = (
    "eval.yaml",
    "evals.json",
    "trigger_tests.yaml",
    "trigger-evals.json",
    "execution-evals.json",
)
KIMI_RE: Final[re.Pattern[str]] = re.compile(r"(?i)(?<![a-z0-9])kimi(?![a-z0-9])")
_MODEL_KEYS: Final[tuple[str, ...]] = ("model", "judge_model")
_HARNESS_KEYS: Final[tuple[str, ...]] = ("executor", "harness")
_TRIGGER_YAML_KEYS: Final[tuple[str, ...]] = (
    "should_trigger_prompts",
    "should_not_trigger_prompts",
)

_I_SHAPE: Final[Issue] = (
    "error",
    "eval-suite-invalid-shape",
    static_redacted_literal("Eval suite document has an unexpected top-level shape"),
)
_I_EMPTY: Final[Issue] = (
    "error",
    "eval-suite-empty",
    static_redacted_literal("Eval suite declares no cases"),
)
_I_CONTRACT: Final[Issue] = (
    "error",
    "eval-contract-unknown",
    static_redacted_literal("Eval suite declares an unknown contract_version"),
)
_I_SKILL: Final[Issue] = (
    "error",
    "eval-skill-name-mismatch",
    static_redacted_literal("Eval suite skill name differs from the skill directory name"),
)
_I_SPLIT: Final[Issue] = (
    "error",
    "eval-invalid-split",
    static_redacted_literal("Eval case declares an unknown split"),
)
_I_V2_FIELDS: Final[Issue] = (
    "error",
    "eval-case-missing-split",
    static_redacted_literal("v2 eval case lacks split or task_family"),
)
_I_CASE: Final[Issue] = (
    "error",
    "eval-case-invalid",
    static_redacted_literal("Eval case is not a mapping"),
)
_I_TRIGGER: Final[Issue] = (
    "error",
    "eval-trigger-row-invalid",
    static_redacted_literal("Trigger row needs a non-empty query and a boolean should_trigger"),
)
_I_MODEL: Final[Issue] = (
    "warning",
    "eval-hardcoded-model",
    static_redacted_literal("Eval suite pins a concrete model where a sentinel is expected"),
)
_I_KIMI: Final[Issue] = (
    "error",
    "eval-kimi-harness",
    static_redacted_literal("Eval suite references the removed kimi harness"),
)
_M_UNREADABLE: Final = static_redacted_literal("Eval suite is not a readable regular UTF-8 file")
_M_PARSE: Final = static_redacted_literal("Eval suite is not well-formed JSON or YAML")
_M_HIT: Final = static_redacted_literal("Secret or PII detected in eval suite; value withheld")


def _model_issues(mapping: _Doc) -> Iterator[Issue]:
    for key in _MODEL_KEYS:
        value = mapping.get(key)
        if isinstance(value, str) and not is_model_sentinel(value):
            yield _I_MODEL
    for key in _HARNESS_KEYS:
        value = mapping.get(key)
        if isinstance(value, str) and KIMI_RE.search(value) is not None:
            yield _I_KIMI


def _header_issues(doc: _Doc, skill_name: str) -> Iterator[Issue]:
    version = doc.get("contract_version")
    if version is not None and version not in (CONTRACT_V1, CONTRACT_V2):
        yield _I_CONTRACT
    for key in ("skill_name", "skill"):
        declared = doc.get(key)
        if declared is not None and declared != skill_name:
            yield _I_SKILL
    yield from _model_issues(doc)
    config = doc.get("config")
    if is_mapping(config):
        yield from _model_issues(config)


def _is_v2(doc: _Doc) -> bool:
    return doc.get("contract_version") == CONTRACT_V2


def _split_issues(case: _Doc, *, v2: bool) -> Iterator[Issue]:
    split = case.get("split")
    if split is not None and parse_task_split(split).is_error():
        yield _I_SPLIT
    if v2 and (split is None or case.get("task_family") is None):
        yield _I_V2_FIELDS


def _case_issues(case: object, *, v2: bool) -> Iterator[Issue]:
    if is_mapping(case):
        yield from _split_issues(case, v2=v2)
    else:
        yield _I_CASE


def _trigger_row_issues(row: object, *, v2: bool) -> Iterator[Issue]:
    if not is_mapping(row):
        yield _I_TRIGGER
        return
    query = row.get("query")
    if (
        not (isinstance(query, str) and query.strip())
        or type(row.get("should_trigger")) is not bool
    ):
        yield _I_TRIGGER
    yield from _split_issues(row, v2=v2)


def _check_case_suite(doc: object, skill_name: str) -> Iterator[Issue]:
    if not is_mapping(doc):
        yield _I_SHAPE
        return
    yield from _header_issues(doc, skill_name)
    cases = doc.get("evals")
    if not is_sequence(cases) or not cases:
        yield _I_EMPTY
        return
    for case in cases:
        yield from _case_issues(case, v2=_is_v2(doc))


def _trigger_rows(doc: object) -> tuple[object, bool] | None:
    if is_sequence(doc):
        return (doc, False)
    if is_mapping(doc):
        return (doc.get("triggers", doc.get("queries")), _is_v2(doc))
    return None


def _check_trigger_json(doc: object, skill_name: str) -> Iterator[Issue]:
    shaped = _trigger_rows(doc)
    if shaped is None:
        yield _I_SHAPE
        return
    if is_mapping(doc):
        yield from _header_issues(doc, skill_name)
    rows, v2 = shaped
    if not is_sequence(rows) or not rows:
        yield _I_EMPTY
        return
    for row in rows:
        yield from _trigger_row_issues(row, v2=v2)


def _check_eval_yaml(doc: object, skill_name: str) -> Iterator[Issue]:
    if not is_mapping(doc):
        yield _I_SHAPE
        return
    yield from _header_issues(doc, skill_name)
    tasks = doc.get("tasks")
    if not is_sequence(tasks) or not tasks:
        yield _I_EMPTY


def _check_trigger_yaml(doc: object, skill_name: str) -> Iterator[Issue]:
    if not is_mapping(doc):
        yield _I_SHAPE
        return
    yield from _header_issues(doc, skill_name)
    groups = tuple(doc.get(key) for key in _TRIGGER_YAML_KEYS)
    if sum(len(rows) for rows in groups if is_sequence(rows)) == 0:
        yield _I_EMPTY


def suite_issues(name: str, doc: object, skill_name: str) -> Iterator[Issue]:
    """Pure structural hygiene check of one parsed suite document."""
    match name:
        case "evals.json" | "execution-evals.json":
            return _check_case_suite(doc, skill_name)
        case "trigger-evals.json":
            return _check_trigger_json(doc, skill_name)
        case "eval.yaml":
            return _check_eval_yaml(doc, skill_name)
        case _:
            return _check_trigger_yaml(doc, skill_name)


def _file_findings(ctx: SkillContext, item: ScannedFile) -> Iterator[LintFinding]:
    if item.state != "text":
        yield ctx.finding("tier2", "error", "eval-suite-unreadable", _M_UNREADABLE, item.rel)
        return
    match parse_structured(item.rel, item.text):
        case Some(doc):
            name = item.rel.removeprefix(EVALS_PREFIX)
            for severity, rule_id, message in dict.fromkeys(
                suite_issues(name, doc, ctx.skill_dir.name)
            ):
                yield ctx.finding("tier2", severity, rule_id, message, item.rel)
        case _:
            yield ctx.finding("tier2", "error", "eval-suite-unparseable", _M_PARSE, item.rel)


def _eval_content_findings(ctx: SkillContext, item: ScannedFile) -> Iterator[LintFinding]:
    if item.state != "text":
        return
    for line_no in secret_hit_lines(item.text, ctx.scrubber):
        yield ctx.finding("tier2", "error", "eval-raw-secret", _M_HIT, item.rel, line_no)
    for finding in unicode_findings(ctx, item):
        yield ctx.finding(
            "tier2",
            finding.severity,
            finding.rule_id,
            finding.message,
            item.rel,
            finding.line.default_value(None),
        )
    for line_no, rule_id, message in local_path_hits(item.text):
        yield ctx.finding("tier2", "error", rule_id, message, item.rel, line_no)


def check_eval_suites(ctx: SkillContext) -> tuple[LintFinding, ...]:
    """Scan every text file under `evals/`, then validate known contract suite documents."""
    wanted = frozenset(f"{EVALS_PREFIX}{name}" for name in SUITE_FILES)
    return tuple(
        finding
        for item in ctx.files
        if item.rel.startswith(EVALS_PREFIX)
        for finding in (
            *_eval_content_findings(ctx, item),
            *(_file_findings(ctx, item) if item.rel in wanted else ()),
        )
    )
