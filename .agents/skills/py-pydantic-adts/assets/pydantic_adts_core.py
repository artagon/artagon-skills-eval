"""Canonical Pydantic v2 frozen ADTs, deep-validating containers, and evolve()."""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from collections.abc import Set as AbstractSet
from dataclasses import dataclass, replace
from types import MappingProxyType
from typing import (
    TYPE_CHECKING,
    Annotated,
    Final,
    Literal,
    Self,
    assert_never,
    cast,
    dataclass_transform,
    get_args,
)

from pydantic import (
    AfterValidator,
    AliasChoices,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Discriminator,
    FailFast,
    Field,
    GetCoreSchemaHandler,
    GetJsonSchemaHandler,
    PlainSerializer,
    PlainValidator,
    PrivateAttr,
    StrictBool,
    StrictFloat,
    StrictInt,
    StrictStr,
    StringConstraints,
    Tag,
    TypeAdapter,
    ValidationInfo,
    ValidatorFunctionWrapHandler,
    WrapValidator,
    model_validator,
)
from pydantic.json_schema import JsonSchemaValue
from pydantic_core import CoreSchema, core_schema
from rpds import HashTrieMap, HashTrieSet

_JSON_WIRE_ADAPTER: Final[TypeAdapter[object]] = TypeAdapter(object)
DRAFT_2020_12_URI: Final[str] = "https://json-schema.org/draft/2020-12/schema"


def deep_freeze(value: object) -> object:
    """Recursively copy and freeze mappings, sequences, and sets."""
    if isinstance(value, Mapping):
        mapping = cast(Mapping[object, object], value)
        return MappingProxyType(
            {deep_freeze(k): deep_freeze(v) for k, v in mapping.items()}
        )
    if isinstance(value, (list, tuple)):
        seq = cast(Iterable[object], value)
        return tuple(deep_freeze(item) for item in seq)
    if isinstance(value, (set, frozenset)):
        items = cast(Iterable[object], value)
        return frozenset(deep_freeze(item) for item in items)
    return value


def _canonical_wire_sort_key(item: object) -> tuple[str, str]:
    """Total order across scalars and frozen records via JSON-normalized wire values."""
    wire_val = deep_thaw(item)
    return (
        type(item).__qualname__,
        json.dumps(wire_val, sort_keys=True, separators=(",", ":")),
    )


def _thaw_mapping(mapping: Mapping[object, object]) -> dict[str, object]:
    thawed: dict[str, object] = {}
    for k, v in mapping.items():
        key_str = k if isinstance(k, str) else str(k)
        if key_str in thawed:
            raise ValueError("colliding_wire_map_key")
        thawed[key_str] = deep_thaw(v)
    return thawed


def deep_thaw(value: object) -> object:
    """Convert frozen structures and scalars to deterministic JSON builtins."""
    if isinstance(value, BaseModel):
        return deep_thaw(value.model_dump(mode="python"))
    if isinstance(value, Mapping):
        return _thaw_mapping(cast(Mapping[object, object], value))
    if isinstance(value, (list, tuple)):
        return [deep_thaw(item) for item in cast(Iterable[object], value)]
    if isinstance(value, (set, frozenset, HashTrieSet)):
        ordered = sorted(
            cast(Iterable[object], value), key=_canonical_wire_sort_key
        )
        return [deep_thaw(item) for item in ordered]
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    return cast(object, _JSON_WIRE_ADAPTER.dump_python(value, mode="json"))


def _prepare_nested_input(value: object) -> object:
    """Unwrap MappingProxyType -> dict while keeping tuple vs list for strict=True."""
    if isinstance(value, Mapping):
        mapping = cast(Mapping[object, object], value)
        return {k: _prepare_nested_input(v) for k, v in mapping.items()}
    if isinstance(value, tuple):
        return tuple(_prepare_nested_input(x) for x in cast(Iterable[object], value))
    if isinstance(value, list):
        return [_prepare_nested_input(x) for x in cast(Iterable[object], value)]
    return value


def _prepare_mapping_input(value: object) -> object:
    if isinstance(value, Mapping):
        mapping = cast(Mapping[object, object], value)
        return {k: _prepare_nested_input(v) for k, v in mapping.items()}
    return value


type FrozenMap[K, V] = Annotated[
    Mapping[K, V],
    BeforeValidator(_prepare_mapping_input),
    AfterValidator(deep_freeze),
    PlainSerializer(
        deep_thaw,
        return_type=dict[str, object],
        when_used="unless-none",
    ),
]


