"""Stage the public Nix inputs before Nix captures a source tree (ADR-0006)."""

from __future__ import annotations

import hashlib
import json
import os
import secrets
import shutil
import stat
import tempfile
from contextlib import suppress
from pathlib import Path
from typing import Final

from expression import Error, Ok

from artagon_eval_core.domain.errors import EvalResult, IsolationTamperError
from artagon_eval_core.domain.primitives import static_redacted_literal
from artagon_eval_core.domain.types import FrozenModel

FORBIDDEN_ROOT_NAMES: Final[frozenset[str]] = frozenset(
    {
        ".env",
        ".venv",
        ".beads",
        ".ntm",
        "scratch",
        "logs",
        "candidates",
        "results",
        "holdouts",
        "private",
        "auth",
    }
)
STAGE_MANIFEST_NAME: Final[str] = "stage-manifest.json"
PUBLIC_SOURCE_ALLOWLIST: Final[tuple[str, ...]] = (
    "flake.nix",
    "flake.lock",
    "pyproject.toml",
    "README.md",
    "examples",
    "scripts",
    "skills",
    "src",
    "nix/locked-versions.json",
    *(
        f"packages/artagon-eval-{name}/{part}"
        for name in (
            "core",
            "skills",
            "waza",
            "dspy",
            "skillopt",
            "evoskill",
            "skillspec",
            "observability",
        )
        for part in ("pyproject.toml", "src")
    ),
    "packages/artagon-eval-core/tests",
    "packages/artagon-eval-skills/tests",
    "tests",
)
_CACHE_NAMES: Final[frozenset[str]] = frozenset(
    {"__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache", ".hypothesis"}
)
_DIR_FLAGS: Final[int] = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW


class StageFile(FrozenModel):
    """Identity of one staged regular file."""

    path: str
    sha256: str


class StageManifest(FrozenModel):
    """Location and content identities for the completed private stage."""

    stage_dir: Path
    files: tuple[StageFile, ...]


def _open_directory(path: Path) -> int:
    """Open each absolute path component without following links."""
    absolute = Path(os.path.abspath(path))
    fd = os.open(absolute.anchor, _DIR_FLAGS)
    try:
        for part in absolute.parts[1:]:
            child = os.open(part, _DIR_FLAGS, dir_fd=fd)
            os.close(fd)
            fd = child
    except BaseException:
        os.close(fd)
        raise
    else:
        return fd


def _identity(info: os.stat_result) -> tuple[int, int, int, int, int, int, int]:
    return (
        info.st_dev,
        info.st_ino,
        info.st_mode,
        info.st_nlink,
        info.st_size,
        info.st_mtime_ns,
        info.st_ctime_ns,
    )


def _check_entry(src: int, name: str, expected: os.stat_result) -> None:
    if _identity(os.stat(name, dir_fd=src, follow_symlinks=False)) != _identity(expected):
        raise ValueError


def _check_file(opened: os.stat_result, before: os.stat_result) -> None:
    if not stat.S_ISREG(opened.st_mode) or opened.st_nlink != 1:
        raise ValueError
    if _identity(opened) != _identity(before):
        raise ValueError


def _copy_file(src: int, dst: int, name: str, relative: str, before: os.stat_result) -> StageFile:
    source = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=src)
    try:
        opened = os.fstat(source)
        _check_file(opened, before)
        target = os.open(
            name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=dst
        )
        try:
            digest = hashlib.sha256()
            while chunk := os.read(source, 1024 * 1024):
                digest.update(chunk)
                view = memoryview(chunk)
                while view:
                    written = os.write(target, view)
                    if written <= 0:
                        raise OSError
                    view = view[written:]
            if _identity(os.fstat(source)) != _identity(opened):
                raise ValueError
            _check_entry(src, name, opened)
            return StageFile(path=relative, sha256=digest.hexdigest())
        finally:
            os.close(target)
    finally:
        os.close(source)


def _forbidden_name(name: str) -> bool:
    # `holdout` as a dot-delimited name component (`*.holdout.*`, `holdout.*`, `*.holdout`).
    lowered = name.lower()
    return (
        lowered in FORBIDDEN_ROOT_NAMES
        or lowered == ".agents"
        or lowered.startswith(".env.")
        or ".holdout." in f".{lowered}."
    )


def _skipped(relative: str, entry: str) -> bool:
    """Skip caches and, under the exported `skills/` tree only, any holdout-named entry."""
    skill_holdout = relative.split("/")[0] == "skills" and "holdout" in entry.lower()
    return entry in _CACHE_NAMES or skill_holdout


