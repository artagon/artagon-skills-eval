"""Unified Tier-0/1/2 skill lint runner returning `EvalResult[LintReport]`."""

from __future__ import annotations

import os
from dataclasses import replace
from pathlib import Path
from typing import Final

from expression import Error, Ok, Option, Some
from rpds import HashTrieMap

from artagon_eval_core.domain.errors import EvalError, EvalResult, SchemaUsageError
from artagon_eval_core.domain.primitives import RedactedJsonValue, static_redacted_literal
from artagon_eval_core.ports.effects import SecretScrubberPort
from artagon_eval_core.runtime.redact import SecretVault
from artagon_eval_skills.lint.models import (
    DEFAULT_LINT_OPTIONS,
    LintFinding,
    LintOptions,
    LintReport,
    SkillLintResult,
    all_findings,
    build_report,
    build_skill_result,
    make_finding,
    skill_id_option,
)
from artagon_eval_skills.lint.plugin_parity import (
    check_eval_suites,
    check_plugin_manifests,
    present_manifests,
)
from artagon_eval_skills.lint.portability import check_portability
from artagon_eval_skills.lint.scan import SkillContext, build_skill_context, rel_posix
from artagon_eval_skills.lint.security import check_security
from artagon_eval_skills.spec_adapter import load_and_validate_spec_tier0

_MAX_DETAIL_FINDINGS: Final[int] = 50
_E_SKILLS_DIR: Final = SchemaUsageError(
    reason_code="skills_dir_missing",
    message=static_redacted_literal("Skills directory does not exist"),
)
_E_NO_SKILLS: Final = SchemaUsageError(
    reason_code="no_skills_found",
    message=static_redacted_literal("No SKILL.md files found under target directory"),
)
_E_PLUGIN_DIR: Final = SchemaUsageError(
    reason_code="plugin_dir_missing",
    message=static_redacted_literal("Plugin or repository directory does not exist"),
)
_E_NO_PLUGINS: Final = SchemaUsageError(
    reason_code="no_plugins_found",
    message=static_redacted_literal("No skills directory or plugin manifest found under target"),
)
_M_FAILED: Final = static_redacted_literal("Skill lint reported failing findings")


def _scrubber(scrubber: SecretScrubberPort | None) -> SecretScrubberPort:
    return SecretVault() if scrubber is None else scrubber


def _absolute(path: Path) -> Path:
    return Path(os.path.abspath(path))


def discover_skill_dirs(skills_dir: Path) -> tuple[Path, ...]:
    """A directory holding SKILL.md is one skill; otherwise each `*/SKILL.md` parent is."""
    if (skills_dir / "SKILL.md").is_file():
        return (skills_dir,)
    return tuple(sorted(found.parent for found in skills_dir.glob("*/SKILL.md")))


def discover_plugin_dirs(repo_root: Path) -> tuple[Path, ...]:
    """Single-plugin root (`skills/` or a manifest) plus every real `plugins/*` directory."""
    is_plugin = (repo_root / "skills").is_dir() or bool(present_manifests(repo_root))
    nested = sorted(
        found
        for found in (repo_root / "plugins").glob("*")
        if found.is_dir() and not found.is_symlink()
    )
    return (*((repo_root,) if is_plugin else ()), *nested)


def _tier0_finding(
    err: EvalError, skill_dir: Path, root: Path, skill_id: Option[str]
) -> LintFinding:
    raw_line = err.details.get("line")
    return make_finding(
        tier="tier0",
        severity="error",
        rule_id=err.reason_code,
        message=err.message,
        skill_id=skill_id,
        rel_path=rel_posix(root, skill_dir / "SKILL.md"),
        line=raw_line if type(raw_line) is int else None,
    )


def _tier12_findings(ctx: SkillContext, options: LintOptions) -> tuple[LintFinding, ...]:
    tier1 = "tier1" in options.tiers
    portable = check_portability(ctx, options.budget) if tier1 else ()
    secure = check_security(ctx) if tier1 else ()
    suites = check_eval_suites(ctx) if "tier2" in options.tiers else ()
    return (*portable, *secure, *suites)


def _lint_skill(
    skill_dir: Path, root: Path, options: LintOptions, scrubber: SecretScrubberPort
) -> SkillLintResult:
    skill_id = skill_id_option(skill_dir.name)
    findings: tuple[LintFinding, ...] = ()
    ctx = (
        build_skill_context(skill_dir, root, skill_id, scrubber)
        if options.tiers != ("tier0",)
        else None
    )
    if "tier0" in options.tiers:
        match load_and_validate_spec_tier0(
            skill_dir, scrubber=scrubber, raw_text=None if ctx is None else ctx.text_of("SKILL.md")
        ):
            case Ok(frontmatter):
                skill_id = Some(frontmatter.name)
            case Error(err):
                findings = (_tier0_finding(err, skill_dir, root, skill_id),)
    if ctx is not None:
        ctx = replace(ctx, skill_id=skill_id)
        findings = (*findings, *_tier12_findings(ctx, options))
    return build_skill_result(
        skill_id, str(skill_dir), findings, strict_warnings=options.strict_warnings
    )


def _report(
    root: Path,
    skill_dirs: tuple[Path, ...],
    options: LintOptions,
    scrubber: SecretScrubberPort,
    plugin_findings: tuple[LintFinding, ...] = (),
) -> LintReport:
    results = tuple(_lint_skill(skill_dir, root, options, scrubber) for skill_dir in skill_dirs)
    return build_report(str(root), options, results, plugin_findings)


