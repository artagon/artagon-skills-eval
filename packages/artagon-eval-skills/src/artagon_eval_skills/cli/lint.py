"""Typer CLI entrypoint for `skill-lint` (Tier-0/1/2 validation via spec_adapter + lint.runner)."""

from __future__ import annotations

from pathlib import Path
from typing import Literal

from expression import Error, Ok

from artagon_eval_core.domain.errors import EvalResult, SchemaUsageError
from artagon_eval_core.domain.primitives import static_redacted_literal
from artagon_eval_core.domain.types import FrozenModel
from artagon_eval_core.ports.effects import SecretScrubberPort
from artagon_eval_skills.cli.cmd_lint_ext import LintTargetSummary, create_skill_lint_app
from artagon_eval_skills.lint.models import LintReport
from artagon_eval_skills.lint.runner import lint_all_plugins, lint_plugin_dir, lint_skills_dir
from artagon_eval_skills.spec_adapter import load_and_validate_spec_tier0

__all__ = [
    "LintSummaryPayload",
    "app",
    "layered_lint",
    "lint_skills_directory",
    "main",
]


class LintSummaryPayload(FrozenModel):
    skills_dir: str
    validated_skills: tuple[str, ...]
    passed_count: int


def lint_skills_directory(
    skills_dir: Path,
    *,
    scrubber: SecretScrubberPort | None = None,
) -> EvalResult[LintSummaryPayload]:
    """Validate every skill folder containing SKILL.md under skills_dir (Tier-0 compatibility)."""
    if not skills_dir.is_dir():
        return Error(
            SchemaUsageError(
                reason_code="skills_dir_missing",
                message=static_redacted_literal("Skills directory does not exist"),
            )
        )
    skill_dirs = sorted(p.parent for p in skills_dir.glob("*/SKILL.md"))
    if (skills_dir / "SKILL.md").is_file():
        skill_dirs = [skills_dir]
    if not skill_dirs:
        return Error(
            SchemaUsageError(
                reason_code="no_skills_found",
                message=static_redacted_literal("No SKILL.md files found under target directory"),
            )
        )
    validated: list[str] = []
    for sdir in skill_dirs:
        match load_and_validate_spec_tier0(sdir, scrubber=scrubber):
            case Ok(frontmatter):
                validated.append(frontmatter.name)
            case Error(err):
                return Error(err)
    return Ok(
        LintSummaryPayload(
            skills_dir=str(skills_dir),
            validated_skills=tuple(validated),
            passed_count=len(validated),
        )
    )


def run_lint_target(
    target: Path,
    *,
    mode: Literal["skills", "plugin", "all_plugins"],
    scrubber: SecretScrubberPort,
) -> EvalResult[LintTargetSummary]:
    """Dispatch directly from the CLI-selected target mode and summarize the report."""
    result = (
        lint_skills_dir(target, scrubber=scrubber)
        if mode == "skills"
        else lint_plugin_dir(target, scrubber=scrubber)
        if mode == "plugin"
        else lint_all_plugins(target, scrubber=scrubber)
    )
    return result.map(lambda report: _to_target_summary(target, report, scrubber))


def _to_target_summary(
    skills_dir: Path,
    report: LintReport,
    scrubber: SecretScrubberPort,
) -> LintTargetSummary:
    validated = tuple(
        scrubber.scrub(row.skill_id.default_value("")) for row in report.results if row.passed
    )
    return LintTargetSummary(
        skills_dir=scrubber.scrub(str(skills_dir)),
        validated_skills=validated,
        passed_count=report.passed_count,
    )


def layered_lint(
    target: Path,
    *,
    mode: Literal["skills", "plugin", "all_plugins"],
    scrubber: SecretScrubberPort,
) -> EvalResult[LintTargetSummary]:
    """Run the selected Tier-0/1/2 lint target and project to `LintTargetSummary`."""
    return run_lint_target(target, mode=mode, scrubber=scrubber)


app = create_skill_lint_app(runner=layered_lint)


def main() -> None:
    app()


if __name__ == "__main__":
    main()
