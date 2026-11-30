"""Canonical 3-lane error algebra, envelopes, and public_validation_errors."""

from __future__ import annotations

import inspect
import re
import types
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from enum import Enum, IntEnum, StrEnum
from types import MappingProxyType
from typing import (
    Annotated,
    Final,
    Literal,
    Protocol,
    TypeAliasType,
    Union,
    assert_never,
    cast,
    get_args,
    get_origin,
)

from pydantic import (
    AliasChoices,
    AliasPath,
    BaseModel,
    ConfigDict,
    Field,
    GetCoreSchemaHandler,
    GetJsonSchemaHandler,
    ValidationError,
)
from pydantic.fields import FieldInfo
from pydantic.json_schema import JsonSchemaValue
from pydantic_core import CoreSchema, PydanticCustomError, core_schema

_HTTP_LOC_ROOTS: Final[frozenset[str]] = frozenset(
    {"body", "query", "path", "header", "cookie"}
)
_REDACTED_FALLBACK: Final[str] = "[REDACTED]"
_FALLBACK_AUTH_RE: Final[re.Pattern[str]] = re.compile(
    r"(?:Bearer|Basic)\s+\S+", re.IGNORECASE
)
_FALLBACK_PEM_RE: Final[re.Pattern[str]] = re.compile(
    "-----BEGIN " + r"(?:[A-Z0-9]+ )*PRIVATE KEY(?: BLOCK)?-----"
)
_FALLBACK_URL_USERINFO_RE: Final[re.Pattern[str]] = re.compile(
    r"(://[^/\s:@'\"\\]+:)([^/\s@'\"\\]+)(@)"
)


# --- Lane 1: Zero-dependency railway Result[T, E] & applicative accumulation ---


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
    """Fail-fast monadic sequence over Result[T, E]."""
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
    """Applicative validation accumulating every Err rather than failing fast."""
    values: list[T] = []
    errors: list[E] = []
    for item in results:
        match item:
            case Ok(value=v):
                values.append(v)
            case Err(error=e):
                errors.append(e)
    if errors:
        return Err(tuple(errors))
    return Ok(tuple(values))


type RowIssue = Literal["missing_id", "negative_amount"]


def describe_row(res: Result[int, RowIssue]) -> str:
    """Nested Err unpack guarantees exhaustive narrowing in mypy and basedpyright."""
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


# --- Lane 2: Closed DomainError ADT, envelopes, and DomainError(Exception) ---


class ExitCode(IntEnum):
    OK = 0
    OPERATIONAL = 1
    VALIDATION = 2
    POLICY = 3
    NOT_FOUND = 4
    UNAVAILABLE = 69


type FailureExitCode = Literal[
    ExitCode.OPERATIONAL,
    ExitCode.VALIDATION,
    ExitCode.POLICY,
    ExitCode.NOT_FOUND,
    ExitCode.UNAVAILABLE,
]


class ReasonCode(StrEnum):
    INVALID_INPUT = "invalid_input"
    VALIDATION_FAILED = "validation_failed"
    POLICY_VIOLATION = "policy_violation"
    RESOURCE_NOT_FOUND = "resource_not_found"
    RATE_LIMITED = "rate_limited"
    UPSTREAM_UNAVAILABLE = "upstream_unavailable"


class RedactedStrWitness(Protocol):
    """Asset-local structural port for py-security RedactedStr (use nominal import in packages)."""

    def encode(self, encoding: str = "utf-8", errors: str = "strict") -> bytes: ...

    @classmethod
    def __get_pydantic_core_schema__(
        cls,
        source_type: object,
        handler: GetCoreSchemaHandler,
        /,
    ) -> CoreSchema: ...


def _has_capability_new(cls: type[object]) -> bool:
    new_fn = cls.__dict__.get("__new__")
    if not callable(new_fn):
        return False
    try:
        params = inspect.signature(new_fn).parameters
    except (TypeError, ValueError):
        return False
    cap = params.get("_cap")
    return cap is not None and cap.kind is inspect.Parameter.KEYWORD_ONLY


def _is_redacted_str_witness(value: object) -> bool:
    if not isinstance(value, str) or type(value) is str or isinstance(value, Enum):
        return False
    cls = type(value)
    return (
        cls.__name__ == "RedactedStr"
        and cls.__dict__.get("__slots__") == ()
        and callable(getattr(cls, "__get_pydantic_core_schema__", None))
        and _has_capability_new(cls)
    )


