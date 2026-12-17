"""AST bootstrap/mint ownership boundary tests and lazy CLI cold-start isolation tests."""

from __future__ import annotations

import ast
import json
import os
import subprocess
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import ClassVar, Final

import pytest
from typer.testing import CliRunner

from artagon_agent_gen.cli.app import (
    LazySubcommandSpec,
    LazyTyperGroup,
    app,
    make_hardened_typer,
    v2_main,
)
from artagon_agent_gen.domain.errors import ExitCode

PACKAGE_ROOT: Final[Path] = Path(__file__).resolve().parents[1]
SRC_PACKAGE_DIR: Final[Path] = PACKAGE_ROOT / "src" / "artagon_agent_gen"
V2_SUBPACKAGES: Final[tuple[str, ...]] = ("shims", "domain", "ports", "shell", "cli")

FORBIDDEN_MINT_SYMBOLS: Final[frozenset[str]] = frozenset(
    {
        "_mint_unseal_capability",
        "_UNSEAL_CAPABILITY_GUARD",
        "_mint_secret_unseal_key",
        "_SEAL_GUARD",
    }
)
HEAVY_MODULES: Final[tuple[str, ...]] = (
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


def _iter_v2_module_pairs(
    src_pkg_dir: Path = SRC_PACKAGE_DIR,
) -> tuple[tuple[str, Path], ...]:
    collected: list[tuple[str, Path]] = []
    for py_path in sorted(src_pkg_dir.rglob("*.py")):
        rel = py_path.relative_to(src_pkg_dir).with_suffix("")
        parts = rel.parts[:-1] if rel.name == "__init__" else rel.parts
        module_name = "artagon_agent_gen" if not parts else "artagon_agent_gen." + ".".join(parts)
        collected.append((module_name, py_path))
    return tuple(collected)


def _is_shell_target(target: str) -> bool:
    return target == "artagon_agent_gen.shell" or target.startswith("artagon_agent_gen.shell.")


def _audit_import_from(
    module_name: str,
    node: ast.ImportFrom,
    *,
    is_bootstrap: bool,
    is_pure_layer: bool,
) -> list[str]:
    violations: list[str] = []
    target = node.module or ""
    imported_names = {alias.name for alias in node.names}
    if not is_bootstrap and (imported_names & FORBIDDEN_MINT_SYMBOLS):
        violations.append(
            f"{module_name}:{node.lineno}: forbidden direct import of bootstrap mint symbol"
        )
    if not is_bootstrap and "*" in imported_names and target.endswith("shell.bootstrap"):
        violations.append(
            f"{module_name}:{node.lineno}: wildcard import from shell.bootstrap is forbidden"
        )
    if is_pure_layer and _is_shell_target(target):
        violations.append(
            f"{module_name}:{node.lineno}: forbidden import from shell in pure layer ({target})"
        )
    return violations


def audit_bootstrap_boundaries_for_source(module_name: str, source_text: str) -> list[str]:
    """Audit one module's AST for forbidden unseal-mint and bootstrap ownership crossings."""
    tree = ast.parse(source_text, filename=module_name)
    violations: list[str] = []
    is_bootstrap = module_name == "artagon_agent_gen.shell.bootstrap"
    is_pure_layer = module_name.startswith(
        (
            "artagon_agent_gen.domain",
            "artagon_agent_gen.shims",
            "artagon_agent_gen.ports",
        )
    )
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            violations.extend(
                _audit_import_from(
                    module_name,
                    node,
                    is_bootstrap=is_bootstrap,
                    is_pure_layer=is_pure_layer,
                )
            )
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if is_pure_layer and _is_shell_target(alias.name):
                    violations.append(
                        f"{module_name}:{node.lineno}: forbidden import of {alias.name} in pure layer"
                    )
        elif (
            isinstance(node, ast.Attribute)
            and not is_bootstrap
            and node.attr in FORBIDDEN_MINT_SYMBOLS
        ):
            violations.append(
                f"{module_name}:{node.lineno}: forbidden attribute access to {node.attr}"
            )
    return violations


def audit_workspace_bootstrap_boundaries(
    src_pkg_dir: Path = SRC_PACKAGE_DIR,
) -> list[str]:
    """Audit all v2 FCIS subpackage modules for bootstrap and unseal-mint ownership."""
    violations: list[str] = []
    for module_name, py_path in _iter_v2_module_pairs(src_pkg_dir):
        text = py_path.read_text(encoding="utf-8")
        violations.extend(audit_bootstrap_boundaries_for_source(module_name, text))
    return violations


def test_real_v2_workspace_passes_bootstrap_ownership_boundaries() -> None:
    assert audit_workspace_bootstrap_boundaries() == []


@pytest.mark.parametrize(
    ("module_name", "snippet", "expected_violation"),
    [
        pytest.param(
            "artagon_agent_gen.shell.config.executor",
            "from artagon_agent_gen.shell.bootstrap import _mint_unseal_capability\n",
            "forbidden direct import of bootstrap mint symbol",
            id="illegal-shell-config-direct-mint",
        ),
        pytest.param(
            "artagon_agent_gen.shell.config.executor",
            "from artagon_agent_gen.shell import bootstrap\ncap = bootstrap._mint_unseal_capability()\n",
            "forbidden attribute access to _mint_unseal_capability",
            id="illegal-shell-config-attr-mint",
        ),
        pytest.param(
            "artagon_agent_gen.domain.security.secrets",
            "from artagon_agent_gen.shell.bootstrap import build_app_context\n",
            "forbidden import from shell in pure layer",
            id="illegal-domain-imports-bootstrap",
        ),
        pytest.param(
            "artagon_agent_gen.domain.security.secrets",
            "from artagon_agent_gen.shell.bootstrap import _UNSEAL_CAPABILITY_GUARD\n",
            "forbidden direct import of bootstrap mint symbol",
            id="illegal-domain-imports-mint-guard",
        ),
        pytest.param(
            "artagon_agent_gen.ports.filesystem",
            "import artagon_agent_gen.shell.bootstrap\n",
            "forbidden import of artagon_agent_gen.shell.bootstrap in pure layer",
            id="illegal-ports-imports-bootstrap",
        ),
    ],
)
def test_bootstrap_boundary_auditor_catches_illegal_imports(
    module_name: str,
    snippet: str,
    expected_violation: str,
) -> None:
    violations = audit_bootstrap_boundaries_for_source(module_name, snippet)
    assert any(expected_violation in msg for msg in violations), violations


@pytest.mark.parametrize(
    ("module_name", "snippet"),
    [
        pytest.param(
            "artagon_agent_gen.cli.commands.mcp",
            "from artagon_agent_gen.shell.bootstrap import AppContext, build_app_context, open_confined_root\n",
            id="legal-cli-imports-bootstrap-api",
        ),
        pytest.param(
            "artagon_agent_gen.shell.bootstrap",
            "cap = _mint_unseal_capability()\n",
            id="legal-bootstrap-owns-mint",
        ),
    ],
)
def test_bootstrap_boundary_auditor_allows_legal_composition(
    module_name: str,
    snippet: str,
) -> None:
    assert audit_bootstrap_boundaries_for_source(module_name, snippet) == []


def _run_clean_subprocess_probe(code: str) -> dict[str, object]:
    proc = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        check=True,
    )
    return dict(json.loads(proc.stdout))


