"""Canonical Python 3.12-3.14 static type design patterns (dual-checker verified)."""

from __future__ import annotations

import functools
import json
from collections.abc import Awaitable, Callable, Generator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from types import MappingProxyType
from typing import (
    Concatenate,
    Final,
    Literal,
    LiteralString,
    Never,
    NewType,
    NotRequired,
    Protocol,
    Self,
    Unpack,
    assert_never,
    assert_type,
    cast,
    final,
    overload,
)

from typing_extensions import ReadOnly, TypedDict, TypeForm, TypeIs

type HeaderMap = Mapping[str, str]
type Transform[InT, OutT] = Callable[[InT], OutT]

TenantId = NewType("TenantId", str)
DocumentId = NewType("DocumentId", str)
PortNumber = NewType("PortNumber", int)


class Identifiable(Protocol):
    """Read-only @property preserves covariance; bare attribute would be invariant."""

    @property
    def slug(self) -> str: ...


class ReadStore[EntityT: Identifiable, KeyT](Protocol):
    """PEP 695 generic Protocol; EntityT is automatically inferred covariant."""

    def get(self, key: KeyT) -> EntityT | None: ...
    def list_all(self) -> tuple[EntityT, ...]: ...


class ProgressReporter(Protocol):
    """Callback Protocol supporting named keyword parameters."""

    def __call__(self, completed: int, total: int, *, phase: str = "run") -> None: ...


class SpanMeta(TypedDict):
    """PEP 705 ReadOnly TypedDict enables covariant subtyping without mutation."""

    trace_id: ReadOnly[str]
    sampled: ReadOnly[bool]
    parent_id: NotRequired[ReadOnly[str]]


class RequestOptions(TypedDict, total=False):
    timeout_s: ReadOnly[float]
    retries: ReadOnly[int]


def index_by_slug[EntityT: Identifiable](
    items: Sequence[EntityT],
) -> Mapping[str, EntityT]:
    return MappingProxyType({item.slug: item for item in items})


def is_str_list(value: object) -> TypeIs[list[str]]:
    """Zero-ignore PEP 742 TypeIs narrowing both if and else branches."""
    if not isinstance(value, list):
        return False
    items = cast(list[object], value)
    return all(isinstance(item, str) for item in items)


def prepend[HeadT, *TailTs](
    head: HeadT, tail: tuple[*TailTs]
) -> tuple[HeadT, *TailTs]:
    """PEP 646 + PEP 695 variadic tuple helper."""
    return (head, *tail)


def fetch_resource(url: str, **opts: Unpack[RequestOptions]) -> tuple[str, float]:
    """PEP 692 typed **kwargs forwarding with zero Any."""
    timeout = opts.get("timeout_s", 5.0)
    return (url, timeout)


def build_static_query(
    sql: LiteralString, params: Sequence[object]
) -> tuple[str, tuple[object, ...]]:
    """PEP 675 LiteralString compile-time barrier against dynamic interpolation."""
    return (sql, tuple(params))


def describe_type_form[T](form: TypeForm[T]) -> str:
    """PEP 747 TypeForm[T] accepts union aliases, Annotated, and Literal forms."""
    return repr(form)


def with_audit[**P, R](fn: Callable[P, R]) -> Callable[P, tuple[R, str]]:
    """PEP 695 ParamSpec preserving parameter names and keyword-only rules."""

    @functools.wraps(fn)
    def wrapper(*args: P.args, **kwargs: P.kwargs) -> tuple[R, str]:
        return fn(*args, **kwargs), fn.__name__

    return wrapper


def bind_tenant[TenantT, **P, R](
    tenant: TenantT,
    fn: Callable[Concatenate[TenantT, P], Awaitable[R]],
) -> Callable[P, Awaitable[R]]:
    """PEP 695 Concatenate removing the leading parameter from an async callable."""

    @functools.wraps(fn)
    async def bound(*args: P.args, **kwargs: P.kwargs) -> R:
        return await fn(tenant, *args, **kwargs)

    return bound


