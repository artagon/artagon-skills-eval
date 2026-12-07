"""Registry discovery and native hook compilation contracts."""

from __future__ import annotations

import json
import shlex
import tomllib
from collections.abc import Callable
from pathlib import Path
from typing import Final, TypeGuard

import pytest
from expression import Error, Ok, Some
from hypothesis import given, strategies as st
from pydantic import ValidationError
from rpds import HashTrieMap

from artagon_eval_core.domain.capability import HookDialectName, HookTargetRouting
from artagon_eval_core.domain.errors import AdapterUnavailableError, map_error_to_exit_code
from artagon_eval_core.plugins.contracts import is_benchmark_adapter
from artagon_eval_core.plugins.hooks_compiler import (
    build_shim_module_command,
    create_hook_plugin_manager,
    encode_hooks_for_routing,
    merge_hook_text,
    resolve_hook_target_paths,
)
from artagon_eval_core.plugins.hookspecs import HookBuildContext, HookContribution
from artagon_eval_core.plugins.loader import (
    TRUSTED_ADAPTER_DISTRIBUTIONS,
    list_installed_adapters,
    load_adapter,
    normalize_distribution_name,
)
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


class _Distribution:
    def __init__(self, name: str) -> None:
        self.name = name


_NO_DIST: Final = object()


class _FakeEntryPoint:
    """Minimal `importlib.metadata.EntryPoint` stand-in with a configurable `.dist`."""

    def __init__(
        self,
        name: str,
        load: Callable[[], object],
        dist: object = "artagon-eval-waza",
    ) -> None:
        self.name = name
        self._load = load
        if dist is not _NO_DIST:
            self.dist = _Distribution(dist) if isinstance(dist, str) else dist

    def load(self) -> object:
        return self._load()


def _install(monkeypatch: pytest.MonkeyPatch, *eps: _FakeEntryPoint) -> None:
    def entry_points(*, group: str) -> tuple[_FakeEntryPoint, ...]:
        assert group.startswith("artagon_eval.")
        return eps

    monkeypatch.setattr("importlib.metadata.entry_points", entry_points)


def _must_not_load() -> object:
    raise AssertionError("discovery must not import")


class _BenchAdapter:
    name = "waza"
    install_extra = "waza"

    def run_benchmark(self, request: object, deps: object) -> object:
        return (request, deps)


def _benchmark_error(name: str = "waza") -> AdapterUnavailableError:
    result = PluginRegistry().get_benchmark(name)
    assert isinstance(result, Error)
    assert isinstance(result.error, AdapterUnavailableError)
    assert map_error_to_exit_code(result.error) == 69
    return result.error


def test_registry_lists_metadata_without_loading_and_missing_adapter_fails_closed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install(monkeypatch, _FakeEntryPoint("installed", _must_not_load))
    registry = PluginRegistry()
    assert registry.list_benchmarks() == ("installed",)
    error = _benchmark_error("waza")
    assert error.reason_code == "optional_dependency_missing"
    assert error.install_extra == "waza"


def test_broken_adapter_factory_returns_redacted_exit_69(monkeypatch: pytest.MonkeyPatch) -> None:
    class BrokenFactoryError(Exception):
        pass

    def factory() -> object:
        raise BrokenFactoryError("synthetic adapter exception")

    _install(monkeypatch, _FakeEntryPoint("waza", lambda: factory))
    error = _benchmark_error()
    assert error.reason_code == "adapter_factory_failed"
    assert "synthetic adapter exception" not in str(error.message)


@pytest.mark.parametrize(
    "dist",
    ["artagon-eval-waza", "Artagon_Eval.Waza", "ARTAGON-EVAL-OBSERVABILITY", "artagon_eval_dspy"],
)
def test_trusted_first_party_distribution_loads(monkeypatch: pytest.MonkeyPatch, dist: str) -> None:
    _install(monkeypatch, _FakeEntryPoint("waza", lambda: _BenchAdapter, dist=dist))
    assert PluginRegistry().list_benchmarks() == ("waza",)
    result = PluginRegistry().get_benchmark("waza")
    assert isinstance(result, Ok)
    assert isinstance(result.ok, _BenchAdapter)


