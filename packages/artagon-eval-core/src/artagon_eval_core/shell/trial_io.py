"""Dirfd-anchored, budget-bounded POSIX telemetry file and rollout readers."""

from __future__ import annotations

import json
import os
import stat
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from expression import Error

from artagon_eval_core.shell.custody_dirfd import open_dir_confined
from artagon_eval_core.shell.custody_fs import open_regular_nofollow
from artagon_eval_core.shell.transcript.common import FaultLog

__all__ = [
    "MAX_TRIAL_TELEMETRY_BYTES",
    "TelemetryByteBudget",
    "open_sessions_fd",
    "read_bounded_text",
    "read_confined_file_bounded",
    "read_confined_jsonl",
    "read_fd_bounded",
    "read_jsonl_objects",
    "rel_parts",
    "walk_rollouts_fd",
]

MAX_TRIAL_TELEMETRY_BYTES: Final[int] = 16_777_216
_MAX_ROLLOUT_DEPTH: Final[int] = 6
_MAX_ROLLOUT_FILES: Final[int] = 32
_MAX_WALK_ENTRIES: Final[int] = 4_096
_DIR_FLAGS: Final[int] = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
_FILE_FLAGS: Final[int] = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC


@dataclass(slots=True)
class TelemetryByteBudget:
    """Shared byte budget across telemetry files in one layer or trial."""

    remaining: int = MAX_TRIAL_TELEMETRY_BYTES

    def take(self, cap: int) -> int:
        return max(0, min(self.remaining, cap))

    def spend(self, used: int) -> None:
        self.remaining = max(0, self.remaining - used)


def _parse_line(line: str, decoder: Callable[[str], object] = json.loads) -> object | None:
    try:
        return decoder(line)
    except (ValueError, RecursionError):
        return None


def read_fd_bounded(
    fd: int, max_bytes: int, budget: TelemetryByteBudget | None, log: FaultLog | None
) -> str | None:
    """Read up to `min(max_bytes, budget.remaining)` bytes from an already-opened fd."""
    limit = budget.take(max_bytes) if budget is not None else max_bytes
    if limit <= 0:
        os.close(fd)
        if log is not None:
            log.note("telemetry", "budget_exhausted")
        return None
    try:
        with os.fdopen(fd, "rb") as handle:
            raw = handle.read(limit + 1)
    except OSError:
        return None
    if len(raw) > limit:
        raw = raw[:limit]
        if log is not None:
            log.note("telemetry", "truncated")
    if budget is not None:
        budget.spend(len(raw))
    return raw.decode("utf-8", errors="replace")


def _open_regular_at(dir_fd: int, name: str) -> tuple[int | None, bool]:
    """Return `(fd, absent)` opening regular non-symlink `name` inside `dir_fd`."""
    try:
        fd = os.open(name, _FILE_FLAGS, dir_fd=dir_fd)
    except FileNotFoundError:
        return None, True
    except OSError:
        return None, False
    try:
        regular = stat.S_ISREG(os.fstat(fd).st_mode)
    except OSError:
        regular = False
    if not regular:
        os.close(fd)
        return None, False
    return fd, False


def rel_parts(trial_root: Path, target: Path) -> tuple[str, ...] | None:
    real_root = Path(os.path.realpath(trial_root))
    for base in (trial_root, real_root):
        try:
            parts = target.relative_to(base).parts
        except ValueError:
            continue
        return parts if parts and ".." not in parts else None
    return None


def read_confined_file_bounded(
    trial_root: Path,
    parts: tuple[str, ...],
    *,
    root_fd: int | None = None,
    max_bytes: int = MAX_TRIAL_TELEMETRY_BYTES,
    budget: TelemetryByteBudget | None = None,
    log: FaultLog | None = None,
) -> tuple[str | None, bool]:
    """Read `trial_root / parts` via pinned `root_fd` or `O_NOFOLLOW`; returns `(text, absent)`."""
    if not parts:
        return None, False
    parent = open_dir_confined(trial_root, parts[:-1], root_fd=root_fd)
    if isinstance(parent, Error):
        return None, False
    if parent.ok is None:
        return None, True
    try:
        fd, absent = _open_regular_at(parent.ok, parts[-1])
    finally:
        os.close(parent.ok)
    if fd is None:
        return None, absent
    return read_fd_bounded(fd, max_bytes, budget, log), False


def read_bounded_text(
    path: Path,
    *,
    max_bytes: int = MAX_TRIAL_TELEMETRY_BYTES,
    budget: TelemetryByteBudget | None = None,
    log: FaultLog | None = None,
) -> str | None:
    """Read UTF-8 text from a non-symlink regular file within the shared byte budget."""
    opened = open_regular_nofollow(path)
    if isinstance(opened, Error):
        return None
    return read_fd_bounded(opened.ok, max_bytes, budget, log)


