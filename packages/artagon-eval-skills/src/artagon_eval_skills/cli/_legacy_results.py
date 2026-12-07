"""Read-only verification of hash-bound `legacy_corrections.json` audit manifests."""

from __future__ import annotations

import hashlib
import hmac
import re
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Final, TypeGuard

from expression import Error, Ok

from artagon_eval_core.domain.errors import EvalResult
from artagon_eval_core.shell.custody_fs import PosixFilesystemPort
from artagon_eval_skills.contracts._common import (
    has_control_chars,
    is_json_object,
    schema_error,
)
from artagon_eval_skills.contracts._io import (
    decode_json_text,
    read_json_file,
    result_schema_validator,
    validate_result_schema,
)

__all__ = ["LEGACY_MANIFEST_NAME", "audit_legacy_manifests"]

LEGACY_MANIFEST_NAME: Final[str] = "legacy_corrections.json"
_LEGACY_SCHEMA: Final[str] = "artagon/skill-eval-legacy-corrections/v1"
_CHECK_RECEIPT_RE: Final[re.Pattern[str]] = re.compile(
    r"^(?:answers-([a-z0-9][a-z0-9_-]*?)-(?:with|without)|trigger-([a-z0-9][a-z0-9_-]*))\.json(?:\s|$)"
)


def _is_str_map(value: object) -> TypeGuard[Mapping[str, object]]:
    return is_json_object(value) and all(isinstance(key, str) for key in value)


def _is_obj_list(value: object) -> TypeGuard[Sequence[object]]:
    return isinstance(value, list)


def _validate_manifest_schema(raw: object) -> EvalResult[Mapping[str, object]]:
    if has_control_chars(raw) or not _is_str_map(raw):
        return Error(schema_error("invalid_legacy_manifest"))
    if raw.get("schema") != _LEGACY_SCHEMA:
        return Error(schema_error("unexpected_legacy_manifest_schema"))
    return result_schema_validator().bind(
        lambda validator: (
            Ok(raw)
            if validate_result_schema(raw, validator)
            else Error(schema_error("legacy_manifest_schema_failed"))
        )
    )


def _walk_lane_tables(value: object, table: str, tables: dict[str, set[str]]) -> None:
    if _is_str_map(value):
        lane = value.get("lane")
        if isinstance(lane, str):
            tables.setdefault(table, set()).add(lane)
        for item in value.values():
            _walk_lane_tables(item, table, tables)
    elif _is_obj_list(value):
        for item in value:
            _walk_lane_tables(item, table, tables)


def _declared_lanes(document: Mapping[str, object]) -> list[str] | None:
    raw_lanes = document.get("lanes", [])
    if not _is_obj_list(raw_lanes):
        return None
    lanes: list[str] = []
    for item in raw_lanes:
        if not _is_str_map(item):
            return None
        lane = item.get("lane")
        if not isinstance(lane, str):
            return None
        lanes.append(lane)
    lanes.sort()
    return lanes if len(lanes) == len(set(lanes)) else None


def _check_receipts(document: Mapping[str, object], tables: dict[str, set[str]]) -> bool:
    raw_check = document.get("check", [])
    if not _is_obj_list(raw_check):
        return False
    for receipt in raw_check:
        if not isinstance(receipt, str):
            return False
        matched = _CHECK_RECEIPT_RE.match(receipt)
        if matched is None:
            return False
        lane = matched.group(1) or matched.group(2)
        tables.setdefault("check", set()).add(lane)
    return True


def _legacy_lanes(
    document: Mapping[str, object],
) -> tuple[list[str], dict[str, list[str]]] | None:
    declared = _declared_lanes(document)
    if declared is None:
        return None
    tables: dict[str, set[str]] = {}
    for key in ("selection", "behavior", "trigger"):
        section = document.get(key)
        if _is_str_map(section):
            tables[key] = set(section)
    for key, value in document.items():
        if key != "lanes":
            _walk_lane_tables(value, key, tables)
    if not _check_receipts(document, tables):
        return None
    declared_set = set(declared)
    undeclared = {
        key: sorted(names - declared_set)
        for key, names in sorted(tables.items())
        if names - declared_set
    }
    return declared, undeclared


def _legacy_partial(document: Mapping[str, object]) -> tuple[bool, bool | None]:
    partial = document.get("partial")
    if partial is not None and type(partial) is not bool:
        return False, None
    if document.get("status") == "partial":
        if partial is False:
            return False, None
        return True, True
    return True, partial


def _entry_matches_historical(
    plugin: str, entry: Mapping[str, object], historical: Mapping[str, object]
) -> bool:
    if "schema" in historical:
        return False
    declared_plugin = entry.get("declared_plugin")
    if (
        historical.get("plugin") != declared_plugin
        or declared_plugin not in (None, plugin)
        or historical.get("cli") != entry.get("declared_cli")
    ):
        return False
    lanes = _legacy_lanes(historical)
    partial_ok, partial_value = _legacy_partial(historical)
    if lanes is None or not partial_ok:
        return False
    declared, undeclared = lanes
    return (
        entry.get("declared_lanes") == declared
        and entry.get("undeclared_lane_tables") == undeclared
        and entry.get("partial") is partial_value
    )


