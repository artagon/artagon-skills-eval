"""Comprehensive v2 CLI tests: lazy startup, pipe/color hygiene, exit codes, and secret-local canaries."""

from __future__ import annotations

import json
import os
import re
import statistics
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, cast

import pytest
from typer.testing import CliRunner

import artagon_agent_gen
from artagon_agent_gen.cli import main as cli_main
from artagon_agent_gen.cli.app import CLI_VERSION, app, make_hardened_typer
from artagon_agent_gen.cli.output import get_stderr_logger
from artagon_agent_gen.domain.errors import DomainError, ExitCode, ReasonCode

PACKAGE_ROOT = Path(__file__).resolve().parents[1]
WRAPPER_SCRIPT = PACKAGE_ROOT / "scripts" / "agent-gen.py"
ANSI_ESCAPE_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
FORBIDDEN_LAZY_MODULES = (
    "pydantic",
    "rpds",
    "jinja2",
    "yaml",
    "tomlkit",
    "structlog",
    "rich",
    "expression",
    "jsonschema",
    "referencing",
    "markdown_it",
)

_MINIMAL_V2_YAML = """schema_version: agent-gen/v2
name: cli-v2-demo
agents:
  - slug: scout
    description: Read-only CLI test scout.
    policy:
      kind: read_only
    capabilities:
      - kind: file_read
    targets: [claude, antigravity]
    body:
      kind: markdown
      markdown: |
        # scout

        Inspect files read-only.
"""


def _write_minimal_bundle(tmp_path: Path) -> Path:
    spec = tmp_path / "agents.yaml"
    spec.write_text(_MINIMAL_V2_YAML, encoding="utf-8")
    return spec


def _clean_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    env = dict(os.environ)
    env.pop("FORCE_COLOR", None)
    env.pop("CLICOLOR_FORCE", None)
    env.pop("NO_COLOR", None)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    if extra:
        env.update(extra)
    return env


# ---------------------------------------------------------------------------
# 1. Lazy PEP 562 Facade & Subprocess Zero-Heavy-Import Checks ([ASTRA-11])
# ---------------------------------------------------------------------------


def test_top_level_facade_pep562_exports_and_unknown_attr() -> None:
    assert artagon_agent_gen.__version__ == CLI_VERSION
    assert artagon_agent_gen.__version__ == "2.1.0"
    exported = set(dir(artagon_agent_gen))
    for symbol in (
        "AgentBundle",
        "SkillBundle",
        "SkillTemplate",
        "SkillFrontmatterSpec",
        "ApmManifest",
        "PluginBundle",
        "PluginManifestSpec",
        "CommandTemplate",
        "RuleTemplate",
        "MarketplaceSpec",
        "evaluate_skill_compliance",
    ):
        assert symbol in exported
        assert getattr(artagon_agent_gen, symbol) is not None
    assert artagon_agent_gen.ExitCode is ExitCode
    assert artagon_agent_gen.HarnessId.CLAUDE.value == "claude"
    missing_attr = "nonexistent_symbol_xyz"
    with pytest.raises(AttributeError, match="no attribute"):
        _ = getattr(artagon_agent_gen, missing_attr)


@pytest.mark.parametrize(
    "probe_code",
    [
        "import artagon_agent_gen, artagon_agent_gen.cli, artagon_agent_gen.cli.app",
        "from artagon_agent_gen.cli import main; main(['--version'])",
        "from artagon_agent_gen.cli import main; main(['--help'])",
    ],
    ids=["import-root-and-cli", "cli-version", "cli-help"],
)
def test_subprocess_lazy_cli_loads_zero_heavy_dependencies(probe_code: str) -> None:
    script = (
        "import json, sys\n"
        f"{probe_code}\n"
        f"forbidden = {FORBIDDEN_LAZY_MODULES!r}\n"
        "loaded = sorted(m for m in forbidden if m in sys.modules or any(k.startswith(m + '.') for k in sys.modules))\n"
        "print('__LAZY_CHECK__=' + json.dumps(loaded))\n"
    )
    proc = subprocess.run(
        [sys.executable, "-c", script],
        capture_output=True,
        text=True,
        env=_clean_env(),
        check=False,
    )
    assert proc.returncode == 0, f"stderr={proc.stderr}"
    marker_lines = [line for line in proc.stdout.splitlines() if line.startswith("__LAZY_CHECK__=")]
    assert marker_lines, f"Missing marker in stdout={proc.stdout!r}"
    loaded = json.loads(marker_lines[-1].split("=", 1)[1])
    assert loaded == [], f"Heavy dependencies loaded eagerly: {loaded}"


