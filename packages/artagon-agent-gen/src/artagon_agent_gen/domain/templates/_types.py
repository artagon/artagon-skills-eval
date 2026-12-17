"""Shared constrained types, path helpers, and target normalizers for domain/templates."""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Annotated, Final, cast

from pydantic import AfterValidator, Field, StrictStr

from artagon_agent_gen.domain.harnesses.ids import HarnessId, parse_harness_id
from artagon_agent_gen.shims.paths import (
    check_no_control_or_surrogate,
    check_no_machine_local_paths,
    validate_safe_rel_path,
)

# Official SemVer 2.0.0 grammar (no lookarounds for Rust regex / JSON Schema parity).
SEMVER_SCHEMA_PATTERN: Final[str] = (
    r"^(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)"
    r"(?:-(?:0|[1-9][0-9]*|[0-9]*[A-Za-z-][0-9A-Za-z-]*)"
    r"(?:\.(?:0|[1-9][0-9]*|[0-9]*[A-Za-z-][0-9A-Za-z-]*))*)?"
    r"(?:\+[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?$"
)
SEMVER_RE: Final[re.Pattern[str]] = re.compile(
    r"\A(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)"
    r"(?:-(?:0|[1-9][0-9]*|[0-9]*[A-Za-z-][0-9A-Za-z-]*)"
    r"(?:\.(?:0|[1-9][0-9]*|[0-9]*[A-Za-z-][0-9A-Za-z-]*))*)?"
    r"(?:\+[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?\Z"
)

DOT_SLASH_SCHEMA_PATTERN: Final[str] = r"^\./"


def _validate_dot_slash_rel_path(value: str) -> str:
    _ = validate_safe_rel_path(value[2:])
    return value


type SemVerStr = Annotated[
    StrictStr,
    Field(min_length=5, max_length=128, pattern=SEMVER_SCHEMA_PATTERN),
]

type DotSlashRelPath = Annotated[
    StrictStr,
    Field(min_length=3, max_length=514, pattern=DOT_SLASH_SCHEMA_PATTERN),
    AfterValidator(_validate_dot_slash_rel_path),
]


def strip_optional_dot_slash(value: object) -> object:
    """Strip a single leading './' on relative path inputs while forbidding traversal."""
    if isinstance(value, str) and value.startswith("./"):
        rest = value[2:]
        if not rest or rest.startswith("./"):
            raise ValueError("Local relative path must point to a clean subpath under './'")
        return rest
    return value


def _parse_single_target(item: object) -> HarnessId:
    match item:
        case HarnessId() | str():
            return parse_harness_id(item)
        case _:
            raise ValueError("Target entry must be a string or HarnessId")


def normalize_harness_targets(value: object) -> object:
    """Normalize a sequence of HarnessId or alias strings and reject duplicates."""
    if not isinstance(value, (list, tuple)):
        return value
    seq = cast("Sequence[object]", value)
    out: list[HarnessId] = []
    for item in seq:
        resolved = _parse_single_target(item)
        if resolved in out:
            raise ValueError("Targets list must not contain duplicate harnesses")
        out.append(resolved)
    return tuple(out)


def validate_single_line_tokens(
    values: tuple[str, ...],
    *,
    reject_duplicates: bool = True,
) -> tuple[str, ...]:
    """Validate non-empty, single-line, machine-local-free string tokens."""
    for item in values:
        check_no_control_or_surrogate(item, allow_lf_tab=False)
        check_no_machine_local_paths(item)
        if not item.strip():
            raise ValueError("Token entry must not be empty or whitespace-only")
    if reject_duplicates and len(set(values)) != len(values):
        raise ValueError("Token sequence must not contain duplicate entries")
    return values


__all__ = [
    "DOT_SLASH_SCHEMA_PATTERN",
    "SEMVER_RE",
    "SEMVER_SCHEMA_PATTERN",
    "DotSlashRelPath",
    "SemVerStr",
    "normalize_harness_targets",
    "strip_optional_dot_slash",
    "validate_single_line_tokens",
]
