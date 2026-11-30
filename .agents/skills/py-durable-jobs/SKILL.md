---
name: py-durable-jobs
description: "Designs durable out-of-process Python background workers, job queues, and workflow engines. Use when moving slow HTTP work into Taskiq, ARQ, SAQ, Temporal, Dramatiq, RQ, or Celery Redis queues, WorkerCommand JSON payloads, Transactional Outbox relays, IdempotencyKey deduplication, worker_prefetch_multiplier, task_time_limit, task_acks_late, dead-letter DLQ routing, SIGTERM drains, SoftTimeLimitExceeded guards, or 202 Accepted status polling. Do not use for in-process TaskGroup concurrency (py-concurrency), HTTP routes (py-fastapi), or SQL locks (py-persistence)."
license: Apache-2.0 AND MIT
compatibility: 'Requires Python 3.12+ and pydantic>=2.12. Covers Taskiq, ARQ, SAQ, Temporal, Dramatiq, Celery, and PostgreSQL SKIP LOCKED outbox relays.'
metadata:
  owner: artagon
  version: "3.0.0"
---

# Python Durable Background Workers, Outbox & Workflow Execution

Skill marker: `artagon-python/py-durable-jobs/v3`.

Decouple multi-second, bursty, or externally retried work from HTTP and CLI request lifecycles using durable out-of-process workers (`Taskiq`, `ARQ`, `SAQ`, `Temporal`, `Dramatiq`, `Celery`), frozen Pydantic v2 discriminated union `WorkerCommand` payloads, SQL Transactional Outbox relays, `IdempotencyKey` state machines, dead-letter queues (DLQs), and deterministic two-phase `SIGTERM` draining.

## Reference & Asset Router

| Need | Resource |
| --- | --- |
| SQL Transactional Outbox (`INSERT` + `FOR UPDATE SKIP LOCKED` relay), `Taskiq`/`ARQ`/`SAQ`/`Temporal` workers, two-phase `SIGTERM` drain, hardened Celery `SoftTimeLimitExceeded` (`Exception`) ordering | [Transactional Outbox and Worker Lifecycles](references/outbox-and-worker-lifecycles.md) |
| Dual-checker verified `WorkerCommand` union, `Final` `TypeAdapter`, `IdempotencyKey`, `OutboxMessage`, `DeadLetterEntry`, and `execute_durable_job` | [Canonical Worker & Outbox Contracts](assets/worker_outbox_contracts.py) |
| Standalone `ast-grep` rule pack (`3` `jobs-*` rules) | [Per-Skill ast-grep Config](assets/ast-grep/sgconfig.yml) |

Sibling routing (plain-text citations only):

- In-process `asyncio.TaskGroup`, `AsyncExitStack`, `stamina`/`tenacity`, and `CircuitBreaker`: `py-concurrency`.
- Frozen Pydantic v2 ADT modeling (`FrozenModel`, `Final` `TypeAdapter` patterns): `py-pydantic-adts`.
- SQLAlchemy 2.0 `AsyncUnitOfWorkPort` and PostgreSQL `lock_timeout` / sorted `FOR UPDATE` / `SKIP LOCKED` mechanics: `py-persistence`.
- FastAPI `lifespan`, DTO validation, and RFC 9457 error responses: `py-fastapi`.
- Stderr `structlog` JSON telemetry and W3C `traceparent` propagation: `py-observability`.

## 1. Runtime & Workflow Engine Selection

| Engine | Execution Model | Optimal Workload |
| --- | --- | --- |
| **`Taskiq` / `ARQ` / `SAQ`** | Async-native (`asyncio` + Redis / NATS / Postgres) | Stateless async HTTP/DB jobs alongside FastAPI |
| **`Temporal` (`temporalio`)** | Deterministic event-sourced workflow replay + effectful activities | Multi-step payment/onboarding sagas (replaces fragile Celery `chord`/`chain`) |
| **PostgreSQL Queue (`SKIP LOCKED`)** | Transactional SQL table (`pgqueuer` / `procrastinate` / custom relay) | Zero-extra-broker deployments needing strict ACID enqueue |
| **`Dramatiq` / `Celery`** | Sync prefork/thread actors over Redis or AMQP | Existing multi-queue enterprise topologies or sync CPU/SDK tasks |

## 2. Discriminated `WorkerCommand` Payloads & JSON-Only Wire Contract

Broker queues cross an untrusted network/process boundary. **Never** use `pickle`, `marshal`, or `yaml` serializers (`jobs-no-pickle-broker-serializer`), and **never** pass open `dict[str, object]` payloads:

```python antipattern rule=jobs-no-pickle-broker-serializer
celery_app.conf.update(task_serializer="pickle", accept_content=["json", "pickle"])
```

Model every queued message as a versioned frozen Pydantic v2 discriminated union (`pydantic>=2.12`) carrying a deterministic `IdempotencyKey`, UTC `AwareDatetime`, and optional W3C `traceparent` (`py-observability`), validated once via a module-level `Final` `TypeAdapter` (`py-pydantic-adts`; see [Canonical Worker & Outbox Contracts](assets/worker_outbox_contracts.py)):

