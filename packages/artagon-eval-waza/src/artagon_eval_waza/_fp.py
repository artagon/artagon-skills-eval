"""Small fail-fast traversal over EvalResult-returning functions."""

from __future__ import annotations

from collections.abc import Callable

from expression import Error, Ok

from artagon_eval_core.domain.errors import EvalResult


def collect[T, U](
    items: tuple[T, ...], fn: Callable[[T], EvalResult[U]]
) -> EvalResult[tuple[U, ...]]:
    """Apply `fn` to every item in order; return the first Error or Ok of all results."""
    out: list[U] = []
    for item in items:
        result = fn(item)
        if isinstance(result, Error):
            return Error(result.error)
        out.append(result.ok)
    return Ok(tuple(out))