def _validate_redacted_witness(value: object) -> RedactedStrWitness:
    if _is_redacted_str_witness(value):
        return cast(RedactedStrWitness, value)
    raise PydanticCustomError(
        "unredacted_error_message",
        "Expected a scrubbed RedactedStr witness from py-security, not an unscrubbed str",
    )


class _RedactedWitnessSchema:
    @classmethod
    def __get_pydantic_core_schema__(
        cls,
        _source_type: object,
        _handler: GetCoreSchemaHandler,
    ) -> CoreSchema:
        return core_schema.no_info_plain_validator_function(
            _validate_redacted_witness,
            serialization=core_schema.plain_serializer_function_ser_schema(
                str,
                return_schema=core_schema.str_schema(),
            ),
        )

    @classmethod
    def __get_pydantic_json_schema__(
        cls,
        _core_schema: CoreSchema,
        handler: GetJsonSchemaHandler,
    ) -> JsonSchemaValue:
        schema = handler(core_schema.str_schema())
        schema["readOnly"] = True
        return schema


type RedactedStr = Annotated[RedactedStrWitness, _RedactedWitnessSchema]


class _WireBase(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)


class ValidationFailureAdt(_WireBase):
    kind: Literal["validation_failed"] = "validation_failed"
    exit_code: Literal[ExitCode.VALIDATION] = ExitCode.VALIDATION
    reason_code: Literal[ReasonCode.VALIDATION_FAILED] = ReasonCode.VALIDATION_FAILED
    message: RedactedStr


class PolicyFailureAdt(_WireBase):
    kind: Literal["policy_violation"] = "policy_violation"
    exit_code: Literal[ExitCode.POLICY] = ExitCode.POLICY
    reason_code: Literal[ReasonCode.POLICY_VIOLATION] = ReasonCode.POLICY_VIOLATION
    message: RedactedStr


class NotFoundFailureAdt(_WireBase):
    kind: Literal["resource_not_found"] = "resource_not_found"
    exit_code: Literal[ExitCode.NOT_FOUND] = ExitCode.NOT_FOUND
    reason_code: Literal[ReasonCode.RESOURCE_NOT_FOUND] = ReasonCode.RESOURCE_NOT_FOUND
    message: RedactedStr


type DomainErrorAdt = Annotated[
    ValidationFailureAdt | PolicyFailureAdt | NotFoundFailureAdt,
    Field(discriminator="kind"),
]


def map_adt_exit_code(err: DomainErrorAdt) -> FailureExitCode:
    match err:
        case ValidationFailureAdt() | PolicyFailureAdt() | NotFoundFailureAdt():
            return err.exit_code
    assert_never(err)


class OkEnvelope[T: BaseModel](_WireBase):
    """Canonical success envelope; rendered by py-cli or HTTP shells."""

    schema_version: Literal["artagon-envelope/v1"] = "artagon-envelope/v1"
    ok: Literal[True] = True
    command: str
    exit_code: Literal[ExitCode.OK] = ExitCode.OK
    data: T


class ErrorScrubberPort(Protocol):
    """Structural scrubber port compatible with py-security SecretVault."""

    def scrub(self, raw: str) -> str: ...


def _scrub_internal_text(raw: str, scrubber: ErrorScrubberPort | None) -> str:
    if scrubber is not None:
        return scrubber.scrub(raw)
    if _FALLBACK_PEM_RE.search(raw):
        return _REDACTED_FALLBACK
    out = _FALLBACK_AUTH_RE.sub(_REDACTED_FALLBACK, raw)
    return _FALLBACK_URL_USERINFO_RE.sub(rf"\1{_REDACTED_FALLBACK}\3", out)


class ErrEnvelope(_WireBase):
    """Wire failure envelope requiring a py-security RedactedStr witness."""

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
            exit_code=map_adt_exit_code(err),
            reason_code=err.reason_code,
            error=err.message,
        )


