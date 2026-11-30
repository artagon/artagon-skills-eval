# PostgreSQL 16–18 Locking, Row-Level Security, Pools, Indexes, and JSONB

## Contents

- [1. SQL Locking, Deadlock-Free Ordering, and SKIP LOCKED](#1-sql-locking-deadlock-free-ordering-and-skip-locked)
- [2. psycopg 3 Pools, asyncpg Nested Savepoints, and PgBouncer](#2-psycopg-3-pools-asyncpg-nested-savepoints-and-pgbouncer)
- [3. Multi-Tenant RLS With SET LOCAL, Indexing, and Pydantic JSONB](#3-multi-tenant-rls-with-set-local-indexing-and-pydantic-jsonb)

## 1. SQL Locking, Deadlock-Free Ordering, and SKIP LOCKED

`py-persistence` is the sole canonical owner of SQL locking primitives (durable
worker lifecycles and outbox orchestration in `py-durable-jobs` cite these lock
patterns):

- **Bounded timeouts inside every transaction:** Set `SET LOCAL lock_timeout =
  '2s'` and `SET LOCAL statement_timeout = '5s'` (plus database/role
  `idle_in_transaction_session_timeout = '15s'`) so contended locks fail fast
  instead of wedging connection pools.
- **Deterministic multi-row `FOR UPDATE` ordering:** Locking `from_id` then
  `to_id` in caller order deadlocks concurrent reverse transfers `(A -> B)` vs
  `(B -> A)`. Always sort distinct row IDs ascending and acquire locks in one
  `SELECT ... WHERE id = ANY(:ids) ORDER BY id FOR UPDATE` statement.
- **Queue & outbox claim queries:** Poll pending work batches with `ORDER BY
  created_at, id FOR UPDATE SKIP LOCKED LIMIT :batch_size` so concurrent workers
  never block each other.
- **PostgreSQL `MERGE` (`15+`, `MERGE ... RETURNING` on `17+`):** Prefer
  `INSERT ... ON CONFLICT DO UPDATE` for single-key idempotent upserts (atomic
  under `READ COMMITTED`), and reserve `MERGE` for multi-action sync batches.

```python recipe tier=2 requires=3.12
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from uuid import UUID

from app.shell.persistence.models import AccountRow, OutboxRow
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession


@dataclass(frozen=True, slots=True)
class TransferReceipt:
    debit_account: UUID
    credit_account: UUID
    amount: Decimal


async def transfer_funds_deadlock_free(
    session: AsyncSession,
    *,
    debit_id: UUID,
    credit_id: UUID,
    amount: Decimal,
) -> TransferReceipt:
    if debit_id == credit_id or amount <= Decimal("0"):
        raise ValueError("Transfer requires distinct accounts and positive amount")

    ordered_ids = sorted((debit_id, credit_id))
    await session.execute(text("SET LOCAL lock_timeout = '2s'"))
    stmt = (
        select(AccountRow)
        .where(AccountRow.id.in_(ordered_ids))
        .order_by(AccountRow.id.asc())
        .with_for_update()
    )
    locked = {row.id: row for row in (await session.scalars(stmt)).all()}
    if len(locked) != 2:
        raise LookupError("One or both accounts do not exist")
    if locked[debit_id].balance < amount:
        raise ValueError("Insufficient funds")

    locked[debit_id].balance -= amount
    locked[credit_id].balance += amount
    return TransferReceipt(
        debit_account=debit_id,
        credit_account=credit_id,
        amount=amount,
    )


async def claim_pending_rows_skip_locked(
    session: AsyncSession,
    *,
    limit: int = 50,
) -> tuple[UUID, ...]:
    stmt = (
        select(OutboxRow)
        .where(OutboxRow.published_at.is_(None))
        .order_by(OutboxRow.created_at.asc(), OutboxRow.id.asc())
        .limit(limit)
        .with_for_update(skip_locked=True)
    )
    rows = (await session.scalars(stmt)).all()
    return tuple(row.id for row in rows)
```

## 2. psycopg 3 Pools, asyncpg Nested Savepoints, and PgBouncer

- **Retire `psycopg2` (`db-no-psycopg2-legacy-driver`):** Use `psycopg 3`
  (`psycopg_pool.AsyncConnectionPool`; install `psycopg[binary,pool]` for wheels
  or `psycopg[c,pool]` with system `libpq` in containers) or `asyncpg`. Never
  hold a pooled connection open across external HTTP or RPC calls.
- **Safe dynamic SQL identifiers:** Bind values via `%s` (`psycopg 3`) or `$1`
  (`asyncpg`); compose dynamic table or column names exclusively with
  `psycopg.sql.SQL` and `psycopg.sql.Identifier` (never f-strings; see
  `py-security` `sec-no-interpolated-sql`). Stream bulk loads with `psycopg 3`
  `async with cur.copy(...)`.
- **Native `asyncpg` nested savepoints (`db-no-raw-savepoint-in-asyncpg`):**
  In `asyncpg`, nesting `async with conn.transaction():` inside an outer
  `async with conn.transaction():` **automatically issues `SAVEPOINT` and
  `ROLLBACK TO SAVEPOINT`**. Never execute raw `"SAVEPOINT ..."` SQL strings on
  `asyncpg` or `AsyncSession`—doing so corrupts driver transaction tracking.
- **PgBouncer `pool_mode = transaction`:** Require `auth_type = scram-sha-256`
  (never legacy `md5`), disable driver prepared-statement caches when PgBouncer
  lacks protocol-level statement routing (`prepare_threshold=None` on `psycopg 3`
  or `statement_cache_size=0` on `asyncpg`; PgBouncer `1.21+` supports
  `max_prepared_statements > 0`), and never issue session-scoped `SET` without
  `LOCAL`.

```python recipe tier=2 requires=3.12
from __future__ import annotations

from collections.abc import Sequence

import asyncpg
from psycopg import AsyncConnection, sql
from psycopg_pool import AsyncConnectionPool


def build_pgbouncer_pool(conninfo: str) -> AsyncConnectionPool:
    async def _configure(conn: AsyncConnection[tuple[object, ...]]) -> None:
        conn.prepare_threshold = None

    return AsyncConnectionPool(
        conninfo=conninfo,
        min_size=2,
        max_size=20,
        max_lifetime=1800.0,
        timeout=5.0,
        configure=_configure,
        open=False,
    )


async def copy_metrics_batch(
    pool: AsyncConnectionPool,
    *,
    table_name: str,
    rows: Sequence[tuple[str, int]],
) -> None:
    copy_stmt = sql.SQL(
        "COPY {} (metric_key, sample_value) FROM STDIN WITH (FORMAT BINARY)",
    ).format(sql.Identifier(table_name))
    async with (
        pool.connection() as conn,
        conn.transaction(),
        conn.cursor() as cur,
        cur.copy(copy_stmt) as copy,
    ):
        copy.set_types(["text", "int8"])
        for metric_key, sample_value in rows:
            await copy.write_row((metric_key, sample_value))


async def apply_with_asyncpg_savepoint(
    conn: asyncpg.Connection,
    *,
    primary_id: int,
    optional_tag: str,
) -> bool:
    async with conn.transaction():
        await conn.execute("INSERT INTO items(id) VALUES ($1)", primary_id)
        try:
            async with conn.transaction():
                await conn.execute(
                    "INSERT INTO item_tags(item_id, tag) VALUES ($1, $2)",
                    primary_id,
                    optional_tag,
                )
            return True
        except asyncpg.UniqueViolationError:
            return False
```

## 3. Multi-Tenant RLS With SET LOCAL, Indexing, and Pydantic JSONB

- **Row-Level Security (RLS) + `SET LOCAL`:** Enable **both** `ALTER TABLE ...
  ENABLE ROW LEVEL SECURITY` and `FORCE ROW LEVEL SECURITY` (so table-owner roles
  cannot accidentally bypass policies in dev/tests). Bind the tenant per
  transaction via `SELECT set_config('app.tenant_id', :tid, true)` (`is_local =
  true` resets automatically at `COMMIT`/`ROLLBACK`, preventing cross-tenant
  leakage on PgBouncer transaction pools).
- **PostgreSQL 16–18 Index Selection:**
  1. **Foreign keys:** PostgreSQL never auto-indexes referencing FK columns—index
     every `child.parent_id` to prevent full-table scans on joins and `ON DELETE
     CASCADE`.
  2. **Composite column order:** Put equality columns first (`tenant_id, status`)
     before range/sort columns (`created_at DESC`), and append read-only payload
     columns via `INCLUDE (total_amount)` for Index-Only Scans.
  3. **Partial & wildcard indexes:** Scope hot subsets with `WHERE published_at
     IS NULL` (matching query predicates), index `@>` containment on `JSONB` with
     `USING gin (payload jsonb_path_ops)`, and index `%substring%` searches with
     `pg_trgm` (`USING gin (email gin_trgm_ops)`).
- **JSONB boundary validation (zero `assert`):** Never validate `JSONB` dicts
  with `assert isinstance(data.get("age"), int)`—`python -O` strips `assert`
  statements completely and `isinstance(True, int)` accepts booleans! Validate
  every inbound/outbound `JSONB` document through a frozen `pydantic>=2.12`
  model (`StrictInt`/`StrictBool`, `extra="forbid"`).

```python recipe tier=2 requires=3.12
from __future__ import annotations

from typing import Annotated, ClassVar
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession


class WebhookFilterSpec(BaseModel):
    """Safe JSONB contract replacing stripped assert isinstance checks."""

    model_config: ClassVar[ConfigDict] = ConfigDict(
        frozen=True,
        extra="forbid",
        strict=False,
    )

    event_types: tuple[
        Annotated[str, Field(pattern=r"^[a-z]+\.[a-z_]+$")],
        ...,
    ] = Field(min_length=1)
    max_retries: Annotated[StrictInt, Field(ge=0, le=10)] = 3
    include_payload: StrictBool = True


async def bind_rls_tenant_local(
    session: AsyncSession,
    tenant_id: UUID,
) -> None:
    await session.execute(
        text("SELECT set_config('app.tenant_id', :tid, true)"),
        {"tid": str(tenant_id)},
    )
```
