"""Atomically replace a single trial trace through verified directory descriptors."""

from __future__ import annotations

import os
from contextlib import ExitStack
from pathlib import Path
from uuid import uuid4

from artagon_eval_core.domain.primitives import parse_trial_id

_DIR_FLAGS = os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW


def _subdir(parent: int, name: str) -> int:
    try:
        os.mkdir(name, mode=0o700, dir_fd=parent)
    except FileExistsError:
        # Opening with O_DIRECTORY | O_NOFOLLOW verifies an existing component.
        return os.open(name, _DIR_FLAGS, dir_fd=parent)
    return os.open(name, _DIR_FLAGS, dir_fd=parent)


def _write(directory: int, data: bytes) -> None:
    tmp = ".trace-" + uuid4().hex
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
    fd = os.open(tmp, flags, 0o600, dir_fd=directory)
    published = False
    try:
        with os.fdopen(fd, "wb") as out:
            _ = out.write(data)
            out.flush()
            os.fsync(out.fileno())
        os.replace(tmp, "trace.json", src_dir_fd=directory, dst_dir_fd=directory)
        published = True
    finally:
        if not published:
            os.unlink(tmp, dir_fd=directory)


def write_json(campaign_dir: Path, trial_id: str, data: bytes) -> Path:
    name = parse_trial_id(trial_id)
    campaign_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    with ExitStack() as stack:
        directory = os.open(campaign_dir, _DIR_FLAGS)
        _ = stack.callback(os.close, directory)
        for component in ("trials", name, "trace"):
            directory = _subdir(directory, component)
            _ = stack.callback(os.close, directory)
        _write(directory, data)
    return campaign_dir / "trials" / name / "trace" / "trace.json"
