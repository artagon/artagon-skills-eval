#!/usr/bin/env python3
"""Read-only Stop hook lint gate (trusted worktrees; .venv -> opt-in uv -> PATH)."""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import signal
import stat
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Final, NamedTuple, cast

MAX_ALLOWED_SECONDS: Final = 170.0
DEFAULT_MAX_SECONDS: Final = 150.0
_RUFF_CFGS: Final = frozenset({"ruff.toml", ".ruff.toml"})
_TYPE_CFGS: Final = ("pyproject.toml", "pyrightconfig.json", "mypy.ini", ".mypy.ini")
_CONFIG_NAMES: Final = frozenset((*_RUFF_CFGS, *_TYPE_CFGS, "setup.cfg"))
_GIT_SPECS: Final = ("*.py", "*.pyi", *(f"*{n}" for n in sorted(_CONFIG_NAMES)))
_RC: Final = ("--no-cache", "--force-exclude")
_RUFF_CHK: Final = ("check", "--no-fix", "--no-fix-only", *_RC)
_MYPY_ARGS: Final = ("--no-incremental", f"--cache-dir={os.devnull}")
_SIGS: Final = (signal.SIGTERM, signal.SIGINT)


class CheckerSpec(NamedTuple):
    tool: str
    args: tuple[str, ...]
    per_file: bool
    label: str


CHECKERS: Final[tuple[CheckerSpec, ...]] = (
    CheckerSpec("ruff", _RUFF_CHK, True, "ruff"),
    CheckerSpec("ruff", ("format", "--check", *_RC), True, "ruff format"),
    CheckerSpec("mypy", _MYPY_ARGS, False, "mypy"),
    CheckerSpec("basedpyright", (), False, "basedpyright"),
)


def _env(key: str) -> str:
    # ast-grep-ignore: cfg-no-os-environ-outside-boundary
    return os.environ.get(key, "")


def _parse_max_seconds() -> float:
    if not (raw := _env("LINT_GATE_MAX_SECONDS").strip()):
        return DEFAULT_MAX_SECONDS
    try:
        val = float(raw)
    except ValueError:
        val = -1.0
    if not (0 < val < float("inf")):
        raise ValueError(f"Invalid LINT_GATE_MAX_SECONDS: {raw!r}")
    if val > MAX_ALLOWED_SECONDS:
        _ = sys.stderr.write(f"lint-gate: clamping {raw!r} to 170s\n")
    return min(val, MAX_ALLOWED_SECONDS)


def _rem(deadline: float | None, cap: float) -> float:
    left = cap if deadline is None else deadline - time.monotonic()
    if left <= 0:
        raise RuntimeError("Lint gate exceeded global time budget")
    return min(cap, left)


def _run_proc(cmd: list[str], cwd: Path, t: float) -> tuple[int, bytes, bytes]:
    pp, new_sess = subprocess.PIPE, os.name != "nt"
    p = subprocess.Popen(cmd, cwd=cwd, stdout=pp, stderr=pp, start_new_session=new_sess)
    try:
        out, err = p.communicate(timeout=t)
    except BaseException:
        with contextlib.suppress(OSError):
            os.killpg(p.pid, signal.SIGKILL) if new_sess else p.kill()
        with contextlib.suppress(OSError):
            p.kill()
        with contextlib.suppress(subprocess.TimeoutExpired):
            _ = p.wait(timeout=2.0)
        raise
    return p.returncode, out, err


def _strip_single_git_newline(raw: bytes) -> bytes:
    end = b"\r\n" if os.name == "nt" and raw.endswith(b"\r\n") else b"\n"
    return raw.removesuffix(end)


def _run_git(cmd: list[str], cwd: Path, dl: float | None) -> bytes:
    try:
        rc, out, err = _run_proc(cmd, cwd, _rem(dl, 10.0))
    except (subprocess.SubprocessError, OSError) as exc:
        raise RuntimeError(f"Git discovery failed: {exc}") from exc
    if rc != 0:
        raise RuntimeError(f"Git exited {rc}: {err.decode('utf-8', 'replace').strip()}")
    return out


