"""Typed EvalError constructors for the Waza adapter (static redacted messages only)."""

from __future__ import annotations

from artagon_eval_core.domain.errors import (
    AdapterUnavailableError,
    BillingGuardError,
    EvalError,
    IsolationTamperError,
    MultiplexerError,
    SchemaUsageError,
    SplitDataError,
)
from artagon_eval_core.domain.primitives import static_redacted_literal


def schema_error(reason_code: str) -> EvalError:
    """Malformed Waza suite, task, grader, pin, or outcome document (exit 2)."""
    return SchemaUsageError(
        reason_code=reason_code,
        message=static_redacted_literal("Waza document failed strict validation"),
    )


def split_error(reason_code: str) -> EvalError:
    """Missing or invalid split label on a benchmark task (exit 65)."""
    return SplitDataError(
        reason_code=reason_code,
        message=static_redacted_literal(
            "Waza task lacks a valid v2 split; pass allow_unsplit_v1 for legacy smoke runs"
        ),
    )


def untrusted_code_error() -> EvalError:
    """Code or program grader present without trust_suite_code (exit 5)."""
    return IsolationTamperError(
        reason_code="untrusted_waza_grader_code",
        message=static_redacted_literal("Waza code/program graders require trust_suite_code=True"),
    )


def tamper_error(reason_code: str) -> EvalError:
    """Isolation, holdout, or pin integrity violation (exit 5)."""
    return IsolationTamperError(
        reason_code=reason_code,
        message=static_redacted_literal("Waza isolation or integrity check failed"),
    )


def billing_error(reason_code: str) -> EvalError:
    """Launch budget or billing guard violation (exit 4)."""
    return BillingGuardError(
        reason_code=reason_code,
        message=static_redacted_literal("Waza launch budget or billing guard refused the run"),
    )


def runner_error(reason_code: str) -> EvalError:
    """Waza child process failed or timed out without a usable outcome (exit 8)."""
    return MultiplexerError(
        reason_code=reason_code,
        message=static_redacted_literal("Waza runner process failed"),
    )


def binary_missing_error() -> EvalError:
    """Pinned waza binary is not resolvable on the child PATH (exit 69)."""
    return AdapterUnavailableError(
        reason_code="optional_dependency_missing",
        message=static_redacted_literal("Pinned waza binary is not installed on PATH"),
        adapter_name="waza",
        install_extra="waza",
    )