def empty_str_map() -> Mapping[str, str]:
    """Concrete typed default_factory for empty FrozenMap[str, str] fields."""
    return MappingProxyType({})


def _coerce_mapping_input(value: object) -> object:
    if isinstance(value, dict):
        return cast(dict[object, object], value)
    if isinstance(value, Mapping):
        return dict(cast(Mapping[object, object], value).items())
    return value


def _to_hash_trie_map(value: object) -> HashTrieMap[object, object]:
    if isinstance(value, HashTrieMap):
        return cast(HashTrieMap[object, object], value)
    if isinstance(value, Mapping):
        return HashTrieMap(cast(Mapping[object, object], value))
    raise ValueError("expected_mapping")


def _serialize_persistent_map(
    value: Mapping[object, object],
) -> dict[object, object]:
    return {
        k: value[k]
        for k in sorted(value.keys(), key=_canonical_wire_sort_key)
    }


def _coerce_set_input(value: object) -> object:
    if isinstance(value, set):
        return cast(set[object], value)
    if isinstance(value, (frozenset, HashTrieSet)):
        return set(cast(Iterable[object], value))
    return value


def _to_hash_trie_set(value: object) -> HashTrieSet[object]:
    if isinstance(value, HashTrieSet):
        return cast(HashTrieSet[object], value)
    if isinstance(value, (set, frozenset)):
        return HashTrieSet(cast(Iterable[object], value))
    raise ValueError("expected_set")


def _serialize_persistent_set(value: AbstractSet[object]) -> list[object]:
    return sorted(value, key=_canonical_wire_sort_key)


class _PersistentMapPydantic:
    """Deep-validating Pydantic v2 bridge for rpds.HashTrieMap[K, V]."""

    @classmethod
    def __get_pydantic_core_schema__(
        cls,
        source_type: object,
        handler: GetCoreSchemaHandler,
    ) -> CoreSchema:
        args = get_args(source_type)
        if len(args) != 2:
            raise TypeError("PersistentMap requires two type args: PersistentMap[K, V]")
        dict_schema = core_schema.dict_schema(
            keys_schema=handler.generate_schema(args[0]),
            values_schema=handler.generate_schema(args[1]),
        )
        json_branch = core_schema.no_info_after_validator_function(
            _to_hash_trie_map, dict_schema
        )
        python_branch = core_schema.no_info_after_validator_function(
            _to_hash_trie_map,
            core_schema.no_info_before_validator_function(
                _coerce_mapping_input, dict_schema
            ),
        )
        return core_schema.json_or_python_schema(
            json_schema=json_branch,
            python_schema=python_branch,
            serialization=core_schema.plain_serializer_function_ser_schema(
                _serialize_persistent_map,
                info_arg=False,
                return_schema=dict_schema,
                when_used="unless-none",
            ),
        )

    @classmethod
    def __get_pydantic_json_schema__(
        cls,
        schema: CoreSchema,
        handler: GetJsonSchemaHandler,
    ) -> JsonSchemaValue:
        return handler(schema)


class _PersistentSetPydantic:
    """Deep-validating Pydantic v2 bridge for rpds.HashTrieSet[T]."""

    @classmethod
    def __get_pydantic_core_schema__(
        cls,
        source_type: object,
        handler: GetCoreSchemaHandler,
    ) -> CoreSchema:
        args = get_args(source_type)
        if len(args) != 1:
            raise TypeError("PersistentSet requires one type arg: PersistentSet[T]")
        elem_schema = handler.generate_schema(args[0])
        set_schema = core_schema.set_schema(items_schema=elem_schema)
        json_branch = core_schema.no_info_after_validator_function(
            _to_hash_trie_set, set_schema
        )
        python_branch = core_schema.no_info_after_validator_function(
            _to_hash_trie_set,
            core_schema.no_info_before_validator_function(
                _coerce_set_input, set_schema
            ),
        )
        return core_schema.json_or_python_schema(
            json_schema=json_branch,
            python_schema=python_branch,
            serialization=core_schema.plain_serializer_function_ser_schema(
                _serialize_persistent_set,
                info_arg=False,
                return_schema=core_schema.list_schema(items_schema=elem_schema),
                when_used="unless-none",
            ),
        )

    @classmethod
    def __get_pydantic_json_schema__(
        cls,
        schema: CoreSchema,
        handler: GetJsonSchemaHandler,
    ) -> JsonSchemaValue:
        return handler(schema)


