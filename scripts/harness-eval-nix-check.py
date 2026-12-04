#!/usr/bin/env python3
"""Python 3.9-compatible bootstrap for the workspace Nix check CLI."""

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


def main(argv: Sequence[str] | None = None) -> int:
    """Run the installed CLI with a subscription-safe environment."""
    root = Path(__file__).resolve().parent.parent
    args = list(sys.argv[1:] if argv is None else argv)
    env = {
        key: value
        for key, value in os.environ.items()
        if key not in METERED_BILLING_ENV_VARS and not key.startswith(METERED_BILLING_ENV_PREFIXES)
    }
    code = "import sys; sys.argv[0] = 'harness-eval-nix-check'; from artagon_eval_core.packaging.nix_check import main; main()"
    venv_python = root / ".venv" / "bin" / "python"
    uv = shutil.which("uv")
    if venv_python.is_file():
        command = [str(venv_python), "-c", code, *args]
    elif uv:
        command = [
            uv,
            "--project",
            str(root),
            "run",
            "--frozen",
            "--offline",
            "python",
            "-c",
            code,
            *args,
        ]
    elif sys.version_info >= (3, 12):  # noqa: UP036 - bootstrap supports Python 3.9
        command = [sys.executable, "-c", code, *args]
    else:
        sys.stderr.write(
            "harness-eval-nix-check requires Python 3.12 or a workspace uv environment\n"
        )
        return 2
    try:
        result = subprocess.run(command, env=env, check=False)  # noqa: S603 - argv is intentional
    except OSError:
        sys.stderr.write("harness-eval-nix-check could not start the Python runtime\n")
        return 2
    return result.returncode if result.returncode >= 0 else 128 - result.returncode


if __name__ == "__main__":
    raise SystemExit(main())
