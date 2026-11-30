---
name: py-type-design
description: "Designs Python static types with PEP 695 generics, Protocol variance, TypeIs, LiteralString, TypeForm, and assert_never. Use when typing TypedDict ReadOnly, TypeVarTuple, ParamSpec, Unpack, NewType, @override, Generator, Iterator, annotationlib, phantom states, _MINT_TOKEN, assert_type, get_type_hints, or mypy, basedpyright, ty, and pyrefly parity. Do not use for Pydantic models (py-pydantic-adts), FCIS layers (py-functional-arch), or refactoring and upgrades (py-craft-refactor)."
license: "Apache-2.0 AND MIT"
compatibility: "Requires Python 3.12+ (3.13/3.14 features noted inline; typing_extensions>=4.13 for 3.12 backports and TypeForm). Dual-checked with mypy>=2.2 and basedpyright>=1.39."
metadata:
  owner: artagon
  version: "3.0.0"
---

# Python 3.12–3.14 Static Type Design

Skill marker: `artagon-python/py-type-design/v3`.

Encode variance, narrow behavioral contracts, compile-time state transitions, unforgeable
capability witnesses, and union exhaustiveness directly in Python `3.12`–`3.14+` static
types so invalid states fail under **both** `mypy>=2.2 --strict` and
`basedpyright>=1.39 strict` with **zero explicit `Any`** and **zero `# type: ignore` /
`# pyright: ignore` in `src/`**.

## Reference & Asset Router

Load only the reference matching the active typing problem:

| Need | Resource |
| --- | --- |
| PEP 695 generics/aliases/auto-variance, PEP 646 `TypeVarTuple` `[*Ts]`, `ParamSpec`/`Concatenate`, PEP 692 `Unpack[TypedDict]`, `@overload` + `Literal`, container variance | [generics, aliases, and variance](references/generics-aliases-and-variance.md) |
| PEP 696–749 matrix (`@override`, `@deprecated`, `ReadOnly` + PEP 728 caveat, `TypeIs` vs `TypeGuard`, `LiteralString` `mypy 2.4.1` caveat, `TypeForm`, `3.14+` `annotationlib`), `assert_type`, checker parity (`mypy`/`basedpyright`/`ty`/`pyrefly`) | [PEPs and checker parity](references/peps-and-checker-parity.md) |
| `Protocol` attribute-invariance vs `@property` covariance, banning `@runtime_checkable`, `_MINT_TOKEN` capability witnesses, phantom type-states, `NewType`, `Never` + guarded-`case` trap | [protocols, phantoms, and witnesses](references/protocols-phantoms-and-witnesses.md) |
| Complete dual-checker (`mypy --strict` + Tier-3 `basedpyright`) reference module | [type_design_patterns.py](assets/type_design_patterns.py) |
| Per-skill Python `ast-grep` rule pack (`5` `types-*` rules) | [ast-grep config](assets/ast-grep/sgconfig.yml) |

Route adjacent concerns to their sole owner in plain text:
- Closed frozen Pydantic v2 ADTs, `FrozenModel`, `PersistentMap`/`PersistentSet`, and JSON Schema: `py-pydantic-adts`.
- FCIS architecture, `AppContext`, Effect port layouts, and structural fakes: `py-functional-arch`.
- 3-lane failure algebra (`Ok`/`Err` `Result`, `Option`/`Either`, `DomainError`, `OkEnvelope`/`ErrEnvelope`): `py-errors`.
- `SealedSecret`, `SecretUnsealKey`, `RedactedStr`, and PEP 750 `t-strings` security sinks: `py-security`.
- `[tool.mypy]`, `[tool.basedpyright]`, and advisory `[tool.ty]` `pyproject.toml` blocks: `py-quality-gates`.
- `@pytest.mark.typing` batched dual-checker negative test suites: `py-testing`.
- Legacy codebase strictness migration and `3.12`–`3.14` upgrades: `py-craft-refactor`.

## 1. PEP 695 Generics, Variance & `from __future__` Transition Policy