def _check_historical_file(
    target: Path,
    data: bytes,
    expected_sha: str,
    plugin: str,
    entry: Mapping[str, object],
) -> EvalResult[Path]:
    digest = hashlib.sha256(data).hexdigest()
    if not hmac.compare_digest(digest.encode("ascii"), expected_sha.encode("ascii")):
        return Error(schema_error("legacy_summary_sha256_mismatch"))
    try:
        decoded = data.decode("utf-8")
    except UnicodeDecodeError:
        return Error(schema_error("unreadable_json_file"))
    loaded = decode_json_text(decoded)
    if isinstance(loaded, Error):
        return Error(loaded.error)
    if not _is_str_map(loaded.ok) or not _entry_matches_historical(plugin, entry, loaded.ok):
        return Error(schema_error("legacy_correction_mismatch"))
    return Ok(target)


def _verify_entry(
    fs: PosixFilesystemPort,
    root: Path,
    manifest_dir: Path,
    plugin: str,
    entry: object,
    audited: set[Path],
) -> EvalResult[Path]:
    if not _is_str_map(entry):
        return Error(schema_error("invalid_legacy_entry"))
    filename, expected_sha = entry.get("file"), entry.get("sha256")
    if not isinstance(filename, str) or not isinstance(expected_sha, str):
        return Error(schema_error("invalid_legacy_entry"))
    if Path(filename).is_absolute():
        return Error(schema_error("invalid_legacy_entry"))
    try:
        rel = (manifest_dir / filename).relative_to(root).as_posix()
    except ValueError:
        return Error(schema_error("invalid_legacy_entry"))
    resolved = fs.resolve_contained(root, rel)
    if isinstance(resolved, Error):
        return resolved
    target = resolved.ok
    if target.name == LEGACY_MANIFEST_NAME or target in audited:
        return Error(schema_error("duplicate_or_recursive_legacy_entry"))
    return fs.read_regular_bytes(target).bind(
        lambda data: _check_historical_file(target, data, expected_sha, plugin, entry)
    )


def _verify_manifest(
    fs: PosixFilesystemPort, root: Path, manifest_path: Path, audited: set[Path]
) -> EvalResult[None]:
    parsed = read_json_file(manifest_path).bind(_validate_manifest_schema)
    if isinstance(parsed, Error):
        return Error(parsed.error)
    doc = parsed.ok
    plugin, files = doc.get("plugin"), doc.get("files")
    if not isinstance(plugin, str) or not _is_obj_list(files):
        return Error(schema_error("invalid_legacy_manifest"))
    expected_dirs = (
        root / "evals" / "results",
        root / "plugins" / plugin / "evals" / "results",
    )
    if manifest_path.name != LEGACY_MANIFEST_NAME or manifest_path.parent not in expected_dirs:
        return Error(schema_error("legacy_manifest_location_invalid"))
    for entry in files:
        checked = _verify_entry(fs, root, manifest_path.parent, plugin, entry, audited)
        if isinstance(checked, Error):
            return Error(checked.error)
        audited.add(checked.ok)
    return Ok(None)


def _collect_manifests(
    fs: PosixFilesystemPort, root: Path, paths: tuple[Path, ...]
) -> EvalResult[tuple[Path, ...]]:
    candidates: set[Path] = set()
    for path in paths:
        if path.name == LEGACY_MANIFEST_NAME:
            candidates.add(path)
        sibling = path.parent / LEGACY_MANIFEST_NAME
        if sibling.is_symlink() or sibling.exists():
            candidates.add(sibling)
    confined: list[Path] = []
    for candidate in sorted(candidates):
        try:
            rel = candidate.relative_to(root).as_posix()
        except ValueError:
            return Error(schema_error("legacy_manifest_location_invalid"))
        checked = fs.resolve_contained(root, rel)
        if isinstance(checked, Error):
            return Error(checked.error)
        confined.append(checked.ok)
    return Ok(tuple(confined))


def audit_legacy_manifests(
    fs: PosixFilesystemPort, root: Path, paths: tuple[Path, ...]
) -> EvalResult[tuple[frozenset[Path], frozenset[Path]]]:
    """Validate every discovered `legacy_corrections.json` and its hash-bound historical files."""
    discovered = _collect_manifests(fs, root, paths)
    if isinstance(discovered, Error):
        return Error(discovered.error)
    audited: set[Path] = set()
    for manifest in discovered.ok:
        checked = _verify_manifest(fs, root, manifest, audited)
        if isinstance(checked, Error):
            return Error(checked.error)
    return Ok((frozenset(discovered.ok), frozenset(audited)))
