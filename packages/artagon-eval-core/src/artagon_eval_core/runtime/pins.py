"""Validate file pins and verify their digests through the no-follow filesystem port."""

from __future__ import annotations

import hmac
import platform
import sys
from collections.abc import Mapping
from pathlib import Path
from types import MappingProxyType
from typing import Final

from expression import Error, Ok
from pydantic import ValidationError

from artagon_eval_core.domain.errors import EvalResult, IsolationTamperError, SchemaUsageError
from artagon_eval_core.domain.primitives import RelativeRepoPath, Sha256Hex, static_redacted_literal
from artagon_eval_core.domain.types import FrozenModel
from artagon_eval_core.ports.filesystem import FilesystemPort

__all__ = [
    "PinSpec",
    "PinVerificationReceipt",
    "host_platform_key",
    "validate_pin_manifest",
    "verify_pin_sha256",
]

_MACHINE_ALIASES: Final[Mapping[str, str]] = MappingProxyType(
    {"aarch64": "arm64", "amd64": "x86_64"}
)


def host_platform_key(system: str | None = None, machine: str | None = None) -> str:
    """Return a pin artifact key such as `darwin-arm64`, `linux-x86_64`, or `win32-x86_64`.

    `system` defaults to `sys.platform` and `machine` to `platform.machine()`; both are read at
    call time. Machine aliases `aarch64 -> arm64` and `amd64 -> x86_64` are normalized.
    """
    sys_key = (system if system is not None else sys.platform).lower()
    mach = (machine if machine is not None else platform.machine()).lower()
    return f"{sys_key}-{_MACHINE_ALIASES.get(mach, mach)}"


class PinSpec(FrozenModel):
    path: RelativeRepoPath
    sha256: Sha256Hex


class PinVerificationReceipt(FrozenModel):
    path: RelativeRepoPath
    sha256: Sha256Hex


def validate_pin_manifest(raw: object) -> EvalResult[PinSpec]:
    try:
        return Ok(PinSpec.model_validate(raw))
    except ValidationError:
        return Error(
            SchemaUsageError(
                reason_code="invalid_pin_manifest",
                message=static_redacted_literal("Pin manifest failed validation"),
            )
        )


def verify_pin_sha256(
    fs: FilesystemPort, root: Path, pin: PinSpec
) -> EvalResult[PinVerificationReceipt]:
    def verify_hash(actual: Sha256Hex) -> EvalResult[PinVerificationReceipt]:
        if not hmac.compare_digest(actual.encode("utf-8"), pin.sha256.encode("utf-8")):
            return Error(
                IsolationTamperError(
                    reason_code="pin_sha256_mismatch",
                    message=static_redacted_literal("Pinned file digest did not match"),
                )
            )
        return Ok(PinVerificationReceipt(path=pin.path, sha256=actual))

    return fs.resolve_contained(root, pin.path).bind(fs.sha256_regular_file).bind(verify_hash)
