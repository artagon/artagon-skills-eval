"""Delegation of ``agent-gen hooks {serve,dispatch,pin,verify,status}`` to the Rust binaries.

Resolution order: ``$AGENT_GEN_HOOKS_BIN`` / ``$AGENT_GEN_HOOK_DISPATCH_BIN`` (absolute),
then the verified monorepo dev build ``rust/agent-gen-hooks-rs/target/release/<name>``, then
``PATH``. Every candidate undergoes POSIX ``symlink(7)``-accurate trust validation, and
both ``os.execve`` and ``subprocess.run`` receive an allowlisted child environment.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from types import MappingProxyType
from typing import Final, Literal

from artagon_agent_gen.domain.errors import DomainError, ExitCode, ReasonCode
from artagon_agent_gen.shell.hooks._binary_trust import (
    build_delegate_env,
    validate_trusted_binary,
)

type HooksBinary = Literal["hooks", "dispatch"]

BINARY_NAMES: Final[Mapping[HooksBinary, str]] = MappingProxyType(
    {
        "hooks": "agent-gen-hooks",
        "dispatch": "agent-gen-hook-dispatch",
    }
)
BINARY_ENV: Final[Mapping[HooksBinary, str]] = MappingProxyType(
    {
        "hooks": "AGENT_GEN_HOOKS_BIN",
        "dispatch": "AGENT_GEN_HOOK_DISPATCH_BIN",
    }
)
NO_EXEC_ENV: Final = "AGENT_GEN_HOOKS_NO_EXEC"
_CLI_MAIN_MODULE: Final = "artagon_agent_gen.cli.__main__"


def default_dev_release_dir() -> Path | None:
    """Return ``rust/agent-gen-hooks-rs/target/release`` only inside a verified checkout."""
    parents = Path(__file__).resolve().parents
    if len(parents) < 7:
        return None
    repo_root = parents[6]
    has_markers = (
        (repo_root / "rust" / "agent-gen-hooks-rs" / "Cargo.toml").is_file()
        and (repo_root / "pyproject.toml").is_file()
        and (repo_root / "packages" / "artagon-agent-gen" / "pyproject.toml").is_file()
    )
    if not has_markers:
        return None
    return repo_root / "rust" / "agent-gen-hooks-rs" / "target" / "release"


def _io_error(message: str) -> DomainError:
    return DomainError(
        message, exit_code=ExitCode.IO_CONFIG, reason_code=ReasonCode.IO_CONFIG_ERROR
    )


def _from_env(kind: HooksBinary, env: Mapping[str, str]) -> Path | None:
    raw = env.get(BINARY_ENV[kind])
    if not raw:
        return None
    path = Path(raw)
    if not path.is_absolute():
        raise _io_error(f"{BINARY_ENV[kind]} must name an absolute executable file")
    return validate_trusted_binary(path)


def try_resolve_hooks_binary(
    kind: HooksBinary,
    *,
    env: Mapping[str, str],
    dev_release_dir: Path | None,
    which: Callable[[str], str | None] = shutil.which,
) -> Path | None:
    """Resolve and trust-validate ``kind``; return ``None`` ONLY when absent everywhere.

    Any present candidate (explicit env var, dev build, or ``PATH``) that fails trust
    validation ALWAYS raises ``DomainError`` and is never downgraded to ``None``.
    """
    explicit = _from_env(kind, env)
    if explicit is not None:
        return explicit
    name = BINARY_NAMES[kind]
    if dev_release_dir is not None:
        dev_candidate = dev_release_dir / name
        if dev_candidate.exists() or dev_candidate.is_symlink():
            return validate_trusted_binary(dev_candidate)
    found = which(name)
    if found is not None:
        return validate_trusted_binary(Path(found))
    return None


def resolve_hooks_binary(
    kind: HooksBinary,
    *,
    env: Mapping[str, str],
    dev_release_dir: Path | None,
    which: Callable[[str], str | None] = shutil.which,
) -> Path:
    """Resolve and trust-validate the Rust hooks binary for ``kind`` (fail closed)."""
    resolved = try_resolve_hooks_binary(kind, env=env, dev_release_dir=dev_release_dir, which=which)
    if resolved is not None:
        return resolved
    name = BINARY_NAMES[kind]
    raise _io_error(f"{name} binary not found (set {BINARY_ENV[kind]} or install agent-gen-hooks)")


def exec_allowed(*, env: Mapping[str, str], argv0: str, main_module: str | None) -> bool:
    """True only for the real POSIX console process (never under pytest or main(argv))."""
    if os.name != "posix" or env.get(NO_EXEC_ENV):
        return False
    return Path(argv0).name == "agent-gen" or main_module == _CLI_MAIN_MODULE


def current_process_exec_allowed() -> bool:
    """Evaluate :func:`exec_allowed` for the running interpreter."""
    main = sys.modules.get("__main__")
    spec = getattr(main, "__spec__", None)
    name = getattr(spec, "name", None)
    return exec_allowed(
        env=os.environ,
        argv0=sys.argv[0] if sys.argv else "",
        main_module=name if isinstance(name, str) else None,
    )


def run_delegate(
    binary: Path,
    args: Sequence[str],
    *,
    use_exec: bool,
    env: Mapping[str, str] | None = None,
) -> int:
    """Run the validated Rust binary with an allowlisted env; ``use_exec`` calls ``os.execve``."""
    trusted = validate_trusted_binary(binary)
    child_env = build_delegate_env(os.environ if env is None else env)
    argv = [str(trusted), *args]
    if use_exec:
        os.execve(argv[0], argv, child_env)
    completed = subprocess.run(argv, env=child_env, check=False)
    return completed.returncode


__all__ = [
    "BINARY_ENV",
    "BINARY_NAMES",
    "NO_EXEC_ENV",
    "HooksBinary",
    "build_delegate_env",
    "current_process_exec_allowed",
    "default_dev_release_dir",
    "exec_allowed",
    "resolve_hooks_binary",
    "run_delegate",
    "try_resolve_hooks_binary",
    "validate_trusted_binary",
]
