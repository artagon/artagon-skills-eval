"""Three-lane failure algebra: slotted Result, structured DomainError, and Fatal latch."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from enum import IntEnum, StrEnum

from artagon_agent_gen.domain.collections import (
    JsonValue,
    PersistentMap,
    pmap_empty,
    pmap_from,
    thaw_json_value,
)


# Lane 1 (legacy v2.1.0): slotted Ok/Err kept for backward compatibility only.
# New code MUST use `artagon_agent_gen.domain.result.AgentResult` (expression.Result).
@dataclass(frozen=True, slots=True)
class Ok[T]:
    """Success branch of a domain Result."""

    value: T


@dataclass(frozen=True, slots=True)
class Err[E]:
    """Failure branch of a domain Result."""

    error: E


type Result[T, E] = Ok[T] | Err[E]


@dataclass(frozen=True, slots=True, kw_only=True)
class BatchResult[T, E]:
    """Immutable partial-failure batch collection envelope."""

    succeeded: tuple[T, ...] = ()
    failed: tuple[E, ...] = ()

    @property
    def all_succeeded(self) -> bool:
        return not self.failed

    @property
    def success_count(self) -> int:
        return len(self.succeeded)

    @property
    def failure_count(self) -> int:
        return len(self.failed)


# Lane 2: Structured recoverable errors mapped once at CLI boundaries.
class ExitCode(IntEnum):
    """Unified normative CLI exit codes separating drift from crashes."""

    OK = 0
    VALIDATION = 2
    POLICY = 3
    PATH_SAFETY = 4
    IO_CONFIG = 5
    TRUST_DENIED = 6
    DRIFT = 10
    INTERNAL_ERROR = 70
    INTERRUPTED = 130


class ReasonCode(StrEnum):
    """Machine-stable reason codes for DomainError envelopes."""

    VALIDATION_FAILED = "validation_failed"
    SCHEMA_PARSE_ERROR = "schema_parse_error"
    TEMPLATE_RENDER_ERROR = "template_render_error"
    UNKNOWN_TARGET = "unknown_target"
    POLICY_VIOLATION = "policy_violation"
    PORTABLE_HOOKS_FORBIDDEN = "portable_hooks_forbidden"
    FAIL_CLOSED_UNSUPPORTED = "fail_closed_unsupported"
    LOSSY_TOOL_FILTER = "lossy_tool_filter"
    LITERAL_SECRET_FORBIDDEN = "literal_secret_forbidden"  # noqa: S105
    HOME_PATH_LEAK = "home_path_leak"
    PATH_SAFETY_VIOLATION = "path_safety_violation"
    SYMLINK_REJECTED = "symlink_rejected"
    SPECIAL_FILE_REJECTED = "special_file_rejected"
    HARDLINK_REJECTED = "hardlink_rejected"
    PATH_COLLISION = "path_collision"
    IO_CONFIG_ERROR = "io_config_error"
    JSONC_MERGE_UNSUPPORTED = "jsonc_merge_unsupported"
    TOML_OWNERSHIP_ERROR = "toml_ownership_error"
    CAS_CONFLICT = "cas_conflict"
    OVERWRITE_REFUSED = "overwrite_refused"
    TRUST_DENIED = "trust_denied"
    DSL_TRUST_REQUIRED = "dsl_trust_required"
    DSL_UNSUPPORTED = "dsl_unsupported"
    HOOK_TRUST_REQUIRED = "hook_trust_required"
    STDIO_MCP_TRUST_REQUIRED = "stdio_mcp_trust_required"
    DRIFT_DETECTED = "drift_detected"
    INTERNAL_ERROR = "internal_error"
    INTERRUPTED = "interrupted"


class DomainError(Exception):
    """Immutable structured domain error carrying exit_code, reason_code, and details."""

    def __init__(
        self,
        message: str,
        *,
        exit_code: ExitCode,
        reason_code: ReasonCode,
        details: Mapping[str, JsonValue] | None = None,
    ) -> None:
        super().__init__(message)
        if exit_code is ExitCode.OK:
            raise ValueError("DomainError exit_code cannot be ExitCode.OK")
        self._exit_code = exit_code
        self._reason_code = reason_code
        self._details: PersistentMap[str, JsonValue] = (
            pmap_empty() if details is None else pmap_from(details)
        )

    @property
    def exit_code(self) -> ExitCode:
        return self._exit_code

    @property
    def reason_code(self) -> ReasonCode:
        return self._reason_code

    @property
    def details(self) -> PersistentMap[str, JsonValue]:
        return self._details

    def to_dict(self) -> dict[str, object]:
        """Serialize error to a closed JSON-safe dictionary envelope."""
        return {
            "ok": False,
            "exit_code": int(self._exit_code),
            "reason_code": str(self._reason_code),
            "error": str(self),
            "details": thaw_json_value(self._details),
        }


# Lane 3: Fatal security/isolation invariant latch (bypasses `except Exception`).
class FatalInvariantError(BaseException):
    """Unrecoverable security or confinement breach; must never be swallowed."""


__all__ = [
    "BatchResult",
    "DomainError",
    "Err",
    "ExitCode",
    "FatalInvariantError",
    "Ok",
    "ReasonCode",
    "Result",
]
