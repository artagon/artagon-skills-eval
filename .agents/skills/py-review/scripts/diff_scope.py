#!/usr/bin/env python3
"""Read-only Git diff file and changed-line resolver for py-review Stage 1-2."""

from __future__ import annotations

import argparse
import difflib
import json
import math
import os
import re
import subprocess
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Final

HUNK_RE: Final = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@")
DEFAULT_GIT_TIMEOUT: Final = 30.0
_GIT_SAFE: Final = ("git", "-c", "color.ui=never", "-c", "diff.external=")
_DIFF_SAFE: Final = ("diff", "--no-color", "--no-ext-diff", "--no-textconv")


class _ScopeErr(Exception):
    def __init__(self, rc: int, msg: str) -> None:
        super().__init__(msg)
        self.rc: int = rc


@dataclass(frozen=True, slots=True)
class DiffScope:
    """Resolved Git diff targets and 1-indexed changed line ranges."""

    repo_root: Path
    base_ref: str
    merge_base: str
    changed_files: tuple[str, ...]
    changed_lines: dict[str, tuple[int, ...]]
    warnings: tuple[str, ...] = ()


def _dec(raw: bytes | None) -> str:
    return raw.decode("utf-8", errors="replace") if raw else ""


def _utf8_path(raw: bytes) -> str:
    decoded = os.fsdecode(raw)
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise _ScopeErr(2, f"ERROR: non-UTF-8 path unsupported: {decoded!r}") from exc


def _run_git(cwd: Path, args: Sequence[str], t: float) -> subprocess.CompletedProcess[bytes]:
    cmd = [*_GIT_SAFE, *args]
    try:
        return subprocess.run(cmd, cwd=cwd, capture_output=True, timeout=t, check=False)
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(cmd, 124, b"", f"git timed out ({t:.1f}s)".encode())
    except OSError as exc:
        err = str(exc).encode("utf-8", "replace")
        return subprocess.CompletedProcess(cmd, 127, b"", err)


def _git_ok(cwd: Path, args: Sequence[str], t: float, label: str) -> bytes:
    proc = _run_git(cwd, args, t)
    if proc.returncode != 0:
        err = _dec(proc.stderr).strip()
        raise _ScopeErr(proc.returncode, f"ERROR: git {label} failed: {err}")
    return proc.stdout


def _resolve_root(cwd: Path, t: float) -> Path:
    raw = _git_ok(cwd, ["rev-parse", "--show-toplevel"], t, "rev-parse")
    end = b"\r\n" if os.name == "nt" and raw.endswith(b"\r\n") else b"\n"
    if not (trimmed := raw.removesuffix(end)):
        raise _ScopeErr(128, "ERROR: git rev-parse returned empty path.")
    return Path(_utf8_path(trimmed)).resolve()


def resolve_repo_root(
    cwd: Path, *, timeout: float = DEFAULT_GIT_TIMEOUT
) -> tuple[Path | None, int, str]:
    """Pin diff operations to the enclosing Git worktree top-level directory."""
    try:
        return _resolve_root(cwd, timeout), 0, ""
    except _ScopeErr as exc:
        return None, exc.rc, str(exc)


def _resolve_target(cwd: Path, root: Path, target: str) -> str:
    cand = (cwd / target).resolve()
    if cand == root:
        return "."
    if cand.is_relative_to(root):
        return cand.relative_to(root).as_posix()
    raise _ScopeErr(2, f"ERROR: target {target!r} escapes repo root {root}.")


def _probe_default_base(root: Path, t: float) -> str:
    s_cmd = ["symbolic-ref", "--quiet", "--short", "refs/remotes/origin/HEAD"]
    sym = _run_git(root, s_cmd, t)
    if sym.returncode == 0 and (res := _dec(sym.stdout).strip()):
        return res
    if sym.returncode not in (0, 1):
        raise _ScopeErr(sym.returncode, f"ERROR: symbolic-ref failed ({sym.returncode}).")
    for cand in ("main", "master"):
        ref = f"refs/heads/{cand}"
        rev = _run_git(root, ["rev-parse", "--verify", "--quiet", ref], t)
        if rev.returncode == 0:
            return cand
        if rev.returncode != 1:
            raise _ScopeErr(rev.returncode, f"ERROR: rev-parse failed for {ref}.")
    raise _ScopeErr(2, "ERROR: Cannot determine default base branch; set BASE_REF.")


