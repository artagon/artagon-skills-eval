"""Lazy CLI package facade delegating directly to hardened v2 `cli.app:main`."""

from __future__ import annotations

import importlib
import importlib.util
from collections.abc import Sequence
from typing import Final, cast

_REQUIRED_RUNTIME_MODULES: Final[tuple[str, ...]] = (
    "typer",
    "pydantic",
    "yaml",
    "tomlkit",
    "jinja2",
    "rich",
    "rpds",
    "structlog",
)

for _runtime_mod in _REQUIRED_RUNTIME_MODULES:
    if importlib.util.find_spec(_runtime_mod) is None:
        raise ModuleNotFoundError(f"No module named {_runtime_mod!r}", name=_runtime_mod)

_LAZY_EXPORTS: Final[frozenset[str]] = frozenset(
    {
        "CLI_VERSION",
        "LazySubcommandSpec",
        "LazyTyperGroup",
        "RootLazyGroup",
        "RootTrustFlags",
        "app",
        "extract_root_trust_flags",
        "make_hardened_typer",
        "v2_main",
    }
)

__all__ = [
    "main",
]


def main(argv: Sequence[str] | None = None) -> int:
    """Delegate console-script entrypoint lazily to the v2 hardened Typer CLI."""
    from artagon_agent_gen.cli.app import main as app_main

    return app_main(argv)


def __getattr__(name: str) -> object:
    """Resolve v2 CLI root attributes lazily without importing heavy modules at package load."""
    if name in _LAZY_EXPORTS:
        v2_app = importlib.import_module("artagon_agent_gen.cli.app")
        return cast("object", getattr(v2_app, name))
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