class DomainError(Exception):
    """Recoverable boundary exception mapped once at CLI or HTTP edges."""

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

    def to_dict(
        self,
        *,
        scrubber: ErrorScrubberPort | None = None,
    ) -> dict[str, object]:
        """Internal diagnostic projection; requires scrubber to emit message/details."""
        if scrubber is None:
            return {
                "ok": False,
                "exit_code": int(self.exit_code),
                "reason_code": str(self.reason_code),
                "error": _REDACTED_FALLBACK,
                "details": {},
            }
        return {
            "ok": False,
            "exit_code": int(self.exit_code),
            "reason_code": str(self.reason_code),
            "error": str(scrubber.scrub(str(self))),
            "details": {
                str(scrubber.scrub(str(k))): str(scrubber.scrub(str(v)))
                for k, v in self.details.items()
            },
        }


def translate_upstream_group(
    eg: BaseExceptionGroup[Exception],
) -> tuple[DomainError, ...]:
    """Translate PEP 654 ExceptionGroup leaves while propagating fatal latches."""
    collected: list[DomainError] = []
    try:
        raise eg
    except* TimeoutError as timeout_group:
        for timeout_exc in timeout_group.exceptions:
            err = DomainError(
                "Upstream timed out",
                reason_code=ReasonCode.UPSTREAM_UNAVAILABLE,
                exit_code=ExitCode.UNAVAILABLE,
                http_status=503,
            )
            err.add_note(f"source_type={type(timeout_exc).__name__}")
            collected.append(err)
    except* ValueError as value_group:
        for value_exc in value_group.exceptions:
            err = DomainError(
                "Invalid upstream payload",
                reason_code=ReasonCode.INVALID_INPUT,
                exit_code=ExitCode.VALIDATION,
                http_status=400,
            )
            err.add_note(f"source_type={type(value_exc).__name__}")
            collected.append(err)
    return tuple(collected)


# --- Lane 3: BaseException latch & immutable BatchResult ---


class FatalInvariantError(BaseException):
    """Unrecoverable isolation or security breach; bypasses except Exception."""


class BatchProgressPort(Protocol):
    def __call__(self, completed: int, total: int, *, item_key: str) -> None: ...


@dataclass(frozen=True, slots=True, kw_only=True)
class ItemFailure:
    """Internal-only per-item failure record; scrub via SecretVault before wire output."""

    index: int
    item_key: str
    error_type: str
    message: str


@dataclass(frozen=True, slots=True, kw_only=True)
class BatchResult[OutT]:
    succeeded: tuple[tuple[int, OutT], ...] = ()
    failed: tuple[ItemFailure, ...] = ()

    @property
    def all_succeeded(self) -> bool:
        return not self.failed


def run_batch[InT, OutT](
    items: Sequence[InT],
    *,
    key_fn: Callable[[InT], str],
    handler: Callable[[InT], OutT],
    on_progress: BatchProgressPort | None = None,
    scrubber: ErrorScrubberPort | None = None,
) -> BatchResult[OutT]:
    """Collect internal per-item Exception failures while letting BaseException propagate."""
    total = len(items)
    succeeded: list[tuple[int, OutT]] = []
    failed: list[ItemFailure] = []
    for idx, item in enumerate(items):
        key = key_fn(item)
        try:
            succeeded.append((idx, handler(item)))
        except Exception as exc:
            failed.append(
                ItemFailure(
                    index=idx,
                    item_key=key,
                    error_type=type(exc).__name__,
                    message=_scrub_internal_text(str(exc), scrubber),
                )
            )
        if on_progress is not None:
            on_progress(idx + 1, total, item_key=key)
    return BatchResult(succeeded=tuple(succeeded), failed=tuple(failed))


# --- Canonical schema-walking public_validation_errors (sole owner: py-errors) ---


@dataclass(frozen=True, slots=True)
class _AliasTail:
    """Remaining static segments of a multi-segment Pydantic AliasPath."""

    rest: tuple[str | int, ...]
    target: object


def _typed_args(annotation: object) -> tuple[object, ...]:
    return cast(tuple[object, ...], get_args(annotation))


