"""Confined journal reader and strict schema/target validator for workspace rules WAL."""

from __future__ import annotations

import base64
import binascii
import errno
import hashlib
import json
import os
import re
import stat
from collections.abc import Mapping
from types import MappingProxyType
from typing import Final, cast

from artagon_agent_gen.domain.errors import DomainError, ExitCode, ReasonCode
from artagon_agent_gen.domain.templates.codex_execpolicy import RULE_SLUG_RE
from artagon_agent_gen.domain.templates.workspace_rules import (
    OUT_OF_BOUNDS_DOC_NAMES,
    WORKSPACE_RULE_TARGET_DIRS,
)
from artagon_agent_gen.shell._fs_ops import READ_OPEN_FLAGS, map_os_error
from artagon_agent_gen.shell.templates._workspace_rules_fs import WORKSPACE_RULE_FILE_MODE
from artagon_agent_gen.shell.templates._workspace_rules_wal_io import (
    JOURNAL_FILE_NAME,
    MAX_JOURNAL_BYTES,
    WAL_JOURNAL_VERSION,
    WalEntryRecord,
)

_HEX64_RE: Final[re.Pattern[str]] = re.compile(r"^[0-9a-f]{64}$")
_TARGET_EXT_BY_DIR: Final[Mapping[str, str]] = MappingProxyType(
    {
        ".claude/rules": ".md",
        ".agents/rules": ".md",
        ".codex/rules": ".rules",
    }
)
_V1_ENTRY_KEYS: Final[frozenset[str]] = frozenset(
    {
        "rel_path",
        "target_dir",
        "leaf_name",
        "expected_post_sha256",
        "expected_mode",
        "absent",
        "preimage_bytes_b64",
        "preimage_sha256",
        "preimage_mode",
        "preimage_dev",
        "preimage_ino",
    }
)
_V2_ENTRY_KEYS: Final[frozenset[str]] = _V1_ENTRY_KEYS | frozenset({"staged_dev", "staged_ino"})


def journal_io_error(message: str) -> DomainError:
    """Build a typed IO_CONFIG error for corrupt or malformed WAL journal records."""
    return DomainError(
        message,
        exit_code=ExitCode.IO_CONFIG,
        reason_code=ReasonCode.IO_CONFIG_ERROR,
    )


def _path_safety_error(message: str) -> DomainError:
    return DomainError(
        message,
        exit_code=ExitCode.PATH_SAFETY,
        reason_code=ReasonCode.PATH_SAFETY_VIOLATION,
    )


def _is_nonneg_int(value: object) -> bool:
    return type(value) is int and value >= 0


def _reject_duplicate_json_keys(pairs: list[tuple[str, object]]) -> dict[str, object]:
    out: dict[str, object] = {}
    for key, value in pairs:
        if key in out:
            raise journal_io_error(f"Duplicate JSON key in WAL journal: {key}")
        out[key] = value
    return out


def _check_safe_leaf_name(leaf_name: object, expected_ext: str) -> str:
    if not isinstance(leaf_name, str) or not leaf_name:
        raise _path_safety_error("WAL journal leaf_name failed single-segment confinement")
    bad_chars = ("/", "\\", "\x00")
    if (
        any(ch in leaf_name for ch in bad_chars)
        or leaf_name in (".", "..")
        or leaf_name in OUT_OF_BOUNDS_DOC_NAMES
    ):
        raise _path_safety_error("WAL journal leaf_name failed single-segment confinement")
    if not leaf_name.endswith(expected_ext):
        raise _path_safety_error("WAL journal leaf_name extension does not match target_dir")
    if RULE_SLUG_RE.fullmatch(leaf_name[: -len(expected_ext)]) is None:
        raise _path_safety_error("WAL journal leaf_name is not a canonical rule slug")
    return leaf_name


def _validate_target_fields(item: Mapping[str, object]) -> tuple[str, str, str]:
    target_dir = item.get("target_dir")
    if not isinstance(target_dir, str) or target_dir not in WORKSPACE_RULE_TARGET_DIRS:
        raise _path_safety_error("WAL journal target_dir is outside closed 3-directory allowlist")
    leaf_name = _check_safe_leaf_name(item.get("leaf_name"), _TARGET_EXT_BY_DIR[target_dir])
    canonical_rel = f"{target_dir}/{leaf_name}"
    if item.get("rel_path") != canonical_rel:
        raise _path_safety_error("WAL journal rel_path does not match target_dir/leaf_name")
    return canonical_rel, target_dir, leaf_name