def _copy_entry(src: int, dst: int, name: str, relative: str, records: list[StageFile]) -> None:
    if _forbidden_name(name):
        raise ValueError
    before = os.stat(name, dir_fd=src, follow_symlinks=False)
    if stat.S_ISREG(before.st_mode):
        records.append(_copy_file(src, dst, name, relative, before))
        return
    if not stat.S_ISDIR(before.st_mode):
        raise ValueError
    child = os.open(name, _DIR_FLAGS, dir_fd=src)
    try:
        if _identity(os.fstat(child)) != _identity(before):
            raise ValueError
        os.mkdir(name, 0o700, dir_fd=dst)
        target = os.open(name, _DIR_FLAGS, dir_fd=dst)
        try:
            for entry in sorted(os.listdir(child)):
                if not _skipped(relative, entry):
                    _copy_entry(child, target, entry, f"{relative}/{entry}", records)
            if _identity(os.fstat(child)) != _identity(before):
                raise ValueError
            _check_entry(src, name, before)
        finally:
            os.close(target)
    finally:
        os.close(child)


def _copy_allowed(root: int, stage: int, records: list[StageFile]) -> None:
    for relative in PUBLIC_SOURCE_ALLOWLIST:
        parts = relative.split("/")
        source = os.dup(root)
        target = os.dup(stage)
        try:
            for part in parts[:-1]:
                next_source = os.open(part, _DIR_FLAGS, dir_fd=source)
                os.close(source)
                source = next_source
                with suppress(FileExistsError):
                    os.mkdir(part, 0o700, dir_fd=target)
                next_target = os.open(part, _DIR_FLAGS, dir_fd=target)
                os.close(target)
                target = next_target
            _copy_entry(source, target, parts[-1], relative, records)
        finally:
            os.close(source)
            os.close(target)


def _write_manifest(stage: int, records: list[StageFile]) -> None:
    payload = {"files": [{"path": entry.path, "sha256": entry.sha256} for entry in records]}
    mode = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
    fd = os.open(STAGE_MANIFEST_NAME, mode, 0o600, dir_fd=stage)
    with os.fdopen(fd, "w", encoding="utf-8") as stream:
        json.dump(payload, stream, separators=(",", ":"), sort_keys=True)
        _ = stream.write("\n")


def _same_directory(parent: int, name: str, expected: os.stat_result) -> bool:
    try:
        current = os.stat(name, dir_fd=parent, follow_symlinks=False)
    except FileNotFoundError:
        return False
    same_id = (current.st_dev, current.st_ino) == (expected.st_dev, expected.st_ino)
    return stat.S_ISDIR(current.st_mode) and same_id


def _populate_stage(
    parent: int, stage_path: Path, source: int, original: os.stat_result
) -> StageManifest:
    name = stage_path.name
    os.mkdir(name, 0o700, dir_fd=parent)
    created = os.stat(name, dir_fd=parent, follow_symlinks=False)
    try:
        stage = os.open(name, _DIR_FLAGS, dir_fd=parent)
        try:
            if _identity(os.fstat(stage)) != _identity(created):
                raise ValueError
            os.fchmod(stage, 0o700)
            records: list[StageFile] = []
            _copy_allowed(source, stage, records)
            if _identity(os.fstat(source)) != _identity(original):
                raise ValueError
            records.sort(key=lambda entry: entry.path)
            _write_manifest(stage, records)
            if not _same_directory(parent, name, created):
                raise ValueError
            return StageManifest(stage_dir=stage_path, files=tuple(records))
        finally:
            os.close(stage)
    except BaseException:
        if _same_directory(parent, name, created):
            shutil.rmtree(name, dir_fd=parent)
        raise


def _stage(root: Path, destination: Path) -> StageManifest:
    root_path = Path(os.path.abspath(root))
    stage_path = Path(os.path.abspath(destination))
    if os.path.commonpath((root_path, stage_path)) == str(root_path):
        raise ValueError
    source = _open_directory(root_path)
    try:
        original = os.fstat(source)
        parent = _open_directory(stage_path.parent)
        try:
            return _populate_stage(parent, stage_path, source, original)
        finally:
            os.close(parent)
    finally:
        os.close(source)


def stage_environment(
    repo_root: Path, *, stage_dir: Path | None = None
) -> EvalResult[StageManifest]:
    """Create a fresh stage or return a redacted isolation failure."""
    if stage_dir is None:
        parent = Path(os.path.realpath(tempfile.gettempdir()))
        stage_dir = parent / f"artagon-eval-stage-{secrets.token_hex(16)}"
    try:
        return Ok(_stage(repo_root, stage_dir))
    except (OSError, ValueError):
        return Error(
            IsolationTamperError(
                reason_code="adr0006_stage_failed",
                message=static_redacted_literal("ADR-0006 staging failed or source is unsafe"),
            )
        )
