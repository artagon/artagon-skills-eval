"""Symlink-hostile read-only skill tree scanning shared by the Tier-1/2 linters."""

from __future__ import annotations

import errno
import json
import os
import stat
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Final, Literal, TypeGuard

import yaml
from expression import NOTHING, Option, Some

from artagon_eval_core.domain.primitives import RedactedStr
from artagon_eval_core.ports.effects import SecretScrubberPort
from artagon_eval_skills.lint.models import LintFinding, LintSeverity, LintTier, make_finding

FileState = Literal["text", "binary", "symlink", "oversize", "unreadable"]

MAX_SCAN_BYTES: Final[int] = 1_048_576
MAX_SCAN_FILES: Final[int] = 4_096
_SKIP_NAMES: Final[frozenset[str]] = frozenset({".git", "__pycache__", "node_modules", ".DS_Store"})
_SYMLINK_ERRNOS: Final[frozenset[int]] = frozenset({errno.ELOOP, errno.EMLINK})


@dataclass(frozen=True, slots=True)
class ScannedFile:
    """One path of a skill tree; `text` is set only when `state == "text"`."""

    rel: str
    state: FileState
    text: str = ""


@dataclass(frozen=True, slots=True)
class SkillContext:
    """Immutable per-skill scan handed to every Tier-1/2 check."""

    skill_dir: Path
    root: Path
    skill_id: Option[str]
    files: tuple[ScannedFile, ...]
    scrubber: SecretScrubberPort

    @property
    def truncated(self) -> bool:
        return len(self.files) >= MAX_SCAN_FILES

    def text_of(self, rel: str) -> str | None:
        for item in self.files:
            if item.rel == rel and item.state == "text":
                return item.text
        return None

    def rel_to_root(self, rel: str) -> str | None:
        return rel_posix(self.root, self.skill_dir / rel)

    def finding(
        self,
        tier: LintTier,
        severity: LintSeverity,
        rule_id: str,
        message: RedactedStr,
        rel: str | None = None,
        line: int | None = None,
    ) -> LintFinding:
        return make_finding(
            tier=tier,
            severity=severity,
            rule_id=rule_id,
            message=message,
            skill_id=self.skill_id,
            rel_path=None if rel is None else self.rel_to_root(rel),
            line=line,
        )


def rel_posix(root: Path, path: Path) -> str | None:
    """POSIX path of `path` below `root`, or None when it is not below `root`."""
    try:
        return path.relative_to(root).as_posix()
    except ValueError:
        return None


