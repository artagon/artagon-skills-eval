"""Validate Codex Starlark .codex/rules/*.rules policies via AST and codex execpolicy."""

from __future__ import annotations

import argparse
import ast
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
from collections.abc import Sequence
from pathlib import Path
from typing import Final, cast

_MAX_BYTES: Final[int] = 200_000
_ENGINE_TIMEOUT_S: Final[int] = 30
_NOFOLLOW: Final[int] = getattr(os, "O_NOFOLLOW", 0)
_NONBLOCK: Final[int] = getattr(os, "O_NONBLOCK", 0)
_POLICY_PREFIXES: Final[tuple[str, ...]] = ("py_rule_", "ase_rule_")
_ALLOWED_DECISIONS: Final[frozenset[str]] = frozenset(("allow", "prompt", "forbidden"))
_ALLOWED_PREFIX_KEYS: Final[frozenset[str]] = frozenset(
    ("pattern", "decision", "justification", "match", "not_match")
)
_PARSE_ERR: Final[tuple[type[BaseException], ...]] = (
    ValueError,
    SyntaxError,
    TypeError,
    MemoryError,
    RecursionError,
)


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


def _read_confined(root: Path, rel: Path) -> tuple[bytes | None, str | None]:
    if rel.is_absolute() or not rel.parts or ".." in rel.parts:
        return None, f"{rel}: unreadable or symlink rejected"
    dfd = _open_dir_chain(root, rel.parts[:-1])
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
        data = os.read(fd, _MAX_BYTES + 1)
    except OSError:
        return None, f"{rel}: read failed"
    finally:
        os.close(fd)
    if len(data) > _MAX_BYTES:
        return None, f"{rel}: exceeds {_MAX_BYTES} byte limit"
    return data, None


def _is_str_list(val: object) -> bool:
    if not isinstance(val, list):
        return False
    items = cast(list[object], val)
    return bool(items) and all(isinstance(x, str) and bool(x.strip()) for x in items)


def _is_token_list(val: object) -> bool:
    if not isinstance(val, list):
        return False
    items = cast(list[object], val)
    return bool(items) and all(
        (isinstance(x, str) and bool(x.strip())) or _is_str_list(x) for x in items
    )


def _extract_prefix_kwargs(
    rel: Path, call: ast.Call, issues: list[str]
) -> dict[str, object] | None:
    kw: dict[str, object] = {}
    for k in call.keywords:
        if k.arg is None or k.arg not in _ALLOWED_PREFIX_KEYS or k.arg in kw:
            issues.append(f"{rel}: unknown, duplicate, or unpacked prefix_rule keyword")
            return None
        try:
            kw[k.arg] = cast(object, ast.literal_eval(k.value))
        except _PARSE_ERR:
            issues.append(f"{rel}: prefix_rule arguments must be literals")
            return None
    return kw


def _validate_prefix_fields(rel: Path, kw: dict[str, object], issues: list[str]) -> None:
    dec = kw.get("decision")
    if not _is_token_list(kw.get("pattern")) or not (
        isinstance(dec, str) and dec in _ALLOWED_DECISIONS
    ):
        issues.append(f"{rel}: invalid prefix_rule pattern or decision")
    just = kw.get("justification")
    if not isinstance(just, str) or not just.strip():
        issues.append(f"{rel}: prefix_rule requires non-empty justification")
    if not (_is_token_list(kw.get("match")) and _is_token_list(kw.get("not_match"))):
        issues.append(f"{rel}: prefix_rule requires non-empty match and not_match lists")


def _validate_prefix_rule(rel: Path, stmt: ast.stmt, issues: list[str]) -> None:
    if not (isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Call)):
        issues.append(f"{rel}: only top-level prefix_rule(...) calls allowed")
        return
    call = stmt.value
    if not (isinstance(call.func, ast.Name) and call.func.id == "prefix_rule") or call.args:
        issues.append(f"{rel}: expected keyword-only prefix_rule(...) call")
        return
    kw = _extract_prefix_kwargs(rel, call, issues)
    if kw is not None:
        _validate_prefix_fields(rel, kw, issues)


def _check_one_codex_rule(root: Path, rel: Path, issues: list[str]) -> bytes | None:
    data, err = _read_confined(root, rel)
    if data is None:
        issues.append(err or f"{rel}: unreadable")
        return None
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        issues.append(f"{rel}: invalid UTF-8")
        return None
    try:
        tree = ast.parse(text, filename=str(rel))
    except _PARSE_ERR:
        issues.append(f"{rel}: invalid Starlark/Python syntax")
        return None
    if not tree.body:
        issues.append(f"{rel}: no prefix_rule definitions found")
    for stmt in tree.body:
        _validate_prefix_rule(rel, stmt, issues)
    return data


