"""Canonical dual-checker reference types and pure ASGI primitives for py-fastapi."""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable, Iterable, Mapping, MutableMapping, Sequence
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import (
    Annotated,
    ClassVar,
    Final,
    Literal,
    Protocol,
    TypedDict,
    assert_never,
    cast,
    final,
)
from uuid import UUID, uuid4

from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    StrictBool,
    StrictInt,
)
from typing_extensions import ReadOnly

type Scope = MutableMapping[str, object]
type Message = MutableMapping[str, object]
type Receive = Callable[[], Awaitable[Message]]
type Send = Callable[[Message], Awaitable[None]]
type ASGIApp = Callable[[Scope, Receive, Send], Awaitable[None]]

HTTP_422_UNPROCESSABLE_CONTENT: Final[int] = 422
_REQUEST_ID_RE: Final[re.Pattern[str]] = re.compile(r"^[A-Za-z0-9._-]{1,64}$")

_CORRELATION_ID: ContextVar[str] = ContextVar("correlation_id", default="unbound")


def _reject_bool_scalar(value: object) -> object:
    if isinstance(value, bool):
        raise ValueError("Boolean values are not valid integer query parameters")
    return value


type QueryLimit = Annotated[
    int,
    BeforeValidator(_reject_bool_scalar),
    Field(ge=1, le=200),
]
type RouteSlug = Annotated[
    str,
    Field(min_length=1, max_length=64, pattern=r"^[a-z][a-z0-9_-]*$"),
]


class ReleaseChannel(StrEnum):
    CANARY = "canary"
    STABLE = "stable"


class WireBodyDTO(BaseModel):
    """FastAPI JSON body DTO tolerating validate_python strings and tuples."""

    model_config: ClassVar[ConfigDict] = ConfigDict(
        frozen=True,
        extra="forbid",
        strict=False,
        validate_default=True,
        revalidate_instances="always",
        arbitrary_types_allowed=False,
        populate_by_name=True,
        str_strip_whitespace=False,
    )


class _StrictDomainRecord(BaseModel):
    """Strict internal command base verified after WireBodyDTO boundary coercion."""

    model_config: ClassVar[ConfigDict] = ConfigDict(
        frozen=True,
        extra="forbid",
        strict=True,
        validate_default=True,
        revalidate_instances="always",
        arbitrary_types_allowed=False,
    )


class ScheduleRolloutCommand(_StrictDomainRecord):
    rollout_id: UUID
    service: RouteSlug
    channel: ReleaseChannel
    replicas: Annotated[StrictInt, Field(ge=1, le=100)]
    dry_run: StrictBool = False
    regions: tuple[RouteSlug, ...] = Field(min_length=1)


class ScheduleRolloutWireDTO(WireBodyDTO):
    rollout_id: UUID
    service: RouteSlug
    channel: ReleaseChannel
    replicas: Annotated[StrictInt, Field(ge=1, le=100)]
    dry_run: StrictBool = False
    regions: tuple[RouteSlug, ...] = Field(min_length=1)

    def to_domain(self) -> ScheduleRolloutCommand:
        return ScheduleRolloutCommand(
            rollout_id=self.rollout_id,
            service=self.service,
            channel=self.channel,
            replicas=self.replicas,
            dry_run=self.dry_run,
            regions=self.regions,
        )


class RolloutQueryDTO(BaseModel):
    """Closed query model bound via Annotated[RolloutQueryDTO, Query()]."""

    model_config: ClassVar[ConfigDict] = ConfigDict(
        frozen=True,
        extra="forbid",
        strict=False,
    )

    channel: ReleaseChannel | None = None
    limit: QueryLimit = 50
    regions: tuple[RouteSlug, ...] = ()


class ValidationIssueItem(BaseModel):
    model_config: ClassVar[ConfigDict] = ConfigDict(
        frozen=True,
        extra="forbid",
        strict=True,
    )

    loc: tuple[str | int, ...]
    type: str
    reason_code: str


