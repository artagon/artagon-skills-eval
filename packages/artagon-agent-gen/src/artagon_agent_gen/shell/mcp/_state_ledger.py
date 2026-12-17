"""Confined opt-in `--prune` state ledger, orphan detection, and hash-guarded file removal."""

from __future__ import annotations

import hashlib
import json
import os
import stat
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final, Literal

from pydantic import Field, ValidationError

from artagon_agent_gen.domain.base import FrozenBase
from artagon_agent_gen.domain.collections import PersistentMap, pmap_empty, pmap_from
from artagon_agent_gen.domain.config.drift import DriftEntry, DriftKind, DriftReport
from artagon_agent_gen.domain.errors import DomainError, ExitCode, ReasonCode
from artagon_agent_gen.domain.harnesses.ids import HarnessId
from artagon_agent_gen.domain.primitives import (
    McpServerKey,
    RawSafeRelPath,
    RawSha256Hex,
    SafeRelPath,
    Sha256Hex,
)
from artagon_agent_gen.ports.filesystem import (
    ConfinedRoot,
    ExistingFileSnapshot,
    FilesystemPort,
    WriteEntry,
)
from artagon_agent_gen.shell._fs_ops import descend_dir
from artagon_agent_gen.shell.fs import DirFdConfinedRoot
from artagon_agent_gen.shell.targets._shared import CompiledArtifact

LEDGER_REL_PATH: Final[SafeRelPath] = RawSafeRelPath(".agent-gen/state.json")


class LedgerFile(FrozenBase):
    """One generated agent artifact recorded by its owning target and content hash."""

    target: HarnessId
    sha256: Sha256Hex


def _empty_files() -> PersistentMap[SafeRelPath, LedgerFile]:
    return pmap_empty()


def _empty_servers() -> PersistentMap[HarnessId, tuple[McpServerKey, ...]]:
    return pmap_empty()


class StateLedger(FrozenBase):
    """Opt-in record of agent-gen-owned outputs; the only authority `--prune` deletes from."""

    schema_version: Literal[1] = 1
    agents: PersistentMap[SafeRelPath, LedgerFile] = Field(default_factory=_empty_files)
    mcp: PersistentMap[HarnessId, tuple[McpServerKey, ...]] = Field(default_factory=_empty_servers)


@dataclass(frozen=True, slots=True, kw_only=True)
class PruneReport:
    """Outcome of an opt-in prune pass (or its dry-run preview)."""

    pruned: tuple[str, ...] = ()
    skipped: tuple[str, ...] = ()
    dry_run: bool = False

    def to_dict(self) -> dict[str, object]:
        """Serialize report to a JSON-safe dictionary."""
        return {"pruned": list(self.pruned), "skipped": list(self.skipped), "dry_run": self.dry_run}


def _ledger_error(message: str) -> DomainError:
    return DomainError(
        message, exit_code=ExitCode.IO_CONFIG, reason_code=ReasonCode.IO_CONFIG_ERROR
    )


def load_state_ledger(root: ConfinedRoot, fs: FilesystemPort) -> StateLedger:
    """Read and strictly validate the confined ledger; a missing ledger is an empty ledger."""
    snap = fs.read_regular_snapshot(root, LEDGER_REL_PATH)
    if not snap.exists or snap.content is None:
        return StateLedger()
    try:
        return StateLedger.model_validate(json.loads(snap.content.decode("utf-8")))
    except (ValueError, ValidationError) as exc:
        raise _ledger_error("Prune state ledger is malformed; refusing to continue") from exc


def save_state_ledger(root: ConfinedRoot, fs: FilesystemPort, ledger: StateLedger) -> None:
    """Atomically persist the ledger beneath the confined root with owner-only mode."""
    text = json.dumps(ledger.model_dump(mode="json"), indent=2, sort_keys=True) + "\n"
    _ = fs.write_atomic_cas(
        root, WriteEntry(rel_path=LEDGER_REL_PATH, payload=text.encode("utf-8"), mode=0o600)
    )


def _snapshot_sha(snap: ExistingFileSnapshot) -> Sha256Hex | None:
    if snap.sha256 is not None:
        return snap.sha256
    return None if snap.content is None else RawSha256Hex(hashlib.sha256(snap.content).hexdigest())


