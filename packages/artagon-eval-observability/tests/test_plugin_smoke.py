"""Smoke tests verifying artagon-eval-observability Pluggy entry-point discovery."""

from __future__ import annotations

import ast
import re
from pathlib import Path

from expression import Ok

from artagon_eval_core.plugins.contracts import (
    EP_SINKS,
    is_telemetry_sink_adapter,
    list_installed_adapters,
    load_adapter,
)


def test_observability_entry_points_load_cleanly() -> None:
    installed = list_installed_adapters(EP_SINKS)
    for ep_name in ("phoenix", "mlflow"):
        assert ep_name in installed
        loaded = load_adapter(
            EP_SINKS, ep_name, install_extra=ep_name, protocol_guard=is_telemetry_sink_adapter
        )
        assert isinstance(loaded, Ok)
        assert loaded.ok.name == ep_name


def test_source_has_no_restricted_references_or_eager_sdk_imports() -> None:
    source = Path(__file__).resolve().parents[1] / "src" / "artagon_eval_observability"
    restricted = re.compile(
        r"\barize[-_]phoenix(?=[^\w-]|$)|\barize[-_]phoenix[-_]evals\b|Elastic-2\.0"
    )
    sdk_names = {"phoenix", "mlflow", "openinference", "httpx"}
    for module in sorted(source.rglob("*.py")):
        text = module.read_text(encoding="utf-8")
        assert restricted.search(text) is None, module.name
        tree = ast.parse(text)
        for node in tree.body:
            if isinstance(node, ast.Import):
                assert not any(alias.name.partition(".")[0] in sdk_names for alias in node.names)
            if isinstance(node, ast.ImportFrom) and node.module is not None:
                assert node.module.partition(".")[0] not in sdk_names
