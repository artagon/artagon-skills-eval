"""Confined ConfigPlan execution and read-only redacted drift reporting."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import assert_never

from artagon_agent_gen.domain.config.drift import DriftEntry, DriftKind, DriftReport
from artagon_agent_gen.domain.config.plan import ConfigPlan, PlannedFile
from artagon_agent_gen.domain.config.scope import UserScope
from artagon_agent_gen.domain.config.strategy import (
    AdditiveJsonObject,
    MergeStrategy,
    OwnedReplace,
    OwnedTomlTables,
    RefuseOverwrite,
)
from artagon_agent_gen.domain.errors import DomainError, ExitCode, ReasonCode
from artagon_agent_gen.domain.primitives import FileMode, SafeRelPath
from artagon_agent_gen.ports.filesystem import (
    ConfinedRoot,
    ExistingFileSnapshot,
    FilesystemPort,
    WriteEntry,
    WriteReport,
)
from artagon_agent_gen.shell.config._drift_check import classify_planned_file_drift
from artagon_agent_gen.shims.paths import collision_key


def _strategy_mode_cap(op: MergeStrategy) -> FileMode:
    match op:
        case OwnedReplace(mode=mode):
            return mode
        case AdditiveJsonObject(max_mode=max_mode):
            return max_mode
        case OwnedTomlTables(max_mode=max_mode):
            return max_mode
        case RefuseOverwrite(mode=mode):
            return mode
    assert_never(op)


def compute_plan_mode_cap(planned: PlannedFile) -> FileMode:
    """Compute maximum permitted POSIX file mode clamped to <= 0o600 on user/secret surfaces."""
    cap = 0o777
    for op in planned.operations:
        cap &= _strategy_mode_cap(op)
    if planned.is_secret_bearing or isinstance(planned.destination.scope, UserScope):
        cap &= 0o600
    return cap


def _compute_effective_write_mode(
    planned: PlannedFile,
    snapshot: ExistingFileSnapshot,
    *,
    force: bool,
) -> FileMode:
    cap = compute_plan_mode_cap(planned)
    if not snapshot.exists or snapshot.mode is None:
        return cap
    is_preserving = any(
        isinstance(op, (AdditiveJsonObject, OwnedTomlTables)) for op in planned.operations
    )
    if is_preserving or not force:
        return snapshot.mode & cap
    return cap


def _check_refuse_overwrite(
    planned: PlannedFile,
    snapshot: ExistingFileSnapshot,
    *,
    force: bool,
) -> None:
    if not snapshot.exists:
        return
    for op in planned.operations:
        if isinstance(op, RefuseOverwrite) and op.require_force and not force:
            raise DomainError(
                "Refusing to overwrite existing file without --force",
                exit_code=ExitCode.IO_CONFIG,
                reason_code=ReasonCode.OVERWRITE_REFUSED,
            )


def _verify_root_matches_destination(root: ConfinedRoot, planned: PlannedFile) -> None:
    dest_root = planned.destination.root_id
    if root.root_id.dev != dest_root.dev or root.root_id.ino != dest_root.ino:
        raise DomainError(
            "PlannedFile destination root does not match open ConfinedRoot",
            exit_code=ExitCode.PATH_SAFETY,
            reason_code=ReasonCode.PATH_SAFETY_VIOLATION,
        )


def execute_config_plan(
    plan: ConfigPlan,
    root: ConfinedRoot,
    fs: FilesystemPort,
    *,
    dry_run: bool = False,
    force: bool = False,
    expected_snapshots: Mapping[SafeRelPath, ExistingFileSnapshot] | None = None,
) -> WriteReport:
    """Execute a validated ConfigPlan via FilesystemPort CAS writes, reporting partial state."""
    written: list[SafeRelPath] = []
    unchanged: list[SafeRelPath] = []

    for planned in plan.files:
        rel_path = planned.destination.rel_path
        try:
            _verify_root_matches_destination(root, planned)
            current = fs.read_regular_snapshot(root, rel_path)
            _check_refuse_overwrite(planned, current, force=force)
            payload = planned.content.encode("utf-8")
            target_mode = _compute_effective_write_mode(planned, current, force=force)
            if current.exists and current.content == payload and current.mode == target_mode:
                unchanged.append(rel_path)
                continue
            if dry_run:
                continue
            cas_expected = (
                expected_snapshots[rel_path]
                if expected_snapshots is not None and rel_path in expected_snapshots
                else current
            )
            _ = fs.write_atomic_cas(
                root,
                WriteEntry(
                    rel_path=rel_path,
                    payload=payload,
                    mode=target_mode,
                    expected_snapshot=cas_expected,
                ),
            )
            written.append(rel_path)
        except DomainError as exc:
            return WriteReport(
                written=tuple(written),
                unchanged=tuple(unchanged),
                failed_at=rel_path,
                error=exc,
            )

    return WriteReport(written=tuple(written), unchanged=tuple(unchanged))


def _has_symlink_drift_under(
    existing_entries: Sequence[DriftEntry],
    rel_dir: SafeRelPath | None,
) -> bool:
    prefix = "" if rel_dir is None else f"{rel_dir}/"
    return any(
        entry.kind is DriftKind.SYMLINK_REJECTED
        and (not prefix or str(entry.rel_path).startswith(prefix) or entry.rel_path == rel_dir)
        for entry in existing_entries
    )


def _scan_one_managed_dir(
    root: ConfinedRoot,
    fs: FilesystemPort,
    rel_dir: SafeRelPath | None,
    planned_keys: set[tuple[int, int, str]],
    seen_orphans: set[tuple[int, int, str]],
    existing_entries: Sequence[DriftEntry],
) -> list[DriftEntry]:
    try:
        listed = fs.list_regular_files(root, rel_dir)
    except DomainError as exc:
        if exc.reason_code is ReasonCode.SYMLINK_REJECTED:
            if _has_symlink_drift_under(existing_entries, rel_dir) or rel_dir is None:
                return []
            return [DriftEntry(rel_path=rel_dir, kind=DriftKind.SYMLINK_REJECTED, diff=None)]
        raise
    found: list[DriftEntry] = []
    for file_path in listed:
        key = collision_key(root.root_id.dev, root.root_id.ino, str(file_path))
        if key in planned_keys or key in seen_orphans:
            continue
        seen_orphans.add(key)
        snap = fs.read_regular_snapshot(root, file_path)
        found.append(
            DriftEntry(
                rel_path=file_path,
                kind=DriftKind.ORPHAN,
                is_secret_bearing=False,
                actual_sha256=snap.sha256,
                actual_mode=snap.mode,
                diff=None,
            )
        )
    return found


def _collect_orphan_entries(
    plan: ConfigPlan,
    root: ConfinedRoot,
    fs: FilesystemPort,
    managed_dirs: Sequence[SafeRelPath | None],
    existing_entries: Sequence[DriftEntry],
) -> list[DriftEntry]:
    planned_keys = {item.physical_key for item in plan.files}
    seen_orphans: set[tuple[int, int, str]] = set()
    orphans: list[DriftEntry] = []
    for rel_dir in managed_dirs:
        orphans.extend(
            _scan_one_managed_dir(root, fs, rel_dir, planned_keys, seen_orphans, existing_entries)
        )
    return orphans


def check_config_drift(
    plan: ConfigPlan,
    root: ConfinedRoot,
    fs: FilesystemPort,
    *,
    managed_dirs: Sequence[SafeRelPath | None] = (),
) -> DriftReport:
    """Strictly read-only drift classifier supporting all 6 DriftKinds and redacted diffs."""
    entries: list[DriftEntry] = []
    for planned in plan.files:
        _verify_root_matches_destination(root, planned)
        drift = classify_planned_file_drift(
            planned,
            root,
            fs,
            expected_mode=compute_plan_mode_cap(planned),
        )
        if drift is not None:
            entries.append(drift)
    if managed_dirs:
        entries.extend(_collect_orphan_entries(plan, root, fs, managed_dirs, entries))
    ordered = tuple(sorted(entries, key=lambda item: (str(item.rel_path), item.kind.value)))
    return DriftReport(entries=ordered)


__all__ = [
    "check_config_drift",
    "compute_plan_mode_cap",
    "execute_config_plan",
]
