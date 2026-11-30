# Railway `Result`, `Option`/`NullableOption`, `Either`, and Envelopes

Strict-typed recipes (zero `Any`, `C90 <= 8`) for Tier 0/1 railway `Ok`/`Err` +
applicative error accumulation, Tier-2 `Expression` (`Option`, Draft 2020-12
`NullableOption`, `Either`), closed discriminated `DomainError` ADTs, sole-owned
`OkEnvelope[T]`/`ErrEnvelope` (consuming `RedactedStr` from `py-security`), and PEP 678 /
PEP 654 boundary translation. Canonical stdlib+Pydantic module: `assets/error_algebra_core.py`.

## Contents

- [1. Monadic Fail-Fast vs Applicative Multi-Error Accumulation](#1-monadic-fail-fast-vs-applicative-multi-error-accumulation)
- [2. Tier-2 `Expression`: `Option`, Draft 2020-12 `NullableOption`, and `Either`](#2-tier-2-expression-option-draft-2020-12-nullableoption-and-either)
- [3. Closed `DomainError` ADTs and `OkEnvelope[T]` / `ErrEnvelope`](#3-closed-domainerror-adts-and-okenvelopet--errenvelope)
- [4. Boundary `DomainError(Exception)`, PEP 678 `add_note()`, and PEP 654 `except*`](#4-boundary-domainerrorexception-pep-678-add_note-and-pep-654-except)

## 1. Monadic Fail-Fast vs Applicative Multi-Error Accumulation

Use **monadic fail-fast** (`.and_then()` / `collect_results()`) when step N+1 depends on
the value produced by step N. Use **applicative accumulation** (`collect_all()`) when
validating independent items (batch specs, multi-field configs) where callers need *every*
failure reported in one pass:

```python recipe tier=1 requires=3.12
from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class Ok[T]:
    value: T

    def map[U](self, fn: Callable[[T], U]) -> Ok[U]:
        return Ok(fn(self.value))

    def and_then[U, E](self, fn: Callable[[T], Result[U, E]]) -> Result[U, E]:
        return fn(self.value)

    def map_err[F](self, fn: Callable[[object], F]) -> Ok[T]:
        del fn
        return self

    def unwrap_or(self, default: T) -> T:
        del default
        return self.value


@dataclass(frozen=True, slots=True)
class Err[E]:
    error: E

    def map[U](self, fn: Callable[[object], U]) -> Err[E]:
        del fn
        return self

    def and_then[U](self, fn: Callable[[object], Result[U, E]]) -> Err[E]:
        del fn
        return self

    def map_err[F](self, fn: Callable[[E], F]) -> Err[F]:
        return Err(fn(self.error))

    def unwrap_or[T](self, default: T) -> T:
        return default


type Result[T, E] = Ok[T] | Err[E]


def collect_results[T, E](results: Sequence[Result[T, E]]) -> Result[tuple[T, ...], E]:
    """Fail-fast monadic sequence: aborts on the first Err."""
    values: list[T] = []
    for item in results:
        match item:
            case Ok(value=v):
                values.append(v)
            case Err() as err:
                return err
    return Ok(tuple(values))


def collect_all[T, E](
    results: Sequence[Result[T, E]],
) -> Result[tuple[T, ...], tuple[E, ...]]:
    """Applicative accumulation: collects every Err across independent checks."""
    values: list[T] = []
    errors: list[E] = []
    for item in results:
        match item:
            case Ok(value=v):
                values.append(v)
            case Err(error=e):
                errors.append(e)
    return Err(tuple(errors)) if errors else Ok(tuple(values))
```

## 2. Tier-2 `Expression`: `Option`, Draft 2020-12 `NullableOption`, and `Either`

In Tier-2 packages standardizing `expression>=6.0`:
- Use `Option[T]` (`Some(v)` / `NOTHING`) in Python domain logic to eliminate sentinel-string bugs (`""`, `"auto"`, `"default"`), bridged to Draft 2020-12 JSON `T | null` via `NullableOption[T]`.
- Use `@final @case` `Left[L]` / `Right[R]` (`Either[L, R]`) for symmetric non-error branching (such as `CachedHit | FreshFetch`) rather than abusing `Result[T, E]` when neither branch is a failure:

```python recipe tier=2 requires=3.12
from __future__ import annotations

from typing import Annotated, Literal, cast, final, get_args, get_origin

from expression import NOTHING, Nothing, Option, Some, TaggedUnion, case, tag
from pydantic import GetCoreSchemaHandler
from pydantic_core import CoreSchema, core_schema


@final
@case
class Left[L]:
    tag: Literal["left"] = tag()
    value: L


@final
@case
class Right[R]:
    tag: Literal["right"] = tag()
    value: R


type Either[L, R] = TaggedUnion[Left[L] | Right[R]]


def _extract_option_inner(source_type: object) -> object:
    cand = source_type
    if get_origin(cand) is Annotated:
        cand = cast(tuple[object, ...], get_args(cand))[0]
    for arm in cast(tuple[object, ...], get_args(cand)):
        if get_origin(arm) is not Some:
            continue
        if arm_args := cast(tuple[object, ...], get_args(arm)):
            return arm_args[0]
    raise TypeError("NullableOption requires Option[T]")


def _unwrap_python_option(val: object) -> object:
    if isinstance(val, Some):
        return cast(object, val.value)
    return None if isinstance(val, Nothing) else val


def _to_option(val: object) -> Option[object]:
    if val is None or isinstance(val, Nothing):
        return NOTHING
    return cast(Option[object], val) if isinstance(val, Some) else Some(val)


def _to_wire_nullable(opt: Option[object]) -> object:
    match opt:
        case Some(inner):
            return inner
        case _:
            return None


class _NullableOptionBridge:
    @classmethod
    def __get_pydantic_core_schema__(
        cls, source_type: object, handler: GetCoreSchemaHandler
    ) -> CoreSchema:
        inner = handler.generate_schema(_extract_option_inner(source_type))
        wire = core_schema.union_schema([inner, core_schema.none_schema()])
        py_pre = core_schema.no_info_before_validator_function(
            _unwrap_python_option, wire
        )
        json_sc = core_schema.no_info_after_validator_function(_to_option, wire)
        py_sc = core_schema.no_info_after_validator_function(_to_option, py_pre)
        ser = core_schema.plain_serializer_function_ser_schema(
            _to_wire_nullable, when_used="json"
        )
        return core_schema.json_or_python_schema(
            json_schema=json_sc, python_schema=py_sc, serialization=ser
        )


type NullableOption[T] = Annotated[Option[T], _NullableOptionBridge]
```

## 3. Closed `DomainError` ADTs and `OkEnvelope[T]` / `ErrEnvelope`

`py-errors` is the sole canonical owner of `OkEnvelope[T]` and `ErrEnvelope`, consuming
`RedactedStr` from `py-security` so raw unredacted strings cannot reach CLI stdout (`py-cli`)
or HTTP responses (`py-fastapi`):

```python recipe tier=2 requires=3.12
from __future__ import annotations

from enum import IntEnum, StrEnum
from typing import Annotated, Literal, assert_never

from my_pkg.security import RedactedStr  # Sole owner: py-security
from pydantic import BaseModel, ConfigDict, Field


class ExitCode(IntEnum):
    OK = 0
    OPERATIONAL = 1
    VALIDATION = 2
    POLICY = 3
    UNAVAILABLE = 69


type FailureExitCode = Literal[
    ExitCode.OPERATIONAL, ExitCode.VALIDATION, ExitCode.POLICY, ExitCode.UNAVAILABLE
]


class ReasonCode(StrEnum):
    VALIDATION_FAILED = "validation_failed"
    POLICY_VIOLATION = "policy_violation"


class _EnvelopeModel(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)


class ValidationFailureAdt(_EnvelopeModel):
    kind: Literal["validation_failed"] = "validation_failed"
    exit_code: Literal[ExitCode.VALIDATION] = ExitCode.VALIDATION
    reason_code: Literal[ReasonCode.VALIDATION_FAILED] = ReasonCode.VALIDATION_FAILED
    message: RedactedStr


class PolicyFailureAdt(_EnvelopeModel):
    kind: Literal["policy_violation"] = "policy_violation"
    exit_code: Literal[ExitCode.POLICY] = ExitCode.POLICY
    reason_code: Literal[ReasonCode.POLICY_VIOLATION] = ReasonCode.POLICY_VIOLATION
    message: RedactedStr


type DomainErrorAdt = Annotated[
    ValidationFailureAdt | PolicyFailureAdt, Field(discriminator="kind")
]


def project_exit_code(err: DomainErrorAdt) -> FailureExitCode:
    match err:
        case ValidationFailureAdt() | PolicyFailureAdt():
            return err.exit_code
    assert_never(err)


class OkEnvelope[T: BaseModel](_EnvelopeModel):
    schema_version: Literal["artagon-envelope/v1"] = "artagon-envelope/v1"
    ok: Literal[True] = True
    command: str
    exit_code: Literal[ExitCode.OK] = ExitCode.OK
    data: T


class ErrEnvelope(_EnvelopeModel):
    schema_version: Literal["artagon-envelope/v1"] = "artagon-envelope/v1"
    ok: Literal[False] = False
    command: str
    exit_code: FailureExitCode
    reason_code: ReasonCode
    error: RedactedStr
    redacted: Literal[True] = True

    @classmethod
    def from_error(cls, command: str, err: DomainErrorAdt) -> ErrEnvelope:
        return cls(
            command=command,
            exit_code=project_exit_code(err),
            reason_code=err.reason_code,
            error=err.message,
        )
```

## 4. Boundary `DomainError(Exception)`, PEP 678 `add_note()`, and PEP 654 `except*`

Use `DomainError(Exception)` for recoverable operational failures crossing adapter
boundaries, always chaining `raise err from exc` and adding non-secret operational notes
via PEP 678 `err.add_note(...)`. When translating `ExceptionGroup` fan-out failures (from
`asyncio.TaskGroup` in `py-concurrency`), catch only expected `Exception` subtrees with
`except*` so `BaseException` / `CancelledError` propagates immediately:

```python recipe tier=1 requires=3.12
from __future__ import annotations

from collections.abc import Mapping
from enum import IntEnum, StrEnum
from types import MappingProxyType


class ExitCode(IntEnum):
    OK = 0
    OPERATIONAL = 1
    VALIDATION = 2
    UNAVAILABLE = 69


class ReasonCode(StrEnum):
    INVALID_INPUT = "invalid_input"
    UPSTREAM_UNAVAILABLE = "upstream_unavailable"


class DomainError(Exception):
    def __init__(
        self,
        message: str,
        *,
        reason_code: ReasonCode,
        exit_code: ExitCode = ExitCode.OPERATIONAL,
        http_status: int = 500,
        details: Mapping[str, object] | None = None,
    ) -> None:
        super().__init__(message)
        if exit_code is ExitCode.OK:
            raise ValueError("DomainError exit_code cannot be ExitCode.OK (0)")
        self.reason_code = reason_code
        self.exit_code = exit_code
        self.http_status = http_status
        self.details: Mapping[str, object] = MappingProxyType(dict(details or {}))


def translate_group(eg: BaseExceptionGroup[Exception]) -> tuple[DomainError, ...]:
    out: list[DomainError] = []
    try:
        raise eg
    except* TimeoutError as t_grp:
        for t_exc in t_grp.exceptions:
            err = DomainError(
                "Upstream timed out",
                reason_code=ReasonCode.UPSTREAM_UNAVAILABLE,
                exit_code=ExitCode.UNAVAILABLE,
                http_status=503,
            )
            err.add_note(f"leaf={type(t_exc).__name__}")
            out.append(err)
    except* ValueError as v_grp:
        for v_exc in v_grp.exceptions:
            err = DomainError(
                "Malformed upstream record",
                reason_code=ReasonCode.INVALID_INPUT,
                exit_code=ExitCode.VALIDATION,
                http_status=400,
            )
            err.add_note(f"leaf={type(v_exc).__name__}")
            out.append(err)
    return tuple(out)
```
