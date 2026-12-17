"""Resource guards, bounded range, fuel meter, and binop bounds for Jinja2 sandbox."""

from __future__ import annotations

import math
from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass, field
from typing import Final, cast

from jinja2.exceptions import SecurityError

MAX_FUEL: Final[int] = 100_000
MAX_OUTPUT_BYTES: Final[int] = 1_048_576
MAX_BINOP_BYTES: Final[int] = 1_048_576
MAX_RANGE_ITEMS: Final[int] = 10_000
MAX_NESTING_DEPTH: Final[int] = 64
MAX_MACRO_RECURSION: Final[int] = 64
MAX_EXPONENT: Final[int] = 1024
MAX_POWER_BITS: Final[int] = 8192
FORBIDDEN_STRING_METHODS: Final[frozenset[str]] = frozenset({"format", "format_map"})


class TemplateBudgetError(SecurityError):
    """Raised when a template exceeds fuel, recursion, AST depth, binop, or output caps."""


@dataclass(slots=True)
class FuelMeter:
    """Mutable per-render step/fuel and recursion-depth tracker."""

    max_fuel: int = MAX_FUEL
    used: int = 0
    call_depth: int = 0
    max_recursion: int = MAX_MACRO_RECURSION

    def consume(self, cost: int = 1) -> None:
        self.used += cost
        if self.used > self.max_fuel:
            raise TemplateBudgetError("Template exceeded execution fuel budget")

    def enter_call(self) -> None:
        self.consume(1)
        self.call_depth += 1
        if self.call_depth > self.max_recursion:
            self.call_depth -= 1
            raise TemplateBudgetError("Template exceeded macro/call recursion limit")

    def exit_call(self) -> None:
        self.call_depth = max(0, self.call_depth - 1)


@dataclass(slots=True)
class CappedWriter:
    """Streaming UTF-8 byte accumulator rejecting outputs exceeding `max_bytes`."""

    max_bytes: int = MAX_OUTPUT_BYTES
    _chunks: list[str] = field(default_factory=list)
    _byte_count: int = 0

    @property
    def byte_count(self) -> int:
        return self._byte_count

    def write(self, chunk: str) -> None:
        size = len(chunk.encode("utf-8", errors="surrogatepass"))
        self._byte_count += size
        if self._byte_count > self.max_bytes:
            raise TemplateBudgetError("Rendered template exceeded maximum output byte cap")
        self._chunks.append(chunk)

    def getvalue(self) -> str:
        return "".join(self._chunks)


def check_value_size(
    value: object,
    *,
    max_bytes: int = MAX_BINOP_BYTES,
    max_items: int = MAX_RANGE_ITEMS,
) -> None:
    """Reject oversized intermediate strings, bytes, or sequences."""
    if isinstance(value, str):
        if len(value.encode("utf-8", errors="surrogatepass")) > max_bytes:
            raise TemplateBudgetError("Template intermediate string exceeded size cap")
        return
    if isinstance(value, (bytes, bytearray)):
        if len(value) > max_bytes:
            raise TemplateBudgetError("Template intermediate bytes exceeded size cap")
        return
    if (
        isinstance(value, (list, tuple, set, frozenset, dict))
        and len(cast("Sequence[object]", value)) > max_items
    ):
        raise TemplateBudgetError("Template intermediate collection exceeded item cap")


def _is_strict_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _check_mul_bounds(left: object, right: object, max_bytes: int, max_items: int) -> None:
    seq, count = (left, right) if _is_strict_int(right) else (right, left)
    if not _is_strict_int(count):
        return
    repeat = cast("int", count)
    if repeat <= 0:
        return
    if (
        isinstance(seq, str)
        and len(seq.encode("utf-8", errors="surrogatepass")) * repeat > max_bytes
    ):
        raise TemplateBudgetError("Template string repetition exceeded size cap")
    if isinstance(seq, (bytes, bytearray)) and len(seq) * repeat > max_bytes:
        raise TemplateBudgetError("Template bytes repetition exceeded size cap")
    if isinstance(seq, (list, tuple)) and len(cast("Sequence[object]", seq)) * repeat > max_items:
        raise TemplateBudgetError("Template sequence repetition exceeded item cap")


