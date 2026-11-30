"""Canonical FCIS core, PEP 695 Effect Protocols, AppContext, and structural fakes."""

from __future__ import annotations

from collections.abc import Callable, Generator, Mapping, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import UTC, datetime
from types import MappingProxyType
from typing import Final, Protocol

_CORRELATION_ID: Final[ContextVar[str]] = ContextVar("correlation_id", default="")


# --- domain/ layer (pure total functions, zero I/O or framework imports) ---


@dataclass(frozen=True, slots=True, kw_only=True)
class Invoice:
    invoice_id: str
    subtotal_cents: int
    total_cents: int
    issued_at: datetime


@dataclass(frozen=True, slots=True, kw_only=True)
class AlertMessage:
    recipient: str
    subject: str
    body: str


def issue_invoice(
    invoice_id: str,
    subtotal_cents: int,
    tax_bps: int,
    now: datetime,
) -> Invoice:
    """Pure Functional Core rule: deterministic, lock-free, zero side effects."""
    if subtotal_cents < 0 or tax_bps < 0:
        raise ValueError("negative_amount_or_tax")
    total = subtotal_cents + (subtotal_cents * tax_bps) // 10_000
    return Invoice(
        invoice_id=invoice_id,
        subtotal_cents=subtotal_cents,
        total_cents=total,
        issued_at=now,
    )


type FormatterFn = Callable[[AlertMessage], str]

ALERT_FORMATTERS: Final[Mapping[str, FormatterFn]] = MappingProxyType(
    {
        "plain": lambda msg: f"{msg.subject}: {msg.body}",
        "markdown": lambda msg: f"**{msg.subject}**\n\n{msg.body}",
    }
)


def render_alerts(messages: Sequence[AlertMessage], fmt: str) -> tuple[str, ...]:
    """KISS MappingProxyType dispatch table instead of OOP factory hierarchies."""
    formatter = ALERT_FORMATTERS.get(fmt)
    if formatter is None:
        raise ValueError("unsupported_alert_format")
    return tuple(formatter(m) for m in messages)


# --- ports/ layer (PEP 695 structural Protocols, zero concrete I/O imports) ---


class ClockPort(Protocol):
    def now_utc(self) -> datetime: ...


class InvoiceRepoPort[EntityT, KeyT](Protocol):
    async def get(self, key: KeyT) -> EntityT | None: ...
    async def save(self, entity: EntityT) -> None: ...


class AlertSinkPort(Protocol):
    async def send(self, alert: AlertMessage) -> None: ...


class AuditLogPort(Protocol):
    def record(self, event: str, *, recipient: str) -> None: ...


@dataclass(frozen=True, slots=True, kw_only=True)
class AppContext:
    """Explicit DI port container constructed in shell/bootstrap (never ContextVar)."""

    clock: ClockPort
    invoices: InvoiceRepoPort[Invoice, str]
    alerts: AlertSinkPort


# --- shell/ orchestration & composition ---


@dataclass(frozen=True, slots=True, kw_only=True)
class AuditedAlertSink:
    """Structural decorator composing audit around any AlertSinkPort."""

    inner: AlertSinkPort
    audit: AuditLogPort

    async def send(self, alert: AlertMessage) -> None:
        await self.inner.send(alert)
        self.audit.record("alert_dispatched", recipient=alert.recipient)


async def create_invoice_command(
    ctx: AppContext,
    invoice_id: str,
    subtotal_cents: int,
    *,
    recipient: str,
) -> Invoice:
    """Thin Imperative Shell coordinating ports around pure domain logic."""
    invoice = issue_invoice(
        invoice_id=invoice_id,
        subtotal_cents=subtotal_cents,
        tax_bps=825,
        now=ctx.clock.now_utc(),
    )
    await ctx.invoices.save(invoice)
    await ctx.alerts.send(
        AlertMessage(
            recipient=recipient,
            subject=f"Invoice {invoice.invoice_id}",
            body=f"Total cents: {invoice.total_cents}",
        )
    )
    return invoice


# --- ContextVar ambient telemetry (strictly correlation only, never DI) ---


def current_correlation_id() -> str:
    return _CORRELATION_ID.get()


@contextmanager
def bind_correlation_id(cid: str) -> Generator[str, None, None]:
    """Always pair ContextVar.set() with try/finally reset(token)."""
    token = _CORRELATION_ID.set(cid)
    try:
        yield cid
    finally:
        _CORRELATION_ID.reset(token)


# --- Structural (non-inheriting) deterministic fakes ---


@dataclass(slots=True)
class FakeClock:
    fixed: datetime = datetime(2026, 1, 1, tzinfo=UTC)

    def now_utc(self) -> datetime:
        return self.fixed


@dataclass(slots=True)
class InMemoryInvoiceRepo:
    _rows: dict[str, Invoice] = field(default_factory=dict)

    async def get(self, key: str) -> Invoice | None:
        return self._rows.get(key)

    async def save(self, entity: Invoice) -> None:
        self._rows[entity.invoice_id] = entity

    def snapshot(self) -> Mapping[str, Invoice]:
        return MappingProxyType(dict(self._rows))


@dataclass(slots=True)
class FakeAlertSink:
    _sent: list[AlertMessage] = field(default_factory=list)

    async def send(self, alert: AlertMessage) -> None:
        self._sent.append(alert)

    def snapshot(self) -> tuple[AlertMessage, ...]:
        return tuple(self._sent)


@dataclass(slots=True)
class FakeAuditLog:
    _events: list[tuple[str, str]] = field(default_factory=list)

    def record(self, event: str, *, recipient: str) -> None:
        self._events.append((event, recipient))

    def snapshot(self) -> tuple[tuple[str, str], ...]:
        return tuple(self._events)


def build_test_context() -> AppContext:
    """Static Protocol conformance check without inheriting from Protocols."""
    clock: ClockPort = FakeClock()
    repo: InvoiceRepoPort[Invoice, str] = InMemoryInvoiceRepo()
    sink: AlertSinkPort = AuditedAlertSink(
        inner=FakeAlertSink(),
        audit=FakeAuditLog(),
    )
    return AppContext(clock=clock, invoices=repo, alerts=sink)
