# Modern Typing PEPs (675–749), `assert_type`, and Checker Parity

Authoritative guidance for Python `3.12`–`3.14+` typing PEPs (`LiteralString`, PEP 696
defaults, `@override`, `@deprecated`, `ReadOnly` + PEP 728 caveat, `TypeIs` vs
`TypeGuard`, `TypeForm`, PEP 649/749 `annotationlib`), positive `typing.assert_type`
contracts, and `mypy>=2.2` / `basedpyright>=1.39` / advisory `ty` & `pyrefly` parity.

## Contents

- [1. `TypeIs` vs `TypeGuard` Soundness and Zero-Ignore Narrowing](#1-typeis-vs-typeguard-soundness-and-zero-ignore-narrowing)
- [2. PEP 675 `LiteralString` (`mypy 2.4.1` Caveat) and PEP 747 `TypeForm`](#2-pep-675-literalstring-mypy-241-caveat-and-pep-747-typeform)
- [3. PEP 696 Defaults, `ReadOnly`, PEP 728 Caveat, and `3.14+` `annotationlib`](#3-pep-696-defaults-readonly-pep-728-caveat-and-314-annotationlib)
- [4. `typing.assert_type` and Checker Parity Matrix](#4-typingassert_type-and-checker-parity-matrix)

## 1. `TypeIs` vs `TypeGuard` Soundness and Zero-Ignore Narrowing

Prefer PEP 742 `TypeIs[T]` over `TypeGuard[T]` whenever the predicate returns `True` if
and only if the value is an instance of `T`:

| Property | `TypeIs[T]` (PEP 742) | `TypeGuard[T]` (PEP 647) |
| --- | --- | --- |
| Narrows `if` branch | Yes (intersection with `T`) | Yes (replaces with `T`, even unsoundly) |
| Narrows `else` branch | **Yes** (subtracts `T` from union) | **No** (leaves input unnarrowed) |
| Validates `T` consistent with input | **Yes** (rejects impossible narrowing statically) | No (allows returning `TypeGuard[int]` on `str`) |
| Python floor | `3.13+` stdlib (`typing_extensions>=4.12` on `3.12`) | `3.10+` stdlib |

```python antipattern rule=types-prefer-typeis-over-typeguard
def is_str_list(val: object) -> TypeGuard[list[str]]:
    return isinstance(val, list) and all(isinstance(x, str) for x in val)
```

Under `basedpyright strict`, `isinstance(val, list)` widens `val` to `list[Unknown]`. Bind
`items = cast(list[object], val)` before iterating so **both** `mypy --strict` and
`basedpyright strict` pass with zero `# type: ignore` or `# pyright: ignore`:

```python recipe tier=1 requires=3.12
from __future__ import annotations

from typing import cast

from typing_extensions import TypeIs  # stdlib typing on 3.13+


def is_str_list(value: object) -> TypeIs[list[str]]:
    if not isinstance(value, list):
        return False
    items = cast(list[object], value)
    return all(isinstance(item, str) for item in items)
```

## 2. PEP 675 `LiteralString` (`mypy 2.4.1` Caveat) and PEP 747 `TypeForm`

- **PEP 675 `LiteralString` (`3.11+` stdlib):** Restricts a parameter to compile-time string literals (and compositions of `LiteralString`s), blocking dynamic `str` or f-string injection at zero runtime cost for SQL queries, `static_redacted_literal` (`py-security`), and structured log event slugs (`py-observability`).
  - **Empirical `mypy 2.4.1` Caveat:** Live verification against `mypy 2.4.1 --strict` shows `mypy` does **not** yet reject dynamic `str` variables, f-strings, or `"SELECT " + user_input` passed to a `LiteralString` parameter, whereas **`basedpyright 1.40.2` catches all three (`reportArgumentType`)**. Always enforce `LiteralString` boundaries via **`basedpyright strict` + `ast-grep`** (never `mypy` alone!).
- **PEP 747 `TypeForm[T]` (`typing_extensions>=4.13`, `mypy>=2.2`, Python `3.15` stdlib):** Replaces `target_type: Any` on generic schema, parser, and validator helpers that accept PEP 695 unions (`int | str`), `Annotated[...]`, or `Literal[...]` (which `type[T]` rejects because unions are not `type` instances).

```python recipe tier=1 requires=3.12
from __future__ import annotations

from collections.abc import Sequence
from typing import LiteralString

from typing_extensions import TypeForm


def build_parameterized_sql(
    query: LiteralString,
    params: Sequence[object],
) -> tuple[str, tuple[object, ...]]:
    """Compile-time barrier verified by basedpyright strict (+ ast-grep)."""
    return (query, tuple(params))


def describe_type_form[T](form: TypeForm[T]) -> str:
    """Accepts union aliases, Annotated, and Literal without Any."""
    return repr(form)
```

## 3. PEP 696 Defaults, `ReadOnly`, PEP 728 Caveat, and `3.14+` `annotationlib`

- **PEP 696 `TypeVar` defaults (`3.13+` inline `[T, E = DomainError]`):**
  - On Python `3.13+`, write inline defaults (`class Repo[T, E = str]: ...`) and 1-arg `Generator[T]`.
  - When supporting Python `3.12+`, annotate `@contextmanager` as `-> Generator[T, None, None]` (1-arg `Generator[T]` fails runtime `get_type_hints()` on `3.12`, and `Iterator[T]` triggers `basedpyright` `reportDeprecated`).
- **PEP 705 `ReadOnly` & PEP 728 Dual-Checker Caveat:**
  - Mark `TypedDict` fields `ReadOnly[T]` (`typing.ReadOnly` on `3.13+`, `typing_extensions` on `3.12`) so typed dicts stay immutable and subtype covariantly.
  - **PEP 728 caveat:** `typing.TypedDict(..., closed=True)` raises `TypeError` at runtime on Python `3.12`–`3.14` (stdlib `3.15+`), and `mypy` disagrees with `basedpyright` on `extra_items=` and `Mapping` assignability. Use frozen Pydantic models (`py-pydantic-adts`) when unknown keys must fail closed on `3.12`–`3.14`.
- **PEP 698 `@override` & PEP 702 `@deprecated`:** Decorate subclass overrides with `@override` (`typing` `3.12+`) and retiring APIs with `@deprecated("Use new_fn")` (`warnings.deprecated` `3.13+`, `typing_extensions.deprecated` on `3.12`).
- **PEP 649 / 749 `annotationlib` (`3.14+`) & `from __future__` Transition Policy:**
  - Packages supporting `3.12`–`3.13` MUST keep `from __future__ import annotations`.
  - Packages declaring `requires-python = ">=3.14"` can omit `from __future__ import annotations`, letting Python `3.14+` defer evaluation via compiler-generated `__annotate__` functions and inspecting annotations safely via `annotationlib`:

```python recipe tier=1 requires=3.14
import annotationlib
from collections.abc import Mapping


def inspect_forward_safe_annotations(target: object) -> Mapping[str, object]:
    """PEP 649/749 safe runtime inspection on Python 3.14+ without resolving cycles."""
    return annotationlib.get_annotations(
        target,
        format=annotationlib.Format.FORWARDREF,
    )
```

## 4. `typing.assert_type` and Checker Parity Matrix

Use `typing.assert_type(expr, ExpectedType)` (stdlib `3.11+`) to lock inferred generic,
`@overload`, and `TypeIs` types directly inside type-checked code. Under `basedpyright`
`reportUnusedCallResult = "error"`, always assign the result to a local binding (`checked = assert_type(...)`):

```python recipe tier=1 requires=3.12
from __future__ import annotations

from typing import assert_type


def lock_inferred_types(raw: object) -> str:
    if isinstance(raw, str):
        checked_str = assert_type(raw, str)
        return checked_str
    return "non-str"
```

Keep canonical `[tool.mypy]`, `[tool.basedpyright]`, and advisory `[tool.ty]` TOML blocks
in `py-quality-gates`, and batched negative typing suites (`@pytest.mark.typing`) in
`py-testing`.

| Capability | `mypy>=2.2 --strict` | `basedpyright>=1.39 strict` | `ty` / `pyrefly` (Advisory) |
| --- | --- | --- | --- |
| Primary CI gate role | Required (`pydantic.mypy` + `exhaustive-match`) | Required (`reportExplicitAny`, `reportUnusedCallResult`) | Separately versioned fast watch / advisory lane |
| PEP 695 generics & `type` | Full | Full | Full (verify pinned release notes) |
| PEP 675 `LiteralString` | Gap in `2.4.1` (accepts dynamic `str`) | Full enforcement | Check pinned release |
| PEP 747 `TypeForm[T]` | Supported (`>=2.2`, `typing_extensions>=4.13`) | Supported (`>=1.39`, `typing_extensions>=4.13`) | Experimental / advisory |
| PEP 728 `closed=True` | Incomplete / mismatch on `3.12`–`3.14` | Supported via `typing_extensions` | Advisory |
| `reportUnusedCallResult` | Not native | Enforced as error (bind `assert_type`) | Advisory |
