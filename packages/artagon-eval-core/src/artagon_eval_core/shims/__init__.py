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
    HAVE_MSGSPEC,
    HotPathShimDescriptor,
    decode_descriptor_bytes,
    encode_json_bytes,
)

__all__ = [
    "ALL_REDACTION_PLACEHOLDERS",
    "HAVE_MSGSPEC",
    "REDACTED_PII_PLACEHOLDER",
    "REDACTED_PLACEHOLDER",
    "SECRET_PATTERNS",
    "HotPathShimDescriptor",
    "StdlibSecretScrubber",
    "decode_descriptor_bytes",
    "encode_json_bytes",
    "field_placeholder",
    "is_pii_field_name",
    "is_sensitive_field_name",
    "unique_scrubbed_key",
]
