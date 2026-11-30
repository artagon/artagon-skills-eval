# Protocols, Capability Witnesses, Phantom States, `NewType`, and `Never`

Strict-typed Python `3.12`–`3.14+` contracts for covariant `Protocol` attributes, banning
`@runtime_checkable`, unforgeable `_MINT_TOKEN` capability witnesses paired with phantom
type-states, nominal `NewType` smart constructors, and exhaustive `Never`/`assert_never`
dispatch (including the guarded-`case` trap).

## Contents

- [1. `Protocol` Attribute Invariance vs `@property` Covariance and `@runtime_checkable`](#1-protocol-attribute-invariance-vs-property-covariance-and-runtime_checkable)
- [2. Unforgeable `_MINT_TOKEN` Capability Witnesses and Phantom Type-States](#2-unforgeable-_mint_token-capability-witnesses-and-phantom-type-states)
- [3. Branded `NewType` Smart Constructors and Tier-0 `bool`-as-`int` Guards](#3-branded-newtype-smart-constructors-and-tier-0-bool-as-int-guards)
- [4. `Never`, `assert_never`, and the Guarded-`case` Exhaustiveness Trap](#4-never-assert_never-and-the-guarded-case-exhaustiveness-trap)

## 1. `Protocol` Attribute Invariance vs `@property` Covariance and `@runtime_checkable`

Two common `Protocol` mistakes silently break strict typing or runtime safety:

1. **Bare attribute declarations are invariant:** Writing `item: T` on a `Protocol` declares both a getter and a setter, making `T` **invariant** and rejecting `@dataclass(frozen=True, slots=True)` implementations under `mypy --strict` and `basedpyright strict` because frozen attributes are read-only! Always expose read-only protocol attributes via `@property`:

```python recipe tier=1 requires=3.12
from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol, Self


class HasEntity[T](Protocol):
    """Read-only @property makes T covariant and accepts frozen dataclasses."""

    @property
    def entity(self) -> T: ...


class Renamable(Protocol):
    def with_slug(self, slug: str) -> Self: ...


@dataclass(frozen=True, slots=True, kw_only=True)
class TaggedItem:
    slug: str

    def with_slug(self, slug: str) -> Self:
        return type(self)(slug=slug)


@dataclass(frozen=True, slots=True, kw_only=True)
class Envelope[T]:
    entity: T


def read_slug(box: HasEntity[TaggedItem]) -> str:
    return box.entity.slug
```

2. **Ban `@runtime_checkable` for behavioral contracts:** `isinstance(obj, Proto)` performs `hasattr`-only attribute presence checks — ignoring parameter signatures, return types, non-callable values (`obj.close = 42`), and sync-vs-async mismatches (`async def close()` passes a sync `def close() -> None` protocol!). Use static `Protocol` bounds for ports/DI (`py-functional-arch`), `@typing.type_check_only` for stub-only protocols, and PEP 742 `TypeIs` or Pydantic `TypeAdapter` for untrusted runtime objects.

```python antipattern rule=types-no-runtime-checkable-protocol
@runtime_checkable
class Closer(Protocol):
    def close(self) -> None: ...
```

## 2. Unforgeable `_MINT_TOKEN` Capability Witnesses and Phantom Type-States

A bare phantom wrapper (`SessionHandle[Verified](...)`) prevents accidental swaps between
`Unverified` and `Verified` variables, **but** any caller can still forge
`SessionHandle[Verified](tenant_id=..., ...)` directly at runtime! Close that gap by
combining compile-time phantom state parameters with a module-private `_MINT_TOKEN: Final[object] = object()` keyword-only constructor guard (note: `py-security` is the sole
owner of `SealedSecret` and `RedactedStr`; use `_MINT_TOKEN` here for domain witnesses
like `VerifiedSession` or `TxToken[State]`):

```python recipe tier=1 requires=3.12
from __future__ import annotations

from typing import Final, NewType, Protocol, final

TenantId = NewType("TenantId", str)
TxId = NewType("TxId", str)


@final
class Prepared:
    """Phantom marker: transaction prepared in write-ahead log."""


@final
class Committed:
    """Phantom marker: transaction durably committed."""


_TX_MINT_TOKEN: Final[object] = object()


@final
class TxToken[State]:
    """Unforgeable phantom token combining compile-time State with _MINT_TOKEN."""

    __slots__ = ("_tenant_id", "_tx_id")

    def __init__(self, tx_id: TxId, tenant_id: TenantId, *, _token: object) -> None:
        if _token is not _TX_MINT_TOKEN:
            raise TypeError("Construct TxToken exclusively through WalPort")
        self._tx_id = tx_id
        self._tenant_id = tenant_id

    @property
    def tx_id(self) -> TxId:
        return self._tx_id

    @property
    def tenant_id(self) -> TenantId:
        return self._tenant_id


class WalPort(Protocol):
    def prepare(self, tx_id: TxId, tenant_id: TenantId) -> TxToken[Prepared]: ...
    def commit(self, token: TxToken[Prepared]) -> TxToken[Committed]: ...


class InMemoryWal:
    """Structural implementation (never inherits from WalPort)."""

    def prepare(self, tx_id: TxId, tenant_id: TenantId) -> TxToken[Prepared]:
        return TxToken[Prepared](tx_id, tenant_id, _token=_TX_MINT_TOKEN)

    def commit(self, token: TxToken[Prepared]) -> TxToken[Committed]:
        return TxToken[Committed](
            token.tx_id, token.tenant_id, _token=_TX_MINT_TOKEN
        )
```

Passing `TxToken[Committed]` back into `wal.commit(...)` fails statically in both
`mypy --strict` and `basedpyright strict`, while direct `TxToken[Committed](..., _token=object())`
fails immediately at runtime with `TypeError`.

## 3. Branded `NewType` Smart Constructors and Tier-0 `bool`-as-`int` Guards

`typing.NewType` provides zero-allocation static nominal separation (`TenantId` != `TxId`)
with zero runtime validation. Pair `NewType` with a generic validated smart constructor
(and check `not isinstance(raw, bool)` in Tier-0 integer parsers because `bool` subclasses
`int` in Python):

```python recipe tier=1 requires=3.12
from __future__ import annotations

from collections.abc import Callable
from typing import NewType

PortNumber = NewType("PortNumber", int)
SlugId = NewType("SlugId", str)


def parse_port(raw: object) -> PortNumber:
    if isinstance(raw, bool) or not isinstance(raw, int):
        raise TypeError("expected_int_port")
    if not (1 <= raw <= 65535):
        raise ValueError("port_out_of_range")
    return PortNumber(raw)


def parse_safe_newtype[N: str](constructor: Callable[[str], N], raw: str) -> N:
    cleaned = raw.strip()
    if not cleaned or any(ch.isspace() for ch in cleaned):
        raise ValueError("invalid_identifier")
    return constructor(cleaned)
```

## 4. `Never`, `assert_never`, and the Guarded-`case` Exhaustiveness Trap

- **Bottom type `Never`:** Annotate helpers that always raise (`def fail_closed(msg: str) -> Never:`) and empty error channels (`Result[int, Never]`) with `Never`.
- **No catch-all `case _:` in `domain/`:** Unguarded `case _:` hides missing variants when a closed union or `StrEnum` grows.

```python antipattern rule=types-no-unguarded-wildcard-case
def bad_budget(mode: Mode) -> int:
    match mode:
        case "fast":
            return 10
        case _:
            return 100
```

- **Guarded-`case` trap:** Writing `case "fast" if allow_override:` does **not** subtract `"fast"` from the remaining union because the type checker cannot prove `allow_override` is `True`. Follow any guarded branch with an unguarded `case "fast":` branch so `assert_never(mode)` receives `Never`:

```python recipe tier=1 requires=3.12
from __future__ import annotations

from typing import Literal, assert_never

type CacheMode = Literal["bypass", "read_through", "write_back"]


def cache_ttl_seconds(mode: CacheMode, *, hot_tenant: bool) -> int:
    match mode:
        case "read_through" if hot_tenant:
            return 300
        case "read_through":
            return 60
        case "write_back":
            return 120
        case "bypass":
            return 0
    assert_never(mode)
```

For nested `Err(error=err)` exhaustiveness over `Result[T, E]`, see `py-errors`.
