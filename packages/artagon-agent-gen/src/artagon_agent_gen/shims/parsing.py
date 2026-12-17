"""Pure stdlib strict JSON unique-key parser and Markdown frontmatter splitter."""

from __future__ import annotations

import json
import math
from collections.abc import Callable
from typing import Protocol, cast


class DuplicateJsonKeyError(ValueError):
    """Raised when a JSON object contains duplicate keys at any nesting depth."""


class FrontmatterSplitError(ValueError):
    """Raised when Markdown frontmatter delimiters or line endings are invalid."""


class _JsonLoadsFn(Protocol):
    def __call__(
        self,
        s: str,
        *,
        object_pairs_hook: Callable[[list[tuple[str, object]]], dict[str, object]],
        parse_constant: Callable[[str], object],
        parse_float: Callable[[str], float],
    ) -> object: ...


def _reject_duplicate_keys(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise DuplicateJsonKeyError("Duplicate JSON object key")
        result[key] = value
    return result


def _reject_non_finite_constant(token: str) -> object:
    _ = token
    raise ValueError("Non-finite JSON numeric constant is forbidden")


def _reject_non_finite_float(token: str) -> float:
    value = float(token)
    if not math.isfinite(value):
        raise ValueError("Non-finite JSON floating-point overflow is forbidden")
    return value


def loads_json_unique_keys(raw: str) -> object:
    """Parse strict RFC 8259 JSON rejecting duplicate keys at any depth and non-finite floats."""
    loader = cast("_JsonLoadsFn", json.loads)
    return loader(
        raw,
        object_pairs_hook=_reject_duplicate_keys,
        parse_constant=_reject_non_finite_constant,
        parse_float=_reject_non_finite_float,
    )


def split_frontmatter(raw: str) -> tuple[str, str]:
    """Split LF-only Markdown with leading ``---`` YAML frontmatter into ``(yaml_text, body)``."""
    if "\r" in raw:
        raise FrontmatterSplitError("CR/CRLF line endings are forbidden in frontmatter")
    lines = raw.split("\n")
    if not lines or lines[0] != "---":
        raise FrontmatterSplitError("Missing leading YAML frontmatter delimiter")
    end_idx = next((idx for idx in range(1, len(lines)) if lines[idx] == "---"), -1)
    if end_idx == -1:
        raise FrontmatterSplitError("Unterminated YAML frontmatter delimiter")
    fm_text = "\n".join(lines[1:end_idx])
    body_text = "\n".join(lines[end_idx + 1 :]).lstrip("\n")
    return fm_text, body_text


__all__ = [
    "DuplicateJsonKeyError",
    "FrontmatterSplitError",
    "loads_json_unique_keys",
    "split_frontmatter",
]
