"""Typed discriminated WorkerCommand payloads, Outbox records, and SoftTimeLimitExceeded guard."""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime
from enum import StrEnum
from typing import Annotated, ClassVar, Final, Literal, NewType, Protocol, assert_never
from uuid import UUID

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    TypeAdapter,
    ValidationError,
)

JobId = NewType("JobId", UUID)
IdempotencyKey = NewType("IdempotencyKey", str)

type NonEmptySlug = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=128),
]
type BoundedKeyStr = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True,
        min_length=8,
        max_length=255,
        pattern=r"^[A-Za-z0-9:._-]+$",
    ),
]
type TraceparentHeader = Annotated[
    str,
    StringConstraints(pattern=r"^00-[0-9a-f]{32}-[0-9a-f]{16}-[0-9a-f]{2}$"),
]


class SendInvoiceCommand(BaseModel):
    """Immutable command payload for asynchronous invoice delivery."""

    model_config: ClassVar[ConfigDict] = ConfigDict(
        frozen=True,
        extra="forbid",
        strict=True,
        revalidate_instances="always",
        validate_default=True,
    )

    kind: Literal["send_invoice"] = "send_invoice"
    job_id: UUID
    idempotency_key: BoundedKeyStr
    invoice_id: NonEmptySlug
    enqueued_at: AwareDatetime
    traceparent: TraceparentHeader | None = None


class ExportLedgerCommand(BaseModel):
    """Immutable command payload for durable ledger CSV/Parquet export."""

    model_config: ClassVar[ConfigDict] = ConfigDict(
        frozen=True,
        extra="forbid",
        strict=True,
        revalidate_instances="always",
        validate_default=True,
    )

    kind: Literal["export_ledger"] = "export_ledger"
    job_id: UUID
    idempotency_key: BoundedKeyStr
    tenant_slug: NonEmptySlug
    fiscal_year: Annotated[int, Field(ge=2000, le=2100)]
    enqueued_at: AwareDatetime
    traceparent: TraceparentHeader | None = None


type WorkerCommand = Annotated[
    SendInvoiceCommand | ExportLedgerCommand,
    Field(discriminator="kind"),
]

WORKER_COMMAND_ADAPTER: Final[TypeAdapter[WorkerCommand]] = TypeAdapter(WorkerCommand)


def decode_worker_command(raw_json: bytes | str) -> WorkerCommand:
    """Validate untrusted broker JSON bytes in one pass via cached Final TypeAdapter."""
    return WORKER_COMMAND_ADAPTER.validate_json(raw_json)


def derive_idempotency_key(
    namespace: NonEmptySlug,
    entity_id: NonEmptySlug,
    step: int,
) -> IdempotencyKey:
    """Mint a deterministic provider idempotency key for at-least-once worker retries."""
    if isinstance(step, bool) or step < 1:
        msg = "step must be an integer >= 1"
        raise ValueError(msg)
    return IdempotencyKey(f"{namespace}:{entity_id}:v{step}")


class OutboxStatus(StrEnum):
    """Lifecycle states for SQL Transactional Outbox rows."""

    PENDING = "pending"
    DISPATCHED = "dispatched"
    DEAD_LETTERED = "dead_lettered"


@dataclass(frozen=True, slots=True, kw_only=True)
class OutboxMessage:
    """Transactional Outbox record persisted atomically alongside domain writes."""

    message_id: JobId
    idempotency_key: IdempotencyKey
    topic: str
    payload_json: bytes
    status: OutboxStatus = OutboxStatus.PENDING
    attempts: int = 0
    created_at: datetime


@dataclass(frozen=True, slots=True, kw_only=True)
class DeadLetterEntry:
    """Terminal poison-message diagnostic record routed to the dead-letter sink."""

    job_id: JobId
    idempotency_key: IdempotencyKey
    reason_code: str
    attempt_count: int
    failed_at: datetime


class JobStatus(StrEnum):
    """State machine for durable job execution and 202 Accepted polling."""

    PENDING = "pending"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    DEAD_LETTERED = "dead_lettered"


