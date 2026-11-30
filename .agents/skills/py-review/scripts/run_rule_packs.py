#!/usr/bin/env python3
"""Portable Stage 2 ast-grep rule-pack runner across native, APM, and standalone installs."""

from __future__ import annotations

import argparse
import importlib.util
import json
import math
import re
import shutil
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Final, NamedTuple, Protocol, cast

_SCAN_OK_RE: Final = re.compile(r"^(?:Error:\s+\d+\s+error\(s\)\s+found in code\.|Help:\s+.*)$")
DEFAULT_SCAN_TIMEOUT: Final = 120.0


class PackDiscovery(NamedTuple):
    install_shape: str
    configs: tuple[Path, ...]
    executed_packs: tuple[str, ...]
    missing_packs: tuple[str, ...]
    available_lenses: tuple[str, ...]
    missing_lenses: tuple[str, ...]
    config_packs: tuple[tuple[str, ...], ...] = ()


class RuleFinding(NamedTuple):
    file: str
    line: int
    start_col: int
    end_line: int
    end_col: int
    rule_id: str
    ast_grep_severity: str
    review_severity: str
    message: str
    note: str


class _ReviewMod(Protocol):
    def as_list(self, v: object) -> list[object] | None: ...
    def run_cmd_pg(
        self, c: Path, cmd: Sequence[str], *, timeout: float
    ) -> tuple[int, str, str]: ...


class _PackMod(Protocol):
    CANONICAL_PACKS: tuple[str, ...]
    DOMAIN_LENS_FILES: Mapping[str, tuple[str, ...]]
    DOMAIN_LENSES: tuple[str, ...]

    def map_review_severity(self, ast_grep_severity: str, rule_id: str) -> str: ...
    def discover_packs(self, script_path: Path) -> PackDiscovery: ...
    def load_diff_lines(self, path: Path, cwd: Path) -> dict[Path, frozenset[int]]: ...
    def parse_stdout(self, raw: str) -> list[RuleFinding] | None: ...
    def validate_targets(self, targets: Sequence[str], cwd: Path) -> str | None: ...