if TYPE_CHECKING:
    type PersistentMap[K, V] = Annotated[HashTrieMap[K, V], _PersistentMapPydantic]
    type PersistentSet[T] = Annotated[HashTrieSet[T], _PersistentSetPydantic]
else:
    type PersistentMap[K, V] = Annotated[Mapping[K, V], _PersistentMapPydantic]
    type PersistentSet[T] = Annotated[AbstractSet[T], _PersistentSetPydantic]


def empty_persistent_map[K, V]() -> HashTrieMap[K, V]:
    """Generic zero-cost empty persistent map helper for explicit construction."""
    return HashTrieMap()


def empty_persistent_set[T]() -> HashTrieSet[T]:
    """Generic zero-cost empty persistent set helper for explicit construction."""
    return HashTrieSet()


def empty_str_int_map() -> HashTrieMap[str, int]:
    """Concrete typed default_factory for PersistentMap[str, int] fields."""
    return HashTrieMap()


def empty_str_set() -> HashTrieSet[str]:
    """Concrete typed default_factory for PersistentSet[str] fields."""
    return HashTrieSet()


type FiniteFloat = Annotated[StrictFloat, Field(allow_inf_nan=False)]
type JsonScalar = StrictBool | StrictInt | FiniteFloat | StrictStr | None
type JsonValue = (
    JsonScalar | tuple[JsonValue, ...] | PersistentMap[StrictStr, JsonValue]
)


def _extract_string_aliases(alias: str | None, val_alias: object) -> tuple[str, ...]:
    found: list[str] = []
    if isinstance(alias, str) and alias:
        found.append(alias)
    if isinstance(val_alias, str) and val_alias:
        found.append(val_alias)
    elif isinstance(val_alias, AliasChoices):
        found.extend(
            item for item in val_alias.choices if isinstance(item, str) and item
        )
    return tuple(dict.fromkeys(found))


def _build_alias_owners(cls: type[BaseModel]) -> dict[str, set[str]]:
    owners: dict[str, set[str]] = {}
    for field_name, info in cls.model_fields.items():
        for alias in _extract_string_aliases(info.alias, info.validation_alias):
            if alias != field_name:
                owners.setdefault(alias, set()).add(field_name)
    return owners


def _resolve_single_key(
    cls: type[BaseModel],
    alias_owners: Mapping[str, set[str]],
    key: str,
) -> str:
    if key in cls.model_fields:
        if key in alias_owners:
            raise ValueError("ambiguous_field_and_alias_key")
        return key
    owners = alias_owners.get(key)
    if owners is None:
        raise ValueError("unknown_evolve_field")
    if len(owners) > 1:
        raise ValueError("ambiguous_shared_alias")
    return next(iter(owners))


def _resolve_canonical_updates(
    cls: type[BaseModel],
    updates: Mapping[str, object],
) -> dict[str, object]:
    alias_owners = _build_alias_owners(cls)
    resolved: dict[str, object] = {}
    for key, value in updates.items():
        canonical = _resolve_single_key(cls, alias_owners, key)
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
    class _FrozenModelMeta(ModelMetaclass):
        pass
else:
    _FrozenModelMeta = type(BaseModel)


class FrozenBase(BaseModel, metaclass=_FrozenModelMeta):
    """Tier-1 frozen Pydantic v2 base with validated defaults and safe evolve()."""

    model_config = ConfigDict(
        frozen=True,
        extra="forbid",
        validate_default=True,
        revalidate_instances="always",
        populate_by_name=True,
        str_strip_whitespace=False,
    )

    def evolve(self, **updates: object) -> Self:
        """Re-validate field-extracted state without model_copy or model_dump traps."""
        resolved = _resolve_canonical_updates(type(self), updates)
        base = {k: getattr(self, k) for k in type(self).model_fields}
        revalidated = type(self).model_validate(
            {**base, **resolved}, by_alias=False, by_name=True
        )
        preserved = set(self.model_fields_set) | set(resolved)
        object.__setattr__(revalidated, "__pydantic_fields_set__", preserved)
        return revalidated


class FrozenModel(FrozenBase):
    """Tier-2 strict deeply immutable domain base model."""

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


type KebabSlug = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True,
        min_length=1,
        max_length=64,
        pattern=r"^[a-z][a-z0-9]*(?:-[a-z0-9]+)*$",
    ),
]