@pytest.mark.parametrize(
    ("probe_name", "code"),
    [
        pytest.param(
            "import_cli_app",
            (
                "import json, sys, artagon_agent_gen, artagon_agent_gen.cli.app; "
                f"heavy = {HEAVY_MODULES!r}; "
                "loaded = sorted(m for m in heavy if m in sys.modules or any(k.startswith(m + '.') for k in sys.modules)); "
                "print(json.dumps({'rc': 0, 'loaded': loaded}))"
            ),
            id="clean-import-cli-app",
        ),
        pytest.param(
            "cli_help",
            "\n".join(
                [
                    "import contextlib, io, json, sys, artagon_agent_gen.cli.app as a",
                    "buf = io.StringIO()",
                    "with contextlib.redirect_stdout(buf):",
                    "    rc = a.v2_main(['--help'])",
                    f"heavy = {HEAVY_MODULES!r}",
                    "loaded = sorted(m for m in heavy if m in sys.modules or any(k.startswith(m + '.') for k in sys.modules))",
                    "out = buf.getvalue()",
                    "verbs = ('compile','check','validate','inspect','targets','schema','mcp','skills','hooks','plugins','lint')",
                    "missing = [v for v in verbs if v not in out]",
                    "print(json.dumps({'rc': rc, 'loaded': loaded, 'has_usage': 'Usage:' in out, 'missing_verbs': missing}))",
                ]
            ),
            id="clean-cli-help",
        ),
        pytest.param(
            "cli_version",
            "\n".join(
                [
                    "import contextlib, io, json, sys, artagon_agent_gen.cli.app as a",
                    "buf = io.StringIO()",
                    "with contextlib.redirect_stdout(buf):",
                    "    rc = a.v2_main(['--version'])",
                    f"heavy = {HEAVY_MODULES!r}",
                    "loaded = sorted(m for m in heavy if m in sys.modules or any(k.startswith(m + '.') for k in sys.modules))",
                    "print(json.dumps({'rc': rc, 'loaded': loaded, 'out': buf.getvalue().strip()}))",
                ]
            ),
            id="clean-cli-version",
        ),
    ],
)
def test_clean_subprocess_cli_app_loads_zero_heavy_modules(
    probe_name: str,
    code: str,
) -> None:
    payload = _run_clean_subprocess_probe(code)
    assert payload["rc"] == 0, f"{probe_name}: unexpected exit code {payload}"
    assert payload["loaded"] == [], f"{probe_name}: leaked heavy modules {payload['loaded']}"
    if probe_name == "cli_help":
        assert payload["has_usage"] is True
        assert payload["missing_verbs"] == []
    if probe_name == "cli_version":
        assert payload["out"] == "agent-gen 2.1.0"