def remove_confined_file(
    root: ConfinedRoot, rel_path: SafeRelPath, expected_ino: int | None
) -> bool:
    """Unlink one regular file via dir_fd O_NOFOLLOW descent; refuse symlinks and inode swaps."""
    if not isinstance(root, DirFdConfinedRoot) or not root.writable:
        raise _ledger_error("Prune requires a writable confined root")
    parts = str(rel_path).split("/")
    parent_fd = descend_dir(root.require_fd(), root.root_id.dev, tuple(parts[:-1]), create=False)
    if parent_fd is None:
        return False
    try:
        info = os.stat(parts[-1], dir_fd=parent_fd, follow_symlinks=False)
        if not stat.S_ISREG(info.st_mode) or (
            expected_ino is not None and info.st_ino != expected_ino
        ):
            return False
        os.unlink(parts[-1], dir_fd=parent_fd)
    except FileNotFoundError:
        return False
    finally:
        os.close(parent_fd)
    return True


def find_agent_orphans(
    ledger: StateLedger,
    artifacts: Sequence[CompiledArtifact],
    scope: frozenset[HarnessId] | None,
) -> tuple[SafeRelPath, ...]:
    """Return ledger-owned paths of in-scope targets that the current compile no longer emits."""
    planned = {str(art.rel_path) for art in artifacts}
    orphans = [
        path
        for path, entry in ledger.agents.items()
        if str(path) not in planned and (scope is None or entry.target in scope)
    ]
    return tuple(sorted(orphans, key=str))


def _read_orphan(
    root: ConfinedRoot, fs: FilesystemPort, rel_path: SafeRelPath
) -> ExistingFileSnapshot | None:
    try:
        snap = fs.read_regular_snapshot(root, rel_path)
    except DomainError:
        return None
    return snap if snap.exists else None


def with_agent_orphans(
    drift: DriftReport,
    root: ConfinedRoot,
    fs: FilesystemPort,
    artifacts: Sequence[CompiledArtifact],
    scope: frozenset[HarnessId] | None,
) -> DriftReport:
    """Append read-only DriftKind.ORPHAN entries for ledger-owned files no longer emitted."""
    extra: list[DriftEntry] = []
    for rel_path in find_agent_orphans(load_state_ledger(root, fs), artifacts, scope):
        snap = _read_orphan(root, fs, rel_path)
        if snap is not None:
            extra.append(
                DriftEntry(
                    rel_path=rel_path,
                    kind=DriftKind.ORPHAN,
                    actual_sha256=_snapshot_sha(snap),
                    actual_mode=snap.mode,
                )
            )
    if not extra:
        return drift
    merged = sorted(
        (*drift.entries, *extra), key=lambda item: (str(item.rel_path), item.kind.value)
    )
    return DriftReport(entries=tuple(merged))


def _record_agents(
    ledger: StateLedger,
    artifacts: Sequence[CompiledArtifact],
    scope: frozenset[HarnessId] | None,
) -> StateLedger:
    """Keep out-of-scope entries and replace in-scope ones with the current artifact set."""
    kept = {
        path: entry
        for path, entry in ledger.agents.items()
        if scope is not None and entry.target not in scope
    }
    current = {art.rel_path: LedgerFile(target=art.target, sha256=art.sha256) for art in artifacts}
    return ledger.evolve(agents=pmap_from({**kept, **current}))


def prune_agent_orphans(
    root: ConfinedRoot,
    fs: FilesystemPort,
    artifacts: Sequence[CompiledArtifact],
    scope: frozenset[HarnessId] | None,
    *,
    dry_run: bool,
) -> PruneReport:
    """Delete unmodified ledger-owned orphans, then record the current artifact set."""
    ledger = load_state_ledger(root, fs)
    pruned: list[str] = []
    skipped: list[str] = []
    for rel_path in find_agent_orphans(ledger, artifacts, scope):
        snap = _read_orphan(root, fs, rel_path)
        if snap is None:
            continue
        unmodified = _snapshot_sha(snap) == ledger.agents[rel_path].sha256
        if unmodified and (dry_run or remove_confined_file(root, rel_path, snap.ino)):
            pruned.append(str(rel_path))
        else:
            skipped.append(str(rel_path))
    if not dry_run:
        save_state_ledger(root, fs, _record_agents(ledger, artifacts, scope))
    return PruneReport(pruned=tuple(pruned), skipped=tuple(skipped), dry_run=dry_run)


__all__ = [
    "LEDGER_REL_PATH",
    "LedgerFile",
    "PruneReport",
    "StateLedger",
    "find_agent_orphans",
    "load_state_ledger",
    "prune_agent_orphans",
    "remove_confined_file",
    "save_state_ledger",
    "with_agent_orphans",
]
