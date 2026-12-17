"""Zero-dependency YAML 1.2-safe event preflight over PyYAML ``BaseLoader`` events (WP6).

Rejects anchors/aliases, merge keys, multiple documents, nesting deeper than 64, explicit
tags, duplicate or non-scalar mapping keys, and the YAML 1.1 ambiguous plain-scalar classes
(``yes``/``no``/``on``/``off``/``y``/``n``, ``~``, sexagesimal, legacy octal, numeric
underscores, bare ISO dates/timestamps). Quoted and block scalars are always accepted.
Messages are static text; scalar values are never echoed. Coordinates are 1-based.
"""

from __future__ import annotations

import itertools
import re
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Final

import yaml
from yaml.events import (
    AliasEvent,
    CollectionEndEvent,
    CollectionStartEvent,
    DocumentStartEvent,
    Event,
    MappingStartEvent,
    NodeEvent,
    ScalarEvent,
)

from artagon_agent_gen.domain.errors import DomainError, ExitCode, ReasonCode
from artagon_agent_gen.domain.result import structural_details

MAX_YAML_DEPTH: Final[int] = 64
MAX_AUDIT_FINDINGS: Final[int] = 256
SYNTAX_ERROR_KIND: Final[str] = "syntax_error"

_YAML11_BOOLEANS: Final[frozenset[str]] = frozenset(
    {"y", "Y", "yes", "Yes", "YES", "n", "N", "no", "No", "NO"}
    | {"on", "On", "ON", "off", "Off", "OFF"}
)
_YAML11_PATTERNS: Final[tuple[tuple[str, re.Pattern[str]], ...]] = (
    ("yaml11_sexagesimal", re.compile(r"[-+]?[0-9]+(?::[0-5]?[0-9])+(?:\.[0-9]*)?")),
    ("yaml11_octal", re.compile(r"0[0-7]+")),
    ("yaml11_numeric_underscore", re.compile(r"[-+]?[0-9][0-9_]*_[0-9_]*(?:\.[0-9_]*)?")),
    ("yaml11_timestamp", re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}(?:[Tt ].*)?", re.DOTALL)),
)
_KEY_KINDS: Final[frozenset[str]] = frozenset({"duplicate_key", "non_scalar_key"})
_MESSAGES: Final[Mapping[str, str]] = MappingProxyType(
    {
        "alias": "YAML aliases are forbidden",
        "anchor": "YAML anchors are forbidden",
        "merge_key": "YAML merge keys are forbidden",
        "multi_document": "Multiple YAML documents are forbidden",
        "depth": "YAML nesting depth exceeds the 64-level budget",
        "tag": "Explicit YAML tags are forbidden",
        "duplicate_key": "Duplicate YAML mapping key",
        "non_scalar_key": "YAML mapping keys must be scalars",
        "yaml11_boolean": "Ambiguous YAML 1.1 boolean plain scalar; quote it or use true/false",
        "yaml11_null": "Ambiguous YAML 1.1 null plain scalar; quote it or use null",
        "yaml11_sexagesimal": "Ambiguous YAML 1.1 sexagesimal plain scalar; quote it",
        "yaml11_octal": "Ambiguous YAML 1.1 legacy octal plain scalar; quote it",
        "yaml11_numeric_underscore": "Ambiguous YAML 1.1 underscore number plain scalar; quote it",
        "yaml11_timestamp": "Ambiguous YAML 1.1 date/timestamp plain scalar; quote it",
        SYNTAX_ERROR_KIND: "Invalid YAML syntax",
    }
)


@dataclass(frozen=True, slots=True)
class YamlFinding:
    """One structural YAML preflight finding with 1-based coordinates and static message."""

    source: str
    kind: str
    line: int
    column: int

    @property
    def message(self) -> str:
        """Return the static, value-free message for this finding kind."""
        return _MESSAGES[self.kind]

    def to_dict(self) -> dict[str, object]:
        """Project the finding to a JSON-safe mapping."""
        return {
            "file": self.source,
            "kind": self.kind,
            "line": self.line,
            "column": self.column,
            "message": self.message,
        }


@dataclass(slots=True)
class _Frame:
    is_mapping: bool
    expect_key: bool = True
    keys: set[str] = field(default_factory=set[str])


def ambiguous_scalar_kind(value: str) -> str | None:
    """Return the YAML 1.1 ambiguity class of a PLAIN scalar value, or None when safe."""
    if value in _YAML11_BOOLEANS:
        return "yaml11_boolean"
    if value == "~":
        return "yaml11_null"
    if value == "<<":
        return "merge_key"
    for kind, pattern in _YAML11_PATTERNS:
        if pattern.fullmatch(value):
            return kind
    return None


