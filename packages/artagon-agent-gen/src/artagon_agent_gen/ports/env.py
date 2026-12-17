"""Pure environment and platform Protocol port."""

from __future__ import annotations

from pathlib import Path
from typing import Protocol

from artagon_agent_gen.domain.primitives import EnvVarName, OsPlatform


class EnvPort(Protocol):
    """Read-only environment variable, home directory, and platform inspection port."""

    def get(self, name: EnvVarName) -> str | None: ...

    def home_dir(self) -> Path: ...

    def platform(self) -> OsPlatform: ...


__all__ = [
    "EnvPort",
    "OsPlatform",
]
