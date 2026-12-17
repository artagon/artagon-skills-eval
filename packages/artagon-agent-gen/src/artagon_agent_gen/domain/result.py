"""Expression-backed railway Result algebra and DomainError boundary helpers.

``AgentResult[T]`` is the canonical return type for every fallible ``ports``
method and every new ``v3`` module. Legacy ``raise DomainError`` emitters are
bridged with :func:`capture`; the CLI boundary re-raises with
:func:`unwrap_or_raise` so exit/reason codes and the 6-key envelope stay intact.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from typing import Final

from expression import Error, Ok, Result

from artagon_agent_gen.domain.collections import JsonValue
from artagon_agent_gen.domain.errors import DomainError, ExitCode, ReasonCode

type AgentResult[T] = Result[T, DomainError]

#: Closed allowlist of non-secret structural coordinates permitted in ``details``.
STRUCTURAL_DETAIL_KEYS: Final[frozenset[str]] = frozenset(
    {"file", "line", "column", "field_path", "undeclared_vars"}
)


def ok[T](value: T) -> AgentResult[T]:
    """Wrap a success value in the AgentResult railway."""
    return Ok(value)


def fail[T](
    message: str,
    *,
    exit_code: ExitCode,
    reason_code: ReasonCode,
    details: Mapping[str, JsonValue] | None = None,
) -> AgentResult[T]:
    """Build a failed AgentResult carrying a structured DomainError."""
    return Error(
        DomainError(message, exit_code=exit_code, reason_code=reason_code, details=details)
    )


def capture[T](thunk: Callable[[], T]) -> AgentResult[T]:
    """Bridge a legacy raising emitter into the railway (only DomainError is captured)."""
    try:
        return Ok(thunk())
    except DomainError as err:
        return Error(err)


def unwrap_or_raise[T](result: AgentResult[T]) -> T:
    """Return the success value or re-raise the DomainError at a CLI/legacy boundary."""
    match result:
        case Ok(ok=value):
            return value
        case Error(error=err):
            raise err


def collect[T](results: Iterable[AgentResult[T]]) -> AgentResult[tuple[T, ...]]:
    """Short-circuit a sequence of results into one result of a tuple (first error wins)."""
    values: list[T] = []
    for item in results:
        match item:
            case Ok(ok=value):
                values.append(value)
            case Error(error=err):
                return Error(err)
    return Ok(tuple(values))


def structural_details(
    *,
    file: str | None = None,
    line: int | None = None,
    column: int | None = None,
    field_path: str | None = None,
    undeclared_vars: Iterable[str] = (),
) -> dict[str, JsonValue]:
    """Build non-secret structural ``details`` (file/line/column/field_path/undeclared_vars)."""
    out: dict[str, JsonValue] = {}
    if file is not None:
        out["file"] = file
    if line is not None:
        out["line"] = _positive(line, "line")
    if column is not None:
        out["column"] = _positive(column, "column")
    if field_path is not None:
        out["field_path"] = field_path
    names = tuple(sorted(set(undeclared_vars)))
    if names:
        out["undeclared_vars"] = names
    return out


def _positive(value: int, name: str) -> int:
    if isinstance(value, bool) or value < 1:
        raise ValueError(f"Structural detail {name} must be a 1-based positive integer")
    return value


__all__ = [
    "STRUCTURAL_DETAIL_KEYS",
    "AgentResult",
    "Error",
    "Ok",
    "Result",
    "capture",
    "collect",
    "fail",
    "ok",
    "structural_details",
    "unwrap_or_raise",
]
