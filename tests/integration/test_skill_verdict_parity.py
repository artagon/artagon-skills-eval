"""Read-only cross-package SKILL.md verdict parity between eval-skills and agent-gen."""

from __future__ import annotations

from pathlib import Path

import pytest
from expression import Error, Ok

from artagon_agent_gen.domain.skills.diagnostics import SkillComplianceProfile
from artagon_agent_gen.shell.skills.validator import validate_skill_dir
from artagon_eval_skills.spec_adapter import load_and_validate_spec_tier0

_REPO_ROOT = Path(__file__).resolve().parents[2]


def _write_skill(root: Path, dir_name: str, content: str | None) -> Path:
    skill_dir = root / dir_name
    skill_dir.mkdir(parents=True, exist_ok=True)
    if content is not None:
        _ = (skill_dir / "SKILL.md").write_text(content, encoding="utf-8")
    return skill_dir


def test_exported_repository_skills_pass_both_validators() -> None:
    skills_root = _REPO_ROOT / "skills"
    skill_dirs = sorted(p.parent for p in skills_root.glob("*/SKILL.md"))
    assert len(skill_dirs) >= 3
    for skill_dir in skill_dirs:
        eval_verdict = load_and_validate_spec_tier0(skill_dir)
        assert isinstance(eval_verdict, Ok), (
            f"eval-skills rejected {skill_dir.name}: {eval_verdict}"
        )
        ag_report = validate_skill_dir(skill_dir, profile=SkillComplianceProfile.PORTABLE)
        assert ag_report.ok, f"agent-gen rejected {skill_dir.name}: {ag_report.diagnostics}"


def test_valid_portable_skill_passes_both_validators(tmp_path: Path) -> None:
    skill_dir = _write_skill(
        tmp_path,
        "parity-demo",
        "---\n"
        "name: parity-demo\n"
        "description: Use when testing read-only cross-package skill validation parity.\n"
        "license: MIT\n"
        "---\n\n"
        "# Parity Demo\n\n"
        "Follow clear deterministic verification steps.\n",
    )
    eval_verdict = load_and_validate_spec_tier0(skill_dir)
    ag_report = validate_skill_dir(skill_dir, profile=SkillComplianceProfile.PORTABLE)
    assert isinstance(eval_verdict, Ok), eval_verdict
    assert ag_report.ok, ag_report.diagnostics


@pytest.mark.parametrize(
    ("case_id", "dir_name", "content"),
    [
        ("missing_skill_md", "missing-md", None),
        ("no_frontmatter", "no-fm", "# Heading Only\n\nBody text.\n"),
        (
            "missing_description",
            "no-desc",
            "---\nname: no-desc\n---\n\nBody text.\n",
        ),
        (
            "name_dir_mismatch",
            "dir-alpha",
            "---\nname: dir-beta\ndescription: Use when testing mismatch.\n---\n\nBody.\n",
        ),
        (
            "invalid_uppercase_name",
            "BadName",
            "---\nname: BadName\ndescription: Use when testing invalid case.\n---\n\nBody.\n",
        ),
        (
            "xml_in_description",
            "xml-desc",
            "---\nname: xml-desc\ndescription: Use <script>bad</script> tag.\n---\n\nBody.\n",
        ),
    ],
)
def test_invalid_skills_fail_closed_in_both_validators(
    tmp_path: Path, case_id: str, dir_name: str, content: str | None
) -> None:
    skill_dir = _write_skill(tmp_path / case_id, dir_name, content)
    eval_verdict = load_and_validate_spec_tier0(skill_dir)
    ag_report = validate_skill_dir(skill_dir, profile=SkillComplianceProfile.PORTABLE)
    assert isinstance(eval_verdict, Error), f"{case_id}: eval-skills unexpectedly accepted"
    assert not ag_report.ok, f"{case_id}: agent-gen unexpectedly accepted"
