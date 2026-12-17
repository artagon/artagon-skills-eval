"""Wave 2A integration: cross-branch seams between WP3/4, WP5/7, and WP6/8 + Split A."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from artagon_agent_gen.cli.app import RootLazyGroup, wants_json_output
from artagon_agent_gen.domain.skills.diagnostics import SkillComplianceProfile
from artagon_agent_gen.shell.loaders.dsl_worker import WORKER_CPU_LIMIT_SEC
from artagon_agent_gen.shell.loaders.python_dsl import WORKER_WALL_TIMEOUT_SEC
from artagon_agent_gen.shell.skills.validator import validate_skill_dir


def _write_skill(skill_dir: Path, frontmatter_extra: str) -> None:
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text(
        "---\n"
        f"name: {skill_dir.name}\n"
        "description: Use when testing integration. Do not use for production.\n"
        f"{frontmatter_extra}"
        "---\n\n# Skill\n\nBody.\n",
        encoding="utf-8",
    )


def test_skill_validator_runs_yaml11_preflight_with_coordinates(tmp_path: Path) -> None:
    skill = tmp_path / "demo-skill"
    _write_skill(skill, "metadata:\n  enabled: yes\n")
    report = validate_skill_dir(skill, profile=SkillComplianceProfile.PORTABLE)
    diag = next(d for d in report.diagnostics if d.code == "frontmatter_yaml_invalid")
    assert diag.line == 5
    assert diag.column is not None
    assert "yes" not in diag.message


def test_skill_validator_keeps_security_scans_when_preflight_fails(tmp_path: Path) -> None:
    skill = tmp_path / "bidi-skill"
    _write_skill(skill, "verified: 2026-11-29\nnote: \u202ehidden\n")
    report = validate_skill_dir(skill, profile=SkillComplianceProfile.PORTABLE)
    codes = {d.code for d in report.diagnostics}
    assert "frontmatter_yaml_invalid" in codes
    assert len(codes) >= 2, codes


def test_quoted_dates_pass_preflight(tmp_path: Path) -> None:
    skill = tmp_path / "quoted-skill"
    _write_skill(skill, 'metadata:\n  verified: "2026-11-29"\n')
    report = validate_skill_dir(skill, profile=SkillComplianceProfile.PORTABLE)
    assert all(d.code != "frontmatter_yaml_invalid" for d in report.diagnostics)


def test_root_cli_registers_lint_and_hooks_with_json_prescan() -> None:
    names = set(RootLazyGroup.lazy_subcommands)
    assert {"lint", "hooks", "skills", "plugins", "validate"} <= names
    assert wants_json_output(["lint", ".", "-fjson"])
    assert not wants_json_output(["hooks", "serve", "--", "--format", "json"])


def test_dsl_worker_module_runs_without_runpy_double_import_warning() -> None:
    probe = (
        "import sys, artagon_agent_gen.shell.loaders as pkg; "
        "assert 'artagon_agent_gen.shell.loaders.dsl_worker' not in sys.modules; "
        "assert 'artagon_agent_gen.shell.loaders.agents' not in sys.modules; "
        "assert callable(pkg.load_mcp_bundle)"
    )
    imported = subprocess.run(
        [sys.executable, "-P", "-I", "-B", "-c", probe], capture_output=True, check=False
    )
    assert imported.returncode == 0, imported.stderr
    worker = subprocess.run(
        [sys.executable, "-P", "-I", "-B", "-W", "error::RuntimeWarning", "-m",
         "artagon_agent_gen.shell.loaders.dsl_worker"],
        input=b"{}", capture_output=True, check=False, timeout=60,
    )  # fmt: skip
    assert worker.returncode == 0, worker.stderr
    assert worker.stderr == b""
    assert json.loads(worker.stdout)["reason_code"] == "validation_failed"


def test_dsl_worker_wall_timeout_has_headroom_over_cpu_limit() -> None:
    assert WORKER_WALL_TIMEOUT_SEC >= WORKER_CPU_LIMIT_SEC + 4
