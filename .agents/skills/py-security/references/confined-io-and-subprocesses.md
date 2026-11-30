# Confined I/O, Subprocesses & Cryptography

## Table of Contents

- [1. Why `Path.resolve()` Fails Under Symlink TOCTOU](#1-why-pathresolve-fails-under-symlink-toctou)
- [2. `SafeRelPath` & `dir_fd` Atomic Replacement (`os.fsync(dir_fd)`)](#2-saferelpath--dir_fd-atomic-replacement-osfsyncdir_fd)
- [3. Hardened Process-Group Subprocess Isolation](#3-hardened-process-group-subprocess-isolation)
- [4. Password Hashing (`argon2-cffi`) & CSPRNG Tokens (`secrets`)](#4-password-hashing-argon2-cffi--csprng-tokens-secrets)
- [5. Structural Antipatterns (`sec-no-unsafe-exec-or-deser`, `sec-no-insecure-temp-or-weak-hash`)](#5-structural-antipatterns-sec-no-unsafe-exec-or-deser-sec-no-insecure-temp-or-weak-hash)

## 1. Why `Path.resolve()` Fails Under Symlink TOCTOU

Checking `candidate.resolve().is_relative_to(root.resolve())` followed by `candidate.read_bytes()` or `candidate.write_bytes()` validates the string path at `t0` and re-traverses filesystem dentries by pathname at `t1`. An untrusted writer or archive extractor swapping an intermediate directory for a symlink between `t0` and `t1` escapes `root`.

`ConfinedRoot` (full context-managed implementation in `assets/sealed_values.py`) eliminates pathname re-resolution:
1. `os.lstat(trusted_root)` rejects symlink roots; `os.path.realpath(trusted_root)` resolves OS parent aliases once (such as macOS `/var` -> `/private/var`), and `os.open(..., O_RDONLY | O_CLOEXEC | O_DIRECTORY | O_NOFOLLOW)` pins the root directory inode as an open descriptor.
2. Each relative segment in `SafeRelPath` steps via `os.open(seg, O_RDONLY | O_CLOEXEC | O_DIRECTORY | O_NOFOLLOW, dir_fd=cur_fd)` (calling `os.fchmod(cur_fd, 0o700)` **only** on newly created subdirectories, never mutating permissions on `trusted_root` or pre-existing parent directories); symlinks fail in kernel space (`ELOOP`).
3. Reads open leaves with `O_RDONLY | O_CLOEXEC | O_NOFOLLOW | O_NONBLOCK` so named FIFOs never hang before `os.fstat(fd)` verifies `stat.S_ISREG(st.st_mode)` and `max_bytes`.
4. Atomic writes stage `.leaf.<16hex>.tmp` inside `parent_fd` with `O_WRONLY | O_CREAT | O_EXCL | O_CLOEXEC | O_NOFOLLOW`, call `os.fchmod(tmp_fd, mode)` (`0o600` default) + `os.fsync(tmp_fd)`, atomically swap via `os.replace(..., src_dir_fd=parent_fd, dst_dir_fd=parent_fd)`, and call **`os.fsync(parent_fd)`** for crash-durable directory entries.

## 2. `SafeRelPath` & `dir_fd` Atomic Replacement (`os.fsync(dir_fd)`)

Every helper stays at **`Radon CC <= 6`** (see `assets/sealed_values.py` for the full `ConfinedRoot` class):

```python recipe tier=2 requires=3.12
from __future__ import annotations

import contextlib
import fcntl
import os
import re
import secrets
import stat
from typing import Annotated, Final, Literal
from urllib.parse import urlsplit

from pydantic import AfterValidator, Field

_SCHEME_RE: Final[re.Pattern[str]] = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:")
_CLOEXEC: Final[int] = getattr(os, "O_CLOEXEC", 0)
_NOFOLLOW: Final[int] = getattr(os, "O_NOFOLLOW", 0)
_READ_FLAGS: Final[int] = (
    os.O_RDONLY | _CLOEXEC | _NOFOLLOW | getattr(os, "O_NONBLOCK", 0)
)
_TMP_FLAGS: Final[int] = os.O_WRONLY | os.O_CREAT | os.O_EXCL | _CLOEXEC | _NOFOLLOW


class PathConfinementError(PermissionError):
    """Raised when a relative path or descriptor violates confinement invariants."""


def _has_control_bytes(value: str) -> bool:
    return any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in value)


def _has_dot_or_empty_segment(value: str) -> bool:
    return any(seg in ("", ".", "..") for seg in value.split("/"))


def validate_safe_rel_path(value: str) -> str:
    if (
        not value
        or value.startswith(("/", "~"))
        or "\\" in value
        or _has_control_bytes(value)
    ):
        raise ValueError(
            "Expected relative POSIX path without backslashes or control bytes"
        )
    if (
        _SCHEME_RE.match(value)
        or urlsplit(value).scheme
        or _has_dot_or_empty_segment(value)
    ):
        raise ValueError(
            "URI schemes, drive prefixes, and empty/dot segments are forbidden"
        )
    return value


SafeRelPath = Annotated[
    str, Field(min_length=1, max_length=512), AfterValidator(validate_safe_rel_path)
]


def _write_all_bytes(fd: int, payload: bytes) -> None:
    view = memoryview(payload)
    offset = 0
    while offset < len(view):
        written = os.write(fd, view[offset:])
        if written <= 0:
            raise OSError("Short write returned zero bytes")
        offset += written


def read_regular_from_dir_fd(
    dir_fd: int, leaf: str, *, max_bytes: int = 16_777_216
) -> bytes:
    fd = os.open(leaf, _READ_FLAGS, dir_fd=dir_fd)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_size > max_bytes:
            raise PathConfinementError("Target must be a regular file within max_bytes")
        flags = fcntl.fcntl(fd, fcntl.F_GETFL)
        _ = fcntl.fcntl(fd, fcntl.F_SETFL, flags & ~getattr(os, "O_NONBLOCK", 0))
        chunks: list[bytes] = []
        total = 0
        while chunk := os.read(fd, 65536):
            total += len(chunk)
            if total > max_bytes:
                raise PathConfinementError(f"Stream grew past max_bytes ({max_bytes})")
            chunks.append(chunk)
        return b"".join(chunks)
    finally:
        os.close(fd)


def write_atomic_in_dir_fd(
    dir_fd: int,
    leaf: str,
    payload: bytes,
    *,
    mode: Literal[0o600, 0o644] = 0o600,
) -> None:
    tmp_name = f".{leaf}.{secrets.token_hex(8)}.tmp"
    raw_fd = os.open(tmp_name, _TMP_FLAGS, mode, dir_fd=dir_fd)
    closed = False
    replaced = False
    try:
        try:
            _write_all_bytes(raw_fd, payload)
            os.fchmod(raw_fd, mode)
            os.fsync(raw_fd)
            closed = True
            os.close(raw_fd)
        finally:
            if not closed:
                os.close(raw_fd)
        os.replace(tmp_name, leaf, src_dir_fd=dir_fd, dst_dir_fd=dir_fd)
        replaced = True
        os.fsync(dir_fd)
    finally:
        if not replaced:
            with contextlib.suppress(FileNotFoundError):
                os.unlink(tmp_name, dir_fd=dir_fd)
```

## 3. Hardened Process-Group Subprocess Isolation

Never invoke `shell=True`, never interpolate user paths before `"--"`, never pass full `os.environ`, and always place children in a dedicated session (`start_new_session=True`) so `os.killpg(proc.pid, signal.SIGKILL)` reaps grandchildren on timeout or cancellation:

```python recipe tier=2 requires=3.12
from __future__ import annotations

import contextlib
import os
import shutil
import signal
import subprocess
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Final

_SAFE_ENV_KEYS: Final[tuple[str, ...]] = ("PATH", "LANG", "LC_ALL", "HOME", "TMPDIR")


@dataclass(frozen=True, slots=True, kw_only=True)
class SubprocessOutcome:
    returncode: int
    stdout: bytes
    stderr: bytes


def build_minimal_env(
    source_env: Mapping[str, str],
    extra_env: Mapping[str, str] | None = None,
) -> dict[str, str]:
    clean = {k: source_env[k] for k in _SAFE_ENV_KEYS if k in source_env}
    clean.setdefault("LC_ALL", "C.UTF-8")
    if extra_env:
        clean.update(extra_env)
    return clean


def safe_cli_positional_arg(raw_arg: str) -> str:
    if "\x00" in raw_arg:
        raise ValueError("NUL bytes are forbidden in subprocess arguments")
    return f"./{raw_arg}" if raw_arg.startswith("-") else raw_arg


def run_isolated_command(
    executable: str,
    fixed_flags: Sequence[str],
    positional_operands: Sequence[str],
    *,
    cwd: Path,
    source_env: Mapping[str, str],
    stdin_payload: bytes = b"",
    timeout_seconds: float = 15.0,
) -> SubprocessOutcome:
    resolved_bin = shutil.which(executable)
    if resolved_bin is None:
        raise FileNotFoundError(f"Executable not found on PATH: {executable}")
    if any("\x00" in op for op in positional_operands):
        raise ValueError("NUL byte in positional operand")
    argv = [resolved_bin, *fixed_flags, "--", *positional_operands]
    proc = subprocess.Popen(
        argv,
        cwd=cwd,
        env=build_minimal_env(source_env),
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        shell=False,
        start_new_session=True,
    )
    try:
        out, err = proc.communicate(input=stdin_payload, timeout=timeout_seconds)
    except BaseException:
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(proc.pid, signal.SIGKILL)
        _ = proc.wait()
        raise
    return SubprocessOutcome(returncode=proc.returncode, stdout=out, stderr=err)
```

## 4. Password Hashing (`argon2-cffi`) & CSPRNG Tokens (`secrets`)

Use `argon2.PasswordHasher` (Argon2id) for password verifiers with dummy-hash timing protection and `secrets.token_urlsafe(32)` (`256` bits of OS CSPRNG entropy) for bearer/reset tokens (HTTP JWT/session dependencies belong to `py-fastapi`):

```python recipe tier=2 requires=3.12
from __future__ import annotations

import contextlib
import hashlib
import hmac
import secrets
from dataclasses import dataclass
from typing import Final

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

_HASHER: Final[PasswordHasher] = PasswordHasher(
    time_cost=3, memory_cost=65536, parallelism=4
)
_DUMMY_HASH: Final[str] = _HASHER.hash("dummy-constant-time-mitigation-value")


@dataclass(frozen=True, slots=True)
class PasswordCheckResult:
    authenticated: bool
    upgraded_hash: str | None = None


def verify_and_upgrade_password(
    stored_hash: str | None, candidate_password: str
) -> PasswordCheckResult:
    if stored_hash is None:
        with contextlib.suppress(VerifyMismatchError):
            _ = _HASHER.verify(_DUMMY_HASH, candidate_password)
        return PasswordCheckResult(authenticated=False)
    try:
        _ = _HASHER.verify(stored_hash, candidate_password)
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return PasswordCheckResult(authenticated=False)
    refreshed = (
        _HASHER.hash(candidate_password)
        if _HASHER.check_needs_rehash(stored_hash)
        else None
    )
    return PasswordCheckResult(authenticated=True, upgraded_hash=refreshed)


def mint_hashed_api_token() -> tuple[str, str]:
    raw_token = secrets.token_urlsafe(32)
    digest = hashlib.sha256(raw_token.encode("ascii")).hexdigest()
    return raw_token, digest


def verify_hashed_api_token(candidate_token: str, stored_sha256_hex: str) -> bool:
    candidate_hex = hashlib.sha256(candidate_token.encode("utf-8")).hexdigest()
    return hmac.compare_digest(candidate_hex, stored_sha256_hex)
```

## 5. Structural Antipatterns (`sec-no-unsafe-exec-or-deser`, `sec-no-insecure-temp-or-weak-hash`)

```python antipattern rule=sec-no-unsafe-exec-or-deser
import pickle
import subprocess

# BAD: arbitrary code execution via pickle deserialization and shell=True command string
loaded_state = pickle.loads(untrusted_payload)
subprocess.run(f"tar -xf {archive_path}", shell=True, check=True)
```

```python antipattern rule=sec-no-insecure-temp-or-weak-hash
import hashlib
import random
import tempfile

# BAD: predictable PRNG token, TOCTOU mktemp pathname, and MD5 without usedforsecurity=False
reset_code = random.choice(["1000", "2000", "3000"])
scratch_path = tempfile.mktemp(suffix=".json")
checksum = hashlib.md5(b"payload").hexdigest()
```
