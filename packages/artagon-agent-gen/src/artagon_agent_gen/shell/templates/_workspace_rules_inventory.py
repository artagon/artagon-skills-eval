"""Metadata-only drift report builder for allowlisted workspace rule directories."""

from __future__ import annotations

import hashlib
import os
import stat
from collections.abc import Mapping, Sequence

from artagon_agent_gen.domain.config.drift import (
    DriftEntry,
    DriftKind,
    DriftReport,
    build_modified_drift_entry,
)
from artagon_agent_gen.domain.primitives import RawSafeRelPath, RawSha256Hex
from artagon_agent_gen.domain.templates.workspace_rules import (
    WORKSPACE_RULE_TARGET_DIRS,
    RenderedWorkspaceRuleFile,
)
from artagon_agent_gen.shell.templates._workspace_rules_fs import (
    WORKSPACE_RULE_FILE_MODE,
    ShallowDirEntry,
    open_allowlisted_dir_readonly,
    read_regular_file_bytes_confined,
    scan_shallow_dir_inventory,
)
from artagon_agent_gen.shims.paths import validate_safe_rel_path


def _safe_rel_path_or_placeholder(target_dir: str, name: str) -> RawSafeRelPath:
    candidate = f"{target_dir}/{name}"
    try:
        return RawSafeRelPath(validate_safe_rel_path(candidate))
    except ValueError:
        digest = hashlib.sha256(name.encode("utf-8", errors="surrogateescape")).hexdigest()[:12]
        return RawSafeRelPath(f"{target_dir}/_unsafe-entry-{digest}")


def _make_drift(
    expected: RenderedWorkspaceRuleFile,
    kind: DriftKind,
    *,
    actual_sha: RawSha256Hex | None = None,
    actual_mode: int | None = None,
) -> DriftEntry:
    return DriftEntry(
        rel_path=expected.rel_path,
        kind=kind,
        is_secret_bearing=True,
        expected_sha256=expected.sha256,
        actual_sha256=actual_sha,
        expected_mode=WORKSPACE_RULE_FILE_MODE,
        actual_mode=actual_mode,
        diff=None,
    )


def _compare_expected_bytes_and_mode(
    raw: bytes,
    st: os.stat_result,
    expected: RenderedWorkspaceRuleFile,
) -> DriftEntry | None:
    actual_sha = RawSha256Hex(hashlib.sha256(raw).hexdigest())
    actual_full_mode = stat.S_IMODE(st.st_mode)
    if raw != expected.content.encode("utf-8"):
        mod = build_modified_drift_entry(
            rel_path=expected.rel_path,
            existing_text="",
            expected_text=expected.content,
            actual_sha256=actual_sha,
            expected_sha256=expected.sha256,
            is_secret_bearing=True,
        )
        return _make_drift(
            expected, mod.kind, actual_sha=actual_sha, actual_mode=actual_full_mode & 0o777
        )
    if actual_full_mode != WORKSPACE_RULE_FILE_MODE:
        return _make_drift(
            expected,
            DriftKind.MODE_CHANGED,
            actual_sha=actual_sha,
            actual_mode=actual_full_mode & 0o777,
        )
    return None


def _check_expected_file_in_dir(
    dir_fd: int,
    root_dev: int,
    entry: ShallowDirEntry,
    expected: RenderedWorkspaceRuleFile,
) -> DriftEntry | None:
    if entry.kind == "symlink":
        return _make_drift(expected, DriftKind.SYMLINK_REJECTED)
    if entry.kind != "regular" or entry.st_nlink != 1 or entry.st_dev != root_dev:
        return _make_drift(expected, DriftKind.MALFORMED_EXISTING)
    raw, st, err_kind = read_regular_file_bytes_confined(dir_fd, root_dev, entry.name)
    if err_kind is not None or raw is None or st is None:
        return _make_drift(expected, err_kind or DriftKind.MALFORMED_EXISTING)
    return _compare_expected_bytes_and_mode(raw, st, expected)


def _classify_unexpected_entry(target_dir: str, entry: ShallowDirEntry) -> DriftEntry:
    rel_path = _safe_rel_path_or_placeholder(target_dir, entry.name)
    kind = (
        DriftKind.SYMLINK_REJECTED
        if entry.kind == "symlink"
        else DriftKind.MALFORMED_EXISTING
        if entry.kind != "regular" or entry.st_nlink != 1
        else DriftKind.ORPHAN
    )
    return DriftEntry(rel_path=rel_path, kind=kind, is_secret_bearing=True, diff=None)


def _diff_opened_dir(
    dir_fd: int,
    root_dev: int,
    target_dir: str,
    expected_by_name: Mapping[str, RenderedWorkspaceRuleFile],
) -> list[DriftEntry]:
    drift: list[DriftEntry] = []
    seen: set[str] = set()
    for entry in scan_shallow_dir_inventory(dir_fd):
        seen.add(entry.name)
        expected = expected_by_name.get(entry.name)
        if expected is None:
            drift.append(_classify_unexpected_entry(target_dir, entry))
        elif (
            item_drift := _check_expected_file_in_dir(dir_fd, root_dev, entry, expected)
        ) is not None:
            drift.append(item_drift)
    for name, expected in expected_by_name.items():
        if name not in seen:
            drift.append(_make_drift(expected, DriftKind.MISSING))
    return drift


def _check_single_target_dir(
    root_fd: int,
    root_dev: int,
    target_dir: str,
    expected_by_name: Mapping[str, RenderedWorkspaceRuleFile],
) -> list[DriftEntry]:
    dir_fd, dir_drift = open_allowlisted_dir_readonly(root_fd, root_dev, target_dir)
    if dir_fd is None:
        if dir_drift is DriftKind.MISSING:
            return [_make_drift(item, DriftKind.MISSING) for item in expected_by_name.values()]
        return [
            DriftEntry(
                rel_path=RawSafeRelPath(target_dir),
                kind=dir_drift or DriftKind.MALFORMED_EXISTING,
                is_secret_bearing=True,
                diff=None,
            )
        ]
    try:
        return _diff_opened_dir(dir_fd, root_dev, target_dir, expected_by_name)
    finally:
        os.close(dir_fd)


def build_workspace_rules_drift_report(
    root_fd: int,
    root_dev: int,
    rendered_files: Sequence[RenderedWorkspaceRuleFile],
) -> DriftReport:
    """Inspect all 3 allowlisted rule dirs shallowly and emit metadata-only DriftReport."""
    by_dir: dict[str, dict[str, RenderedWorkspaceRuleFile]] = {
        target_dir: {} for target_dir in WORKSPACE_RULE_TARGET_DIRS
    }
    for item in rendered_files:
        by_dir[item.target_dir][str(item.rel_path).rsplit("/", 1)[1]] = item
    all_entries: list[DriftEntry] = []
    for target_dir in WORKSPACE_RULE_TARGET_DIRS:
        all_entries.extend(
            _check_single_target_dir(root_fd, root_dev, target_dir, by_dir[target_dir])
        )
    all_entries.sort(key=lambda entry: (str(entry.rel_path), entry.kind.value))
    return DriftReport(entries=tuple(all_entries))


__all__ = [
    "WORKSPACE_RULE_FILE_MODE",
    "build_workspace_rules_drift_report",
    "open_allowlisted_dir_readonly",
    "read_regular_file_bytes_confined",
]
