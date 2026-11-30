---
name: py-errors
description: "Designs Python 3-lane failure and exception handling architectures with Result Ok/Err, Option/Either, DomainError ADTs, and public_validation_errors. Use when modeling railway pipelines, OkEnvelope/ErrEnvelope, ValidationError HTTP 422 redaction without leaking SecretStr or extra keys, json.dumps ctx errors, ValueError StrEnum parsing, CancelledError and BaseException latches, ExceptionGroup except*, raise from chaining, add_note, ReasonCode, IntEnum exit codes, or partial BatchResult containers. Do not use for Typer CLI exits (py-cli), FastAPI handlers (py-fastapi), or TaskGroup retries (py-concurrency)."
license: "Apache-2.0 AND MIT"
compatibility: "Requires Python 3.12+. Optional pydantic>=2.12 for public_validation_errors and envelopes, rpds-py for Tier-2 maps, and expression>=6.0 for Tier-2 Option/NullableOption/Either pipelines."
metadata:
  owner: artagon
  version: "3.0.0"
---

# Python 3-Lane Error Algebra & Safe Validation Projection

Skill marker: `artagon-python/py-errors/v3`.

Partition every failure in Python `3.12`–`3.14+` across three strict lanes — expected
railway `Result[T, E]` / `Option[T]` values, structured `DomainError` ADTs and boundary
exceptions (`OkEnvelope[T]` / `ErrEnvelope`), and unswallowable `BaseException`
cancellation/fatal latches — while sanitizing Pydantic `ValidationError` payloads via the
single canonical schema-walking `public_validation_errors` projection.

## Reference & Asset Router

Load only the reference matching the active failure boundary:

| Need | Resource |
| --- | --- |
| Tier 0/1 railway `Ok`/`Err` (`.map`/`.and_then`/`.map_err`/`collect_results`), applicative `collect_all`, Tier-2 `Expression` (`Option`, `NullableOption` `T \| null` wire bridge, `Either`), closed `DomainError` ADTs, `OkEnvelope`/`ErrEnvelope`, PEP 678 `add_note`, PEP 654 `except*` | [railway result, option, and envelopes](references/railway-result-and-option.md) |
| Canonical schema-walking `public_validation_errors` (`AliasPath`, union tags, sequence-only `int` indices), value/str-key/int-key canary test, `FatalInvariantError` + frozen `BatchResult`, normative HTTP status table | [validation error projection and batch results](references/validation-error-projection.md) |
| Complete dual-checker (`mypy --strict` + Tier-3 `basedpyright`) reference module | [error_algebra_core.py](assets/error_algebra_core.py) |
| Per-skill Python `ast-grep` rule pack (`5` `err-*` rules) | [ast-grep config](assets/ast-grep/sgconfig.yml) |

Route adjacent concerns to their sole owner in plain text:
- Rendering `OkEnvelope`/`ErrEnvelope` to `stdout`, `typer.Exit`, and `EX_UNAVAILABLE = 69`: `py-cli`.
- FastAPI `app.exception_handler` registration and RFC 9457 `ProblemDetails` routes: `py-fastapi`.
- `asyncio.TaskGroup` fan-out mechanics, retries, and circuit breakers: `py-concurrency`.
- `RedactedStr`, `SealedSecret`, and `SecretVault` ownership (consumed by `ErrEnvelope`): `py-security`.
- General `match`/`assert_never` exhaustiveness rules and guarded-`case` caveats: `py-type-design`.
- Pydantic v2 `FrozenModel`, `PersistentMap`, and custom-validator static reason rules: `py-pydantic-adts`.

## 1. The Three-Lane Failure Algebra

Never mix expected control-flow rejections, recoverable operational exceptions, and fatal
cancellation signals inside one `try / except Exception:` handler:

| Lane | Representation | Use When | Mandatory Rule |
| --- | --- | --- | --- |
| **Lane 1: Expected Domain Branching** | Frozen slotted `Ok[T] \| Err[E]` (Tier 0/1) or `expression` `Result`/`Option`/`Either` (Tier 2) | Parser rejections, validation rules, partial-failure pipelines, absence vs sentinel values | Unpack `case Err(error=err):` then nested `match err:` + `assert_never(err)` (`err-no-flat-err-literal-match`) |
| **Lane 2: Recoverable Boundary Errors** | Closed discriminated `DomainError` ADT + `OkEnvelope[T]`/`ErrEnvelope` **or** boundary `DomainError(Exception)` | Missing required entities, policy denial, upstream I/O failures (`raise ... from exc`, PEP 678 `add_note`, PEP 654 `except*`) | Never call `sys.exit()`, `typer.Exit()`, or `HTTPException()` inside `domain/` or `ports/`; map once at shell edges |
| **Lane 3: Cancellation & Fatal Latches** | `BaseException` (`asyncio.CancelledError`, `KeyboardInterrupt`, `SystemExit`, `FatalInvariantError(BaseException)`) | Task cancellation, process teardown, broken security/isolation invariants | **Golden rule:** never swallow `BaseException` or `CancelledError`; run cleanup and immediately bare `raise` |

