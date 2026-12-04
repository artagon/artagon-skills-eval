"""Deterministic paired ABBA/BAAB/RCB scheduling and quota-censoring detection (pure)."""

from __future__ import annotations

import random
import re
from collections.abc import Mapping
from typing import Final, Literal

from expression import NOTHING, Error, Ok, Some
from pydantic import TypeAdapter, ValidationError

from artagon_eval_core.domain.errors import EvalResult, QuotaCensoredError, SchemaUsageError
from artagon_eval_core.domain.fp import NullableOption
from artagon_eval_core.domain.primitives import (
    HarnessName,
    NonEmptyStr,
    NonNegInt,
    SeedUint64,
    static_redacted_literal,
)
from artagon_eval_core.domain.protocol import FrozenManifest, ResolvedArm, ResolvedProtocol
from artagon_eval_core.domain.types import FrozenModel, JsonValue

__all__ = [
    "EXPLICIT_QUOTA_PHRASES",
    "NONZERO_QUOTA_PHRASES",
    "CampaignSchedule",
    "PairedBlock",
    "QuotaDetectionVerdict",
    "ScheduleSlot",
    "build_abba_schedule",
    "detect_quota_censoring",
]

SchedulePattern = Literal["SINGLE", "ABBA:AB", "ABBA:BA", "BAAB:BA", "BAAB:AB", "RCB", "RCB_REV"]
QuotaReason = Literal["none", "structured_429", "anchored_429", "quota_phrase"]
_SEED_MASK: Final[int] = (1 << 64) - 1
_MAX_JSON_DEPTH: Final[int] = 6

_ANCHORED_HTTP_429_RE: Final[re.Pattern[str]] = re.compile(
    r"(?i)(?:^|[^A-Za-z0-9_.-])"
    r"(?:http(?:/\d(?:\.\d)?)?\s+429"
    r"|(?:http_)?status(?:_?code)?[\"']?\s*[:=]\s*[\"']?429"
    r"|status(?:\s+code)?\s+429"
    r"|error(?:_?code|\s+code)?[\"']?\s*[:=]\s*[\"']?429"
    r"|code[\"']?\s*[:=]\s*[\"']?429"
    r"|429\s+too\s+many\s+requests)"
    r"(?=$|[^A-Za-z0-9_.-])"
)
_STRUCTURED_STATUS_KEYS: Final[frozenset[str]] = frozenset(
    (
        "status",
        "status_code",
        "statuscode",
        "http_status",
        "httpstatus",
        "code",
        "error_code",
        "errorcode",
    )
)
_ERROR_FRAME_TYPES: Final[frozenset[str]] = frozenset(
    ("error", "turn.failed", "turn_failed", "session.error", "api_error")
)
_ERROR_FRAME_STATUSES: Final[frozenset[str]] = frozenset(("failed", "error"))
EXPLICIT_QUOTA_PHRASES: Final[tuple[str, ...]] = (
    "rate_limit_error",
    "rate_limit_exceeded",
    "usage_limit_reached",
    "quota_exceeded",
    "resource_exhausted",
    "too many requests",
    "rate limit exceeded",
    "quota exceeded",
    "hit your limit",
    "exhausted your",
)
NONZERO_QUOTA_PHRASES: Final[tuple[str, ...]] = (
    *EXPLICIT_QUOTA_PHRASES,
    "rate limit",
    "rate_limit",
    "ratelimit",
    "usage limit",
    "usage_limit",
)
_JSON_ADAPTER: Final[TypeAdapter[JsonValue]] = TypeAdapter(JsonValue)


class ScheduleSlot(FrozenModel):
    block_id: NonEmptyStr
    randomization_unit_id: NonEmptyStr
    slot_index: NonNegInt
    abba_pattern: SchedulePattern
    trial_id: NonEmptyStr
    task_id: NonEmptyStr
    arm_id: NonEmptyStr
    harness: HarnessName
    auth_mode: Literal["subscription", "api_key"]


