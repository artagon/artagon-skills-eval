"""Decoupled DSPy / GEPA / pyDSP subscription-only optimizer adapter.

Importing this package never imports `dspy` or `gepa` and performs no disk or network I/O.
"""

from __future__ import annotations

from typing import Final

__version__: Final[str] = "0.2.0"

__all__ = ["__version__"]
