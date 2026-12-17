"""User-scope ``hook-trust/v1`` pin loading for ``--hook-allowlist`` / ``--trust-hook-sha256``.

Pins are operator trust, so they are acquired through trusted ``O_DIRECTORY | O_NOFOLLOW``
dirfds and ``O_NONBLOCK | O_NOFOLLOW`` leaf opens with ``fstat`` verification
(``S_ISREG``, ``st_nlink == 1``, current EUID, and private mode ``mode & 0o077 == 0``),
refusing project/worktree paths, symlinks, hardlinks, FIFOs, and unknown TOML keys.
"""

from __future__ import annotations

import os
import re
import stat
import sys
import tomllib
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Final, TypeGuard

from artagon_agent_gen.domain.errors import DomainError, ExitCode, ReasonCode
from artagon_agent_gen.shims.constants import KEBAB_SLUG_SCHEMA_PATTERN

TRUST_SCHEMA_VERSION: Final = "hook-trust/v1"
_MAX_PIN_FILE_BYTES: Final = 1_048_576
_READ_CHUNK_BYTES: Final = 65_536
_KEBAB_RE: Final = re.compile(KEBAB_SLUG_SCHEMA_PATTERN)
_SHA256_RE: Final = re.compile(r"^[0-9a-f]{64}$")
_ALLOWED_TOP_KEYS: Final[frozenset[str]] = frozenset(
    {"schema_version", "bundle_pins", "policy_ir_pins"}
)
_DARWIN_SYSTEM_LINKS: Final[frozenset[str]] = frozenset({"tmp", "var", "etc"})


def _trust_denied(message: str) -> DomainError:
    return DomainError(
        message, exit_code=ExitCode.TRUST_DENIED, reason_code=ReasonCode.TRUST_DENIED
    )


def _invalid(message: str) -> DomainError:
    return DomainError(
        message, exit_code=ExitCode.VALIDATION, reason_code=ReasonCode.VALIDATION_FAILED
    )


def _check_pin(bundle: object, digest: object) -> tuple[str, str]:
    if not isinstance(bundle, str) or len(bundle) > 64 or _KEBAB_RE.fullmatch(bundle) is None:
        raise _invalid("Hook pin bundle name must be a kebab-case slug")
    if not isinstance(digest, str) or _SHA256_RE.fullmatch(digest) is None:
        raise _invalid("Hook pin digest must be 64 lowercase hex characters")
    return bundle, digest


def parse_cli_pin(raw: str) -> tuple[str, str]:
    """Parse one ``--trust-hook-sha256 <bundle>=<64-hex>`` value."""
    bundle, sep, digest = raw.partition("=")
    if not sep:
        raise _invalid("Expected --trust-hook-sha256 <bundle>=<64-hex>")
    return _check_pin(bundle.strip(), digest.strip())


def _is_within(path: Path, root: Path) -> bool:
    return path == root or root in path.parents


def _normalize_darwin_prefix(path: Path) -> Path:
    parts = path.parts
    if (
        sys.platform == "darwin"
        and len(parts) >= 2
        and parts[0] == "/"
        and parts[1] in _DARWIN_SYSTEM_LINKS
    ):
        return Path("/private", *parts[1:])
    return path


def _check_not_in_project_roots(path: Path, project_roots: Iterable[Path]) -> None:
    norm_abs = _normalize_darwin_prefix(Path(os.path.abspath(path)))
    real = Path(os.path.realpath(path))
    for root in project_roots:
        root_abs = _normalize_darwin_prefix(Path(os.path.abspath(root)))
        root_real = Path(os.path.realpath(root))
        if _is_within(norm_abs, root_abs) or _is_within(real, root_real):
            raise _trust_denied("Project-scope hook pin files are refused; use a user-scope path")


def _verify_dir_fd_owner_mode(fd: int, *, allow_root_sticky: bool) -> None:
    st = os.fstat(fd)
    if not stat.S_ISDIR(st.st_mode):
        raise _trust_denied("Hook allowlist ancestor is not a directory")
    if st.st_uid not in {0, os.geteuid()}:
        raise _trust_denied("Hook allowlist ancestor has untrusted owner")
    mode = stat.S_IMODE(st.st_mode)
    if mode & 0o022:
        if allow_root_sticky and st.st_uid == 0 and (mode & stat.S_ISVTX):
            return
        raise _trust_denied("Hook allowlist parent directory is group/world writable")


