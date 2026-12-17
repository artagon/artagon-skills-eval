"""Run diff-scoped lint/AST/rule checks and safe argv dispatch for Makefile targets."""

from __future__ import annotations

import argparse
import os
import shlex
import shutil
import subprocess
import sys
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Final, cast

_BATCH_SIZE: Final[int] = 100
_AST_TRIGGERS: Final[tuple[str, ...]] = ("sgconfig.yml", "rules/", "rule-tests/")
_RUST_HOOKS_PREFIX: Final[str] = "rust/agent-gen-hooks-rs/"
_RUST_MANIFEST: Final[str] = "rust/agent-gen-hooks-rs/Cargo.toml"
_RUST_DENY_POLICY: Final[str] = "rust/agent-gen-hooks-rs/deny.toml"


def _run_cmd(argv: Sequence[str], *, cwd: Path) -> int:
    completed = subprocess.run(argv, cwd=cwd, check=False)  # noqa: S603 - explicit tool argv
    return completed.returncode


def _git_capture(root: Path, git_args: Sequence[str]) -> tuple[bytes | None, str | None]:
    git = shutil.which("git")
    if git is None:
        return None, "git binary not found on PATH"
    proc = subprocess.run(  # noqa: S603 - explicit git invocation
        (git, *git_args), cwd=root, capture_output=True, check=False
    )
    if proc.returncode != 0:
        err = proc.stderr.decode("utf-8", errors="replace").strip()
        return None, f"git {' '.join(git_args)} failed (exit {proc.returncode}): {err}"
    return proc.stdout, None


def _resolve_base_commit(root: Path, base: str) -> tuple[str | None, str | None]:
    raw, err = _git_capture(
        root, ("rev-parse", "--verify", "--end-of-options", f"{base}^{{commit}}")
    )
    if err is not None or raw is None:
        return None, err or f"invalid base ref '{base}'"
    oid = raw.decode("utf-8", errors="replace").strip()
    if not oid or oid.startswith("-"):
        return None, f"invalid resolved commit '{base}'"
    return oid, None


def _ingest_nul_paths(
    root: Path, raw: bytes, existing: dict[str, None], touched: dict[str, None]
) -> None:
    for entry in raw.split(b"\x00"):
        if not entry:
            continue
        rel = entry.decode("utf-8", errors="surrogateescape")
        touched.setdefault(rel, None)
        candidate = root / rel
        if not candidate.is_symlink() and candidate.is_file():
            existing.setdefault(rel, None)


def collect_changed_paths(
    root: Path, base: str | None
) -> tuple[tuple[str, ...] | None, tuple[str, ...] | None, str | None]:
    """Return (existing_regular_paths, all_touched_paths_incl_deletions, error)."""
    if base:
        oid, err = _resolve_base_commit(root, base)
        if err is not None or oid is None:
            return None, None, err
        queries: tuple[tuple[str, ...], ...] = (
            ("diff", "--no-renames", "--name-only", "-z", oid, "--"),
            ("ls-files", "--others", "--exclude-standard", "-z", "--"),
        )
    else:
        queries = (
            ("diff", "--cached", "--no-renames", "--name-only", "-z", "--"),
            ("diff", "--no-renames", "--name-only", "-z", "--"),
            ("ls-files", "--others", "--exclude-standard", "-z", "--"),
        )
    existing: dict[str, None] = {}
    touched: dict[str, None] = {}
    for query in queries:
        raw, err = _git_capture(root, query)
        if err is not None or raw is None:
            return None, None, err
        _ingest_nul_paths(root, raw, existing, touched)
    return tuple(sorted(existing)), tuple(sorted(touched)), None


def _run_batched(prefix: Sequence[str], paths: Sequence[str], *, cwd: Path) -> int:
    for start in range(0, len(paths), _BATCH_SIZE):
        chunk = [f"./{p}" for p in paths[start : start + _BATCH_SIZE]]
        rc = _run_cmd((*prefix, "--", *chunk), cwd=cwd)
        if rc != 0:
            return rc
    return 0


