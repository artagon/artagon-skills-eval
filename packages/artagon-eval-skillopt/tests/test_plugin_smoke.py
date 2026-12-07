"""Smoke tests verifying artagon-eval-skillopt Pluggy entry-point discovery."""

from __future__ import annotations

import subprocess
import sys

from expression import Ok

from artagon_eval_core.plugins.contracts import (
    EP_OPTIMIZERS,
    is_optimizer_adapter,
    list_installed_adapters,
    load_adapter,
)
from artagon_eval_skillopt.pin import load_packaged_pin


def test_skillopt_entry_point_loads_cleanly() -> None:
    assert "skillopt" in list_installed_adapters(EP_OPTIMIZERS)
    loaded = load_adapter(
        EP_OPTIMIZERS, "skillopt", install_extra="skillopt", protocol_guard=is_optimizer_adapter
    )
    assert isinstance(loaded, Ok)
    assert loaded.ok.name == "skillopt"


def test_packaged_pin_matches_reviewed_release() -> None:
    pin = load_packaged_pin()
    assert isinstance(pin, Ok)
    assert pin.ok.schema_id == "artagon/tool-pin/v1"
    assert pin.ok.tool == "skillopt"
    assert pin.ok.version == "0.2.0"
    assert pin.ok.license == "MIT"
    assert pin.ok.commit == "e4ea6a6771e797ef820cdd8bfea64c57e0481065"
    assert pin.ok.reviewed_component.sha256 == (
        "9a0d3ef5d9000a4ca42eb826d18600db905909169cdcf2768d51bc7882b3886b"
    )
    assert pin.ok.entrypoint == "artagon_eval_skillopt.isolated_main"
    assert pin.ok.allowed_sleep_subcommands == ("dry-run",)
    assert pin.ok.refused_sleep_tokens == ("run", "adopt", "schedule", "--auto-adopt")


def test_fresh_entrypoint_import_never_reads_packaged_resources() -> None:
    program = """
import importlib.resources
import sys

def forbid(*args, **kwargs):
    raise AssertionError("package data read during import")

importlib.resources.files = forbid
import artagon_eval_skillopt.plugin
assert "skillopt_sleep" not in sys.modules
assert "skillopt_sleep.__main__" not in sys.modules
"""
    result = subprocess.run(
        (sys.executable, "-I", "-c", program),
        check=False,
        capture_output=True,
        timeout=15,
    )
    assert result.returncode == 0, result.stderr.decode("utf-8")