def test_subprocess_startup_timing_median_of_five() -> None:
    samples_ms: list[float] = []
    for _ in range(5):
        t0 = time.perf_counter()
        proc = subprocess.run(
            [sys.executable, "-m", "artagon_agent_gen.cli", "--version"],
            capture_output=True,
            text=True,
            env=_clean_env(),
            check=False,
        )
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        assert proc.returncode == 0
        assert CLI_VERSION in proc.stdout
        samples_ms.append(elapsed_ms)
    median_ms = statistics.median(samples_ms)
    assert median_ms > 0.0
    # Generous CI-safe ceiling; advisory target is <= 250 ms locally
    assert median_ms < 5000.0


# ---------------------------------------------------------------------------
# 2. CliRunner (No mix_stderr) Across All Top-Level Verbs & Trust Flags
# ---------------------------------------------------------------------------


def test_clirunner_all_top_level_verbs_text_and_json(tmp_path: Path) -> None:
    runner = CliRunner()
    spec = _write_minimal_bundle(tmp_path)
    out_dir = tmp_path / "out"

    # --version / -V / --help
    for flag in ("--version", "-V"):
        ver = runner.invoke(app, [flag])
        assert ver.exit_code == 0
        assert ver.stdout.strip() == "agent-gen 2.1.0"
    hlp = runner.invoke(app, ["--help"])
    assert hlp.exit_code == 0
    for verb in (
        "compile",
        "check",
        "validate",
        "inspect",
        "targets",
        "schema",
        "mcp",
        "skills",
        "hooks",
        "plugins",
        "lint",
    ):
        assert verb in hlp.stdout

    # v2.1 lazy group --help
    for group_name, subverbs in (
        ("skills", ("validate", "compile", "check", "inspect", "pack", "schema")),
        ("hooks", ("compile", "check", "validate", "schema")),
        ("plugins", ("compile", "check", "validate", "schema")),
    ):
        sub_hlp = runner.invoke(app, [group_name, "--help"])
        assert sub_hlp.exit_code == 0
        for subverb in subverbs:
            assert subverb in sub_hlp.stdout

    # targets (text, json, --all-harnesses)
    r_targets_text = runner.invoke(app, ["targets"])
    assert r_targets_text.exit_code == 0
    assert "claude" in r_targets_text.stdout
    assert "cursor" in r_targets_text.stdout
    assert "antigravity_ide" in r_targets_text.stdout

    r_targets_json = runner.invoke(app, ["targets", "--format", "json"])
    assert r_targets_json.exit_code == 0
    default_targets_payload = cast("dict[str, Any]", json.loads(r_targets_json.stdout))
    assert len(default_targets_payload["targets"]) == 11
    assert default_targets_payload["targets"]["claude"]["agent_emitter"] == "default"
    assert default_targets_payload["extended_agent_targets"] == ["cursor", "antigravity_ide"]
    assert set(default_targets_payload["extended_mcp_providers"]) == {
        "gemini",
        "antigravity_ide",
        "cursor",
        "windsurf",
        "qwen",
        "opencode",
    }

    r_targets_all = runner.invoke(app, ["targets", "--all-harnesses", "--format", "json"])
    assert r_targets_all.exit_code == 0
    all_payload = cast("dict[str, Any]", json.loads(r_targets_all.stdout))
    assert all_payload["ok"] is True
    assert len(all_payload["targets"]) == 15
    assert all_payload["targets"]["cursor"]["agent_emitter"] == "default"
    assert all_payload["targets"]["cursor"]["mcp_emitter"] == "extended"
    assert all_payload["targets"]["antigravity_ide"]["agent_emitter"] == "default"
    assert all_payload["targets"]["windsurf"]["mcp_emitter"] == "extended"
    assert all_payload["targets"]["windsurf"]["agent_emitter"] == "none"
    assert all_payload["targets"]["grok"]["mcp_emitter"] == "default"
    assert all_payload["targets"]["agent_skills"]["mcp_emitter"] == "none"

    # schema (all 3 scopes + -o confined file export)
    for scope in ("bundle", "agent", "harnesses"):
        r_schema = runner.invoke(app, ["schema", "--scope", scope])
        assert r_schema.exit_code == 0
        doc = cast("dict[str, Any]", json.loads(r_schema.stdout))
        assert doc["$schema"].endswith("2020-12/schema")

    schema_file = tmp_path / "nested" / "bundle.schema.json"
    r_schema_out = runner.invoke(app, ["schema", "--scope", "bundle", "-o", str(schema_file)])
    assert r_schema_out.exit_code == 0
    assert schema_file.is_file()

    # validate + inspect (text and json)
    assert runner.invoke(app, ["validate", str(spec)]).exit_code == 0
    r_inspect_text = runner.invoke(app, ["inspect", str(spec)])
    assert r_inspect_text.exit_code == 0
    assert "cli-v2-demo" in r_inspect_text.stdout

    r_inspect_json = runner.invoke(app, ["inspect", str(spec), "--format", "json"])
    assert r_inspect_json.exit_code == 0
    insp = cast("dict[str, Any]", json.loads(r_inspect_json.stdout))
    assert insp["bundle"] == "cli-v2-demo"
    assert insp["agents"][0]["slug"] == "scout"

    # check before compile -> DRIFT (10), text & json
    r_drift_text = runner.invoke(app, ["check", str(spec), "-o", str(out_dir)])
    assert r_drift_text.exit_code == int(ExitCode.DRIFT)

    # compile (text) -> OK (0)
    r_compile = runner.invoke(app, ["compile", str(spec), "-o", str(out_dir)])
    assert r_compile.exit_code == 0
    assert (out_dir / "claude" / "agents" / "scout.md").is_file()

    # check after compile (text) -> OK (0)
    r_clean = runner.invoke(app, ["check", str(spec), "-o", str(out_dir)])
    assert r_clean.exit_code == 0


