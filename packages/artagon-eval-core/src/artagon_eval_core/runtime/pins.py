"""Validate file pins and verify their digests through the no-follow filesystem port."""

from __future__ import annotations

from pathlib import Path

from expression import Error, Ok
from pydantic import ValidationError

from artagon_eval_core.domain.errors import EvalResult, IsolationTamperError, SchemaUsageError
from artagon_eval_core.domain.primitives import RelativeRepoPath, Sha256Hex, static_redacted_literal
from artagon_eval_core.domain.types import FrozenModel
from artagon_eval_core.ports.filesystem import FilesystemPort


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
        if actual != pin.sha256:
            return Error(
                IsolationTamperError(
                    reason_code="pin_sha256_mismatch",
                    message=static_redacted_literal("Pinned file digest did not match"),
                )
            )
        return Ok(PinVerificationReceipt(path=pin.path, sha256=actual))

    return fs.resolve_contained(root, pin.path).bind(fs.sha256_regular_file).bind(verify_hash)
