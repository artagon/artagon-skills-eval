"""Two-type secret algebra (SealedSecret vs RedactedStr) and ConfinedRoot."""

from __future__ import annotations

import contextlib
import fcntl
import hmac
import os
import re
import secrets
import stat
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path
from types import TracebackType
from typing import (
    Annotated,
    Final,
    Literal,
    LiteralString,
    NoReturn,
    Protocol,
    Self,
    SupportsIndex,
    final,
    override,
)
from urllib.parse import urlsplit

from pydantic import AfterValidator, Field, GetCoreSchemaHandler, GetJsonSchemaHandler
from pydantic.json_schema import JsonSchemaValue
from pydantic_core import CoreSchema, PydanticCustomError, core_schema

__all__ = [
    "REDACTED_TEXT",
    "ConfinedRoot",
    "PathConfinementError",
    "RedactedStr",
    "SafeRelPath",
    "SealedSecret",
    "SecretScrubberPort",
    "SecretUnsealKey",
    "SecretVault",
    "static_redacted_literal",
    "validate_safe_rel_path",
]

_SEAL_GUARD: Final[object] = object()
_REDACT_CAP: Final[object] = object()
REDACTED_TEXT: Final[str] = "[REDACTED]"
_SCHEME_RE: Final[re.Pattern[str]] = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:")
_AUTH_HEADER_RE: Final[re.Pattern[str]] = re.compile(
    r"(?:Bearer|Basic)\s+\S+", re.IGNORECASE
)
_PEM_BLOCK_RE: Final[re.Pattern[str]] = re.compile(
    "-----BEGIN " + r"(?:[A-Z0-9]+ )*PRIVATE KEY(?: BLOCK)?-----"
)
_CLOEXEC: Final[int] = getattr(os, "O_CLOEXEC", 0)
_NOFOLLOW: Final[int] = getattr(os, "O_NOFOLLOW", 0)
_DIR_FLAGS: Final[int] = (
    os.O_RDONLY | _CLOEXEC | getattr(os, "O_DIRECTORY", 0) | _NOFOLLOW
)
_READ_FLAGS: Final[int] = (
    os.O_RDONLY | _CLOEXEC | _NOFOLLOW | getattr(os, "O_NONBLOCK", 0)
)
_TMP_FLAGS: Final[int] = os.O_WRONLY | os.O_CREAT | os.O_EXCL | _CLOEXEC | _NOFOLLOW


@final
@dataclass(frozen=True, slots=True)
class SecretUnsealKey:
    """Capability token minted exclusively in bootstrap.py (in-process FCIS guard)."""

    _guard: object

    def __post_init__(self) -> None:
        if self._guard is not _SEAL_GUARD:
            raise PermissionError("SecretUnsealKey may only be minted in bootstrap.py")

    def verify_capability(self) -> None:
        if self._guard is not _SEAL_GUARD:
            raise PermissionError(
                "Valid SecretUnsealKey capability required to unseal value"
            )


def _mint_secret_unseal_key() -> SecretUnsealKey:
    return SecretUnsealKey(_guard=_SEAL_GUARD)


_BOOTSTRAP_UNSEAL_MINTER: Final[Callable[[], SecretUnsealKey]] = _mint_secret_unseal_key


def _validate_sealed_secret(value: object) -> SealedSecret:
    if isinstance(value, SealedSecret):
        return value
    if isinstance(value, str) and value:
        return SealedSecret(value)
    raise PydanticCustomError(
        "sealed_secret_type", "Expected a non-empty secret string"
    )


def _mask_sealed_secret(_value: SealedSecret) -> str:
    return REDACTED_TEXT


@final
class SealedSecret:
    """Ingress vault holding raw secret text outside str; masks repr/str/dumps."""

    __slots__ = ("_raw",)
    _raw: str

    def __init__(self, raw: str) -> None:
        if not raw:
            raise ValueError("SealedSecret requires a non-empty string")
        self._raw = raw

    def unseal(self, key: SecretUnsealKey) -> str:
        if getattr(key, "_guard", None) is not _SEAL_GUARD:
            raise PermissionError(
                "Valid SecretUnsealKey capability required to unseal value"
            )
        key.verify_capability()
        return self._raw

    def constant_time_equals(self, candidate: str) -> bool:
        return hmac.compare_digest(self._raw.encode("utf-8"), candidate.encode("utf-8"))

    @override
    def __repr__(self) -> str:
        return "'[REDACTED]'"

    @override
    def __str__(self) -> str:
        return REDACTED_TEXT

    @override
    def __format__(self, format_spec: str) -> str:
        del format_spec
        return REDACTED_TEXT

    def __copy__(self) -> Self:
        return self

    def __deepcopy__(self, _memo: object) -> Self:
        return self

    @override
    def __getstate__(self) -> NoReturn:
        raise TypeError(
            "SealedSecret cannot be serialized or inspected via __getstate__"
        )

    @override
    def __reduce__(self) -> NoReturn:
        raise TypeError("SealedSecret cannot be pickled")

    @override
    def __reduce_ex__(self, _protocol: SupportsIndex, /) -> NoReturn:
        raise TypeError("SealedSecret cannot be pickled")

    @classmethod
    def __get_pydantic_core_schema__(
        cls,
        _source_type: object,
        _handler: GetCoreSchemaHandler,
    ) -> CoreSchema:
        return core_schema.no_info_plain_validator_function(
            _validate_sealed_secret,
            serialization=core_schema.plain_serializer_function_ser_schema(
                _mask_sealed_secret,
                return_schema=core_schema.str_schema(),
            ),
        )

    @classmethod
    def __get_pydantic_json_schema__(
        cls,
        _core_schema: CoreSchema,
        handler: GetJsonSchemaHandler,
    ) -> JsonSchemaValue:
        schema = handler(core_schema.str_schema(min_length=1))
        schema["format"] = "password"
        schema["writeOnly"] = True
        return schema


