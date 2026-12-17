"""Confined directory walk helpers and explicit skip diagnostics for unified `agent-gen lint`."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from pathlib import Path, PurePosixPath
from typing import Final

from artagon_agent_gen.domain.errors import DomainError, ExitCode, ReasonCode
from artagon_agent_gen.domain.lint.models import LintFinding, LintSeverity, LintTargetFamily
from artagon_agent_gen.domain.primitives import SafeRelPath
from artagon_agent_gen.domain.result import AgentResult, Error, Ok, ok
from artagon_agent_gen.ports.filesystem import WriteFilesystemPort
from artagon_agent_gen.shell._fs_walk import SkippedEntry, WalkReport
from artagon_agent_gen.shell.fs_result import ResultFilesystemAdapter

REQUIRED_PLUGIN_MANIFESTS: Final[frozenset[str]] = frozenset(
    {
        ".claude-plugin/plugin.json",
        ".codex-plugin/plugin.json",
        ".copilot-plugin/plugin.json",
        ".plugin/plugin.json",
    }
)


def join_lint_prefix(prefix: str, rel_path: str) -> str:
    """Join an optional lint display prefix with a POSIX relative path."""
    if not prefix or prefix == ".":
        return rel_path
    return f"{prefix.rstrip('/')}/{rel_path}"


def walk_dir_under_root(
    root_dir: Path,
    fs: WriteFilesystemPort,
) -> AgentResult[WalkReport]:
    """Open a directory as ReadRoot, execute confined walk_report, and close the handle."""
    opened = fs.open_read_root(root_dir)
    if isinstance(opened, Error):
        return Error(opened.error)
    read_root = opened.ok
    try:
        if isinstance(fs, ResultFilesystemAdapter):
            return fs.walk_report(read_root, mode="report")
        listed = fs.list_files(read_root)
        if isinstance(listed, Error):
            return Error(listed.error)
        return ok(WalkReport(files=listed.ok, skipped=()))
    finally:
        fs.close_root(read_root)


def _is_required_input(rel_str: str) -> bool:
    name = PurePosixPath(rel_str).name.casefold()
    return name == "skill.md" or rel_str in REQUIRED_PLUGIN_MANIFESTS


def _reject_unsafe_entry(entry: SkippedEntry) -> DomainError:
    if entry.kind == "symlink":
        return DomainError(
            "Symlink encountered during confined directory lint walk",
            exit_code=ExitCode.PATH_SAFETY,
            reason_code=ReasonCode.SYMLINK_REJECTED,
        )
    if entry.kind == "hardlink":
        return DomainError(
            "Hardlinked required artifact rejected during confined directory lint walk",
            exit_code=ExitCode.PATH_SAFETY,
            reason_code=ReasonCode.HARDLINK_REJECTED,
        )
    return DomainError(
        "Special file required artifact rejected during confined directory lint walk",
        exit_code=ExitCode.PATH_SAFETY,
        reason_code=ReasonCode.SPECIAL_FILE_REJECTED,
    )


def report_skipped_entries(
    skipped: Sequence[SkippedEntry],
    *,
    path_prefix: str = "",
    family_for_path: Callable[[str], LintTargetFamily],
) -> AgentResult[tuple[LintFinding, ...]]:
    """Fail closed on symlinks or unsafe required artifacts; emit AG-FS-001 for other skips."""
    findings: list[LintFinding] = []
    for entry in skipped:
        rel_str = str(entry.rel_path)
        if entry.kind == "symlink" or _is_required_input(rel_str):
            return Error(_reject_unsafe_entry(entry))
        display = join_lint_prefix(path_prefix, rel_str)
        findings.append(
            LintFinding(
                rule_id="AG-FS-001",
                code="skipped_special_entry",
                severity=LintSeverity.WARNING,
                path=display,
                message=f"Skipped non-regular entry ({entry.kind}) during confined lint walk.",
                family=family_for_path(display),
            )
        )
    return ok(tuple(findings))


def invalid_utf8_finding(display_path: str, family: LintTargetFamily) -> LintFinding:
    """Build an explicit AG-FS-002 finding when a text candidate fails UTF-8 decoding."""
    return LintFinding(
        rule_id="AG-FS-002",
        code="invalid_utf8_file",
        severity=LintSeverity.WARNING,
        path=display_path,
        message="Text-candidate file could not be decoded as valid UTF-8 and was not scanned.",
        family=family,
    )


def list_files_under_dir(
    root_dir: Path,
    fs: WriteFilesystemPort,
) -> AgentResult[tuple[SafeRelPath, ...]]:
    """Open a directory as ReadRoot, list regular files, and close the handle."""
    opened = fs.open_read_root(root_dir)
    if isinstance(opened, Error):
        return Error(opened.error)
    read_root = opened.ok
    try:
        return fs.list_files(read_root)
    finally:
        fs.close_root(read_root)


def read_single_file_and_siblings(
    parent_dir: Path,
    rel_name: SafeRelPath,
    fs: WriteFilesystemPort,
) -> AgentResult[tuple[bytes, frozenset[str]]]:
    """Read one confined regular file and its sibling listing from a parent ReadRoot."""
    opened = fs.open_read_root(parent_dir)
    if isinstance(opened, Error):
        return Error(opened.error)
    read_root = opened.ok
    try:
        snap_res = fs.read_snapshot(read_root, rel_name)
        siblings_res = fs.list_files(read_root)
    finally:
        fs.close_root(read_root)
    if isinstance(snap_res, Error):
        return Error(snap_res.error)
    snap = snap_res.ok
    if not snap.exists or snap.content is None:
        return Error(
            DomainError(
                "Requested lint target file does not exist",
                exit_code=ExitCode.IO_CONFIG,
                reason_code=ReasonCode.IO_CONFIG_ERROR,
            )
        )
    sibling_names: frozenset[str] = (
        frozenset(str(p) for p in siblings_res.ok) if isinstance(siblings_res, Ok) else frozenset()
    )
    return ok((snap.content, sibling_names | frozenset({str(rel_name)})))


__all__ = [
    "REQUIRED_PLUGIN_MANIFESTS",
    "invalid_utf8_finding",
    "join_lint_prefix",
    "list_files_under_dir",
    "read_single_file_and_siblings",
    "report_skipped_entries",
    "walk_dir_under_root",
]