def _expand_schema_nodes(
    annotation: object,
    seen: set[int] | None = None,
) -> tuple[object, ...]:
    visited: set[int] = set() if seen is None else seen
    ann_id = id(annotation)
    if ann_id in visited or annotation is None or annotation is type(None):
        return ()
    visited.add(ann_id)
    if isinstance(annotation, TypeAliasType):
        return _expand_schema_nodes(cast(object, annotation.__value__), visited)
    origin = get_origin(annotation)
    if origin is Annotated:
        args = _typed_args(annotation)
        return _expand_schema_nodes(args[0], visited) if args else ()
    if origin in (Union, types.UnionType):
        out: list[object] = []
        for arg in _typed_args(annotation):
            out.extend(_expand_schema_nodes(arg, visited))
        return tuple(out)
    return (annotation,)


def _is_sequence_node(node: object) -> bool:
    target = get_origin(node) or node
    return (
        isinstance(target, type)
        and issubclass(target, Sequence)
        and not issubclass(target, (str, bytes, bytearray))
    )


def _is_mapping_node(node: object) -> bool:
    target = get_origin(node) or node
    return isinstance(target, type) and issubclass(target, Mapping)


def _extract_choice_paths(val_alias: AliasChoices) -> list[tuple[str | int, ...]]:
    out: list[tuple[str | int, ...]] = []
    for choice in val_alias.choices:
        if isinstance(choice, str):
            out.append((choice,))
        elif choice.path:
            out.append(tuple(choice.path))
    return out


def _alias_paths_for_field(
    field_name: str,
    info: FieldInfo,
) -> tuple[tuple[str | int, ...], ...]:
    paths: list[tuple[str | int, ...]] = [(field_name,)]
    if isinstance(info.alias, str):
        paths.append((info.alias,))
    val_alias = info.validation_alias
    if isinstance(val_alias, str):
        paths.append((val_alias,))
    elif isinstance(val_alias, AliasPath) and val_alias.path:
        paths.append(tuple(val_alias.path))
    elif isinstance(val_alias, AliasChoices):
        paths.extend(_extract_choice_paths(val_alias))
    return tuple(paths)


def _is_union_tag_for_model(model: type[BaseModel], seg: str) -> bool:
    if seg == model.__name__:
        return True
    for finfo in model.model_fields.values():
        for node in _expand_schema_nodes(finfo.annotation):
            if get_origin(node) is Literal and seg in get_args(node):
                return True
    return False


def _advance_alias_tail(
    tail: _AliasTail,
    seg: str | int,
) -> tuple[object, ...] | None:
    head = tail.rest[0]
    if type(head) is not type(seg) or head != seg:
        return None
    if len(tail.rest) == 1:
        return _expand_schema_nodes(tail.target)
    return (_AliasTail(tail.rest[1:], tail.target),)


def _match_model_str_segment(
    model: type[BaseModel],
    seg: str,
) -> tuple[bool, bool, list[object]]:
    next_nodes: list[object] = []
    matched_field = False
    for fname, finfo in model.model_fields.items():
        for path in _alias_paths_for_field(fname, finfo):
            if isinstance(path[0], str) and path[0] == seg:
                matched_field = True
                if len(path) == 1:
                    next_nodes.extend(_expand_schema_nodes(finfo.annotation))
                else:
                    next_nodes.append(_AliasTail(path[1:], finfo.annotation))
    if matched_field:
        return True, False, next_nodes
    if _is_union_tag_for_model(model, seg):
        return False, True, [model]
    return False, False, []


def _mapping_value_nodes(nodes: Sequence[object]) -> list[object]:
    out: list[object] = []
    for node in nodes:
        if _is_mapping_node(node):
            args = _typed_args(node)
            if len(args) == 2:
                out.extend(_expand_schema_nodes(args[1]))
    return out


def _step_str_segment(
    nodes: tuple[object, ...],
    seg: str,
) -> tuple[str | None, tuple[object, ...], bool]:
    matched_field = False
    matched_tag = False
    next_nodes: list[object] = []
    for node in nodes:
        if isinstance(node, _AliasTail):
            advanced = _advance_alias_tail(node, seg)
            if advanced is not None:
                matched_field = True
                next_nodes.extend(advanced)
        elif isinstance(node, type) and issubclass(node, BaseModel):
            hit, tag, extra = _match_model_str_segment(node, seg)
            matched_field = matched_field or hit
            matched_tag = matched_tag or tag
            next_nodes.extend(extra)
    if matched_field:
        return seg, tuple(next_nodes), True
    map_next = _mapping_value_nodes(nodes)
    combined = tuple([*next_nodes, *map_next])
    return None, combined, bool(combined or matched_tag)


