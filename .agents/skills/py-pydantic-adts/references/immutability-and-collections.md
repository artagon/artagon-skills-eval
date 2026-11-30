# Immutability, Frozen Collections, and Validated Evolution

Strict-typed recipes (`pydantic>=2.12`, zero `Any`, `mypy --strict` and `basedpyright`
clean) for `@dataclass_transform` `FrozenBase`/`FrozenModel`, canonical `evolve()`,
Tier-1 `FrozenMap`, and Tier-2 deep-validating `PersistentMap`/`PersistentSet` + finite
`JsonValue`. Complete dual-checker reference code lives in `assets/pydantic_adts_core.py`.

## Contents

- [1. `FrozenMap` vs `PersistentMap` Trade-Off Matrix](#1-frozenmap-vs-persistentmap-trade-off-matrix)
- [2. `@dataclass_transform` `FrozenBase`, `FrozenModel`, and `evolve()`](#2-dataclass_transform-frozenbase-frozenmodel-and-evolve)
- [3. Separate Deep-Validating `PersistentMap` and `PersistentSet`](#3-separate-deep-validating-persistentmap-and-persistentset)
- [4. Finite `JsonValue` and `StrictInt` vs `NewType`](#4-finite-jsonvalue-and-strictint-vs-newtype)

## 1. `FrozenMap` vs `PersistentMap` Trade-Off Matrix

| Property | Tier-1 `FrozenMap[K, V]` (`MappingProxyType`) | Tier-2 `PersistentMap[K, V]` (`rpds.HashTrieMap`) |
| --- | --- | --- |
| Extra runtime dependency | None (`pydantic>=2.12` only) | `rpds-py` (compiled HAMT) |
| `hash(instance)` | Raises `TypeError: unhashable type` | Hashable when keys and values are hashable |
| `copy.deepcopy` / `pickle` | Fails on `mappingproxy` | Supported natively |
| Repeated functional updates | Copies full `dict` per update | `O(log32 N)` structural sharing (see `py-performance`) |
| OpenAPI / Serialization schema | Degrades to `additionalProperties: true` | Unified typed `additionalProperties` in validation and serialization |
| Recommended scope | Small read-only Tier-1 specs and configs | Tier-2/3 cores, FastAPI map DTOs, hashable/cached ADTs |

Never set `ConfigDict(arbitrary_types_allowed=True)` for bare `MappingProxyType`: Pydantic
cannot synthesize a core validation or JSON schema for it, crashing `TypeAdapter.json_schema()`.

```python antipattern rule=adts-no-open-or-arbitrary-config
model_config = ConfigDict(frozen=True, arbitrary_types_allowed=True)
```

```python antipattern rule=adts-no-mutable-domain-collections
tags: list[str]
```

## 2. `@dataclass_transform` `FrozenBase`, `FrozenModel`, and `evolve()`

Five invariants govern base models and functional updates:
1. **`@dataclass_transform` metaclass:** Annotating `_FrozenModelMeta` under `if TYPE_CHECKING:` with `@dataclass_transform(kw_only_default=True, frozen_default=True, field_specifiers=(Field, PrivateAttr))` ensures `basedpyright`, `mypy`, `ty`, and `pyrefly` reject positional args and attribute reassignment statically without requiring a custom plugin.
2. **Attribute-extracted `evolve()`:** Ban both `model_copy(update=...)` (skips validators) and `model_dump(mode="python")` (includes `@computed_field` keys, thaws containers, drifts on aliases). Extract `{k: getattr(self, k) for k in type(self).model_fields}`, resolve aliases cleanly, validate with `by_alias=False, by_name=True`, and restore `self.model_fields_set | set(resolved)`.
3. **`validate_default=True`:** Guarantees `Field(default_factory=...)` values pass collection validators on default construction.
4. **`revalidate_instances="always"` on BOTH `FrozenBase` and `FrozenModel`:** Pydantic checks `revalidate_instances` on the *child* model config; setting it on both prevents `model_construct`-built children from slipping into strict parents.
5. **No `model_construct(...)` in production code:** `adts-no-model-construct` rejects unvalidated construction.

```python antipattern rule=adts-no-model-construct
child = Tier1Child.model_construct(quota=-3)
```

```python recipe tier=2 requires=3.12
from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Self, dataclass_transform

from pydantic import AliasChoices, BaseModel, ConfigDict, Field, PrivateAttr


def _extract_aliases(alias: str | None, val_alias: object) -> tuple[str, ...]:
    found: list[str] = []
    if isinstance(alias, str) and alias:
        found.append(alias)
    if isinstance(val_alias, str) and val_alias:
        found.append(val_alias)
    elif isinstance(val_alias, AliasChoices):
        found.extend(x for x in val_alias.choices if isinstance(x, str) and x)
    return tuple(dict.fromkeys(found))


def _alias_owners(cls: type[BaseModel]) -> dict[str, set[str]]:
    owners: dict[str, set[str]] = {}
    for field_name, info in cls.model_fields.items():
        for alias in _extract_aliases(info.alias, info.validation_alias):
            if alias != field_name:
                owners.setdefault(alias, set()).add(field_name)
    return owners


def _resolve_key(cls: type[BaseModel], owners: Mapping[str, set[str]], key: str) -> str:
    if key in cls.model_fields:
        if key in owners:
            raise ValueError("ambiguous_field_and_alias_key")
        return key
    matched = owners.get(key)
    if matched is None:
        raise ValueError("unknown_evolve_field")
    if len(matched) > 1:
        raise ValueError("ambiguous_shared_alias")
    return next(iter(matched))


def resolve_updates(
    cls: type[BaseModel],
    updates: Mapping[str, object],
) -> dict[str, object]:
    owners = _alias_owners(cls)
    resolved: dict[str, object] = {}
    for key, value in updates.items():
        canonical = _resolve_key(cls, owners, key)
        if canonical in resolved:
            raise ValueError("duplicate_canonical_and_alias_key")
        resolved[canonical] = value
    return resolved


if TYPE_CHECKING:
    from pydantic._internal._model_construction import ModelMetaclass

    @dataclass_transform(
        kw_only_default=True,
        frozen_default=True,
        field_specifiers=(Field, PrivateAttr),
    )
    class _FrozenMeta(ModelMetaclass):
        pass
else:
    _FrozenMeta = type(BaseModel)


class FrozenBase(BaseModel, metaclass=_FrozenMeta):
    model_config = ConfigDict(
        frozen=True,
        extra="forbid",
        validate_default=True,
        revalidate_instances="always",
        populate_by_name=True,
        str_strip_whitespace=False,
    )

    def evolve(self, **updates: object) -> Self:
        resolved = resolve_updates(type(self), updates)
        base = {k: getattr(self, k) for k in type(self).model_fields}
        next_obj = type(self).model_validate(
            {**base, **resolved}, by_alias=False, by_name=True
        )
        preserved = set(self.model_fields_set) | set(resolved)
        object.__setattr__(next_obj, "__pydantic_fields_set__", preserved)
        return next_obj


class FrozenModel(FrozenBase):
    model_config = ConfigDict(
        frozen=True,
        extra="forbid",
        strict=True,
        validate_default=True,
        revalidate_instances="always",
        arbitrary_types_allowed=False,
        populate_by_name=True,
        str_strip_whitespace=False,
    )
```

## 3. Separate Deep-Validating `PersistentMap` and `PersistentSet`

PyO3's `rpds.HashTrieMap` and `rpds.HashTrieSet` ship generic `.pyi` stubs for static
checkers (`mypy`/`basedpyright`) but are not subscriptable at runtime. Use an
`if TYPE_CHECKING:` split so `.insert()`, `.remove()`, and `.discard()` type-check
cleanly while `Mapping[K, V]` / `AbstractSet[T]` preserve runtime type arguments for
Pydantic's `get_args()`.

**Critical Deep-Validation Rule:** Never place `core_schema.is_instance_schema(HashTrieMap)`
or `is_instance_schema(HashTrieSet)` ahead of `dict_schema` / `set_schema`! A short-circuit
accepts `HashTrieMap({"acct": -5})` on a `PersistentMap[str, PositiveInt]` field in Python
mode while failing in JSON mode. Instead, unwrap mappings/sets inside a `before` validator
so EVERY key and element validates deeply on BOTH Python and JSON ingress:

```python recipe tier=2 requires=3.12
from __future__ import annotations

from collections.abc import Iterable, Mapping
from collections.abc import Set as AbstractSet
from typing import TYPE_CHECKING, Annotated, cast, get_args

from pydantic import GetCoreSchemaHandler, GetJsonSchemaHandler
from pydantic.json_schema import JsonSchemaValue
from pydantic_core import CoreSchema, core_schema
from rpds import HashTrieMap, HashTrieSet


def _coerce_map(value: object) -> object:
    if isinstance(value, dict):
        return cast(dict[object, object], value)
    if isinstance(value, Mapping):
        return dict(cast(Mapping[object, object], value).items())
    return value


def _to_map(value: object) -> HashTrieMap[object, object]:
    if isinstance(value, HashTrieMap):
        return cast(HashTrieMap[object, object], value)
    if isinstance(value, Mapping):
        return HashTrieMap(cast(Mapping[object, object], value))
    raise ValueError("expected_mapping")


def _dump_map(value: Mapping[object, object]) -> dict[object, object]:
    ordered = sorted(value.keys(), key=lambda x: (type(x).__name__, str(x)))
    return {k: value[k] for k in ordered}


def _coerce_set(value: object) -> object:
    if isinstance(value, set):
        return cast(set[object], value)
    if isinstance(value, (frozenset, HashTrieSet)):
        return set(cast(Iterable[object], value))
    return value


def _to_set(value: object) -> HashTrieSet[object]:
    if isinstance(value, HashTrieSet):
        return cast(HashTrieSet[object], value)
    if isinstance(value, (set, frozenset)):
        return HashTrieSet(cast(Iterable[object], value))
    raise ValueError("expected_set")


def _dump_set(value: AbstractSet[object]) -> list[object]:
    return sorted(value, key=lambda x: (type(x).__name__, str(x)))


class _PersistentMapBridge:
    @classmethod
    def __get_pydantic_core_schema__(
        cls, source_type: object, handler: GetCoreSchemaHandler
    ) -> CoreSchema:
        args = get_args(source_type)
        if len(args) != 2:
            raise TypeError("PersistentMap requires two type arguments")
        dict_schema = core_schema.dict_schema(
            keys_schema=handler.generate_schema(args[0]),
            values_schema=handler.generate_schema(args[1]),
        )
        json_branch = core_schema.no_info_after_validator_function(
            _to_map, dict_schema
        )
        return core_schema.json_or_python_schema(
            json_schema=json_branch,
            python_schema=core_schema.no_info_after_validator_function(
                _to_map,
                core_schema.no_info_before_validator_function(_coerce_map, dict_schema),
            ),
            serialization=core_schema.plain_serializer_function_ser_schema(
                _dump_map,
                info_arg=False,
                return_schema=dict_schema,
                when_used="unless-none",
            ),
        )

    @classmethod
    def __get_pydantic_json_schema__(
        cls, schema: CoreSchema, handler: GetJsonSchemaHandler
    ) -> JsonSchemaValue:
        return handler(schema)


class _PersistentSetBridge:
    @classmethod
    def __get_pydantic_core_schema__(
        cls, source_type: object, handler: GetCoreSchemaHandler
    ) -> CoreSchema:
        args = get_args(source_type)
        if len(args) != 1:
            raise TypeError("PersistentSet requires one type argument")
        elem_schema = handler.generate_schema(args[0])
        set_schema = core_schema.set_schema(items_schema=elem_schema)
        json_branch = core_schema.no_info_after_validator_function(
            _to_set, set_schema
        )
        return core_schema.json_or_python_schema(
            json_schema=json_branch,
            python_schema=core_schema.no_info_after_validator_function(
                _to_set,
                core_schema.no_info_before_validator_function(_coerce_set, set_schema),
            ),
            serialization=core_schema.plain_serializer_function_ser_schema(
                _dump_set,
                info_arg=False,
                return_schema=core_schema.list_schema(items_schema=elem_schema),
                when_used="unless-none",
            ),
        )

    @classmethod
    def __get_pydantic_json_schema__(
        cls, schema: CoreSchema, handler: GetJsonSchemaHandler
    ) -> JsonSchemaValue:
        return handler(schema)


if TYPE_CHECKING:
    type PersistentMap[K, V] = Annotated[HashTrieMap[K, V], _PersistentMapBridge]
    type PersistentSet[T] = Annotated[HashTrieSet[T], _PersistentSetBridge]
else:
    type PersistentMap[K, V] = Annotated[Mapping[K, V], _PersistentMapBridge]
    type PersistentSet[T] = Annotated[AbstractSet[T], _PersistentSetBridge]


def empty_str_int_map() -> HashTrieMap[str, int]:
    """Concrete typed default_factory avoids Unknown type inference in strict mode."""
    return HashTrieMap()


def empty_str_set() -> HashTrieSet[str]:
    """Concrete typed default_factory avoids Unknown type inference in strict mode."""
    return HashTrieSet()
```

Use concrete typed default factories (`Field(default_factory=empty_str_int_map)`) on model
fields so `basedpyright strict` never infers `HashTrieMap[Unknown, Unknown]`.

## 4. Finite `JsonValue` and `StrictInt` vs `NewType`

Reject IEEE-754 `inf`, `-inf`, and `nan` (which silently serialize to JSON `null`) and
keep `None` at the end of the union (`RUF036`):

```python fragment requires=3.12
type FiniteFloat = Annotated[StrictFloat, Field(allow_inf_nan=False)]
type JsonScalar = StrictBool | StrictInt | FiniteFloat | StrictStr | None
type JsonValue = (
    JsonScalar | tuple[JsonValue, ...] | PersistentMap[StrictStr, JsonValue]
)
```

| Mechanism | Static Argument-Swap Check | Runtime `bool`-as-`int` / Bounds | Recommended Role |
| --- | --- | --- | --- |
| `StrictBool`, `StrictInt` | No (`int` statically) | Rejects `bool` and `"1"` | Tier-1 `strict=False` YAML/TOML/wire models |
| `BeforeValidator(_reject_bool)` + `Field(ge=0)` | No | Rejects `bool`, coerces query `"10"` | HTTP query/form DTOs (`py-fastapi`) |
| `NewType("RawOrderId", int)` | Yes (`OrderId` != `UserId`) | None (runtime identity) | Trusted internal `@dataclass` envelopes (`py-type-design`) |
| `Annotated[RawOrderId, Strict(), Field(gt=0)]` | Yes (`int` base arg) | Rejects `bool` and `<= 0` | Tier-2 high-assurance domain identifiers |

Pass raw `int` or `str` (never `Annotated[...]`) as the second argument to `NewType`, then
wrap the `NewType` inside `Annotated[..., Strict(), Field(gt=0)]`.
