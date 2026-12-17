"""Declarative ``kind: "policy"`` hook handler (Split A ``hook-policy/v1`` source model).

Policy rules are never projected into native harness command/http hooks by
Python. They are compiled to the ``hook-policy/v1`` JSON IR and evaluated by
the Rust ``agent-gen-hooks`` server, so every regex must stay linear-time
(RE2 / Rust ``regex`` compatible): lookaround, backreferences, atomic groups,
and conditionals are rejected at validation time.
"""

from __future__ import annotations

import re
from typing import Final, Literal

from pydantic import Field, StrictBool, field_validator, model_validator

from artagon_agent_gen.domain.base import FrozenBase
from artagon_agent_gen.domain.errors import DomainError, ExitCode, ReasonCode
from artagon_agent_gen.domain.primitives import SingleLineDescription
from artagon_agent_gen.shims.glob import validate_hook_glob_pattern

type PolicyAction = Literal["block", "ask", "allow"]
type HiddenUnicodeSeverity = Literal["critical", "warning"]

#: Group openers unsupported by linear-time engines (lookaround, atomic, conditional, named backref).
_FORBIDDEN_GROUP_PREFIXES: Final[tuple[str, ...]] = (
    "(?=",
    "(?!",
    "(?<=",
    "(?<!",
    "(?>",
    "(?(",
    "(?P=",
)
_MAX_PATTERNS: Final = 64


def _escape_is_backreference(pattern: str, idx: int) -> bool:
    """Return True if the escape starting at ``pattern[idx] == '\\'`` is a backreference."""
    nxt = pattern[idx + 1 : idx + 2]
    if nxt in {"1", "2", "3", "4", "5", "6", "7", "8", "9"}:
        return True
    return nxt == "k" and pattern[idx + 2 : idx + 3] in {"<", "{", "'"}


def _is_forbidden_group(pattern: str, idx: int, *, in_class: bool) -> bool:
    return not in_class and pattern.startswith(_FORBIDDEN_GROUP_PREFIXES, idx)


def find_nonlinear_regex_construct(pattern: str) -> str | None:
    """Return the first non-linear-time construct found outside character classes, else None."""
    idx = 0
    in_class = False
    while idx < len(pattern):
        ch = pattern[idx]
        if ch == "\\":
            if not in_class and _escape_is_backreference(pattern, idx):
                return "backreference"
            idx += 2
            continue
        if _is_forbidden_group(pattern, idx, in_class=in_class):
            return "lookaround/atomic/conditional group"
        in_class = (ch != "]") if in_class else (ch == "[")
        idx += 1
    return None


def validate_linear_regex(pattern: str) -> str:
    """Validate that a pattern compiles and uses only linear-time (RE2-compatible) syntax."""
    construct = find_nonlinear_regex_construct(pattern)
    if construct is not None:
        raise ValueError(f"Regex uses unsupported non-linear construct: {construct}")
    try:
        _ = re.compile(pattern)
    except re.error as exc:
        raise ValueError("Regex failed to compile") from exc
    return pattern


class PolicyHook(FrozenBase):
    """Declarative policy handler evaluated by the Rust hook server (zero default on kind tag)."""

    kind: Literal["policy"]
    action: PolicyAction = "block"
    reason: SingleLineDescription
    tools: tuple[SingleLineDescription, ...] = Field(default=(), max_length=_MAX_PATTERNS)
    command_regex: tuple[SingleLineDescription, ...] = Field(default=(), max_length=_MAX_PATTERNS)
    path_globs: tuple[SingleLineDescription, ...] = Field(default=(), max_length=_MAX_PATTERNS)
    prompt_regex: tuple[SingleLineDescription, ...] = Field(default=(), max_length=_MAX_PATTERNS)
    scan_secrets: StrictBool = False
    scan_hidden_unicode: StrictBool = False
    hidden_unicode_severity: HiddenUnicodeSeverity = "critical"
    status_message: SingleLineDescription | None = Field(default=None, alias="statusMessage")

    @field_validator("command_regex", "prompt_regex")
    @classmethod
    def _check_linear_regexes(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        return tuple(validate_linear_regex(item) for item in value)

    @field_validator("path_globs")
    @classmethod
    def _check_path_globs(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        return tuple(validate_hook_glob_pattern(item) for item in value)

    @model_validator(mode="after")
    def _require_predicate(self) -> PolicyHook:
        if not (
            self.tools
            or self.command_regex
            or self.path_globs
            or self.prompt_regex
            or self.scan_secrets
            or self.scan_hidden_unicode
        ):
            raise ValueError("Policy hook requires at least one predicate")
        return self


def policy_hook_not_natively_projectable() -> DomainError:
    """Fail-closed error for native emitters reached with a ``kind: policy`` handler."""
    return DomainError(
        "Policy hooks compile to hook-policy/v1 IR for agent-gen-hooks; "
        "native harness projection is unsupported",
        exit_code=ExitCode.POLICY,
        reason_code=ReasonCode.POLICY_VIOLATION,
    )


__all__ = [
    "HiddenUnicodeSeverity",
    "PolicyAction",
    "PolicyHook",
    "find_nonlinear_regex_construct",
    "policy_hook_not_natively_projectable",
    "validate_linear_regex",
]