def _validate_redacted_instance(value: object) -> RedactedStr:
    if isinstance(value, RedactedStr):
        return value
    raise PydanticCustomError(
        "unminted_redacted_str",
        "RedactedStr is output-only; mint via SecretVault or static_redacted_literal",
    )


def _unpickle_redacted_str(raw: str) -> RedactedStr:
    return SecretVault().scrub(raw)


@final
class RedactedStr(str):
    """Output-only post-scrubber string witness safe for wire and JSON Schema."""

    __slots__ = ()

    def __new__(cls, value: str, *, _cap: object) -> Self:
        if _cap is not _REDACT_CAP:
            raise TypeError(
                "Mint RedactedStr via SecretVault.scrub() or static_redacted_literal()"
            )
        return super().__new__(cls, value)

    def __copy__(self) -> Self:
        return self

    def __deepcopy__(self, _memo: object) -> Self:
        return self

    @override
    def __reduce__(self) -> tuple[Callable[[str], RedactedStr], tuple[str]]:
        return (_unpickle_redacted_str, (str(self),))

    @classmethod
    def __get_pydantic_core_schema__(
        cls,
        _source_type: object,
        _handler: GetCoreSchemaHandler,
    ) -> CoreSchema:
        return core_schema.no_info_plain_validator_function(
            _validate_redacted_instance,
            serialization=core_schema.plain_serializer_function_ser_schema(
                str,
                return_schema=core_schema.str_schema(),
            ),
        )

    @classmethod
    def __get_pydantic_json_schema__(
        cls,
        _core_schema: CoreSchema,
        handler: GetJsonSchemaHandler,
    ) -> JsonSchemaValue:
        schema = handler(core_schema.str_schema())
        schema["readOnly"] = True
        return schema


def static_redacted_literal(message: LiteralString) -> RedactedStr:
    """Mint RedactedStr from a constant LiteralString (enforced by ast-grep)."""
    return RedactedStr(message, _cap=_REDACT_CAP)


class SecretScrubberPort(Protocol):
    """Effect port transforming arbitrary text into a scrubbed RedactedStr witness."""

    def scrub(self, raw: str) -> RedactedStr: ...


@final
class SecretVault:
    """Exact-value and pattern scrubber minting RedactedStr witnesses."""

    __slots__ = ("_exact_values", "_min_len")

    def __init__(self, exact_secrets: Iterable[str] = (), *, min_len: int = 6) -> None:
        self._min_len: int = min_len
        cleaned = {s for s in exact_secrets if len(s) >= min_len and s != REDACTED_TEXT}
        self._exact_values: tuple[str, ...] = tuple(
            sorted(cleaned, key=len, reverse=True)
        )

    def register_exact_secrets(self, values: tuple[str, ...]) -> None:
        merged = set(self._exact_values) | {
            s for s in values if len(s) >= self._min_len and s != REDACTED_TEXT
        }
        self._exact_values = tuple(sorted(merged, key=len, reverse=True))

    def scrub(self, raw: str) -> RedactedStr:
        out = raw
        for secret_val in self._exact_values:
            if secret_val in out:
                out = out.replace(secret_val, REDACTED_TEXT)
        if _PEM_BLOCK_RE.search(out):
            out = REDACTED_TEXT
        elif _AUTH_HEADER_RE.search(out):
            out = _AUTH_HEADER_RE.sub(REDACTED_TEXT, out)
        return RedactedStr(out, _cap=_REDACT_CAP)


def _has_control_bytes(value: str) -> bool:
    return any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in value)


def _has_invalid_segments(value: str) -> bool:
    return any(seg in ("", ".", "..") for seg in value.split("/"))


