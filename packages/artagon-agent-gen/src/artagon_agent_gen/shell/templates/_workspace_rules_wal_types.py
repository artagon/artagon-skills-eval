"""Shared immutable types and constants for workspace rules transactional WAL."""

from __future__ import annotations

import base64
import hashlib
import os
import stat
from collections.abc import Callable
from dataclasses import dataclass
from typing import Final

from artagon_agent_gen.domain.config.drift import DriftKind
from artagon_agent_gen.domain.errors import DomainError, ExitCode, ReasonCode
from artagon_agent_gen.domain.templates.workspace_rules import RenderedWorkspaceRuleFile
from artagon_agent_gen.shell.templates._workspace_rules_fs import WORKSPACE_RULE_FILE_MODE

STATE_DIR_NAME: Final[str] = ".agent-gen-rules-state"
LOCK_FILE_NAME: Final[str] = "writer.lock"
JOURNAL_FILE_NAME: Final[str] = "journal.json"
JOURNAL_TMP_NAME: Final[str] = "journal.tmp"
STAGE_DIR_NAME: Final[str] = "stage"
WAL_JOURNAL_VERSION: Final[int] = 2
MAX_JOURNAL_BYTES: Final[int] = 4 * 1024 * 1024


@dataclass(frozen=True, slots=True, kw_only=True)
class WalFaultHooks:
    """Optional fault-injection and fsync-tracing hooks for deterministic crash-recovery tests."""

    on_fsync: Callable[[str], None] | None = None
    after_state_dir_mkdir: Callable[[], None] | None = None
    after_parent_fsync: Callable[[], None] | None = None
    before_journal_publish_fsync: Callable[[], None] | None = None
    after_journal_publish_fsync: Callable[[], None] | None = None
    before_destination_rename: Callable[[str], None] | None = None
    after_destination_rename: Callable[[str], None] | None = None
    before_journal_unlink_fsync: Callable[[], None] | None = None
    after_journal_unlink_fsync: Callable[[], None] | None = None
    after_target_dir_mkdir: Callable[[str], None] | None = None
    after_recover_mutation_before_fsync: Callable[[str], None] | None = None
    during_recovery: Callable[[str], None] | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class WalEntryRecord:
    """Durable preimage and post-image commitment record for one allowlisted workspace rule file."""

    rel_path: str
    target_dir: str
    leaf_name: str
    expected_post_sha256: str
    expected_mode: int
    staged_dev: int | None
    staged_ino: int | None
    absent: bool
    preimage_bytes_b64: str | None = None
    preimage_sha256: str | None = None
    preimage_mode: int | None = None
    preimage_dev: int | None = None
    preimage_ino: int | None = None

    def to_dict(self) -> dict[str, object]:
        return {
            "rel_path": self.rel_path,
            "target_dir": self.target_dir,
            "leaf_name": self.leaf_name,
            "expected_post_sha256": self.expected_post_sha256,
            "expected_mode": self.expected_mode,
            "staged_dev": self.staged_dev,
            "staged_ino": self.staged_ino,
            "absent": self.absent,
            "preimage_bytes_b64": self.preimage_bytes_b64,
            "preimage_sha256": self.preimage_sha256,
            "preimage_mode": self.preimage_mode,
            "preimage_dev": self.preimage_dev,
            "preimage_ino": self.preimage_ino,
        }


@dataclass(frozen=True, slots=True, kw_only=True)
class WalApplyResult:
    """Outcome of one transactional workspace rules compile."""

    written: tuple[str, ...]
    unchanged: tuple[str, ...]
    recovered_journal: bool


def make_wal_entry(
    item: RenderedWorkspaceRuleFile,
    leaf: str,
    *,
    absent: bool,
    raw: bytes | None = None,
    st: os.stat_result | None = None,
) -> WalEntryRecord:
    """Build a WAL preimage record from an absent or verified existing regular file."""
    return WalEntryRecord(
        rel_path=str(item.rel_path),
        target_dir=item.target_dir,
        leaf_name=leaf,
        expected_post_sha256=str(item.sha256),
        expected_mode=WORKSPACE_RULE_FILE_MODE,
        staged_dev=0,
        staged_ino=0,
        absent=absent,
        preimage_bytes_b64=None if raw is None else base64.b64encode(raw).decode("ascii"),
        preimage_sha256=None if raw is None else hashlib.sha256(raw).hexdigest(),
        preimage_mode=None if st is None else stat.S_IMODE(st.st_mode),
        preimage_dev=None if st is None else st.st_dev,
        preimage_ino=None if st is None else st.st_ino,
    )


def classify_existing_preimage(
    item: RenderedWorkspaceRuleFile,
    leaf: str,
    raw: bytes | None,
    st: os.stat_result | None,
    err: DriftKind | None,
) -> tuple[WalEntryRecord | None, bool]:
    """Validate preimage confinement/mode and classify as unchanged, absent, or modified."""
    if err is DriftKind.MISSING:
        return make_wal_entry(item, leaf, absent=True), False
    if err is not None or raw is None or st is None:
        raise DomainError(
            f"Refusing compile over symlink, special file, or hardlink: {item.rel_path}",
            exit_code=ExitCode.PATH_SAFETY,
            reason_code=ReasonCode.PATH_SAFETY_VIOLATION,
        )
    if (stat.S_IMODE(st.st_mode) & 0o7000) != 0:
        raise DomainError(
            f"Refusing compile over special-mode (setuid/setgid/sticky) file: {item.rel_path}",
            exit_code=ExitCode.PATH_SAFETY,
            reason_code=ReasonCode.PATH_SAFETY_VIOLATION,
        )
    if (
        hashlib.sha256(raw).hexdigest() == str(item.sha256)
        and stat.S_IMODE(st.st_mode) == WORKSPACE_RULE_FILE_MODE
    ):
        return None, True
    return make_wal_entry(item, leaf, absent=False, raw=raw, st=st), False


__all__ = [
    "JOURNAL_FILE_NAME",
    "JOURNAL_TMP_NAME",
    "LOCK_FILE_NAME",
    "MAX_JOURNAL_BYTES",
    "STAGE_DIR_NAME",
    "STATE_DIR_NAME",
    "WAL_JOURNAL_VERSION",
    "WalApplyResult",
    "WalEntryRecord",
    "WalFaultHooks",
    "classify_existing_preimage",
    "make_wal_entry",
]