class _Scanner:
    """Stateful single-pass event visitor tracking documents, depth, and mapping keys."""

    def __init__(self, source: str, line_offset: int) -> None:
        self._source = source
        self._line_offset = line_offset
        self._stack: list[_Frame] = []
        self._documents = 0

    def finding(self, kind: str, line0: int, column0: int) -> YamlFinding:
        return YamlFinding(self._source, kind, line0 + 1 + self._line_offset, column0 + 1)

    def _at(self, kind: str, ev: Event) -> YamlFinding:
        mark = ev.start_mark
        if mark is None:
            return self.finding(kind, 0, 0)
        return self.finding(kind, mark.line, mark.column)

    def visit(self, ev: Event) -> Iterator[YamlFinding]:
        if isinstance(ev, DocumentStartEvent):
            self._documents += 1
            if self._documents > 1:
                yield self._at("multi_document", ev)
        elif isinstance(ev, CollectionEndEvent):
            if self._stack:
                _ = self._stack.pop()
        elif isinstance(ev, NodeEvent):
            yield from self._visit_node(ev)

    def _visit_node(self, ev: NodeEvent) -> Iterator[YamlFinding]:
        if isinstance(ev, AliasEvent):
            yield self._at("alias", ev)
        elif ev.anchor is not None:
            yield self._at("anchor", ev)
        if isinstance(ev, ScalarEvent | CollectionStartEvent) and ev.tag is not None:
            yield self._at("tag", ev)
        yield from self._visit_key_slot(ev)
        if isinstance(ev, ScalarEvent) and ev.style is None:
            kind = ambiguous_scalar_kind(ev.value)
            if kind is not None:
                yield self._at(kind, ev)
        if isinstance(ev, CollectionStartEvent):
            self._stack.append(_Frame(is_mapping=isinstance(ev, MappingStartEvent)))
            if len(self._stack) == MAX_YAML_DEPTH + 1:
                yield self._at("depth", ev)

    def _visit_key_slot(self, ev: NodeEvent) -> Iterator[YamlFinding]:
        parent = self._stack[-1] if self._stack else None
        if parent is None or not parent.is_mapping:
            return
        is_key = parent.expect_key
        parent.expect_key = not is_key
        if not is_key:
            return
        if isinstance(ev, ScalarEvent):
            if ev.value in parent.keys:
                yield self._at("duplicate_key", ev)
            parent.keys.add(ev.value)
        elif isinstance(ev, CollectionStartEvent):
            yield self._at("non_scalar_key", ev)


def _iter_findings(raw: str, source: str, line_offset: int) -> Iterator[YamlFinding]:
    scanner = _Scanner(source, line_offset)
    try:
        for ev in yaml.parse(raw, Loader=yaml.BaseLoader):
            yield from scanner.visit(ev)
    except yaml.YAMLError as exc:
        mark = exc.problem_mark if isinstance(exc, yaml.MarkedYAMLError) else None
        if mark is None:
            yield scanner.finding(SYNTAX_ERROR_KIND, 0, 0)
        else:
            yield scanner.finding(SYNTAX_ERROR_KIND, mark.line, mark.column)


def _finding_error(finding: YamlFinding) -> DomainError:
    reason = (
        ReasonCode.SCHEMA_PARSE_ERROR
        if finding.kind in _KEY_KINDS
        else ReasonCode.VALIDATION_FAILED
    )
    return DomainError(
        finding.message,
        exit_code=ExitCode.VALIDATION,
        reason_code=reason,
        details=structural_details(file=finding.source, line=finding.line, column=finding.column),
    )


def preflight_yaml(raw: str, *, source: str, line_offset: int = 0) -> None:
    """Raise DomainError(2) on the first strict-YAML finding; defer syntax errors to the loader."""
    for finding in _iter_findings(raw, source, line_offset):
        if finding.kind != SYNTAX_ERROR_KIND:
            raise _finding_error(finding)


def audit_yaml(raw: str, source: str, *, line_offset: int = 0) -> tuple[YamlFinding, ...]:
    """Return up to MAX_AUDIT_FINDINGS strict-YAML findings (non-raising audit variant)."""
    return tuple(itertools.islice(_iter_findings(raw, source, line_offset), MAX_AUDIT_FINDINGS))


__all__ = [
    "MAX_YAML_DEPTH",
    "SYNTAX_ERROR_KIND",
    "YamlFinding",
    "ambiguous_scalar_kind",
    "audit_yaml",
    "preflight_yaml",
]
