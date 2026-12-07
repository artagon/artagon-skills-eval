"""Confined descriptor-relative reads, discovery, and atomic artifact replacement."""

from __future__ import annotations

import errno
import os
import secrets
import stat
from collections.abc import Generator
from contextlib import ExitStack, contextmanager
from pathlib import Path, PurePath
from typing import Final

_DIR: Final = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
_READ: Final = os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW
_MAX_READ_BYTES: Final = 4 * 1024 * 1024


class UnsafePathError(ValueError):
    """A path escaped the tree or named a symlink or special file."""


def _parts(path: PurePath) -> tuple[str, ...]:
    if path.is_absolute() or ".." in path.parts:
        msg = "Expected a confined relative path"
        raise UnsafePathError(msg)
    return path.parts


def _open_dir(parent: int, name: str, *, create: bool) -> int:
    try:
        return os.open(name, _DIR, dir_fd=parent)
    except FileNotFoundError:
        if not create:
            raise
    try:
        os.mkdir(name, 0o755, dir_fd=parent)
    except FileExistsError:
        return os.open(name, _DIR, dir_fd=parent)
    return os.open(name, _DIR, dir_fd=parent)


@contextmanager
def _walk(fd: int, path: PurePath, *, create: bool = False) -> Generator[int, None, None]:
    with ExitStack() as stack:
        for name in _parts(path):
            fd = _open_dir(fd, name, create=create)
            _ = stack.callback(os.close, fd)
        yield fd


def _read(parent: int, name: str) -> bytes:
    fd = os.open(name, _READ, dir_fd=parent)
    with os.fdopen(fd, "rb") as stream:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            msg = "Expected a regular file"
            raise UnsafePathError(msg)
        data = stream.read(_MAX_READ_BYTES + 1)
    if len(data) > _MAX_READ_BYTES:
        msg = "Input exceeds the maximum size"
        raise UnsafePathError(msg)
    return data


def _missing_or_read(parent: int, name: str) -> bytes | None:
    try:
        return _read(parent, name)
    except FileNotFoundError:
        return None


def _replace(parent: int, name: str, content: bytes) -> None:
    temp = f".skill-eval-{secrets.token_hex(16)}.tmp"
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
    fd = os.open(temp, flags, 0o600, dir_fd=parent)
    installed = False
    try:
        with os.fdopen(fd, "wb") as stream:
            _ = stream.write(content)
            stream.flush()
            os.fsync(fd)
        os.replace(temp, name, src_dir_fd=parent, dst_dir_fd=parent)
        installed = True
        os.fsync(parent)
    finally:
        if not installed:
            os.unlink(temp, dir_fd=parent)


class ConfinedTree:
    def __init__(self, root: Path, fd: int) -> None:
        self.root = root
        self._fd = fd

    def require_directory(self, path: PurePath) -> None:
        with _walk(self._fd, path) as directory:
            _ = os.fstat(directory)

    def read_optional(self, path: PurePath) -> bytes | None:
        _ = _parts(path)
        try:
            with _walk(self._fd, path.parent) as parent:
                return _missing_or_read(parent, path.name)
        except FileNotFoundError:
            return None

    def write(self, path: PurePath, content: bytes) -> bool:
        _ = _parts(path)
        with _walk(self._fd, path.parent, create=True) as parent:
            if _missing_or_read(parent, path.name) == content:
                return False
            _replace(parent, path.name, content)
            return True

    def entries(self, path: PurePath) -> tuple[tuple[str, int], ...]:
        with ExitStack() as stack:
            try:
                directory = stack.enter_context(_walk(self._fd, path))
            except FileNotFoundError:
                return ()
            return tuple(
                (name, os.stat(name, dir_fd=directory, follow_symlinks=False).st_mode)
                for name in sorted(os.listdir(directory))
            )

    def _children(self, path: PurePath) -> tuple[PurePath, ...]:
        found: list[PurePath] = []
        for name, mode in self.entries(path):
            if stat.S_ISLNK(mode):
                msg = "Symlink in skill discovery"
                raise UnsafePathError(msg)
            if stat.S_ISDIR(mode):
                found.append(path / name)
        return tuple(found)

    def discover(self, skills_dir: Path | None) -> tuple[PurePath, ...]:
        if skills_dir is not None:
            if skills_dir.is_absolute() and not skills_dir.is_relative_to(self.root):
                msg = "Skills directory is outside the repository"
                raise UnsafePathError(msg)
            relative = skills_dir.relative_to(self.root) if skills_dir.is_absolute() else skills_dir
            with _walk(self._fd, relative):
                return self._children(relative)
        found = list(self._children(PurePath("skills")))
        for plugin in self._children(PurePath("plugins")):
            found.extend(self._children(plugin / "skills"))
        return tuple(sorted(found))


@contextmanager
def open_tree(root: Path) -> Generator[ConfinedTree, None, None]:
    root = root.resolve(strict=True)
    try:
        with ExitStack() as stack:
            anchor = os.open(root.anchor, _DIR)
            _ = stack.callback(os.close, anchor)
            fd = stack.enter_context(_walk(anchor, root.relative_to(root.anchor)))
            yield ConfinedTree(root, fd)
    except OSError as exc:
        if exc.errno in (errno.ELOOP, errno.ENOTDIR, errno.EISDIR):
            msg = "Expected a confined path without symlinks"
            raise UnsafePathError(msg) from exc
        raise
