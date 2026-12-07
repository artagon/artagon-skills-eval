"""ADR-0012 hot-path shims: stdlib and optional msgspec ONLY."""

from __future__ import annotations

from artagon_eval_core.shims.scrub import (
    ALL_REDACTION_PLACEHOLDERS,
    REDACTED_PII_PLACEHOLDER,
    REDACTED_PLACEHOLDER,
    SECRET_PATTERNS,
    StdlibSecretScrubber,
    field_placeholder,
    is_pii_field_name,
    is_sensitive_field_name,
    unique_scrubbed_key,
)
from artagon_eval_core.shims.wire import (
    HotPathShimDescriptor,
    decode_descriptor_bytes,
    encode_json_bytes,
)

TYPE_CHECKING = False  # ADR-0012: keep `typing` off the cold-import path
if TYPE_CHECKING:
    from artagon_eval_core.shims.wire import HAVE_MSGSPEC

HOOK_SINK_MODULE = "artagon_eval_core.shims.hook_sink"
TRAMPOLINE_MODULE = "artagon_eval_core.shims.trampoline"

__all__ = [
    "ALL_REDACTION_PLACEHOLDERS",
    "HAVE_MSGSPEC",
    "HOOK_SINK_MODULE",
    "REDACTED_PII_PLACEHOLDER",
    "REDACTED_PLACEHOLDER",
    "SECRET_PATTERNS",
    "TRAMPOLINE_MODULE",
    "HotPathShimDescriptor",
    "StdlibSecretScrubber",
    "decode_descriptor_bytes",
    "encode_json_bytes",
    "field_placeholder",
    "is_pii_field_name",
    "is_sensitive_field_name",
    "unique_scrubbed_key",
]


def __getattr__(name: str) -> bool:
    """PEP 562: `-P -s -m ...shims.hook_sink` must not probe for msgspec at import."""
    if name == "HAVE_MSGSPEC":
        from artagon_eval_core.shims import wire

        return wire.HAVE_MSGSPEC
    raise AttributeError(name)
