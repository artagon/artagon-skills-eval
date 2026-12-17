"""Domain security primitives: typed secret references and pure redaction helpers."""

from __future__ import annotations

from artagon_agent_gen.domain.security.redaction import (
    REDACTED_PLACEHOLDER,
    is_sensitive_key,
    redact_args,
    redact_header_value,
    redact_mcp_payload,
    redact_text_for_diff,
    redact_text_secrets,
    redact_url,
    unified_redacted_diff,
    unified_redacted_payload_diff,
)
from artagon_agent_gen.domain.security.secrets import (
    EnvRefValue,
    LiteralSecretValue,
    McpSecretOrRef,
)

__all__ = [
    "REDACTED_PLACEHOLDER",
    "EnvRefValue",
    "LiteralSecretValue",
    "McpSecretOrRef",
    "is_sensitive_key",
    "redact_args",
    "redact_header_value",
    "redact_mcp_payload",
    "redact_text_for_diff",
    "redact_text_secrets",
    "redact_url",
    "unified_redacted_diff",
    "unified_redacted_payload_diff",
]