Distinguish optional queries from required lookups: `find_user(id) -> User | None` (or
`Option[User]`) when absence is normal; `get_user(id) -> Result[User, NotFoundError]` (or
raising `DomainError`) when absence is an error.

```python antipattern rule=err-no-swallowed-base-exception
try:
    await work()
except asyncio.CancelledError:
    return None
```

```python antipattern rule=err-no-exit-or-http-exception-in-core
sys.exit(2)
```

## 2. Lane 1: Railway `Result[T, E]`, Applicative Accumulation & Nested `Err`

Model expected failures with frozen slotted `Ok[T]` / `Err[E]` supporting `.map()`,
`.and_then()`, `.map_err()`, `.unwrap_or()`, fail-fast `collect_results()`, and
applicative `collect_all()` (accumulating **every** error for batch/config validation).
Unpack `case Err(error=err):` before matching inner literals — flat `case Err(error="...")`
defeats exhaustiveness narrowing in `mypy` and `basedpyright`:

```python antipattern rule=err-no-flat-err-literal-match
match res:
    case Err(error="timeout"):
        return "retry"
```

```python recipe tier=1 requires=3.12
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal, assert_never


@dataclass(frozen=True, slots=True)
class Ok[T]:
    value: T

    def map[U](self, fn: Callable[[T], U]) -> Ok[U]:
        return Ok(fn(self.value))

    def and_then[U, E](self, fn: Callable[[T], Result[U, E]]) -> Result[U, E]:
        return fn(self.value)


@dataclass(frozen=True, slots=True)
class Err[E]:
    error: E

    def map[U](self, fn: Callable[[object], U]) -> Err[E]:
        del fn
        return self

    def and_then[U](self, fn: Callable[[object], Result[U, E]]) -> Err[E]:
        del fn
        return self


type Result[T, E] = Ok[T] | Err[E]
type RowIssue = Literal["missing_id", "negative_amount"]


def describe_row(res: Result[int, RowIssue]) -> str:
    match res:
        case Ok(value=cents):
            return f"ok:{cents}"
        case Err(error=issue):
            match issue:
                case "missing_id":
                    return "err:id"
                case "negative_amount":
                    return "err:amount"
            assert_never(issue)
    assert_never(res)
```

## 3. Lane 2: `DomainError`, `OkEnvelope`/`ErrEnvelope`, `raise ... from` & `add_note()`

- **Closed `DomainError` ADTs & Envelopes:** Define discriminated error ADTs (`Field(discriminator="kind")`) with exhaustive `assert_never` exit-code projection, and construct `OkEnvelope[T]` / `ErrEnvelope` consuming `RedactedStr` from `py-security` (rendered by `py-cli` / `py-fastapi`).
- **Exception Chaining & PEP 678 / PEP 654:** Always chain translated boundary exceptions (`raise new_err from exc` or `from None`), attach non-secret operational metadata via `err.add_note(...)`, and translate `ExceptionGroup` leaves with `except*` without swallowing `CancelledError`.

```python antipattern rule=err-no-unchained-raise-in-except
try:
    fetch()
except TimeoutError as exc:
    err = UpstreamError("timeout")
    err.add_note("attempt=1")
    raise err
```

## 4. Canonical `public_validation_errors` & Enforced `ast-grep` Rules (`5` Rules)

Never pass `exc.errors()` directly to `json.dumps(...)` (`TypeError` on `ctx["error"]`),
never call `exc.json(...)` without `include_input=False, include_context=False`, and never
emit unfiltered `loc` segments (echoes rejected `extra="forbid"` names and dynamic `str`
or `int` mapping keys!). Project every public `ValidationError` through
`public_validation_errors(exc, *schemas)` in [validation error projection and batch results](references/validation-error-projection.md).

```python antipattern rule=err-no-unsafe-validation-error-dump
body = json.dumps(exc.errors())
```

Run `ast-grep scan --config assets/ast-grep/sgconfig.yml src/` to enforce all `5` rules:
`err-no-unsafe-validation-error-dump`, `err-no-swallowed-base-exception`,
`err-no-unchained-raise-in-except`, `err-no-flat-err-literal-match`, and
`err-no-exit-or-http-exception-in-core` (`**/domain/**`, `**/ports/**`).

## Harmless invocation

Example: `py-errors audit error handling in src/my_pkg/`.

Inspect target `.py` files read-only against the five `err-*` rules, 3-lane boundaries,
`BaseException`/`CancelledError` re-raise safety, `OkEnvelope`/`ErrEnvelope` redaction
types, and `ValidationError` projection without modifying files. Report `mutations=none`.

## Output contract

Return these items when designing or auditing Python error handling:
- Failure-lane assignment per failure mode (`Result`/`Option`/`Either`, `DomainError` ADT/exception + `OkEnvelope`/`ErrEnvelope`, or `BaseException` latch).
- Confirmation that `public_validation_errors` walks declared schemas (with value, string-key, integer-key, and `AliasPath` canary coverage) and consumes `RedactedStr` from `py-security`.
- Verification results (`ruff`, `radon cc -n C`, `mypy --strict`, `basedpyright`, `ast-grep`, and unit/canary tests), marking unrun checks `not checked`.
