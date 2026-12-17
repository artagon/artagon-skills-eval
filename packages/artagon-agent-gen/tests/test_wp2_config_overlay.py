"""WP2 D6: the layered config overlay carries convenience defaults and never trust grants."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from hypothesis import given, strategies as st

from artagon_agent_gen.domain.config.overlay import (
    ConfigOverlay,
    find_forbidden_overlay_keys,
    merge_config_overlays,
    parse_config_overlay,
)
from artagon_agent_gen.domain.errors import DomainError, ExitCode, ReasonCode
from artagon_agent_gen.domain.harnesses.ids import HarnessId
from artagon_agent_gen.shell.bootstrap import AppContext, build_app_context
from artagon_agent_gen.shell.config.overlay import (
    PROJECT_OVERLAY_REL_PATH,
    USER_OVERLAY_REL_PATH,
    load_config_overlay,
    load_overlay_layer,
)

from ._support.fakes.env_git import FrozenEnvFake

_FORBIDDEN_DOCS: tuple[tuple[object, str], ...] = (
    ({"trust_python_dsl": True}, "trust_python_dsl"),
    ({"allow_python_dsl": True}, "allow_python_dsl"),
    ({"allow-bundled-hooks": True}, "allow-bundled-hooks"),
    ({"allow_project_stdio_mcp": True}, "allow_project_stdio_mcp"),
    ({"Trust-Policy": True}, "Trust-Policy"),
    ({"hook_allowlist": ["scripts/run.sh"]}, "hook_allowlist"),
    ({"hooks": {"allow_list": ["x"]}}, "hooks.allow_list"),
    ({"hooks": {"allowed_commands": ["x"]}}, "hooks.allowed_commands"),
    ({"dsl": {"enabled": True}}, "dsl"),
    ({"python_dsl": True}, "python_dsl"),
    ({"bundled_hooks": True}, "bundled_hooks"),
    ({"project_stdio_mcp": True}, "project_stdio_mcp"),
    ({"shared_permissions": True}, "shared_permissions"),
    ({"force": True}, "force"),
    ({"permit_all": True}, "permit_all"),
    ({"layers": [{"output_format": "json"}, {"trusted": True}]}, "layers.1.trusted"),
    ({"output_format": "json", "nested": {"deep": {"DSL_TRUST": 1}}}, "nested.deep.DSL_TRUST"),
)


def _ctx(home: Path) -> AppContext:
    return build_app_context(env=FrozenEnvFake(values={}, home=home))


def _write(root: Path, rel: object, doc: object) -> Path:
    path = root / str(rel)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc) + "\n", encoding="utf-8")
    return path


def test_overlay_accepts_only_inert_defaults_and_merges_layers() -> None:
    overlay = parse_config_overlay(
        {
            "output_format": "json",
            "agent_targets": ["claude", "cursor", "antigravity_ide"],
            "mcp_providers": ["claude", "windsurf"],
            "mcp_preset": "read-only",
            "strict_projections": True,
        }
    )
    assert overlay.agent_targets == (
        HarnessId.CLAUDE,
        HarnessId.CURSOR,
        HarnessId.ANTIGRAVITY_IDE,
    )
    assert overlay.mcp_providers == (HarnessId.CLAUDE, HarnessId.WINDSURF)
    assert parse_config_overlay({}) == ConfigOverlay()
    assert find_forbidden_overlay_keys(dict.fromkeys(ConfigOverlay.model_fields)) == ()

    user = parse_config_overlay({"output_format": "json", "mcp_preset": "strict"})
    project = parse_config_overlay({"mcp_preset": "developer", "strict_projections": False})
    merged = merge_config_overlays(user, project)
    assert merged.output_format == "json"
    assert merged.mcp_preset == "developer"
    assert merged.strict_projections is False
    assert merge_config_overlays() == ConfigOverlay()
    assert merge_config_overlays(merged, ConfigOverlay()) == merged


@pytest.mark.parametrize(("doc", "path"), _FORBIDDEN_DOCS)
def test_overlay_refuses_trust_grants_hook_allowlists_and_dsl_trust(doc: object, path: str) -> None:
    assert path in find_forbidden_overlay_keys(doc)
    with pytest.raises(DomainError) as exc_info:
        _ = parse_config_overlay(doc)
    assert exc_info.value.exit_code is ExitCode.TRUST_DENIED
    assert exc_info.value.reason_code is ReasonCode.TRUST_DENIED


@pytest.mark.parametrize(
    "doc",
    [
        ["output_format"],
        "json",
        None,
        {"unknown_field": 1},
        {"output_format": "yaml"},
        {"agent_targets": ["windsurf"]},
        {"agent_targets": ["bogus"]},
        {"mcp_providers": ["ntm"]},
        {"mcp_preset": "root"},
        {"strict_projections": "yes"},
        {"agent_targets": "claude"},
    ],
)
def test_overlay_rejects_unknown_or_invalid_fields(doc: object) -> None:
    with pytest.raises(DomainError) as exc_info:
        _ = parse_config_overlay(doc)
    assert exc_info.value.exit_code is ExitCode.VALIDATION
    assert exc_info.value.reason_code is ReasonCode.VALIDATION_FAILED


@given(
    prefix=st.sampled_from(["", "x_", "my-", "A"]),
    core=st.sampled_from(["trust", "TRUST", "allowlist", "Allow_List", "allow-list", "dsl"]),
    suffix=st.sampled_from(["", "_x", "-grant", "ed"]),
    depth=st.integers(min_value=0, max_value=3),
)
def test_overlay_forbidden_key_detection_is_case_and_depth_insensitive(
    prefix: str, core: str, suffix: str, depth: int
) -> None:
    key = f"{prefix}{core}{suffix}"
    doc: object = {key: True}
    for level in range(depth):
        doc = {f"level{level}": [doc]} if level % 2 else {f"level{level}": doc}
    assert any(found.endswith(key) for found in find_forbidden_overlay_keys(doc))
    with pytest.raises(DomainError) as exc_info:
        _ = parse_config_overlay(doc)
    assert exc_info.value.exit_code is ExitCode.TRUST_DENIED


def test_overlay_loader_layers_user_then_project_and_fails_closed(tmp_path: Path) -> None:
    home = tmp_path / "home"
    proj = tmp_path / "proj"
    home.mkdir()
    proj.mkdir()
    ctx = _ctx(home)

    assert load_config_overlay(ctx) == ConfigOverlay()
    assert load_config_overlay(ctx, project_dir=proj) == ConfigOverlay()
    assert load_config_overlay(_ctx(tmp_path / "no-home"), project_dir=proj) == ConfigOverlay()

    _ = _write(home, USER_OVERLAY_REL_PATH, {"output_format": "json", "mcp_preset": "strict"})
    project_file = _write(proj, PROJECT_OVERLAY_REL_PATH, {"mcp_preset": "research"})
    assert load_config_overlay(ctx).mcp_preset == "strict"
    merged = load_config_overlay(ctx, project_dir=proj)
    assert (merged.output_format, merged.mcp_preset) == ("json", "research")

    _ = _write(proj, PROJECT_OVERLAY_REL_PATH, {"allow_bundled_hooks": True})
    with pytest.raises(DomainError) as denied:
        _ = load_config_overlay(ctx, project_dir=proj)
    assert denied.value.exit_code is ExitCode.TRUST_DENIED
    assert load_config_overlay(ctx).output_format == "json"

    project_file.write_text("{not json", encoding="utf-8")
    with pytest.raises(DomainError) as malformed:
        _ = load_overlay_layer(proj, PROJECT_OVERLAY_REL_PATH, ctx)
    assert malformed.value.reason_code is ReasonCode.SCHEMA_PARSE_ERROR

    project_file.write_bytes(b"\xff\xfe\x00")
    with pytest.raises(DomainError) as undecodable:
        _ = load_overlay_layer(proj, PROJECT_OVERLAY_REL_PATH, ctx)
    assert undecodable.value.exit_code is ExitCode.VALIDATION

    outside = _write(tmp_path, "outside.json", {"output_format": "json"})
    project_file.unlink()
    project_file.symlink_to(outside)
    with pytest.raises(DomainError):
        _ = load_overlay_layer(proj, PROJECT_OVERLAY_REL_PATH, ctx)
