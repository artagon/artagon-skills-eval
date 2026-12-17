"""Dual-channel CLI output: raw ANSI-free JSON stdout, escaped Rich stderr, stderr structlog.

Every text-mode write passes through :func:`sanitize_terminal_text` (LF/TAB preserved), so
ANSI/OSC-52, C1, bidi, zero-width, and Unicode Tag code points never reach a terminal raw.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Mapping
from enum import StrEnum
from typing import TYPE_CHECKING, cast

from artagon_agent_gen.cli.safe_json import render_json_document
from artagon_agent_gen.domain.errors import DomainError, ExitCode, ReasonCode
from artagon_agent_gen.shims.terminal_safe import sanitize_terminal_text

if TYPE_CHECKING:
    from rich.console import Console
    from structlog.typing import FilteringBoundLogger

    from artagon_agent_gen.domain.config.drift import DriftReport
    from artagon_agent_gen.domain.vault import SecretVault
    from artagon_agent_gen.shell.mcp._outcomes import McpCheckOutcome, McpSyncOutcome
    from artagon_agent_gen.shell.targets.compiler import CompileResult


class OutputFormat(StrEnum):
    """Dual-channel CLI output format selector."""

    TEXT = "text"
    JSON = "json"


def emit_json(payload: Mapping[str, object]) -> None:
    """Write deterministic pure-ASCII LF JSON to stdout (immune to FORCE_COLOR/NO_COLOR).

    Lone surrogates or non-finite floats trigger a scrubbed retry; output is always valid JSON.
    """
    _ = sys.stdout.write(render_json_document(payload))
    _ = sys.stdout.flush()


def safe_text(text: str) -> str:
    """Return ``text`` escaped for terminal display (LF and TAB preserved)."""
    return sanitize_terminal_text(text)


def safe_block(text: str) -> str:
    """Return bulk content unchanged when clean, else fully escaped via sanitize_terminal_text.

    Clean diffs and previews keep their literal backslashes; any dangerous code point switches
    the whole block to the reversible escape form.
    """
    escaped = sanitize_terminal_text(text)
    if escaped is text or escaped == text.replace("\\", "\\\\"):
        return text
    return escaped


def emit_raw_stdout(text: str) -> None:
    """Write UTF-8 text to stdout without Rich styling; dangerous code points get escaped."""
    _ = sys.stdout.write(safe_block(text))
    _ = sys.stdout.flush()


def _write_stderr_block(text: str) -> None:
    _ = sys.stderr.write(safe_block(text))


def escape_markup(text: str) -> str:
    """Sanitize terminal controls, then lazily escape Rich markup in untrusted text."""
    from rich.markup import escape

    return escape(sanitize_terminal_text(text))


def no_color_requested() -> bool:
    """Return True when ``NO_COLOR`` is set and non-empty (it overrides ``FORCE_COLOR``)."""
    return os.environ.get("NO_COLOR", "") != ""


def _make_console(*, stderr: bool) -> Console:
    from rich.console import Console

    stream = sys.stderr if stderr else sys.stdout
    if no_color_requested():
        return Console(file=stream, stderr=stderr, no_color=True, color_system=None)
    return Console(file=stream, stderr=stderr)


def make_stdout_console() -> Console:
    """Lazily construct a Rich Console on sys.stdout (NO_COLOR beats FORCE_COLOR)."""
    return _make_console(stderr=False)


def make_stderr_console() -> Console:
    """Lazily construct a Rich Console on sys.stderr (NO_COLOR beats FORCE_COLOR)."""
    return _make_console(stderr=True)


def print_stdout_line(text: str) -> None:
    """Print an untrusted sanitized text line to stdout via lazy Rich Console (markup=False)."""
    make_stdout_console().print(safe_text(text), markup=False)


def print_stderr_line(text: str) -> None:
    """Print an untrusted sanitized text line to stderr via lazy Rich Console (markup=False)."""
    make_stderr_console().print(safe_text(text), markup=False)


def configure_stderr_logging(vault: SecretVault | None = None) -> None:
    """Configure redacting structlog strictly on sys.stderr via WriteLoggerFactory(file=sys.stderr)."""
    import structlog

    from artagon_agent_gen.domain import vault as domain_vault

    active_vault = vault if vault is not None else domain_vault.SecretVault()
    structlog.configure(
        processors=[
            structlog.processors.TimeStamper(fmt="iso", utc=True),
            domain_vault.make_redaction_processor(active_vault),
            structlog.processors.JSONRenderer(sort_keys=True),
        ],
        logger_factory=structlog.WriteLoggerFactory(file=sys.stderr),
        cache_logger_on_first_use=False,
    )


def get_stderr_logger(name: str = "artagon_agent_gen") -> FilteringBoundLogger:
    """Return a stderr-bound structlog logger (never writes to stdout)."""
    import structlog

    configure_stderr_logging()
    return cast("FilteringBoundLogger", structlog.get_logger(name))


def emit_domain_error(fmt: OutputFormat, command: str, err: DomainError) -> None:
    """Emit a structured DomainError as raw JSON on stdout or escaped text on stderr."""
    if fmt is OutputFormat.JSON:
        emit_json({"command": command, **err.to_dict()})
        return
    console = make_stderr_console()
    safe_cmd = escape_markup(command)
    safe_reason = escape_markup(str(err.reason_code))
    console.print(
        f"[red][FAILED (exit {int(err.exit_code)})][/red] command={safe_cmd} reason={safe_reason}"
    )
    console.print(safe_text(str(err)), markup=False)


def emit_compile_text(
    command: str,
    result: CompileResult,
    *,
    written: tuple[str, ...] = (),
    unchanged: tuple[str, ...] = (),
) -> None:
    """Render escaped Rich text summary for compile/check/validate/inspect commands."""
    console = make_stdout_console()
    safe_cmd = escape_markup(command)
    console.print(
        f"[green][OK][/green] command={safe_cmd} artifacts={len(result.artifacts)} "
        f"written={len(written)} unchanged={len(unchanged)} warnings={len(result.warnings)}"
    )
    written_set = set(written)
    unchanged_set = set(unchanged)
    for art in result.artifacts:
        rel = str(art.rel_path)
        state = (
            "written"
            if rel in written_set
            else ("unchanged" if rel in unchanged_set else "planned")
        )
        line = f"  - [{state}] {rel} ({art.target.value}, {len(art.content)} B)"
        console.print(safe_text(line), markup=False)
    for warn in result.warnings:
        line = (
            f"  ! [{warn.severity}] {warn.target.value}/{warn.agent} ({warn.code}): {warn.message}"
        )
        console.print(safe_text(line), markup=False)


def emit_agent_drift_text(drift: DriftReport) -> None:
    """Render escaped Rich stderr diagnostics for `agent-gen check` drift (exit 10)."""
    console = make_stderr_console()
    console.print(
        f"[red][DRIFT (exit {int(ExitCode.DRIFT)})][/red] {len(drift.entries)} file(s) out of sync:"
    )
    for entry in drift.entries:
        console.print(safe_text(f"  * {entry.rel_path} ({entry.kind.value})"), markup=False)
        if entry.diff:
            _write_stderr_block(entry.diff)
    _ = sys.stderr.flush()


def emit_mcp_sync_text(outcome: McpSyncOutcome) -> None:
    """Render escaped text summary for `mcp sync` (including redacted dry-run previews)."""
    console = make_stdout_console()
    mode_tag = "dry-run" if outcome.dry_run else "sync"
    console.print(
        f"[green][OK][/green] command=mcp {mode_tag} files={len(outcome.planned.plan.files)} "
        f"written={len(outcome.report.written)} unchanged={len(outcome.report.unchanged)} "
        f"warnings={len(outcome.planned.warnings)}"
    )
    written_set = {str(p) for p in outcome.report.written}
    for item in outcome.planned.plan.files:
        rel = str(item.destination.rel_path)
        state = "dry-run" if outcome.dry_run else ("written" if rel in written_set else "unchanged")
        console.print(safe_text(f"  - [{state}] {rel}"), markup=False)
        if outcome.dry_run and item.preview_content:
            emit_raw_stdout(item.preview_content)
    for warn in outcome.planned.warnings:
        console.print(safe_text(f"  ! [warn] {warn}"), markup=False)


def emit_mcp_check_failure(fmt: OutputFormat, outcome: McpCheckOutcome) -> int:
    """Emit `mcp check` leak (exit 3) or drift (exit 10) diagnostics and return exit code."""
    if outcome.home_path_leaks:
        err = DomainError(
            "Tracked project MCP file(s) contain machine-local home paths",
            exit_code=ExitCode.POLICY,
            reason_code=ReasonCode.HOME_PATH_LEAK,
            details={"home_path_leaks": tuple(outcome.home_path_leaks)},
        )
        emit_domain_error(fmt, "mcp check", err)
        return int(ExitCode.POLICY)
    if fmt is OutputFormat.JSON:
        emit_json(
            {
                "ok": False,
                "command": "mcp check",
                "reason_code": ReasonCode.DRIFT_DETECTED.value,
                **outcome.to_dict(),
            }
        )
        return int(ExitCode.DRIFT)
    console = make_stderr_console()
    console.print(
        f"[red][DRIFT (exit {int(ExitCode.DRIFT)})][/red] "
        f"{len(outcome.drift.entries)} MCP file(s) out of sync:"
    )
    for entry in outcome.drift.entries:
        console.print(safe_text(f"  * {entry.rel_path} ({entry.kind.value})"), markup=False)
        if entry.diff:
            _write_stderr_block(entry.diff)
    _ = sys.stderr.flush()
    return int(ExitCode.DRIFT)


__all__ = [
    "OutputFormat",
    "configure_stderr_logging",
    "emit_agent_drift_text",
    "emit_compile_text",
    "emit_domain_error",
    "emit_json",
    "emit_mcp_check_failure",
    "emit_mcp_sync_text",
    "emit_raw_stdout",
    "escape_markup",
    "get_stderr_logger",
    "make_stderr_console",
    "make_stdout_console",
    "no_color_requested",
    "print_stderr_line",
    "print_stdout_line",
    "safe_block",
    "safe_text",
]
