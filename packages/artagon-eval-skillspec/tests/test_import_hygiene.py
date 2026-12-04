"""Importing the adapter performs zero data-file disk I/O; the pin loads only on demand."""

from __future__ import annotations

import ast
import json
import subprocess
import sys
from importlib import resources
from typing import Final

import pytest

MODULES: Final = (
    "artagon_eval_skillspec",
    "artagon_eval_skillspec._common",
    "artagon_eval_skillspec.pin_manifest",
    "artagon_eval_skillspec.pin_verify",
    "artagon_eval_skillspec.pin_runner",
    "artagon_eval_skillspec.phase1_models",
    "artagon_eval_skillspec.phase1_operators",
    "artagon_eval_skillspec.phase1_policy",
    "artagon_eval_skillspec.phase1_staging",
    "artagon_eval_skillspec.phase1_search",
    "artagon_eval_skillspec.plugin",
)

# Dependencies are imported before the audit hook is installed, so the hook records only
# the file opens caused by importing the adapter modules themselves.
_PROBE: Final = """
import importlib, json, sys
import artagon_eval_core.plugins.contracts
import artagon_eval_core.domain.billing
import artagon_eval_core.domain.model_spec
import artagon_eval_core.ports.filesystem
import artagon_eval_core.runtime.child_env
import artagon_eval_core.runtime.jcs
import artagon_eval_core.runtime.latch
import artagon_eval_core.runtime.patch
import artagon_eval_core.runtime.proposer
import importlib.resources

opened = []


def hook(event, args):
    if event == "open":
        opened.append(str(args[0]))


sys.addaudithook(hook)
for name in json.loads(sys.argv[1]):
    importlib.import_module(name)
at_import = list(opened)
from artagon_eval_skillspec.pin_manifest import load_packaged_pin

loaded = load_packaged_pin()
print(json.dumps({"at_import": at_import, "on_demand": opened[len(at_import):], "ok": loaded.is_ok()}))
"""


@pytest.fixture(scope="module")
def probe() -> dict[str, object]:
    completed = subprocess.run(
        [sys.executable, "-c", _PROBE, json.dumps(MODULES)],
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )
    assert completed.returncode == 0, completed.stderr
    report: dict[str, object] = json.loads(completed.stdout.strip().splitlines()[-1])
    return report


def test_import_opens_only_python_source_files(probe: dict[str, object]) -> None:
    opened = probe["at_import"]
    assert isinstance(opened, list)
    offenders = [
        path for path in opened if not (path.endswith((".py", ".pyc")) or "__pycache__" in path)
    ]
    assert offenders == []
    assert not any("skillspec_pin.json" in path for path in opened)


def test_packaged_pin_is_read_only_on_demand(probe: dict[str, object]) -> None:
    on_demand = probe["on_demand"]
    assert isinstance(on_demand, list)
    assert probe["ok"] is True
    assert any(path.endswith("skillspec_pin.json") for path in on_demand)


def _module_level_calls(source: str) -> set[str]:
    """Names called by statements that run at import time (outside any def or class body)."""
    names: set[str] = set()
    for statement in ast.parse(source).body:
        if isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        for node in ast.walk(statement):
            if isinstance(node, ast.Call):
                target = node.func
                names.add(target.attr if isinstance(target, ast.Attribute) else ast.unparse(target))
    return names


@pytest.mark.parametrize("module", MODULES[1:])
def test_no_module_level_io_calls(module: str) -> None:
    filename = module.rsplit(".", 1)[1] + ".py"
    source = resources.files("artagon_eval_skillspec").joinpath(filename).read_text("utf-8")
    forbidden = {
        "open",
        "read_text",
        "read_bytes",
        "files",
        "load_packaged_pin",
        "host_environment",
        "host_platform_key",
        "getenv",
    }
    assert _module_level_calls(source) & forbidden == set()
