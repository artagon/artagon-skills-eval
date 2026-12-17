"""Never-failing terminal-safe JSON documents for CLI stdout (stdlib and pure shims only).

This module stays free of domain, Rich, and other heavy imports so ``cli.app`` can load it
lazily on its error path without breaking the cold-start import contract.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from typing import cast

from artagon_agent_gen.shims.terminal_safe import (
    dumps_terminal_safe_json,
    sanitize_terminal_text,
)


def scrub_json_value(value: object) -> object:
    """Return a JSON-safe copy: strings sanitized, non-finite floats stringified."""
    if isinstance(value, str):
        return sanitize_terminal_text(value)
    if isinstance(value, float) and not math.isfinite(value):
        return repr(value)
    if isinstance(value, Mapping):
        items = cast("Mapping[object, object]", value).items()
        return {
            (sanitize_terminal_text(key) if isinstance(key, str) else key): scrub_json_value(item)
            for key, item in items
        }
    if isinstance(value, list | tuple):
        return [scrub_json_value(item) for item in cast("list[object]", value)]
    return value


def render_json_document(payload: object) -> str:
    """Render deterministic pure-ASCII JSON plus LF; scrub and retry on surrogates or NaN."""
    try:
        rendered = dumps_terminal_safe_json(payload, indent=2, sort_keys=True)
    except ValueError:
        rendered = dumps_terminal_safe_json(scrub_json_value(payload), indent=2, sort_keys=True)
    return rendered + "\n"


__all__ = ["render_json_document", "scrub_json_value"]
