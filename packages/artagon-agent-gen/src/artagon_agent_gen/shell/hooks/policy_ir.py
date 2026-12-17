"""Deterministic ``hook-policy/v1`` IR artifact: serialize, schema-validate, and digest.

Serialization is LF-only, ``sort_keys=True``, ``indent=2``, terminal-safe JSON
(non-ASCII emitted as RFC 8259 ``\\uXXXX`` escapes, astral scalars as UTF-16
surrogate pairs), so identical bundles yield byte-identical IR and stable
SHA-256 pins for ``hook-trust/v1`` ``[policy_ir_pins]``.
"""

from __future__ import annotations

import hashlib
import importlib
from dataclasses import dataclass
from functools import cache
from importlib import resources
from typing import Final, Protocol, cast, runtime_checkable

from artagon_agent_gen import __version__
from artagon_agent_gen.domain.errors import DomainError, ExitCode, ReasonCode
from artagon_agent_gen.domain.hooks.models import HookBundle
from artagon_agent_gen.domain.hooks.policy import PolicyHook
from artagon_agent_gen.domain.hooks.policy_ir import build_policy_ir
from artagon_agent_gen.domain.primitives import (
    FileMode,
    RawSafeRelPath,
    RawSha256Hex,
    SafeRelPath,
    Sha256Hex,
)
from artagon_agent_gen.shims.parsing import loads_json_unique_keys
from artagon_agent_gen.shims.terminal_safe import dumps_terminal_safe_json

POLICY_IR_REL_PATH: Final[SafeRelPath] = RawSafeRelPath("hooks/policy-ir.json")
MAX_POLICY_IR_BYTES: Final[int] = 1 << 20
_SCHEMA_RESOURCE: Final = "data/schemas/hook-policy.v1.schema.json"


@dataclass(frozen=True, slots=True, kw_only=True)
class PolicyIrArtifact:
    """Compiled ``hooks/policy-ir.json`` file with digest metadata."""

    content: bytes
    sha256: Sha256Hex
    bundle_name: str
    rule_count: int
    rel_path: SafeRelPath = POLICY_IR_REL_PATH
    mode: FileMode = 0o644
    is_secret_bearing: bool = False

    def to_summary_dict(self) -> dict[str, object]:
        return {
            "rel_path": str(self.rel_path),
            "bytes": len(self.content),
            "sha256": str(self.sha256),
            "bundle": self.bundle_name,
            "rules": self.rule_count,
            "schema_version": "hook-policy/v1",
        }


@runtime_checkable
class _SchemaValidator(Protocol):
    def is_valid(self, instance: object, /) -> bool: ...


class _ValidatorFactory(Protocol):
    def __call__(self, schema: object, /) -> object: ...


def _internal(message: str) -> DomainError:
    return DomainError(
        message, exit_code=ExitCode.INTERNAL_ERROR, reason_code=ReasonCode.INTERNAL_ERROR
    )


@cache
def _validator() -> _SchemaValidator:
    """Build a Draft 2020-12 validator for the packaged schema (jsonschema imported lazily)."""
    ref = resources.files("artagon_agent_gen").joinpath(_SCHEMA_RESOURCE)
    loaded = loads_json_unique_keys(ref.read_text(encoding="utf-8"))
    module = importlib.import_module("jsonschema")
    factory = cast("_ValidatorFactory", module.Draft202012Validator)
    validator = factory(loaded)
    if not isinstance(validator, _SchemaValidator):
        raise _internal("jsonschema Draft202012Validator lacks is_valid()")
    return validator


def validate_policy_ir(document: object) -> None:
    """Validate an IR document against the canonical Draft 2020-12 schema (fail closed)."""
    if not _validator().is_valid(document):
        raise DomainError(
            "Compiled hook-policy/v1 IR failed schema validation",
            exit_code=ExitCode.VALIDATION,
            reason_code=ReasonCode.VALIDATION_FAILED,
        )


def render_policy_ir(document: object) -> bytes:
    """Serialize an IR document deterministically to LF-only UTF-8 bytes."""
    try:
        text = dumps_terminal_safe_json(document, indent=2, sort_keys=True)
    except ValueError as exc:
        raise DomainError(
            "hook-policy/v1 IR contains an unpaired surrogate or non-finite number",
            exit_code=ExitCode.VALIDATION,
            reason_code=ReasonCode.VALIDATION_FAILED,
        ) from exc
    encoded = (text + "\n").encode("utf-8")
    if len(encoded) > MAX_POLICY_IR_BYTES:
        raise DomainError(
            f"Compiled hook-policy/v1 IR exceeds {MAX_POLICY_IR_BYTES} byte limit",
            exit_code=ExitCode.VALIDATION,
            reason_code=ReasonCode.VALIDATION_FAILED,
        )
    return encoded


def compile_policy_ir(bundle: HookBundle) -> PolicyIrArtifact | None:
    """Compile, validate, and digest the bundle's IR (None when it has no policy rules)."""
    document = build_policy_ir(bundle, generator_version=__version__)
    if document is None:
        return None
    validate_policy_ir(document)
    content = render_policy_ir(document)
    return PolicyIrArtifact(
        content=content,
        sha256=RawSha256Hex(hashlib.sha256(content).hexdigest()),
        bundle_name=str(bundle.name),
        rule_count=sum(isinstance(rule.handler, PolicyHook) for rule in bundle.rules),
    )


__all__ = [
    "MAX_POLICY_IR_BYTES",
    "POLICY_IR_REL_PATH",
    "PolicyIrArtifact",
    "compile_policy_ir",
    "render_policy_ir",
    "validate_policy_ir",
]