def _normalize_python_sequence(
    value: object,
    handler: ValidatorFunctionWrapHandler,
    info: ValidationInfo,
) -> object:
    """WrapValidator bridging Python-mode list -> tuple without relaxing strict ints."""
    if info.mode == "python" and isinstance(value, list):
        return cast(object, handler(tuple(cast(Iterable[object], value))))
    return cast(object, handler(value))


def _parse_csv_tags(value: object) -> tuple[str, ...]:
    """PlainValidator for opaque CSV strings paired with explicit JSON Schema input."""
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


type FlexStrictTuple[T] = Annotated[
    tuple[T, ...],
    FailFast(),
    WrapValidator(_normalize_python_sequence),
]
type CsvTagTuple = Annotated[
    tuple[str, ...],
    PlainValidator(_parse_csv_tags, json_schema_input_type=str),
    PlainSerializer(
        _join_csv_tags,
        return_type=str,
        when_used="json-unless-none",
    ),
]


class LexicographicPolicy(FrozenModel):
    kind: Literal["lexicographic"] = "lexicographic"
    objectives: FlexStrictTuple[KebabSlug] = Field(min_length=1)

    @model_validator(mode="after")
    def _check_policy_context(self, info: ValidationInfo) -> Self:
        if len(set(self.objectives)) != len(self.objectives):
            raise ValueError("duplicate_objectives")
        ctx = info.context
        if isinstance(ctx, Mapping):
            allowed = cast(Mapping[object, object], ctx).get("allowed_objectives")
            if isinstance(allowed, frozenset) and not set(self.objectives).issubset(
                cast(frozenset[object], allowed)
            ):
                raise ValueError("disallowed_objective")
        return self


class ThresholdPolicy(FrozenModel):
    kind: Literal["threshold"] = "threshold"
    floor: Annotated[float, Field(ge=0.0, le=1.0, allow_inf_nan=False)]


type SelectionPolicy = Annotated[
    LexicographicPolicy | ThresholdPolicy,
    Field(discriminator="kind"),
]

POLICY_ADAPTER: Final[TypeAdapter[SelectionPolicy]] = TypeAdapter(SelectionPolicy)


def describe_policy(policy: SelectionPolicy) -> str:
    match policy:
        case LexicographicPolicy(objectives=objs):
            return f"lex:{','.join(objs)}"
        case ThresholdPolicy(floor=floor):
            return f"floor:{floor:.2f}"
    assert_never(policy)


class InlinePrompt(FrozenModel):
    markdown: StrictStr = Field(min_length=1)


class FilePrompt(FrozenModel):
    template_path: KebabSlug


def _select_prompt_source(raw: object) -> str | None:
    if isinstance(raw, Mapping):
        keys = cast(Mapping[object, object], raw)
        if "markdown" in keys:
            return "inline"
        if "template_path" in keys:
            return "file"
    if isinstance(raw, InlinePrompt):
        return "inline"
    if isinstance(raw, FilePrompt):
        return "file"
    return None


type PromptSource = Annotated[
    Annotated[InlinePrompt, Tag("inline")] | Annotated[FilePrompt, Tag("file")],
    Discriminator(_select_prompt_source),
]


@dataclass(frozen=True, slots=True, kw_only=True)
class ThresholdBuilder:
    """Trusted slotted fluent builder validated once in .build()."""

    floor: float = 0.5

    def with_floor(self, floor: float) -> ThresholdBuilder:
        return replace(self, floor=floor)

    def build(self) -> ThresholdPolicy:
        return ThresholdPolicy(floor=self.floor)


class LedgerSnapshot(FrozenModel):
    scores: PersistentMap[str, Annotated[int, Field(gt=0)]] = Field(
        default_factory=empty_str_int_map
    )
    tags: PersistentSet[str] = Field(default_factory=empty_str_set)
    labels: FrozenMap[str, str] = Field(default_factory=empty_str_map)


def export_policy_schema() -> str:
    """Deterministic Draft 2020-12 JSON Schema export via cached Final TypeAdapter."""
    raw_schema = POLICY_ADAPTER.json_schema(mode="validation", by_alias=True)
    doc: dict[str, object] = {
        "$schema": DRAFT_2020_12_URI,
        "title": "SelectionPolicy",
        **raw_schema,
    }
    return json.dumps(doc, indent=2, sort_keys=True) + "\n"
