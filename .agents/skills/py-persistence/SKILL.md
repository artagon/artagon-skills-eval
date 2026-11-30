---
name: py-persistence
description: "Builds Python SQL persistence with SQLAlchemy ORM, Alembic, and PostgreSQL. Use when designing DeclarativeBase Mapped relationships, replacing legacy session.query() or DetachedInstanceError, session.begin(), joinedload vs selectinload lazy=raise, async_sessionmaker AsyncSession expire_on_commit UoW mappers, bulk insert with_for_update(), psycopg AsyncConnectionPool COPY, asyncpg, or PgBouncer statement_timeout pools, PostgreSQL RLS SET LOCAL, pg_try_advisory_lock, SerializationError, FOR UPDATE or SKIP LOCKED, GIN/INCLUDE JSONB indexes, UUIDv7/IDENTITY, and CONCURRENTLY migrations. Do not use for worker queues (py-durable-jobs) or HTTP routes (py-fastapi)."
license: Apache-2.0 AND MIT
compatibility: "Requires Python 3.12+ (3.14+ for stdlib uuid.uuid7), SQLAlchemy 2.0+, Alembic 1.14+, PostgreSQL 16-18 (18+ for SQL uuidv7)."
metadata:
  owner: artagon
  version: "3.0.0"
---

# Python SQLAlchemy 2.0, Alembic, and PostgreSQL 16–18 Persistence

Confine mutable ORM state, SQL locking, connection pools, and DDL evolutions
strictly inside `shell/persistence/`, `alembic/`, and `migrations/`. Expose only
pure `Protocol` ports and frozen domain ADTs across repository boundaries.

## Reference & Asset Router

| Need | Resource |
| --- | --- |
| `DeclarativeBase`, `type_annotation_map`, `Mapped`/`mapped_column`, `lazy="raise"`, `AsyncUnitOfWorkPort`, pure `_to_domain` mappers, UUIDv7 & `IDENTITY` matrix | [sqlalchemy-2-uow-and-mappers.md](references/sqlalchemy-2-uow-and-mappers.md) |
| `lock_timeout`, sorted `FOR UPDATE`, `SKIP LOCKED`, RLS + `SET LOCAL`, PgBouncer `scram-sha-256`, `psycopg 3` / `asyncpg` pools & savepoints, GIN/partial/`INCLUDE` & JSONB | [postgres-schema-locks-and-pools.md](references/postgres-schema-locks-and-pools.md) |
| Zero-downtime Alembic `CONCURRENTLY`, two-step `NOT NULL`, stairway tests, and embedded persistence review lens | [alembic-migrations-and-review.md](references/alembic-migrations-and-review.md) |
| Standalone `mypy --strict` + `basedpyright` verified module (`AsyncUnitOfWorkPort`, JSONB validator, `_to_domain`, sorted lock helper, structural fake) | [persistence_reference.py](assets/persistence_reference.py) |
| Executable per-skill `ast-grep` rule pack (`4` `db-*` rules + tests + snapshots) | [sgconfig.yml](assets/ast-grep/sgconfig.yml) |

## Non-Negotiable Persistence Rules

1. **SQLAlchemy 2.0 Strictly Inside `shell/persistence/`:**
   Subclass `DeclarativeBase` with a central `type_annotation_map` (`Decimal` ->
   `Numeric(19, 4)`, `datetime` -> `DateTime(timezone=True)`), declare every
   column with `Mapped[T]` + `mapped_column()`, and set `lazy="raise"` on every
   `relationship()` (`selectinload` for 1-to-N collections, `joinedload` for
   N-to-1 scalars). Never use legacy 1.x `Column()` class attributes,
   `declarative_base()`, `session.query()`, or `bulk_insert_mappings()`, and
   never represent money with `float` (`Decimal` only).
2. **Explicit `AsyncUnitOfWorkPort` and Pure `_to_domain()` Mappers:**
   Configure `async_sessionmaker(engine, expire_on_commit=False, autoflush=False)`
   behind an explicit `AsyncUnitOfWorkPort` (`async with uow:`). Convert ORM rows
   into frozen domain ADTs via total `_to_domain()` functions before returning
   from repository methods (`from_attributes=True, strict=False` is permitted
   only on adapter read DTOs). Pair every SQL repository with a structural
   in-memory fake verified by shared Port Contract Suites (`py-testing`).
3. **Exact UUIDv7 and Identity Runtime/Server Version Labels:**
   Prefer `GENERATED ALWAYS AS IDENTITY` (`Identity(always=True)`) for integer
   surrogate keys (never legacy `SERIAL`) and time-ordered UUIDv7 for B-tree
   locality: stdlib `uuid.uuid7()` requires **Python `3.14+`** (use `uuid-utils`
   or `uuid6` on Python `3.12`–`3.13`), and server-side SQL `uuidv7()` requires
   **PostgreSQL `18+`** (PostgreSQL `16` and `17` ship only `gen_random_uuid()`
   UUIDv4 in core and must receive app-minted UUIDv7 values).
