"""Registry discovery and native hook compilation contracts."""

from __future__ import annotations

import json
import shlex
import tomllib
from pathlib import Path
from typing import TypeGuard

import pytest
from expression import Error, Some
from hypothesis import given, strategies as st
from pydantic import ValidationError
from rpds import HashTrieMap

from artagon_eval_core.domain.capability import HookDialectName, HookTargetRouting
from artagon_eval_core.domain.errors import AdapterUnavailableError, map_error_to_exit_code
from artagon_eval_core.plugins.hooks_compiler import (
    build_shim_module_command,
    create_hook_plugin_manager,
    encode_hooks_for_routing,
    merge_hook_text,
    resolve_hook_target_paths,
)
from artagon_eval_core.plugins.hookspecs import HookBuildContext, HookContribution
from artagon_eval_core.plugins.registry import PluginRegistry


def _routing(dialect: HookDialectName, *, toml: bool = False) -> HookTargetRouting:
    return HookTargetRouting(
        default_home_rel=".vendor",
        home_env_var=Some("VENDOR_HOME"),
        user_hook_rel="settings.json",
        workspace_hook_rel=Some(".vendor/hooks.json"),
        format="toml" if toml else "json",
        dialect=dialect,
        events=("PreToolUse", "Stop"),
        matcher_events=("PreToolUse",),
        stdout_ack_events=HashTrieMap({"PreToolUse": "allow"}),
        namespace_key=Some("trace"),
    )


def _contribution(command: str = "echo managed") -> HookContribution:
    return HookContribution(plugin_id="trace", event_name="PreToolUse", command=command)


def _set_attribute(instance: object, name: str, value: object) -> None:
    setattr(instance, name, value)


def _hook_batches(value: object) -> TypeGuard[list[tuple[HookContribution, ...]]]:
    return isinstance(value, list)


def test_registry_lists_metadata_without_loading_and_missing_adapter_fails_closed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    loaded: list[str] = []

    class EntryPoint:
        name = "installed"

        def load(self) -> object:
            loaded.append(self.name)
            raise AssertionError("discovery must not import")

    def entry_points(*, group: str) -> tuple[EntryPoint, ...]:
        assert group.startswith("artagon_eval.")
        return (EntryPoint(),)

    monkeypatch.setattr("importlib.metadata.entry_points", entry_points)
    registry = PluginRegistry()
    assert registry.list_benchmarks() == ("installed",)
    assert loaded == []
    result = registry.get_benchmark("waza")
    assert isinstance(result, Error)
    assert isinstance(result.error, AdapterUnavailableError)
    assert map_error_to_exit_code(result.error) == 69
    assert result.error.install_extra == "waza"
    assert loaded == []


def test_broken_adapter_factory_returns_redacted_exit_69(monkeypatch: pytest.MonkeyPatch) -> None:
    class BrokenFactoryError(Exception):
        pass

    def factory() -> object:
        raise BrokenFactoryError("synthetic adapter exception")

    class EntryPoint:
        name = "waza"

        def load(self) -> object:
            return factory

    def entry_points(*, group: str) -> tuple[EntryPoint, ...]:
        return (EntryPoint(),)

    monkeypatch.setattr("importlib.metadata.entry_points", entry_points)
    result = PluginRegistry().get_benchmark("waza")
    assert isinstance(result, Error)
    assert isinstance(result.error, AdapterUnavailableError)
    assert map_error_to_exit_code(result.error) == 69
    assert "synthetic adapter exception" not in str(result.error.message)


def test_hook_models_are_strict_and_frozen() -> None:
    context = HookBuildContext(
        harness="claude", shim_python_executable="python", pythonpath_src="src"
    )
    contribution = _contribution()
    with pytest.raises(ValidationError, match="frozen"):
        _set_attribute(context, "harness", "codex")
    with pytest.raises(ValidationError, match="frozen"):
        _set_attribute(contribution, "command", "changed")
    with pytest.raises(ValidationError):
        _ = HookContribution.model_validate(
            {"plugin_id": "x", "event_name": "e", "command": "c", "timeout_seconds": True}
        )


