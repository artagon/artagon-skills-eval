# Zero-Downtime Alembic Migrations and Persistence Review Lens

## Contents

- [1. Zero-Downtime PostgreSQL DDL in Alembic](#1-zero-downtime-postgresql-ddl-in-alembic)
- [2. Stairway Migration Verification](#2-stairway-migration-verification)
- [3. Persistence Review Lens, Rule Severities, and Valid Idioms](#3-persistence-review-lens-rule-severities-and-valid-idioms)

## 1. Zero-Downtime PostgreSQL DDL in Alembic

PostgreSQL acquires `ACCESS EXCLUSIVE` locks during table-rewriting or constraint
DDL; if a slow reader holds `ACCESS SHARE`, queued `ALTER TABLE` statements block
all subsequent reads and writes behind the lock queue. Enforce four rules on
every Alembic revision under `alembic/versions/`:

1. **Fail-fast `lock_timeout`:** Issue `SET LOCAL lock_timeout = '2s'` before
   transactional `ALTER TABLE` DDL so contended migrations abort cleanly instead
   of causing a traffic outage.
2. **`CREATE INDEX CONCURRENTLY` outside transactions:** Build and drop indexes
   on populated tables inside `with op.get_context().autocommit_block():` with
   `postgresql_concurrently=True` and `if_not_exists=True` / `if_exists=True`.
3. **Three-step Expand -> Backfill -> Contract for `NOT NULL` and FKs:**
   - **Revision A (Expand):** Add the column as `nullable=True` (without volatile
     defaults that rewrite tables; static constants are metadata-only in PG 11+).
   - **Out-of-band / Revision B (Batched Backfill):** Backfill in bounded chunks
     (`LIMIT 5000` per commit) with `SKIP LOCKED`.
   - **Revision C (Contract):** Add `CHECK (col IS NOT NULL) NOT VALID`, run
     `ALTER TABLE ... VALIDATE CONSTRAINT ...` (takes only `SHARE UPDATE
     EXCLUSIVE`, allowing concurrent reads and writes!), then set `SET NOT NULL`
     (PG 12+ skips the full table scan when a validated `CHECK` constraint proves
     non-nullability!). Use the same `NOT VALID` -> `VALIDATE CONSTRAINT` split
     for new `FOREIGN KEY` constraints.
4. **Zero live ORM imports & symmetric `downgrade()`:** Never import
   `app.shell.persistence.models` inside `alembic/versions/*.py` (future model
   edits break historical revisions); use `op.*` and inline `sa.table` /
   `sa.column` projections, and always implement a working `downgrade()`.

```python recipe tier=2 requires=3.12
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision: str = "20261129_02_contract_tenant_not_null"
down_revision: str | None = "20261129_01_expand_tenant_nullable"


def upgrade() -> None:
    op.execute(sa.text("SET LOCAL lock_timeout = '2s'"))
    op.execute(
        sa.text(
            "ALTER TABLE orders ADD CONSTRAINT ck_orders_tenant_nn "
            "CHECK (tenant_id IS NOT NULL) NOT VALID"
        ),
    )
    op.execute(
        sa.text(
            "ALTER TABLE orders VALIDATE CONSTRAINT ck_orders_tenant_nn"
        ),
    )
    op.alter_column(
        "orders",
        "tenant_id",
        existing_type=sa.UUID(),
        nullable=False,
    )
    op.drop_constraint("ck_orders_tenant_nn", "orders", type_="check")

    with op.get_context().autocommit_block():
        op.create_index(
            "ix_orders_tenant_created",
            "orders",
            ["tenant_id", "created_at"],
            unique=False,
            postgresql_concurrently=True,
            if_not_exists=True,
        )


def downgrade() -> None:
    with op.get_context().autocommit_block():
        op.drop_index(
            "ix_orders_tenant_created",
            table_name="orders",
            postgresql_concurrently=True,
            if_exists=True,
        )
    op.execute(sa.text("SET LOCAL lock_timeout = '2s'"))
    op.alter_column(
        "orders",
        "tenant_id",
        existing_type=sa.UUID(),
        nullable=True,
    )
```

## 2. Stairway Migration Verification

Verify every revision's `upgrade()` and `downgrade()` symmetry in CI via an
Alembic stairway loop (`upgrade +1 -> downgrade -1 -> upgrade +1`) against an
ephemeral PostgreSQL instance:

```python recipe tier=2 requires=3.12
from __future__ import annotations

from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory


def run_alembic_stairway(alembic_ini_path: str) -> None:
    cfg = Config(alembic_ini_path)
    scripts = ScriptDirectory.from_config(cfg)
    revisions = list(reversed(list(scripts.walk_revisions("base", "heads"))))
    command.downgrade(cfg, "base")
    for rev in revisions:
        command.upgrade(cfg, rev.revision)
        down_target = (
            rev.down_revision
            if isinstance(rev.down_revision, str)
            else "base"
        )
        command.downgrade(cfg, down_target)
        command.upgrade(cfg, rev.revision)
```

## 3. Persistence Review Lens, Rule Severities, and Valid Idioms

When `py-review` Stage 4 detects `sqlalchemy`, `alembic`, `psycopg`, `asyncpg`,
or `.sql` changes, apply this persistence lens alongside `py-review`'s 4-Gate
Verification Protocol:

### High-Signal Semantic Checks
- **ORM & transaction safety:** Flag module-global `Session()`, synchronous
  `Session` inside `async def`, missing `expire_on_commit=False`, `lazy="select"`
  default relationships causing N+1 loops, `float` money columns, ORM entities
  returned past `shell/persistence/`, and `@asynccontextmanager` passed to
  FastAPI `Depends()` (`Critical`/`Major`).
- **Locking, pools & RLS:** Flag unsorted multi-row `FOR UPDATE` locks (`Major`
  deadlock), plain `FOR UPDATE` on worker queues without `SKIP LOCKED` (`Major`),
  holding pool connections across external HTTP calls (`Major`), session-level
  `SET` without `LOCAL` on pooled connections (`Critical` tenant/timeout leak),
  and `md5` PgBouncer auth (`Critical`).
- **DDL, indexes & version claims:** Flag blocking `op.create_index` without
  `postgresql_concurrently=True` on existing hot tables, one-step `nullable=False`
  additions without safe defaults, missing FK indexes, `JSON` instead of `JSONB`,
  `downgrade(): pass`, `assert` JSONB validation, and unverified SQL `uuidv7()`
  on PostgreSQL `16` or `17` (`Major`/`Critical`).

### Per-Skill ast-grep Rule Severity Map

| Rule ID | `ast-grep` Severity | Review Verdict Tier | Ignored Paths / Scope |
| --- | --- | --- | --- |
| `db-no-legacy-sqlalchemy-1x-orm` | `error` | `Major` | Prod `.py` (allows `sa.Column` in `op.add_column` & `sa.Table`) |
| `db-no-orm-models-outside-persistence` | `error` | `Major` | Ignores `**/persistence/**`, `**/alembic/**`, `**/migrations/**`, tests |
| `db-no-psycopg2-legacy-driver` | `error` | `Major` | Prod `.py` |
| `db-no-raw-savepoint-in-asyncpg` | `error` | `Critical` | Prod `.py` |

### Valid Persistence Idioms Not to Flag
1. **`sa.Column(...)` inside `op.add_column(...)` or `sa.Table(...)`:** Standard
   Alembic and SQLAlchemy Core table metadata syntax—not legacy 1.x ORM!
2. **Parameterized `%s` (`psycopg 3`) or `$1` (`asyncpg`) queries:** Passing
   `cursor.execute("SELECT ... WHERE org = %s", (org,))` or
   `conn.fetchrow("SELECT ... WHERE email = $1", email)` uses server-safe parameter
   binding and is **not** SQL injection.
3. **Nested `async with conn.transaction():` in `asyncpg`:** Natively manages
   `SAVEPOINT` / `ROLLBACK TO SAVEPOINT`; do **not** ask authors to replace it
   with raw `SAVEPOINT` SQL.
4. **`prepare_threshold=None` (`psycopg 3`) or `statement_cache_size=0`
   (`asyncpg`):** Intentional PgBouncer transaction-pooling compatibility setting.
