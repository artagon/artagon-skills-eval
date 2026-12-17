"""Pure stdlib shims (zero I/O, zero third-party dependencies)."""

from __future__ import annotations

from artagon_agent_gen.shims.constants import (
    HOP_BY_HOP_HEADERS,
    NTM_MAX_PART_BYTES,
    NTM_PROTOCOL_LINT_RE,
    REDACTED_PLACEHOLDER,
    SECRET_KEY_PATTERNS,
    SECRET_VALUE_PATTERNS,
)
from artagon_agent_gen.shims.glob import match_glob
from artagon_agent_gen.shims.parsing import (
    DuplicateJsonKeyError,
    FrontmatterSplitError,
    loads_json_unique_keys,
    split_frontmatter,
)
from artagon_agent_gen.shims.paths import (
    collision_key,
    is_loopback_host,
    redact_url_secrets,
    redact_urls_in_text,
    validate_loopback_or_https_url,
    validate_path_template,
    validate_safe_rel_path,
)

__all__ = [
    "HOP_BY_HOP_HEADERS",
    "NTM_MAX_PART_BYTES",
    "NTM_PROTOCOL_LINT_RE",
    "REDACTED_PLACEHOLDER",
    "SECRET_KEY_PATTERNS",
    "SECRET_VALUE_PATTERNS",
    "DuplicateJsonKeyError",
    "FrontmatterSplitError",
    "collision_key",
    "is_loopback_host",
    "loads_json_unique_keys",
    "match_glob",
    "redact_url_secrets",
    "redact_urls_in_text",
    "split_frontmatter",
    "validate_loopback_or_https_url",
    "validate_path_template",
    "validate_safe_rel_path",
]
