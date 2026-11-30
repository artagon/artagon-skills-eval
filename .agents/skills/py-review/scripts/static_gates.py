#!/usr/bin/env python3
"""Read-only Stage 1 static gates for py-review (.venv -> opt-in uv -> PATH)."""

from __future__ import annotations

import argparse
import importlib.util
import json
import math
import os
import shutil
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Final, NamedTuple, Protocol, cast

DEFAULT_GATE_TIMEOUT: Final = 120.0
_NOT_RUN: Final = frozenset({"not_configured", "skipped_untrusted_plugins"})
_BAD_STATUS: Final = frozenset({"skipped_untrusted_plugins", "config_error"})


class _UtilMod(Protocol):
    def as_map(self, v: object) -> dict[object, object] | None: ...
    def as_list(self, v: object) -> list[object] | None: ...
    def run_cmd_pg(
        self, c: Path, cmd: Sequence[str], *, timeout: float
    ) -> tuple[int, str, str]: ...
    def has_ini_section(self, p: Path, sec: str) -> bool: ...
    def load_pyproject(self, c: Path) -> tuple[dict[object, object] | None, str | None]: ...
    def inspect_radon_contract(self, c: Path) -> tuple[int, str]: ...
    def resolve_project_root(self, c: Path, exp: str | None) -> Path: ...
    def inspect_mypy_cfg(self, c: Path, d: Path | None) -> tuple[Path | None, bool, bool]: ...