def _decode_verified_preimage_b64(pre_b64: str, pre_sha: str, rel_path: str) -> None:
    try:
        decoded = base64.b64decode(pre_b64.encode("ascii"), validate=True)
    except (UnicodeEncodeError, ValueError, binascii.Error) as exc:
        raise journal_io_error(f"Corrupt base64 preimage in WAL record {rel_path}") from exc
    if hashlib.sha256(decoded).hexdigest() != pre_sha:
        raise journal_io_error(f"Corrupt preimage digest in WAL record {rel_path}")


def _check_preimage_types(
    pre_b64: object,
    pre_sha: object,
    pre_mode: object,
    pre_dev: object,
    pre_ino: object,
    rel_path: str,
) -> tuple[str, str, int, int, int]:
    if not isinstance(pre_b64, str) or not isinstance(pre_sha, str):
        raise journal_io_error(f"Malformed preimage metadata in WAL record {rel_path}")
    if _HEX64_RE.fullmatch(pre_sha) is None:
        raise journal_io_error(f"Malformed preimage metadata in WAL record {rel_path}")
    if not (_is_nonneg_int(pre_mode) and _is_nonneg_int(pre_dev) and _is_nonneg_int(pre_ino)):
        raise journal_io_error(f"Malformed preimage metadata in WAL record {rel_path}")
    mode_int = cast("int", pre_mode)
    if mode_int > 0o7777 or (mode_int & 0o7000) != 0:
        raise _path_safety_error(f"Unsafe preimage mode in WAL record {rel_path}")
    return pre_b64, pre_sha, mode_int, cast("int", pre_dev), cast("int", pre_ino)


def _validate_preimage_fields(
    item: Mapping[str, object], *, absent: bool, rel_path: str
) -> tuple[str | None, str | None, int | None, int | None, int | None]:
    fields = (
        item.get("preimage_bytes_b64"),
        item.get("preimage_sha256"),
        item.get("preimage_mode"),
        item.get("preimage_dev"),
        item.get("preimage_ino"),
    )
    if absent:
        if any(val is not None for val in fields):
            raise journal_io_error(f"Absent WAL record {rel_path} must not carry preimage fields")
        return None, None, None, None, None
    pre_b64, pre_sha, mode_int, pre_dev, pre_ino = _check_preimage_types(*fields, rel_path)
    _decode_verified_preimage_b64(pre_b64, pre_sha, rel_path)
    return pre_b64, pre_sha, mode_int, pre_dev, pre_ino


def _extract_staged_identity(
    item: Mapping[str, object], version: int, rel_path: str
) -> tuple[int | None, int | None]:
    if version == 1:
        return None, None
    s_dev, s_ino = item.get("staged_dev"), item.get("staged_ino")
    if not _is_nonneg_int(s_dev) or not _is_nonneg_int(s_ino):
        raise journal_io_error(f"Invalid staged identity in WAL v2 record {rel_path}")
    return cast("int", s_dev), cast("int", s_ino)


