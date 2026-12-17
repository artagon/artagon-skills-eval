"""Bounded immutable sandboxed Jinja2 TemplatePort adapter with fuel, cap, and partial guards."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, MutableMapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Final, cast

from jinja2 import DictLoader, StrictUndefined, Template, meta
from jinja2.exceptions import SecurityError, TemplateError, TemplateSyntaxError
from jinja2.runtime import Context
from jinja2.sandbox import ImmutableSandboxedEnvironment

from artagon_agent_gen.domain.collections import JsonValue
from artagon_agent_gen.domain.errors import DomainError, ExitCode, ReasonCode
from artagon_agent_gen.domain.primitives import SafeRelPath
from artagon_agent_gen.domain.result import AgentResult, Error, ok, structural_details
from artagon_agent_gen.ports.filesystem import ReadFilesystemPort, ReadRoot
from artagon_agent_gen.shell._jinja_ast import (
    build_allowlisted_filters,
    instrument_for_loops,
    load_read_root_partials,
    validate_ast_depth_and_includes,
)
from artagon_agent_gen.shell._jinja_guards import (
    FORBIDDEN_STRING_METHODS,
    MAX_BINOP_BYTES,
    MAX_FUEL,
    MAX_MACRO_RECURSION,
    MAX_NESTING_DEPTH,
    MAX_OUTPUT_BYTES,
    MAX_RANGE_ITEMS,
    CappedWriter,
    FuelMeter,
    TemplateBudgetError,
    check_binop_operands,
    check_value_size,
    make_bounded_range,
    make_capped_concat,
    make_fuel_iter,
)

_FUEL_ITER_GLOBAL: Final[str] = "__ag_fuel_iter"
_CONCAT_GLOBAL: Final[str] = "__ag_capped_concat"
_EMPTY_PARTIALS: Final[Mapping[str, str]] = MappingProxyType({})


def _template_error(
    message: str,
    *,
    details: Mapping[str, JsonValue] | None = None,
) -> DomainError:
    return DomainError(
        message,
        exit_code=ExitCode.VALIDATION,
        reason_code=ReasonCode.TEMPLATE_RENDER_ERROR,
        details=details,
    )


def _extract_error_line(exc: BaseException) -> int | None:
    lineno = cast("object", getattr(exc, "lineno", None))
    if isinstance(lineno, int) and not isinstance(lineno, bool) and lineno >= 1:
        return lineno
    return None


class BoundedSandboxedEnvironment(ImmutableSandboxedEnvironment):
    """Hardened ImmutableSandboxedEnvironment with DictLoader partials, fuel, binop, and filter caps."""

    intercepted_binops: frozenset[str] = frozenset({"*", "**", "%", "~", "+"})

    def __init__(
        self,
        *,
        partials: Mapping[str, str] = _EMPTY_PARTIALS,
        max_fuel: int = MAX_FUEL,
        max_binop_bytes: int = MAX_BINOP_BYTES,
        max_range_items: int = MAX_RANGE_ITEMS,
        max_recursion: int = MAX_MACRO_RECURSION,
        trim_blocks: bool = True,
        lstrip_blocks: bool = True,
    ) -> None:
        self._partials: Mapping[str, str] = MappingProxyType(dict(partials))
        self._meter = FuelMeter(max_fuel=max_fuel, max_recursion=max_recursion)
        self._max_binop_bytes = max_binop_bytes
        self._max_range_items = max_range_items
        loader = DictLoader(dict(self._partials)) if self._partials else None
        super().__init__(
            loader=loader,
            undefined=StrictUndefined,
            autoescape=False,
            keep_trailing_newline=True,
            trim_blocks=trim_blocks,
            lstrip_blocks=lstrip_blocks,
        )
        globals_map = cast("MutableMapping[str, object]", self.globals)
        for banned in ("debug", "lipsum", "cycler", "namespace"):
            _ = globals_map.pop(banned, None)
        self._capped_concat = make_capped_concat(self._meter, max_bytes=max_binop_bytes)
        globals_map["range"] = make_bounded_range(self._meter, max_items=max_range_items)
        globals_map[_FUEL_ITER_GLOBAL] = make_fuel_iter(self._meter)
        globals_map[_CONCAT_GLOBAL] = self._capped_concat
        self.filters = build_allowlisted_filters(
            self._meter, max_bytes=max_binop_bytes, max_items=max_range_items
        )

    def concat(self, values: Iterable[str]) -> str:
        """Bounded Environment.concat implementation guarding capture blocks and macros."""
        return self._capped_concat(values)

    @property
    def meter(self) -> FuelMeter:
        return self._meter

    @property
    def registered_partials(self) -> frozenset[str]:
        return frozenset(self._partials.keys())

    def getattr(self, obj: object, attribute: str) -> object:
        self._meter.consume(1)
        if isinstance(obj, str) and attribute in FORBIDDEN_STRING_METHODS:
            raise TemplateBudgetError("String format methods are disabled in sandboxed templates")
        return cast("object", super().getattr(obj, attribute))

    def getitem(self, obj: object, argument: str | int) -> object:
        self._meter.consume(1)
        return cast("object", super().getitem(obj, argument))

    def call_binop(
        self,
        context: Context,
        operator: str,
        left: object,
        right: object,
    ) -> object:
        self._meter.consume(1)
        check_binop_operands(
            operator, left, right, max_bytes=self._max_binop_bytes, max_items=self._max_range_items
        )
        result = cast("object", super().call_binop(context, operator, left, right))
        check_value_size(result, max_bytes=self._max_binop_bytes, max_items=self._max_range_items)
        return result

    def call(
        self,
        _SandboxedEnvironment__context: Context,
        _SandboxedEnvironment__obj: object,
        *args: object,
        **kwargs: object,
    ) -> object:
        self._meter.enter_call()
        try:
            result = cast(
                "object",
                super().call(
                    _SandboxedEnvironment__context, _SandboxedEnvironment__obj, *args, **kwargs
                ),
            )
            check_value_size(
                result, max_bytes=self._max_binop_bytes, max_items=self._max_range_items
            )
            return result
        finally:
            self._meter.exit_call()


@dataclass(frozen=True, slots=True, kw_only=True)
class StrictJinjaTemplateAdapter:
    """Sandboxed Jinja2 adapter constructing a fresh BoundedSandboxedEnvironment per render."""

    trim_blocks: bool = True
    lstrip_blocks: bool = True
    partials: Mapping[str, str] = field(default_factory=lambda: _EMPTY_PARTIALS)
    max_fuel: int = MAX_FUEL
    max_output_bytes: int = MAX_OUTPUT_BYTES
    max_binop_bytes: int = MAX_BINOP_BYTES
    max_range_items: int = MAX_RANGE_ITEMS
    max_nesting_depth: int = MAX_NESTING_DEPTH
    max_macro_recursion: int = MAX_MACRO_RECURSION

    @classmethod
    def from_read_root_partials(
        cls,
        root: ReadRoot,
        fs: ReadFilesystemPort,
        partial_paths: Iterable[SafeRelPath],
        *,
        trim_blocks: bool = True,
        lstrip_blocks: bool = True,
    ) -> AgentResult[StrictJinjaTemplateAdapter]:
        """Pre-load template partials strictly via ReadRoot into an in-memory DictLoader."""
        loaded = load_read_root_partials(root, fs, partial_paths)
        if isinstance(loaded, Error):
            return Error(loaded.error)
        return ok(cls(trim_blocks=trim_blocks, lstrip_blocks=lstrip_blocks, partials=loaded.ok))

    def _build_environment(self) -> BoundedSandboxedEnvironment:
        return BoundedSandboxedEnvironment(
            partials=self.partials,
            max_fuel=self.max_fuel,
            max_binop_bytes=self.max_binop_bytes,
            max_range_items=self.max_range_items,
            max_recursion=self.max_macro_recursion,
            trim_blocks=self.trim_blocks,
            lstrip_blocks=self.lstrip_blocks,
        )

    def _compile_checked_template(
        self,
        env: BoundedSandboxedEnvironment,
        template: str,
        variables: Mapping[str, object],
    ) -> Template:
        try:
            parsed = env.parse(template)
        except TemplateSyntaxError as exc:
            line = _extract_error_line(exc)
            raise _template_error(
                "Template syntax is invalid",
                details=structural_details(line=line) if line is not None else None,
            ) from exc
        except (SecurityError, TemplateError) as exc:
            raise _template_error("Template syntax is invalid") from exc

        validate_ast_depth_and_includes(
            parsed, max_depth=self.max_nesting_depth, allowed_partials=env.registered_partials
        )
        undeclared = meta.find_undeclared_variables(parsed)
        missing = sorted(undeclared - (set(variables.keys()) | set(env.globals.keys())))
        if missing:
            raise _template_error(
                "Template references undeclared variable(s)",
                details=structural_details(undeclared_vars=missing),
            )
        instrumented = instrument_for_loops(
            parsed, _FUEL_ITER_GLOBAL, concat_helper_name=_CONCAT_GLOBAL
        )
        code = env.compile(instrumented, raw=False)
        return env.template_class.from_code(env, code, dict(env.globals), None)

    def render_rich(self, template: str, variables: Mapping[str, object]) -> str:
        """Render a template against a structured context with fuel, depth, and byte caps."""
        env = self._build_environment()
        try:
            compiled = self._compile_checked_template(env, template, variables)
            writer = CappedWriter(max_bytes=self.max_output_bytes)
            for chunk in compiled.generate(dict(variables)):
                env.meter.consume(1)
                writer.write(chunk)
            return writer.getvalue()
        except DomainError:
            raise
        except TemplateBudgetError as exc:
            raise _template_error(str(exc)) from exc
        except SecurityError as exc:
            raise _template_error("Template violated sandbox security policy") from exc
        except TemplateError as exc:
            line = _extract_error_line(exc)
            raise _template_error(
                "Template rendering failed",
                details=structural_details(line=line) if line is not None else None,
            ) from exc
        except RecursionError as exc:
            raise _template_error("Template exceeded macro/call recursion limit") from exc

    def render(self, template: str, variables: Mapping[str, str]) -> str:
        """Render a template against string variables (TemplatePort contract)."""
        return self.render_rich(template, variables)


__all__ = [
    "MAX_BINOP_BYTES",
    "MAX_FUEL",
    "MAX_MACRO_RECURSION",
    "MAX_NESTING_DEPTH",
    "MAX_OUTPUT_BYTES",
    "MAX_RANGE_ITEMS",
    "BoundedSandboxedEnvironment",
    "CappedWriter",
    "StrictJinjaTemplateAdapter",
]
