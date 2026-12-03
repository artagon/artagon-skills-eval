"""`<untrusted_trajectory_data>` fencing: escape embedded tags and enforce the 64 KiB cap.

Trajectory text is attacker-influenced. It can try to close the fence early or to forge
a provenance header. This module makes both impossible by construction (pure, zero I/O).
"""

from __future__ import annotations

import re
from typing import Final

MAX_TRAJECTORY_BYTES: Final = 65_536
TRAJECTORY_TAG: Final = "untrusted_trajectory_data"
OPEN_TAG: Final = "<untrusted_trajectory_data>"
CLOSE_TAG: Final = "</untrusted_trajectory_data>"
TRUNCATION_MARKER: Final = "\n[trajectory truncated at the 64 KiB cap]"

ESCAPED_CLOSE: Final = "<\\/UNTRUSTED_TRAJECTORY_ESCAPED"
ESCAPED_OPEN: Final = "<\\UNTRUSTED_TRAJECTORY_ESCAPED"
ESCAPED_MARKER: Final = "UNTRUSTED_TRAJECTORY_ESCAPED"
ESCAPED_PROVENANCE: Final = "ahe-provenance-escaped"

_CLOSING_RE: Final[re.Pattern[str]] = re.compile(r"<\s*/\s*untrusted_trajectory_data", re.I)
_OPENING_RE: Final[re.Pattern[str]] = re.compile(r"<\s*untrusted_trajectory_data", re.I)
_TOKEN_RE: Final[re.Pattern[str]] = re.compile(r"untrusted_trajectory_data", re.I)
_PROVENANCE_RE: Final[re.Pattern[str]] = re.compile(r"ahe_provenance", re.I)

_FRAME_BYTES: Final = len(f"{OPEN_TAG}\n\n{CLOSE_TAG}".encode())
BODY_BUDGET_BYTES: Final = MAX_TRAJECTORY_BYTES - _FRAME_BYTES


def has_structural_token(text: str) -> bool:
    """Return True when text still holds a fence tag token or a provenance token."""
    return _TOKEN_RE.search(text) is not None or _PROVENANCE_RE.search(text) is not None


def escape_untrusted_text(text: str) -> str:
    """Neutralize every embedded fence tag and provenance token (case-insensitive)."""
    step = _CLOSING_RE.sub(lambda _match: ESCAPED_CLOSE, text)
    step = _OPENING_RE.sub(lambda _match: ESCAPED_OPEN, step)
    step = _TOKEN_RE.sub(lambda _match: ESCAPED_MARKER, step)
    return _PROVENANCE_RE.sub(lambda _match: ESCAPED_PROVENANCE, step)


def sanitize_text(text: str) -> str:
    """Replace NUL characters and lone surrogates so the body is always valid UTF-8."""
    return text.replace("\0", "�").encode("utf-8", errors="replace").decode("utf-8")


def cap_body(body: str) -> tuple[str, bool]:
    """Truncate on a UTF-8 boundary so the whole fenced block stays within the cap."""
    encoded = body.encode("utf-8")
    if len(encoded) <= BODY_BUDGET_BYTES:
        return body, False
    keep = BODY_BUDGET_BYTES - len(TRUNCATION_MARKER.encode("utf-8"))
    return encoded[:keep].decode("utf-8", errors="ignore") + TRUNCATION_MARKER, True


def wrap_untrusted(scrubbed_text: str) -> tuple[str, bool]:
    """Sanitize, escape, cap, and fence already-scrubbed trajectory text.

    Returns the fenced block and a flag that is True when the body was truncated.
    The block never exceeds `MAX_TRAJECTORY_BYTES` and its body holds no fence token.
    """
    body, truncated = cap_body(escape_untrusted_text(sanitize_text(scrubbed_text)))
    return f"{OPEN_TAG}\n{body}\n{CLOSE_TAG}", truncated