Replace legacy `TypeVar`, `ParamSpec`, `TypeVarTuple`, `Generic[...]`, and `: TypeAlias =`
with PEP 695 inline type parameters (`[T]`, `[T: Bound]`, `[**P, R]`, `[*Ts]`) and `type`
statements. PEP 695 infers variance automatically and evaluates recursive aliases lazily.

- **Boundary variance rule:** Accept read-only `collections.abc` interfaces (`Sequence[T]`, `Mapping[K, V]`, `AbstractSet[T]`) on inputs; return immutable concrete types (`tuple[T, ...]`, `frozenset[T]`, `MappingProxyType`-backed `Mapping[K, V]`, or `PersistentMap`).
- **Zero explicit `Any`:** Type untrusted values as `object` (or `Mapping[str, object]`) and narrow with PEP 742 `TypeIs[T]` or parse via `py-pydantic-adts`.
- **`from __future__ import annotations` policy (PEP 563 vs PEP 649/749):**
  - Keep `from __future__ import annotations` on packages targeting Python **`3.12`–`3.13`** (PEP 563 eager stringification).
  - On packages with `requires-python = ">=3.14"`, transition off PEP 563 to native PEP 649/749 deferred `__annotate__` functions and inspect annotations via stdlib `annotationlib.get_annotations(..., format=Format.VALUE | Format.FORWARDREF | Format.STRING)`.

```python antipattern rule=types-no-legacy-typevar-or-typealias
T = TypeVar("T")
```

```python antipattern rule=types-dataclass-requires-slots
@dataclass(frozen=True)
class UnslottedValue:
    slug: str
```

## 2. Modern Typing PEPs (`675`, `692`, `696`, `698`, `702`, `705`, `742`, `747`, `749`)

| PEP | Construct | Floor | Critical Caveat / Rule |
| --- | --- | --- | --- |
| **675** | `LiteralString` | `3.11+` | **`mypy 2.4.1` caveat:** `mypy 2.4.1` still allows dynamic `str` into `LiteralString`; enforce with **`basedpyright`** + `ast-grep`! |
| **646 / 695** | `[*Ts]` (`TypeVarTuple`) | `3.12+` | Type heterogeneous `tuple[*Ts]` pipelines without `Any`. |
| **692** | `Unpack[TypedDict]` | `3.12+` | Type `**kwargs` wrappers cleanly with `ReadOnly` keys. |
| **696** | Type parameter defaults (`[T, E = Err]`) | `3.13+` (`typing_extensions` on `3.12`) | Keep 3-arg `Generator[T, None, None]` on `@contextmanager` when supporting `3.12`. |
| **698 / 702** | `@override` / `@deprecated` | `3.12` / `3.13` | Mark base overrides with `@override`; emit static warnings with `@deprecated`. |
| **705 / 728** | `ReadOnly[T]` (`TypedDict`) | `3.13+` (`typing_extensions` on `3.12`) | **PEP 728 caveat:** Do not require `closed=True`/`extra_items=` on `3.12`–`3.14` dual-checker repos (`3.15` stdlib; `mypy` mismatch). |
| **742** | `TypeIs[T]` vs `TypeGuard[T]` | `3.13+` (`typing_extensions` on `3.12`) | Prefer `TypeIs` for sound bidirectional narrowing; bind `cast(list[object], val)` for zero-ignore `basedpyright`. |
| **747** | `TypeForm[T]` | `typing_extensions>=4.13`, `mypy>=2.2`, `3.15` stdlib | Eliminates `Any` on generic runtime schema/parser helpers (`def parse[T](form: TypeForm[T], ...)`). |
| **649 / 749** | `annotationlib` | `3.14+` | Native lazy `__annotate__` evaluation (`Format.VALUE`, `Format.FORWARDREF`, `Format.STRING`). |

## 3. `Protocol` Variance, `_MINT_TOKEN` Witnesses, `Never` & `assert_type`