def validate_safe_rel_path(value: str) -> str:
    """Validate relative POSIX path rejecting URI schemes, controls, and '..'."""
    if (
        not value
        or value.startswith(("/", "~"))
        or "\\" in value
        or _has_control_bytes(value)
    ):
        raise ValueError(
            "Expected relative POSIX path without control bytes or backslashes"
        )
    if (
        _SCHEME_RE.match(value)
        or urlsplit(value).scheme
        or _has_invalid_segments(value)
    ):
        raise ValueError(
            "URI schemes, drive prefixes, and dot/empty segments are forbidden"
        )
    return value


SafeRelPath = Annotated[
    str,
    Field(min_length=1, max_length=512),
    AfterValidator(validate_safe_rel_path),
]


class PathConfinementError(PermissionError):
    """Raised when a path fails confinement, regular-file, or max_bytes checks."""


def _write_all_bytes(fd: int, payload: bytes) -> None:
    view = memoryview(payload)
    offset = 0
    while offset < len(view):
        written = os.write(fd, view[offset:])
        if written <= 0:
            raise OSError("os.write returned zero bytes during atomic file write")
        offset += written


def _read_bounded_fd(fd: int, max_bytes: int) -> bytes:
    st = os.fstat(fd)
    if not stat.S_ISREG(st.st_mode):
        raise PathConfinementError("Confined target must be a regular file")
    if st.st_size > max_bytes:
        raise PathConfinementError(
            f"File exceeds max_bytes ({st.st_size} > {max_bytes})"
        )
    flags = fcntl.fcntl(fd, fcntl.F_GETFL)
    _ = fcntl.fcntl(fd, fcntl.F_SETFL, flags & ~getattr(os, "O_NONBLOCK", 0))
    chunks: list[bytes] = []
    total = 0
    while chunk := os.read(fd, 65536):
        total += len(chunk)
        if total > max_bytes:
            raise PathConfinementError(f"Stream exceeded max_bytes ({max_bytes})")
        chunks.append(chunk)
    return b"".join(chunks)


def _stage_and_replace_file(
    dir_fd: int,
    leaf: str,
    payload: bytes,
    mode: Literal[0o600, 0o644],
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


def _mkdir_if_missing(dir_fd: int, seg: str) -> bool:
    try:
        os.mkdir(seg, 0o700, dir_fd=dir_fd)
    except FileExistsError:
        return False
    return True


@final
class ConfinedRoot:
    """Context-managed O_DIRECTORY | O_NOFOLLOW descriptor blocking symlink escapes."""

    __slots__ = ("_canon_root", "_root_fd")
    _canon_root: Path
    _root_fd: int | None

    def __init__(self, trusted_root: Path) -> None:
        root_st = os.lstat(trusted_root)
        if stat.S_ISLNK(root_st.st_mode) or not stat.S_ISDIR(root_st.st_mode):
            raise PathConfinementError(
                "Trusted root must be an existing non-symlink directory"
            )
        self._canon_root = Path(os.path.realpath(trusted_root))
        self._root_fd = os.open(self._canon_root, _DIR_FLAGS)

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        _exc_type: type[BaseException] | None,
        _exc: BaseException | None,
        _tb: TracebackType | None,
    ) -> None:
        self.close()

    def close(self) -> None:
        if self._root_fd is not None:
            fd, self._root_fd = self._root_fd, None
            os.close(fd)

    def _require_root_fd(self) -> int:
        if self._root_fd is None:
            raise PathConfinementError("ConfinedRoot is already closed")
        return self._root_fd

    def _step_parent_dir(self, dir_parts: tuple[str, ...], *, create: bool) -> int:
        cur_fd = os.dup(self._require_root_fd())
        try:
            for seg in dir_parts:
                created = _mkdir_if_missing(cur_fd, seg) if create else False
                next_fd = os.open(seg, _DIR_FLAGS, dir_fd=cur_fd)
                os.close(cur_fd)
                cur_fd = next_fd
                if created:
                    os.fchmod(cur_fd, 0o700)
            return cur_fd
        except BaseException:
            os.close(cur_fd)
            raise

    def read_regular_bytes(
        self, rel_path: str, *, max_bytes: int = 16_777_216
    ) -> bytes:
        parts = tuple(validate_safe_rel_path(rel_path).split("/"))
        parent_fd = self._step_parent_dir(parts[:-1], create=False)
        try:
            file_fd = os.open(parts[-1], _READ_FLAGS, dir_fd=parent_fd)
            try:
                return _read_bounded_fd(file_fd, max_bytes)
            finally:
                os.close(file_fd)
        finally:
            os.close(parent_fd)

    def write_atomic(
        self,
        rel_path: str,
        payload: bytes,
        *,
        mode: Literal[0o600, 0o644] = 0o600,
    ) -> Path:
        parts = tuple(validate_safe_rel_path(rel_path).split("/"))
        parent_fd = self._step_parent_dir(parts[:-1], create=True)
        try:
            _stage_and_replace_file(parent_fd, parts[-1], payload, mode)
        finally:
            os.close(parent_fd)
        return self._canon_root.joinpath(*parts)