def check_codex_ast(root: Path, issues: list[str]) -> tuple[tuple[str, bytes], ...]:
    """Validate .codex/rules/*.rules Starlark shape via AST; return validated (name, bytes)."""
    c_dir = Path(".codex/rules")
    dfd = _open_dir_chain(root, c_dir.parts)
    if dfd is None:
        issues.append(f"{c_dir}: required non-symlink directory missing")
        return ()
    os.close(dfd)
    files = sorted(p.name for p in (root / c_dir).iterdir() if p.suffix == ".rules")
    if not files:
        issues.append(".codex/rules: empty policy inventory")
        return ()
    validated: list[tuple[str, bytes]] = []
    for name in files:
        if not name.startswith(_POLICY_PREFIXES):
            issues.append(f".codex/rules/{name}: filename must start with {_POLICY_PREFIXES}")
        data = _check_one_codex_rule(root, c_dir / name, issues)
        if data is not None:
            validated.append((name, data))
    return tuple(validated)


def _stage_snapshots(tmp_dir: Path, snapshots: Sequence[tuple[str, bytes]]) -> list[str]:
    staged: list[str] = []
    for name, payload in snapshots:
        dst = tmp_dir / name
        fd = os.open(dst, os.O_WRONLY | os.O_CREAT | os.O_EXCL | _NOFOLLOW, 0o600)
        try:
            view = memoryview(payload)
            while view:
                view = view[os.write(fd, view) :]
        finally:
            os.close(fd)
        staged.extend(("--rules", str(dst)))
    return staged


def _check_codex_engine(
    snapshots: Sequence[tuple[str, bytes]], *, require_codex: bool, issues: list[str]
) -> str:
    if not snapshots:
        return "skipped_empty"
    codex = shutil.which("codex")
    if codex is None:
        if require_codex:
            issues.append("codex-rules-check: 'codex' binary required (REQUIRE_CODEX=1) but absent")
            return "failed_missing"
        _ = sys.stderr.write("SKIP codex-rules-check: 'codex' binary not found on PATH\n")
        return "skipped_absent"
    with tempfile.TemporaryDirectory(prefix="codex-rules-") as raw_tmp:
        tmp_dir = Path(raw_tmp)
        os.chmod(tmp_dir, 0o700)
        rule_flags = _stage_snapshots(tmp_dir, snapshots)
        try:
            proc = subprocess.run(  # noqa: S603 - explicit local codex binary invocation
                (codex, "execpolicy", "check", *rule_flags, "--", "git", "status"),
                cwd=tmp_dir,
                capture_output=True,
                timeout=_ENGINE_TIMEOUT_S,
                check=False,
            )
        except subprocess.TimeoutExpired:
            issues.append(f"codex execpolicy check timed out after {_ENGINE_TIMEOUT_S}s")
            return "failed_timeout"
    if proc.returncode != 0:
        issues.append(f"codex execpolicy check failed (exit {proc.returncode})")
        return "failed_engine"
    return "passed"


def run_codex_checks(
    root: Path, *, require_codex: bool = False, run_codex_engine: bool = False
) -> tuple[tuple[str, ...], str]:
    """Run Codex Starlark AST checks and optional live codex execpolicy on validated snapshots."""
    issues: list[str] = []
    snapshots = check_codex_ast(root, issues)
    if issues:
        return tuple(issues), "skipped_static_failed"
    engine_status = "not_requested"
    if run_codex_engine or require_codex:
        engine_status = _check_codex_engine(snapshots, require_codex=require_codex, issues=issues)
    return tuple(issues), engine_status


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Validate Codex Starlark execpolicy rules.")
    _ = parser.add_argument("--root", type=Path, default=Path("."))
    _ = parser.add_argument("--format", choices=("text", "json"), default="text")
    _ = parser.add_argument("--codex-engine", action="store_true")
    _ = parser.add_argument("--require-codex", action="store_true")
    ns = parser.parse_args(argv)
    issues, engine = run_codex_checks(
        cast(Path, ns.root),
        require_codex=cast(bool, ns.require_codex),
        run_codex_engine=cast(bool, ns.codex_engine),
    )
    if cast(str, ns.format) == "json":
        payload = {"ok": not issues, "codex_engine": engine, "issues": list(issues)}
        _ = sys.stdout.write(json.dumps(payload, indent=2, sort_keys=True) + "\n")
    elif issues:
        _ = sys.stderr.write("\n".join(f"FAIL {item}" for item in issues) + "\n")
    else:
        _ = sys.stdout.write(f"OK check_codex_rules (engine={engine}): 0 issues\n")
    return 1 if issues else 0


if __name__ == "__main__":
    raise SystemExit(main())
