"""Capability-sealed operator trust: OperatorTrustContext, TrustGrant, and the mint gate.

Trust is never deserialized from untrusted specs. A context that grants anything
(and every ``TrustGrant`` proof token) can only be produced through
:func:`mint_operator_trust_context`, whose sole production call site is
``artagon_agent_gen.cli.trust`` (enforced by ``tests/test_wave0_foundation.py``).
The default ``OperatorTrustContext()`` stays freely constructible because it
grants nothing.
"""

from __future__ import annotations

import hmac
from dataclasses import dataclass, field
from typing import Final, Literal, final

from artagon_agent_gen.domain.collections import PersistentMap
from artagon_agent_gen.domain.primitives import KebabSlug, Sha256Hex

type TrustGrantKind = Literal["bundled_hooks", "project_stdio_mcp", "dynamic_dsl"]

_MINT_TOKEN: Final[object] = object()
_SEALED_MSG: Final = "Operator trust is capability-sealed; use mint_operator_trust_context()"


@final
class TrustGrant:
    """Unforgeable proof that the operator granted one trust capability for this run."""

    __slots__ = ("_kind",)
    _kind: TrustGrantKind

    def __init__(self, kind: TrustGrantKind, *, _token: object) -> None:
        if _token is not _MINT_TOKEN:
            raise TypeError(_SEALED_MSG)
        self._kind = kind

    @property
    def kind(self) -> TrustGrantKind:
        return self._kind

    def __eq__(self, other: object) -> bool:
        return isinstance(other, TrustGrant) and other.kind == self._kind

    def __hash__(self) -> int:
        return hash(("TrustGrant", self._kind))

    def __repr__(self) -> str:
        return f"TrustGrant({self._kind!r})"


@dataclass(frozen=True, slots=True, kw_only=True)
class HookTrustDecision:
    """Structured operator trust authorization verdict for hook projection."""

    authorized: bool
    source: Literal["cli_flag", "allowlist", "denied"]
    reason: str


@dataclass(frozen=True, slots=True, kw_only=True)
class OperatorTrustContext:
    """Operator-injected runtime trust context (never deserialized from untrusted specs)."""

    trust_bundled_hooks: bool = False
    hook_allowlist: PersistentMap[KebabSlug, Sha256Hex] | None = None
    trust_project_stdio_mcp: bool = False
    trust_dynamic_dsl: bool = False
    _mint: object = field(default=None, repr=False, compare=False)

    def __post_init__(self) -> None:
        if self.grants_anything and self._mint is not _MINT_TOKEN:
            raise TypeError(_SEALED_MSG)

    @property
    def grants_anything(self) -> bool:
        """True iff any trust capability or allowlist is present."""
        return (
            self.trust_bundled_hooks
            or self.trust_project_stdio_mcp
            or self.trust_dynamic_dsl
            or self.hook_allowlist is not None
        )

    def grant_for(self, kind: TrustGrantKind) -> TrustGrant | None:
        """Return a sealed TrustGrant proof token iff the operator granted ``kind``."""
        granted = {
            "bundled_hooks": self.trust_bundled_hooks,
            "project_stdio_mcp": self.trust_project_stdio_mcp,
            "dynamic_dsl": self.trust_dynamic_dsl,
        }[kind]
        return TrustGrant(kind, _token=_MINT_TOKEN) if granted else None

    def evaluate_hook_trust(
        self,
        *,
        bundle_name: KebabSlug | None = None,
        bundle_sha256: Sha256Hex | None = None,
    ) -> HookTrustDecision:
        """Evaluate whether hook emission is authorized by CLI flag or pinned allowlist."""
        if self.trust_bundled_hooks:
            return HookTrustDecision(
                authorized=True,
                source="cli_flag",
                reason="Authorized by operator --allow-bundled-hooks flag",
            )
        if (
            self.hook_allowlist is not None
            and bundle_name is not None
            and bundle_sha256 is not None
        ):
            pinned = self.hook_allowlist.get(bundle_name)
            if pinned is not None and hmac.compare_digest(str(pinned), str(bundle_sha256)):
                return HookTrustDecision(
                    authorized=True,
                    source="allowlist",
                    reason="Authorized by operator hook allowlist SHA-256 digest pin",
                )
            return HookTrustDecision(
                authorized=False,
                source="denied",
                reason="Hook bundle is absent from operator allowlist or digest mismatched",
            )
        return HookTrustDecision(
            authorized=False,
            source="denied",
            reason="Operator hook trust required (--allow-bundled-hooks or pinned allowlist)",
        )

    def is_hook_authorized(
        self,
        *,
        bundle_name: KebabSlug | None = None,
        bundle_sha256: Sha256Hex | None = None,
    ) -> bool:
        """Return True iff operator consent authorizes emitting hooks for this bundle."""
        return self.evaluate_hook_trust(
            bundle_name=bundle_name,
            bundle_sha256=bundle_sha256,
        ).authorized

    def is_project_stdio_mcp_authorized(self) -> bool:
        """Return True iff operator consent authorizes project-scope stdio MCP execution."""
        return self.trust_project_stdio_mcp


def mint_operator_trust_context(
    *,
    trust_bundled_hooks: bool = False,
    hook_allowlist: PersistentMap[KebabSlug, Sha256Hex] | None = None,
    trust_project_stdio_mcp: bool = False,
    trust_dynamic_dsl: bool = False,
) -> OperatorTrustContext:
    """Mint an operator trust context (production call site: ``cli.trust`` only)."""
    return OperatorTrustContext(
        trust_bundled_hooks=trust_bundled_hooks,
        hook_allowlist=hook_allowlist,
        trust_project_stdio_mcp=trust_project_stdio_mcp,
        trust_dynamic_dsl=trust_dynamic_dsl,
        _mint=_MINT_TOKEN,
    )


__all__ = [
    "HookTrustDecision",
    "OperatorTrustContext",
    "TrustGrant",
    "TrustGrantKind",
    "mint_operator_trust_context",
]