def _run_python_checks(root: Path, py_files: Sequence[str], uv_prefix: Sequence[str]) -> int:
    if not py_files:
        _ = sys.stdout.write("SKIP check-diff python: 0 changed Python files\n")
        return 0
    _ = sys.stdout.write(f"check-diff: scanning {len(py_files)} changed Python file(s)\n")
    for cmd in (
        (*uv_prefix, "ruff", "check", "--force-exclude"),
        (*uv_prefix, "ruff", "format", "--check", "--force-exclude"),
    ):
        rc = _run_batched(cmd, py_files, cwd=root)
        if rc != 0:
            return rc
    ast_grep = shutil.which("ast-grep")
    if ast_grep is None:
        _ = sys.stderr.write("FAIL check-diff: ast-grep not found on PATH\n")
        return 127
    return _run_batched((ast_grep, "scan", "--config", "sgconfig.yml"), py_files, cwd=root)


def _run_ast_rule_checks(root: Path, touched: Sequence[str]) -> int:
    if not any(p == "sgconfig.yml" or p.startswith(_AST_TRIGGERS[1:]) for p in touched):
        return 0
    ast_grep = shutil.which("ast-grep")
    if ast_grep is None:
        _ = sys.stderr.write("FAIL check-diff: ast-grep not found on PATH\n")
        return 127
    for sub in ("test", "scan"):
        rc = _run_cmd((ast_grep, sub, "--config", "sgconfig.yml"), cwd=root)
        if rc != 0:
            return rc
    return 0


def _parse_files_env(root: Path, raw: str) -> tuple[tuple[str, ...] | None, str | None]:
    if not raw.strip():
        return (), None
    if (root / raw).exists():
        return (raw,), None
    try:
        return tuple(shlex.split(raw)), None
    except ValueError as exc:
        return None, f"invalid FILES quoting: {exc}"


def _dispatch_make_tool(root: Path, tool: str, uv_prefix: Sequence[str]) -> int:
    files, err = _parse_files_env(root, os.environ.get("MAKE_FILES", ""))
    if err is not None or files is None:
        _ = sys.stderr.write(f"FAIL {tool}: {err}\n")
        return 2
    try:
        extra = tuple(shlex.split(os.environ.get("MAKE_PYTEST_ARGS", "")))
    except ValueError as exc:
        _ = sys.stderr.write(f"FAIL {tool}: invalid PYTEST_ARGS quoting: {exc}\n")
        return 2
    ruff_map: dict[str, tuple[str, ...]] = {
        "ruff-check": ("ruff", "check"),
        "ruff-fmt": ("ruff", "format"),
        "ruff-fmt-check": ("ruff", "format", "--check"),
    }
    if tool in ruff_map:
        base = (*uv_prefix, *ruff_map[tool])
        return _run_cmd((*base, "--force-exclude", "--", *files) if files else base, cwd=root)
    if tool == "ruff-fix":
        c = (*uv_prefix, "ruff", "check", "--fix")
        f = (*uv_prefix, "ruff", "format")
        rc = _run_cmd((*c, "--force-exclude", "--", *files) if files else c, cwd=root)
        return (
            rc
            if rc != 0
            else _run_cmd((*f, "--force-exclude", "--", *files) if files else f, cwd=root)
        )
    return _dispatch_pytest(root, tool, files, extra, uv_prefix)


def _safe_pytest_target(path: str) -> str:
    return path if path.startswith(("./", "../", "/")) else f"./{path}"


def _run_rust_checks(root: Path, touched: Sequence[str], uv_prefix: Sequence[str]) -> int:
    if not any(p.startswith(_RUST_HOOKS_PREFIX) for p in touched):
        return 0
    cargo = shutil.which("cargo")
    if cargo is None:
        _ = sys.stderr.write("FAIL check-diff: cargo not found on PATH\n")
        return 127
    for cmd in (
        (cargo, "fmt", "--manifest-path", _RUST_MANIFEST, "--all", "--", "--check"),
        (
            cargo,
            "clippy",
            "--manifest-path",
            _RUST_MANIFEST,
            "--workspace",
            "--all-targets",
            "--locked",
            "--",
            "-D",
            "warnings",
        ),
        (
            *uv_prefix,
            "python",
            "scripts/run_cargo_deny.py",
            "--manifest",
            _RUST_MANIFEST,
            "--policy",
            _RUST_DENY_POLICY,
            "--mode",
            "offline",
        ),
    ):
        if (rc := _run_cmd(cmd, cwd=root)) != 0:
            return rc
    return 0