def _sequence_element_nodes(node: object, idx: int) -> tuple[object, ...]:
    origin = get_origin(node) or node
    args = _typed_args(node)
    if not args:
        return ()
    if origin is tuple and not (len(args) == 2 and args[1] is Ellipsis):
        return _expand_schema_nodes(args[idx]) if 0 <= idx < len(args) else ()
    return _expand_schema_nodes(args[0])


def _step_int_segment(
    nodes: tuple[object, ...],
    seg: int,
) -> tuple[int | None, tuple[object, ...], bool]:
    has_map = any(_is_mapping_node(node) for node in nodes)
    seq_next: list[object] = []
    has_seq_or_alias = False
    for node in nodes:
        if isinstance(node, _AliasTail):
            advanced = _advance_alias_tail(node, seg)
            if advanced is not None:
                has_seq_or_alias = True
                seq_next.extend(advanced)
        elif _is_sequence_node(node):
            has_seq_or_alias = True
            seq_next.extend(_sequence_element_nodes(node, seg))
    if has_seq_or_alias and not has_map:
        return seg, tuple(seq_next), True
    if has_map:
        combined = tuple([*seq_next, *_mapping_value_nodes(nodes)])
        return None, combined, True
    return None, (), False


def _step_segment(
    candidates: tuple[object, ...],
    seg: object,
) -> tuple[str | int | None, tuple[object, ...], bool]:
    if isinstance(seg, str):
        return _step_str_segment(candidates, seg)
    if isinstance(seg, int) and not isinstance(seg, bool):
        return _step_int_segment(candidates, seg)
    return None, (), False


def _split_http_root(
    raw_loc: Sequence[object],
    *,
    allow_http_roots: bool,
) -> tuple[list[str | int], int]:
    if not allow_http_roots or not raw_loc:
        return [], 0
    first = raw_loc[0]
    if isinstance(first, str) and first in _HTTP_LOC_ROOTS:
        return [first], 1
    return [], 0


def _expand_root_schemas(schemas: Sequence[object]) -> tuple[object, ...]:
    nodes: list[object] = []
    for schema in schemas:
        nodes.extend(_expand_schema_nodes(schema))
    return tuple(nodes)


def project_loc_against_schemas(
    raw_loc: Sequence[object],
    schemas: Sequence[object],
    *,
    allow_http_roots: bool = False,
) -> list[str | int]:
    """Emit static declared field/alias segments and sequence-only int indices."""
    safe_loc, idx = _split_http_root(raw_loc, allow_http_roots=allow_http_roots)
    candidates = _expand_root_schemas(schemas)
    for seg in raw_loc[idx:]:
        if not candidates:
            break
        emitted, candidates, keep_going = _step_segment(candidates, seg)
        if emitted is not None:
            safe_loc.append(emitted)
        if not keep_going:
            break
    return safe_loc


def project_validation_items(
    raw_errors: Sequence[Mapping[str, object]],
    *schemas: object,
    allow_http_roots: bool = False,
) -> list[dict[str, object]]:
    """Project ValidationError items to schema-verified loc, type, and reason_code."""
    items: list[dict[str, object]] = []
    for err in raw_errors:
        raw_loc = err.get("loc", ())
        loc_seq: Sequence[object] = (
            cast(Sequence[object], raw_loc) if isinstance(raw_loc, Sequence) else ()
        )
        safe_loc = project_loc_against_schemas(
            loc_seq, schemas, allow_http_roots=allow_http_roots
        )
        err_type = str(err.get("type", "validation_error"))
        reason = (
            "unknown_field"
            if err_type == "extra_forbidden"
            else "field_validation_failed"
        )
        items.append({"loc": safe_loc, "type": err_type, "reason_code": reason})
    return items


def public_validation_errors(
    exc: ValidationError,
    *schemas: object,
    allow_http_roots: bool = False,
) -> list[dict[str, object]]:
    """Canonical public ValidationError projection safe for HTTP 422, CLI, and logs."""
    raw = exc.errors(include_url=False, include_input=False, include_context=False)
    typed_raw: list[Mapping[str, object]] = [dict(item) for item in raw]
    return project_validation_items(
        typed_raw, *schemas, allow_http_roots=allow_http_roots
    )
