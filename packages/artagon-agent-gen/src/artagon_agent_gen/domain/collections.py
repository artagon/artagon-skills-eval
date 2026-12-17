"""Tier-2 persistent collections (rpds-py), sorted unique tuples, and finite JsonValue."""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping, Set as AbstractSet
from typing import Annotated, cast, get_args

from pydantic import (
    AfterValidator,
    BaseModel,
    GetCoreSchemaHandler,
    StrictBool,
    StrictInt,
    StrictStr,
)
from pydantic_core import core_schema
from rpds import HashTrieMap, HashTrieSet

from artagon_agent_gen.domain.base import FiniteFloat


def _coerce_mapping_for_validation(value: object) -> object:
    """Convert HashTrieMap or generic Mapping to dict before strict dict_schema validation."""
    if isinstance(value, dict):
        return cast("dict[object, object]", value)
    if isinstance(value, Mapping):
        mapping = cast("Mapping[object, object]", value)
        return dict(mapping.items())
    return value


def _coerce_set_for_validation(value: object) -> object:
    """Convert HashTrieSet or frozenset to set before strict set_schema validation."""
    if isinstance(value, set):
        return cast("set[object]", value)
    if isinstance(value, (frozenset, HashTrieSet, AbstractSet)):
        items = cast("AbstractSet[object]", value)
        return set(items)
    return value


def _to_hash_trie_map(value: Mapping[object, object]) -> HashTrieMap[object, object]:
    return HashTrieMap(value)


def _to_hash_trie_set(value: AbstractSet[object]) -> HashTrieSet[object]:
    return HashTrieSet(value)


def _to_sorted_plain_dict(value: Mapping[object, object]) -> dict[object, object]:
    ordered = sorted(
        value.items(),
        key=lambda item: (type(item[0]).__qualname__, str(item[0])),
    )
    return dict(ordered)


def _normalize_collection_for_sort(item: object) -> object | None:
    if isinstance(item, Mapping):
        mapping = cast("Mapping[object, object]", item)
        return {str(k): _normalize_for_sort(v) for k, v in mapping.items()}
    if isinstance(item, (list, tuple)):
        seq = cast("Iterable[object]", item)
        return [_normalize_for_sort(elem) for elem in seq]
    if isinstance(item, (set, frozenset, HashTrieSet)):
        items = cast("Iterable[object]", item)
        return sorted((_normalize_for_sort(elem) for elem in items), key=_sort_json_str)
    return None


def _normalize_for_sort(item: object) -> object:
    if isinstance(item, BaseModel):
        return _normalize_for_sort(item.model_dump(mode="json"))
    if item is None or isinstance(item, (str, int, float, bool)):
        return item
    normalized = _normalize_collection_for_sort(item)
    return str(item) if normalized is None else normalized


def _sort_json_str(value: object) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"))


def _canonical_wire_sort_key(item: object) -> tuple[str, str]:
    normalized = _normalize_for_sort(item)
    return (type(item).__qualname__, _sort_json_str(normalized))


def _serialize_persistent_set(value: AbstractSet[object]) -> list[object]:
    return sorted(value, key=_canonical_wire_sort_key)


class _PersistentMapPydantic:
    """Boundary-validated rpds.HashTrieMap adapter (zero explicit Any)."""

    @classmethod
    def __get_pydantic_core_schema__(
        cls,
        source_type: object,
        handler: GetCoreSchemaHandler,
    ) -> core_schema.CoreSchema:
        args = get_args(source_type)
        key_type: object = args[0] if len(args) == 2 else object
        val_type: object = args[1] if len(args) == 2 else object
        typed_dict = core_schema.dict_schema(
            keys_schema=handler.generate_schema(key_type),
            values_schema=handler.generate_schema(val_type),
        )
        json_branch = core_schema.no_info_after_validator_function(
            _to_hash_trie_map,
            typed_dict,
        )
        python_branch = core_schema.no_info_after_validator_function(
            _to_hash_trie_map,
            core_schema.no_info_before_validator_function(
                _coerce_mapping_for_validation,
                typed_dict,
            ),
        )
        return core_schema.json_or_python_schema(
            json_schema=json_branch,
            python_schema=python_branch,
            serialization=core_schema.plain_serializer_function_ser_schema(
                _to_sorted_plain_dict,
                info_arg=False,
                return_schema=typed_dict,
            ),
        )


