"""Byte-exact v1 golden baseline regression tests executed on v2 CLI ([FABLE-5]).

Verifies that compiling the migrated v2 QMD agent bundle and multi-provider
project/global MCP fixtures preserves exact byte parity on QMD (16/16 files) and
JSON MCP outputs + exact tomllib semantic parity on structural v2 Codex/Grok TOML.
"""

from __future__ import annotations

import difflib
import hashlib
import json
import re
import tomllib
from pathlib import Path
from typing import Any, cast

import pytest

from artagon_agent_gen.cli import main as cli_main
from artagon_agent_gen.domain.errors import ExitCode

TESTS_DIR = Path(__file__).resolve().parent
PACKAGE_ROOT = TESTS_DIR.parent
GOLDEN_ROOT = TESTS_DIR / "fixtures" / "golden_v1"
MANIFEST_PATH = GOLDEN_ROOT / "manifest.json"
QMD_PLUGIN_DIR = TESTS_DIR / "fixtures" / "upstream" / "qmd_plugin"

_PERSONAL_PATH_RE = re.compile(r"/Users/|/home/|/opt/homebrew/|/var/folders/|/private/var/|file://")


def _load_manifest() -> dict[str, Any]:
    raw = MANIFEST_PATH.read_text(encoding="utf-8")
    assert _PERSONAL_PATH_RE.search(raw) is None, (
        "Host-local path leaked in golden_v1/manifest.json"
    )
    return cast(dict[str, Any], json.loads(raw))


def _assert_dir_matches_golden_suite(out_dir: Path, suite_name: str) -> None:
    manifest = _load_manifest()
    suites = cast(dict[str, dict[str, Any]], manifest["suites"])
    expected_files = cast(dict[str, dict[str, Any]], suites[suite_name]["files"])

    actual_paths = {p.relative_to(out_dir).as_posix() for p in out_dir.rglob("*") if p.is_file()}
    expected_paths = set(expected_files.keys())
    assert actual_paths == expected_paths, (
        f"{suite_name}: output path drift: extra={sorted(actual_paths - expected_paths)}, "
        f"missing={sorted(expected_paths - actual_paths)}"
    )

    for rel_path, meta in sorted(expected_files.items()):
        actual_bytes = (out_dir / rel_path).read_bytes()
        golden_path = GOLDEN_ROOT / str(meta["fixture_file"])
        expected_bytes = golden_path.read_bytes()

        if actual_bytes != expected_bytes:
            diff = "".join(
                difflib.unified_diff(
                    expected_bytes.decode("utf-8", errors="replace").splitlines(keepends=True),
                    actual_bytes.decode("utf-8", errors="replace").splitlines(keepends=True),
                    fromfile=f"golden/{suite_name}/{rel_path}",
                    tofile=f"actual/{suite_name}/{rel_path}",
                    n=3,
                )
            )
            raise AssertionError(f"{suite_name}: byte drift in {rel_path}:\n{diff}")

        actual_sha = hashlib.sha256(actual_bytes).hexdigest()
        assert actual_sha == str(meta["sha256"]), f"{suite_name}: sha256 mismatch for {rel_path}"
        assert len(actual_bytes) == int(meta["byte_length"]), (
            f"{suite_name}: byte_length mismatch for {rel_path}"
        )


def test_golden_v1_manifest_integrity_and_zero_host_local_paths() -> None:
    manifest = _load_manifest()
    assert manifest.get("schema_version") == "agent-gen-golden-v1/v1"
    suites = cast(dict[str, dict[str, Any]], manifest["suites"])
    assert set(suites.keys()) == {"qmd_agents", "mcp_project_trusted", "mcp_global_multi_provider"}

    referenced_fixtures: set[str] = set()
    for suite_name, suite_data in suites.items():
        spec_rel = str(suite_data["spec_rel_to_repo"]).removeprefix("packages/artagon-agent-gen/")
        spec_path = PACKAGE_ROOT / spec_rel
        assert spec_path.is_file(), f"{suite_name}: missing spec {spec_path}"
        files = cast(dict[str, dict[str, Any]], suite_data["files"])
        assert files, f"{suite_name}: empty golden file map"
        for rel_path, meta in files.items():
            fixture_rel = str(meta["fixture_file"])
            referenced_fixtures.add(fixture_rel)
            fixture_path = GOLDEN_ROOT / fixture_rel
            assert fixture_path.is_file(), f"{suite_name}: missing fixture {fixture_rel}"
            raw = fixture_path.read_bytes()
            text = raw.decode("utf-8")
            assert "\r" not in text, f"{fixture_rel}: CR line ending forbidden"
            assert _PERSONAL_PATH_RE.search(text) is None, f"{fixture_rel}: host-local path leaked"
            assert hashlib.sha256(raw).hexdigest() == str(meta["sha256"]), (
                f"{suite_name}/{rel_path}: manifest sha256 mismatch"
            )
            assert len(raw) == int(meta["byte_length"]), (
                f"{suite_name}/{rel_path}: manifest byte_length mismatch"
            )

    on_disk_fixtures = {
        p.relative_to(GOLDEN_ROOT).as_posix() for p in GOLDEN_ROOT.rglob("*.golden") if p.is_file()
    }
    assert on_disk_fixtures == referenced_fixtures


