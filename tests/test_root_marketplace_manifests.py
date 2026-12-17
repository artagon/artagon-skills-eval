"""Validate root repository plugin manifests, marketplaces, and APM lock parity (checkout-only)."""

from __future__ import annotations

import json
import re
import tomllib
from pathlib import Path
from typing import cast

import yaml

_REPO_ROOT = Path(__file__).resolve().parent.parent
_PLUGIN_MANIFESTS = (
    "plugin.json",
    ".claude-plugin/plugin.json",
    ".codex-plugin/plugin.json",
    ".copilot-plugin/plugin.json",
)
_MARKETPLACES = (
    ".claude-plugin/marketplace.json",
    ".agents/plugins/marketplace.json",
)
_LEGACY_RE = re.compile(
    rb"artagon-scripts|plugins/artagon-harness-eval/|artagon_harness_eval|\bkimi\b", re.I
)


def test_root_plugin_and_marketplace_manifests_match_project_version() -> None:
    pyproject = tomllib.loads((_REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    project = cast(dict[str, object], pyproject["project"])
    expected_name = str(project["name"])
    expected_version = str(project["version"])

    for rel in _PLUGIN_MANIFESTS:
        manifest = cast(
            dict[str, object], json.loads((_REPO_ROOT / rel).read_text(encoding="utf-8"))
        )
        assert manifest["name"] == expected_name, rel
        assert manifest["version"] == expected_version, rel
        assert Path(str(manifest["skills"])) == Path("skills"), rel

    for rel in _MARKETPLACES:
        manifest = cast(
            dict[str, object], json.loads((_REPO_ROOT / rel).read_text(encoding="utf-8"))
        )
        assert manifest["name"] == expected_name, rel
        plugins = cast(list[dict[str, object]], manifest["plugins"])
        assert len(plugins) == 1, rel
        plugin = plugins[0]
        assert plugin["name"] == expected_name, rel
        source = plugin["source"]
        if isinstance(source, dict):
            source_map = cast(dict[str, object], source)
            assert source_map["source"] == "local", rel
            source_path = str(source_map["path"])
        else:
            source_path = str(source)
        assert Path(source_path) == Path("."), rel


def test_root_apm_manifest_lockfile_and_exported_skills_have_no_legacy_refs() -> None:
    pyproject = tomllib.loads((_REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    project = cast(dict[str, object], pyproject["project"])

    apm = cast(
        dict[str, object], yaml.safe_load((_REPO_ROOT / "apm.yml").read_text(encoding="utf-8"))
    )
    lock = cast(
        dict[str, object],
        yaml.safe_load((_REPO_ROOT / "apm.lock.yaml").read_text(encoding="utf-8")),
    )
    assert (apm["name"], apm["version"]) == (project["name"], project["version"])
    assert apm["includes"] == ["skills"]
    assert apm["targets"] == ["agent-skills"]
    assert apm["dependencies"] == {"apm": [], "mcp": [], "lsp": []}
    assert lock["lockfile_version"] == "1"
    assert lock["dependencies"] == []
    assert lock["deployments"] == []

    audited = [
        _REPO_ROOT / rel
        for rel in (*_PLUGIN_MANIFESTS, *_MARKETPLACES, "apm.yml", "apm.lock.yaml", "EXTENSION.md")
    ]
    audited.extend(p for p in (_REPO_ROOT / "skills").rglob("*") if p.is_file())
    for path in audited:
        assert not _LEGACY_RE.search(path.read_bytes()), f"Legacy reference in {path}"
