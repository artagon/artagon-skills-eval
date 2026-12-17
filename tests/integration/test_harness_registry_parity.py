"""Read-only cross-package parity between eval-core harness catalogs and agent-gen HARNESS_REGISTRY."""

from __future__ import annotations

import importlib.resources as resources
from pathlib import Path
from typing import cast

import pytest
import yaml
from expression import Ok

from artagon_agent_gen.domain.harnesses import (
    HARNESS_REGISTRY,
    HarnessId,
    get_harness_profile,
)
from artagon_agent_gen.domain.harnesses.registry import assert_all_descriptors_consistent
from artagon_eval_core.shell.catalog_loader import load_all_capabilities

_EVAL_TO_AGENT_GEN_ID: dict[str, HarnessId] = {
    "agy": HarnessId.ANTIGRAVITY,
    "claude": HarnessId.CLAUDE,
    "codex": HarnessId.CODEX,
    "copilot": HarnessId.COPILOT,
    "grok": HarnessId.GROK,
}
_EXPECTED_CAMPAIGN_HARNESSES: frozenset[str] = frozenset({"agy", "claude", "codex", "copilot"})
_PINNED_NON_CAMPAIGN_DIVERGENCE: dict[str, tuple[str, str]] = {
    "grok": (".grok/settings.json", ".grok/hooks"),
}


def _load_eval_harness_yamls() -> dict[str, dict[str, object]]:
    harnesses_pkg = resources.files("artagon_eval_core.data.harnesses")
    loaded: dict[str, dict[str, object]] = {}
    for entry in sorted(harnesses_pkg.iterdir(), key=lambda p: p.name):
        if not entry.name.endswith(".yaml"):
            continue
        raw = cast(dict[str, object], yaml.safe_load(entry.read_text(encoding="utf-8")))
        harness_name = str(raw["harness"])
        loaded[harness_name] = raw
    return loaded


def test_every_eval_core_harness_maps_to_canonical_agent_gen_profile() -> None:
    assert_all_descriptors_consistent()
    eval_harnesses = _load_eval_harness_yamls()
    assert set(eval_harnesses) == set(_EVAL_TO_AGENT_GEN_ID)
    campaign_loaded = load_all_capabilities(campaign_only=True)
    assert isinstance(campaign_loaded, Ok)
    assert set(campaign_loaded.ok) == _EXPECTED_CAMPAIGN_HARNESSES
    for eval_name, expected_id in _EVAL_TO_AGENT_GEN_ID.items():
        profile = get_harness_profile(eval_name)
        assert profile.harness_id is expected_id
        assert expected_id in HARNESS_REGISTRY


@pytest.mark.parametrize("eval_name", sorted(_EVAL_TO_AGENT_GEN_ID))
def test_shared_harness_hook_env_and_workspace_paths_align(eval_name: str) -> None:
    eval_doc = _load_eval_harness_yamls()[eval_name]
    profile = get_harness_profile(eval_name)
    campaign_loaded = load_all_capabilities(campaign_only=True)
    assert isinstance(campaign_loaded, Ok)
    campaign_names = set(campaign_loaded.ok)

    hooks_section = cast(dict[str, object], eval_doc["hooks"])
    home_env = hooks_section.get("home_env_var")
    if isinstance(home_env, str) and home_env:
        all_env_overrides = {
            str(v) for scope_paths in profile.paths.values() for v in scope_paths.env_overrides
        }
        assert home_env in all_env_overrides, (
            f"{eval_name}: eval-core home_env_var={home_env!r} missing from agent-gen profile overrides"
        )

    workspace_hook_rel = str(hooks_section["workspace_hook_rel"])
    assert "hooks" in profile.paths, f"{eval_name}: agent-gen profile missing hooks surface"
    ag_hook_projects = {str(p) for p in profile.paths["hooks"].project}
    assert ag_hook_projects, f"{eval_name}: agent-gen profile has empty hooks.project paths"
    if eval_name in campaign_names:
        # Active eval harnesses must align directly with agent-gen project hook paths.
        assert any(
            workspace_hook_rel == proj or workspace_hook_rel.startswith(f"{proj}/")
            for proj in ag_hook_projects
        ), f"{eval_name}: {workspace_hook_rel!r} not aligned with {sorted(ag_hook_projects)}"
    else:
        # Non-campaign divergence must be explicitly pinned (currently only grok).
        assert eval_name in _PINNED_NON_CAMPAIGN_DIVERGENCE, (
            f"Unpinned non-campaign harness: {eval_name}"
        )
        expected_eval_path, expected_ag_path = _PINNED_NON_CAMPAIGN_DIVERGENCE[eval_name]
        assert workspace_hook_rel == expected_eval_path
        assert expected_ag_path in ag_hook_projects
        assert workspace_hook_rel.split("/", 1)[0] == expected_ag_path.split("/", 1)[0]


def test_eval_core_and_agent_gen_share_canonical_plugin_manifest_roots() -> None:
    repo_root = Path(__file__).resolve().parents[2]
    claude_profile = get_harness_profile("claude")
    codex_profile = get_harness_profile("codex")
    assert claude_profile.plugins is not None
    assert codex_profile.plugins is not None
    assert ".claude-plugin/plugin.json" in {str(p) for p in claude_profile.plugins.manifest_paths}
    assert ".codex-plugin/plugin.json" in {str(p) for p in codex_profile.plugins.manifest_paths}
    if (repo_root / ".claude-plugin/plugin.json").is_file():
        assert (repo_root / ".codex-plugin/plugin.json").is_file()
