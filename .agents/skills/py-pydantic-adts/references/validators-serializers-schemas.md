# Validators, Serializers, `FailFast`, and Cached `TypeAdapter` Schemas

Modern Pydantic `v2.12+` validator and serializer combinators (`WrapValidator`,
`PlainValidator`, `PlainSerializer`, `WrapSerializer`, `ValidationInfo.mode`/`context`,
`FailFast`, `StringConstraints`) plus cached `Final` `TypeAdapter` usage for non-`BaseModel`
ADTs and Draft 2020-12 JSON Schema export.

## Contents

- [1. Four-Layer Validator Order and `StringConstraints`](#1-four-layer-validator-order-and-stringconstraints)
- [2. `WrapValidator`, `ValidationInfo.mode` & Pure Context DI, and `FailFast`](#2-wrapvalidator-validationinfomode--pure-context-di-and-failfast)
- [3. `PlainValidator`, `PlainSerializer(when_used="json-unless-none")`, and `WrapSerializer`](#3-plainvalidator-plainserializerwhen_usedjson-unless-none-and-wrapserializer)
- [4. Cached `Final` `TypeAdapter` for `@dataclass` Unions and Draft 2020-12 Schemas](#4-cached-final-typeadapter-for-dataclass-unions-and-draft-2020-12-schemas)

## 1. Four-Layer Validator Order and `StringConstraints`

Keep every validator 100% pure (zero filesystem, network, clock, or `os.environ` I/O) and
layer checks in deterministic order:

| Layer | Mechanism | Responsibility |
| --- | --- | --- |
| **1. Pre-parse / Wrap** | `BeforeValidator`, `WrapValidator` | Reject `bool`-as-`int` on `object` inputs, bridge Python-mode `list -> tuple` via `info.mode`, or short-circuit legacy wire shapes |
| **2. Rust Core** | `Field(...)`, `StringConstraints`, `Strict()`, `FailFast()` | Length, numeric bounds, regex patterns, finite floats (`allow_inf_nan=False`) — projected automatically into JSON Schema |
| **3. Single-Field Post** | `AfterValidator` | Semantic single-field checks (canonical normalization, forbidden characters) raising static reason codes |
| **4. Cross-Field** | `@model_validator(mode="after")` | Multi-field invariants and caller-supplied pure policy checks via `ValidationInfo.context` |

Prefer `StringConstraints` for reusable constrained string types (`strip_whitespace`,
`min_length`, `max_length`, `pattern`, `strict`) so constraints stay declarative in Rust
and emit identical Draft 2020-12 JSON Schema keywords.

## 2. `WrapValidator`, `ValidationInfo.mode` & Pure Context DI, and `FailFast`

Three high-leverage Pydantic v2.12+ patterns solve common boundary friction without relaxing
strict domain typing:

1. **`WrapValidator` + `ValidationInfo.mode`:** Bridges YAML/TOML/Python `list -> tuple` when `info.mode == "python"` while keeping `strict=True` intact on scalars (`bool`-as-`int` still fails).
2. **`FailFast()` annotation ordering:** Always place `FailFast()` **before** `WrapValidator(...)` inside `Annotated[tuple[T, ...], FailFast(), WrapValidator(...)]`. Annotations apply inner-to-outer; putting `FailFast()` after `WrapValidator` raises `RuntimeError: Unable to apply constraint 'fail_fast' to schema of type 'function-wrap'`.
3. **Pure policy injection via `ValidationInfo.context`:** Pass caller policy tables (`context={"allowed_objectives": frozenset(...)}`) into `model_validate(raw, context=...)` instead of importing global configuration or reading files inside a validator.

```python recipe tier=2 requires=3.12
from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Annotated, Literal, Self, cast

from pydantic import (
    BaseModel,
    ConfigDict,
    FailFast,
    Field,
    StringConstraints,
    ValidationInfo,
    ValidatorFunctionWrapHandler,
    WrapValidator,
    model_validator,
)

type KebabSlug = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True,
        min_length=1,
        max_length=64,
        pattern=r"^[a-z][a-z0-9]*(?:-[a-z0-9]+)*$",
    ),
]


def _bridge_python_list(
    value: object,
    handler: ValidatorFunctionWrapHandler,
    info: ValidationInfo,
) -> object:
    if info.mode == "python" and isinstance(value, list):
        return cast(object, handler(tuple(cast(Iterable[object], value))))
    return cast(object, handler(value))


# FailFast() MUST precede WrapValidator() so it attaches to the tuple core schema.
type FastStrictTuple[T] = Annotated[
    tuple[T, ...],
    FailFast(),
    WrapValidator(_bridge_python_list),
]


class ObjectiveSpec(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)

    kind: Literal["objectives"] = "objectives"
    names: FastStrictTuple[KebabSlug] = Field(min_length=1)

    @model_validator(mode="after")
    def _enforce_policy(self, info: ValidationInfo) -> Self:
        if len(set(self.names)) != len(self.names):
            raise ValueError("duplicate_objective_name")
        ctx = info.context
        if isinstance(ctx, Mapping):
            allowed = cast(Mapping[object, object], ctx).get("allowed")
            if isinstance(allowed, frozenset) and not set(self.names).issubset(
                cast(frozenset[object], allowed)
            ):
                raise ValueError("disallowed_objective_name")
        return self
```

## 3. `PlainValidator`, `PlainSerializer(when_used="json-unless-none")`, and `WrapSerializer`

- **`PlainValidator(fn, json_schema_input_type=...)`:** Bypasses default Pydantic validation completely for opaque wire formats (such as comma-separated tag tokens) while explicitly declaring the JSON Schema input type so `json_schema(mode="validation")` remains accurate.
- **`PlainSerializer(fn, return_type=..., when_used="json-unless-none")`:** Keeps native Python types intact on `model_dump(mode="python")` whenever the runtime value already matches the field's core schema (for example, `tuple[str, ...]` serialized to CSV `str` only in JSON mode). Note: for foreign containers like `HashTrieMap` or `MappingProxyType` whose runtime type differs from `dict`, use `when_used="unless-none"` returning `dict`/`list` so `model_dump(mode="python")` never emits `PydanticSerializationUnexpectedValue` warnings (and rely on attribute-extracted `evolve()` to preserve native containers).
- **`WrapSerializer(fn)`:** Delegates normal serialization to `nxt(value)` and wraps or augments the serialized payload (such as adding a deterministic envelope tag or formatting wrapper) without duplicating child serialization logic.

```python recipe tier=2 requires=3.12
from __future__ import annotations

from typing import Annotated, cast

from pydantic import (
    BaseModel,
    ConfigDict,
    PlainSerializer,
    PlainValidator,
    SerializationInfo,
    SerializerFunctionWrapHandler,
    WrapSerializer,
)


def _parse_csv_tags(value: object) -> tuple[str, ...]:
    if isinstance(value, tuple):
        items = cast(tuple[object, ...], value)
        if all(isinstance(x, str) and x for x in items):
            return cast(tuple[str, ...], items)
        raise ValueError("invalid_tag_tuple")
    if isinstance(value, str):
        parts = tuple(p.strip() for p in value.split(",") if p.strip())
        if parts:
            return parts
    raise ValueError("invalid_csv_tags")


def _join_csv_tags(items: tuple[str, ...]) -> str:
    return ",".join(items)


def _wrap_sorted_tags(
    value: tuple[str, ...],
    nxt: SerializerFunctionWrapHandler,
    info: SerializationInfo,
) -> object:
    ordered = tuple(sorted(value))
    if info.mode == "json":
        return cast(object, nxt(ordered))
    return ordered


type CsvTagTuple = Annotated[
    tuple[str, ...],
    PlainValidator(_parse_csv_tags, json_schema_input_type=str),
    PlainSerializer(
        _join_csv_tags,
        return_type=str,
        when_used="json-unless-none",
    ),
]

type SortedTagTuple = Annotated[
    tuple[str, ...],
    WrapSerializer(_wrap_sorted_tags, return_type=list[str]),
]


class TagEnvelope(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)

    csv_tags: CsvTagTuple
    sorted_tags: SortedTagTuple
```

## 4. Cached `Final` `TypeAdapter` for `@dataclass` Unions and Draft 2020-12 Schemas

Constructing `TypeAdapter(...)` inside a loop or request handler recompiles the Rust
`CoreSchema` on every call (`py-performance` enforces `perf-no-function-scoped-typeadapter`).
Cache every `TypeAdapter` once as a module-level `Final` constant, and use it to validate
discriminated `@dataclass(frozen=True, slots=True, kw_only=True)` unions, `ReadOnly`
`TypedDict`s, and `tuple[Record, ...]` batches directly from UTF-8 JSON bytes via
`validate_json(raw_bytes)` or export Draft 2020-12 JSON Schemas:

```python recipe tier=1 requires=3.12
from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Annotated, Final, Literal

from pydantic import Field, TypeAdapter

DRAFT_2020_12_URI: Final[str] = "https://json-schema.org/draft/2020-12/schema"


@dataclass(frozen=True, slots=True, kw_only=True)
class MetricPoint:
    kind: Literal["metric"] = "metric"
    name: str
    value: Annotated[float, Field(allow_inf_nan=False)]


@dataclass(frozen=True, slots=True, kw_only=True)
class EventMarker:
    kind: Literal["marker"] = "marker"
    label: str


type TelemetryItem = Annotated[
    MetricPoint | EventMarker,
    Field(discriminator="kind"),
]

TELEMETRY_BATCH_ADAPTER: Final[TypeAdapter[tuple[TelemetryItem, ...]]] = TypeAdapter(
    tuple[TelemetryItem, ...]
)


def parse_telemetry_batch(raw_json: bytes) -> tuple[TelemetryItem, ...]:
    return TELEMETRY_BATCH_ADAPTER.validate_json(raw_json)


def render_telemetry_schema() -> str:
    raw = TELEMETRY_BATCH_ADAPTER.json_schema(mode="validation", by_alias=True)
    doc: dict[str, object] = {
        "$schema": DRAFT_2020_12_URI,
        "title": "TelemetryBatch",
        **raw,
    }
    return json.dumps(doc, indent=2, sort_keys=True) + "\n"
```

Always check both `mode="validation"` and `mode="serialization"` schemas in contract tests
with `jsonschema.Draft202012Validator.check_schema(doc)` (`py-testing`).
