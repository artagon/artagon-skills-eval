"""Canonical Tier-1/2 functional craftsmanship patterns (Python 3.12+, zero Any)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from enum import StrEnum
from itertools import pairwise
from types import MappingProxyType
from typing import Final, Literal, assert_never


class TierBand(StrEnum):
    FREE = "free"
    STARTER = "starter"
    GROWTH = "growth"
    SCALE = "scale"
    ENTERPRISE = "enterprise"
    PARTNER = "partner"


type _SelfServeBand = Literal[TierBand.FREE, TierBand.STARTER, TierBand.GROWTH]
type _ContractBand = Literal[TierBand.SCALE, TierBand.ENTERPRISE, TierBand.PARTNER]


@dataclass(frozen=True, slots=True, kw_only=True)
class PendingPayment:
    payment_id: str
    amount_cents: int


@dataclass(frozen=True, slots=True, kw_only=True)
class SettledPayment:
    payment_id: str
    amount_cents: int
    ledger_ref: str


@dataclass(frozen=True, slots=True, kw_only=True)
class RefundedPayment:
    payment_id: str
    amount_cents: int
    ledger_ref: str
    refund_ref: str


type PaymentState = PendingPayment | SettledPayment | RefundedPayment

RATE_LIMITS: Final[Mapping[TierBand, int]] = MappingProxyType(
    {
        TierBand.FREE: 60,
        TierBand.STARTER: 300,
        TierBand.GROWTH: 1_200,
        TierBand.SCALE: 5_000,
        TierBand.ENTERPRISE: 20_000,
        TierBand.PARTNER: 50_000,
    }
)


def pair_metrics(
    keys: Sequence[str],
    values: Sequence[int],
) -> Mapping[str, int]:
    """Build an immutable mapping with strict equal-length pairing."""
    return MappingProxyType(dict(zip(keys, values, strict=True)))


def consecutive_deltas(samples: Sequence[int]) -> tuple[int, ...]:
    """Compute adjacent sample deltas without index arithmetic."""
    return tuple(curr - prev for prev, curr in pairwise(samples))


def settle_payment(payment: PendingPayment, ledger_ref: str) -> SettledPayment:
    """Pure algebraic state transition eliminating optional-field None checks."""
    return SettledPayment(
        payment_id=payment.payment_id,
        amount_cents=payment.amount_cents,
        ledger_ref=ledger_ref,
    )


def summarize_payment(state: PaymentState) -> str:
    """Destructure closed payment states exhaustively without catch-all branches."""
    match state:
        case PendingPayment(payment_id=pid, amount_cents=cents):
            return f"pending:{pid}:{cents}"
        case SettledPayment(payment_id=pid, ledger_ref=ref):
            return f"settled:{pid}:{ref}"
        case RefundedPayment(payment_id=pid, refund_ref=ref):
            return f"refunded:{pid}:{ref}"
    assert_never(state)


def _describe_self_serve(band: _SelfServeBand) -> str:
    match band:
        case TierBand.FREE:
            return "self-serve-free"
        case TierBand.STARTER:
            return "self-serve-starter"
        case TierBand.GROWTH:
            return "self-serve-growth"
    assert_never(band)


def _describe_contract(band: _ContractBand) -> str:
    match band:
        case TierBand.SCALE:
            return "contract-scale"
        case TierBand.ENTERPRISE:
            return "contract-enterprise"
        case TierBand.PARTNER:
            return "contract-partner"
    assert_never(band)


def describe_band(band: TierBand) -> str:
    """Split large StrEnum dispatch into Literal subsets to keep McCabe CC <= 8."""
    match band:
        case TierBand.FREE | TierBand.STARTER | TierBand.GROWTH:
            return _describe_self_serve(band)
        case TierBand.SCALE | TierBand.ENTERPRISE | TierBand.PARTNER:
            return _describe_contract(band)
    assert_never(band)


def reprice_pending(payment: PendingPayment, amount_cents: int) -> PendingPayment:
    """Evolve a frozen slotted dataclass without setattr()."""
    return replace(payment, amount_cents=amount_cents)
