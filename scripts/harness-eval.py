#!/usr/bin/env python3
"""Python 3.9-compatible bootstrap for the workspace harness CLI."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path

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


# Variables that let the working directory or the caller replace interpreter modules.
INTERPRETER_PATH_ENV_VARS = ("PYTHONPATH", "PYTHONHOME", "PYTHONSTARTUP")


def _child_env() -> dict[str, str]:
    """Forward the environment without the interpreter search-path overrides.

    Metered billing variables are forwarded on purpose. The CLI billing guard then refuses
    a subscription command with exit 4, exactly as the installed console script does.
    """
    env = {key: value for key, value in os.environ.items() if key not in INTERPRETER_PATH_ENV_VARS}
    metered = sorted(
        key
        for key, value in env.items()
        if value
        and (key in METERED_BILLING_ENV_VARS or key.startswith(METERED_BILLING_ENV_PREFIXES))
    )
    if metered:
        sys.stderr.write(
            "harness-eval: metered billing variables are set and forwarded; "
            "subscription-only commands refuse them: " + ", ".join(metered) + "\n"
        )
    return env


def _command(root: Path, code: str, args: list[str]) -> list[str]:
    """Build the target-interpreter argv; `-P` keeps the working directory off `sys.path`."""
    venv_python = root / ".venv" / "bin" / "python"
    uv = shutil.which("uv")
    if venv_python.is_file():
        return [str(venv_python), "-P", "-c", code, *args]
    if uv:
        return [
            uv,
            "--project",
            str(root),
            "run",
            "--frozen",
            "--offline",
            "python",
            "-P",
            "-c",
            code,
            *args,
        ]
    if sys.version_info >= (3, 12):  # noqa: UP036 - bootstrap supports Python 3.9
        return [sys.executable, "-P", "-c", code, *args]
    return []


def main(argv: Sequence[str] | None = None) -> int:
    """Run the installed CLI; the CLI itself enforces the subscription billing guard."""
    root = Path(__file__).resolve().parent.parent
    args = list(sys.argv[1:] if argv is None else argv)
    code = "import sys; sys.argv[0] = 'harness-eval'; from artagon_eval_core.cli.app import main; main()"
    command = _command(root, code, args)
    if not command:
        sys.stderr.write("harness-eval requires Python 3.12 or a workspace uv environment\n")
        return 2
    env = _child_env()
    try:
        result = subprocess.run(command, env=env, check=False)  # noqa: S603 - argv is intentional
    except OSError:
        sys.stderr.write("harness-eval could not start the Python runtime\n")
        return 2
    return result.returncode if result.returncode >= 0 else 128 - result.returncode


if __name__ == "__main__":
    raise SystemExit(main())
