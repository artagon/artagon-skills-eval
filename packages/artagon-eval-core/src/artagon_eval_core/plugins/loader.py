"""Lazy importlib.metadata entry-point discovery and fail-closed adapter loading."""

from __future__ import annotations

import importlib.metadata
from collections.abc import Callable
from typing import TypeGuard

from expression import Error, Ok

from artagon_eval_core.domain.errors import AdapterUnavailableError, EvalResult
from artagon_eval_core.domain.primitives import NonEmptyStr, static_redacted_literal


def list_installed_adapters(group: str) -> tuple[str, ...]:
    """Inspect importlib.metadata without importing any heavy adapter package."""
    return tuple(sorted(ep.name for ep in importlib.metadata.entry_points(group=group)))


def load_adapter[A](
    group: str,
    name: NonEmptyStr,
    *,
    install_extra: NonEmptyStr,
    protocol_guard: Callable[[object], TypeGuard[A]],
) -> EvalResult[A]:
    """Lazily load a single requested Pluggy adapter, returning exit 69 if absent or invalid."""
    eps = [ep for ep in importlib.metadata.entry_points(group=group) if ep.name == name]
    if not eps:
        return Error(
            AdapterUnavailableError(
                reason_code="optional_dependency_missing",
                message=static_redacted_literal("Requested evaluation adapter is not installed"),
                adapter_name=name,
                install_extra=install_extra,
            )
        )
    load_ep: Callable[[], object] = eps[0].load
    try:
        plugin_factory = load_ep()
    except ImportError:
        return Error(
            AdapterUnavailableError(
                reason_code="optional_dependency_missing",
                message=static_redacted_literal("Adapter optional dependency import failed"),
                adapter_name=name,
                install_extra=install_extra,
            )
        )
    if not callable(plugin_factory):
        return Error(
            AdapterUnavailableError(
                reason_code="adapter_factory_invalid",
                message=static_redacted_literal("Adapter entry point is not callable"),
                adapter_name=name,
                install_extra=install_extra,
            )
        )
    instance: object = plugin_factory()
    if not protocol_guard(instance):
        return Error(
            AdapterUnavailableError(
                reason_code="adapter_contract_mismatch",
                message=static_redacted_literal("Loaded adapter does not match expected protocol"),
                adapter_name=name,
                install_extra=install_extra,
            )
        )
    return Ok(instance)
