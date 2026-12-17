"""Imperative shell adapters and composition root for artagon-agent-gen."""

from __future__ import annotations

from artagon_agent_gen.shell.bootstrap import (
    AppContext,
    SecretUnsealCapability,
    build_app_context,
    open_confined_root,
)
from artagon_agent_gen.shell.env import OsEnvAdapter, detect_os_platform
from artagon_agent_gen.shell.fs import (
    DirFdConfinedRoot,
    DirFdFilesystemAdapter,
    assert_no_path_collisions,
)
from artagon_agent_gen.shell.git import SubprocessGitAdapter, build_sanitized_git_env

__all__ = [
    "AppContext",
    "DirFdConfinedRoot",
    "DirFdFilesystemAdapter",
    "OsEnvAdapter",
    "SecretUnsealCapability",
    "SubprocessGitAdapter",
    "assert_no_path_collisions",
    "build_app_context",
    "build_sanitized_git_env",
    "detect_os_platform",
    "open_confined_root",
]
