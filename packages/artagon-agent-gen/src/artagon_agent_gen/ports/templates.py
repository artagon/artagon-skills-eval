"""Pure template rendering Protocol port."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Protocol


class TemplatePort(Protocol):
    """Pure template renderer port backed by an immutable sandboxed adapter."""

    def render(self, template: str, variables: Mapping[str, str]) -> str: ...


__all__ = ["TemplatePort"]
