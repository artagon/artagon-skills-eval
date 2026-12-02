"""Strict deeply-frozen Pydantic v2 base and rpds-py persistent container bridges."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Set as AbstractSet
from typing import TYPE_CHECKING, Annotated, Never, Self, TypeGuard, dataclass_transform, get_args

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    GetCoreSchemaHandler,
    GetJsonSchemaHandler,
    PrivateAttr,
)
from pydantic.json_schema import JsonSchemaValue
from pydantic_core import CoreSchema, core_schema
from rpds import HashTrieMap, HashTrieSet


def _is_trie_map(value: object) -> TypeGuard[HashTrieMap[object, object]]:
    return isinstance(value, HashTrieMap)


def _is_obj_mapping(value: object) -> TypeGuard[Mapping[object, object]]:
    return isinstance(value, Mapping)


def _is_trie_set(value: object) -> TypeGuard[HashTrieSet[object]]:
    return isinstance(value, HashTrieSet)


def _is_obj_seq(value: object) -> TypeGuard[frozenset[object] | tuple[object, ...] | list[object]]:
    return isinstance(value, (frozenset, tuple, list))


def _unwrap_mapping(value: object) -> object:
    if _is_trie_map(value):
        return dict(value.items())
    return value


def _from_mapping(value: object) -> HashTrieMap[object, object]:
    if _is_trie_map(value):
        return value
    if _is_obj_mapping(value):
        return HashTrieMap(value)
    msg = f"Expected Mapping or HashTrieMap, got {type(value).__name__}"
    raise ValueError(msg)


def _serialize_map(
    value: HashTrieMap[object, object],
    handler: Callable[[object], object],
    info: core_schema.SerializationInfo[object],
) -> object:
    if info.mode != "json":
        return value
    ordered = {k: value[k] for k in sorted(value.keys(), key=str)}
    return handler(ordered)


def _unwrap_set(value: object) -> object:
    if _is_trie_set(value):
        return list(value)
    return value


def _from_iterable(value: object) -> HashTrieSet[object]:
    if _is_trie_set(value):
        return value
    if _is_obj_seq(value):
        return HashTrieSet(value)
    msg = f"Expected HashTrieSet or sequence, got {type(value).__name__}"
    raise ValueError(msg)


def _serialize_set(
    value: HashTrieSet[object],
    handler: Callable[[object], object],
    info: core_schema.SerializationInfo[object],
) -> object:
    if info.mode != "json":
        return value
    return handler(sorted(value, key=str))


def _is_json_or_python(schema: CoreSchema) -> TypeGuard[core_schema.JsonOrPythonSchema]:
    return bool(schema["type"] == "json-or-python")


def _is_union_schema(schema: CoreSchema) -> TypeGuard[core_schema.UnionSchema]:
    return bool(schema["type"] == "union")


def _unwrap_json_union_schema(schema: CoreSchema) -> CoreSchema:
    if _is_json_or_python(schema):
        inner = schema["json_schema"]
        if _is_union_schema(inner) and inner["choices"]:
            first = inner["choices"][0]
            if not isinstance(first, tuple):
                return first
    return schema


class _HashTrieMapPydanticAnnotation:
    """Pydantic v2 core-schema & JSON-schema bridge for rpds.HashTrieMap[K, V]."""

    @classmethod
    def __get_pydantic_core_schema__(
        cls,
        source_type: object,
        handler: GetCoreSchemaHandler,
    ) -> CoreSchema:
        args = get_args(source_type)
        key_schema = (
            handler.generate_schema(args[0]) if len(args) >= 1 else core_schema.str_schema()
        )
        val_schema = (
            handler.generate_schema(args[1]) if len(args) >= 2 else core_schema.any_schema()
        )

        dict_schema = core_schema.dict_schema(keys_schema=key_schema, values_schema=val_schema)
        json_direct = core_schema.no_info_after_validator_function(_from_mapping, dict_schema)
        python_schema = core_schema.no_info_after_validator_function(
            _from_mapping,
            core_schema.no_info_before_validator_function(_unwrap_mapping, dict_schema),
        )
        json_schema = core_schema.union_schema([json_direct, python_schema])

        return core_schema.json_or_python_schema(
            json_schema=json_schema,
            python_schema=python_schema,
            serialization=core_schema.wrap_serializer_function_ser_schema(
                _serialize_map,
                schema=dict_schema,
                info_arg=True,
                when_used="unless-none",
            ),
        )

    @classmethod
    def __get_pydantic_json_schema__(
        cls,
        schema: CoreSchema,
        handler: GetJsonSchemaHandler,
    ) -> JsonSchemaValue:
        return handler(_unwrap_json_union_schema(schema))


class _HashTrieSetPydanticAnnotation:
    """Pydantic v2 core-schema & JSON-schema bridge for rpds.HashTrieSet[T]."""

    @classmethod
    def __get_pydantic_core_schema__(
        cls,
        source_type: object,
        handler: GetCoreSchemaHandler,
    ) -> CoreSchema:
        args = get_args(source_type)
        item_schema = handler.generate_schema(args[0]) if args else core_schema.str_schema()
        seq_schema = core_schema.list_schema(items_schema=item_schema)
        json_direct = core_schema.no_info_after_validator_function(_from_iterable, seq_schema)
        python_schema = core_schema.no_info_after_validator_function(
            _from_iterable,
            core_schema.no_info_before_validator_function(_unwrap_set, seq_schema),
        )
        json_schema = core_schema.union_schema([json_direct, python_schema])

        return core_schema.json_or_python_schema(
            json_schema=json_schema,
            python_schema=python_schema,
            serialization=core_schema.wrap_serializer_function_ser_schema(
                _serialize_set,
                schema=seq_schema,
                info_arg=True,
                when_used="unless-none",
            ),
        )

    @classmethod
    def __get_pydantic_json_schema__(
        cls,
        schema: CoreSchema,
        handler: GetJsonSchemaHandler,
    ) -> JsonSchemaValue:
        return handler(_unwrap_json_union_schema(schema))


# PyO3 rpds.HashTrieMap / HashTrieSet provide generic .pyi stubs for static checkers
# but are not subscriptable at runtime; Mapping/AbstractSet preserve runtime type args
# for Pydantic v2 schema generation while keeping HashTrieMap/HashTrieSet statically.
if TYPE_CHECKING:
    type PersistentMap[K, V] = Annotated[HashTrieMap[K, V], _HashTrieMapPydanticAnnotation]
    type PersistentSet[T] = Annotated[HashTrieSet[T], _HashTrieSetPydanticAnnotation]
else:
    type PersistentMap[K, V] = Annotated[Mapping[K, V], _HashTrieMapPydanticAnnotation]
    type PersistentSet[T] = Annotated[AbstractSet[T], _HashTrieSetPydanticAnnotation]


def empty_persistent_map() -> HashTrieMap[Never, Never]:
    """Typed zero-cost empty persistent map factory for Pydantic Field(default_factory=...)."""
    return HashTrieMap()


def empty_persistent_set() -> HashTrieSet[Never]:
    """Typed zero-cost empty persistent set factory for Pydantic Field(default_factory=...)."""
    return HashTrieSet()


type JsonScalar = str | int | float | bool | None
type JsonValue = JsonScalar | tuple[JsonValue, ...] | PersistentMap[str, JsonValue]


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


class FrozenModel(BaseModel, metaclass=_FrozenModelMeta):
    """Strict, deeply immutable domain base with validated fluent evolution."""

    model_config = ConfigDict(
        frozen=True,
        extra="forbid",
        strict=True,
        validate_default=True,
        populate_by_name=True,
        arbitrary_types_allowed=False,
    )

    def _evolve(self, **updates: object) -> Self:
        """Return a new validated frozen instance without bypassing @model_validator hooks."""
        state: dict[str, object] = {
            field_name: getattr(self, field_name) for field_name in type(self).model_fields
        }
        state.update(updates)
        return type(self).model_validate(state)