def test_root_trust_flags_python_dsl_gate(tmp_path: Path) -> None:
    runner = CliRunner()
    dsl_file = tmp_path / "dsl_spec.py"
    dsl_file.write_text(
        """from artagon_agent_gen import Capabilities, HarnessId, agent, agent_bundle

def build_bundle():
    return agent_bundle(
        "dsl-cli-kit",
        agent("dsl-scout", "DSL scout.")
        .with_capabilities(Capabilities.read_only_fs())
        .with_markdown("DSL body.")
        .with_targets(HarnessId.CLAUDE),
    )
""",
        encoding="utf-8",
    )

    # Refused without --allow-python-dsl -> ExitCode.TRUST_DENIED (6)
    denied = runner.invoke(app, ["validate", f"{dsl_file}:build_bundle", "--format", "json"])
    assert denied.exit_code == int(ExitCode.TRUST_DENIED)
    denied_doc = cast("dict[str, Any]", json.loads(denied.stdout))
    assert denied_doc["reason_code"] == ReasonCode.DSL_TRUST_REQUIRED.value

    # Allowed with root --allow-python-dsl -> ExitCode.OK (0)
    allowed = runner.invoke(
        app,
        ["--allow-python-dsl", "validate", f"{dsl_file}:build_bundle", "--format", "json"],
    )
    assert allowed.exit_code == int(ExitCode.OK)
    assert json.loads(allowed.stdout)["ok"] is True


# ---------------------------------------------------------------------------
# 3. Subprocess Pipe + Color Env Matrix & Stderr Log Canary ([ASTRA-11,16])
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "color_env",
    [
        {"FORCE_COLOR": "1"},
        {"NO_COLOR": "1"},
        {"FORCE_COLOR": "1", "NO_COLOR": "1"},
    ],
    ids=["force-color", "no-color", "both-color-flags"],
)
def test_subprocess_pipe_stdout_json_is_ansi_free_on_success_and_error(
    tmp_path: Path,
    color_env: dict[str, str],
) -> None:
    env = _clean_env(color_env)
    spec = _write_minimal_bundle(tmp_path)

    # Success JSON path
    ok_proc = subprocess.run(
        [sys.executable, "-m", "artagon_agent_gen.cli", "validate", str(spec), "--format", "json"],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert ok_proc.returncode == int(ExitCode.OK)
    assert ANSI_ESCAPE_RE.search(ok_proc.stdout) is None
    assert json.loads(ok_proc.stdout)["ok"] is True

    # Error JSON path (missing file -> ExitCode.IO_CONFIG = 5)
    missing = tmp_path / "does-not-exist.yaml"
    err_proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "artagon_agent_gen.cli",
            "validate",
            str(missing),
            "--format",
            "json",
        ],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert err_proc.returncode == int(ExitCode.IO_CONFIG)
    assert ANSI_ESCAPE_RE.search(err_proc.stdout) is None
    err_doc = cast("dict[str, Any]", json.loads(err_proc.stdout))
    assert err_doc["ok"] is False
    assert err_doc["exit_code"] == int(ExitCode.IO_CONFIG)


