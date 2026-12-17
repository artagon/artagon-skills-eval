"""Offline checks for canonical workspace assets and import boundaries."""

from __future__ import annotations

import os
from collections.abc import Callable
from pathlib import Path
from typing import NotRequired, TypedDict

import msgspec
import yaml
from expression import Error, Ok
from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError

from artagon_eval_core.domain.errors import EvalResult, SchemaUsageError
from artagon_eval_core.domain.primitives import static_redacted_literal
from artagon_eval_core.domain.types import FrozenModel
from artagon_eval_core.packaging.boundary_check import check_workspace_boundaries

_SCHEMAS = (
    "cassette",
    "mcp-call",
    "frozen-manifest",
    "trace",
    "span",
    "skill-eval-result",
    "hook-event",
    "descriptor",
    "protocol",
    "shim-exec",
)
_HARNESSES = ("codex", "claude", "copilot", "grok", "agy")


class _Receipt(TypedDict):
    nixpkgs_rev: str
    nixpkgs_narHash: NotRequired[str]
    python: str
    packages: dict[str, str]
    tools: dict[str, str]
    closures: NotRequired[dict[str, dict[str, str]]]


class _HarnessEnvelope(TypedDict):
    harness: str
    binary_name: str
    auth: dict[str, object]
    transcript: dict[str, object]
    headless: dict[str, object]


class NixReceiptSummary(FrozenModel):
    locked_versions_path: str
    nixpkgs_rev: str
    python_version: str
    package_count: int
    tool_count: int


class SelfcheckReport(FrozenModel):
    schema_count: int
    harness_count: int
    boundary_violations: int


def _raise_walk_error(error: OSError) -> None:
    raise error


def _schemas_safe(root: Path) -> bool:
    if root.is_symlink() or not root.is_dir():
        return False
    for directory, names, files in os.walk(root, onerror=_raise_walk_error):
        if any((Path(directory) / name).is_symlink() for name in (*names, *files)):
            return False
    return True


def _assets_valid(data: Path) -> bool:
    schemas = data / "schemas"
    if not _schemas_safe(schemas):
        return False
    for name in _SCHEMAS:
        path = schemas / f"{name}.schema.json"
        schema = msgspec.json.decode(path.read_bytes(), type=dict[str, object])
        Draft202012Validator.check_schema(schema)
    for name in _HARNESSES:
        path = data / "harnesses" / f"{name}.yaml"
        if not _harness_valid(path, name):
            return False
    return True


def _harness_valid(path: Path, name: str) -> bool:
    load_yaml: Callable[[str], object] = yaml.safe_load
    harness = msgspec.convert(load_yaml(path.read_text(encoding="utf-8")), type=_HarnessEnvelope)
    return harness["harness"] == name and bool(harness["binary_name"].strip())


def _read_locked_receipt(repo_root: Path) -> EvalResult[_Receipt]:
    receipt = repo_root / "nix/locked-versions.json"
    if not receipt.is_file():
        return Error(
            SchemaUsageError(
                reason_code="locked_versions_missing",
                message=static_redacted_literal("nix/locked-versions.json not found"),
            )
        )
    try:
        return Ok(msgspec.json.decode(receipt.read_bytes(), type=_Receipt))
    except (OSError, msgspec.DecodeError, msgspec.ValidationError):
        return Error(
            SchemaUsageError(
                reason_code="locked_versions_invalid",
                message=static_redacted_literal("Failed to parse nix/locked-versions.json"),
            )
        )


def _receipt_summary(receipt: _Receipt) -> NixReceiptSummary:
    return NixReceiptSummary(
        locked_versions_path="nix/locked-versions.json",
        nixpkgs_rev=receipt["nixpkgs_rev"],
        python_version=receipt["python"],
        package_count=len(receipt["packages"]),
        tool_count=len(receipt["tools"]),
    )


def inspect_locked_receipt(repo_root: Path) -> EvalResult[NixReceiptSummary]:
    """Inspect the frozen lock receipt using the legacy summary format."""
    return _read_locked_receipt(repo_root).map(_receipt_summary)


def _receipt_valid(receipt: _Receipt) -> bool:
    return all((receipt["nixpkgs_rev"], receipt.get("nixpkgs_narHash"), receipt["python"])) and all(
        entries and all(name and version for name, version in entries.items())
        for entries in (receipt["packages"], receipt["tools"])
    )


def run_offline_selfcheck(repo_root: Path) -> EvalResult[SelfcheckReport]:
    """Verify canonical files, the lock receipt and workspace boundaries."""
    receipt = _read_locked_receipt(repo_root)
    if isinstance(receipt, Error):
        return Error(receipt.error)
    data = repo_root / "packages/artagon-eval-core/src/artagon_eval_core/data"
    try:
        valid = _receipt_valid(receipt.ok) and _assets_valid(data)
        violations = check_workspace_boundaries(repo_root)
    except (
        OSError,
        ValueError,
        msgspec.DecodeError,
        msgspec.ValidationError,
        yaml.YAMLError,
        SchemaError,
    ):
        valid = False
        violations = ()
    if not valid or violations:
        return Error(
            SchemaUsageError(
                reason_code="offline_selfcheck_failed",
                message=static_redacted_literal("Offline selfcheck failed"),
            )
        )
    return Ok(
        SelfcheckReport(
            schema_count=len(_SCHEMAS), harness_count=len(_HARNESSES), boundary_violations=0
        )
    )