def resolve_git_root(cwd: Path, *, deadline: float | None = None) -> Path:
    out = _run_git(["git", "rev-parse", "--show-toplevel"], cwd, deadline)
    if not (raw := _strip_single_git_newline(out)):
        raise RuntimeError("Git discovery failed: empty worktree root")
    return Path(os.fsdecode(raw)).resolve()


def _is_confined_regular_file(root: Path, rel_name: str) -> bool:
    rel = Path(rel_name)
    if not rel_name or rel.is_absolute() or not {"", ".", ".."}.isdisjoint(rel.parts):
        return False
    cur = root
    if any((cur := cur / part).is_symlink() for part in rel.parts):
        return False
    try:
        ok_root = cur.resolve().is_relative_to(root.resolve())
        return stat.S_ISREG(cur.lstat().st_mode) and ok_root
    except OSError:
        return False


def discover_dirty_targets(
    repo_root: Path, *, deadline: float | None = None
) -> tuple[list[str], list[str]]:
    d = ["git", "diff", "--name-only", "-z", "--diff-filter=d"]
    u = ["git", "ls-files", "-z", "--others", "--exclude-standard", "--", *_GIT_SPECS]
    cmds = [[*d, "--", *_GIT_SPECS], [*d, "--cached", "--", *_GIT_SPECS], u]
    if base := _env("LINT_GATE_BASE_REF").strip():
        if base.startswith("-"):
            raise RuntimeError(f"Invalid LINT_GATE_BASE_REF: {base!r}")
        cmds.append([*d, f"{base}..HEAD", "--", *_GIT_SPECS])
    py_f, cfg_f = set[str](), set[str]()
    for cmd in cmds:
        for raw in _run_git(cmd, repo_root, deadline).split(b"\0"):
            if _is_confined_regular_file(repo_root, name := os.fsdecode(raw)):
                if name.endswith((".py", ".pyi")):
                    py_f.add(name)
                elif Path(name).name in _CONFIG_NAMES:
                    cfg_f.add(name)
    return sorted(py_f), sorted(cfg_f)


def resolve_tool(tool: str, root: Path) -> tuple[str, tuple[str, ...], str]:
    for vdir in (".venv", "venv"):
        cand = root / vdir / "bin" / tool
        if os.path.lexists(cand):
            if cand.is_file() and os.access(cand, os.X_OK):
                return ("available", (str(cand),), "")
            return ("env_error", (), f"broken venv executable: {cand}")
    uv_on = _env("LINT_GATE_USE_UV_RUN") == "1" and (root / "uv.lock").is_file()
    if uv_on and (uv := shutil.which("uv")):
        return "available", (uv, "run", "--offline", "--frozen", "--no-sync", tool), ""
    if (found := shutil.which(tool)) is not None:
        return ("available", (found,), "")
    return ("missing", (), "executable not found in .venv, uv, or PATH")


def _fmt_out(tool: str, rc: int, out_b: bytes, err_b: bytes) -> str:
    raw = [s.decode("utf-8", "replace").strip() for s in (out_b, err_b)]
    if not (txt := "\n".join(c for c in raw if c)):
        return f"({tool} exited with status {rc} and produced no output)"
    lns = txt.splitlines()
    more = len(lns) - 50
    return "\n".join((*lns[:50], f"... ({more} more lines)")) if more > 0 else txt


def _miss(spec: CheckerSpec, detail: str, skipped: list[str] | None) -> str | None:
    if _env("LINT_GATE_ALLOW_MISSING_TOOLS") != "1":
        return f"({spec.tool} not available: {detail})"
    if skipped is not None:
        skipped.append(spec.label)
    else:
        _ = sys.stderr.write(f"lint-gate: WARNING: skipped {spec.label!r}\n")
    return None


def run_checker(
    spec: CheckerSpec,
    files: list[str],
    cwd: Path,
    deadline: float | None = None,
    skipped: list[str] | None = None,
) -> str | None:
    st, pfx, det = resolve_tool(spec.tool, cwd)
    if st == "missing":
        return _miss(spec, det, skipped)
    if st == "env_error":
        return f"({spec.tool} failed before execution: {det})"
    cf: list[str] = []
    if spec.per_file:
        cf = [n if n.startswith(("./", "/")) else f"./{n}" for n in files]
    t = _rem(deadline, 120.0)
    try:
        rc, out, err = _run_proc([*pfx, *spec.args, *cf], cwd, t)
    except subprocess.TimeoutExpired:
        return f"(timed out after {t:.1f}s)"
    except OSError as exc:
        return f"(failed to execute {spec.tool}: {exc})"
    return None if rc == 0 else _fmt_out(spec.tool, rc, out, err)


