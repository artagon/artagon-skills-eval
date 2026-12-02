"""Register target-aware skill lint with an injectable validation service."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Protocol

import typer
from expression import Error, Ok

from artagon_eval_core.cli.app import emit_cli_result
from artagon_eval_core.domain.errors import EvalResult
from artagon_eval_core.domain.primitives import RedactedStr, SafeId, static_redacted_literal
from artagon_eval_core.domain.types import FrozenModel
from artagon_eval_core.ports.effects import SecretScrubberPort
from artagon_eval_core.runtime.logging import configure_stderr_logger
from artagon_eval_core.runtime.redact import SecretVault
from artagon_eval_core.shell.custody_fs import PosixFilesystemPort, tamper
from artagon_eval_skills.workflows.support import invalid

if TYPE_CHECKING:
    from artagon_eval_skills.cli.lint import LintSummaryPayload


class LintTargetSummary(FrozenModel):
    skills_dir: RedactedStr
    validated_skills: tuple[RedactedStr, ...]
    passed_count: int


class LintRunner(Protocol):
    def __call__(
        self, skills_dir: Path, *, scrubber: SecretScrubberPort
    ) -> EvalResult[LintTargetSummary]: ...


def tier0_lint(skills_dir: Path, *, scrubber: SecretScrubberPort) -> EvalResult[LintTargetSummary]:
    from artagon_eval_skills.cli.lint import lint_skills_directory

    return lint_skills_directory(skills_dir, scrubber=scrubber).map(
        lambda summary: _summary(summary, scrubber)
    )


def _summary(summary: LintSummaryPayload, scrubber: SecretScrubberPort) -> LintTargetSummary:
    return LintTargetSummary(
        skills_dir=scrubber.scrub(summary.skills_dir),
        validated_skills=tuple(scrubber.scrub(name) for name in summary.validated_skills),
        passed_count=summary.passed_count,
    )


def _target(root: Path, path: Path) -> EvalResult[Path]:
    try:
        relative = path.relative_to(root) if path.is_absolute() else path
    except ValueError:
        return Error(tamper("lint_target_outside_repo"))
    return PosixFilesystemPort().resolve_contained(root, relative.as_posix())


def _plugins(plugins: Path) -> EvalResult[tuple[Path, ...]]:
    try:
        children = tuple(sorted(plugins.iterdir()))
    except OSError:
        return invalid(
            "plugins_dir_missing", static_redacted_literal("Plugins directory is missing")
        )
    return _plugin_skills(children)


def _plugin_skills(children: tuple[Path, ...]) -> EvalResult[tuple[Path, ...]]:
    paths: list[Path] = []
    for child in children:
        if child.is_symlink():
            return Error(tamper("lint_symlink_target"))
        if not child.is_dir():
            continue
        path = child / "skills"
        if path.is_symlink():
            return Error(tamper("lint_symlink_target"))
        if path.exists():
            paths.append(path)
    if not paths:
        return invalid("no_plugin_skills", static_redacted_literal("No plugin skills found"))
    return Ok(tuple(paths))


def _targets(
    root: Path | None, skills_dir: Path | None, plugin_dir: Path | None, all_plugins: bool
) -> EvalResult[tuple[Path, ...]]:
    if sum((skills_dir is not None, plugin_dir is not None, all_plugins)) > 1:
        return invalid(
            "ambiguous_lint_target", static_redacted_literal("Select only one lint target")
        )
    try:
        base = (root or Path.cwd()).resolve(strict=True)
    except OSError:
        return invalid("repo_root_missing", static_redacted_literal("Repository root is missing"))
    if all_plugins:
        return _target(base, Path("plugins")).bind(_plugins)
    return _single_target(base, root, skills_dir, plugin_dir)


def _single_target(
    base: Path, root: Path | None, skills_dir: Path | None, plugin_dir: Path | None
) -> EvalResult[tuple[Path, ...]]:
    target = plugin_dir / "skills" if plugin_dir is not None else skills_dir or Path("skills")
    if root is None and target.is_absolute():
        return Ok((target,))
    return _target(base, target).map(lambda resolved: (resolved,))


def _lint(
    paths: tuple[Path, ...], runner: LintRunner, scrubber: SecretScrubberPort
) -> EvalResult[LintTargetSummary]:
    summaries: list[LintTargetSummary] = []
    for path in paths:
        if path.is_symlink() or _has_symlink_manifest(path):
            return Error(tamper("lint_symlink_target"))
        output = runner(path, scrubber=scrubber)
        if isinstance(output, Error):
            return output
        summaries.append(output.ok)
    if len(summaries) == 1:
        return Ok(summaries[0])
    return Ok(_aggregate(paths[0].parent.parent, tuple(summaries), scrubber))


def _aggregate(
    plugins: Path, summaries: tuple[LintTargetSummary, ...], scrubber: SecretScrubberPort
) -> LintTargetSummary:
    return LintTargetSummary(
        skills_dir=scrubber.scrub(str(plugins)),
        validated_skills=tuple(name for summary in summaries for name in summary.validated_skills),
        passed_count=sum(summary.passed_count for summary in summaries),
    )


def _has_symlink_manifest(path: Path) -> bool:
    return (path / "SKILL.md").is_symlink() or any(
        item.is_symlink() or item.parent.is_symlink() for item in path.glob("*/SKILL.md")
    )


def register_lint_ext_commands(
    app: typer.Typer,
    *,
    runner: LintRunner = tier0_lint,
    command_name: str = "check",
    envelope_command: SafeId = "skill-lint",
) -> None:
    @app.command(name=command_name)
    def check(
        skills_dir: Annotated[Path | None, typer.Option("--skills-dir")] = None,
        plugin_dir: Annotated[Path | None, typer.Option("--plugin-dir")] = None,
        all_plugins: Annotated[bool, typer.Option("--all-plugins")] = False,
        repo_root: Annotated[Path | None, typer.Option("--repo-root")] = None,
    ) -> None:
        """Validate Agent Skills in a directory, plugin, or all plugins."""
        vault = SecretVault()
        result = _targets(repo_root, skills_dir, plugin_dir, all_plugins).bind(
            lambda paths: _lint(paths, runner, vault)
        )
        code = emit_cli_result(envelope_command, result, logger=configure_stderr_logger(vault))
        raise typer.Exit(code=code)


def create_skill_lint_app(*, runner: LintRunner = tier0_lint) -> typer.Typer:
    app = typer.Typer(name="skill-lint", add_completion=False)
    register_lint_ext_commands(app, runner=runner)
    return app
