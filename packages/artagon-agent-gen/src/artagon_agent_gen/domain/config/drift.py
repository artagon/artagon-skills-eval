"""Redacted drift models and ExitCode.DRIFT reporting for config checks."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from artagon_agent_gen.domain.errors import DomainError, ExitCode, ReasonCode
from artagon_agent_gen.domain.primitives import FileMode, SafeRelPath, Sha256Hex


class DriftKind(StrEnum):
    """Canonical drift classification across all config surfaces."""

    MISSING = "missing"
    MODIFIED = "modified"
    MODE_CHANGED = "mode_changed"
    SYMLINK_REJECTED = "symlink_rejected"
    MALFORMED_EXISTING = "malformed_existing"
    ORPHAN = "orphan"


@dataclass(frozen=True, slots=True, kw_only=True)
class DriftEntry:
    """Single file drift observation enforcing redacted/omitted diffs on secret surfaces."""

    rel_path: SafeRelPath
    kind: DriftKind
    is_secret_bearing: bool = False
    expected_sha256: Sha256Hex | None = None
    actual_sha256: Sha256Hex | None = None
    expected_mode: FileMode | None = None
    actual_mode: FileMode | None = None
    diff: str | None = None

    def __post_init__(self) -> None:
        if (
            self.kind is DriftKind.MALFORMED_EXISTING
            and self.is_secret_bearing
            and self.diff is not None
        ):
            raise DomainError(
                "Malformed secret-bearing files must omit diff output",
                exit_code=ExitCode.POLICY,
                reason_code=ReasonCode.POLICY_VIOLATION,
            )

    def to_dict(self) -> dict[str, object]:
        """Serialize entry to a JSON-safe dictionary envelope."""
        return {
            "rel_path": str(self.rel_path),
            "kind": self.kind.value,
            "is_secret_bearing": self.is_secret_bearing,
            "expected_sha256": None if self.expected_sha256 is None else str(self.expected_sha256),
            "actual_sha256": None if self.actual_sha256 is None else str(self.actual_sha256),
            "expected_mode": self.expected_mode,
            "actual_mode": self.actual_mode,
            "diff": self.diff,
        }


@dataclass(frozen=True, slots=True, kw_only=True)
class DriftReport:
    """Immutable drift check summary separating ExitCode.DRIFT (10) from crashes (70)."""

    entries: tuple[DriftEntry, ...] = ()

    @property
    def has_drift(self) -> bool:
        """Return True when one or more drift entries were recorded."""
        return bool(self.entries)

    @property
    def exit_code(self) -> ExitCode:
        """Return ExitCode.DRIFT when drift exists, else ExitCode.OK."""
        return ExitCode.DRIFT if self.entries else ExitCode.OK

    def to_dict(self) -> dict[str, object]:
        """Serialize report to a JSON-safe dictionary envelope."""
        return {
            "has_drift": self.has_drift,
            "exit_code": int(self.exit_code),
            "entries": [entry.to_dict() for entry in self.entries],
        }


def build_modified_drift_entry(
    *,
    rel_path: SafeRelPath,
    existing_text: str,
    expected_text: str,
    actual_sha256: Sha256Hex,
    expected_sha256: Sha256Hex,
    is_secret_bearing: bool,
) -> DriftEntry:
    """Build a metadata-only MODIFIED DriftEntry without echoing preexisting file content."""
    _ = (existing_text, expected_text)
    return DriftEntry(
        rel_path=rel_path,
        kind=DriftKind.MODIFIED,
        is_secret_bearing=is_secret_bearing,
        expected_sha256=expected_sha256,
        actual_sha256=actual_sha256,
        diff=None,
    )


__all__ = [
    "DriftEntry",
    "DriftKind",
    "DriftReport",
    "build_modified_drift_entry",
]