4. **SQL Locking, RLS `SET LOCAL`, and Modern Drivers (`psycopg 3` / `asyncpg`):**
   `py-persistence` is the sole owner of SQL lock clauses (`SET LOCAL
   lock_timeout`, deterministic ascending `ORDER BY id FOR UPDATE` to prevent
   AB/BA deadlocks, and `FOR UPDATE SKIP LOCKED` cited by `py-durable-jobs`).
   Scope multi-tenant RLS context with `set_config('app.tenant_id', ..., true)`
   (`SET LOCAL`) and `scram-sha-256` (never `md5` or session-level `SET` on
   pooled PgBouncer connections). Use `psycopg 3` (`AsyncConnectionPool`) or
   `asyncpg` nested `async with conn.transaction():` savepoints—never legacy
   `psycopg2`, never raw `SAVEPOINT` SQL strings, and never `assert`-based JSONB
   validation.

## Canonical SQLAlchemy 2.0 ORM, Mapper, and Unit of Work

```python recipe tier=2 requires=3.12
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from types import TracebackType
from typing import ClassVar, Self, final
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy import DateTime, ForeignKey, Numeric, select
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import (
    DeclarativeBase,
    Mapped,
    mapped_column,
    relationship,
    selectinload,
)


@dataclass(frozen=True, slots=True)
class LedgerEntry:
    entry_id: int
    amount: Decimal


@dataclass(frozen=True, slots=True)
class AccountSnapshot:
    account_id: UUID
    tenant_id: UUID
    balance: Decimal
    updated_at: datetime
    entries: tuple[LedgerEntry, ...]


class PersistenceBase(DeclarativeBase):
    type_annotation_map: ClassVar[dict[type, sa.types.TypeEngine[object]]] = {
        Decimal: Numeric(19, 4),
        datetime: DateTime(timezone=True),
        dict[str, object]: JSONB(),
    }


class AccountRow(PersistenceBase):
    __tablename__ = "accounts"

    id: Mapped[UUID] = mapped_column(primary_key=True)
    tenant_id: Mapped[UUID] = mapped_column(index=True)
    balance: Mapped[Decimal] = mapped_column(nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        server_default=sa.func.now(),
    )
    entries: Mapped[list[LedgerEntryRow]] = relationship(
        back_populates="account",
        lazy="raise",
        cascade="all, delete-orphan",
    )


class LedgerEntryRow(PersistenceBase):
    __tablename__ = "ledger_entries"

    id: Mapped[int] = mapped_column(
        sa.BigInteger,
        sa.Identity(always=True),
        primary_key=True,
    )
    account_id: Mapped[UUID] = mapped_column(
        ForeignKey("accounts.id", ondelete="CASCADE"),
        index=True,
    )
    amount: Mapped[Decimal] = mapped_column(nullable=False)
    account: Mapped[AccountRow] = relationship(
        back_populates="entries",
        lazy="raise",
    )


def _to_domain(row: AccountRow) -> AccountSnapshot:
    return AccountSnapshot(
        account_id=row.id,
        tenant_id=row.tenant_id,
        balance=row.balance,
        updated_at=row.updated_at,
        entries=tuple(
            LedgerEntry(entry_id=e.id, amount=e.amount) for e in row.entries
        ),
    )


@final
class SqlAccountRepo:
    __slots__ = ("_session",)

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get_with_entries(
        self,
        account_id: UUID,
    ) -> AccountSnapshot | None:
        stmt = (
            select(AccountRow)
            .where(AccountRow.id == account_id)
            .options(selectinload(AccountRow.entries))
        )
        row = await self._session.scalar(stmt)
        return _to_domain(row) if row is not None else None


@final
class SqlUnitOfWork:
    __slots__ = ("_accounts", "_factory", "_session")

    def __init__(
        self,
        factory: async_sessionmaker[AsyncSession],
    ) -> None:
        self._factory = factory
        self._session: AsyncSession | None = None
        self._accounts: SqlAccountRepo | None = None

    @property
    def accounts(self) -> SqlAccountRepo:
        if self._accounts is None:
            raise RuntimeError("Unit of work is not active")
        return self._accounts

    async def __aenter__(self) -> Self:
        session = self._factory()
        await session.begin()
        self._session = session
        self._accounts = SqlAccountRepo(session)
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None:
        if self._session is None:
            return
        try:
            if exc_type is not None:
                await self._session.rollback()
        finally:
            await self._session.close()
            self._session = None
            self._accounts = None

    async def commit(self) -> None:
        if self._session is None:
            raise RuntimeError("Unit of work is not active")
        await self._session.commit()
```

## Structural Anti-Patterns Enforced by `ast-grep`

Run `ast-grep scan --config plugins/artagon-python/skills/py-persistence/assets/ast-grep/sgconfig.yml`
to catch legacy 1.x ORM APIs, leaked ORM rows, `psycopg2`, and raw savepoints:

```python antipattern rule=db-no-legacy-sqlalchemy-1x-orm
class LegacyInvoice(Base):
    __tablename__ = "invoices"
    id = Column(Integer, primary_key=True)
```

```python antipattern rule=db-no-orm-models-outside-persistence
class DomainLeakedRow(DeclarativeBase):
    __tablename__ = "orders"
    id: Mapped[UUID] = mapped_column(primary_key=True)
```

```python antipattern rule=db-no-psycopg2-legacy-driver
import psycopg2.pool
```

```python antipattern rule=db-no-raw-savepoint-in-asyncpg
async def bad_nested_tx(conn: asyncpg.Connection) -> None:
    await conn.execute("SAVEPOINT sp_inner")
```