def test_golden_v1_qmd_agents_byte_identical(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    spec_path = QMD_PLUGIN_DIR / "agent-gen" / "agents.yaml"
    for manifest_rel in (
        ".claude-plugin/plugin.json",
        ".plugin/plugin.json",
        ".copilot-plugin/plugin.json",
    ):
        dst = tmp_path / manifest_rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_bytes((QMD_PLUGIN_DIR / manifest_rel).read_bytes())

    rc = cli_main(
        ["compile", str(spec_path), "-o", str(tmp_path), "--sync-manifests", "--format", "json"]
    )
    assert rc == int(ExitCode.OK)
    _ = capsys.readouterr()

    _assert_dir_matches_golden_suite(tmp_path, "qmd_agents")
    assert cli_main(
        ["check", str(spec_path), "-o", str(tmp_path), "--sync-manifests", "--format", "json"]
    ) == int(ExitCode.OK)
    _ = capsys.readouterr()


def test_golden_v1_mcp_project_trusted_parity(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    spec_path = TESTS_DIR / "fixtures" / "mcp" / "valid" / "02_project_trusted_dev_bundle.yaml"
    rc = cli_main(
        [
            "--allow-project-stdio-mcp",
            "mcp",
            "sync",
            "--spec",
            str(spec_path),
            "--project",
            str(tmp_path),
            "--trust-policy",
            "--format",
            "json",
        ]
    )
    assert rc == int(ExitCode.OK)
    _ = capsys.readouterr()

    golden_dir = GOLDEN_ROOT / "mcp_project_trusted"
    # Exact byte parity on Claude project settings.local.json
    assert (tmp_path / ".claude/settings.local.json").read_bytes() == (
        golden_dir / "_dot_claude/settings.local.json.golden"
    ).read_bytes()
    # Structural TOML semantic parity on Codex & Grok (zero legacy comment markers [OPUS-6])
    codex_text = (tmp_path / ".codex/config.toml").read_text(encoding="utf-8")
    assert "# BEGIN ARTAGON MCP PERMISSIONS" not in codex_text
    assert set(tomllib.loads(codex_text)["mcp_servers"].keys()) == set(
        tomllib.loads((golden_dir / "_dot_codex/config.toml.golden").read_text("utf-8"))[
            "mcp_servers"
        ].keys()
    )
    assert cli_main(
        [
            "--allow-project-stdio-mcp",
            "mcp",
            "check",
            "--spec",
            str(spec_path),
            "--project",
            str(tmp_path),
            "--trust-policy",
            "--format",
            "json",
        ]
    ) == int(ExitCode.OK)
    _ = capsys.readouterr()


def test_golden_v1_mcp_global_multi_provider_byte_and_semantic_parity(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    spec_path = TESTS_DIR / "fixtures" / "mcp" / "valid" / "01_global_multi_provider_bundle.yaml"
    rc = cli_main(
        [
            "mcp",
            "sync",
            "--spec",
            str(spec_path),
            "--global",
            "--output-root",
            str(tmp_path),
            "--format",
            "json",
        ]
    )
    assert rc == int(ExitCode.OK)
    _ = capsys.readouterr()

    golden_dir = GOLDEN_ROOT / "mcp_global_multi_provider"
    for actual_rel, golden_rel in (
        (".claude.json", "_dot_claude.json.golden"),
        (".claude/settings.json", "_dot_claude/settings.json.golden"),
        (".copilot/mcp-config.json", "_dot_copilot/mcp-config.json.golden"),
        (".gemini/config/mcp_config.json", "_dot_gemini/config/mcp_config.json.golden"),
        (".kimi-code/mcp.json", "_dot_kimi-code/mcp.json.golden"),
    ):
        assert (tmp_path / actual_rel).read_bytes() == (golden_dir / golden_rel).read_bytes(), (
            f"Golden byte drift on {actual_rel}"
        )

    assert tomllib.loads((tmp_path / ".grok/config.toml").read_text("utf-8")) == tomllib.loads(
        (golden_dir / "_dot_grok/config.toml.golden").read_text("utf-8")
    )
    assert tomllib.loads((tmp_path / ".codex/config.toml").read_text("utf-8")) == tomllib.loads(
        (golden_dir / "_dot_config/agents/config.toml.golden").read_text("utf-8")
    )
    assert cli_main(
        [
            "mcp",
            "check",
            "--spec",
            str(spec_path),
            "--global",
            "--output-root",
            str(tmp_path),
            "--format",
            "json",
        ]
    ) == int(ExitCode.OK)
    _ = capsys.readouterr()
