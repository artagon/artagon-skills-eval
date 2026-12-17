"""Bounded YAML SafeLoader enforcing depth, expanded node budget, and unique decoded keys."""

from __future__ import annotations

from collections.abc import Callable
from typing import Final, Protocol, cast

import yaml

from artagon_agent_gen.domain.errors import DomainError, ExitCode, ReasonCode

MAX_YAML_DEPTH: Final[int] = 32
MAX_YAML_NODES: Final[int] = 4_096

_YAML_ERRORS: Final[tuple[type[BaseException], ...]] = (
    TypeError,
    ValueError,
    LookupError,
    AttributeError,
    ArithmeticError,
    RecursionError,
    yaml.YAMLError,
)


class _StrictSafeLoader(yaml.SafeLoader):
    """YAML SafeLoader subclass enforcing scalar-only unique decoded string mapping keys."""


class _YamlConstructor(Protocol):
    def construct_object(self, node: object, deep: bool = False) -> object: ...


def _construct_unique_mapping(
    loader: _YamlConstructor,
    node: yaml.MappingNode,
    deep: bool = False,
) -> dict[object, object]:
    out: dict[object, object] = {}
    for k_node, v_node in cast("list[tuple[yaml.Node, yaml.Node]]", node.value):
        if not isinstance(k_node, yaml.ScalarNode):
            raise yaml.constructor.ConstructorError(
                None, None, "non-scalar mapping key is forbidden", k_node.start_mark
            )
        key = loader.construct_object(k_node, deep=True)
        if not isinstance(key, str):
            raise yaml.constructor.ConstructorError(
                None, None, "mapping key must decode to a string", k_node.start_mark
            )
        if key in out:
            raise yaml.constructor.ConstructorError(
                None, None, "duplicate mapping key", k_node.start_mark
            )
        out[key] = loader.construct_object(v_node, deep=deep)
    return out


cast(
    "Callable[[str, Callable[[_YamlConstructor, yaml.MappingNode], dict[object, object]]], None]",
    _StrictSafeLoader.add_constructor,
)(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _construct_unique_mapping)


def _node_budget_ok(node: yaml.Node, active: set[int], depth: int, budget: list[int]) -> bool:
    nid = id(node)
    if nid in active or depth > MAX_YAML_DEPTH or budget[0] <= 0:
        return False
    budget[0] -= 1
    active.add(nid)
    ok = _children_budget_ok(node, active, depth + 1, budget)
    active.remove(nid)
    return ok


def _children_budget_ok(node: yaml.Node, active: set[int], depth: int, budget: list[int]) -> bool:
    if isinstance(node, yaml.MappingNode):
        for k_node, v_node in cast("list[tuple[yaml.Node, yaml.Node]]", node.value):
            if (
                not isinstance(k_node, yaml.ScalarNode)
                or not _node_budget_ok(k_node, active, depth, budget)
                or not _node_budget_ok(v_node, active, depth, budget)
            ):
                return False
        return True
    if isinstance(node, yaml.SequenceNode):
        return all(
            _node_budget_ok(child, active, depth, budget)
            for child in cast("list[yaml.Node]", node.value)
        )
    return True


def _compose_single_mapping(text: str, source_label: str) -> yaml.MappingNode:
    nodes: list[yaml.Node | None] = []
    for item in yaml.compose_all(text, Loader=yaml.SafeLoader):
        nodes.append(item)
        if len(nodes) > 1:
            raise DomainError(
                f"Multiple YAML documents are forbidden in {source_label}",
                exit_code=ExitCode.VALIDATION,
                reason_code=ReasonCode.SCHEMA_PARSE_ERROR,
            )
    if not nodes or not isinstance(nodes[0], yaml.MappingNode):
        raise DomainError(
            f"YAML root must be a single mapping in {source_label}",
            exit_code=ExitCode.VALIDATION,
            reason_code=ReasonCode.SCHEMA_PARSE_ERROR,
        )
    return nodes[0]


def _load_strict_raw(text: str, source_label: str) -> object:
    try:
        root_node = _compose_single_mapping(text, source_label)
    except _YAML_ERRORS as exc:
        raise DomainError(
            f"Invalid or unsafe YAML mapping in {source_label}",
            exit_code=ExitCode.VALIDATION,
            reason_code=ReasonCode.SCHEMA_PARSE_ERROR,
        ) from exc
    if not _node_budget_ok(root_node, set(), 0, [MAX_YAML_NODES]):
        raise DomainError(
            f"YAML nesting depth or node expansion limit exceeded in {source_label}",
            exit_code=ExitCode.VALIDATION,
            reason_code=ReasonCode.SCHEMA_PARSE_ERROR,
        )
    loader = _StrictSafeLoader(text)
    try:
        return cast("object", loader.get_single_data())
    except _YAML_ERRORS as exc:
        raise DomainError(
            f"Invalid or unsafe YAML mapping in {source_label}",
            exit_code=ExitCode.VALIDATION,
            reason_code=ReasonCode.SCHEMA_PARSE_ERROR,
        ) from exc
    finally:
        loader.dispose()


def parse_strict_yaml_mapping(text: str, *, source_label: str) -> dict[str, object]:
    """Parse bounded YAML mapping with depth/node limits, scalar keys, and unique decoded keys."""
    raw = _load_strict_raw(text, source_label)
    if not isinstance(raw, dict):
        raise DomainError(
            f"YAML root must be a mapping in {source_label}",
            exit_code=ExitCode.VALIDATION,
            reason_code=ReasonCode.SCHEMA_PARSE_ERROR,
        )
    entries = cast("dict[object, object]", raw)
    return {str(k): v for k, v in entries.items()}


__all__ = [
    "MAX_YAML_DEPTH",
    "MAX_YAML_NODES",
    "parse_strict_yaml_mapping",
]
