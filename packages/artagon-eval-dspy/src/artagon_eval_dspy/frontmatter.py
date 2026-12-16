"""Strict YAML mapping parser for SKILL.md frontmatter."""

from __future__ import annotations

from collections.abc import Callable
from typing import Protocol, cast

import yaml


class _UniqueKeyLoader(yaml.SafeLoader):
    pass


class _DuplicateKeyError(yaml.YAMLError):
    pass


class _YamlMappingNode(Protocol):
    value: list[tuple[object, object]]


class _YamlConstructor(Protocol):
    def flatten_mapping(self, node: _YamlMappingNode) -> None: ...

    def construct_object(self, node: object, deep: bool = False) -> object: ...


def _construct_unique_mapping(
    loader: _YamlConstructor, node: _YamlMappingNode, deep: bool = False
) -> dict[object, object]:
    loader.flatten_mapping(node)
    result: dict[object, object] = {}
    for key_node, value_node in node.value:
        key = loader.construct_object(key_node, deep=deep)
        try:
            duplicate = key in result
        except TypeError as exc:
            raise _DuplicateKeyError from exc
        if duplicate:
            raise _DuplicateKeyError
        result[key] = loader.construct_object(value_node, deep=deep)
    return result


_register_unique_mapping = cast(
    Callable[
        [
            str,
            Callable[[_YamlConstructor, _YamlMappingNode], dict[object, object]],
        ],
        None,
    ],
    _UniqueKeyLoader.add_constructor,
)
_register_unique_mapping(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _construct_unique_mapping)


def parse_frontmatter_mapping(front: str) -> dict[str, object] | None:
    """Parse one mapping and reject duplicate keys, invalid YAML, and non-string keys."""
    loader: _UniqueKeyLoader | None = None
    try:
        loader = _UniqueKeyLoader(front)
        raw_value = cast(object, loader.get_single_data())
    except (
        TypeError,
        ValueError,
        LookupError,
        AttributeError,
        ArithmeticError,
        RecursionError,
        yaml.YAMLError,
    ):
        return None
    finally:
        if loader is not None:
            loader.dispose()
    if not isinstance(raw_value, dict):
        return None
    entries = cast(dict[object, object], raw_value)
    mapping: dict[str, object] = {}
    for raw_key, item in entries.items():
        if not isinstance(raw_key, str):
            return None
        mapping[raw_key] = item
    return mapping
