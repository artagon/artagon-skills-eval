#!/usr/bin/env python3
"""Python 3.9-compatible isolated bootstrap for the workspace `agent-gen` CLI."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path

EXIT_SCHEMA = 2

METERED_BILLING_ENV_VARS = (
    "ANTHROPIC_API_KEY",
    "ANTHROPIC_AUTH_TOKEN",
    "ANTHROPIC_BASE_URL",
    "CLAUDE_CODE_USE_BEDROCK",
    "CLAUDE_CODE_USE_VERTEX",
    "CLAUDE_CODE_USE_FOUNDRY",
    "OPENAI_API_KEY",
    "OPENAI_BASE_URL",
    "OPENAI_ORG_ID",
    "CODEX_API_KEY",
    "AZURE_OPENAI_API_KEY",
    "GEMINI_API_KEY",
    "GOOGLE_API_KEY",
    "GOOGLE_GENAI_USE_VERTEXAI",
    "COPILOT_BASE_URL",
    "COPILOT_PROVIDER",
    "COPILOT_WIRE_API",
    "COPILOT_API_KEY",
    "COPILOT_TOKEN",
    "COPILOT_BEARER_TOKEN",
    "COPILOT_PROVIDER_API_KEY",
    "COPILOT_PROVIDER_BASE_URL",
    "COPILOT_PROVIDER_TYPE",
    "COPILOT_PROVIDER_WIRE_API",
    "GITHUB_COPILOT_API_TOKEN",
    "KIMI_API_KEY",
    "MOONSHOT_API_KEY",
    "MOONSHOT_BASE_URL",
    "DAYTONA_API_KEY",
    "OPENROUTER_API_KEY",
    "EVOSKILL_CC_TOKEN_FILE",
)
METERED_BILLING_ENV_PREFIXES = (
    "ANTHROPIC_BEDROCK_",
    "ANTHROPIC_VERTEX_",
    "COPILOT_PROVIDER_",
)
INTERPRETER_PATH_ENV_VARS = ("PYTHONPATH", "PYTHONHOME", "PYTHONSTARTUP", "UV_ENV_FILE")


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
        payload = {
            "ok": False,
            "command": "launcher",
            "exit_code": EXIT_SCHEMA,
            "reason_code": reason_code,
            "error": message,
        }
        _ = sys.stdout.write(json.dumps(payload, indent=2, sort_keys=True) + "\n")
        sys.stdout.flush()
    else:
        _ = sys.stderr.write(
            f"[FAILED (exit {EXIT_SCHEMA})] command=launcher reason={reason_code}\n{message}\n"
        )
        sys.stderr.flush()
    return EXIT_SCHEMA


def _child_env() -> dict[str, str]:
    """Drop metered billing variables and interpreter search-path overrides."""
    return {
        key: value
        for key, value in os.environ.items()
        if key not in METERED_BILLING_ENV_VARS
        and key not in INTERPRETER_PATH_ENV_VARS
        and not key.startswith(METERED_BILLING_ENV_PREFIXES)
    }


def _interpreter_is_312_plus(py_bin: Path, env: dict[str, str]) -> bool:
    try:
        res = subprocess.run(  # noqa: S603 - isolated interpreter version probe
            [
                str(py_bin),
                "-I",
                "-P",
                "-c",
                "import sys; raise SystemExit(0 if sys.version_info >= (3, 12) else 1)",
            ],
            env=env,
            capture_output=True,
            timeout=5.0,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return res.returncode == 0


def _command(root: Path, code: str, args: list[str], env: dict[str, str]) -> list[str]:
    """Build the isolated target-interpreter argv (`-I -P` keeps cwd and PYTHON* off `sys.path`)."""
    venv_python = root / ".venv" / "bin" / "python"
    uv = shutil.which("uv")
    if venv_python.is_file() and _interpreter_is_312_plus(venv_python, env):
        return [str(venv_python), "-I", "-P", "-c", code, *args]
    if uv and (root / "uv.lock").is_file():
        return [
            uv,
            "--project",
            str(root),
            "run",
            "--frozen",
            "--offline",
            "--no-dev",
            "--package",
            "artagon-agent-gen",
            "python",
            "-I",
            "-P",
            "-c",
            code,
            *args,
        ]
    if sys.version_info >= (3, 12):  # noqa: UP036 - bootstrap supports Python 3.9
        return [sys.executable, "-I", "-P", "-c", code, *args]
    return []


def main(argv: Sequence[str] | None = None) -> int:
    """Run the workspace `agent-gen` CLI in an isolated Python 3.12+ child."""
    root = Path(__file__).resolve().parent.parent
    args = list(sys.argv[1:] if argv is None else argv)
    fmt = _infer_format(args)
    env = _child_env()
    code = (
        "import sys; sys.argv[0] = 'agent-gen'; "
        "from artagon_agent_gen.cli import main; raise SystemExit(main(sys.argv[1:]))"
    )
    command = _command(root, code, args, env)
    if not command:
        return _emit_error(
            fmt,
            "unsupported_python_version",
            f"agent-gen requires Python >= 3.12 or a workspace uv environment (running {sys.version.split()[0]})",
        )
    try:
        result = subprocess.run(command, env=env, check=False)  # noqa: S603 - argv is intentional
    except OSError:
        return _emit_error(
            fmt, "runtime_startup_failed", "agent-gen could not start the Python runtime"
        )
    return result.returncode if result.returncode >= 0 else 128 - result.returncode


if __name__ == "__main__":
    raise SystemExit(main())