def _resolve_base(root: Path, explicit: str, t: float) -> str:
    ref = explicit.strip() or _probe_default_base(root, t)
    ver = _run_git(root, ["rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}"], t)
    if ver.returncode == 0:
        return ref
    if ver.returncode == 1:
        raise _ScopeErr(2, f"ERROR: Base ref {ref!r} does not resolve to a commit.")
    raise _ScopeErr(ver.returncode, f"ERROR: rev-parse failed for {ref!r}.")


def resolve_base_ref(
    repo_root: Path, explicit: str, *, timeout: float = DEFAULT_GIT_TIMEOUT
) -> tuple[str | None, int, str]:
    """Resolve and verify the base commit ref, propagating Git errors strictly."""
    try:
        return _resolve_base(repo_root, explicit, timeout), 0, ""
    except _ScopeErr as exc:
        return None, exc.rc, str(exc)


def _py_paths(root: Path, args: Sequence[str], t: float) -> set[str]:
    out = _git_ok(root, args, t, args[0])
    return {_utf8_path(raw) for raw in out.split(b"\0") if raw.endswith(b".py")}


def parse_unified_diff_lines(diff_text: str) -> set[int]:
    """Extract 1-indexed added or modified line numbers from unified diff output."""
    lines: set[int] = set()
    for raw_line in diff_text.splitlines():
        if (m := HUNK_RE.match(raw_line)) is None:
            continue
        start, count = int(m.group(1)), 1 if m.group(2) is None else int(m.group(2))
        if count > 0:
            lines.update(range(start, start + count))
    return lines


def _empty_diff_warning(root: Path, rel: str, diff_text: str) -> str | None:
    try:
        non_empty = (root / rel).is_file() and (root / rel).stat().st_size > 0
    except OSError:
        return None
    if not non_empty:
        return None
    has_adds = "\x1b[" in diff_text or any(
        ln.startswith("+") and not ln.startswith("+++") for ln in diff_text.splitlines()
    )
    if has_adds:
        raise _ScopeErr(2, f"ERROR: {rel!r} had diff additions with 0 parsed lines.")
    return f"WARNING: non-empty changed file {rel!r} yielded 0 changed lines."


def _diff_lines_or_warn(root: Path, rel: str, text: str) -> tuple[tuple[int, ...], str | None]:
    if changed := tuple(sorted(parse_unified_diff_lines(text))):
        return changed, None
    return (), _empty_diff_warning(root, rel, text)


def _base_blob(root: Path, mb: str, rel: str, t: float) -> bytes | None:
    out = _git_ok(root, ["ls-tree", "-r", "-z", mb, "--", rel], t, "ls-tree")
    entry = out.split(b"\0", 1)[0]
    meta = entry.split(b"\t", 1)[0].split() if b"\t" in entry else []
    if len(meta) != 3 or meta[1] != b"blob":
        return None
    return _git_ok(root, ["cat-file", "blob", _dec(meta[2])], t, "cat-file")


def _untracked_lines(
    root: Path, mb: str, rel: str, t: float
) -> tuple[tuple[int, ...] | None, str | None]:
    base_bytes = _base_blob(root, mb, rel, t)
    disk_path = root / rel
    try:
        if not disk_path.is_file():
            return (), f"WARNING: untracked file {rel!r} is missing or not regular."
        disk_bytes = disk_path.read_bytes()
    except OSError as exc:
        return (), f"WARNING: failed reading untracked file {rel!r}: {exc}"
    if base_bytes is None:
        return tuple(range(1, len(_dec(disk_bytes).splitlines()) + 1)), None
    if disk_bytes == base_bytes:
        return None, None
    old = [ln.decode("latin-1") for ln in base_bytes.splitlines(keepends=True)]
    new = [ln.decode("latin-1") for ln in disk_bytes.splitlines(keepends=True)]
    return _diff_lines_or_warn(root, rel, "".join(difflib.unified_diff(old, new, n=0)))


