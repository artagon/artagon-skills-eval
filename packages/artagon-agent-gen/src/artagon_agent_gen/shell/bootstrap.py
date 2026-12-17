"""Composition root owning AppContext, trust flags, root-opener, and unseal capability minting."""

from __future__ import annotations

import contextlib
from collections.abc import Generator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Final, final

from artagon_agent_gen.ports.env import EnvPort
from artagon_agent_gen.ports.filesystem import ConfinedRoot, FilesystemPort
from artagon_agent_gen.ports.git import GitPort
from artagon_agent_gen.ports.templates import TemplatePort
from artagon_agent_gen.shell.env import OsEnvAdapter
from artagon_agent_gen.shell.fs import DirFdFilesystemAdapter
from artagon_agent_gen.shell.git import SubprocessGitAdapter

_UNSEAL_CAPABILITY_GUARD: Final[object] = object()


@final
@dataclass(frozen=True, slots=True)
class SecretUnsealCapability:
    """In-process capability token minted exclusively inside shell.bootstrap."""

    _guard: object

    def __post_init__(self) -> None:
        if self._guard is not _UNSEAL_CAPABILITY_GUARD:
            raise PermissionError("SecretUnsealCapability may only be minted in shell.bootstrap")

    def verify(self) -> None:
        """Verify this capability token was minted by shell.bootstrap."""
        if self._guard is not _UNSEAL_CAPABILITY_GUARD:
            raise PermissionError("Invalid SecretUnsealCapability token")


def _mint_unseal_capability() -> SecretUnsealCapability:
    """Mint a SecretUnsealCapability; direct imports outside bootstrap are forbidden by AST gate."""
    return SecretUnsealCapability(_guard=_UNSEAL_CAPABILITY_GUARD)


@dataclass(frozen=True, slots=True, kw_only=True)
class AppContext:
    """Immutable operator-wired composition root carrying adapters and fail-closed trust flags."""

    fs: FilesystemPort
    env: EnvPort
    git: GitPort
    templates: TemplatePort | None = None
    trust_python_dsl: bool = False
    trust_bundled_hooks: bool = False
    trust_project_stdio_mcp: bool = False
    unseal_capability: SecretUnsealCapability = field(
        default_factory=_mint_unseal_capability,
        repr=False,
    )


def build_app_context(
    *,
    fs: FilesystemPort | None = None,
    env: EnvPort | None = None,
    git: GitPort | None = None,
    templates: TemplatePort | None = None,
    trust_python_dsl: bool = False,
    trust_bundled_hooks: bool = False,
    trust_project_stdio_mcp: bool = False,
) -> AppContext:
    """Construct an AppContext with default concrete adapters and fail-closed trust defaults."""
    return AppContext(
        fs=DirFdFilesystemAdapter() if fs is None else fs,
        env=OsEnvAdapter() if env is None else env,
        git=SubprocessGitAdapter() if git is None else git,
        templates=templates,
        trust_python_dsl=trust_python_dsl,
        trust_bundled_hooks=trust_bundled_hooks,
        trust_project_stdio_mcp=trust_project_stdio_mcp,
        unseal_capability=_mint_unseal_capability(),
    )


@contextlib.contextmanager
def open_confined_root(
    ctx: AppContext,
    path: Path,
    *,
    writable: bool = False,
) -> Generator[ConfinedRoot]:
    """Open and deterministically close a single pinned ConfinedRoot via AppContext.fs."""
    root = ctx.fs.open_root(path, writable=writable)
    try:
        yield root
    finally:
        ctx.fs.close_root(root)


__all__ = [
    "AppContext",
    "SecretUnsealCapability",
    "build_app_context",
    "open_confined_root",
]