def _decode_jsonl_text(
    text: str | None, log: FaultLog | None, fault_layer: str | None
) -> tuple[object, ...]:
    """Split strictly on `\\n` so U+2028/U+2029 inside JSON strings never split valid frames."""
    if text is None:
        return ()
    items: list[object] = []
    for line in text.split("\n"):
        stripped = line.strip()
        if not stripped:
            continue
        parsed = _parse_line(stripped)
        if parsed is not None:
            items.append(parsed)
        elif log is not None and fault_layer is not None:
            log.note(fault_layer, "malformed_json")
    return tuple(items)


def read_jsonl_objects(
    path: Path,
    *,
    max_bytes: int = MAX_TRIAL_TELEMETRY_BYTES,
    budget: TelemetryByteBudget | None = None,
    log: FaultLog | None = None,
    fault_layer: str | None = None,
) -> tuple[object, ...]:
    """Read newline-delimited JSON values; optionally tally malformed lines into `log`."""
    text = read_bounded_text(path, max_bytes=max_bytes, budget=budget, log=log)
    return _decode_jsonl_text(text, log, fault_layer)


def read_confined_jsonl(
    trial_root: Path,
    parts: tuple[str, ...],
    *,
    root_fd: int | None = None,
    max_bytes: int = MAX_TRIAL_TELEMETRY_BYTES,
    budget: TelemetryByteBudget | None = None,
    log: FaultLog | None = None,
    fault_layer: str | None = None,
) -> tuple[object, ...]:
    """Read confined JSONL strictly beneath `trial_root` using dirfd-anchored opens."""
    text, _ = read_confined_file_bounded(
        trial_root, parts, root_fd=root_fd, max_bytes=max_bytes, budget=budget, log=log
    )
    return _decode_jsonl_text(text, log, fault_layer)


@dataclass(slots=True)
class _WalkState:
    visited: int = 0
    found_count: int = 0
    capped: bool = False


def _try_open_dir(parent_fd: int, name: str) -> int | None:
    try:
        return os.open(name, _DIR_FLAGS, dir_fd=parent_fd)
    except OSError:
        return None


def _bounded_names(dir_fd: int, state: _WalkState) -> list[str]:
    """Enumerate directory entries with `os.scandir(dir_fd)`, stopping at `_MAX_WALK_ENTRIES`."""
    names: list[str] = []
    try:
        with os.scandir(dir_fd) as entries:
            for entry in entries:
                if state.visited >= _MAX_WALK_ENTRIES:
                    state.capped = True
                    break
                state.visited += 1
                names.append(entry.name)
    except OSError:
        return []
    names.sort()
    return names


def _walk_dir_fd(
    dir_fd: int,
    rel_prefix: tuple[str, ...],
    depth: int,
    state: _WalkState,
    on_file: Callable[[tuple[str, ...], int], None],
) -> None:
    for name in _bounded_names(dir_fd, state):
        if state.found_count >= _MAX_ROLLOUT_FILES:
            return
        if name.startswith("rollout-") and name.endswith(".jsonl"):
            fd, _ = _open_regular_at(dir_fd, name)
            if fd is not None:
                state.found_count += 1
                on_file((*rel_prefix, name), fd)
            continue
        if depth < _MAX_ROLLOUT_DEPTH and not state.capped:
            child_fd = _try_open_dir(dir_fd, name)
            if child_fd is not None:
                try:
                    _walk_dir_fd(child_fd, (*rel_prefix, name), depth + 1, state, on_file)
                finally:
                    os.close(child_fd)


def walk_rollouts_fd(
    sessions_fd: int,
    prefix: tuple[str, ...],
    on_file: Callable[[tuple[str, ...], int], None],
    *,
    log: FaultLog | None = None,
) -> None:
    """Dirfd-anchored recursive walk bounding enumeration to `_MAX_WALK_ENTRIES`."""
    state = _WalkState()
    _walk_dir_fd(sessions_fd, prefix, 0, state, on_file)
    if state.capped and log is not None:
        log.note("telemetry", "walk_cap_reached")


def open_sessions_fd(
    trial_root: Path, harness_home: Path, *, root_fd: int | None = None
) -> tuple[int, tuple[str, ...]] | None:
    rel = rel_parts(trial_root, harness_home)
    if rel is None:
        return None
    parts = (*rel, "sessions")
    opened = open_dir_confined(trial_root, parts, root_fd=root_fd)
    if isinstance(opened, Error) or opened.ok is None:
        return None
    return opened.ok, parts
