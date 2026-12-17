"""External configuration resolution uses packaged defaults and explicit overlays."""

from __future__ import annotations

import ast
import importlib.util
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from types import ModuleType

import pytest
import typer
from hypothesis import given, strategies as st
from rpds import HashTrieMap
from typer.testing import CliRunner

from artagon_eval_core.cli.cmd_auth import register_auth_commands
from artagon_eval_core.cli.cmd_campaign import register_campaign_commands
from artagon_eval_core.cli.overlays import OverlayTarget, resolve_overlay_config
from artagon_eval_core.cli.services import CliServices, configure_runtime_context
from artagon_eval_core.domain.billing import (
    METERED_BILLING_ENV_PREFIXES,
    METERED_BILLING_ENV_VARS,
)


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


_ROOT = Path(__file__).resolve().parents[2]
_LAUNCHER_PROBES = [
    ("harness-eval.py", ["version"]),
    ("harness-eval-nix-check.py", ["--help"]),
    ("agent-gen.py", ["--version"]),
]
_PKG_AGENT_GEN_LAUNCHER = _ROOT / "packages" / "artagon-agent-gen" / "scripts" / "agent-gen.py"
_SHADOW_MODULE = "import sys\nsys.stderr.write('shadow-module-executed\\n')\nsys.exit(97)\n"
_INTERPRETER_VARS = ("PYTHONPATH", "PYTHONHOME", "PYTHONSTARTUP")


def _inherited_env() -> dict[str, str]:
    return {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(("PYTHON", *METERED_BILLING_ENV_PREFIXES))
        and key not in METERED_BILLING_ENV_VARS
    }


def _launch(
    script: str, args: list[str], cwd: Path, **env: str
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(_ROOT / "scripts" / script), *args],
        cwd=cwd,
        env={**_inherited_env(), **env},
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )


def _load_launcher(script: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        script.replace("-", "_")[:-3], _ROOT / "scripts" / script
    )
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize(("script", "args"), _LAUNCHER_PROBES)
@pytest.mark.parametrize("pythonpath", [None, ".", ""])
def test_launcher_never_executes_modules_from_the_working_directory(
    tmp_path: Path, script: str, args: list[str], pythonpath: str | None
) -> None:
    """FABLE-02 / R2-F10: a target repository must not shadow `structlog` or the CLI."""
    for shadow in ("structlog.py", "typer.py", "artagon_eval_core.py", "artagon_agent_gen.py"):
        _ = (tmp_path / shadow).write_text(_SHADOW_MODULE, encoding="utf-8")
    env = {} if pythonpath is None else {"PYTHONPATH": pythonpath}
    result = _launch(script, args, tmp_path, **env)
    assert result.returncode == 0, result.stderr
    assert "shadow-module-executed" not in result.stderr
    if script == "harness-eval.py":
        assert json.loads(result.stdout)["data"]["package"] == "artagon-eval-core"


@pytest.mark.parametrize("script", [name for name, _ in _LAUNCHER_PROBES])
def test_launcher_source_isolates_all_three_interpreter_forms_and_parses_as_python39(
    script: str,
) -> None:
    source = (_ROOT / "scripts" / script).read_text(encoding="utf-8")
    _ = ast.parse(source, filename=script, feature_version=(3, 9))
    assert len(re.findall(r'"-P",\s*"-c",\s*code', source)) == 3
    assert len(re.findall(r'"-P",\s*"-c"', source)) == len(re.findall(r'"-c"', source))