class ProblemDetails(BaseModel):
    """RFC 9457 application/problem+json response payload."""

    model_config: ClassVar[ConfigDict] = ConfigDict(
        frozen=True,
        extra="forbid",
        strict=True,
    )

    type: str = "about:blank"
    title: str
    status: Annotated[StrictInt, Field(ge=400, le=599)]
    detail: str
    instance: str | None = None
    errors: tuple[ValidationIssueItem, ...] = ()


class ValidationProjectorPort(Protocol):
    """Seam delegating ValidationError sanitization to py-errors."""

    def __call__(
        self,
        raw_errors: Sequence[Mapping[str, object]],
        *schemas: object,
    ) -> Sequence[ValidationIssueItem]: ...


@final
@dataclass(frozen=True, slots=True)
class RolloutConflict:
    rollout_id: UUID
    kind: Literal["conflict"] = "conflict"


@final
@dataclass(frozen=True, slots=True)
class QuotaExceeded:
    requested_replicas: int
    kind: Literal["quota_exceeded"] = "quota_exceeded"


type RolloutDomainError = RolloutConflict | QuotaExceeded


def problem_from_domain_error(
    err: RolloutDomainError,
    *,
    instance: str,
) -> ProblemDetails:
    """Exhaustive DomainError ADT to RFC 9457 ProblemDetails mapper."""
    match err:
        case RolloutConflict(rollout_id=rid):
            return ProblemDetails(
                type="https://problems.example.com/rollout-conflict",
                title="Rollout Conflict",
                status=409,
                detail=f"Rollout {rid} is already registered",
                instance=instance,
            )
        case QuotaExceeded(requested_replicas=count):
            return ProblemDetails(
                type="https://problems.example.com/quota-exceeded",
                title="Replica Quota Exceeded",
                status=422,
                detail=f"Requested replica count {count} exceeds tenant policy",
                instance=instance,
            )
    assert_never(err)


@final
class Unverified:
    """Phantom state tag for unverified bearer tokens."""


@final
class Verified:
    """Phantom state tag for cryptographically verified JWT sessions."""


_SESSION_MINT_TOKEN: object = object()


def _is_timezone_aware(dt: datetime) -> bool:
    return dt.tzinfo is not None and dt.tzinfo.utcoffset(dt) is not None


def _normalize_audiences(audience: str | frozenset[str]) -> frozenset[str]:
    if isinstance(audience, str):
        stripped = audience.strip()
        return frozenset({stripped}) if stripped else frozenset()
    return frozenset(item.strip() for item in audience if item.strip())


@final
class SessionHandle[StateT: (Unverified, Verified)]:
    """Capability witness proving JWT claims passed issuer, audience, and expiry."""

    __slots__ = (
        "_audience",
        "_expires_at",
        "_issuer",
        "_scopes",
        "_subject",
        "_tenant_id",
    )

    def __init__(
        self,
        *,
        _token: object,
        subject: str,
        issuer: str,
        audience: frozenset[str],
        tenant_id: UUID,
        scopes: frozenset[str],
        expires_at: datetime,
    ) -> None:
        if _token is not _SESSION_MINT_TOKEN:
            raise PermissionError("SessionHandle requires mint_verified_session")
        self._subject = subject
        self._issuer = issuer
        self._audience = audience
        self._tenant_id = tenant_id
        self._scopes = scopes
        self._expires_at = expires_at

    @property
    def subject(self) -> str:
        return self._subject

    @property
    def issuer(self) -> str:
        return self._issuer

    @property
    def audience(self) -> frozenset[str]:
        return self._audience

    @property
    def tenant_id(self) -> UUID:
        return self._tenant_id

    @property
    def scopes(self) -> frozenset[str]:
        return self._scopes

    @property
    def expires_at(self) -> datetime:
        return self._expires_at


def _validate_session_claims(
    *,
    subject: str,
    issuer: str,
    expected_issuer: str,
    aud_set: frozenset[str],
    expected_audience: str,
) -> tuple[str, str]:
    clean_sub, clean_iss = subject.strip(), issuer.strip()
    if not clean_sub or not expected_issuer or clean_iss != expected_issuer:
        raise PermissionError("Invalid subject or issuer claim")
    if not expected_audience or expected_audience not in aud_set:
        raise PermissionError("Invalid audience claim")
    return clean_sub, clean_iss