class _PersistentSetPydantic:
    """Boundary-validated rpds.HashTrieSet adapter (zero explicit Any)."""

    @classmethod
    def __get_pydantic_core_schema__(
        cls,
        source_type: object,
        handler: GetCoreSchemaHandler,
    ) -> core_schema.CoreSchema:
        args = get_args(source_type)
        elem_type: object = args[0] if len(args) == 1 else object
        elem_schema = handler.generate_schema(elem_type)
        typed_set = core_schema.set_schema(items_schema=elem_schema)
        json_branch = core_schema.no_info_after_validator_function(
            _to_hash_trie_set,
            typed_set,
        )
        python_branch = core_schema.no_info_after_validator_function(
            _to_hash_trie_set,
            core_schema.no_info_before_validator_function(
                _coerce_set_for_validation,
                typed_set,
            ),
        )
        return core_schema.json_or_python_schema(
            json_schema=json_branch,
            python_schema=python_branch,
            serialization=core_schema.plain_serializer_function_ser_schema(
                _serialize_persistent_set,
                info_arg=False,
                return_schema=core_schema.list_schema(items_schema=elem_schema),
            ),
        )


type PersistentMap[K, V] = Annotated[Mapping[K, V], _PersistentMapPydantic]
type PersistentSet[T] = Annotated[AbstractSet[T], _PersistentSetPydantic]


def _as_trie_map[K, V](mapping: Mapping[K, V]) -> HashTrieMap[K, V]:
    if isinstance(mapping, HashTrieMap):
        return mapping
    return HashTrieMap(mapping)


def pmap_empty[K, V]() -> PersistentMap[K, V]:
    """Return an empty persistent HashTrieMap."""
    return cast("HashTrieMap[K, V]", HashTrieMap())


def pmap_from[K, V](
    items: Mapping[K, V] | Iterable[tuple[K, V]],
) -> PersistentMap[K, V]:
    """Construct a persistent HashTrieMap from a mapping or key-value iterable."""
    if isinstance(items, HashTrieMap):
        return cast("HashTrieMap[K, V]", items)
    return HashTrieMap(items)


def pmap_set[K, V](mapping: Mapping[K, V], key: K, value: V) -> PersistentMap[K, V]:
    """Return a new persistent map with ``key`` bound to ``value``."""
    return _as_trie_map(mapping).insert(key, value)


def pmap_delete[K, V](mapping: Mapping[K, V], key: K) -> PersistentMap[K, V]:
    """Return a new persistent map without ``key``."""
    return _as_trie_map(mapping).discard(key)


def pmap_merge[K, V](
    base: Mapping[K, V],
    overlay: Mapping[K, V],
) -> PersistentMap[K, V]:
    """Return a new persistent map merging ``overlay`` keys over ``base``."""
    return _as_trie_map(base).update(overlay)


def pset_empty[T]() -> PersistentSet[T]:
    """Return an empty persistent HashTrieSet."""
    return cast("HashTrieSet[T]", HashTrieSet())


def pset_from[T](items: Iterable[T]) -> PersistentSet[T]:
    """Construct a persistent HashTrieSet from an iterable."""
    if isinstance(items, HashTrieSet):
        return items
    return HashTrieSet(items)


def pset_add[T](values: AbstractSet[T], item: T) -> PersistentSet[T]:
    """Return a new persistent set containing ``item``."""
    trie = values if isinstance(values, HashTrieSet) else HashTrieSet(values)
    return trie.insert(item)


def sort_unique_strs(values: Iterable[str]) -> tuple[str, ...]:
    """Deduplicate and canonically sort string tuples for PYTHONHASHSEED determinism."""
    return tuple(sorted(set(values)))


type SortedUniqueStrTuple = Annotated[tuple[str, ...], AfterValidator(sort_unique_strs)]

type JsonScalar = StrictBool | StrictInt | FiniteFloat | StrictStr | None
type JsonValue = JsonScalar | tuple[JsonValue, ...] | PersistentMap[StrictStr, JsonValue]


def thaw_json_value(value: JsonValue) -> object:
    """Convert a closed JsonValue into deterministic plain JSON builtins."""
    if isinstance(value, Mapping):
        ordered = sorted(value.items(), key=lambda kv: kv[0])
        return {k: thaw_json_value(v) for k, v in ordered}
    if isinstance(value, tuple):
        return [thaw_json_value(item) for item in value]
    return value


__all__ = [
    "FiniteFloat",
    "JsonScalar",
    "JsonValue",
    "PersistentMap",
    "PersistentSet",
    "SortedUniqueStrTuple",
    "pmap_delete",
    "pmap_empty",
    "pmap_from",
    "pmap_merge",
    "pmap_set",
    "pset_add",
    "pset_empty",
    "pset_from",
    "sort_unique_strs",
    "thaw_json_value",
]