def _is_strict_num(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _check_pow_bounds(left: object, right: object) -> None:
    if not (_is_strict_num(left) and _is_strict_num(right)):
        return
    base = cast("int | float", left)
    exp = cast("int | float", right)
    if abs(exp) > MAX_EXPONENT:
        raise TemplateBudgetError("Template exponentiation exceeded exponent cap")
    if exp <= 0 or abs(base) <= 1:
        return
    est_bits = (
        base.bit_length() * exp
        if isinstance(base, int) and isinstance(exp, int)
        else math.log2(abs(base)) * exp
    )
    if est_bits > MAX_POWER_BITS:
        raise TemplateBudgetError("Template exponentiation exceeded bit-width cap")


def _check_concat_bounds(left: object, right: object, max_bytes: int, max_items: int) -> None:
    if isinstance(left, str) and isinstance(right, str):
        total = len(left.encode("utf-8", errors="surrogatepass")) + len(
            right.encode("utf-8", errors="surrogatepass")
        )
        if total > max_bytes:
            raise TemplateBudgetError("Template string concatenation exceeded size cap")
    elif isinstance(left, (list, tuple)) and isinstance(right, (list, tuple)):
        total_len = len(cast("Sequence[object]", left)) + len(cast("Sequence[object]", right))
        if total_len > max_items:
            raise TemplateBudgetError("Template sequence concatenation exceeded item cap")


def check_binop_operands(
    operator: str,
    left: object,
    right: object,
    *,
    max_bytes: int = MAX_BINOP_BYTES,
    max_items: int = MAX_RANGE_ITEMS,
) -> None:
    """Enforce pre-evaluation bounds on `*`, `**`, `%`, `~`, and `+` template operators."""
    if operator == "*":
        _check_mul_bounds(left, right, max_bytes, max_items)
    elif operator == "**":
        _check_pow_bounds(left, right)
    elif operator == "%" and isinstance(left, (str, bytes, bytearray)):
        raise TemplateBudgetError("Percent string formatting is disabled in sandboxed templates")
    elif operator in ("~", "+"):
        _check_concat_bounds(left, right, max_bytes, max_items)


class _BoundedRange:
    """Fuel-metered, length-capped immutable range wrapper supporting `len()` and iteration."""

    __slots__ = ("_meter", "_rng")

    def __init__(self, rng: range, meter: FuelMeter) -> None:
        self._rng = rng
        self._meter = meter

    def __len__(self) -> int:
        return len(self._rng)

    def __iter__(self) -> Iterator[int]:
        for item in self._rng:
            self._meter.consume(1)
            yield item


def make_bounded_range(
    meter: FuelMeter,
    *,
    max_items: int = MAX_RANGE_ITEMS,
) -> Callable[..., _BoundedRange]:
    """Create a fuel-metered `range()` replacement capped at `max_items`."""

    def bounded_range(*args: object) -> _BoundedRange:
        meter.consume(1)
        if not 1 <= len(args) <= 3 or any(not _is_strict_int(a) for a in args):
            raise TemplateBudgetError("Invalid arguments to bounded range()")
        int_args = [cast("int", a) for a in args]
        rng = range(*int_args)
        if len(rng) > max_items:
            raise TemplateBudgetError("Template range() exceeded maximum item cap")
        return _BoundedRange(rng, meter)

    return bounded_range


def make_fuel_iter(meter: FuelMeter) -> Callable[[Iterable[object]], Iterator[object]]:
    """Wrap any `{% for %}` iterable so every iteration consumes execution fuel."""

    def _fuel_iter(iterable: Iterable[object]) -> Iterator[object]:
        for item in iterable:
            meter.consume(1)
            yield item

    return _fuel_iter


def make_capped_concat(
    meter: FuelMeter,
    *,
    max_bytes: int = MAX_BINOP_BYTES,
) -> Callable[[Iterable[object]], str]:
    """Build a bounded `Environment.concat` callback guarding capture blocks, `~`, and macros."""

    def _capped_concat(chunks: Iterable[object]) -> str:
        writer = CappedWriter(max_bytes=max_bytes)
        for chunk in chunks:
            meter.consume(1)
            writer.write(chunk if isinstance(chunk, str) else str(chunk))
        return writer.getvalue()

    return _capped_concat


__all__ = [
    "FORBIDDEN_STRING_METHODS",
    "MAX_BINOP_BYTES",
    "MAX_EXPONENT",
    "MAX_FUEL",
    "MAX_MACRO_RECURSION",
    "MAX_NESTING_DEPTH",
    "MAX_OUTPUT_BYTES",
    "MAX_POWER_BITS",
    "MAX_RANGE_ITEMS",
    "CappedWriter",
    "FuelMeter",
    "TemplateBudgetError",
    "check_binop_operands",
    "check_value_size",
    "make_bounded_range",
    "make_capped_concat",
    "make_fuel_iter",
]