def _dispatch_pytest(
    root: Path, tool: str, files: Sequence[str], extra: Sequence[str], uv_prefix: Sequence[str]
) -> int:
    targets = tuple(_safe_pytest_target(p) for p in files)
    tail = ("--", *targets) if targets else ()
    if tool == "pytest-prop":
        argv = (*uv_prefix, "pytest", "-m", "property", "--fail-on-skip", "-q", *extra, *tail)
    elif tool == "pytest-fast":
        expr = "not slow" if files else "not slow and not property"
        argv = (*uv_prefix, "pytest", "-m", expr, "--fail-on-skip", "-q", *extra, *tail)
    elif tool == "pytest-hotpath":
        argv = (*uv_prefix, "pytest", "-m", "hotpath", "--fail-on-skip", "-q", *extra)
    else:
        argv = (*uv_prefix, "pytest", "--fail-on-skip", "-q", *extra)
    return _run_cmd(argv, cwd=root)


_RULES_CMD: Final[str] = (
    "agent-gen rules check authoring/rules/bundle.yaml"
    " --policy authoring/rules/policy.yaml --layout workspace --codex-engine"
)
_TOOL_CHOICES: Final[tuple[str, ...]] = tuple(
    shlex.split(
        "ruff-check ruff-fmt ruff-fmt-check ruff-fix pytest-fast pytest-prop pytest-hotpath pytest-all"
    )
)


def _run_repo_scripts(root: Path, uv_prefix: Sequence[str]) -> int:
    cmds: tuple[tuple[str, ...], ...] = (
        (*uv_prefix, "python", "scripts/check_repo_rules.py", "--check", "loc"),
        (*uv_prefix, "python", "scripts/check_doc_links.py"),
        (*uv_prefix, "python", "scripts/check_ast_rules.py"),
        (*uv_prefix, "python", "scripts/check_make_catalog.py"),
        (*uv_prefix, *shlex.split(_RULES_CMD)),
    )
    for cmd in cmds:
        if (rc := _run_cmd(cmd, cwd=root)) != 0:
            return rc
    return 0


def _run_diff_mode(root: Path, base: str | None, uv_prefix: Sequence[str]) -> int:
    existing, touched, err = collect_changed_paths(root, base)
    if err is not None or existing is None or touched is None:
        _ = sys.stderr.write(f"FAIL check-diff: {err}\n")
        return 2
    py_files = tuple(p for p in existing if p.endswith(".py"))
    steps: tuple[Callable[[], int], ...] = (
        lambda: _run_python_checks(root, py_files, uv_prefix),
        lambda: _run_ast_rule_checks(root, touched),
        lambda: _run_rust_checks(root, touched, uv_prefix),
        lambda: _run_repo_scripts(root, uv_prefix),
    )
    for step in steps:
        if (rc := step()) != 0:
            return rc
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Diff-scoped checks and safe Makefile runner.")
    _ = parser.add_argument("--root", type=Path, default=Path("."))
    _ = parser.add_argument("--base", type=str, default=None)
    _ = parser.add_argument("--tool", choices=_TOOL_CHOICES, default=None)
    ns = parser.parse_args(argv)
    root = cast(Path, ns.root)
    uv = shutil.which("uv")
    if uv is None:
        _ = sys.stderr.write("FAIL check_diff: uv not found on PATH\n")
        return 127
    uv_prefix = (uv, "run", "--frozen")
    tool = cast(str | None, ns.tool)
    if tool is not None:
        return _dispatch_make_tool(root, tool, uv_prefix)
    base = cast(str | None, ns.base) or os.environ.get("MAKE_BASE") or None
    return _run_diff_mode(root, base, uv_prefix)


if __name__ == "__main__":
    raise SystemExit(main())
