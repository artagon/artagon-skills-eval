"""Lazy importlib.metadata entry-point discovery and fail-closed adapter loading.

Only entry points shipped by the closed set of first-party `artagon-eval-*` distributions are
listed or loaded. Entry points are snapshotted per call (no process-wide cache), so discovery
always reflects the current `importlib.metadata` view.
"""

from __future__ import annotations

import importlib.metadata
import re
from collections.abc import Callable
from typing import Final, TypeGuard

from expression import NOTHING, Error, Ok, Option, Some

from artagon_eval_core.domain.errors import AdapterUnavailableError, EvalResult
from artagon_eval_core.domain.primitives import NonEmptyStr, RedactedStr, static_redacted_literal

__all__ = [
    "TRUSTED_ADAPTER_DISTRIBUTIONS",
    "list_installed_adapters",
    "load_adapter",
    "normalize_distribution_name",
]

TRUSTED_ADAPTER_DISTRIBUTIONS: Final[frozenset[str]] = frozenset(
    f"artagon-eval-{name}"
    for name in ("waza", "dspy", "skillopt", "evoskill", "skillspec", "observability")
)
_PEP503_SEPARATORS: Final[re.Pattern[str]] = re.compile(r"[-_.]+")

type _EntryPoint = importlib.metadata.EntryPoint


def normalize_distribution_name(name: str) -> str:
    """PEP 503-normalize a distribution name (`Artagon_Eval.WAZA` -> `artagon-eval-waza`)."""
    return _PEP503_SEPARATORS.sub("-", name).lower()


def _distribution_name(ep: _EntryPoint) -> str | None:
    try:
        dist = ep.dist
        return None if dist is None else normalize_distribution_name(dist.name)
    except (AttributeError, KeyError, TypeError, OSError):
        return None


def _is_trusted(ep: _EntryPoint) -> bool:
    return _distribution_name(ep) in TRUSTED_ADAPTER_DISTRIBUTIONS


def _entry_points(group: str) -> tuple[_EntryPoint, ...]:
    return tuple(importlib.metadata.entry_points(group=group))


def list_installed_adapters(group: str) -> tuple[str, ...]:
    """Inspect importlib.metadata without importing any adapter; first-party entries only."""
    return tuple(sorted({ep.name for ep in _entry_points(group) if _is_trusted(ep)}))


def _unavailable(
    reason_code: str, message: RedactedStr, name: NonEmptyStr, install_extra: NonEmptyStr
) -> AdapterUnavailableError:
    return AdapterUnavailableError(
        reason_code=reason_code,
        message=message,
        adapter_name=name,
        install_extra=install_extra,
    )


def _select_entry_point(
    group: str, name: NonEmptyStr, install_extra: NonEmptyStr
) -> EvalResult[_EntryPoint]:
    match tuple(ep for ep in _entry_points(group) if ep.name == name):
        case ():
            msg = static_redacted_literal("Requested evaluation adapter is not installed")
            return Error(_unavailable("optional_dependency_missing", msg, name, install_extra))
        case (only,) if _is_trusted(only):
            return Ok(only)
        case (_,):
            msg = static_redacted_literal(
                "Adapter entry point is not from a first-party distribution"
            )
            return Error(_unavailable("adapter_distribution_untrusted", msg, name, install_extra))
        case _:
            msg = static_redacted_literal("Adapter entry point name is registered more than once")
            return Error(_unavailable("adapter_entry_point_ambiguous", msg, name, install_extra))


def _guarded[T](
    call: Callable[[], T],
    reason_code: str,
    message: RedactedStr,
    name: NonEmptyStr,
    install_extra: NonEmptyStr,
) -> EvalResult[T]:
    """Run adapter code; map any non-fatal exception to a redacted exit-69 error."""
    try:
        return Ok(call())
    except Exception as exc:
        if isinstance(exc, MemoryError):
            raise
        code = "optional_dependency_missing" if isinstance(exc, ImportError) else reason_code
        return Error(_unavailable(code, message, name, install_extra))


def _narrow[A](instance: object, guard: Callable[[object], TypeGuard[A]]) -> Option[A]:
    if guard(instance):
        return Some(instance)
    return NOTHING


def _build[A](
    factory: object,
    name: NonEmptyStr,
    install_extra: NonEmptyStr,
    protocol_guard: Callable[[object], TypeGuard[A]],
) -> EvalResult[A]:
    if not callable(factory):
        msg = static_redacted_literal("Adapter entry point is not callable")
        return Error(_unavailable("adapter_factory_invalid", msg, name, install_extra))
    make: Callable[[], object] = factory
    mismatch = _unavailable(
        "adapter_contract_mismatch",
        static_redacted_literal("Loaded adapter does not match expected protocol"),
        name,
        install_extra,
    )
    return _guarded(
        lambda: _narrow(make(), protocol_guard),
        "adapter_factory_failed",
        static_redacted_literal("Adapter factory failed during construction or validation"),
        name,
        install_extra,
    ).bind(lambda found: found.to_result(mismatch))


def _instantiate[A](
    ep: _EntryPoint,
    name: NonEmptyStr,
    install_extra: NonEmptyStr,
    protocol_guard: Callable[[object], TypeGuard[A]],
) -> EvalResult[A]:
    load_ep: Callable[[], object] = ep.load
    return _guarded(
        load_ep,
        "adapter_load_failed",
        static_redacted_literal("Adapter entry point failed to import"),
        name,
        install_extra,
    ).bind(lambda factory: _build(factory, name, install_extra, protocol_guard))


def load_adapter[A](
    group: str,
    name: NonEmptyStr,
    *,
    install_extra: NonEmptyStr,
    protocol_guard: Callable[[object], TypeGuard[A]],
) -> EvalResult[A]:
    """Lazily load one first-party Pluggy adapter, returning exit 69 if absent or invalid."""
    return _select_entry_point(group, name, install_extra).bind(
        lambda ep: _instantiate(ep, name, install_extra, protocol_guard)
    )
