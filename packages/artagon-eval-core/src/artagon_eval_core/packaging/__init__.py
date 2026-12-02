"""ADR-0006/0012 Nix staging, lock verification, and offline boundary self-checks (CLI-free)."""

from __future__ import annotations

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
