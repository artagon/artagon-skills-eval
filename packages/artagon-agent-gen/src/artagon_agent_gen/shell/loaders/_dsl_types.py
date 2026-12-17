"""Lightweight DSL domain vocabulary shared by the host loaders and the isolated worker.

Kept free of heavy imports so host modules never import ``dsl_worker`` (which runs as
``python -P -I -B -m artagon_agent_gen.shell.loaders.dsl_worker``) just for a type alias.
"""

from __future__ import annotations

from typing import Final, Literal

type DslDomain = Literal["agents", "mcp", "hooks", "skills", "plugins"]

DSL_DOMAINS: Final[tuple[DslDomain, ...]] = ("agents", "mcp", "hooks", "skills", "plugins")

__all__ = ["DSL_DOMAINS", "DslDomain"]