def _open_trusted_parent_dirfd(parent_parts: Sequence[str]) -> int:
    dir_flags = os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC | os.O_NOFOLLOW
    try:
        dfd = os.open("/", os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    except OSError as exc:
        raise _trust_denied("Cannot open filesystem root for hook allowlist") from exc
    try:
        for idx, seg in enumerate(parent_parts):
            nxt = os.open(seg, dir_flags, dir_fd=dfd)
            os.close(dfd)
            dfd = nxt
            _verify_dir_fd_owner_mode(dfd, allow_root_sticky=idx < len(parent_parts) - 1)
    except DomainError:
        os.close(dfd)
        raise
    except OSError as exc:
        os.close(dfd)
        raise _trust_denied("Hook allowlist ancestor missing, symlinked, or unreadable") from exc
    return dfd


def _read_bounded_eof(fd: int) -> bytes:
    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = os.read(fd, _READ_CHUNK_BYTES)
        if not chunk:
            return b"".join(chunks)
        total += len(chunk)
        if total > _MAX_PIN_FILE_BYTES:
            raise _invalid("Hook allowlist file exceeds 1 MiB")
        chunks.append(chunk)


def _read_private_pin_file(path: Path) -> bytes:
    norm = _normalize_darwin_prefix(Path(os.path.abspath(path)))
    parts = norm.parts
    if len(parts) < 2 or parts[0] != "/":
        raise _trust_denied("Hook allowlist path must name a file")
    parent_fd = _open_trusted_parent_dirfd(parts[1:-1])
    leaf_flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(parts[-1], leaf_flags, dir_fd=parent_fd)
    except OSError as exc:
        raise _trust_denied("Hook allowlist file is missing, symlinked, or unreadable") from exc
    finally:
        os.close(parent_fd)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise _trust_denied("Hook allowlist must be a regular file (special files refused)")
        if st.st_nlink != 1:
            raise _trust_denied("Hook allowlist hardlinks are refused (st_nlink != 1)")
        if st.st_uid != os.geteuid() or (stat.S_IMODE(st.st_mode) & 0o077):
            raise _trust_denied(
                "Hook allowlist must be owned by you with private permissions (0600)"
            )
        return _read_bounded_eof(fd)
    finally:
        os.close(fd)


def _is_table(value: object) -> TypeGuard[Mapping[str, object]]:
    return isinstance(value, dict)


def _bundle_pins(document: Mapping[str, object]) -> dict[str, str]:
    unknown = set(document) - _ALLOWED_TOP_KEYS
    if unknown:
        raise _invalid(f"Hook allowlist contains unknown top-level keys: {sorted(unknown)}")
    if document.get("schema_version") != TRUST_SCHEMA_VERSION:
        raise _invalid('Hook allowlist must declare schema_version = "hook-trust/v1"')
    table = document.get("bundle_pins", {})
    if not _is_table(table):
        raise _invalid("Hook allowlist [bundle_pins] must be a table")
    pins: dict[str, str] = {}
    for key, value in table.items():
        bundle, digest = _check_pin(key, value)
        pins[bundle] = digest
    return pins


def load_hook_allowlist(path: Path, *, project_roots: Sequence[Path]) -> dict[str, str]:
    """Load ``[bundle_pins]`` from a verified private user-scope ``hook-trust/v1`` TOML file."""
    _check_not_in_project_roots(path, project_roots)
    raw = _read_private_pin_file(path)
    try:
        document = tomllib.loads(raw.decode("utf-8"))
    except (tomllib.TOMLDecodeError, UnicodeDecodeError) as exc:
        raise _invalid("Hook allowlist is not valid UTF-8 TOML 1.0") from exc
    return _bundle_pins(document)


def merge_hook_pins(
    allowlist: Path | None,
    cli_pins: Sequence[str],
    *,
    project_roots: Sequence[Path],
) -> dict[str, str] | None:
    """Merge file and CLI pins; conflicting digests for one bundle fail closed."""
    if allowlist is None and not cli_pins:
        return None
    merged = (
        {} if allowlist is None else load_hook_allowlist(allowlist, project_roots=project_roots)
    )
    for raw in cli_pins:
        bundle, digest = parse_cli_pin(raw)
        if merged.get(bundle, digest) != digest:
            raise _invalid("Conflicting hook pins for the same bundle")
        merged[bundle] = digest
    return merged


__all__ = [
    "TRUST_SCHEMA_VERSION",
    "load_hook_allowlist",
    "merge_hook_pins",
    "parse_cli_pin",
]