def _read_stdin(dl: float) -> str:
    if sys.stdin.isatty():
        raise ValueError("Stop hook stdin cannot be a TTY")
    buf, err = list[str](), list[Exception]()

    def _rd() -> None:
        try:
            buf.append(sys.stdin.read(1_048_577))
        except Exception as exc:
            err.append(exc)

    th = threading.Thread(target=_rd, daemon=True)
    th.start()
    th.join(timeout=_rem(dl, MAX_ALLOWED_SECONDS))
    if th.is_alive():
        raise RuntimeError("Lint gate exceeded global time budget reading stdin")
    if err:
        raise ValueError(f"Failed reading stdin: {err[0]}")
    if len(raw := buf[0] if buf else "") > 1_048_576:
        raise ValueError("Stdin exceeds 1048576 bytes")
    return raw


def _parse_input(dl: float) -> Path | None:
    if not isinstance(obj := cast(object, json.loads(_read_stdin(dl))), dict):
        raise ValueError("Stop hook stdin must be a JSON object")
    d = cast(dict[object, object], obj)
    if type(stop := d.get("stop_hook_active", False)) is not bool:
        raise ValueError("'stop_hook_active' must be a JSON boolean")
    if stop:
        return None
    if not isinstance(cwd := d.get("cwd", "."), str) or not cwd:
        raise ValueError("'cwd' must be a non-empty string")
    return Path(cwd).resolve()


def _schedule(py_f: list[str], cfg_f: list[str]) -> tuple[CheckerSpec, ...]:
    if py_f:
        return CHECKERS
    names = {Path(p).name for p in cfg_f}
    dot = CheckerSpec("ruff", (*_RUFF_CHK, "."), False, "ruff")
    r = (dot,) if names & _RUFF_CFGS else ()
    t = tuple(s for s in CHECKERS if not s.per_file) if names - _RUFF_CFGS else ()
    return (*r, *t)


def _run_gate(dl: float) -> str | None:
    if (cwd := _parse_input(dl)) is None:
        return None
    root = resolve_git_root(cwd, deadline=dl)
    py_f, cfg_f = discover_dirty_targets(root, deadline=dl)
    if not (sched := _schedule(py_f, cfg_f)):
        return None
    skipped, errs = list[str](), list[str]()
    for spec in sched:
        try:
            if out := run_checker(spec, py_f, root, dl, skipped):
                errs.append(f"=== {spec.label} ===\n{out}")
        except RuntimeError as exc:
            errs.append(f"=== time budget ===\n{exc}")
            break
    if skipped:
        n, all_s = ", ".join(skipped), len(skipped) == len(sched)
        body = f"ALL {len(sched)} checkers were skipped ({n}); zero checks ran"
        msg = body if all_s else f"skipped missing checkers ({n})"
        _ = sys.stderr.write(f"lint-gate: WARNING: {msg}\n")
        if all_s:
            errs.append(f"=== skipped ===\n{msg}")
    return "Fix these errors:\n\n" + "\n\n".join(errs) if errs else None


def _on_signal(signum: int, _frame: object) -> None:
    for sig in _SIGS:
        _ = signal.signal(sig, signal.SIG_IGN)
    raise RuntimeError(f"Lint gate terminated by signal {signum}")


def main() -> None:
    on_main = threading.current_thread() is threading.main_thread()
    prev = [(s, signal.signal(s, _on_signal)) for s in _SIGS] if on_main else []
    reason: str | None = None
    try:
        reason = _run_gate(time.monotonic() + _parse_max_seconds())
    except Exception as exc:
        pfx = "" if isinstance(exc, RuntimeError) else "Lint gate internal error: "
        reason = f"{pfx}{exc}"
    finally:
        if reason is not None:
            json.dump({"decision": "block", "reason": reason}, sys.stdout)
            _ = sys.stdout.flush()
        for sig, h in prev:
            if signal.getsignal(sig) is not signal.SIG_IGN:
                _ = signal.signal(sig, h)


if __name__ == "__main__":
    main()
