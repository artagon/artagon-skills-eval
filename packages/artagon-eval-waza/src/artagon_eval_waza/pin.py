"""Packaged Waza `artagon/tool-pin/v1` manifest: lazy load and pinned-binary verification."""

from __future__ import annotations

import hashlib
import hmac
import os
import re
import shutil
import tempfile
from importlib import resources
from pathlib import Path
from typing import Annotated, Final, Literal

from expression import Error, Ok
from pydantic import Field, StringConstraints
from rpds import HashTrieMap

from artagon_eval_core.domain.errors import EvalResult, parse_model
from artagon_eval_core.domain.primitives import NonEmptyStr, Sha256Hex
from artagon_eval_core.domain.types import FrozenModel, PersistentMap, empty_persistent_map
from artagon_eval_core.ports.effects import (
    FilesystemPort,
    SubprocessPort,
    SubprocessRequest,
    SubprocessResult,
)
from artagon_eval_core.shell.cassette_io import parse_json_text, thaw_json
from artagon_eval_waza._errors import binary_missing_error, schema_error, tamper_error

__all__ = [
    "WAZA_PINNED_VERSION",
    "WazaBinaryReceipt",
    "WazaPin",
    "load_waza_pin",
    "parse_waza_pin",
    "verify_waza_binary",
]

WAZA_PINNED_VERSION: Final[str] = "0.41.0"
_PIN_PACKAGE: Final[str] = "artagon_eval_waza"
_PIN_RESOURCE: Final[str] = "waza_pin.json"
_PROBE_ENV: Final[tuple[tuple[str, str], ...]] = (
    ("PATH", "/usr/bin:/bin"),
    ("LC_ALL", "C"),
    ("LANG", "C"),
    ("NO_COLOR", "1"),
)
_PROBE_TIMEOUT_SECONDS: Final[float] = 10.0

CommitSha = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{40}$")]


class WazaPin(FrozenModel):
    """Strict `artagon/tool-pin/v1` Waza pin; `artifacts` maps `<platform>` to a SHA-256."""

    pin_schema: Literal["artagon/tool-pin/v1"] = Field(alias="schema")
    tool: Literal["waza"]
    upstream_repo: NonEmptyStr
    tag: Literal["v0.41.0"]
    version: Literal["0.41.0"]
    commit: CommitSha
    license: Literal["MIT"]
    outcome_schema_version: Literal["1.0"]
    version_flag: NonEmptyStr = "--version"
    version_regex: NonEmptyStr
    sha256_verification: Literal["required_artifact_map"]
    artifacts: PersistentMap[str, Sha256Hex] = Field(default_factory=empty_persistent_map)


class WazaBinaryReceipt(FrozenModel):
    binary: Path
    sha256: Sha256Hex
    staging_dir: Path
    version: Literal["0.41.0"] = "0.41.0"


def parse_waza_pin(text: str) -> EvalResult[WazaPin]:
    return (
        parse_json_text(text)
        .bind(lambda value: parse_model(WazaPin, thaw_json(value)))
        .map_error(lambda _err: schema_error("invalid_waza_pin"))
    )


def load_waza_pin() -> EvalResult[WazaPin]:
    """Read the packaged pin through `importlib.resources` on demand (never at import time)."""
    try:
        resource = resources.files(_PIN_PACKAGE).joinpath(_PIN_RESOURCE)
        text = resource.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return Error(schema_error("invalid_waza_pin"))
    return parse_waza_pin(text)


def discard_staging(path: Path) -> bool:
    try:
        shutil.rmtree(path)
    except FileNotFoundError:
        return True
    except OSError:
        return False
    else:
        return True


def _verify_digest(
    fs: FilesystemPort, binary: Path, expected: Sha256Hex
) -> EvalResult[tuple[Path, Sha256Hex, Path]]:
    if not binary.is_absolute():
        return Error(tamper_error("dependency_version_mismatch"))

    def stage(data: bytes) -> EvalResult[tuple[Path, Sha256Hex, Path]]:
        digest = hashlib.sha256(data).hexdigest()
        if not hmac.compare_digest(digest.encode("ascii"), expected.encode("ascii")):
            return Error(tamper_error("pin_sha256_mismatch"))
        staging_dir: Path | None = None
        try:
            staging_dir = Path(tempfile.mkdtemp(prefix="waza-verified-"))
            staged = staging_dir / binary.name
            fd = os.open(staged, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o500)
            with os.fdopen(fd, "wb") as handle:
                _ = handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
            os.chmod(staged, 0o500)
            return Ok((staged, digest, staging_dir))
        except OSError:
            if staging_dir is not None:
                _ = discard_staging(staging_dir)
            return Error(tamper_error("dependency_version_mismatch"))

    return fs.read_regular_bytes(binary, max_bytes=268_435_456).bind(stage)


def _check_version(pin: WazaPin, result: SubprocessResult) -> EvalResult[None]:
    if result.timed_out or result.returncode != 0:
        return Error(tamper_error("dependency_version_mismatch"))
    try:
        matched = re.search(pin.version_regex, result.stdout, re.MULTILINE)
    except re.error:
        return Error(schema_error("invalid_waza_pin"))
    return Ok(None) if matched else Error(tamper_error("dependency_version_mismatch"))


def _probe_version(subprocess: SubprocessPort, pin: WazaPin, binary: Path) -> EvalResult[None]:
    request = SubprocessRequest(
        argv=(str(binary), pin.version_flag),
        cwd=binary.parent,
        env=HashTrieMap(dict(_PROBE_ENV)),
        timeout_seconds=_PROBE_TIMEOUT_SECONDS,
    )
    return subprocess.run(request).bind(lambda result: _check_version(pin, result))


def verify_waza_binary(
    fs: FilesystemPort,
    subprocess: SubprocessPort,
    pin: WazaPin,
    *,
    path_env: str,
    platform_key: str,
) -> EvalResult[WazaBinaryReceipt]:
    """Hash the resolved binary against the platform pin BEFORE executing its version probe."""
    expected = pin.artifacts.get(platform_key)
    if expected is None:
        return Error(tamper_error("waza_pin_artifact_missing"))

    def verify(binary: Path) -> EvalResult[WazaBinaryReceipt]:
        def probe(staged: tuple[Path, Sha256Hex, Path]) -> EvalResult[WazaBinaryReceipt]:
            checked = _probe_version(subprocess, pin, staged[0])
            if isinstance(checked, Error):
                if not discard_staging(staged[2]):
                    return Error(tamper_error("waza_binary_cleanup_failed"))
                return Error(checked.error)
            return Ok(WazaBinaryReceipt(binary=staged[0], sha256=staged[1], staging_dir=staged[2]))

        return _verify_digest(fs, binary, expected).bind(probe)

    located = subprocess.which("waza", path_env=path_env)
    if isinstance(located, Error):
        return Error(binary_missing_error())
    return verify(located.ok)
