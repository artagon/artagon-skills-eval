"""Pure rule-gen/v2 Codex Starlark execpolicy ADTs, matchers, and renderer."""

from __future__ import annotations

import json
import re
import shlex
from collections.abc import Mapping, Sequence
from types import MappingProxyType
from typing import Annotated, Final, Literal

from pydantic import AfterValidator, BeforeValidator, Field, StrictStr, model_validator

from artagon_agent_gen.domain.base import FrozenBase
from artagon_agent_gen.domain.primitives import SingleLineDescription
from artagon_agent_gen.shims.paths import (
    check_no_control_or_surrogate,
    check_no_machine_local_paths,
)

# Draft 2020-12 / Pydantic pattern allowing snake_case and kebab-case workspace rule slugs.
RULE_SLUG_SCHEMA_PATTERN: Final[str] = r"^[a-z][a-z0-9]*(?:[-_][a-z0-9]+)*$"
RULE_SLUG_RE: Final[re.Pattern[str]] = re.compile(r"\A[a-z][a-z0-9]*(?:[-_][a-z0-9]+)*\Z")

type RuleSlug = Annotated[
    StrictStr,
    Field(min_length=1, max_length=64, pattern=RULE_SLUG_SCHEMA_PATTERN),
]
type CodexDecision = Literal["allow", "prompt", "forbidden"]

CODEX_DECISION_SEVERITY: Final[Mapping[CodexDecision, int]] = MappingProxyType(
    {
        "allow": 1,
        "prompt": 2,
        "forbidden": 3,
    }
)


_DISALLOWED_LINE_SEPARATORS: Final[tuple[str, ...]] = ("\x85", "\u2028", "\u2029")


def _reject_unicode_line_separators(value: str) -> None:
    if any(ch in value for ch in _DISALLOWED_LINE_SEPARATORS):
        raise ValueError("Unicode line/paragraph separator characters are forbidden")


def _reject_str_or_bytes_sequence(value: object) -> object:
    if type(value) in (list, tuple):
        return value
    raise ValueError("Expected a token list or tuple, not a raw scalar or mapping")


def _validate_codex_arg_token(value: str) -> str:
    check_no_control_or_surrogate(value, allow_lf_tab=False)
    _reject_unicode_line_separators(value)
    check_no_machine_local_paths(value)
    if not value.strip():
        raise ValueError("Codex argument token must not be empty or whitespace-only")
    return value


def _validate_unique_tokens(values: tuple[str, ...]) -> tuple[str, ...]:
    if len(set(values)) != len(values):
        raise ValueError("Codex pattern alternatives must not contain duplicates")
    return values


def _validate_optional_comment(value: str) -> str:
    check_no_control_or_surrogate(value, allow_lf_tab=True)
    _reject_unicode_line_separators(value)
    check_no_machine_local_paths(value)
    return value


def _validate_required_header(value: str) -> str:
    _ = _validate_optional_comment(value)
    if not value.strip():
        raise ValueError("Codex policy header must not be empty or whitespace-only")
    return value


type CodexArgToken = Annotated[
    StrictStr,
    Field(min_length=1, max_length=512),
    AfterValidator(_validate_codex_arg_token),
]
type CodexPatternAlternatives = Annotated[
    tuple[CodexArgToken, ...],
    BeforeValidator(_reject_str_or_bytes_sequence),
    Field(min_length=1),
    AfterValidator(_validate_unique_tokens),
]
type CodexPatternElement = CodexArgToken | CodexPatternAlternatives
type CodexArgvVector = Annotated[
    tuple[CodexArgToken, ...],
    BeforeValidator(_reject_str_or_bytes_sequence),
    Field(min_length=1),
]
type CodexCommentText = Annotated[
    StrictStr,
    Field(max_length=4096),
    AfterValidator(_validate_optional_comment),
]
type CodexHeaderText = Annotated[
    StrictStr,
    Field(min_length=1, max_length=4096),
    AfterValidator(_validate_required_header),
]


def _element_matches(element: CodexPatternElement, token: str) -> bool:
    if isinstance(element, str):
        return token == element
    return token in element


def matched_prefix_for_pattern(
    pattern: tuple[CodexPatternElement, ...],
    argv: Sequence[str],
) -> tuple[str, ...] | None:
    """Return the matched argv prefix when argv matches pattern, else None."""
    if len(argv) < len(pattern):
        return None
    for idx, element in enumerate(pattern):
        if not _element_matches(element, argv[idx]):
            return None
    return tuple(argv[: len(pattern)])


def matches_codex_pattern(
    pattern: tuple[CodexPatternElement, ...],
    argv: Sequence[str],
) -> bool:
    """Return True when argv starts with a prefix matching pattern."""
    return matched_prefix_for_pattern(pattern, argv) is not None


