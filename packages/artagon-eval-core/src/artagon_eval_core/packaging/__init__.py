"""ADR-0006/0012 Nix staging, lock verification, and offline boundary self-checks (CLI-free).

Exports resolve lazily (PEP 562) so `python -m artagon_eval_core.packaging.<module>` never
imports the target submodule before `runpy` executes it.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from types import MappingProxyType
from typing import TYPE_CHECKING, Final

if TYPE_CHECKING:
    from artagon_eval_core.packaging.boundary_check import check_workspace_boundaries
    from artagon_eval_core.packaging.selfcheck import (
        NixReceiptSummary,
        SelfcheckReport,
        inspect_locked_receipt,
        run_offline_selfcheck,
    )
    from artagon_eval_core.packaging.staging import (
        FORBIDDEN_ROOT_NAMES,
        PUBLIC_SOURCE_ALLOWLIST,
        STAGE_MANIFEST_NAME,
        StageFile,
        StageManifest,
        stage_environment,
    )

__all__ = [
    "FORBIDDEN_ROOT_NAMES",
    "PUBLIC_SOURCE_ALLOWLIST",
    "STAGE_MANIFEST_NAME",
    "NixReceiptSummary",
    "SelfcheckReport",
    "StageFile",
    "StageManifest",
    "check_workspace_boundaries",
    "inspect_locked_receipt",
    "run_offline_selfcheck",
    "stage_environment",
]


def _boundary_exports() -> Mapping[str, object]:
    from artagon_eval_core.packaging import boundary_check

    return {"check_workspace_boundaries": boundary_check.check_workspace_boundaries}


def _selfcheck_exports() -> Mapping[str, object]:
    from artagon_eval_core.packaging import selfcheck

    return {
        "NixReceiptSummary": selfcheck.NixReceiptSummary,
        "SelfcheckReport": selfcheck.SelfcheckReport,
        "inspect_locked_receipt": selfcheck.inspect_locked_receipt,
        "run_offline_selfcheck": selfcheck.run_offline_selfcheck,
    }


def _staging_exports() -> Mapping[str, object]:
    from artagon_eval_core.packaging import staging

    return {
        "FORBIDDEN_ROOT_NAMES": staging.FORBIDDEN_ROOT_NAMES,
        "PUBLIC_SOURCE_ALLOWLIST": staging.PUBLIC_SOURCE_ALLOWLIST,
        "STAGE_MANIFEST_NAME": staging.STAGE_MANIFEST_NAME,
        "StageFile": staging.StageFile,
        "StageManifest": staging.StageManifest,
        "stage_environment": staging.stage_environment,
    }


_EXPORT_LOADERS: Final[Mapping[str, Callable[[], Mapping[str, object]]]] = MappingProxyType(
    {
        "check_workspace_boundaries": _boundary_exports,
        "NixReceiptSummary": _selfcheck_exports,
        "SelfcheckReport": _selfcheck_exports,
        "inspect_locked_receipt": _selfcheck_exports,
        "run_offline_selfcheck": _selfcheck_exports,
        "FORBIDDEN_ROOT_NAMES": _staging_exports,
        "PUBLIC_SOURCE_ALLOWLIST": _staging_exports,
        "STAGE_MANIFEST_NAME": _staging_exports,
        "StageFile": _staging_exports,
        "StageManifest": _staging_exports,
        "stage_environment": _staging_exports,
    }
)


def __getattr__(name: str) -> object:
    loader = _EXPORT_LOADERS.get(name)
    if loader is None:
        msg = f"module {__name__!r} has no attribute {name!r}"
        raise AttributeError(msg)
    return loader()[name]


def __dir__() -> list[str]:
    return sorted({*globals(), *__all__})
