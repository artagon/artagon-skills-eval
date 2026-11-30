"""Shared stdlib helpers for py-review Tier-0 scripts (no third-party imports)."""

from __future__ import annotations

import configparser
import contextlib
import json
import os
import re
import signal
import subprocess
import tomllib
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Final, cast

type ObjMap = Mapping[object, object]
RADON_RE: Final = re.compile(r"^\s*radon(?:\s|\[|[<>=!~;]|$)", re.IGNORECASE)
MYPY_CFGS: Final = ("mypy.ini", ".mypy.ini", "pyproject.toml", "setup.cfg")
MYPY_OPTS: Final = ("plugins", "python_executable", "python-executable")
_UNTRUSTED_RE: Final = re.compile(
    r"^[+-](?![+-]{2}).*\b(?:plugins|python[_-]executable)\b", re.MULTILINE
)
_HEX_SHA_RE: Final = re.compile(r"^[0-9a-f]{7,64}$")
_GIT_BASE: Final = ("git", "-c", "color.ui=never", "-c", "diff.external=", "diff")
_GIT_DIFF: Final = (*_GIT_BASE, "-U0", "--no-color", "--no-ext-diff", "--no-textconv")


def as_map(v: object) -> dict[object, object] | None:
    return cast(dict[object, object], v) if isinstance(v, dict) else None


def as_list(v: object) -> list[object] | None:
    return cast(list[object], v) if isinstance(v, list) else None


def kill_group(proc: subprocess.Popen[bytes]) -> None:
    try:
        os.killpg(proc.pid, signal.SIGKILL) if os.name != "nt" else proc.kill()
    except OSError as exc:
        if not isinstance(exc, ProcessLookupError):
            proc.kill()
    with contextlib.suppress(subprocess.TimeoutExpired):
        _ = proc.wait(timeout=2.0)


def run_cmd_pg(cwd: Path, cmd: Sequence[str], *, timeout: float) -> tuple[int, str, str]:
    try:
        proc = subprocess.Popen(
            cmd,
            cwd=cwd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=(os.name != "nt"),
        )
    except OSError as exc:
        return 127, "", str(exc)
    try:
        out, err = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        kill_group(proc)
        return 124, "", f"timed out after {timeout:.1f}s"
    except BaseException:
        kill_group(proc)
        raise
    return (
        proc.returncode,
        out.decode("utf-8", "replace"),
        err.decode("utf-8", "replace"),
    )


def read_ini_cp(path: Path) -> tuple[configparser.ConfigParser | None, bool]:
    if not path.is_file():
        return None, False
    cp = configparser.ConfigParser(interpolation=None, strict=False)
    try:
        cp.read_string(path.read_bytes().decode("utf-8", "replace"))
    except (OSError, configparser.Error):
        return None, True
    return cp, False


def has_ini_section(path: Path, section: str) -> bool:
    cp, _ = read_ini_cp(path)
    return cp is not None and cp.has_section(section)


def _extract_entries(val: object, *, inc: bool) -> list[str] | None:
    if (items := as_list(val)) is None:
        return None
    out: list[str] = []
    for item in items:
        if isinstance(item, str):
            out.append(item)
            continue
        tbl = as_map(item)
        if not (inc and tbl is not None and set(tbl) == {"include-group"}):
            return None
        if not isinstance(tbl["include-group"], str):
            return None
    return out


def _extract_grouped(raw: object, *, inc: bool) -> list[str] | None:
    if (tbl := as_map(raw)) is None:
        return None
    out: list[str] = []
    for k, v in tbl.items():
        grp = _extract_entries(v, inc=inc) if isinstance(k, str) else None
        if grp is None:
            return None
        out.extend(grp)
    return out


def _dep_specs(data: ObjMap, proj: ObjMap, uv_tbl: ObjMap) -> list[str] | None:
    parts = (
        _extract_entries(proj.get("dependencies", []), inc=False),
        _extract_grouped(proj.get("optional-dependencies", {}), inc=False),
        _extract_grouped(data.get("dependency-groups", {}), inc=True),
        _extract_entries(uv_tbl.get("dev-dependencies", []), inc=False),
    )
    if any(p is None for p in parts):
        return None
    return [s for p in parts if p for s in p]


def _validate_pyproject(data: ObjMap) -> tuple[bool, str | None]:
    tool, proj = as_map(data.get("tool", {})), as_map(data.get("project", {}))
    if tool is None or proj is None:
        return False, "ERROR: pyproject.toml [tool] and [project] must be tables"
    if "radon" in tool and as_map(tool["radon"]) is None:
        return False, "ERROR: pyproject.toml [tool.radon] must be a table"
    if (uv_tbl := as_map(tool["uv"]) if "uv" in tool else {}) is None:
        return False, "ERROR: pyproject.toml [tool.uv] must be a table"
    if (specs := _dep_specs(data, proj, uv_tbl)) is None:
        return False, "ERROR: malformed pyproject.toml dependency table"
    return ("radon" in tool or any(RADON_RE.match(s) for s in specs)), None


