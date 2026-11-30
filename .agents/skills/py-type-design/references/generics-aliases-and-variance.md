# Generics, Type Aliases, Variance, `ParamSpec`, `TypeVarTuple`, and `Unpack`

Strict-typed Python `3.12`–`3.14+` recipes (`mypy>=2.2 --strict` + `basedpyright>=1.39`
clean, zero `Any`) for PEP 695 inline generics, automatic variance, PEP 646 variadic
tuples (`[*Ts]`), `ParamSpec`/`Concatenate`, PEP 692 `Unpack[TypedDict]`, and `@overload`
with `Literal`. Full dual-checker module: `assets/type_design_patterns.py`.

## Contents

- [1. PEP 695 Inline Generics and Automatic Variance](#1-pep-695-inline-generics-and-automatic-variance)
- [2. `ParamSpec`, `Concatenate`, and Callback `Protocol`s](#2-paramspec-concatenate-and-callback-protocols)
- [3. PEP 646 Variadic `TypeVarTuple` (`[*Ts]`) and PEP 692 `Unpack[TypedDict]`](#3-pep-646-variadic-typevartuple-ts-and-pep-692-unpacktypeddict)
- [4. Literal-Dependent `@overload` Signatures](#4-literal-dependent-overload-signatures)

## 1. PEP 695 Inline Generics and Automatic Variance

Mutable containers (`list[T]`, `dict[K, V]`, `set[T]`) are **invariant** because mutating
a `list[Dog]` through a `list[Animal]` reference could append a `Cat`. Always widen
function inputs to read-only `collections.abc` abstractions and narrow outputs to
immutable concrete containers:

| Position | Avoid (Invariant / Mutable) | Prefer (Covariant / Immutable) |
| --- | --- | --- |
| Function input sequence | `list[Item]` | `Sequence[Item]` or `Iterable[Item]` |
| Function input mapping | `dict[str, Value]` | `Mapping[str, Value]` |
| Function input set | `set[Tag]` | `AbstractSet[Tag]` (`collections.abc.Set`) |
| Domain record field / return | `list[Item]`, `set[Tag]` | `tuple[Item, ...]`, `frozenset[Tag]` |
| Tier-0 stdlib read-only map | `dict[str, str]` | `Mapping[str, str]` backed by `MappingProxyType` |

PEP 695 `[T]` infers variance automatically from how `T` appears in every method:
- Output-only (`def next_item(self) -> T: ...`) -> **covariant** in `T`.
- Input-only (`def send(self, item: T) -> None: ...`) -> **contravariant** in `T`.
- Both input and output (`def get(self) -> T: ...; def set(self, v: T) -> None: ...`) -> **invariant** in `T`.

Compose read and write capabilities via explicit `Protocol` intersection:

```python recipe tier=1 requires=3.12
from __future__ import annotations

from collections.abc import Mapping, Sequence
from types import MappingProxyType
from typing import Protocol


class Identifiable(Protocol):
    @property
    def slug(self) -> str: ...


class ReadStore[EntityT: Identifiable, KeyT](Protocol):
    """EntityT is automatically inferred covariant; KeyT is contravariant."""

    def get(self, key: KeyT) -> EntityT | None: ...
    def list_all(self) -> tuple[EntityT, ...]: ...


class WriteStore[EntityT: Identifiable](Protocol):
    def put(self, entity: EntityT) -> None: ...


class ReadWriteStore[EntityT: Identifiable, KeyT](
    ReadStore[EntityT, KeyT],
    WriteStore[EntityT],
    Protocol,
):
    """Intersection protocol combining covariant read and contravariant write."""


def index_by_slug[EntityT: Identifiable](
    items: Sequence[EntityT],
) -> Mapping[str, EntityT]:
    return MappingProxyType({item.slug: item for item in items})
```

## 2. `ParamSpec`, `Concatenate`, and Callback `Protocol`s

Use PEP 695 `[**P, R]` to preserve parameter names, defaults, and keyword-only rules across
sync and async decorators without `Any`. When a callable contract needs named optional
keyword arguments (which `Callable[[int, int], None]` cannot express), define a callback
`Protocol`:

```python recipe tier=1 requires=3.12
from __future__ import annotations

import functools
import time
from collections.abc import Awaitable, Callable
from typing import Concatenate, Protocol


def with_elapsed[**P, R](
    fn: Callable[P, R],
) -> Callable[P, tuple[R, float]]:
    @functools.wraps(fn)
    def wrapper(*args: P.args, **kwargs: P.kwargs) -> tuple[R, float]:
        start = time.perf_counter()
        result = fn(*args, **kwargs)
        return result, time.perf_counter() - start

    return wrapper


def bind_tenant[TenantT, **P, R](
    tenant: TenantT,
    fn: Callable[Concatenate[TenantT, P], Awaitable[R]],
) -> Callable[P, Awaitable[R]]:
    @functools.wraps(fn)
    async def bound(*args: P.args, **kwargs: P.kwargs) -> R:
        return await fn(tenant, *args, **kwargs)

    return bound


class ProgressReporter(Protocol):
    def __call__(self, completed: int, total: int, *, phase: str = "run") -> None: ...
```

## 3. PEP 646 Variadic `TypeVarTuple` (`[*Ts]`) and PEP 692 `Unpack[TypedDict]`

- **PEP 646 `[*Ts]`:** Preserves exact heterogeneous tuple shapes across prepend/append/row helpers without collapsing to `tuple[object, ...]`.
- **PEP 692 `Unpack[TypedDict]`:** Gives thin wrapper functions, HTTP/DB client factories, and forwarding decorators exact static keyword-argument checking instead of `**kwargs: Any` or untyped `**kwargs: object`.

```python recipe tier=1 requires=3.12
from __future__ import annotations

from typing import Unpack

from typing_extensions import ReadOnly, TypedDict  # stdlib typing on 3.13+


class RequestOptions(TypedDict, total=False):
    timeout_s: ReadOnly[float]
    retries: ReadOnly[int]
    follow_redirects: ReadOnly[bool]


def prepend[HeadT, *TailTs](
    head: HeadT,
    tail: tuple[*TailTs],
) -> tuple[HeadT, *TailTs]:
    return (head, *tail)


def append[*HeadTs, TailT](
    head: tuple[*HeadTs],
    tail: TailT,
) -> tuple[*HeadTs, TailT]:
    return (*head, tail)


def fetch_resource(url: str, **opts: Unpack[RequestOptions]) -> tuple[str, float, int]:
    timeout_s = opts.get("timeout_s", 5.0)
    retries = opts.get("retries", 2)
    return (url, timeout_s, retries)
```

## 4. Literal-Dependent `@overload` Signatures

When a function's return type depends on a `Literal` mode flag, place narrow `@overload`
stubs above one concrete implementation. Prefer two separate functions (`encode_text` /
`encode_bytes`) whenever callers do not pass a dynamic boolean flag.

```python recipe tier=1 requires=3.12
from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Literal, overload


@overload
def encode_payload(data: Mapping[str, str], *, as_bytes: Literal[True]) -> bytes: ...
@overload
def encode_payload(
    data: Mapping[str, str], *, as_bytes: Literal[False] = False
) -> str: ...


def encode_payload(data: Mapping[str, str], *, as_bytes: bool = False) -> str | bytes:
    rendered = json.dumps(dict(data), sort_keys=True)
    if as_bytes:
        return rendered.encode("utf-8")
    return rendered
```