- **Protocol attribute invariance vs `@property` covariance:** Declaring `slug: str` on a `Protocol` implies both getter and setter, making a generic `HasItem[T]` protocol with bare `item: T` **invariant** and rejecting frozen dataclasses in strict mode! Always declare read-only protocol attributes with `@property def item(self) -> T: ...`.
- **Ban `@runtime_checkable` on behavioral contracts:** `isinstance(obj, Proto)` performs `hasattr`-only checks, allowing `async def close()` to pass a sync `def close() -> None` contract.
- **Unforgeable `_MINT_TOKEN` + phantom states:** Phantom parameters (`SessionHandle[Verified]`) alone can be forged via direct construction; combine phantom state types with a module-private `_MINT_TOKEN: Final[object] = object()` keyword-only constructor guard.
- **`Never` / `assert_never` & guarded-`case` trap:** Never write catch-all `case _:` on closed unions/enums. A guarded branch (`case "fast" if flag:`) **never** narrows exhaustiveness — always provide the matching unguarded `case "fast":` branch before `assert_never(mode)`.
- **`typing.assert_type` under `reportUnusedCallResult = "error"`:** Always bind the returned value (`checked = assert_type(expr, Expected)`) instead of a bare statement.

```python recipe tier=1 requires=3.12
from __future__ import annotations

from typing import (
    Final,
    Literal,
    Never,
    NewType,
    Protocol,
    assert_never,
    assert_type,
    final,
)

TenantId = NewType("TenantId", str)


class Identifiable(Protocol):
    @property
    def slug(self) -> str: ...


@final
class Unverified:
    pass


@final
class Verified:
    pass


_MINT_TOKEN: Final[object] = object()


@final
class SessionHandle[State]:
    __slots__ = ("_tenant_id",)

    def __init__(self, tenant_id: TenantId, *, _token: object) -> None:
        if _token is not _MINT_TOKEN:
            raise TypeError("use_mint_classmethod")
        self._tenant_id = tenant_id

    @property
    def tenant_id(self) -> TenantId:
        return self._tenant_id

    @classmethod
    def mint_unverified(cls, tenant_id: TenantId) -> SessionHandle[Unverified]:
        return SessionHandle[Unverified](tenant_id, _token=_MINT_TOKEN)

    def verify(self) -> SessionHandle[Verified]:
        return SessionHandle[Verified](self._tenant_id, _token=_MINT_TOKEN)


def abort_invariant(reason: str) -> Never:
    raise RuntimeError(reason)


def route_mode(mode: Literal["fast", "strict"], *, override: bool) -> int:
    match mode:
        case "fast" if override:
            return 10
        case "fast":
            return 25
        case "strict":
            return 100
    assert_never(mode)


def check_positive_type() -> SessionHandle[Verified]:
    raw = SessionHandle.mint_unverified(TenantId("acme"))
    verified = raw.verify()
    checked = assert_type(verified, SessionHandle[Verified])
    return checked
```

### Enforced `ast-grep` Rules (`5` Rules)

Run `ast-grep scan --config assets/ast-grep/sgconfig.yml src/` to enforce:
`types-no-legacy-typevar-or-typealias`, `types-no-runtime-checkable-protocol`,
`types-dataclass-requires-slots`, `types-no-unguarded-wildcard-case` (`**/domain/**`),
and `types-prefer-typeis-over-typeguard`.

## Harmless invocation

Example: `py-type-design audit type annotations in src/my_pkg/`.

Inspect target `.py` files read-only against the five `types-*` rules, explicit `Any`
leaks, `# type: ignore` / `# pyright: ignore` suppressions, `Protocol` attribute
invariance, guarded-`case` exhaustiveness gaps, and `LiteralString` dual-checker coverage
without editing files. Report `mutations=none`.

## Output contract

Return these items when authoring or auditing Python static types:
- Target files, Python floor (`3.12+` vs `3.13+` vs `3.14+`), and PEPs applied (`695`, `646`, `675`, `692`, `696`, `698`, `702`, `705`, `742`, `747`, `749`).
- Confirmation of `0` explicit `Any`, `0` `# type: ignore`/`# pyright: ignore` in `src/`, and `py.typed` status.
- Verification results from `mypy --strict`, `basedpyright strict` (and optional advisory `ty`/`pyrefly`), and `ast-grep`, marking unrun checks `not checked`.
