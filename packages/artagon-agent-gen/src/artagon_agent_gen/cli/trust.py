"""Sole production minting site for capability-sealed operator trust.

Trust grants originate only from explicit operator CLI flags (or, in Wave 1,
user-scope allowlists/pins). ``tests/test_wave0_foundation.py`` asserts that no
other ``src`` module calls ``mint_operator_trust_context``.
"""

from __future__ import annotations

from artagon_agent_gen.domain.collections import PersistentMap
from artagon_agent_gen.domain.hooks.trust import OperatorTrustContext, mint_operator_trust_context
from artagon_agent_gen.domain.primitives import KebabSlug, Sha256Hex


def build_operator_trust(
    *,
    trust_bundled_hooks: bool = False,
    trust_project_stdio_mcp: bool = False,
    trust_dynamic_dsl: bool = False,
    hook_allowlist: PersistentMap[KebabSlug, Sha256Hex] | None = None,
) -> OperatorTrustContext:
    """Mint an OperatorTrustContext from operator-supplied CLI trust flags."""
    return mint_operator_trust_context(
        trust_bundled_hooks=trust_bundled_hooks,
        hook_allowlist=hook_allowlist,
        trust_project_stdio_mcp=trust_project_stdio_mcp,
        trust_dynamic_dsl=trust_dynamic_dsl,
    )


__all__ = ["build_operator_trust"]
