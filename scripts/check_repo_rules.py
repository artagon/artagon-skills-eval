"""Enforce the <= 300 physical line budget across production Python source files."""

from __future__ import annotations

import argparse
import json
import os
import stat
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Final, cast

_MAX_LOC_READ_BYTES: Final[int] = 500_000
_NOFOLLOW: Final[int] = getattr(os, "O_NOFOLLOW", 0)
_NONBLOCK: Final[int] = getattr(os, "O_NONBLOCK", 0)
_LOC_GLOBS: Final[tuple[str, ...]] = ("src/**/*.py", "packages/*/src/**/*.py", "scripts/*.py")


def _open_dir_chain(root: Path, parts: Sequence[str]) -> int | None:
    try:
        dfd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
    except OSError:
        return None
    try:
        for part in parts:
            nxt = os.open(part, os.O_RDONLY | os.O_DIRECTORY | _NOFOLLOW, dir_fd=dfd)
            os.close(dfd)
            dfd = nxt
    except OSError:
        os.close(dfd)
        return None
    return dfd


def _read_confined_text(
    root: Path, rel: Path, *, max_bytes: int = _MAX_LOC_READ_BYTES
) -> tuple[str | None, str | None]:
    dfd = (
        None
        if rel.is_absolute() or not rel.parts or ".." in rel.parts
        else _open_dir_chain(root, rel.parts[:-1])
    )
    if dfd is None:
        return None, f"{rel}: unreadable or symlink rejected"
    try:
        fd = os.open(rel.parts[-1], os.O_RDONLY | _NOFOLLOW | _NONBLOCK, dir_fd=dfd)
    except OSError:
        return None, f"{rel}: unreadable or symlink rejected"
    finally:
        os.close(dfd)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return None, f"{rel}: not a regular file"
        data = os.read(fd, max_bytes + 1)
    except OSError:
        return None, f"{rel}: read failed"
    finally:
        os.close(fd)
    if len(data) > max_bytes:
        return None, f"{rel}: exceeds {max_bytes} byte limit"
    try:
        return data.decode("utf-8"), None
    except UnicodeDecodeError:
        return None, f"{rel}: invalid UTF-8"


def _check_loc(root: Path, max_loc: int, issues: list[str]) -> None:
    files = sorted({p for g in _LOC_GLOBS for p in root.glob(g)})
    if not files:
        issues.append("loc: no production source files found")
    for path in files:
        rel = path.relative_to(root)
        text, err = _read_confined_text(root, rel)
        if text is None:
            issues.append(err or f"{rel}: unreadable")
            continue
        lines = len(text.splitlines())
        if lines > max_loc:
            issues.append(f"{rel}: {lines} lines (limit {max_loc})")


def run_checks(root: Path, check: str = "loc", *, max_loc: int = 300) -> tuple[str, ...]:
    """Run the retained production-source LOC check (native rules retired to `agent-gen rules`)."""
    if check != "loc":
        msg = "retired"
        raise ValueError(msg)
    issues: list[str] = []
    _check_loc(root, max_loc, issues)
    return tuple(issues)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Enforce <= 300 LOC on production Python source files (--check loc)."
    )
    _ = parser.add_argument("--root", type=Path, default=Path())
    _ = parser.add_argument("--check", choices=("loc",), default="loc")
    _ = parser.add_argument("--max-loc", type=int, default=300)
    _ = parser.add_argument("--format", choices=("text", "json"), default="text")
    ns = parser.parse_args(argv)
    issues = run_checks(
        cast(Path, ns.root),
        cast(str, ns.check),
        max_loc=cast(int, ns.max_loc),
    )
    if cast(str, ns.format) == "json":
        payload = {"ok": not issues, "check": cast(str, ns.check), "issues": list(issues)}
        _ = sys.stdout.write(json.dumps(payload, indent=2, sort_keys=True) + "\n")
    elif issues:
        _ = sys.stderr.write("\n".join(f"FAIL {item}" for item in issues) + "\n")
    else:
        _ = sys.stdout.write(f"OK check_repo_rules ({cast(str, ns.check)}): 0 issues\n")
    return 1 if issues else 0


if __name__ == "__main__":
    raise SystemExit(main())
