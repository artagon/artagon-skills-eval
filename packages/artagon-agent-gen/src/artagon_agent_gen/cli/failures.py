"""CLI failure rendering: 6-key JSON envelope on stdout or terminal-safe text on stderr.

Loaded lazily by ``cli.app.main`` only on its error path. Imports stay stdlib, vendored Click,
and pure shims so the ``cli.app`` cold-start import contract holds.
"""

from __future__ import annotations

import io
import sys
from collections.abc import Collection, Sequence
from dataclasses import dataclass, field
from typing import Final, Protocol, cast, runtime_checkable

import typer
from typer._click.exceptions import ClickException, UsageError

from artagon_agent_gen.cli.safe_json import render_json_document
from artagon_agent_gen.shims.terminal_safe import TerminalSafe

PROG_NAME: Final[str] = "agent-gen"
EXIT_ABORTED: Final[int] = 1
EXIT_INTERNAL_ERROR: Final[int] = 70
_REASON_VALIDATION: Final[str] = "validation_failed"
_REASON_INTERNAL: Final[str] = "internal_error"
_REASON_INTERRUPTED: Final[str] = "interrupted"


@runtime_checkable
class _DomainErrorLike(Protocol):
    @property
    def exit_code(self) -> int: ...
    def to_dict(self) -> dict[str, object]: ...


def _empty_details() -> dict[str, object]:
    return {}


@dataclass(frozen=True, slots=True, kw_only=True)
class CliFailure:
    """One CLI failure rendered as a 6-key JSON envelope or terminal-safe stderr text."""

    command: str
    exit_code: int
    reason_code: str
    error: str
    text: str
    details: object = field(default_factory=_empty_details)

    def envelope(self) -> dict[str, object]:
        """Return the exact 6-key ``ok/command/exit_code/reason_code/error/details`` envelope."""
        return {
            "ok": False,
            "command": self.command,
            "exit_code": self.exit_code,
            "reason_code": self.reason_code,
            "error": self.error,
            "details": self.details,
        }


def domain_error_exit_code(exc: BaseException) -> int | None:
    """Return DomainError.exit_code if exc is a loaded DomainError without importing domain."""
    mod = sys.modules.get("artagon_agent_gen.domain.errors")
    if mod is None:
        return None
    err_cls = cast("object", getattr(mod, "DomainError", None))
    if isinstance(err_cls, type) and isinstance(exc, err_cls) and isinstance(exc, _DomainErrorLike):
        return int(exc.exit_code)
    return None


def command_label(args: Sequence[str], known: Collection[str]) -> str:
    """Return the first root subcommand named in argv (before ``--``), else the program name."""
    for arg in args:
        if arg == "--":
            break
        if not arg.startswith("-"):
            return arg if arg in known else PROG_NAME
    return PROG_NAME


def _click_failure(command: str, exc: ClickException) -> CliFailure:
    ctx = exc.ctx if isinstance(exc, UsageError) else None
    if ctx is not None:
        command = ctx.command_path.removeprefix(PROG_NAME).strip() or PROG_NAME
    buffer = io.StringIO()
    exc.show(file=buffer)
    return CliFailure(
        command=command,
        exit_code=int(exc.exit_code),
        reason_code=_REASON_VALIDATION,
        error=exc.format_message(),
        text=buffer.getvalue(),
        details={"error_type": type(exc).__name__},
    )


def _domain_failure(command: str, exc: _DomainErrorLike, exit_code: int) -> CliFailure:
    envelope = exc.to_dict()
    return CliFailure(
        command=command,
        exit_code=exit_code,
        reason_code=str(envelope.get("reason_code", _REASON_INTERNAL)),
        error=str(exc),
        text=f"error: {exc} (exit {exit_code})\n",
        details=envelope.get("details", {}),
    )


def classify_failure(command: str, exc: Exception) -> CliFailure:
    """Map a Click usage error, Abort, DomainError, or crash to a :class:`CliFailure`."""
    if isinstance(exc, ClickException):
        return _click_failure(command, exc)
    if isinstance(exc, typer.Abort):
        return CliFailure(
            command=command,
            exit_code=EXIT_ABORTED,
            reason_code=_REASON_INTERRUPTED,
            error="Aborted!",
            text="Aborted!\n",
        )
    domain_rc = domain_error_exit_code(exc)
    if domain_rc is not None and isinstance(exc, _DomainErrorLike):
        return _domain_failure(command, exc, domain_rc)
    return CliFailure(
        command=command,
        exit_code=EXIT_INTERNAL_ERROR,
        reason_code=_REASON_INTERNAL,
        error="internal failure",
        text=f"error: internal failure (exit {EXIT_INTERNAL_ERROR})\n",
    )


def emit_failure(json_mode: bool, failure: CliFailure) -> int:
    """Write ``failure`` as JSON on stdout or sanitized text on stderr; return its exit code."""
    stream = sys.stdout if json_mode else sys.stderr
    if json_mode:
        rendered = render_json_document(failure.envelope())
    else:
        rendered = TerminalSafe.of(failure.text).text
    _ = stream.write(rendered)
    _ = stream.flush()
    return failure.exit_code


def handle_cli_exception(
    json_mode: bool, args: Sequence[str], exc: Exception, known: Collection[str]
) -> int:
    """Render any exception escaping the root Click app and return the process exit code."""
    return emit_failure(json_mode, classify_failure(command_label(args, known), exc))


__all__ = [
    "CliFailure",
    "classify_failure",
    "command_label",
    "domain_error_exit_code",
    "emit_failure",
    "handle_cli_exception",
]