def _load_sibling(filename: str, mod_name: str) -> object:
    path = Path(__file__).resolve().with_name(filename)
    spec = importlib.util.spec_from_file_location(mod_name, path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Missing helper module: {path}")
    mod, prev = importlib.util.module_from_spec(spec), sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        spec.loader.exec_module(mod)
    finally:
        sys.dont_write_bytecode = prev
    return cast(object, mod)


_RU: Final[_ReviewMod] = cast(_ReviewMod, _load_sibling("_review_util.py", "_py_ru_rrp"))
_PU: Final[_PackMod] = cast(_PackMod, _load_sibling("_pack_util.py", "_py_pu_rrp"))
CANONICAL_PACKS: Final[tuple[str, ...]] = _PU.CANONICAL_PACKS
DOMAIN_LENS_FILES: Final[Mapping[str, tuple[str, ...]]] = _PU.DOMAIN_LENS_FILES
DOMAIN_LENSES: Final[tuple[str, ...]] = _PU.DOMAIN_LENSES


def map_review_severity(ast_grep_severity: str, rule_id: str) -> str:
    return _PU.map_review_severity(ast_grep_severity, rule_id)


def discover_packs(script_path: Path | None = None) -> PackDiscovery:
    return _PU.discover_packs(script_path or Path(__file__))


def _filter_by_diff(
    findings: Sequence[RuleFinding],
    diff_lines: Mapping[Path, frozenset[int]] | None,
    cwd: Path,
) -> tuple[RuleFinding, ...]:
    seen: set[tuple[str, str, int, int, int, int]] = set()
    kept: list[RuleFinding] = []
    for f in findings:
        key = (f.file, f.rule_id, f.line, f.start_col, f.end_line, f.end_col)
        if key in seen:
            continue
        ls = None if diff_lines is None else diff_lines.get((cwd / f.file).resolve(), frozenset())
        if ls is not None and not any(ln in ls for ln in range(f.line, f.end_line + 1)):
            continue
        seen.add(key)
        kept.append(f)
    kept.sort(key=lambda f: (f.file, f.line, f.start_col, f.end_line, f.end_col, f.rule_id))
    return tuple(kept)


def _scan_one(
    exe: str, cfg: Path, targets: Sequence[str], cwd: Path, t: float
) -> tuple[list[RuleFinding] | None, int, str]:
    cmd = [exe, "scan", "--json", "--config", str(cfg), "--", *targets]
    rc, out, err = _RU.run_cmd_pg(cwd, cmd, timeout=t)
    if rc in (124, 127):
        return None, rc, f"ERROR: ast-grep failed: {err}"
    if rc not in (0, 1):
        return None, rc, f"ERROR: ast-grep failed ({rc}): {err.strip()}"
    lns = [ln.strip() for ln in err.splitlines() if ln.strip()]
    errs = lns if rc == 0 else [ln for ln in lns if not _SCAN_OK_RE.match(ln)]
    if errs:
        return (
            None,
            2,
            f"ERROR: ast-grep reported I/O or scanner errors: {'; '.join(errs)}",
        )
    if (parsed := _PU.parse_stdout(out)) is None:
        return (
            None,
            2,
            "ERROR: ast-grep --json output must be a valid array of finding records",
        )
    return parsed, 0, ""


def _execute_packs(
    disc: PackDiscovery,
    tgts: Sequence[str],
    cwd: Path,
    ag: str | None,
    diff: Mapping[Path, frozenset[int]] | None,
    t: float,
) -> tuple[tuple[RuleFinding, ...], tuple[str, ...], int, str]:
    if err := _PU.validate_targets(tgts, cwd):
        return (), (), 2, err
    if not (exe := ag or shutil.which("ast-grep")):
        return (), (), 127, "ERROR: ast-grep executable not found on PATH."
    if not disc.configs:
        return (), (), 2, "ERROR: No ast-grep sgconfig.yml packs discovered."
    cpacks = disc.config_packs or tuple(disc.executed_packs for _ in disc.configs)
    collected: list[RuleFinding] = []
    ran: set[str] = set()
    for cfg, packs in zip(disc.configs, cpacks, strict=True):
        parsed, rc, serr = _scan_one(exe, cfg, tgts, cwd, t)
        if parsed is None:
            return (), tuple(sorted(ran)), rc, serr
        collected.extend(parsed)
        ran.update(packs)
    return _filter_by_diff(collected, diff, cwd), tuple(sorted(ran)), 0, ""


def run_packs(
    discovery: PackDiscovery,
    targets: Sequence[str],
    cwd: Path,
    *,
    ast_grep_bin: str | None = None,
    diff_lines: Mapping[Path, frozenset[int]] | None = None,
    timeout: float = DEFAULT_SCAN_TIMEOUT,
) -> tuple[tuple[RuleFinding, ...], int, str]:
    findings, _, rc, err = _execute_packs(
        discovery, targets, cwd, ast_grep_bin, diff_lines, timeout
    )
    return findings, rc, err


def _emit(
    disc: PackDiscovery,
    findings: Sequence[RuleFinding],
    scoped: bool,
    fmt: str,
    executed: tuple[str, ...],
    err: str = "",
) -> int:
    total, n_exec = len(CANONICAL_PACKS), len(executed)
    degraded = bool(err or n_exec < total or disc.missing_packs or disc.missing_lenses)
    if fmt == "json":
        doc: dict[str, object] = {
            "available_lenses": list(disc.available_lenses),
            "coverage": f"{n_exec}/{total}",
            "degraded": degraded,
            "diff_scoped": scoped,
            "error": err,
            "executed_packs": list(executed),
            "findings": [f._asdict() for f in findings],
            "install_shape": disc.install_shape,
            "missing_lenses": list(disc.missing_lenses),
            "missing_packs": list(disc.missing_packs),
            "packs_discovered": len(disc.executed_packs),
            "packs_executed": n_exec,
            "packs_total": total,
        }
        _ = sys.stdout.write(json.dumps(doc, indent=2, sort_keys=True) + "\n")
        return 0
    miss_l = ", ".join(f"{ln} (lens not installed)" for ln in disc.missing_lenses) or "none"
    hdr = [
        f"install_shape: {disc.install_shape}\nrule packs executed: {n_exec}/{total}",
        f"missing rule packs: {', '.join(disc.missing_packs) or 'none'}",
        f"missing domain lenses: {miss_l}",
    ]
    rows = [
        f"[{f.file}:{f.line}] [{f.review_severity}] ({f.rule_id}) {f.message}" for f in findings
    ]
    _ = sys.stdout.write("\n".join([*hdr, *rows]) + "\n")
    return 0


def _fail(
    disc: PackDiscovery,
    scoped: bool,
    fmt: str,
    rc: int,
    err: str,
    ran: tuple[str, ...] = (),
) -> int:
    _ = sys.stderr.write(f"{err}\n")
    if fmt == "json":
        _ = _emit(disc, (), scoped, fmt, ran, err)
    return rc


def _resolve_diff(
    d_arg: object, full: bool, cwd: Path
) -> tuple[dict[Path, frozenset[int]] | None, str]:
    if full:
        return None, ""
    if not isinstance(d_arg, Path):
        return None, "ERROR: specify --diff-lines <path> or explicit --full."
    try:
        return _PU.load_diff_lines(d_arg, cwd), ""
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
        return None, f"ERROR: invalid --diff-lines input: {exc}"


def main(argv: Sequence[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Execute portable py-* ast-grep rule packs.")
    for opt, dft in (("--cwd", "."), ("--ast-grep", "")):
        _ = p.add_argument(opt, default=dft)
    _ = p.add_argument("--diff-lines", type=Path)
    _ = p.add_argument("--full", action="store_true")
    _ = p.add_argument("--timeout", type=float, default=DEFAULT_SCAN_TIMEOUT)
    _ = p.add_argument("--format", choices=("text", "json"), default="text")
    _ = p.add_argument("targets", nargs="*")
    ns = p.parse_args(argv)
    fmt, t = str(getattr(ns, "format", "text")), float(getattr(ns, "timeout", 120.0))
    if not math.isfinite(t) or t <= 0:
        _ = sys.stderr.write(f"ERROR: --timeout must be finite and > 0, got {t!r}\n")
        return 2
    cwd, disc = Path(str(getattr(ns, "cwd", "."))).resolve(), discover_packs()
    full = bool(getattr(ns, "full", False))
    diff, derr = _resolve_diff(getattr(ns, "diff_lines", None), full, cwd)
    if derr:
        return _fail(disc, not full, fmt, 2, derr)
    tgts = tuple(str(x) for x in (_RU.as_list(getattr(ns, "targets", [])) or [])) or (".",)
    ag = str(getattr(ns, "ast_grep", "")) or None
    findings, ran, rc, err = _execute_packs(disc, tgts, cwd, ag, diff, t)
    if rc != 0:
        return _fail(disc, diff is not None, fmt, rc, err, ran)
    return _emit(disc, findings, diff is not None, fmt, ran)


if __name__ == "__main__":
    raise SystemExit(main())
