"""Split A CLI: `hooks compile/check` policy IR, user-scope pins, and Rust delegation."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Final

import pytest
from typer.testing import CliRunner

from artagon_agent_gen.cli.commands._hooks_delegate import delegate_argv
from artagon_agent_gen.cli.commands.hooks import hooks_app
from artagon_agent_gen.domain.errors import DomainError, ExitCode, ReasonCode
from artagon_agent_gen.shell.hooks._delegate import (
    exec_allowed,
    resolve_hooks_binary,
)
from artagon_agent_gen.shell.hooks._trust_pins import merge_hook_pins, parse_cli_pin

RUNNER: Final = CliRunner()
BUNDLE: Final = {
    "name": "security-guards",
    "rules": [
        {
            "event": {"kind": "canonical", "event": "pre_tool_use"},
            "matcher": "Bash",
            "handler": {"kind": "policy", "reason": "Blocked", "command_regex": [r"\brm\b"]},
        }
    ],
}


def _spec(tmp_path: Path) -> Path:
    spec_dir = tmp_path / "project"
    spec_dir.mkdir()
    spec = spec_dir / "hooks.json"
    spec.write_text(json.dumps(BUNDLE), encoding="utf-8")
    return spec


def _digest(spec: Path) -> str:
    import hashlib

    return hashlib.sha256(spec.read_bytes()).hexdigest()


def _pin_file(directory: Path, body: str, mode: int = 0o600) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "trust.toml"
    path.write_text(body, encoding="utf-8")
    path.chmod(mode)
    return path


def test_compile_emits_policy_ir_and_check_detects_ir_drift(tmp_path: Path) -> None:
    spec = _spec(tmp_path)
    out = tmp_path / "out"
    base = [str(spec), "-o", str(out), "-t", "claude", "--allow-bundled-hooks", "-f", "json"]
    comp = RUNNER.invoke(hooks_app, ["compile", *base])
    assert comp.exit_code == 0, comp.stdout
    payload = json.loads(comp.stdout)
    assert payload["policy_ir"]["rel_path"] == "hooks/policy-ir.json"
    ir = json.loads((out / "hooks" / "policy-ir.json").read_text(encoding="utf-8"))
    assert ir["rules"][0]["rule_id"] == "security-guards-r0"
    assert "hooks/policy-ir.json" in payload["write_report"]["written"]
    clean = RUNNER.invoke(hooks_app, ["check", *base])
    assert clean.exit_code == 0, clean.stdout
    (out / "hooks" / "policy-ir.json").write_text("{}\n", encoding="utf-8")
    drift = RUNNER.invoke(hooks_app, ["check", *base])
    assert drift.exit_code == int(ExitCode.DRIFT)
    assert json.loads(drift.stdout)["drifts"][0]["rel_path"] == "hooks/policy-ir.json"


def test_fast_server_and_non_claude_routing(tmp_path: Path) -> None:
    spec = _spec(tmp_path)
    args = ["validate", str(spec), "-t", "claude,codex", "--allow-bundled-hooks", "-f", "json"]
    http_only = RUNNER.invoke(hooks_app, args)
    assert http_only.exit_code == int(ExitCode.POLICY)
    assert json.loads(http_only.stdout)["reason_code"] == ReasonCode.POLICY_VIOLATION.value
    fast = RUNNER.invoke(hooks_app, [*args, "--fast-server"])
    assert fast.exit_code == 0, fast.stdout
    assert json.loads(fast.stdout)["policy_ir"]["rules"] == 1


def test_user_scope_allowlist_and_cli_pins_authorize(tmp_path: Path) -> None:
    spec = _spec(tmp_path)
    args = ["validate", str(spec), "-t", "claude", "-f", "json"]
    denied = RUNNER.invoke(hooks_app, args)
    assert denied.exit_code == int(ExitCode.TRUST_DENIED)
    body = f'schema_version = "hook-trust/v1"\n[bundle_pins]\nsecurity-guards = "{_digest(spec)}"\n'
    pins = _pin_file(tmp_path / "home" / ".config" / "agent-gen", body)
    via_file = RUNNER.invoke(hooks_app, [*args, "--hook-allowlist", str(pins)])
    assert via_file.exit_code == 0, via_file.stdout
    via_cli = RUNNER.invoke(
        hooks_app, [*args, "--trust-hook-sha256", f"security-guards={_digest(spec)}"]
    )
    assert via_cli.exit_code == 0, via_cli.stdout
    wrong = RUNNER.invoke(hooks_app, [*args, "--trust-hook-sha256", f"security-guards={'0' * 64}"])
    assert wrong.exit_code == int(ExitCode.TRUST_DENIED)


def test_project_scope_symlinked_and_writable_pin_files_are_refused(tmp_path: Path) -> None:
    spec = _spec(tmp_path)
    body = f'schema_version = "hook-trust/v1"\n[bundle_pins]\nsecurity-guards = "{_digest(spec)}"\n'
    in_project = _pin_file(spec.parent / "pins", body)
    user_dir = tmp_path / "user"
    writable = _pin_file(user_dir / "w", body, mode=0o666)
    target = _pin_file(user_dir / "real", body)
    link = user_dir / "link.toml"
    link.symlink_to(target)
    for pin in (in_project, writable, link):
        res = RUNNER.invoke(
            hooks_app,
            ["validate", str(spec), "-t", "claude", "-f", "json", "--hook-allowlist", str(pin)],
        )
        assert res.exit_code == int(ExitCode.TRUST_DENIED), pin
        assert json.loads(res.stdout)["reason_code"] == ReasonCode.TRUST_DENIED.value


@pytest.mark.parametrize(
    "body",
    [
        'schema_version = "hook-trust/v2"\n',
        'schema_version = "hook-trust/v1"\n[bundle_pins]\nBad_Name = "' + "a" * 64 + '"\n',
        'schema_version = "hook-trust/v1"\n[bundle_pins]\nok = "ABC"\n',
        "not = toml = at all\n",
    ],
)
def test_malformed_pin_files_fail_validation(tmp_path: Path, body: str) -> None:
    pin = _pin_file(tmp_path / "user", body)
    with pytest.raises(DomainError) as exc_info:
        _ = merge_hook_pins(pin, [], project_roots=(tmp_path / "project",))
    assert exc_info.value.exit_code is ExitCode.VALIDATION


def test_cli_pin_parsing_and_conflicts() -> None:
    good = "a" * 64
    assert parse_cli_pin(f"demo={good}") == ("demo", good)
    for raw in ("demo", f"Demo={good}", "demo=xyz"):
        with pytest.raises(DomainError, match=r"(?i)pin|expected"):
            _ = parse_cli_pin(raw)
    with pytest.raises(DomainError, match="Conflicting"):
        _ = merge_hook_pins(None, [f"demo={good}", f"demo={'b' * 64}"], project_roots=())
    assert merge_hook_pins(None, [], project_roots=()) is None


def _fake_binary(path: Path, record: Path, code: int) -> Path:
    path.write_text(f'#!/bin/sh\nprintf "%s\\n" "$@" > "{record}"\nexit {code}\n', encoding="utf-8")
    path.chmod(0o755)
    return path


def test_delegation_uses_subprocess_and_forwards_args(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    record = tmp_path / "args.txt"
    hooks_bin = _fake_binary(tmp_path / "agent-gen-hooks", record, 7)
    dispatch_bin = _fake_binary(tmp_path / "agent-gen-hook-dispatch", record, 2)
    monkeypatch.setenv("AGENT_GEN_HOOKS_BIN", str(hooks_bin))
    monkeypatch.setenv("AGENT_GEN_HOOK_DISPATCH_BIN", str(dispatch_bin))
    serve = RUNNER.invoke(hooks_app, ["serve", "--ir", "x.json", "--help"])
    assert serve.exit_code == 7
    assert record.read_text(encoding="utf-8").split() == ["serve", "--ir", "x.json", "--help"]
    disp = RUNNER.invoke(hooks_app, ["dispatch", "--event", "PreToolUse", "--fail-closed"])
    assert disp.exit_code == 2
    assert record.read_text(encoding="utf-8").split() == ["--event", "PreToolUse", "--fail-closed"]
    for name in ("pin", "verify", "status"):
        assert RUNNER.invoke(hooks_app, [name]).exit_code == 7
        assert record.read_text(encoding="utf-8").split() == [name]


def test_delegation_missing_binary_fails_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AGENT_GEN_HOOKS_BIN", str(tmp_path / "missing"))
    res = RUNNER.invoke(hooks_app, ["status", "--format", "json"])
    assert res.exit_code == int(ExitCode.IO_CONFIG)
    assert json.loads(res.stdout)["reason_code"] == ReasonCode.IO_CONFIG_ERROR.value
    monkeypatch.setenv("AGENT_GEN_HOOKS_BIN", "relative/bin")
    assert RUNNER.invoke(hooks_app, ["status"]).exit_code == int(ExitCode.IO_CONFIG)


def test_binary_resolution_order_and_exec_policy(tmp_path: Path) -> None:
    tmp_path.chmod(0o700)
    dev = tmp_path / "release"
    dev.mkdir(mode=0o700)
    dev_bin = _fake_binary(dev / "agent-gen-hooks", tmp_path / "r", 0)
    path_bin = _fake_binary(tmp_path / "path-bin", tmp_path / "r2", 0)
    on_path = str(path_bin)
    assert resolve_hooks_binary("hooks", env={}, dev_release_dir=dev) == dev_bin.resolve()
    found = resolve_hooks_binary("hooks", env={}, dev_release_dir=None, which=lambda _n: on_path)
    assert found == path_bin.resolve()
    with pytest.raises(DomainError, match="not found"):
        _ = resolve_hooks_binary("dispatch", env={}, dev_release_dir=dev, which=lambda _n: None)
    assert exec_allowed(env={}, argv0="/usr/local/bin/agent-gen", main_module=None) is (
        os.name == "posix"
    )
    assert exec_allowed(env={}, argv0="pytest", main_module="artagon_agent_gen.cli.__main__") is (
        os.name == "posix"
    )
    assert not exec_allowed(env={}, argv0="pytest", main_module="pytest.__main__")
    assert not exec_allowed(
        env={"AGENT_GEN_HOOKS_NO_EXEC": "1"}, argv0="agent-gen", main_module=None
    )
    assert delegate_argv("dispatch", "dispatch", ["--x"]) == ["--x"]
    assert delegate_argv("serve", "hooks", ["--x"]) == ["serve", "--x"]