def _plugins_report(
    root: Path, plugin_dirs: tuple[Path, ...], options: LintOptions, scrubber: SecretScrubberPort
) -> EvalResult[LintReport]:
    skill_dirs = tuple(
        skill_dir
        for plugin_dir in plugin_dirs
        if (plugin_dir / "skills").is_dir()
        for skill_dir in discover_skill_dirs(plugin_dir / "skills")
    )
    if not skill_dirs and not any(present_manifests(plugin_dir) for plugin_dir in plugin_dirs):
        return Error(_E_NO_PLUGINS)
    manifests = tuple(
        finding
        for plugin_dir in plugin_dirs
        if "tier2" in options.tiers
        for finding in check_plugin_manifests(plugin_dir, root, scrubber)
    )
    return Ok(_report(root, skill_dirs, options, scrubber, manifests))


def collect_skills_report(
    skills_dir: Path,
    *,
    options: LintOptions = DEFAULT_LINT_OPTIONS,
    scrubber: SecretScrubberPort | None = None,
) -> EvalResult[LintReport]:
    """Lint one skill or a directory of skills; findings never turn the result into Error."""
    root = _absolute(skills_dir)
    if not root.is_dir():
        return Error(_E_SKILLS_DIR)
    skill_dirs = discover_skill_dirs(root)
    if not skill_dirs:
        return Error(_E_NO_SKILLS)
    return Ok(_report(root, skill_dirs, options, _scrubber(scrubber)))


def collect_plugin_report(
    plugin_dir: Path,
    *,
    options: LintOptions = DEFAULT_LINT_OPTIONS,
    scrubber: SecretScrubberPort | None = None,
) -> EvalResult[LintReport]:
    """Lint one plugin directory: its `skills/` tree and its client manifests."""
    root = _absolute(plugin_dir)
    if not root.is_dir():
        return Error(_E_PLUGIN_DIR)
    return _plugins_report(root, (root,), options, _scrubber(scrubber))


def collect_all_plugins_report(
    repo_root: Path,
    *,
    options: LintOptions = DEFAULT_LINT_OPTIONS,
    scrubber: SecretScrubberPort | None = None,
) -> EvalResult[LintReport]:
    """Lint a single-plugin root (`skills/`) and every `plugins/*/skills/` layout below it."""
    root = _absolute(repo_root)
    if not root.is_dir():
        return Error(_E_PLUGIN_DIR)
    return _plugins_report(root, discover_plugin_dirs(root), options, _scrubber(scrubber))


def _finding_detail(finding: LintFinding, scrubber: SecretScrubberPort) -> RedactedJsonValue:
    row: dict[str, RedactedJsonValue] = {
        "tier": scrubber.scrub(finding.tier),
        "severity": scrubber.scrub(finding.severity),
        "rule_id": scrubber.scrub(finding.rule_id),
        "message": finding.message,
        "skill_id": finding.skill_id.map(scrubber.scrub).to_optional(),
        "rel_path": finding.rel_path.map(scrubber.scrub).to_optional(),
        "line": finding.line.to_optional(),
    }
    return HashTrieMap(row)


def enforce_lint_report(
    report: LintReport, *, scrubber: SecretScrubberPort | None = None
) -> EvalResult[LintReport]:
    """Project a failed report onto `Error(SchemaUsageError)` carrying redacted finding details."""
    if report.passed:
        return Ok(report)
    sc = _scrubber(scrubber)
    ranked = sorted(
        all_findings(report.results, report.plugin_findings),
        key=lambda finding: finding.severity != "error",
    )
    details: dict[str, RedactedJsonValue] = {
        "skills_checked": report.skills_checked,
        "passed_count": report.passed_count,
        "error_count": report.error_count,
        "warning_count": report.warning_count,
        "findings": tuple(_finding_detail(f, sc) for f in ranked[:_MAX_DETAIL_FINDINGS]),
        "findings_truncated": len(ranked) > _MAX_DETAIL_FINDINGS,
    }
    return Error(
        SchemaUsageError(
            reason_code="skill_lint_failed", message=_M_FAILED, details=HashTrieMap(details)
        )
    )


def lint_skills_dir(
    skills_dir: Path,
    *,
    options: LintOptions = DEFAULT_LINT_OPTIONS,
    scrubber: SecretScrubberPort | None = None,
) -> EvalResult[LintReport]:
    """Tier-0/1/2 lint of a skills directory; any failing finding yields `SchemaUsageError`."""
    sc = _scrubber(scrubber)
    collected = collect_skills_report(skills_dir, options=options, scrubber=sc)
    return collected.bind(lambda report: enforce_lint_report(report, scrubber=sc))


def lint_plugin_dir(
    plugin_dir: Path,
    *,
    options: LintOptions = DEFAULT_LINT_OPTIONS,
    scrubber: SecretScrubberPort | None = None,
) -> EvalResult[LintReport]:
    """Tier-0/1/2 lint of one plugin directory; any failing finding yields `SchemaUsageError`."""
    sc = _scrubber(scrubber)
    collected = collect_plugin_report(plugin_dir, options=options, scrubber=sc)
    return collected.bind(lambda report: enforce_lint_report(report, scrubber=sc))


def lint_all_plugins(
    repo_root: Path,
    *,
    options: LintOptions = DEFAULT_LINT_OPTIONS,
    scrubber: SecretScrubberPort | None = None,
) -> EvalResult[LintReport]:
    """Tier-0/1/2 lint of single-plugin and `plugins/*/skills/` layouts under a repository."""
    sc = _scrubber(scrubber)
    collected = collect_all_plugins_report(repo_root, options=options, scrubber=sc)
    return collected.bind(lambda report: enforce_lint_report(report, scrubber=sc))
