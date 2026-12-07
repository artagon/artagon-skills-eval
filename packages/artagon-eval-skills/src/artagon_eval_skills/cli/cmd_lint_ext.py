"""Register target-aware skill lint with an injectable validation service."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated, Literal, Protocol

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


class LintTargetSummary(FrozenModel):
    skills_dir: RedactedStr
    validated_skills: tuple[RedactedStr, ...]
    passed_count: int


class LintRunner(Protocol):
    def __call__(
        self,
        target: Path,
        *,
        mode: Literal["skills", "plugin", "all_plugins"],
        scrubber: SecretScrubberPort,
    ) -> EvalResult[LintTargetSummary]: ...


TargetMode = Literal["skills", "plugin", "all_plugins"]


def tier0_lint(
    target: Path,
    *,
    mode: TargetMode,
    scrubber: SecretScrubberPort,
) -> EvalResult[LintTargetSummary]:
    from artagon_eval_skills.cli.lint import run_lint_target

    return run_lint_target(target, mode=mode, scrubber=scrubber)


def _target(root: Path, path: Path) -> EvalResult[Path]:
    try:
        relative = path.relative_to(root) if path.is_absolute() else path
    except ValueError:
        return Error(tamper("lint_target_outside_repo"))
    if relative == Path("."):
        return Ok(root)
    return PosixFilesystemPort().resolve_contained(root, relative.as_posix())


def _targets(
    root: Path | None, skills_dir: Path | None, plugin_dir: Path | None, all_plugins: bool
) -> EvalResult[tuple[TargetMode, Path]]:
    if sum((skills_dir is not None, plugin_dir is not None, all_plugins)) > 1:
        return invalid(
            "ambiguous_lint_target", static_redacted_literal("Select only one lint target")
        )
    try:
        base = (root or Path.cwd()).resolve(strict=True)
    except OSError:
        return invalid("repo_root_missing", static_redacted_literal("Repository root is missing"))
    if all_plugins:
        return Ok(("all_plugins", base))
    mode: TargetMode = "plugin" if plugin_dir is not None else "skills"
    selected = plugin_dir if plugin_dir is not None else skills_dir or Path("skills")
    if root is None and selected.is_absolute():
        return Ok((mode, selected))
    return _target(base, selected).map(lambda resolved: (mode, resolved))


def _lint(
    target: tuple[TargetMode, Path], runner: LintRunner, scrubber: SecretScrubberPort
) -> EvalResult[LintTargetSummary]:
    mode, path = target
    if path.is_symlink() or _has_symlink_manifest(path):
        return Error(tamper("lint_symlink_target"))
    return runner(path, mode=mode, scrubber=scrubber)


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