@dataclass(frozen=True, slots=True, kw_only=True)
class JobRecord:
    """Immutable job execution state evolved via dataclasses.replace."""

    job_id: JobId
    idempotency_key: IdempotencyKey
    status: JobStatus
    updated_at: datetime
    error_code: str | None = None

    @property
    def is_terminal(self) -> bool:
        return self.status in {
            JobStatus.SUCCEEDED,
            JobStatus.FAILED,
            JobStatus.DEAD_LETTERED,
        }


class SoftTimeLimitExceeded(Exception):
    """Stdlib-only stub mirroring billiard.exceptions.SoftTimeLimitExceeded (Exception).

    NOTE: In production Celery workers, do NOT copy this stub class — import
    `from billiard.exceptions import SoftTimeLimitExceeded` (or `celery.exceptions`)
    directly so `except SoftTimeLimitExceeded:` catches live worker soft timeouts.
    """


class TransientBrokerError(Exception):
    """Retryable network, rate-limit, or upstream 5xx delivery failure."""


class PermanentJobError(Exception):
    """Non-retryable domain invariant or revoked-credential failure."""


class DeadLetterSinkPort(Protocol):
    """Port persisting exhausted or permanent job failures to a DLQ."""

    def record_dead_letter(self, entry: DeadLetterEntry) -> None: ...


class CommandEffectsPort(Protocol):
    """Effectful handler port for validated WorkerCommand variants."""

    def send_invoice(self, cmd: SendInvoiceCommand) -> None: ...
    def export_ledger(self, cmd: ExportLedgerCommand) -> None: ...
    def flush_checkpoint(self, job_id: JobId) -> None: ...


def dispatch_command_variant(cmd: WorkerCommand, effects: CommandEffectsPort) -> None:
    """Exhaustively route discriminated WorkerCommand variants."""
    match cmd:
        case SendInvoiceCommand():
            effects.send_invoice(cmd)
            return
        case ExportLedgerCommand():
            effects.export_ledger(cmd)
            return
    assert_never(cmd)


def execute_durable_job(
    record: JobRecord,
    raw_payload: bytes,
    *,
    attempt: int,
    max_attempts: int,
    now_utc: datetime,
    effects: CommandEffectsPort,
    dlq: DeadLetterSinkPort,
) -> JobRecord:
    """Run a job idempotently, catching SoftTimeLimitExceeded BEFORE generic Exception."""
    if record.status in {JobStatus.SUCCEEDED, JobStatus.DEAD_LETTERED}:
        return record
    running = replace(record, status=JobStatus.RUNNING, updated_at=now_utc)
    try:
        try:
            cmd = decode_worker_command(raw_payload)
        except ValidationError:
            return _route_to_dlq(running, "poison_payload", attempt, now_utc, dlq)
        dispatch_command_variant(cmd, effects)
    except SoftTimeLimitExceeded:
        # CRITICAL (SYN-M-09): Celery/billiard SoftTimeLimitExceeded inherits from Exception!
        # Catch and re-raise BEFORE generic Exception / TransientBrokerError handlers.
        effects.flush_checkpoint(running.job_id)
        raise
    except PermanentJobError:
        return _route_to_dlq(running, "permanent_job_error", attempt, now_utc, dlq)
    except TransientBrokerError:
        if attempt >= max_attempts:
            return _route_to_dlq(
                running, "transient_retries_exhausted", attempt, now_utc, dlq
            )
        raise
    return replace(running, status=JobStatus.SUCCEEDED, updated_at=now_utc)


def _route_to_dlq(
    record: JobRecord,
    reason_code: str,
    attempt: int,
    now_utc: datetime,
    dlq: DeadLetterSinkPort,
) -> JobRecord:
    dlq.record_dead_letter(
        DeadLetterEntry(
            job_id=record.job_id,
            idempotency_key=record.idempotency_key,
            reason_code=reason_code,
            attempt_count=attempt,
            failed_at=now_utc,
        )
    )
    return replace(
        record,
        status=JobStatus.DEAD_LETTERED,
        updated_at=now_utc,
        error_code=reason_code,
    )
