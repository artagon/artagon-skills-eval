"""Closed failure and data boundaries shared by the adapter."""

from __future__ import annotations

from artagon_eval_core.domain.errors import IsolationTamperError
from artagon_eval_core.domain.primitives import static_redacted_literal


def tamper(reason: str) -> IsolationTamperError:
    return IsolationTamperError(
        reason_code=reason, message=static_redacted_literal("EvoSkill isolation check failed")
    )
