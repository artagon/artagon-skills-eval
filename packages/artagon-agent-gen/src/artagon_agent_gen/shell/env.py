"""Concrete OS environment and platform adapter implementing EnvPort."""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass
from pathlib import Path

from artagon_agent_gen.domain.errors import DomainError, ExitCode, ReasonCode
from artagon_agent_gen.domain.primitives import EnvVarName, OsPlatform


def detect_os_platform(sys_platform: str) -> OsPlatform:
    """Map sys.platform string to canonical OsPlatform literal."""
    if sys_platform.startswith("darwin"):
        return "darwin"
    if sys_platform.startswith("linux"):
        return "linux"
    if sys_platform.startswith(("win32", "cygwin", "msys")):
        return "windows"
    raise DomainError(
        "Unsupported OS platform",
        exit_code=ExitCode.IO_CONFIG,
        reason_code=ReasonCode.IO_CONFIG_ERROR,
    )


@dataclass(frozen=True, slots=True)
class OsEnvAdapter:
    """Read-only OS environment, home directory, and platform adapter."""

    def get(self, name: EnvVarName) -> str | None:
        """Return environment variable value or None if unset."""
        return os.environ.get(str(name))

    def home_dir(self) -> Path:
        """Return the current user's home directory."""
        return Path.home()

    def platform(self) -> OsPlatform:
        """Return the normalized host OS platform."""
        return detect_os_platform(sys.platform)


__all__ = [
    "OsEnvAdapter",
    "detect_os_platform",
]