def mint_verified_session(
    *,
    subject: str,
    issuer: str,
    expected_issuer: str,
    audience: str | frozenset[str],
    expected_audience: str,
    tenant_id: UUID,
    scopes: frozenset[str],
    expires_at: datetime,
    now: datetime,
) -> SessionHandle[Verified]:
    if not _is_timezone_aware(expires_at) or not _is_timezone_aware(now):
        raise PermissionError("Session timestamps must be timezone-aware")
    if expires_at <= now:
        raise PermissionError("Expired session claim")
    aud_set = _normalize_audiences(audience)
    clean_sub, clean_iss = _validate_session_claims(
        subject=subject,
        issuer=issuer,
        expected_issuer=expected_issuer,
        aud_set=aud_set,
        expected_audience=expected_audience,
    )
    return SessionHandle[Verified](
        _token=_SESSION_MINT_TOKEN,
        subject=clean_sub,
        issuer=clean_iss,
        audience=aud_set,
        tenant_id=tenant_id,
        scopes=scopes,
        expires_at=expires_at,
    )


class HttpClientPort(Protocol):
    async def aclose(self) -> None: ...


class LifespanState(TypedDict):
    """Typed ASGI lifespan state yielded with ReadOnly keys."""

    http_client: ReadOnly[HttpClientPort]
    service_name: ReadOnly[str]


def _is_matching_header_pair(item: object, key_lower: bytes) -> bool:
    if not isinstance(item, Sequence) or isinstance(item, (str, bytes, bytearray)):
        return False
    pair = cast(Sequence[object], item)
    if len(pair) != 2 or not isinstance(pair[0], (bytes, bytearray)):
        return False
    return bytes(pair[0]).lower() == key_lower


def _decode_matching_pair(item: object, target_lower: bytes) -> str | None:
    if not _is_matching_header_pair(item, target_lower):
        return None
    val_obj = cast(Sequence[object], item)[1]
    if not isinstance(val_obj, (bytes, bytearray)):
        return None
    decoded = bytes(val_obj).decode("latin-1").strip()
    return decoded if decoded else None


def _extract_header(headers: object, target_lower: bytes) -> str | None:
    if not isinstance(headers, Sequence):
        return None
    for item in cast(Sequence[object], headers):
        found = _decode_matching_pair(item, target_lower)
        if found is not None:
            return found
    return None


def _resolve_request_id(headers: object) -> str:
    raw_cid = _extract_header(headers, b"x-request-id")
    if raw_cid is not None and _REQUEST_ID_RE.fullmatch(raw_cid) is not None:
        return raw_cid
    return str(uuid4())


def _replace_response_header(
    raw_hdrs: object,
    key_lower: bytes,
    value: bytes,
) -> list[object]:
    kept: list[object] = []
    if isinstance(raw_hdrs, Iterable) and not isinstance(
        raw_hdrs, (str, bytes, bytearray, Mapping)
    ):
        for item in list(cast(Iterable[object], raw_hdrs)):
            if not _is_matching_header_pair(item, key_lower):
                kept.append(item)
    kept.append((key_lower, value))
    return kept


@final
class CorrelationAsgiMiddleware:
    """Pure ASGI middleware preserving contextvars and streaming backpressure."""

    __slots__ = ("_app",)

    def __init__(self, app: ASGIApp) -> None:
        self._app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope.get("type") not in ("http", "websocket"):
            await self._app(scope, receive, send)
            return

        cid = _resolve_request_id(scope.get("headers"))

        async def _send_with_header(message: Message) -> None:
            if message.get("type") == "http.response.start":
                message["headers"] = _replace_response_header(
                    message.get("headers"),
                    b"x-request-id",
                    cid.encode("ascii"),
                )
            await send(message)

        token = _CORRELATION_ID.set(cid)
        try:
            await self._app(scope, receive, _send_with_header)
        finally:
            _CORRELATION_ID.reset(token)