class PairedBlock(FrozenModel):
    block_id: NonEmptyStr
    randomization_unit_id: NonEmptyStr
    task_id: NonEmptyStr
    repetition: NonNegInt
    abba_pattern: SchedulePattern
    slots: tuple[ScheduleSlot, ...]


class CampaignSchedule(FrozenModel):
    campaign_id: NonEmptyStr
    seed: SeedUint64
    blocks: tuple[PairedBlock, ...]

    def slots(self) -> tuple[ScheduleSlot, ...]:
        return tuple(slot for block in self.blocks for slot in block.slots)


class QuotaDetectionVerdict(FrozenModel):
    censored: bool
    reason: QuotaReason = "none"
    nonzero_exit: bool

    def as_eval_result(self) -> EvalResult[None]:
        """Ok(None) when uncensored; QuotaCensoredError (exit 7) when censored."""
        if not self.censored:
            return Ok(None)
        return Error(
            QuotaCensoredError(
                reason_code="quota_censored",
                message=static_redacted_literal("Trial censored by provider quota/rate limit"),
            )
        )


type _Order = tuple[tuple[ResolvedArm, ...], SchedulePattern]


def _unit_orders(rng: random.Random, arms: tuple[ResolvedArm, ...]) -> tuple[_Order, ...]:
    if len(arms) == 1:
        return ((arms, "SINGLE"),)
    if len(arms) == 2:
        first = (arms[0], arms[1]) if rng.choice((True, False)) else (arms[1], arms[0])
        if first[0] is arms[0]:
            return ((first, "ABBA:AB"), (first[::-1], "ABBA:BA"))
        return ((first, "BAAB:BA"), (first[::-1], "BAAB:AB"))
    perm = tuple(rng.sample(arms, k=len(arms)))
    return ((perm, "RCB"), (perm[::-1], "RCB_REV"))


def _make_block(cur: int, task_id: str, rep: int, unit_id: str, order: _Order) -> PairedBlock:
    ordered, pattern = order
    block_id = f"blk-{cur:04d}-{task_id}-r{rep}"
    slots = tuple(
        ScheduleSlot(
            block_id=block_id,
            randomization_unit_id=unit_id,
            slot_index=idx,
            abba_pattern=pattern,
            trial_id=f"trl-{cur:04d}-s{idx:02d}-{arm.spec.arm_id}",
            task_id=task_id,
            arm_id=arm.spec.arm_id,
            harness=arm.spec.harness,
            auth_mode=arm.spec.auth.auth_mode,
        )
        for idx, arm in enumerate(ordered)
    )
    return PairedBlock(
        block_id=block_id,
        randomization_unit_id=unit_id,
        task_id=task_id,
        repetition=rep,
        abba_pattern=pattern,
        slots=slots,
    )


def build_abba_schedule(
    protocol: ResolvedProtocol | FrozenManifest, *, seed: SeedUint64 = 0
) -> EvalResult[CampaignSchedule]:
    """Deterministic paired schedule; `seed` is XOR-salted into protocol.seed (0 = parity)."""
    effective_seed = (protocol.seed ^ seed) & _SEED_MASK
    rng = random.Random(effective_seed)  # noqa: S311 - deterministic scheduling, not crypto
    units = tuple((t.task_id, rep) for rep in range(protocol.repetitions) for t in protocol.tasks)
    step = 1 if len(protocol.arms) == 1 else 2
    n_units = (len(units) + step - 1) // step
    per_unit = tuple(_unit_orders(rng, protocol.arms) for _ in range(n_units))
    try:
        blocks = tuple(
            _make_block(u * step + off, *units[u * step + off], f"unit-{u:04d}", order)
            for u, orders in enumerate(per_unit)
            for off, order in enumerate(orders)
            if u * step + off < len(units)
        )
        schedule = CampaignSchedule(
            campaign_id=protocol.campaign_id, seed=effective_seed, blocks=blocks
        )
    except ValidationError:
        return Error(
            SchemaUsageError(
                reason_code="schedule_validation_failed",
                message=static_redacted_literal("Campaign schedule failed strict validation"),
            )
        )
    return Ok(schedule)


