"""Canonical dual-checker ports, mappers, and lock helpers for py-persistence."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from types import TracebackType
from typing import Annotated, ClassVar, Protocol, Self, final
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt


class OrderStatus(StrEnum):
    PENDING = "pending"
    CAPTURED = "captured"
    VOIDED = "voided"


class _PersistenceFrozenRecord(BaseModel):
    """Strict immutable domain and JSONB boundary model."""

    model_config: ClassVar[ConfigDict] = ConfigDict(
        frozen=True,
        extra="forbid",
        strict=True,
        validate_default=True,
        revalidate_instances="always",
        arbitrary_types_allowed=False,
    )


class JsonbTenantMetadata(_PersistenceFrozenRecord):
    """Pydantic v2 JSONB payload contract replacing unsafe assert checks."""

    tier: Annotated[
        str,
        Field(min_length=1, max_length=32, pattern=r"^[a-z][a-z0-9_-]*$"),
    ]
    seat_limit: Annotated[StrictInt, Field(ge=1, le=100_000)]
    hipaa_enabled: StrictBool = False
    tags: tuple[str, ...] = ()


@final
@dataclass(frozen=True, slots=True)
class OrderLine:
    sku: str
    quantity: int
    unit_price: Decimal


@final
@dataclass(frozen=True, slots=True)
class OrderAggregate:
    order_id: UUID
    tenant_id: UUID
    status: OrderStatus
    total_amount: Decimal
    created_at: datetime
    metadata: JsonbTenantMetadata
    lines: tuple[OrderLine, ...]


class PersistenceLineRowView(Protocol):
    """Structural read view satisfied by SQLAlchemy 2.0 Mapped child rows."""

    @property
    def sku(self) -> str: ...

    @property
    def quantity(self) -> int: ...

    @property
    def unit_price(self) -> Decimal: ...


class PersistenceOrderRowView(Protocol):
    """Structural read view satisfied by SQLAlchemy 2.0 Mapped parent rows."""

    @property
    def id(self) -> UUID: ...

    @property
    def tenant_id(self) -> UUID: ...

    @property
    def status(self) -> OrderStatus: ...

    @property
    def total_amount(self) -> Decimal: ...

    @property
    def created_at(self) -> datetime: ...

    @property
    def metadata_json(self) -> dict[str, object]: ...

    @property
    def lines(self) -> Sequence[PersistenceLineRowView]: ...


class AdapterOrderReadDTO(BaseModel):
    """Repository-seam DTO using from_attributes=True with strict=False."""

    model_config: ClassVar[ConfigDict] = ConfigDict(
        frozen=True,
        extra="forbid",
        from_attributes=True,
        strict=False,
    )

    id: UUID
    tenant_id: UUID
    status: OrderStatus
    total_amount: Decimal
    created_at: datetime


def map_order_row_to_domain(row: PersistenceOrderRowView) -> OrderAggregate:
    """Total pure ORM-row-to-domain mapper inside shell/persistence/."""
    validated_meta = JsonbTenantMetadata.model_validate(
        row.metadata_json,
        strict=False,
    )
    domain_lines = tuple(
        OrderLine(
            sku=line.sku,
            quantity=line.quantity,
            unit_price=line.unit_price,
        )
        for line in row.lines
    )
    return OrderAggregate(
        order_id=row.id,
        tenant_id=row.tenant_id,
        status=row.status,
        total_amount=row.total_amount,
        created_at=row.created_at,
        metadata=validated_meta,
        lines=domain_lines,
    )


def sorted_lock_ids(account_ids: Sequence[UUID]) -> tuple[UUID, ...]:
    """Canonical ascending lock order preventing SELECT ... FOR UPDATE deadlocks."""
    unique_ids = sorted(set(account_ids))
    if len(unique_ids) < 2:
        raise ValueError("Transfer requires at least two distinct account IDs")
    return tuple(unique_ids)


class OrderRepoPort(Protocol):
    """Pure domain-facing repository port with zero SQLAlchemy types."""

    async def get(self, order_id: UUID) -> OrderAggregate | None: ...

    async def save(self, order: OrderAggregate) -> None: ...


class AsyncUnitOfWorkPort(Protocol):
    """Explicit transaction boundary committing once across repositories."""

    @property
    def orders(self) -> OrderRepoPort: ...

    async def __aenter__(self) -> Self: ...

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None: ...

    async def commit(self) -> None: ...

    async def rollback(self) -> None: ...


@final
class InMemoryOrderRepo:
    """Structural fake paired with shared Port Contract Suites."""

    __slots__ = ("_staged",)

    def __init__(self, staged: dict[UUID, OrderAggregate]) -> None:
        self._staged = staged

    async def get(self, order_id: UUID) -> OrderAggregate | None:
        return self._staged.get(order_id)

    async def save(self, order: OrderAggregate) -> None:
        self._staged[order.order_id] = order


@final
class InMemoryUnitOfWork:
    """Transactional in-memory Unit of Work rolling back staged writes on error."""

    __slots__ = ("_committed", "_orders", "_working")

    def __init__(self) -> None:
        self._committed: dict[UUID, OrderAggregate] = {}
        self._working: dict[UUID, OrderAggregate] = {}
        self._orders = InMemoryOrderRepo(self._working)

    @property
    def orders(self) -> OrderRepoPort:
        return self._orders

    async def __aenter__(self) -> Self:
        self._working = dict(self._committed)
        self._orders = InMemoryOrderRepo(self._working)
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None:
        if exc_type is not None:
            await self.rollback()

    async def commit(self) -> None:
        self._committed = dict(self._working)

    async def rollback(self) -> None:
        self._working = dict(self._committed)
        self._orders = InMemoryOrderRepo(self._working)


def verify_structural_ports() -> AsyncUnitOfWorkPort:
    """Static conformance witness without nominal Protocol inheritance."""
    uow: AsyncUnitOfWorkPort = InMemoryUnitOfWork()
    return uow