def test_default_plugin_contributes_trace_commands() -> None:
    routing = _routing("nested_matcher_groups")
    context = HookBuildContext(
        harness="claude",
        shim_python_executable="/path with space/python",
        pythonpath_src="/src dir",
        routing=Some(routing),
        descriptor_path="/work/descriptor with space.json",
    )
    caller = create_hook_plugin_manager().subset_hook_caller("collect_hook_contributions", ())
    results: object = caller(ctx=context)
    assert _hook_batches(results)
    assert len(results) == 1
    contributions = results[0]
    assert tuple(item.event_name for item in contributions) == ("PreToolUse", "Stop")
    first = contributions[0]
    assert first.matcher == ".*"
    assert shlex.split(first.command) == [
        "env",
        "PYTHONSAFEPATH=1",
        "PYTHONPATH=/src dir",
        "/path with space/python",
        "-P",
        "-s",
        "-m",
        "artagon_eval_core.shims.hook_sink",
        "--descriptor",
        "/work/descriptor with space.json",
        "--event",
        "PreToolUse",
        "--agy-allow",
    ]


def test_merge_rejects_duplicate_json_keys() -> None:
    routing = _routing("nested_matcher_groups")
    with pytest.raises(ValueError, match="duplicate keys"):
        _ = merge_hook_text('{"hooks": {}, "hooks": {}}', routing, [_contribution()])


def test_paths_and_command_validation() -> None:
    routing = _routing("event_array")
    paths = resolve_hook_target_paths(
        routing,
        env={"VENDOR_HOME": "/override"},
        home_dir=Path("/home/example"),
        workspace_dir=Path("/work"),
    )
    assert paths.user_hook_path == Path("/override/settings.json")
    assert paths.workspace_hook_path == Path("/work/.vendor/hooks.json")
    with pytest.raises(ValueError, match="module name"):
        _ = build_shim_module_command("python", "src", "x;echo bad")


@pytest.mark.parametrize(
    "dialect",
    ["nested_matcher_groups", "namespaced_lifecycle", "versioned_flat_map", "event_array"],
)
def test_encodes_each_native_dialect(dialect: HookDialectName) -> None:
    encoded = encode_hooks_for_routing(_routing(dialect), (_contribution(),))
    if dialect == "namespaced_lifecycle":
        assert encoded["trace"] == {
            "PreToolUse": [
                {
                    "type": "command",
                    "command": "echo managed",
                    "timeout": 5,
                    "name": "eval-pre-tool",
                    "description": "Record PreToolUse event",
                }
            ]
        }
    elif dialect == "event_array":
        assert encoded["hooks"] == [
            {"event": "PreToolUse", "command": "echo managed", "timeout": 5}
        ]
    elif dialect == "versioned_flat_map":
        assert encoded["version"] == 1
        assert encoded["hooks"] == {
            "PreToolUse": [{"type": "command", "command": "echo managed", "timeout": 5}]
        }
    else:
        assert encoded["hooks"] == {
            "PreToolUse": [
                {"hooks": [{"type": "command", "command": "echo managed", "timeout": 5}]}
            ]
        }


@pytest.mark.property
@given(
    command=st.text(alphabet="abcdefghijklmnopqrstuvwxyz0123456789 -_", min_size=1).filter(
        str.strip
    )
)
@pytest.mark.parametrize(
    ("dialect", "toml"),
    [
        ("nested_matcher_groups", False),
        ("namespaced_lifecycle", False),
        ("versioned_flat_map", False),
        ("event_array", False),
        ("event_array", True),
    ],
)
def test_merge_is_idempotent_and_preserves_user_data(
    dialect: HookDialectName,
    toml: bool,
    command: str,
) -> None:
    routing = _routing(dialect, toml=toml)
    if toml:
        existing = 'theme = "dark"\n\n[[hooks]]\nevent = "PreToolUse"\ncommand = "user-command"\n'
    elif dialect == "namespaced_lifecycle":
        existing = json.dumps(
            {"theme": "dark", "trace": {"PreToolUse": [{"command": "user-command"}]}}
        )
    elif dialect == "event_array":
        existing = json.dumps(
            {"theme": "dark", "hooks": [{"event": "PreToolUse", "command": "user-command"}]}
        )
    else:
        existing = json.dumps(
            {"theme": "dark", "hooks": {"PreToolUse": [{"command": "user-command"}]}}
        )
    once = merge_hook_text(existing, routing, (_contribution(command),))
    twice = merge_hook_text(once, routing, (_contribution(command),))
    assert twice == once
    decoded = tomllib.loads(twice) if toml else json.loads(twice)
    assert decoded["theme"] == "dark"
    assert "user-command" in twice
    assert _contribution(command).command in twice