def _is_429_scalar(value: JsonValue) -> bool:
    if isinstance(value, bool):
        return False
    return (isinstance(value, int) and value == 429) or (
        isinstance(value, str) and value.strip() == "429"
    )


def _has_structured_429(node: JsonValue, depth: int = 0) -> bool:
    if depth > _MAX_JSON_DEPTH:
        return False
    if isinstance(node, tuple):
        return any(_has_structured_429(item, depth + 1) for item in node)
    if isinstance(node, Mapping):
        return any(
            (str(key).strip().lower() in _STRUCTURED_STATUS_KEYS and _is_429_scalar(value))
            or _has_structured_429(value, depth + 1)
            for key, value in node.items()
        )
    return False


def _is_empty_json(value: JsonValue) -> bool:
    return value in (None, False, "") or (isinstance(value, (tuple, Mapping)) and not value)


def _is_error_frame(frame: Mapping[str, JsonValue]) -> bool:
    if frame.get("is_error") is True:
        return True
    if str(frame.get("type") or "").lower() in _ERROR_FRAME_TYPES:
        return True
    if str(frame.get("subtype") or "").lower().startswith("error"):
        return True
    if str(frame.get("status") or "").lower() in _ERROR_FRAME_STATUSES:
        return True
    return not _is_empty_json(frame.get("error"))


def _parse_json_line(line: str) -> NullableOption[JsonValue]:
    try:
        return Some(_JSON_ADAPTER.validate_json(line))
    except ValidationError:
        return NOTHING


def _classify_stdout_line(line: str) -> tuple[bool, str | None]:
    """Return (structured_429_hit, text segment to scan or None for skipped frames)."""
    if not line.startswith("{"):
        return False, line
    match _parse_json_line(line):
        case Some(parsed) if isinstance(parsed, Mapping):
            if not _is_error_frame(parsed):
                return False, None
            return _has_structured_429(parsed), line
        case _:
            return False, line


def _scan(stdout_text: str, stderr_text: str) -> tuple[bool, tuple[str, ...]]:
    lines = tuple(raw.strip() for raw in stdout_text.splitlines() if raw.strip())
    classified = tuple(_classify_stdout_line(line) for line in lines)
    if any(hit for hit, _ in classified):
        return True, ()
    segments = tuple(seg for _, seg in classified if seg is not None)
    return False, ((stderr_text,) if stderr_text.strip() else ()) + segments


def detect_quota_censoring(
    returncode: int,
    stdout_text: str,
    stderr_text: str,
    *,
    payload: NullableOption[JsonValue] = NOTHING,
    allow_zero_exit_explicit_error: bool = False,
) -> QuotaDetectionVerdict:
    """Detect quota/rate-limit exhaustion without UUID/hash '429' false positives."""
    nonzero = returncode != 0
    if not nonzero and not allow_zero_exit_explicit_error:
        return QuotaDetectionVerdict(censored=False, nonzero_exit=nonzero)
    structured, segments = _scan(stdout_text, stderr_text)
    if structured or payload.map(_has_structured_429).default_value(False):
        return QuotaDetectionVerdict(censored=True, reason="structured_429", nonzero_exit=nonzero)
    combined = "\n".join(segments)
    if _ANCHORED_HTTP_429_RE.search(combined):
        return QuotaDetectionVerdict(censored=True, reason="anchored_429", nonzero_exit=nonzero)
    phrases = NONZERO_QUOTA_PHRASES if nonzero else EXPLICIT_QUOTA_PHRASES
    if any(phrase in combined.lower() for phrase in phrases):
        return QuotaDetectionVerdict(censored=True, reason="quota_phrase", nonzero_exit=nonzero)
    return QuotaDetectionVerdict(censored=False, nonzero_exit=nonzero)
