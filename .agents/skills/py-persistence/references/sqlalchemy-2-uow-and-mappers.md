# SQLAlchemy 2.0 ORM, Async Unit of Work, Pure Mappers, and Primary Keys

## Contents

- [1. DeclarativeBase, type_annotation_map, and N+1 Prevention](#1-declarativebase-type_annotation_map-and-n1-prevention)
- [2. AsyncUnitOfWorkPort, Repository Seams, and Bulk Upserts](#2-asyncunitofworkport-repository-seams-and-bulk-upserts)
- [3. UUIDv7 and IDENTITY Version Matrix Across Python and PostgreSQL](#3-uuidv7-and-identity-version-matrix-across-python-and-postgresql)

## 1. DeclarativeBase, type_annotation_map, and N+1 Prevention

Place all SQLAlchemy `DeclarativeBase` models under `shell/persistence/` (enforced
by `db-no-orm-models-outside-persistence`). Configure `type_annotation_map` once
so `Mapped[Decimal]`, `Mapped[datetime]`, and `Mapped[UUID]` resolve to exact
PostgreSQL column types without repeating `mapped_column(...)` boilerplate:

- **No silent lazy-load queries:** Set `lazy="raise"` on **every**
  `relationship(...)` so unrequested attribute access raises `InvalidRequestError`
  immediately instead of issuing N+1 queries or crashing with `MissingGreenlet`
  under `AsyncSession`.
- **Collection vs scalar eager loading:** Use `selectinload(Parent.children)` for
  `1-to-N` and `M-to-N` collections (avoids Cartesian row multiplication), and
  `joinedload(Child.parent)` for `N-to-1` scalar references.
- **Exact money representation:** Store monetary amounts as `Decimal` mapped to
  `Numeric(19, 4)` (or integer minor units in `BigInteger`)—never IEEE-754
  `float`.

```python recipe tier=2 requires=3.12
from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from typing import ClassVar
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy import DateTime, Enum, ForeignKey, Numeric, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import (
    DeclarativeBase,
    Mapped,
    joinedload,
    mapped_column,
    relationship,
    selectinload,
)


class InvoiceState(StrEnum):
    OPEN = "open"
    PAID = "paid"


class AppDeclarativeBase(DeclarativeBase):
    type_annotation_map: ClassVar[dict[type, sa.types.TypeEngine[object]]] = {
        Decimal: Numeric(19, 4),
        datetime: DateTime(timezone=True),
        InvoiceState: Enum(InvoiceState, native_enum=False, length=32),
    }


class CustomerRow(AppDeclarativeBase):
    __tablename__ = "customers"

    id: Mapped[UUID] = mapped_column(primary_key=True)
    email: Mapped[str] = mapped_column(sa.String(320), unique=True)
    invoices: Mapped[list[InvoiceRow]] = relationship(
        back_populates="customer",
        lazy="raise",
    )


class InvoiceRow(AppDeclarativeBase):
    __tablename__ = "invoices"

    id: Mapped[UUID] = mapped_column(primary_key=True)
    customer_id: Mapped[UUID] = mapped_column(
        ForeignKey("customers.id", ondelete="RESTRICT"),
        index=True,
    )
    state: Mapped[InvoiceState] = mapped_column(default=InvoiceState.OPEN)
    subtotal: Mapped[Decimal] = mapped_column(nullable=False)
    issued_at: Mapped[datetime] = mapped_column(server_default=sa.func.now())
    customer: Mapped[CustomerRow] = relationship(
        back_populates="invoices",
        lazy="raise",
    )


async def fetch_customer_with_invoices(
    session: AsyncSession,
    customer_id: UUID,
) -> CustomerRow | None:
    stmt = (
        select(CustomerRow)
        .where(CustomerRow.id == customer_id)
        .options(selectinload(CustomerRow.invoices))
    )
    return await session.scalar(stmt)


async def fetch_invoice_with_customer(
    session: AsyncSession,
    invoice_id: UUID,
) -> InvoiceRow | None:
    stmt = (
        select(InvoiceRow)
        .where(InvoiceRow.id == invoice_id)
        .options(joinedload(InvoiceRow.customer))
    )
    return await session.scalar(stmt)
```

## 2. AsyncUnitOfWorkPort, Repository Seams, and Bulk Upserts

- **Session factory flags:** Always configure
  `async_sessionmaker(engine, expire_on_commit=False, autoflush=False)` so
  post-commit `_to_domain()` reads never trigger implicit I/O and premature
  flushes never fire mid-aggregate validation.
- **No `session.expunge()` leaks:** Never detach ORM instances via
  `session.expunge(row)` to pass them into `domain/` or `api/`; convert rows via
  pure `_to_domain(row)` mappers (or an adapter-local DTO with
  `ConfigDict(frozen=True, extra="forbid", from_attributes=True, strict=False)`).
  Verify SQL repositories and in-memory fakes against the same shared Port
  Contract Suite and Hypothesis `RuleBasedStateMachine` (owned by `py-testing`).
- **SQLAlchemy 2.0 bulk writes & savepoints:** Replace per-row `session.add()`
  loops and retired 1.x `bulk_insert_mappings()` with
  `await session.execute(pg_insert(Row), payloads)` (`on_conflict_do_update` /
  `on_conflict_do_nothing`), and scope partial rollbacks with
  `async with session.begin_nested():`.

```python recipe tier=2 requires=3.12
from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from decimal import Decimal
from uuid import UUID

from app.shell.persistence.models import InvoiceRow, InvoiceState
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession


async def upsert_invoices_batch(
    session: AsyncSession,
    rows: Sequence[dict[str, UUID | Decimal | InvoiceState | datetime]],
) -> int:
    if not rows:
        return 0
    stmt = pg_insert(InvoiceRow).values(list(rows))
    upsert_stmt = stmt.on_conflict_do_update(
        index_elements=[InvoiceRow.id],
        set_={
            "state": stmt.excluded.state,
            "subtotal": stmt.excluded.subtotal,
        },
    )
    result = await session.execute(upsert_stmt)
    return int(result.rowcount or 0)


async def try_optional_enrichment(
    session: AsyncSession,
    row_payload: dict[str, object],
) -> bool:
    try:
        async with session.begin_nested():
            await session.execute(pg_insert(InvoiceRow), [row_payload])
        return True
    except Exception:
        return False
```

## 3. UUIDv7 and IDENTITY Version Matrix Across Python and PostgreSQL

Random UUIDv4 primary keys scatter inserts across B-tree leaf pages, causing page
splits, buffer cache churn, and WAL write amplification. Use monotonic
time-ordered **UUIDv7** for distributed entity IDs and SQL-standard
**`GENERATED ALWAYS AS IDENTITY`** (`sa.Identity(always=True)`) for compact
internal sequence tables—while keeping runtime and server version labels exact:

| Runtime / Database | Native UUIDv7 Support | Normative Primary-Key Strategy |
| --- | --- | --- |
| **Python `3.14+`** | **Yes:** stdlib `uuid.uuid7()` (PEP 706 / Python `3.14` stdlib) | Mint IDs in the shell/ID-port via `uuid.uuid7()` (`default=uuid.uuid7` on `Mapped[UUID]`). |
| **Python `3.12`–`3.13`** | **No** in stdlib (`uuid` has `uuid4` only) | Mint UUIDv7 in Python via `uuid_utils.uuid7()` or `uuid6.uuid7()` behind an `IdGeneratorPort`. |
| **PostgreSQL `18+`** | **Yes:** built-in `uuidv7()` SQL function | Optional `server_default=sa.text("uuidv7()")` when non-Python writers also insert rows. |
| **PostgreSQL `16`–`17`** | **No** built-in `uuidv7()` (`gen_random_uuid()` is UUIDv4 only!) | Do **not** emit `server_default=sa.text("uuidv7()")` on PG `16`/`17` unless extension `pg_uuidv7` is installed; generate UUIDv7 in Python or use `gen_random_uuid()` only for low-volume tables. |
| **PostgreSQL `16`–`18` (`BIGINT`)** | N/A (integer sequence) | `sa.BigInteger, sa.Identity(always=True)` (`GENERATED ALWAYS AS IDENTITY`); never legacy `SERIAL` / `BIGSERIAL`. |

```python recipe tier=2 requires=3.14
from __future__ import annotations

import uuid
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Pg18Base(DeclarativeBase):
    pass


class EventRow(Pg18Base):
    """Python 3.14+ uuid.uuid7() paired with PostgreSQL 18+ server_default."""

    __tablename__ = "events"

    id: Mapped[UUID] = mapped_column(
        primary_key=True,
        default=uuid.uuid7,
        server_default=sa.text("uuidv7()"),
    )
    seq_no: Mapped[int] = mapped_column(
        sa.BigInteger,
        sa.Identity(always=True),
        unique=True,
    )
```
