#!/usr/bin/env python3
"""Python-3.9-parseable stdlib bootstrap launcher for `tools/agent-gen` (`artagon-agent-gen`)."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

EXIT_OK = 0
EXIT_SCHEMA = 2


def _package_root() -> Path:
    return Path(__file__).resolve().parents[1]


def _infer_format(raw_argv: Sequence[str]) -> str:
    fmt = "text"
    idx = 0
    while idx < len(raw_argv):
        tok = raw_argv[idx]
        if tok in ("--format", "-f") and idx + 1 < len(raw_argv):
            fmt = raw_argv[idx + 1]
            idx += 2
        elif tok.startswith("--format="):
            fmt = tok.split("=", 1)[1]
            idx += 1
        else:
            idx += 1
    return fmt


def _emit_error(fmt: str, reason_code: str, message: str) -> int:
    if fmt == "json":
        payload: Dict[str, Any] = {
            "ok": False,
            "command": "launcher",
            "exit_code": EXIT_SCHEMA,
            "reason_code": reason_code,
            "error": message,
        }
        sys.stdout.write(json.dumps(payload, indent=2, sort_keys=True) + "\n")
        sys.stdout.flush()
    else:
        sys.stderr.write(
            "[FAILED (exit %d)] command=launcher reason=%s\n" % (EXIT_SCHEMA, reason_code)
        )
        sys.stderr.write("%s\n" % message)
        sys.stderr.flush()
    return EXIT_SCHEMA


def _interpreter_is_312_plus(py_bin: Path) -> bool:
    try:
        res = subprocess.run(
            [
                str(py_bin),
                "-c",
                "import sys; raise SystemExit(0 if sys.version_info >= (3, 12) else 1)",
            ],
            capture_output=True,
            timeout=5.0,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    else:
        return res.returncode == 0


def _try_reexec(pkg_root: Path, argv: Sequence[str]) -> Tuple[Optional[int], str]:
    if os.environ.get("_AGENT_GEN_BOOTSTRAPPED") == "1":
        return None, ""
    env: Dict[str, str] = dict(os.environ)
    env["_AGENT_GEN_BOOTSTRAPPED"] = "1"
    script_path = str(Path(__file__).resolve())
    notes: List[str] = []

    venv_py = pkg_root / ".venv" / "bin" / "python"
    if (
        venv_py.is_file()
        and venv_py.resolve() != Path(sys.executable).resolve()
        and _interpreter_is_312_plus(venv_py)
    ):
        try:
            proc = subprocess.run([str(venv_py), script_path, *argv], env=env, check=False)
            return int(proc.returncode), ""
        except OSError as exc:
            notes.append("venv re-exec failed: %s" % exc)

    uv_bin = shutil.which("uv")
    if uv_bin and (pkg_root / "uv.lock").is_file():
        try:
            proc = subprocess.run(
                [
                    uv_bin,
                    "--project",
                    str(pkg_root),
                    "run",
                    "--frozen",
                    "--offline",
                    "python",
                    script_path,
                    *argv,
                ],
                env=env,
                check=False,
            )
            return int(proc.returncode), ""
        except OSError as exc:
            notes.append("uv re-exec failed: %s" % exc)

    return None, "; ".join(notes)


def main(argv: Optional[Sequence[str]] = None) -> int:
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    fmt = _infer_format(raw_argv)
    pkg_root = _package_root()

    if sys.version_info < (3, 12):
        rc, note = _try_reexec(pkg_root, raw_argv)
        if rc is not None:
            return rc
        msg = "artagon-agent-gen requires Python >= 3.12 (running %s)" % sys.version.split()[0]
        if note:
            msg = "%s (%s)" % (msg, note)
        return _emit_error(fmt, "unsupported_python_version", msg)

    src_dir = pkg_root / "src"
    if src_dir.is_dir() and str(src_dir) not in sys.path:
        sys.path.insert(0, str(src_dir))

    try:
        from artagon_agent_gen.cli import main as cli_main
    except ImportError as exc:
        rc, note = _try_reexec(pkg_root, raw_argv)
        if rc is not None:
            return rc
        msg = (
            "artagon-agent-gen runtime dependencies are missing (%s); run `uv sync --project tools/agent-gen`."
            % exc
        )
        if note:
            msg = "%s (%s)" % (msg, note)
        return _emit_error(fmt, "runtime_dependencies_missing", msg)

    return int(cli_main(raw_argv))


if __name__ == "__main__":
    raise SystemExit(main())