@pytest.mark.parametrize("script", [name for name, _ in _LAUNCHER_PROBES])
def test_launcher_child_env_drops_interpreter_overrides(
    script: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    for name in _INTERPRETER_VARS:
        monkeypatch.setenv(name, "/untrusted/target-repo")
    monkeypatch.setenv("OPENAI_BASE_URL", "https://metered.invalid/v1")
    monkeypatch.setenv("COPILOT_PROVIDER_REGION", "metered-region-value")
    monkeypatch.setenv("HARNESS_EVAL_KEEP", "kept")
    env = _load_launcher(script)._child_env()
    assert env["HARNESS_EVAL_KEEP"] == "kept"
    assert not set(_INTERPRETER_VARS) & set(env)
    forwarded = script == "harness-eval.py"
    # FABLE-11: only the CLI launcher forwards metered names, so that the CLI guard refuses.
    assert ("OPENAI_BASE_URL" in env) is forwarded
    assert ("COPILOT_PROVIDER_REGION" in env) is forwarded
    notice = capsys.readouterr().err
    assert ("COPILOT_PROVIDER_REGION, OPENAI_BASE_URL" in notice) is forwarded
    assert "metered.invalid" not in notice
    assert "metered-region-value" not in notice


def test_launcher_metered_env_refusal_matches_the_console_script(tmp_path: Path) -> None:
    """FABLE-11: the launcher must not hide a metered variable from the billing guard."""
    protocol = {
        "campaign_id": "external",
        "seed": 7,
        "budget": {"max_wall_seconds": 60},
        "tasks": [{"task_id": "task", "prompt": "evaluate"}],
        "arms": [{"arm_id": "arm", "harness": "codex", "auth": {"auth_mode": "subscription"}}],
    }
    _ = (tmp_path / "protocol.json").write_text(json.dumps(protocol), encoding="utf-8")
    args = ["freeze", "--repo-root", str(tmp_path)]
    metered = {"OPENAI_BASE_URL": "https://metered.invalid/v1"}
    console = subprocess.run(
        [sys.executable, "-P", "-c", "from artagon_eval_core.cli.app import main; main()", *args],
        cwd=tmp_path,
        env={**_inherited_env(), **metered},
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )
    launcher = _launch("harness-eval.py", args, tmp_path, **metered)
    assert (launcher.returncode, console.returncode) == (4, 4), launcher.stderr
    for result in (launcher, console):
        assert json.loads(result.stdout)["reason_code"] == "subscription_forbids_metered_env"
        assert "metered.invalid" not in result.stdout + result.stderr
    assert "OPENAI_BASE_URL" in launcher.stderr
    clean = _launch("harness-eval.py", args, tmp_path)
    assert clean.returncode == 0, clean.stderr


def _load_script_path(path: Path, mod_name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(mod_name, path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize("isolated", [False, True])
@pytest.mark.parametrize("pythonpath", [None, ".", ""])
def test_package_agent_gen_launcher_isolates_shadow_and_metered_env(
    tmp_path: Path, isolated: bool, pythonpath: str | None
) -> None:
    """Package launcher isolates cwd/PYTHONPATH shadows and scrubs metered billing env vars."""
    for shadow in ("structlog.py", "typer.py", "artagon_agent_gen.py"):
        _ = (tmp_path / shadow).write_text(_SHADOW_MODULE, encoding="utf-8")
    env = {
        **_inherited_env(),
        "OPENAI_API_KEY": "sk-metered-should-not-leak",
        "COPILOT_PROVIDER_API_KEY": "gh-metered-should-not-leak",
    }
    if pythonpath is not None:
        env["PYTHONPATH"] = pythonpath
    argv = [
        sys.executable,
        *(["-I"] if isolated else []),
        str(_PKG_AGENT_GEN_LAUNCHER),
        "--version",
    ]
    result = subprocess.run(
        argv, cwd=tmp_path, env=env, capture_output=True, text=True, check=False, timeout=120
    )
    assert result.returncode == 0, result.stderr
    assert "agent-gen 2.2.0" in result.stdout
    assert "shadow-module-executed" not in result.stderr


def test_agent_gen_launchers_python39_reexec_and_exit2_diagnostics(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Both agent-gen launchers parse as Python 3.9, scrub metered env, and fail closed with exit 2."""
    pkg_source = _PKG_AGENT_GEN_LAUNCHER.read_text(encoding="utf-8")
    _ = ast.parse(
        pkg_source,
        filename="packages/artagon-agent-gen/scripts/agent-gen.py",
        feature_version=(3, 9),
    )
    assert len(re.findall(r'"-I",\s*"-P",\s*"-c"', pkg_source)) >= 4

    for name, path in (
        ("root_agent_gen", _ROOT / "scripts" / "agent-gen.py"),
        ("pkg_agent_gen", _PKG_AGENT_GEN_LAUNCHER),
    ):
        mod = _load_script_path(path, name)
        monkeypatch.setenv("OPENAI_BASE_URL", "https://metered.invalid/v1")
        monkeypatch.setenv("PYTHONPATH", "/untrusted/cwd")
        monkeypatch.setenv("UV_ENV_FILE", "/untrusted/env")
        env = mod._child_env()
        assert "OPENAI_BASE_URL" not in env
        assert "PYTHONPATH" not in env
        assert "UV_ENV_FILE" not in env

        # Simulate Python 3.9 with no .venv / uv available -> structured exit 2 diagnostic.
        monkeypatch.setattr(mod.sys, "version_info", (3, 9, 18, "final", 0))
        monkeypatch.setattr(mod.shutil, "which", lambda _cmd: None)
        empty_root = tmp_path / f"{name}_empty"
        empty_root.mkdir(exist_ok=True)
        assert mod._command(empty_root, "pass", ["--version"], env) == []
        monkeypatch.setattr(mod, "_command", lambda _r, _c, _a, _e: [])

        rc_text = mod.main(["--version"])
        assert rc_text == 2
        err_text = capsys.readouterr().err
        assert "unsupported_python_version" in err_text

        rc_json = mod.main(["--version", "--format", "json"])
        assert rc_json == 2
        doc = json.loads(capsys.readouterr().out)
        assert doc["ok"] is False
        assert doc["exit_code"] == 2
        assert doc["reason_code"] == "unsupported_python_version"

        # QA-15 / D2-12: Old-version .venv/bin/python is rejected using the scrubbed child env (incl. spaces in path).
        import shlex

        spaced_dir = tmp_path / f"{name} with spaces"
        old_root = spaced_dir / "old_venv"
        old_py = old_root / ".venv" / "bin" / "python"
        old_py.parent.mkdir(parents=True, exist_ok=True)
        old_probe_env_log = spaced_dir / "probe env.txt"
        old_py.write_text(
            "#!/bin/sh\n"
            f'printf "%s|%s\\n" "${{OPENAI_BASE_URL:-UNSET}}" "${{UV_ENV_FILE:-UNSET}}" > {shlex.quote(str(old_probe_env_log))}\n'
            "exit 1\n",
            encoding="utf-8",
        )
        old_py.chmod(0o755)
        old_mod = _load_script_path(path, f"{name}_old")
        monkeypatch.setattr(old_mod.sys, "version_info", (3, 9, 18, "final", 0))
        monkeypatch.setattr(old_mod.shutil, "which", lambda _cmd: None)
        assert old_mod._command(old_root, "print(1)", ["--version"], env) == []
        assert old_probe_env_log.read_text(encoding="utf-8").strip() == "UNSET|UNSET"

        # With uv + uv.lock present, rejecting old .venv falls back cleanly to isolated uv run.
        (old_root / "uv.lock").write_text("version = 1\n", encoding="utf-8")
        monkeypatch.setattr(
            old_mod.shutil, "which", lambda cmd: "/usr/bin/uv" if cmd == "uv" else None
        )
        uv_cmd = old_mod._command(old_root, "print(1)", ["--version"], env)
        assert uv_cmd[:5] == ["/usr/bin/uv", "--project", str(old_root), "run", "--frozen"]
        assert "--no-dev" in uv_cmd

        # Simulate Python 3.9 with an available 3.12+ .venv -> re-exec selects venv with -I -P.
        fake_root = tmp_path / f"{name}_venv"
        fake_venv_py = fake_root / ".venv" / "bin" / "python"
        fake_venv_py.parent.mkdir(parents=True, exist_ok=True)
        fake_venv_py.symlink_to(sys.executable)
        reloaded = _load_script_path(path, f"{name}_reexec")
        monkeypatch.setattr(reloaded.sys, "version_info", (3, 9, 18, "final", 0))
        cmd = reloaded._command(fake_root, "print(1)", ["--version"], env)
        assert cmd[:5] == [str(fake_venv_py), "-I", "-P", "-c", "print(1)"]


def test_source_has_no_hardcoded_external_checkout_paths() -> None:
    root = Path(__file__).resolve().parents[2]
    forbidden = ("Projects/Artagon/" + "artagon-scripts", "../" + "artagon-scripts/")
    test_paths = (
        p
        for p in root.glob("packages/*/tests/**/*.py")
        if "fixtures" not in p.relative_to(root).parts
    )
    paths = (*root.glob("packages/*/src/**/*.py"), *root.glob("scripts/**/*.py"), *test_paths)
    for path in paths:
        content = path.read_text(encoding="utf-8")
        assert not any(pattern in content for pattern in forbidden), path.relative_to(root)
