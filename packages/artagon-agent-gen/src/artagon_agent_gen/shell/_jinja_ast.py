"""Allowlisted Jinja2 filters, AST depth/include verification, loop fuel, and ReadRoot partials."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from functools import wraps
from types import MappingProxyType
from typing import Final, cast

from jinja2 import nodes
from jinja2.filters import FILTERS as JINJA_DEFAULT_FILTERS
from jinja2.visitor import NodeTransformer

from artagon_agent_gen.domain.errors import DomainError, ExitCode, ReasonCode
from artagon_agent_gen.domain.primitives import SafeRelPath
from artagon_agent_gen.domain.result import AgentResult, Error, ok, structural_details
from artagon_agent_gen.ports.filesystem import ReadFilesystemPort, ReadRoot
from artagon_agent_gen.shell._jinja_guards import (
    MAX_BINOP_BYTES,
    MAX_NESTING_DEPTH,
    MAX_RANGE_ITEMS,
    FuelMeter,
    TemplateBudgetError,
    check_value_size,
)

ALLOWLISTED_FILTER_NAMES: Final[frozenset[str]] = frozenset(
    {
        "abs",
        "batch",
        "capitalize",
        "d",
        "default",
        "dictsort",
        "e",
        "escape",
        "first",
        "float",
        "int",
        "items",
        "join",
        "last",
        "length",
        "list",
        "lower",
        "map",
        "max",
        "min",
        "reject",
        "rejectattr",
        "replace",
        "reverse",
        "round",
        "safe",
        "select",
        "selectattr",
        "slice",
        "sort",
        "string",
        "striptags",
        "sum",
        "title",
        "tojson",
        "trim",
        "truncate",
        "unique",
        "upper",
        "urlencode",
        "wordcount",
    }
)


def _wrap_filter(
    fn: Callable[..., object],
    meter: FuelMeter,
    max_bytes: int,
    max_items: int,
) -> Callable[..., object]:
    @wraps(fn)
    def _guarded(*args: object, **kwargs: object) -> object:
        meter.consume(1)
        result = fn(*args, **kwargs)
        check_value_size(result, max_bytes=max_bytes, max_items=max_items)
        return result

    return _guarded


def build_allowlisted_filters(
    meter: FuelMeter,
    *,
    max_bytes: int = MAX_BINOP_BYTES,
    max_items: int = MAX_RANGE_ITEMS,
) -> dict[str, Callable[..., object]]:
    """Construct a closed allowlisted filter dictionary with bounded amplification guards."""
    raw_defaults = cast("Mapping[str, Callable[..., object]]", JINJA_DEFAULT_FILTERS)
    return {
        name: _wrap_filter(raw_defaults[name], meter, max_bytes, max_items)
        for name in sorted(ALLOWLISTED_FILTER_NAMES)
        if name in raw_defaults
    }


def validate_ast_depth_and_includes(
    root: nodes.Template,
    *,
    max_depth: int = MAX_NESTING_DEPTH,
    allowed_partials: frozenset[str] = frozenset(),
) -> None:
    """Iteratively verify AST nesting depth <= `max_depth` and static registered includes."""
    stack: list[tuple[nodes.Node, int]] = [(root, 0)]
    while stack:
        node, depth = stack.pop()
        if depth > max_depth:
            raise TemplateBudgetError("Template exceeded maximum AST nesting depth")
        if isinstance(node, nodes.Include):
            if not isinstance(node.template, nodes.Const):
                raise TemplateBudgetError("Dynamic template include paths are forbidden")
            const_val = cast("object", node.template.value)
            if not isinstance(const_val, str):
                raise TemplateBudgetError("Dynamic template include paths are forbidden")
            if const_val not in allowed_partials:
                raise TemplateBudgetError("Template include references an unregistered partial")
        for child in node.iter_child_nodes():
            stack.append((child, depth + 1))


class _BoundedAstTransformer(NodeTransformer):
    """Rewrite loops for fuel metering and `~` (Concat) expressions for byte caps."""

    def __init__(self, fuel_helper: str, concat_helper: str) -> None:
        self._fuel_helper = fuel_helper
        self._concat_helper = concat_helper

    def visit_For(self, node: nodes.For) -> nodes.Node:
        visited = cast("nodes.For", self.generic_visit(node))
        visited.iter = nodes.Call(
            nodes.Name(self._fuel_helper, "load"),
            [visited.iter],
            [],
            None,
            None,
        )
        return visited

    def visit_Concat(self, node: nodes.Concat) -> nodes.Node:
        visited = cast("nodes.Concat", self.generic_visit(node))
        return nodes.Call(
            nodes.Name(self._concat_helper, "load"),
            [nodes.List(visited.nodes)],
            [],
            None,
            None,
        )


def instrument_for_loops(
    root: nodes.Template,
    helper_name: str,
    *,
    concat_helper_name: str | None = None,
) -> nodes.Template:
    """Wrap `nodes.For.iter` with fuel metering and optionally `nodes.Concat` with byte caps."""
    if concat_helper_name is not None:
        return cast(
            "nodes.Template",
            _BoundedAstTransformer(helper_name, concat_helper_name).visit(root),
        )
    stack: list[nodes.Node] = [root]
    while stack:
        node = stack.pop()
        if isinstance(node, nodes.For):
            node.iter = nodes.Call(
                nodes.Name(helper_name, "load"),
                [node.iter],
                [],
                None,
                None,
            )
        for child in node.iter_child_nodes():
            stack.append(child)
    return root


def load_read_root_partials(
    root: ReadRoot,
    fs: ReadFilesystemPort,
    partial_paths: Iterable[SafeRelPath],
) -> AgentResult[Mapping[str, str]]:
    """Pre-load template partials strictly through a confined ReadRoot capability."""
    loaded: dict[str, str] = {}
    for rel in partial_paths:
        snap_res = fs.read_snapshot(root, rel)
        if isinstance(snap_res, Error):
            return Error(snap_res.error)
        snap = snap_res.ok
        if not snap.exists or snap.content is None:
            return Error(
                DomainError(
                    "Template partial does not exist under confined ReadRoot",
                    exit_code=ExitCode.VALIDATION,
                    reason_code=ReasonCode.TEMPLATE_RENDER_ERROR,
                    details=structural_details(file=str(rel)),
                )
            )
        try:
            loaded[str(rel)] = snap.content.decode("utf-8")
        except UnicodeDecodeError:
            return Error(
                DomainError(
                    "Template partial is not valid UTF-8",
                    exit_code=ExitCode.VALIDATION,
                    reason_code=ReasonCode.TEMPLATE_RENDER_ERROR,
                    details=structural_details(file=str(rel)),
                )
            )
    return ok(MappingProxyType(loaded))


__all__ = [
    "ALLOWLISTED_FILTER_NAMES",
    "build_allowlisted_filters",
    "instrument_for_loops",
    "load_read_root_partials",
    "validate_ast_depth_and_includes",
]
