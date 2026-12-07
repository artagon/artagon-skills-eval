"""Public filesystem effect contract."""

from __future__ import annotations

import hashlib
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from threading import Lock

from expression import Error, Ok
from pydantic import TypeAdapter, ValidationError

from artagon_eval_core.domain.errors import EvalResult, IsolationTamperError
from artagon_eval_core.domain.primitives import (
    ConfinedScratchPath,
    RelativeRepoPath,
    parse_campaign_id,
    static_redacted_literal,
)
from artagon_eval_core.ports.effects import (
    FilesystemPort,
)

__all__ = ["FilesystemPort"]


def _failure[T](reason: str) -> EvalResult[T]:
    return Error(
        IsolationTamperError(
            reason_code=reason, message=static_redacted_literal("Test port rejected operation")
        )
    )


class FakeFilesystemPort(FilesystemPort):
    def __init__(self) -> None:
        self.files: dict[Path, bytes] = {}
        self.directories: set[Path] = set()
        self.symlinks: set[Path] = set()
        self._locks: dict[Path, Lock] = {}
        self._guard = Lock()

    def _safe(self, path: Path) -> bool:
        return ".." not in path.parts and self.symlinks.isdisjoint((path, *path.parents))

    def resolve_contained(self, root: Path, rel_path: RelativeRepoPath) -> EvalResult[Path]:
        try:
            path = root / TypeAdapter(RelativeRepoPath).validate_python(rel_path, strict=True)
        except ValidationError:
            return _failure("invalid_relative_path")
        return Ok(path) if self._safe(path) else _failure("unsafe_path")

    def confine_scratch_dir(
        self, repo_root: Path, run_dir_arg: str | Path, *, create: bool = True
    ) -> EvalResult[ConfinedScratchPath]:
        path = repo_root / run_dir_arg
        try:
            confined = ConfinedScratchPath.from_validated(
                repo_root, path, parse_campaign_id(path.name)
            )
        except ValueError:
            return _failure("invalid_scratch_root")
        if (
            not self._safe(path)
            or path in self.files
            or (not create and path not in self.directories)
        ):
            return _failure("unsafe_path")
        self.directories.add(path)
        return Ok(confined)

    def read_regular_bytes(self, path: Path, *, max_bytes: int = 16_777_216) -> EvalResult[bytes]:
        data = self.files.get(path)
        if data is None or not self._safe(path) or len(data) > max_bytes:
            return _failure("read_rejected")
        return Ok(data)

    def read_regular_utf8(self, path: Path, *, max_bytes: int = 1_048_576) -> EvalResult[str]:
        try:
            return self.read_regular_bytes(path, max_bytes=max_bytes).map(
                lambda b: b.decode("utf-8")
            )
        except UnicodeDecodeError:
            return _failure("invalid_utf8")

    def atomic_write_0600(self, path: Path, data: bytes) -> EvalResult[None]:
        if not self._safe(path) or path in self.directories:
            return _failure("unsafe_path")
        self.files[path] = data
        return Ok(None)

    def create_private_dir_0700(self, path: Path) -> EvalResult[Path]:
        if not self._safe(path) or path in self.files:
            return _failure("unsafe_path")
        self.directories.add(path)
        return Ok(path)

    def remove_confined_tree(self, target: Path, *, boundary: Path) -> EvalResult[None]:
        if not self._safe(target) or boundary not in target.parents:
            return _failure("unsafe_remove")
        paths = self.files.keys() | self.directories | self.symlinks
        for path in paths:
            if path.is_relative_to(target):
                _ = self.files.pop(path, None)
                self.directories.discard(path)
                self.symlinks.discard(path)
        return Ok(None)

    def sha256_regular_file(self, path: Path) -> EvalResult[str]:
        if path not in self.files or not self._safe(path):
            return _failure("hash_rejected")
        return Ok(hashlib.sha256(self.files[path]).hexdigest())

    @contextmanager
    def exclusive_lock(self, lock_path: Path) -> Generator[EvalResult[None]]:
        if not self._safe(lock_path):
            yield _failure("unsafe_lock")
            return
        with self._guard:
            lock = self._locks.setdefault(lock_path, Lock())
        with lock:
            yield Ok(None)