def test_lazy_typer_group_format_commands_skips_importing_subcommands(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Create a real dynamic module that writes a marker file ONLY when imported
    marker_file = tmp_path / "imported.marker"
    mod_file = tmp_path / "dummy_lazy_cmd.py"
    mod_file.write_text(
        "from pathlib import Path\n"
        "import typer\n"
        f"Path({str(marker_file)!r}).write_text('imported', encoding='utf-8')\n"
        "sub = typer.Typer(pretty_exceptions_enable=False, pretty_exceptions_show_locals=False, rich_markup_mode=None, add_completion=False)\n"
        "@sub.callback()\n"
        "def _sub_cb() -> None:\n"
        "    return None\n"
        "@sub.command('ping')\n"
        "def ping() -> None:\n"
        "    typer.echo('pong')\n",
        encoding="utf-8",
    )
    monkeypatch.syspath_prepend(str(tmp_path))

    class _TestLazyGroup(LazyTyperGroup):
        lazy_subcommands: ClassVar[Mapping[str, LazySubcommandSpec]] = {
            "poison": LazySubcommandSpec(
                import_path="nonexistent_poison_module_xyz:app",
                help_text="Must never be imported during --help.",
            ),
            "demo": LazySubcommandSpec(
                import_path="dummy_lazy_cmd:sub",
                help_text="Lazy demo command group.",
            ),
        }

    lazy_app = make_hardened_typer(name="test-cli", help_text="Test lazy CLI.", cls=_TestLazyGroup)

    @lazy_app.callback()
    def _cb() -> None:
        return None

    runner = CliRunner()
    help_res = runner.invoke(lazy_app, ["--help"])
    assert help_res.exit_code == 0
    assert "poison" in help_res.stdout
    assert "Must never be imported during --help." in help_res.stdout
    assert "demo" in help_res.stdout
    assert "Lazy demo command group." in help_res.stdout
    assert not marker_file.exists(), "Lazy subcommand module was imported during --help!"

    # Dispatching "demo ping" imports ONLY dummy_lazy_cmd on demand
    run_res = runner.invoke(lazy_app, ["demo", "ping"])
    assert run_res.exit_code == 0
    assert "pong" in run_res.stdout
    assert marker_file.exists()


def test_hardened_typer_suppresses_local_variable_tracebacks_and_returns_exit_70(
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert app.pretty_exceptions_enable is False
    assert app.pretty_exceptions_show_locals is False
    assert app.rich_markup_mode is None
    assert app._add_completion is False
    assert app.info.no_args_is_help is True

    canary = "CANARY_SECRET_LOCAL_9F3A7B"
    crash_app = make_hardened_typer(name="crash-cli", help_text="Crash test.")

    @crash_app.command("boom")
    def _boom() -> None:
        local_secret = canary
        raise RuntimeError(f"boom without echoing ({len(local_secret)})")

    # Invoke via v2_main with patched root app to verify exit 70 and zero canary leak
    def _fake_app(
        *,
        args: Sequence[str],
        prog_name: str,
        standalone_mode: bool,
    ) -> None:
        _ = (args, prog_name, standalone_mode)
        _boom()

    monkeypatch.setattr("artagon_agent_gen.cli.app.app", _fake_app)
    rc = v2_main(["boom"])
    captured = capsys.readouterr()
    assert rc == int(ExitCode.INTERNAL_ERROR)
    assert rc != int(ExitCode.DRIFT)
    assert canary not in captured.out
    assert canary not in captured.err
    assert "exit 70" in captured.err


def test_dynamic_negative_controls_pure_layers_have_zero_network_or_sibling_imports() -> None:
    """A15: Dynamic subprocess negative controls for pure-layer network and sibling isolation."""
    probe = "\n".join(
        [
            "import json, sys",
            "import artagon_agent_gen.shims",
            "import artagon_agent_gen.domain.errors",
            "import artagon_agent_gen.domain.harnesses",
            "import artagon_agent_gen.ports.filesystem",
            "forbidden = ('urllib.request', 'http.client', 'httpx', 'artagon_eval_core', 'artagon_eval_skills')",
            "loaded = sorted(m for m in forbidden if m in sys.modules or any(k.startswith(m + '.') for k in sys.modules))",
            "print(json.dumps({'loaded': loaded}))",
        ]
    )
    payload = _run_clean_subprocess_probe(probe)
    assert payload["loaded"] == [], f"Pure layers imported forbidden modules: {payload['loaded']}"


def test_clicolor_force_does_not_load_rich_on_cli_help() -> None:
    """A15: CLICOLOR_FORCE=1 must not defeat cold-start Rich deferral."""
    env = dict(os.environ)
    env["CLICOLOR_FORCE"] = "1"
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    code = "\n".join(
        [
            "import contextlib, io, json, sys, artagon_agent_gen.cli.app as a",
            "buf = io.StringIO()",
            "with contextlib.redirect_stdout(buf):",
            "    rc = a.v2_main(['--help'])",
            f"heavy = {HEAVY_MODULES!r}",
            "loaded = sorted(m for m in heavy if m in sys.modules or any(k.startswith(m + '.') for k in sys.modules))",
            "print(json.dumps({'rc': rc, 'loaded': loaded}))",
        ]
    )
    proc = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    payload = json.loads(proc.stdout)
    assert payload["rc"] == 0
    assert payload["loaded"] == []