@overload
def encode_record(data: Mapping[str, str], *, as_bytes: Literal[True]) -> bytes: ...
@overload
def encode_record(
    data: Mapping[str, str], *, as_bytes: Literal[False] = False
) -> str: ...


def encode_record(data: Mapping[str, str], *, as_bytes: bool = False) -> str | bytes:
    rendered = json.dumps(dict(data), sort_keys=True)
    if as_bytes:
        return rendered.encode("utf-8")
    return rendered


@contextmanager
def open_scope(label: str) -> Generator[str, None, None]:
    """3-arg Generator[T, None, None] keeps Python 3.12 and 3.13+ parity."""
    yield label


def parse_safe_newtype[N: str](constructor: Callable[[str], N], raw: str) -> N:
    cleaned = raw.strip()
    if not cleaned or any(ch.isspace() for ch in cleaned):
        raise ValueError("invalid_identifier")
    return constructor(cleaned)


def parse_port(raw: object) -> PortNumber:
    if isinstance(raw, bool) or not isinstance(raw, int):
        raise TypeError("expected_int_port")
    if not (1 <= raw <= 65535):
        raise ValueError("port_out_of_range")
    return PortNumber(raw)


@final
class Unverified:
    """Phantom marker: unauthenticated session."""


@final
class Verified:
    """Phantom marker: authenticated session."""


_SESSION_MINT_TOKEN: Final[object] = object()


@final
class SessionHandle[State]:
    """Unforgeable phantom handle combining compile-time State with _MINT_TOKEN."""

    __slots__ = ("_fingerprint", "_tenant_id")

    def __init__(
        self,
        tenant_id: TenantId,
        fingerprint: str,
        *,
        _token: object,
    ) -> None:
        if _token is not _SESSION_MINT_TOKEN:
            raise TypeError("Construct SessionHandle via mint_unverified()")
        self._tenant_id = tenant_id
        self._fingerprint = fingerprint

    @property
    def tenant_id(self) -> TenantId:
        return self._tenant_id

    @property
    def fingerprint(self) -> str:
        return self._fingerprint

    @classmethod
    def mint_unverified(
        cls, tenant_id: TenantId, fingerprint: str
    ) -> SessionHandle[Unverified]:
        return SessionHandle[Unverified](
            tenant_id, fingerprint, _token=_SESSION_MINT_TOKEN
        )

    def with_verified_witness(self, *, proof_ok: bool) -> SessionHandle[Verified]:
        if not proof_ok:
            raise ValueError("verification_failed")
        return SessionHandle[Verified](
            self._tenant_id, self._fingerprint, _token=_SESSION_MINT_TOKEN
        )


def read_tenant_doc(session: SessionHandle[Verified], doc_id: DocumentId) -> str:
    return f"{session.tenant_id}:{doc_id}"


type Mode = Literal["fast", "strict"]


def fail_closed(reason: str) -> Never:
    """Bottom-type Never helper guaranteed not to return normally."""
    raise RuntimeError(reason)


def select_budget(mode: Mode, *, allow_override: bool) -> int:
    """Guard-safe exhaustiveness: enumerate unguarded variants before assert_never."""
    match mode:
        case "fast" if allow_override:
            return 10
        case "fast":
            return 25
        case "strict":
            return 100
    assert_never(mode)


@dataclass(frozen=True, slots=True, kw_only=True)
class TaggedItem:
    slug: str

    def renamed(self, slug: str) -> Self:
        return type(self)(slug=slug)


def verify_static_contracts() -> tuple[bytes, str, tuple[int, str, bool]]:
    """Positive typing.assert_type checks with explicit bindings (no unused result)."""
    raw_bytes = encode_record({"k": "v"}, as_bytes=True)
    checked_bytes = assert_type(raw_bytes, bytes)
    raw_str = encode_record({"k": "v"})
    checked_str = assert_type(raw_str, str)
    checked_tuple = assert_type(prepend(1, ("a", True)), tuple[int, str, bool])
    return (checked_bytes, checked_str, checked_tuple)
