"""Safe mechanical lint fixer executing atomic CRLF/trailing-WS writes via WriteRoot CAS."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path
from types import MappingProxyType
from typing import Final

from artagon_agent_gen.domain.lint.formatting import apply_safe_formatting_fixes
from artagon_agent_gen.domain.lint.models import LintFixAction
from artagon_agent_gen.domain.primitives import SafeRelPath
from artagon_agent_gen.domain.result import AgentResult, Error, Ok, ok
from artagon_agent_gen.ports.filesystem import (
    ExistingFileSnapshot,
    WriteEntry,
    WriteFilesystemPort,
    WriteRoot,
)
from artagon_agent_gen.shell.fs_result import ResultFilesystemAdapter

_FIX_DESCRIPTIONS: Final[Mapping[str, str]] = MappingProxyType(
    {
        "AG-FMT-001": "Normalized CR/CRLF line endings to LF",
        "AG-FMT-002": "Stripped trailing horizontal whitespace",
    }
)


def _write_fixed_content(
    write_root: WriteRoot,
    rel_path: SafeRelPath,
    display_path: str,
    fixed: str,
    applied_rules: tuple[str, ...],
    snap: ExistingFileSnapshot,
    fs: WriteFilesystemPort,
) -> AgentResult[tuple[LintFixAction, ...]]:
    entry = WriteEntry(
        rel_path=rel_path,
        payload=fixed.encode("utf-8"),
        mode=snap.mode if snap.mode is not None else 0o644,
        expected_snapshot=snap,
    )
    written = fs.write_cas(write_root, entry)
    if isinstance(written, Error):
        return Error(written.error)
    return ok(
        tuple(
            LintFixAction(
                path=display_path,
                rule_id=rid,
                description=_FIX_DESCRIPTIONS.get(rid, "Applied safe mechanical formatting fix"),
                applied=True,
            )
            for rid in applied_rules
        )
    )


def _fix_single_file(
    write_root: WriteRoot,
    rel_path: SafeRelPath,
    display_path: str,
    fs: WriteFilesystemPort,
) -> AgentResult[tuple[LintFixAction, ...]]:
    snap_res = fs.read_snapshot(write_root, rel_path)
    match snap_res:
        case Error(error=err):
            return Error(err)
        case Ok(ok=snap):
            pass
    if not snap.exists or snap.content is None:
        return ok(())
    try:
        original = snap.content.decode("utf-8")
    except UnicodeDecodeError:
        return ok(())
    fixed, applied_rules = apply_safe_formatting_fixes(original)
    if not applied_rules or fixed == original:
        return ok(())
    return _write_fixed_content(write_root, rel_path, display_path, fixed, applied_rules, snap, fs)


def apply_fixes_under_root(
    root_path: Path,
    targets: Sequence[tuple[SafeRelPath, str]],
    *,
    fs: WriteFilesystemPort | None = None,
) -> AgentResult[tuple[LintFixAction, ...]]:
    """Apply safe mechanical fixes atomically via WriteRoot CAS for one confined directory root."""
    if not targets:
        return ok(())
    adapter: WriteFilesystemPort = ResultFilesystemAdapter() if fs is None else fs
    opened = adapter.open_write_root(root_path)
    match opened:
        case Error(error=err):
            return Error(err)
        case Ok(ok=write_root):
            pass
    actions: list[LintFixAction] = []
    try:
        for rel_path, display_path in targets:
            res = _fix_single_file(write_root, rel_path, display_path, adapter)
            match res:
                case Error(error=err):
                    return Error(err)
                case Ok(ok=file_actions):
                    actions.extend(file_actions)
    finally:
        adapter.close_root(write_root)
    return ok(tuple(actions))


__all__ = ["apply_fixes_under_root"]