```python recipe tier=2 requires=3.12
from __future__ import annotations

from typing import Annotated, ClassVar, Final, Literal
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StringConstraints, TypeAdapter

type SafeKey = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=8, max_length=255),
]


class CapturePaymentCmd(BaseModel):
    model_config: ClassVar[ConfigDict] = ConfigDict(
        frozen=True, extra="forbid", strict=True, validate_default=True
    )

    kind: Literal["capture_payment"] = "capture_payment"
    job_id: UUID
    idempotency_key: SafeKey
    invoice_id: SafeKey
    amount_cents: Annotated[int, Field(gt=0)]
    enqueued_at: AwareDatetime
    traceparent: str | None = None


class RebuildSearchIndexCmd(BaseModel):
    model_config: ClassVar[ConfigDict] = ConfigDict(
        frozen=True, extra="forbid", strict=True, validate_default=True
    )

    kind: Literal["rebuild_index"] = "rebuild_index"
    job_id: UUID
    idempotency_key: SafeKey
    tenant_id: SafeKey
    enqueued_at: AwareDatetime
    traceparent: str | None = None


type WorkerCommand = Annotated[
    CapturePaymentCmd | RebuildSearchIndexCmd,
    Field(discriminator="kind"),
]

WORKER_CMD_ADAPTER: Final[TypeAdapter[WorkerCommand]] = TypeAdapter(WorkerCommand)
```

## 3. Sole Owner: Transactional Outbox & `IdempotencyKey` Contract

1. **Eliminate dual-write data loss (Transactional Outbox):** Writing to PostgreSQL and publishing to Redis/AMQP in an HTTP handler loses jobs if the process crashes between DB commit and broker publish. Instead, `INSERT` an `OutboxMessage` inside the **same** SQL transaction as your domain state change, then drain pending rows from a relay worker using `SELECT ... FOR UPDATE SKIP LOCKED` (`py-persistence`; full implementation in [Transactional Outbox and Worker Lifecycles](references/outbox-and-worker-lifecycles.md)).
2. **Enforce end-to-end `IdempotencyKey` (`namespace:entity_id:v<step>`):**
   - Brokers guarantee **at-least-once** delivery (`task_acks_late=True`), so duplicate execution is normal after visibility timeouts or worker restarts.
   - Claim `PENDING -> RUNNING` atomically in storage; return immediately on `SUCCEEDED` or `DEAD_LETTERED` records; forward `idempotency_key` to outbound Stripe/SMTP/webhook APIs (`py-concurrency`).
3. **Bound retries & route poison payloads to DLQ (`jobs-no-unbounded-retry-policy`):** Never set `max_retries=None` or `autoretry_for=(Exception,)` on broker decorators. Route permanent validation/domain failures immediately to `DeadLetterSinkPort`, and route transient errors to DLQ once `attempt >= max_attempts`.

## 4. Celery `SoftTimeLimitExceeded` (`Exception`!) & `202 Accepted` Contract

- **Critical Celery/`billiard` exception hierarchy trap:** `billiard.exceptions.SoftTimeLimitExceeded` (re-exported by `celery.exceptions`) inherits from **`Exception`**, **NOT `BaseException`**! Any generic `except Exception:` retry wrapper or `Result` converter will silently swallow or retry a soft-timed-out worker unless `except SoftTimeLimitExceeded:` is caught and re-raised **first** (after flushing bounded checkpoint state; verified in `assets/worker_outbox_contracts.py`).
- **Never back `202 Accepted` with FastAPI `BackgroundTasks` (`jobs-no-bg-tasks-for-202-accepted`):** In-process `BackgroundTasks` vanish on pod restart or `SIGTERM` deploy drain. Persist an outbox/job row, return `202 Accepted` with `job_id` + `status_url`, and serve `GET /jobs/{job_id}` polling `JobStatus`:

```python antipattern rule=jobs-no-bg-tasks-for-202-accepted
@router.post("/reports", status_code=202)
async def bad_enqueue(cmd: RebuildSearchIndexCmd, bg: BackgroundTasks) -> dict[str, str]:
    bg.add_task(run_report_in_memory, cmd)
    return {"status": "queued"}
```

## 5. Enforced `ast-grep` Rule Pack (`assets/ast-grep/`)

| Rule ID | Severity | Structural Defect Caught |
| --- | --- | --- |
| `jobs-no-pickle-broker-serializer` | `error` | `pickle`, `marshal`, or `yaml` in broker `task_serializer`/`result_serializer`/`accept_content` |
| `jobs-no-unbounded-retry-policy` | `error` | `max_retries=None` or unscoped/broad `autoretry_for` strictly on broker task decorators & `self.retry` |
| `jobs-no-bg-tasks-for-202-accepted` | `error` | HTTP `202 Accepted` routes backed by volatile in-process `BackgroundTasks` |

## Harmless Invocation

Example: `py-durable-jobs audit src/workers/ for pickle serializers, unbounded broker retries, and SoftTimeLimitExceeded ordering`.

Run `ast-grep scan --config plugins/artagon-python/skills/py-durable-jobs/assets/ast-grep/sgconfig.yml` and inspect worker/outbox modules read-only. Report `mutations=none`.

## Output Contract

- Selected worker/workflow engine (`Taskiq`/`ARQ`/`SAQ`/`Temporal`/`Dramatiq`/`Celery`) and JSON-only wire contract.
- Frozen discriminated `WorkerCommand` schema, `IdempotencyKey` derivation, Transactional Outbox boundary, and DLQ policy.
- `SIGTERM` two-phase drain, `SoftTimeLimitExceeded` (`Exception`) handler ordering, and `202 Accepted` polling verification status (`not checked` if unexecuted).