def _check_unique_vectors(
    vectors: tuple[CodexArgvVector, ...],
    label: str,
) -> frozenset[str]:
    joined_items = tuple(shlex.join(vec) for vec in vectors)
    unique = frozenset(joined_items)
    if len(unique) != len(joined_items):
        raise ValueError(f"Codex prefix_rule {label} contains duplicate command vector")
    return unique


class CodexPrefixRule(FrozenBase):
    """Typed Codex execpolicy prefix_rule with zero arbitrary Starlark passthrough."""

    comment: CodexCommentText = ""
    pattern: tuple[CodexPatternElement, ...] = Field(min_length=1)
    decision: CodexDecision
    justification: SingleLineDescription
    match: tuple[CodexArgvVector, ...] = Field(min_length=1)
    not_match: tuple[CodexArgvVector, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def _validate_vectors(self) -> CodexPrefixRule:
        match_joined = _check_unique_vectors(self.match, "match")
        not_match_joined = _check_unique_vectors(self.not_match, "not_match")
        if match_joined & not_match_joined:
            raise ValueError("Codex prefix_rule match and not_match vectors must be disjoint")
        for vec in self.match:
            if not matches_codex_pattern(self.pattern, vec):
                raise ValueError("Codex prefix_rule match vector does not match pattern")
        for vec in self.not_match:
            if matches_codex_pattern(self.pattern, vec):
                raise ValueError("Codex prefix_rule not_match vector unexpectedly matches pattern")
        return self


class CodexExecPolicyBundle(FrozenBase):
    """Frozen collection of Codex Starlark prefix_rule definitions for one .rules file."""

    slug: RuleSlug
    header: CodexHeaderText
    rules: tuple[CodexPrefixRule, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def _reject_duplicate_patterns(self) -> CodexExecPolicyBundle:
        patterns = tuple(rule.pattern for rule in self.rules)
        if len(frozenset(patterns)) != len(patterns):
            raise ValueError("CodexExecPolicyBundle must not contain duplicate rule patterns")
        return self


def combined_codex_decision(
    bundles: Sequence[CodexExecPolicyBundle],
    argv: Sequence[str],
) -> CodexDecision | None:
    """Compute the strictest combined Codex decision matching argv across bundles."""
    best: CodexDecision | None = None
    best_rank = 0
    for bundle in bundles:
        for rule in bundle.rules:
            if matches_codex_pattern(rule.pattern, argv):
                rank = CODEX_DECISION_SEVERITY[rule.decision]
                if rank > best_rank:
                    best = rule.decision
                    best_rank = rank
    return best


def _render_comment_lines(text: str) -> tuple[str, ...]:
    return tuple(f"# {raw_line}" if raw_line else "#" for raw_line in text.rstrip("\n").split("\n"))


def _render_str_literal(value: str) -> str:
    return json.dumps(value, ensure_ascii=False)


def _render_pattern_element(element: CodexPatternElement) -> str:
    if isinstance(element, str):
        return _render_str_literal(element)
    inner = ", ".join(_render_str_literal(tok) for tok in element)
    return f"[{inner}]"


def _render_vector_block(field_name: str, vectors: tuple[CodexArgvVector, ...]) -> tuple[str, ...]:
    return (
        f"    {field_name} = [",
        *(f"        {_render_str_literal(shlex.join(vec))}," for vec in vectors),
        "    ],",
    )


def _render_prefix_rule(rule: CodexPrefixRule) -> tuple[str, ...]:
    comment_lines = _render_comment_lines(rule.comment) if rule.comment.strip() else ()
    pattern_rendered = ", ".join(_render_pattern_element(el) for el in rule.pattern)
    return (
        *comment_lines,
        "prefix_rule(",
        f"    pattern = [{pattern_rendered}],",
        f"    decision = {_render_str_literal(rule.decision)},",
        f"    justification = {_render_str_literal(rule.justification)},",
        *_render_vector_block("match", rule.match),
        *_render_vector_block("not_match", rule.not_match),
        ")",
    )


def render_codex_execpolicy(bundle: CodexExecPolicyBundle) -> str:
    """Deterministically serialize a validated CodexExecPolicyBundle to Starlark."""
    sections = (
        "\n".join(_render_comment_lines(bundle.header)),
        *("\n".join(_render_prefix_rule(rule)) for rule in bundle.rules),
    )
    return "\n\n".join(sections) + "\n"


__all__ = [
    "CODEX_DECISION_SEVERITY",
    "RULE_SLUG_RE",
    "RULE_SLUG_SCHEMA_PATTERN",
    "CodexArgToken",
    "CodexArgvVector",
    "CodexCommentText",
    "CodexDecision",
    "CodexExecPolicyBundle",
    "CodexHeaderText",
    "CodexPatternAlternatives",
    "CodexPatternElement",
    "CodexPrefixRule",
    "RuleSlug",
    "combined_codex_decision",
    "matched_prefix_for_pattern",
    "matches_codex_pattern",
    "render_codex_execpolicy",
]