def _decode_wal_record(raw_item: object, version: int) -> WalEntryRecord:
    if not isinstance(raw_item, dict):
        raise journal_io_error("WAL journal entry must be a JSON object")
    item = cast("dict[str, object]", raw_item)
    expected_keys = _V2_ENTRY_KEYS if version == WAL_JOURNAL_VERSION else _V1_ENTRY_KEYS
    if frozenset(item) != expected_keys:
        raise journal_io_error(f"WAL journal entry keys do not match version {version} schema")
    rel_path, target_dir, leaf_name = _validate_target_fields(item)
    post_sha, expected_mode, absent = (
        item.get("expected_post_sha256"),
        item.get("expected_mode"),
        item.get("absent"),
    )
    if not isinstance(post_sha, str) or _HEX64_RE.fullmatch(post_sha) is None:
        raise journal_io_error(f"Invalid expected_post_sha256 in WAL record {rel_path}")
    if type(expected_mode) is not int or expected_mode != WORKSPACE_RULE_FILE_MODE:
        raise _path_safety_error(f"Disallowed expected_mode in WAL record {rel_path}")
    if type(absent) is not bool:
        raise journal_io_error(f"Invalid absent flag in WAL record {rel_path}")
    staged_dev, staged_ino = _extract_staged_identity(item, version, rel_path)
    pre_b64, pre_sha, pre_mode, pre_dev, pre_ino = _validate_preimage_fields(
        item, absent=absent, rel_path=rel_path
    )
    return WalEntryRecord(
        rel_path=rel_path,
        target_dir=target_dir,
        leaf_name=leaf_name,
        expected_post_sha256=post_sha,
        expected_mode=expected_mode,
        staged_dev=staged_dev,
        staged_ino=staged_ino,
        absent=absent,
        preimage_bytes_b64=pre_b64,
        preimage_sha256=pre_sha,
        preimage_mode=pre_mode,
        preimage_dev=pre_dev,
        preimage_ino=pre_ino,
    )


def parse_journal_entries(raw: bytes) -> tuple[WalEntryRecord, ...]:
    """Parse and strictly validate every WAL journal record (v2 or legacy v1) before mutation."""
    try:
        parsed = cast(
            "object",
            json.loads(raw.decode("utf-8"), object_pairs_hook=_reject_duplicate_json_keys),
        )
    except (ValueError, RecursionError) as exc:
        raise journal_io_error("Corrupt workspace rules recovery journal") from exc
    if not isinstance(parsed, dict):
        raise journal_io_error("Workspace rules recovery journal root must be a JSON object")
    doc = cast("dict[str, object]", parsed)
    version = doc.get("version")
    raw_entries = doc.get("entries")
    if (
        frozenset(doc) != frozenset({"version", "entries"})
        or type(version) is not int
        or version not in (1, WAL_JOURNAL_VERSION)
        or not isinstance(raw_entries, list)
    ):
        raise journal_io_error("Unsupported workspace rules recovery journal schema")
    records = tuple(_decode_wal_record(item, version) for item in cast("list[object]", raw_entries))
    if len({rec.rel_path for rec in records}) != len(records):
        raise journal_io_error("WAL journal contains duplicate target paths")
    return records


def _read_bounded_journal_fd(jfd: int) -> bytes:
    chunks: list[bytes] = []
    total = 0
    while total <= MAX_JOURNAL_BYTES:
        chunk = os.read(jfd, min(65_536, MAX_JOURNAL_BYTES - total + 1))
        if not chunk:
            break
        chunks.append(chunk)
        total += len(chunk)
    if total > MAX_JOURNAL_BYTES:
        raise journal_io_error("Workspace rules recovery journal exceeds maximum size")
    return b"".join(chunks)


def read_confined_journal_bytes(state_fd: int, root_dev: int) -> bytes | None:
    """Open journal.json with O_NOFOLLOW and verify regular/single-link/owner/private/size."""
    try:
        jfd = os.open(JOURNAL_FILE_NAME, READ_OPEN_FLAGS, dir_fd=state_fd)
    except FileNotFoundError:
        return None
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise _path_safety_error("Refusing symlinked workspace rules recovery journal") from exc
        raise map_os_error(exc, JOURNAL_FILE_NAME) from exc
    try:
        st = os.fstat(jfd)
        is_safe = (
            stat.S_ISREG(st.st_mode)
            and st.st_dev == root_dev
            and st.st_uid == os.geteuid()
            and st.st_nlink == 1
            and (stat.S_IMODE(st.st_mode) & 0o077) == 0
        )
        if not is_safe:
            raise _path_safety_error(
                "Workspace rules recovery journal failed private regular-file confinement"
            )
        return _read_bounded_journal_fd(jfd)
    except OSError as exc:
        raise map_os_error(exc, JOURNAL_FILE_NAME) from exc
    finally:
        os.close(jfd)


__all__ = [
    "MAX_JOURNAL_BYTES",
    "journal_io_error",
    "parse_journal_entries",
    "read_confined_journal_bytes",
]