@pytest.mark.parametrize(
    "dist",
    ["evil-artagon-eval-waza", "artagon-eval-core", "artagon-eval-wazaa", "artagon-skills-eval"],
)
def test_untrusted_distribution_is_rejected_and_not_listed(
    monkeypatch: pytest.MonkeyPatch, dist: str
) -> None:
    loaded: list[str] = []

    def load() -> object:
        loaded.append(dist)
        return _BenchAdapter

    _install(monkeypatch, _FakeEntryPoint("waza", load, dist=dist))
    assert PluginRegistry().list_benchmarks() == ()
    assert _benchmark_error().reason_code == "adapter_distribution_untrusted"
    assert loaded == []


@pytest.mark.parametrize("dist", [None, _NO_DIST])
def test_entry_point_without_distribution_is_rejected(
    monkeypatch: pytest.MonkeyPatch, dist: object
) -> None:
    _install(monkeypatch, _FakeEntryPoint("waza", _must_not_load, dist=dist))
    assert PluginRegistry().list_benchmarks() == ()
    assert _benchmark_error().reason_code == "adapter_distribution_untrusted"


def test_duplicate_entry_point_shadowing_is_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    _install(
        monkeypatch,
        _FakeEntryPoint("waza", _must_not_load),
        _FakeEntryPoint("waza", _must_not_load, dist="shadow-waza"),
    )
    assert _benchmark_error().reason_code == "adapter_entry_point_ambiguous"
    _install(
        monkeypatch,
        _FakeEntryPoint("waza", _must_not_load),
        _FakeEntryPoint("waza", _must_not_load, dist="artagon-eval-waza"),
    )
    assert _benchmark_error().reason_code == "adapter_entry_point_ambiguous"


@pytest.mark.parametrize(
    ("exc", "reason"),
    [
        (ImportError("synthetic secret import"), "optional_dependency_missing"),
        (ModuleNotFoundError("synthetic secret module"), "optional_dependency_missing"),
        (AttributeError("synthetic secret attr"), "adapter_load_failed"),
        (RuntimeError("synthetic secret runtime"), "adapter_load_failed"),
    ],
)
def test_entry_point_load_exceptions_are_wrapped(
    monkeypatch: pytest.MonkeyPatch, exc: Exception, reason: str
) -> None:
    def load() -> object:
        raise exc

    _install(monkeypatch, _FakeEntryPoint("waza", load))
    result = load_adapter(
        "artagon_eval.benchmarks",
        "waza",
        install_extra="waza",
        protocol_guard=is_benchmark_adapter,
    )
    assert isinstance(result, Error)
    assert isinstance(result.error, AdapterUnavailableError)
    assert result.error.reason_code == reason
    assert "synthetic secret" not in str(result.error.message)


def test_non_callable_and_contract_mismatch_factories(monkeypatch: pytest.MonkeyPatch) -> None:
    _install(monkeypatch, _FakeEntryPoint("waza", lambda: 42))
    assert _benchmark_error().reason_code == "adapter_factory_invalid"
    _install(monkeypatch, _FakeEntryPoint("waza", lambda: object))
    assert _benchmark_error().reason_code == "adapter_contract_mismatch"


def test_memory_error_is_not_swallowed(monkeypatch: pytest.MonkeyPatch) -> None:
    def load() -> object:
        raise MemoryError

    _install(monkeypatch, _FakeEntryPoint("waza", load))
    with pytest.raises(MemoryError):
        _ = load_adapter(
            "artagon_eval.benchmarks",
            "waza",
            install_extra="waza",
            protocol_guard=is_benchmark_adapter,
        )


def test_discovery_snapshots_entry_points_per_call(monkeypatch: pytest.MonkeyPatch) -> None:
    _install(monkeypatch, _FakeEntryPoint("first", _must_not_load))
    assert list_installed_adapters("artagon_eval.benchmarks") == ("first",)
    _install(monkeypatch, _FakeEntryPoint("second", _must_not_load))
    assert list_installed_adapters("artagon_eval.benchmarks") == ("second",)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("artagon-eval-waza", "artagon-eval-waza"),
        ("Artagon_Eval.WAZA", "artagon-eval-waza"),
        ("artagon__eval--waza", "artagon-eval-waza"),
    ],
)
def test_normalize_distribution_name(raw: str, expected: str) -> None:
    assert normalize_distribution_name(raw) == expected
    assert expected in TRUSTED_ADAPTER_DISTRIBUTIONS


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
