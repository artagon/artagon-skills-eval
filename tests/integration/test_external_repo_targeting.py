"""External configuration resolution uses packaged defaults and explicit overlays."""

from __future__ import annotations

import json
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest
import typer
from hypothesis import given, strategies as st
from rpds import HashTrieMap
from typer.testing import CliRunner

from artagon_eval_core.cli.cmd_auth import register_auth_commands
from artagon_eval_core.cli.cmd_campaign import register_campaign_commands
from artagon_eval_core.cli.overlays import OverlayTarget, resolve_overlay_config
from artagon_eval_core.cli.services import CliServices, configure_runtime_context


def test_external_repo_without_configs_uses_packaged_defaults(tmp_path: Path) -> None:
    skill = tmp_path / "skills" / "sample-skill" / "SKILL.md"
    skill.parent.mkdir(parents=True)
    _ = skill.write_text(
        "---\nname: sample-skill\ndescription: Sample skill\n---\n", encoding="utf-8"
    )
    result = resolve_overlay_config(OverlayTarget(repo_root=tmp_path))
    assert result.provenance["providers.json"] == "packaged"
    assert result.provenance["keychain-services.json"] == "packaged"
    assert result.provenance["harnesses/codex.yaml"] == "packaged"
    assert result.provenance["schemas/protocol.schema.json"] == "packaged"
    assert not (tmp_path / "configs").exists()


@pytest.mark.parametrize("command", ["preflight", "freeze"])
def test_external_cli_without_configs(tmp_path: Path, command: str) -> None:
    skill = tmp_path / "skills" / "sample-skill" / "SKILL.md"
    skill.parent.mkdir(parents=True)
    _ = skill.write_text(
        "---\nname: sample-skill\ndescription: Sample skill\n---\n", encoding="utf-8"
    )
    protocol = {
        "campaign_id": "external",
        "seed": 7,
        "budget": {"max_wall_seconds": 60},
        "tasks": [{"task_id": "task", "prompt": "evaluate"}],
        "arms": [{"arm_id": "arm", "harness": "codex", "auth": {"auth_mode": "subscription"}}],
    }
    _ = (tmp_path / "protocol.json").write_text(json.dumps(protocol), encoding="utf-8")
    app = typer.Typer()

    @app.callback()
    def init(ctx: typer.Context) -> None:
        configure_runtime_context(ctx, services=CliServices(environment={}))

    register_campaign_commands(app)
    register_auth_commands(app)
    result = CliRunner().invoke(app, [command, "--repo-root", str(tmp_path)])
    assert result.exit_code == 0, result.output
    if command == "freeze":
        assert json.loads(result.stdout)["data"]["model_sources"] == ["providers_seed"]
    else:
        assert '"providers.json": "packaged"' in result.stdout
    assert not (tmp_path / "configs").exists()


@pytest.mark.property
@given(st.integers(), st.integers(), st.integers(), st.booleans(), st.booleans())
def test_four_layer_precedence(
    target_value: int, cli_value: int, cache_value: int, use_cli: bool, use_cache: bool
) -> None:
    with TemporaryDirectory() as directory:
        root = Path(directory)
        config = root / "configs"
        config.mkdir()
        _ = (config / "providers.json").write_text(
            json.dumps({"value": target_value}), encoding="utf-8"
        )
        key = "providers.json"
        cli = {key: cli_value} if use_cli else {}
        cache = {key: cache_value} if use_cache else {}
        result = resolve_overlay_config(
            OverlayTarget(repo_root=root), cli_overrides=cli, operator_cache=cache
        )
        expected = (
            cache_value
            if use_cache
            else cli_value
            if use_cli
            else HashTrieMap({"value": target_value})
        )
        layer = "operator_cache" if use_cache else "cli" if use_cli else "target"
        assert result.values[key] == expected
        assert result.provenance[key] == layer


def test_nested_persistent_cli_value_is_immutable_and_serializable(tmp_path: Path) -> None:
    result = resolve_overlay_config(
        OverlayTarget(repo_root=tmp_path),
        cli_overrides={"custom": HashTrieMap({"nested": (1, 2)})},
    )
    assert result.model_dump(mode="json")["values"]["custom"] == {"nested": [1, 2]}


def test_explicit_missing_config_dir_fails(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="config directory is not a directory"):
        _ = resolve_overlay_config(
            OverlayTarget(repo_root=tmp_path, config_dir=tmp_path / "absent")
        )


def test_malformed_config_resource_fails_closed(tmp_path: Path) -> None:
    config = tmp_path / "configs"
    config.mkdir()
    _ = (config / "providers.json").write_text("[]", encoding="utf-8")
    with pytest.raises(ValueError, match="configuration resource must be an object"):
        _ = resolve_overlay_config(OverlayTarget(repo_root=tmp_path))


def test_nonfinite_cli_values_fail_closed(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="configuration values must be finite"):
        _ = resolve_overlay_config(
            OverlayTarget(repo_root=tmp_path), cli_overrides={"invalid": float("nan")}
        )


def test_source_has_no_hardcoded_external_checkout_paths() -> None:
    root = Path(__file__).resolve().parents[2]
    forbidden = ("Projects/Artagon/" + "artagon-scripts", "../" + "artagon-scripts/")
    paths = (*root.glob("packages/*/src/**/*.py"), *root.glob("scripts/**/*.py"))
    for path in paths:
        content = path.read_text(encoding="utf-8")
        assert not any(pattern in content for pattern in forbidden), path.relative_to(root)
