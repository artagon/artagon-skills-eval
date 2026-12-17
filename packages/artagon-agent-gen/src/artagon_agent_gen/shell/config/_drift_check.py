"""Read-only drift classification helpers for ConfigPlan across all 6 DriftKind variants."""

from __future__ import annotations

import hashlib
import json
import tomllib
from collections.abc import Mapping
from typing import cast

from artagon_agent_gen.domain.config.drift import (
    DriftEntry,
    DriftKind,
    build_modified_drift_entry,
)
from artagon_agent_gen.domain.config.plan import PlannedFile
from artagon_agent_gen.domain.config.strategy import AdditiveJsonObject, OwnedTomlTables
from artagon_agent_gen.domain.errors import DomainError, ReasonCode
from artagon_agent_gen.domain.primitives import FileMode, RawSha256Hex, Sha256Hex
from artagon_agent_gen.ports.filesystem import (
    ConfinedRoot,
    ExistingFileSnapshot,
    FilesystemPort,
)
from artagon_agent_gen.shell.config.toml_merge import validate_existing_toml_ownership
from artagon_agent_gen.shims.parsing import DuplicateJsonKeyError, loads_json_unique_keys


def sha256_hex(data: bytes) -> Sha256Hex:
    """Compute typed lowercase SHA-256 hex digest for raw bytes."""
    return RawSha256Hex(hashlib.sha256(data).hexdigest())


def _is_json_planned(planned: PlannedFile) -> bool:
    return any(isinstance(op, AdditiveJsonObject) for op in planned.operations) or str(
        planned.destination.rel_path
    ).lower().endswith(".json")


def _find_toml_strategy(planned: PlannedFile) -> OwnedTomlTables | None:
    for op in planned.operations:
        if isinstance(op, OwnedTomlTables):
            return op
    return None


def parse_structured_existing(
    planned: PlannedFile,
    raw_bytes: bytes,
) -> tuple[str | None, Mapping[str, object] | None, bool]:
    """Decode and parse existing bytes; returns (text, structured_mapping, is_malformed)."""
    try:
        text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError:
        return None, None, True
    toml_op = _find_toml_strategy(planned)
    if toml_op is not None or str(planned.destination.rel_path).lower().endswith(".toml"):
        try:
            parsed_toml = (
                validate_existing_toml_ownership(raw_bytes, toml_op)
                if toml_op is not None
                else cast("dict[str, object]", tomllib.loads(text))
            )
        except (DomainError, tomllib.TOMLDecodeError):
            return text, None, True
        return text, parsed_toml, False
    if _is_json_planned(planned):
        try:
            parsed_json = loads_json_unique_keys(text)
        except (DuplicateJsonKeyError, ValueError, json.JSONDecodeError):
            return text, None, True
        if not isinstance(parsed_json, dict):
            return text, None, True
        return text, cast("dict[str, object]", parsed_json), False
    return text, None, False


def build_drift_for_modified(
    planned: PlannedFile,
    snapshot: ExistingFileSnapshot,
    existing_text: str,
    existing_mapping: Mapping[str, object] | None,
    expected_sha: Sha256Hex,
    expected_mode: FileMode,
) -> DriftEntry:
    """Build a metadata-only MODIFIED DriftEntry (zero preexisting byte leakage)."""
    _ = existing_mapping
    rel_path = planned.destination.rel_path
    actual_sha = snapshot.sha256 or sha256_hex(snapshot.content or b"")
    entry = build_modified_drift_entry(
        rel_path=rel_path,
        existing_text=existing_text,
        expected_text=planned.content,
        actual_sha256=actual_sha,
        expected_sha256=expected_sha,
        is_secret_bearing=planned.is_secret_bearing,
    )
    return DriftEntry(
        rel_path=entry.rel_path,
        kind=entry.kind,
        is_secret_bearing=entry.is_secret_bearing,
        expected_sha256=entry.expected_sha256,
        actual_sha256=entry.actual_sha256,
        expected_mode=expected_mode,
        actual_mode=snapshot.mode,
        diff=None,
    )


def _read_snapshot_or_symlink_drift(
    planned: PlannedFile,
    root: ConfinedRoot,
    fs: FilesystemPort,
    *,
    expected_sha: Sha256Hex,
    expected_mode: FileMode,
) -> tuple[ExistingFileSnapshot | None, DriftEntry | None]:
    rel_path = planned.destination.rel_path
    try:
        return fs.read_regular_snapshot(root, rel_path), None
    except DomainError as exc:
        if exc.reason_code is ReasonCode.SYMLINK_REJECTED:
            return None, DriftEntry(
                rel_path=rel_path,
                kind=DriftKind.SYMLINK_REJECTED,
                is_secret_bearing=planned.is_secret_bearing,
                expected_sha256=expected_sha,
                expected_mode=expected_mode,
                diff=None,
            )
        raise


def _classify_existing_snapshot(
    planned: PlannedFile,
    snapshot: ExistingFileSnapshot,
    *,
    expected_bytes: bytes,
    expected_sha: Sha256Hex,
    expected_mode: FileMode,
) -> DriftEntry | None:
    rel_path = planned.destination.rel_path
    raw_content = snapshot.content if snapshot.content is not None else b""
    actual_sha = snapshot.sha256 or sha256_hex(raw_content)
    existing_text, existing_map, is_malformed = parse_structured_existing(planned, raw_content)
    if is_malformed or existing_text is None:
        return DriftEntry(
            rel_path=rel_path,
            kind=DriftKind.MALFORMED_EXISTING,
            is_secret_bearing=planned.is_secret_bearing,
            expected_sha256=expected_sha,
            actual_sha256=actual_sha,
            expected_mode=expected_mode,
            actual_mode=snapshot.mode,
            diff=None,
        )
    if raw_content != expected_bytes:
        return build_drift_for_modified(
            planned, snapshot, existing_text, existing_map, expected_sha, expected_mode
        )
    if snapshot.mode is not None and snapshot.mode != expected_mode:
        return DriftEntry(
            rel_path=rel_path,
            kind=DriftKind.MODE_CHANGED,
            is_secret_bearing=planned.is_secret_bearing,
            expected_sha256=expected_sha,
            actual_sha256=actual_sha,
            expected_mode=expected_mode,
            actual_mode=snapshot.mode,
            diff=None,
        )
    return None


def classify_planned_file_drift(
    planned: PlannedFile,
    root: ConfinedRoot,
    fs: FilesystemPort,
    *,
    expected_mode: FileMode,
) -> DriftEntry | None:
    """Classify one PlannedFile against disk state without mutating disk."""
    expected_bytes = planned.content.encode("utf-8")
    expected_sha = sha256_hex(expected_bytes)
    snapshot, symlink_drift = _read_snapshot_or_symlink_drift(
        planned, root, fs, expected_sha=expected_sha, expected_mode=expected_mode
    )
    if symlink_drift is not None:
        return symlink_drift
    if snapshot is None or not snapshot.exists or snapshot.content is None:
        return DriftEntry(
            rel_path=planned.destination.rel_path,
            kind=DriftKind.MISSING,
            is_secret_bearing=planned.is_secret_bearing,
            expected_sha256=expected_sha,
            expected_mode=expected_mode,
        )
    return _classify_existing_snapshot(
        planned,
        snapshot,
        expected_bytes=expected_bytes,
        expected_sha=expected_sha,
        expected_mode=expected_mode,
    )


__all__ = [
    "build_drift_for_modified",
    "classify_planned_file_drift",
    "parse_structured_existing",
    "sha256_hex",
]