def _load_util() -> _UtilMod:
    path = Path(__file__).resolve().with_name("_review_util.py")
    spec = importlib.util.spec_from_file_location("_py_review_util_sg", path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Missing helper module: {path}")
    mod = importlib.util.module_from_spec(spec)
    prev = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        spec.loader.exec_module(mod)
    finally:
        sys.dont_write_bytecode = prev
    return cast(_UtilMod, cast(object, mod))


_U: Final[_UtilMod] = _load_util()


class GateResult(NamedTuple):
    gate: str
    status: str
    returncode: int
    output: str


def inspect_radon_contract(cwd: Path) -> tuple[int, str]:
    return _U.inspect_radon_contract(cwd)


def _use_uv_env() -> bool:
    # ast-grep-ignore: cfg-no-os-environ-outside-boundary
    return os.environ.get("STATIC_GATES_USE_UV_RUN", "") == "1"


def _resolve_tool(
    cwd: Path, tool: str, args: Sequence[str], *, use_uv: bool = False
) -> tuple[list[str] | None, str]:
    for venv_dir in (".venv", "venv"):
        cand = cwd / venv_dir / "bin" / tool
        if os.path.lexists(cand):
            if cand.is_file() and os.access(cand, os.X_OK):
                return [str(cand), *args], ""
            return None, f"unreadable or broken venv executable: {cand}"
    uv_on = (use_uv or _use_uv_env()) and (cwd / "uv.lock").is_file()
    if uv_on and (uv := shutil.which("uv")) is not None:
        return [uv, "run", "--offline", "--frozen", "--no-sync", tool, *args], ""
    return [shutil.which(tool) or tool, *args], ""


def resolve_tool_cmd(
    cwd: Path, tool: str, args: Sequence[str], *, use_uv_run: bool = False
) -> list[str]:
    return _resolve_tool(cwd, tool, args, use_uv=use_uv_run)[0] or [tool, *args]


def _run_one(
    cwd: Path, name: str, on: bool, tool: str, args: Sequence[str], t: float, uv: bool
) -> GateResult:
    if not on:
        return GateResult(name, "not_configured", 0, "")
    cmd, err = _resolve_tool(cwd, tool, args, use_uv=uv)
    if cmd is None:
        return GateResult(name, "failed", 127, err)
    rc, out, serr = _U.run_cmd_pg(cwd, cmd, timeout=t)
    body = "\n".join(p for p in (out.strip(), serr.strip()) if p)
    return GateResult(name, "passed" if rc == 0 else "failed", rc, body)


def run_radon_gate(
    cwd: Path,
    targets: Sequence[str],
    *,
    timeout: float = DEFAULT_GATE_TIMEOUT,
    use_uv_run: bool = False,
) -> GateResult:
    code, detail = inspect_radon_contract(cwd)
    if code != 0:
        st, rc = ("not_configured", 0) if code == 42 else ("config_error", code)
        return GateResult("radon", st, rc, detail)
    args = ("cc", "-n", "C", "--", *targets)
    res = _run_one(cwd, "radon", True, "radon", args, timeout, use_uv_run)
    if res.returncode != 0:
        return res
    st = "failed" if res.output else "passed"
    return GateResult("radon", st, int(bool(res.output)), res.output)


def resolve_project_root(cwd: Path, explicit_root: str | None) -> Path:
    return _U.resolve_project_root(cwd, explicit_root)


def _run_mypy(
    cwd: Path,
    tgts: Sequence[str],
    on: bool,
    allow: bool,
    diff: Path | None,
    t: float,
    uv: bool,
) -> GateResult:
    cfg, untrusted, mod = _U.inspect_mypy_cfg(cwd, diff)
    if not (on or cfg is not None):
        return GateResult("mypy", "not_configured", 0, "")
    if not allow and (mod or untrusted):
        why = "PR modifies mypy config" if mod else "untrusted mypy plugins/executable"
        return GateResult("mypy", "skipped_untrusted_plugins", 0, f"mypy: skipped ({why})")
    cfg_args = ("--config-file", str(cfg)) if cfg is not None else ()
    args = ("--no-incremental", "--cache-dir=/dev/null", *cfg_args, "--", *tgts)
    return _run_one(cwd, "mypy", True, "mypy", args, t, uv)


def run_static_gates(
    cwd: Path,
    targets: Sequence[str],
    *,
    timeout: float = DEFAULT_GATE_TIMEOUT,
    allow_untrusted_plugins: bool = False,
    diff_json: Path | None = None,
    use_uv_run: bool = False,
) -> tuple[GateResult, ...]:
    tbl, err = _U.load_pyproject(cwd)
    tool = _U.as_map(tbl.get("tool")) if (tbl is not None and err is None) else None
    pyp = (cwd / "pyproject.toml").is_file()
    ruff_on = pyp or any((cwd / f).is_file() for f in ("ruff.toml", ".ruff.toml"))
    bp_on = pyp or (cwd / "pyrightconfig.json").is_file()
    il_on = (
        (cwd / ".importlinter").is_file()
        or _U.has_ini_section(cwd / "setup.cfg", "importlinter")
        or bool(tool and _U.as_map(tool.get("importlinter")))
    )
    chk = ("check", "--no-fix", "--no-fix-only", "--no-cache", "--", *targets)
    fmt = ("format", "--check", "--no-cache", "--", *targets)
    bp, il, al, uv = (
        ("--", *targets),
        ("--no-cache",),
        allow_untrusted_plugins,
        use_uv_run,
    )
    return (
        _run_one(cwd, "ruff-check", ruff_on, "ruff", chk, timeout, uv),
        _run_one(cwd, "ruff-format", ruff_on, "ruff", fmt, timeout, uv),
        _run_mypy(cwd, targets, pyp, al, diff_json, timeout, uv),
        _run_one(cwd, "basedpyright", bp_on, "basedpyright", bp, timeout, uv),
        run_radon_gate(cwd, targets, timeout=timeout, use_uv_run=uv),
        _run_one(cwd, "lint-imports", il_on, "lint-imports", il, timeout, uv),
    )


def _emit_text(results: tuple[GateResult, ...], degraded: bool) -> None:
    for r in results:
        _ = sys.stdout.write(f"{r.gate}: {r.status} (exit {r.returncode})\n")
        if r.output:
            _ = sys.stderr.write(f"{r.output}\n")
    if degraded:
        _ = sys.stdout.write("degraded: true\n")


def _exit_code(results: tuple[GateResult, ...], degraded: bool) -> int:
    codes = {r.returncode for r in results}
    if degraded or 2 in codes:
        return 2
    return 124 if 124 in codes else (1 if any(codes) else 0)


def _emit(results: tuple[GateResult, ...], fmt: str, root: Path) -> int:
    all_unconf = all(r.status == "not_configured" for r in results)
    none_ran = all(r.status in _NOT_RUN for r in results)
    degraded = none_ran or any(r.status in _BAD_STATUS for r in results)
    if fmt == "json":
        doc: dict[str, object] = {
            "degraded": degraded,
            "gates": [r._asdict() for r in results],
            "mutations": "none",
            "project_root": str(root),
            "tests_executed": False,
        }
        _ = sys.stdout.write(json.dumps(doc, indent=2, sort_keys=True) + "\n")
    else:
        _emit_text(results, degraded)
    if all_unconf:
        msg = "ERROR: all static gates are not_configured; pass --project-root\n"
        _ = sys.stderr.write(msg)
    return _exit_code(results, degraded)


def _rebase_targets(raw_t: Sequence[str], cwd: Path, root: Path) -> tuple[str, ...]:
    if root == cwd:
        return tuple(raw_t)
    out: list[str] = []
    for target in raw_t:
        p = Path(target)
        if p.is_absolute() or (root / p).exists() or not (cwd / p).exists():
            out.append(target)
            continue
        res = (cwd / p).resolve()
        out.append(res.relative_to(root).as_posix() if res.is_relative_to(root) else str(res))
    return tuple(out)


def _run_radon_only(root: Path, targets: Sequence[str], t: float, uv: bool) -> int:
    res = run_radon_gate(root, targets or ("src",), timeout=t, use_uv_run=uv)
    if res.output:
        stream = sys.stdout if res.returncode == 0 else sys.stderr
        _ = stream.write(f"{res.output}\n")
    return res.returncode


def _run_cli(ns: argparse.Namespace, cwd: Path, t: float) -> int:
    rp: object = getattr(ns, "project_root", None)
    root = resolve_project_root(cwd, rp if isinstance(rp, str) and rp else None)
    raw_t = [str(x) for x in (_U.as_list(getattr(ns, "targets", [])) or [])]
    targets = _rebase_targets(raw_t, cwd, root)
    uv = bool(getattr(ns, "use_uv_run", False))
    if bool(getattr(ns, "check_radon_only", False)):
        return _run_radon_only(root, targets, t, uv)
    da: object = getattr(ns, "diff_json", None)
    diff = da if isinstance(da, Path) else None
    allow = bool(getattr(ns, "allow_untrusted_plugins", False))
    try:
        res_all = run_static_gates(
            root,
            targets or (".",),
            timeout=t,
            allow_untrusted_plugins=allow,
            diff_json=diff,
            use_uv_run=uv,
        )
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        _ = sys.stderr.write(f"ERROR: {exc}\n")
        return 2
    return _emit(res_all, str(getattr(ns, "format", "text")), root)


def main(argv: Sequence[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Run read-only Python static gates.")
    for opt, dft in (("--cwd", "."), ("--project-root", None)):
        _ = p.add_argument(opt, default=dft)
    for flag in ("--allow-untrusted-plugins", "--check-radon-only", "--use-uv-run"):
        _ = p.add_argument(flag, action="store_true")
    _ = p.add_argument("--diff-json", type=Path, default=None)
    _ = p.add_argument("--timeout", type=float, default=DEFAULT_GATE_TIMEOUT)
    _ = p.add_argument("--format", choices=("json", "text"), default="text")
    _ = p.add_argument("targets", nargs="*")
    ns = p.parse_args(argv)
    t = float(getattr(ns, "timeout", DEFAULT_GATE_TIMEOUT))
    if not math.isfinite(t) or t <= 0:
        _ = sys.stderr.write(f"ERROR: --timeout must be finite and > 0, got {t!r}\n")
        return 2
    return _run_cli(ns, Path(str(getattr(ns, "cwd", "."))).resolve(), t)


if __name__ == "__main__":
    raise SystemExit(main())