def load_pyproject(cwd: Path) -> tuple[dict[object, object] | None, str | None]:
    pyp = cwd / "pyproject.toml"
    if not (pyp.exists() or pyp.is_symlink()):
        return None, None
    try:
        tbl = as_map(cast(object, tomllib.loads(pyp.read_text(encoding="utf-8"))))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
        return None, f"ERROR: Failed to parse pyproject.toml: {exc}"
    return (tbl, None) if tbl is not None else (None, "ERROR: pyproject root not table")


def inspect_radon_contract(cwd: Path) -> tuple[int, str]:
    tbl, err = load_pyproject(cwd)
    if err is not None:
        return 2, err
    conf, verr = _validate_pyproject(tbl) if tbl is not None else (False, None)
    if verr is not None:
        return 2, verr
    has_cfg = any((cwd / f).is_file() for f in ("radon.cfg", ".radon.cfg"))
    ok = has_cfg or conf or has_ini_section(cwd / "setup.cfg", "radon")
    return (0, "configured") if ok else (42, "radon: not configured")


def git_root(cwd: Path) -> Path | None:
    rc, out, _ = run_cmd_pg(cwd, ("git", "rev-parse", "--show-toplevel"), timeout=10.0)
    return Path(out.splitlines()[0]).resolve() if rc == 0 and out.strip() else None


_CFG_A: Final = ("ruff.toml", ".ruff.toml", "pyrightconfig.json")
_CFG_B: Final = ("radon.cfg", ".radon.cfg", ".importlinter")


def resolve_project_root(cwd: Path, explicit: str | None) -> Path:
    if explicit:
        return Path(explicit).resolve()
    cfgs = (*MYPY_CFGS, *_CFG_A, *_CFG_B)
    if any((cwd / n).is_file() for n in cfgs):
        return cwd
    if (top := git_root(cwd)) and any((top / n).is_file() for n in cfgs):
        return top
    return cwd


def _dirs_to_root(cwd: Path) -> tuple[Path, ...]:
    cur, top = cwd.resolve(), git_root(cwd)
    if top is not None and not cur.is_relative_to(top):
        return (cur,)
    dirs: list[Path] = [cur]
    while cur != top and cur.parent != cur:
        cur = cur.parent
        dirs.append(cur)
    return tuple(dirs)


def _dir_mypy_cfg(d: Path) -> Path | None:
    for name in ("mypy.ini", ".mypy.ini"):
        if (p := d / name).is_file():
            return p
    if (pyp := d / "pyproject.toml").is_file():
        tbl, err = load_pyproject(d)
        tool = as_map(tbl.get("tool")) if tbl is not None else None
        if err is not None or (tool is not None and "mypy" in tool):
            return pyp
    if (sc := d / "setup.cfg").is_file() and has_ini_section(sc, "mypy"):
        return sc
    return None


def _nonempty_opt(val: object) -> bool:
    if isinstance(val, str):
        return bool(val.strip())
    if (items := as_list(val)) is not None:
        return any(str(v).strip() for v in items)
    return val is not None


def _toml_untrusted_mypy(parent: Path) -> bool:
    tbl, err = load_pyproject(parent)
    if err is not None or tbl is None:
        return True
    mypy = as_map((as_map(tbl.get("tool")) or {}).get("mypy")) or {}
    return any(_nonempty_opt(mypy.get(k)) for k in MYPY_OPTS)


def _cfg_untrusted_mypy(cfg: Path) -> bool:
    if cfg.name == "pyproject.toml":
        return _toml_untrusted_mypy(cfg.parent)
    cp, parse_err = read_ini_cp(cfg)
    if parse_err or cp is None:
        return True
    return cp.has_section("mypy") and any(cp.get("mypy", k, fallback="").strip() for k in MYPY_OPTS)


def _rel_mypy_cfgs(dirs: Sequence[Path], root: Path) -> tuple[str, ...]:
    rel = [d.relative_to(root) for d in dirs if d.is_relative_to(root)]
    return tuple((rd / f).as_posix() for rd in rel for f in MYPY_CFGS) or MYPY_CFGS


def _valid_merge_base(doc: dict[object, object]) -> str | None:
    base = doc.get("merge_base")
    return base if isinstance(base, str) and _HEX_SHA_RE.match(base) else None


def _diff_hits_mypy(diff_json: Path | None, dirs: Sequence[Path]) -> bool:
    if diff_json is None:
        return False
    doc = as_map(cast(object, json.loads(diff_json.read_text(encoding="utf-8"))))
    if doc is None or (base := _valid_merge_base(doc)) is None:
        return True
    rr = doc.get("repo_root")
    root = Path(rr).resolve() if isinstance(rr, str) and rr else dirs[0]
    cmd = (*_GIT_DIFF, base, "--", *_rel_mypy_cfgs(dirs, root))
    rc, out, _ = run_cmd_pg(root, cmd, timeout=15.0)
    return rc != 0 or _UNTRUSTED_RE.search(out) is not None


def inspect_mypy_cfg(c: Path, d: Path | None) -> tuple[Path | None, bool, bool]:
    dirs = _dirs_to_root(c)
    cfg = next((hit for p in dirs if (hit := _dir_mypy_cfg(p)) is not None), None)
    return cfg, cfg is not None and _cfg_untrusted_mypy(cfg), _diff_hits_mypy(d, dirs)
