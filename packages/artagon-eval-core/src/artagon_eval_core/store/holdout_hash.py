"""Control all free-text fields crossing the holdout export boundary."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass

from expression import Error

from artagon_eval_core.domain.errors import EvalError, IsolationTamperError
from artagon_eval_core.domain.primitives import HmacKeyId, static_redacted_literal
from artagon_eval_core.domain.types import JsonValue
from artagon_eval_core.ports.effects import HmacCustodyPort, SecretScrubberPort
from artagon_eval_core.runtime.jcs import jcs_dumps


class ExportRefused(Exception):
    def __init__(self, error: EvalError) -> None:
        super().__init__(error.reason_code)
        self.error = error


def refused() -> IsolationTamperError:
    return IsolationTamperError(
        reason_code="unsafe_trace_export",
        message=static_redacted_literal("Trace export refused by custody policy"),
    )


@dataclass(frozen=True, slots=True)
class ExportText:
    scrubber: SecretScrubberPort
    hashed: bool
    custody: HmacCustodyPort | None
    key_id: HmacKeyId | None

    def render(self, value: JsonValue) -> str:
        clean = self.scrubber.scrub_json(value)
        if isinstance(clean, str):
            text = str(clean)
        else:
            canonical = jcs_dumps(clean)
            if isinstance(canonical, Error):
                raise ExportRefused(canonical.error)
            text = canonical.ok
        if not self.hashed:
            return text
        return self._digest(text.encode())

    def _digest(self, data: bytes) -> str:
        if self.custody is None and self.key_id is None:
            return "sha256:" + hashlib.sha256(data).hexdigest()
        if self.custody is None or self.key_id is None:
            raise ExportRefused(refused())
        signed = self.custody.sign_canonical_payload(self.key_id, data)
        if isinstance(signed, Error):
            raise ExportRefused(signed.error)
        return "hmac-sha256:" + signed.ok