def test_structlog_canary_writes_exclusively_to_stderr() -> None:
    code = (
        "from artagon_agent_gen.cli.output import get_stderr_logger\n"
        "get_stderr_logger('canary').info('stderr_canary_event', probe='clean')\n"
    )
    proc = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        env=_clean_env({"FORCE_COLOR": "1"}),
        check=False,
    )
    assert proc.returncode == 0
    assert proc.stdout == ""
    assert "stderr_canary_event" in proc.stderr


def test_get_stderr_logger_in_process(capsys: pytest.CaptureFixture[str]) -> None:
    get_stderr_logger("inproc").info("inproc_canary", status="ok")
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "inproc_canary" in captured.err


# ---------------------------------------------------------------------------
# 4. Unexpected Exception Exit 70 Secret-Local Canary & Signal Mapping ([OPUS-12,13])
# ---------------------------------------------------------------------------


def test_unexpected_exception_exits_70_without_leaking_local_secrets(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    secret_sentinel = "SECRET_LOCAL_CANARY_TOKEN_DO_NOT_LEAK_42"

    def _boom_app(*_args: object, **_kwargs: object) -> None:
        local_api_secret = secret_sentinel
        _ = local_api_secret
        raise RuntimeError("synthetic internal crash")

    monkeypatch.setattr("artagon_agent_gen.cli.app.app", _boom_app)
    rc = cli_main(["targets"])
    captured = capsys.readouterr()
    assert rc == int(ExitCode.INTERNAL_ERROR)
    assert rc == 70
    assert rc != int(ExitCode.DRIFT)
    assert secret_sentinel not in captured.out
    assert secret_sentinel not in captured.err
    assert "internal failure" in captured.err


def test_main_maps_unhandled_domain_error_and_keyboard_interrupt(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def _raise_domain(*_args: object, **_kwargs: object) -> None:
        raise DomainError(
            "unhandled domain failure",
            exit_code=ExitCode.POLICY,
            reason_code=ReasonCode.POLICY_VIOLATION,
        )

    monkeypatch.setattr("artagon_agent_gen.cli.app.app", _raise_domain)
    assert cli_main(["targets"]) == int(ExitCode.POLICY)
    err_text = capsys.readouterr().err
    assert "unhandled domain failure" in err_text
    assert "(exit 3)" in err_text

    def _raise_interrupt(*_args: object, **_kwargs: object) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr("artagon_agent_gen.cli.app.app", _raise_interrupt)
    assert cli_main(["targets"]) == int(ExitCode.INTERRUPTED)
    assert capsys.readouterr().out == ""


def test_hardened_typer_factory_disables_pretty_exceptions_and_locals() -> None:
    probe_app = make_hardened_typer(name="probe", help_text="Probe app.")
    assert probe_app.pretty_exceptions_enable is False
    assert probe_app.pretty_exceptions_show_locals is False
    assert probe_app.rich_markup_mode is None


# ---------------------------------------------------------------------------
# 5. Real Wrapper Script Smoke Tests (`scripts/agent-gen.py`)
# ---------------------------------------------------------------------------


def test_wrapper_script_smoke_version_targets_and_errors(tmp_path: Path) -> None:
    assert WRAPPER_SCRIPT.is_file()

    p_ver = subprocess.run(
        [sys.executable, str(WRAPPER_SCRIPT), "--version"],
        capture_output=True,
        text=True,
        env=_clean_env(),
        check=False,
    )
    assert p_ver.returncode == 0
    assert CLI_VERSION in p_ver.stdout

    p_targets = subprocess.run(
        [sys.executable, str(WRAPPER_SCRIPT), "targets", "--format", "json"],
        capture_output=True,
        text=True,
        env=_clean_env(),
        check=False,
    )
    assert p_targets.returncode == 0
    assert json.loads(p_targets.stdout)["ok"] is True

    # Missing file -> ExitCode.IO_CONFIG (5)
    p_missing = subprocess.run(
        [sys.executable, str(WRAPPER_SCRIPT), "validate", str(tmp_path / "missing.yaml")],
        capture_output=True,
        text=True,
        env=_clean_env(),
        check=False,
    )
    assert p_missing.returncode == int(ExitCode.IO_CONFIG)

    # Invalid schema YAML -> ExitCode.VALIDATION (2)
    bad_yaml = tmp_path / "bad.yaml"
    bad_yaml.write_text("schema_version: agent-gen/v1\nname: old\nagents: []\n", encoding="utf-8")
    p_bad = subprocess.run(
        [sys.executable, str(WRAPPER_SCRIPT), "validate", str(bad_yaml), "--format", "json"],
        capture_output=True,
        text=True,
        env=_clean_env(),
        check=False,
    )
    assert p_bad.returncode == int(ExitCode.VALIDATION)
    assert json.loads(p_bad.stdout)["ok"] is False


# ---------------------------------------------------------------------------
# 6. Wired v2.1 End-to-End Root CLI Flows (skills, hooks, plugins, extended harnesses)
# ---------------------------------------------------------------------------


def test_v21_root_cli_skills_hooks_and_plugins_end_to_end(tmp_path: Path) -> None:
    runner = CliRunner()

    # 1. `agent-gen skills validate` on a fixture skill directory
    skill_dir = tmp_path / "demo-skill"
    skill_dir.mkdir()
    (skill_dir / "SKILL.md").write_text(
        "---\n"
        "name: demo-skill\n"
        "description: Use when testing wired root CLI skill validation.\n"
        "license: MIT\n"
        "---\n\n"
        "# Demo Skill\n\n"
        "Inspect files cleanly.\n",
        encoding="utf-8",
    )
    r_skill_ok = runner.invoke(
        app, ["skills", "validate", str(skill_dir), "--profile", "portable", "--format", "json"]
    )
    assert r_skill_ok.exit_code == int(ExitCode.OK), r_skill_ok.stdout
    skill_doc = cast("dict[str, Any]", json.loads(r_skill_ok.stdout))
    assert skill_doc["ok"] is True
    assert skill_doc["error_count"] == 0

    # 2. `agent-gen hooks compile` fails closed (ExitCode.TRUST_DENIED = 6) without consent,
    #    succeeds (0) with `--allow-bundled-hooks`, and passes `hooks check` (0)
    hooks_spec = tmp_path / "hooks.yaml"
    hooks_spec.write_text(
        "name: cli-hooks\n"
        "description: Wired CLI hook bundle.\n"
        "rules:\n"
        "  - event:\n"
        "      kind: canonical\n"
        "      event: pre_tool_use\n"
        "    matcher: Bash\n"
        "    handler:\n"
        "      kind: command\n"
        "      command: scripts/guard.sh\n"
        "    timeout_sec: 10\n",
        encoding="utf-8",
    )
    hooks_out = tmp_path / "hooks-out"
    r_hook_denied = runner.invoke(
        app,
        [
            "hooks",
            "compile",
            str(hooks_spec),
            "-o",
            str(hooks_out),
            "-t",
            "claude",
            "--format",
            "json",
        ],
    )
    assert r_hook_denied.exit_code == int(ExitCode.TRUST_DENIED)
    assert json.loads(r_hook_denied.stdout)["exit_code"] == int(ExitCode.TRUST_DENIED)
    assert not (hooks_out / "claude" / "hooks.json").exists()

    r_hook_ok = runner.invoke(
        app,
        [
            "--allow-bundled-hooks",
            "hooks",
            "compile",
            str(hooks_spec),
            "-o",
            str(hooks_out),
            "-t",
            "claude,codex",
            "--format",
            "json",
        ],
    )
    assert r_hook_ok.exit_code == int(ExitCode.OK), r_hook_ok.stdout
    assert (hooks_out / "claude" / "hooks.json").is_file()
    assert (hooks_out / "codex" / "hooks.json").is_file()

    r_hook_check = runner.invoke(
        app,
        [
            "hooks",
            "check",
            str(hooks_spec),
            "-o",
            str(hooks_out),
            "-t",
            "claude,codex",
            "--allow-bundled-hooks",
            "--format",
            "json",
        ],
    )
    assert r_hook_check.exit_code == int(ExitCode.OK)

    # 3. `agent-gen plugins compile` emits manifests and passes `plugins check`
    plugin_spec = tmp_path / "plugin.yaml"
    plugin_spec.write_text(
        "schema_version: plugin-gen/v2\n"
        "manifest:\n"
        "  name: wired-plugin\n"
        "  version: 2.1.0\n"
        "  description: Wired CLI plugin bundle.\n"
        "  author:\n"
        "    name: Artagon\n"
        "  license: MIT\n"
        "  codex_interface:\n"
        "    displayName: Wired Plugin\n"
        "    shortDescription: Root CLI plugin test.\n"
        "    category: Developer Tools\n",
        encoding="utf-8",
    )
    plugin_out = tmp_path / "plugin-out"
    r_plug_ok = runner.invoke(
        app,
        ["plugins", "compile", str(plugin_spec), "-o", str(plugin_out), "--format", "json"],
    )
    assert r_plug_ok.exit_code == int(ExitCode.OK), r_plug_ok.stdout
    assert (plugin_out / ".claude-plugin" / "plugin.json").is_file()
    assert (plugin_out / ".codex-plugin" / "plugin.json").is_file()
    assert (plugin_out / ".plugin" / "plugin.json").is_file()

    r_plug_check = runner.invoke(
        app,
        ["plugins", "check", str(plugin_spec), "-o", str(plugin_out), "--format", "json"],
    )
    assert r_plug_check.exit_code == int(ExitCode.OK)


def test_v21_root_cli_extended_mcp_providers_and_agent_targets(tmp_path: Path) -> None:
    runner = CliRunner()

    # 1. Extended MCP providers: gemini sync/check, antigravity_ide print-permissions, windsurf ProjectScope exit 3
    servers_file = tmp_path / "servers.json"
    servers_file.write_text(
        json.dumps(
            {
                "servers": {
                    "context7": {
                        "transport": "http",
                        "url": "http://127.0.0.1:8090/servers/context7/mcp",
                    }
                }
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    mcp_proj = tmp_path / "mcp-proj"
    mcp_proj.mkdir()

    r_gemini_sync = runner.invoke(
        app,
        [
            "mcp",
            "sync",
            "--project",
            str(mcp_proj),
            "--servers",
            str(servers_file),
            "--provider",
            "gemini",
            "--no-permissions",
            "--format",
            "json",
        ],
    )
    assert r_gemini_sync.exit_code == int(ExitCode.OK), r_gemini_sync.stdout
    gemini_cfg = mcp_proj / ".gemini" / "settings.json"
    assert gemini_cfg.is_file()
    gemini_doc = cast("dict[str, Any]", json.loads(gemini_cfg.read_text(encoding="utf-8")))
    assert (
        gemini_doc["mcpServers"]["context7"]["httpUrl"]
        == "http://127.0.0.1:8090/servers/context7/mcp"
    )

    r_gemini_check = runner.invoke(
        app,
        [
            "mcp",
            "check",
            "--project",
            str(mcp_proj),
            "--servers",
            str(servers_file),
            "--provider",
            "gemini",
            "--format",
            "json",
        ],
    )
    assert r_gemini_check.exit_code == int(ExitCode.OK), r_gemini_check.stdout

    # Windsurf rejects ProjectScope with ExitCode.POLICY (3)
    r_windsurf_proj = runner.invoke(
        app,
        [
            "mcp",
            "sync",
            "--project",
            str(mcp_proj),
            "--servers",
            str(servers_file),
            "--provider",
            "windsurf",
            "--no-permissions",
            "--format",
            "json",
        ],
    )
    assert r_windsurf_proj.exit_code == int(ExitCode.POLICY)
    assert json.loads(r_windsurf_proj.stdout)["exit_code"] == int(ExitCode.POLICY)

    # Extended print-permissions (text + json) for antigravity_ide & invalid provider exit 2
    r_perms_json = runner.invoke(
        app,
        [
            "mcp",
            "print-permissions",
            "--provider",
            "antigravity_ide",
            "--preset",
            "developer",
            "--format",
            "json",
        ],
    )
    assert r_perms_json.exit_code == int(ExitCode.OK), r_perms_json.stdout
    perms_doc = cast("dict[str, Any]", json.loads(r_perms_json.stdout))
    assert "antigravity_ide" in perms_doc["resolved"]
    assert "antigravity_ide" in perms_doc["snippets"]

    r_perms_text = runner.invoke(
        app,
        ["mcp", "print-permissions", "--provider", "agy-ide", "--preset", "developer"],
    )
    assert r_perms_text.exit_code == int(ExitCode.OK)
    assert "Antigravity IDE" in r_perms_text.stdout

    r_bad_prov = runner.invoke(
        app,
        ["mcp", "sync", "--project", str(mcp_proj), "--provider", "ntm", "--format", "json"],
    )
    assert r_bad_prov.exit_code == int(ExitCode.VALIDATION)

    # 2. Extended agent targets: cursor & antigravity_ide on compile/check/validate/inspect
    spec = _write_minimal_bundle(tmp_path)
    ext_out = tmp_path / "ext-agents-out"

    r_ext_val = runner.invoke(
        app, ["validate", str(spec), "-t", "cursor,agy-ide", "--format", "json"]
    )
    assert r_ext_val.exit_code == int(ExitCode.OK), r_ext_val.stdout
    assert json.loads(r_ext_val.stdout)["artifact_count"] == 2

    r_ext_insp = runner.invoke(
        app, ["inspect", str(spec), "-t", "cursor,antigravity_ide", "--format", "json"]
    )
    assert r_ext_insp.exit_code == int(ExitCode.OK), r_ext_insp.stdout
    insp_doc = cast("dict[str, Any]", json.loads(r_ext_insp.stdout))
    assert insp_doc["agents"][0]["targets"] == ["cursor", "antigravity_ide"]
    assert insp_doc["agents"][0]["projected_tools"]["cursor"] == []
    assert insp_doc["agents"][0]["projected_tools"]["antigravity_ide"] == ["view_file"]

    r_ext_drift = runner.invoke(
        app, ["check", str(spec), "-o", str(ext_out), "-t", "cursor,antigravity_ide"]
    )
    assert r_ext_drift.exit_code == int(ExitCode.DRIFT)

    r_ext_comp = runner.invoke(
        app,
        [
            "compile",
            str(spec),
            "-o",
            str(ext_out),
            "-t",
            "claude,cursor,antigravity_ide",
            "--format",
            "json",
        ],
    )
    assert r_ext_comp.exit_code == int(ExitCode.OK), r_ext_comp.stdout
    assert (ext_out / "claude" / "agents" / "scout.md").is_file()
    assert (ext_out / ".cursor" / "agents" / "scout.md").is_file()
    assert (ext_out / "agents" / "scout.md").is_file()

    r_ext_clean = runner.invoke(
        app, ["check", str(spec), "-o", str(ext_out), "-t", "claude,cursor,antigravity_ide"]
    )
    assert r_ext_clean.exit_code == int(ExitCode.OK)

    # Colliding antigravity + antigravity_ide both emit agents/scout.md -> PATH_SAFETY (4)
    r_collision = runner.invoke(
        app, ["validate", str(spec), "-t", "antigravity,antigravity_ide", "--format", "json"]
    )
    assert r_collision.exit_code == int(ExitCode.PATH_SAFETY)
    assert json.loads(r_collision.stdout)["reason_code"] == ReasonCode.PATH_COLLISION.value


def test_v21_subprocess_force_color_json_hygiene_on_new_groups(tmp_path: Path) -> None:
    env = _clean_env({"FORCE_COLOR": "1"})
    skill_dir = tmp_path / "ansi-skill"
    skill_dir.mkdir()
    (skill_dir / "SKILL.md").write_text(
        "---\nname: ansi-skill\ndescription: Clean JSON under FORCE_COLOR=1.\n---\n\n# Body\n",
        encoding="utf-8",
    )
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "artagon_agent_gen.cli",
            "skills",
            "validate",
            str(skill_dir),
            "--format",
            "json",
        ],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert proc.returncode == int(ExitCode.OK)
    assert ANSI_ESCAPE_RE.search(proc.stdout) is None
    assert json.loads(proc.stdout)["ok"] is True
