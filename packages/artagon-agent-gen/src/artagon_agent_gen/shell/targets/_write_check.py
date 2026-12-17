"""Confined FilesystemPort write (CAS) and read-only drift verification for compiled bundles."""

from __future__ import annotations

import hashlib
from collections.abc import Mapping, Sequence

from artagon_agent_gen.domain.agents.spec import AgentBundle
from artagon_agent_gen.domain.config.drift import (
    DriftEntry,
    DriftKind,
    DriftReport,
    build_modified_drift_entry,
)
from artagon_agent_gen.domain.errors import DomainError, ReasonCode
from artagon_agent_gen.domain.primitives import RawSha256Hex, SafeRelPath
from artagon_agent_gen.ports.filesystem import (
    ConfinedRoot,
    ExistingFileSnapshot,
    FilesystemPort,
    WriteEntry,
    WriteReport,
)
from artagon_agent_gen.shell.fs import assert_no_path_collisions
from artagon_agent_gen.shell.targets._shared import CompiledArtifact
from artagon_agent_gen.shell.targets.manifests import manifest_sync_paths


def read_manifest_snapshots(
    root: ConfinedRoot,
    fs: FilesystemPort,
    bundle: AgentBundle,
) -> dict[SafeRelPath, ExistingFileSnapshot]:
    """Pre-read selective plugin manifests via FilesystemPort for pure manifest sync."""
    return {
        rel_path: fs.read_regular_snapshot(root, rel_path)
        for rel_path in manifest_sync_paths(bundle)
    }


def write_compiled_artifacts(
    artifacts: Sequence[CompiledArtifact],
    root: ConfinedRoot,
    fs: FilesystemPort,
    *,
    expected_snapshots: Mapping[SafeRelPath, ExistingFileSnapshot] | None = None,
) -> WriteReport:
    """Atomically write compiled artifacts via FilesystemPort CAS, reporting partial progress."""
    assert_no_path_collisions([(root.root_id, art.rel_path) for art in artifacts])
    written: list[SafeRelPath] = []
    unchanged: list[SafeRelPath] = []

    for art in artifacts:
        try:
            current = fs.read_regular_snapshot(root, art.rel_path)
            if current.exists and current.content == art.content and current.mode == art.mode:
                unchanged.append(art.rel_path)
                continue
            cas_expected = (
                expected_snapshots[art.rel_path]
                if expected_snapshots is not None and art.rel_path in expected_snapshots
                else current
            )
            _ = fs.write_atomic_cas(
                root,
                WriteEntry(
                    rel_path=art.rel_path,
                    payload=art.content,
                    mode=art.mode,
                    expected_snapshot=cas_expected,
                ),
            )
            written.append(art.rel_path)
        except DomainError as exc:
            return WriteReport(
                written=tuple(written),
                unchanged=tuple(unchanged),
                failed_at=art.rel_path,
                error=exc,
            )

    return WriteReport(written=tuple(written), unchanged=tuple(unchanged))


def _classify_artifact_drift(
    art: CompiledArtifact,
    root: ConfinedRoot,
    fs: FilesystemPort,
) -> DriftEntry | None:
    try:
        snap = fs.read_regular_snapshot(root, art.rel_path)
    except DomainError as exc:
        if exc.reason_code is ReasonCode.SYMLINK_REJECTED:
            return DriftEntry(
                rel_path=art.rel_path,
                kind=DriftKind.SYMLINK_REJECTED,
                is_secret_bearing=art.is_secret_bearing,
                expected_sha256=art.sha256,
                expected_mode=art.mode,
            )
        raise
    if not snap.exists or snap.content is None:
        return DriftEntry(
            rel_path=art.rel_path,
            kind=DriftKind.MISSING,
            is_secret_bearing=art.is_secret_bearing,
            expected_sha256=art.sha256,
            expected_mode=art.mode,
        )
    actual_sha = snap.sha256 or RawSha256Hex(hashlib.sha256(snap.content).hexdigest())
    try:
        existing_text = snap.content.decode("utf-8")
    except UnicodeDecodeError:
        return DriftEntry(
            rel_path=art.rel_path,
            kind=DriftKind.MALFORMED_EXISTING,
            is_secret_bearing=art.is_secret_bearing,
            expected_sha256=art.sha256,
            actual_sha256=actual_sha,
            expected_mode=art.mode,
            actual_mode=snap.mode,
            diff=None,
        )
    if snap.content != art.content:
        return build_modified_drift_entry(
            rel_path=art.rel_path,
            existing_text=existing_text,
            expected_text=art.content.decode("utf-8"),
            actual_sha256=actual_sha,
            expected_sha256=art.sha256,
            is_secret_bearing=art.is_secret_bearing,
        )
    if snap.mode is not None and snap.mode != art.mode:
        return DriftEntry(
            rel_path=art.rel_path,
            kind=DriftKind.MODE_CHANGED,
            is_secret_bearing=art.is_secret_bearing,
            expected_sha256=art.sha256,
            actual_sha256=actual_sha,
            expected_mode=art.mode,
            actual_mode=snap.mode,
        )
    return None


def check_compiled_artifacts(
    artifacts: Sequence[CompiledArtifact],
    root: ConfinedRoot,
    fs: FilesystemPort,
) -> DriftReport:
    """Strictly read-only drift verification for compiled artifacts via FilesystemPort."""
    entries: list[DriftEntry] = []
    for art in artifacts:
        drift = _classify_artifact_drift(art, root, fs)
        if drift is not None:
            entries.append(drift)
    ordered = tuple(sorted(entries, key=lambda item: (str(item.rel_path), item.kind.value)))
    return DriftReport(entries=ordered)


def missing_artifact_drift(artifacts: Sequence[CompiledArtifact]) -> DriftReport:
    """Classify every artifact as MISSING when the output directory does not exist yet."""
    return DriftReport(
        entries=tuple(
            DriftEntry(
                rel_path=art.rel_path,
                kind=DriftKind.MISSING,
                is_secret_bearing=art.is_secret_bearing,
                expected_sha256=art.sha256,
                expected_mode=art.mode,
            )
            for art in artifacts
        )
    )


def artifact_expected_text(artifacts: Sequence[CompiledArtifact]) -> dict[str, str]:
    """Map artifact relative paths to expected text for `--stat` line counts."""
    return {str(art.rel_path): art.content.decode("utf-8", errors="replace") for art in artifacts}


__all__ = [
    "artifact_expected_text",
    "check_compiled_artifacts",
    "missing_artifact_drift",
    "read_manifest_snapshots",
    "write_compiled_artifacts",
]