def read_text_nofollow(path: Path, *, max_bytes: int = MAX_SCAN_BYTES) -> tuple[FileState, str]:
    """Read one regular UTF-8 file with O_NOFOLLOW; every failure maps to a FileState."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError as exc:
        return ("symlink" if exc.errno in _SYMLINK_ERRNOS else "unreadable", "")
    try:
        with os.fdopen(fd, "rb") as handle:
            info = os.fstat(handle.fileno())
            if not stat.S_ISREG(info.st_mode):
                return ("unreadable", "")
            if info.st_size > max_bytes:
                return ("oversize", "")
            data = handle.read(max_bytes + 1)
    except OSError:
        return ("unreadable", "")
    if len(data) > max_bytes:
        return ("oversize", "")
    try:
        return ("text", data.decode("utf-8"))
    except UnicodeDecodeError:
        return ("binary", "")


def _read_open_file(fd: int, *, max_bytes: int = MAX_SCAN_BYTES) -> tuple[FileState, str]:
    try:
        with os.fdopen(fd, "rb") as handle:
            info = os.fstat(handle.fileno())
            if not stat.S_ISREG(info.st_mode):
                return ("unreadable", "")
            if info.st_size > max_bytes:
                return ("oversize", "")
            data = handle.read(max_bytes + 1)
    except OSError:
        return ("unreadable", "")
    if len(data) > max_bytes:
        return ("oversize", "")
    try:
        return ("text", data.decode("utf-8"))
    except UnicodeDecodeError:
        return ("binary", "")


def _open_child(directory_fd: int, name: str) -> tuple[int | None, bool]:
    try:
        return (
            os.open(
                name,
                os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | getattr(os, "O_CLOEXEC", 0),
                dir_fd=directory_fd,
            ),
            False,
        )
    except OSError as exc:
        return (None, exc.errno in _SYMLINK_ERRNOS)


def _scan_child(directory_fd: int, rel: str, pending: list[tuple[int, str]]) -> ScannedFile | None:
    child_fd, symlink = _open_child(directory_fd, rel.rsplit("/", 1)[-1])
    if child_fd is None:
        return ScannedFile(rel=rel, state="symlink" if symlink else "unreadable")
    try:
        info = os.fstat(child_fd)
        if stat.S_ISDIR(info.st_mode):
            pending.append((child_fd, rel))
            child_fd = -1
            return None
        state, text = _read_open_file(child_fd)
        child_fd = -1
        return ScannedFile(rel=rel, state=state, text=text)
    except OSError:
        return ScannedFile(rel=rel, state="unreadable")
    finally:
        if child_fd >= 0:
            os.close(child_fd)


def _scan_directory(
    directory_fd: int, rel_dir: str, pending: list[tuple[int, str]], max_items: int
) -> list[ScannedFile]:
    try:
        names = sorted(os.listdir(directory_fd))
    except OSError:
        return [ScannedFile(rel=rel_dir or ".", state="unreadable")]
    found: list[ScannedFile] = []
    for name in names:
        if name in _SKIP_NAMES or (not rel_dir and name == "SKILL.md"):
            continue
        if len(found) >= max_items:
            break
        rel = f"{rel_dir}/{name}" if rel_dir else name
        scanned = _scan_child(directory_fd, rel, pending)
        if scanned is not None:
            found.append(scanned)
    return found


def scan_skill_tree(skill_dir: Path) -> tuple[ScannedFile, ...]:
    """Walk a skill tree without following symlinks; symlinked paths are recorded, not read."""
    out: list[ScannedFile] = []
    pending: list[tuple[int, str]] = []
    try:
        parent_fd = os.open(
            os.path.realpath(skill_dir.parent), os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
        )
    except OSError:
        return (ScannedFile(rel=".", state="unreadable"),)
    try:
        root_fd, symlink = _open_child(parent_fd, skill_dir.name)
    finally:
        os.close(parent_fd)
    if root_fd is None:
        return (ScannedFile(rel=".", state="symlink" if symlink else "unreadable"),)
    if not stat.S_ISDIR(os.fstat(root_fd).st_mode):
        os.close(root_fd)
        return (ScannedFile(rel=".", state="unreadable"),)
    # The SKILL.md snapshot is always captured before the bounded directory walk.
    skill_fd, skill_symlink = _open_child(root_fd, "SKILL.md")
    if skill_fd is None:
        if os.path.lexists(skill_dir / "SKILL.md"):
            out.append(
                ScannedFile(rel="SKILL.md", state="symlink" if skill_symlink else "unreadable")
            )
    else:
        state, text = _read_open_file(skill_fd)
        out.append(ScannedFile(rel="SKILL.md", state=state, text=text))
    pending.append((root_fd, ""))
    while pending and len(out) < MAX_SCAN_FILES:
        current_fd, current_rel = pending.pop()
        out.extend(_scan_directory(current_fd, current_rel, pending, MAX_SCAN_FILES - len(out)))
        os.close(current_fd)
    return tuple(sorted(out, key=lambda item: item.rel))


def build_skill_context(
    skill_dir: Path, root: Path, skill_id: Option[str], scrubber: SecretScrubberPort
) -> SkillContext:
    return SkillContext(
        skill_dir=skill_dir,
        root=root,
        skill_id=skill_id,
        files=scan_skill_tree(skill_dir),
        scrubber=scrubber,
    )


def is_mapping(value: object) -> TypeGuard[Mapping[object, object]]:
    return isinstance(value, Mapping)


def is_sequence(value: object) -> TypeGuard[Sequence[object]]:
    return isinstance(value, (list, tuple))


def parse_structured(
    rel: str,
    text: str,
    load_json: Callable[[str], object] = json.loads,
    load_yaml: Callable[[str], object] = yaml.safe_load,
) -> Option[object]:
    """Parse JSON (`.json`) or YAML text; Nothing means the document is malformed."""
    loader = load_json if rel.endswith(".json") else load_yaml
    try:
        return Some(loader(text))
    except (ValueError, yaml.YAMLError, RecursionError):
        return NOTHING