def _compute(cwd: Path, base_arg: str, target: str, t: float) -> DiffScope:
    root = _resolve_root(cwd, t)
    rel_target = _resolve_target(cwd, root, target)
    base_ref = _resolve_base(root, base_arg, t)
    mb_raw = _git_ok(root, ["merge-base", "HEAD", base_ref], t, "merge-base")
    mb = _dec(mb_raw).strip()
    t_cmd = (*_DIFF_SAFE, "--name-only", "-z", "--diff-filter=d", mb, "--", rel_target)
    u_cmd = ("ls-files", "-z", "--others", "--exclude-standard", "--", rel_target)
    tracked = _py_paths(root, t_cmd, t)
    untracked = _py_paths(root, u_cmd, t)
    line_map: dict[str, tuple[int, ...]] = {}
    warnings: list[str] = []
    for rel in sorted(tracked):
        raw = _git_ok(root, (*_DIFF_SAFE, "-U0", mb, "--", rel), t, "diff")
        lines, warn = _diff_lines_or_warn(root, rel, _dec(raw))
        line_map[rel] = lines
        if warn is not None:
            warnings.append(warn)
    for rel in sorted(untracked - tracked):
        opt_lines, warn = _untracked_lines(root, mb, rel, t)
        if opt_lines is not None:
            line_map[rel] = opt_lines
        if warn is not None:
            warnings.append(warn)
    files = tuple(sorted(line_map))
    return DiffScope(root, base_ref, mb, files, line_map, tuple(warnings))


def compute_diff_scope(
    cwd: Path, base_ref_arg: str, target: str, *, timeout: float = DEFAULT_GIT_TIMEOUT
) -> tuple[DiffScope | None, int, str]:
    """Resolve repo root, base ref, merge-base, changed .py files, and line numbers."""
    try:
        return _compute(cwd, base_ref_arg, target, timeout), 0, ""
    except _ScopeErr as exc:
        return None, exc.rc, str(exc)


def _emit_scope(scope: DiffScope, fmt: str) -> int:
    for warning in scope.warnings:
        _ = sys.stderr.write(f"{warning}\n")
    if fmt == "nul":
        raw = b"".join(p.encode("utf-8") + b"\0" for p in scope.changed_files)
        _ = sys.stdout.buffer.write(raw)
        return 0
    if fmt == "text":
        out = "\n".join(scope.changed_files) or "0 Python files changed"
        _ = sys.stdout.write(f"{out}\n")
        return 0
    doc: dict[str, object] = {
        "base_ref": scope.base_ref,
        "changed_files": list(scope.changed_files),
        "changed_lines": {k: list(v) for k, v in scope.changed_lines.items()},
        "merge_base": scope.merge_base,
        "repo_root": str(scope.repo_root),
        "warnings": list(scope.warnings),
    }
    _ = sys.stdout.write(json.dumps(doc, indent=2, sort_keys=True) + "\n")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entrypoint emitting changed Python paths and line maps."""
    p = argparse.ArgumentParser(description="Resolve Git diff Python files and lines.")
    _ = p.add_argument("--cwd", default=".")
    # ast-grep-ignore: cfg-no-os-environ-outside-boundary
    _ = p.add_argument("--base-ref", default=os.environ.get("BASE_REF", ""))
    _ = p.add_argument("--target", default=".")
    _ = p.add_argument("--format", choices=("json", "text", "nul"), default="json")
    _ = p.add_argument("--timeout", type=float, default=DEFAULT_GIT_TIMEOUT)
    ns = p.parse_args(argv)
    t = float(getattr(ns, "timeout", DEFAULT_GIT_TIMEOUT))
    if not math.isfinite(t) or t <= 0:
        _ = sys.stderr.write(f"ERROR: --timeout must be finite and > 0, got {t!r}\n")
        return 2
    cwd = Path(str(getattr(ns, "cwd", "."))).resolve()
    base, target = str(getattr(ns, "base_ref", "")), str(getattr(ns, "target", "."))
    scope, rc, err = compute_diff_scope(cwd, base, target, timeout=t)
    if scope is None:
        _ = sys.stderr.write(f"{err}\n")
        return rc
    return _emit_scope(scope, str(getattr(ns, "format", "json")))


if __name__ == "__main__":
    raise SystemExit(main())
