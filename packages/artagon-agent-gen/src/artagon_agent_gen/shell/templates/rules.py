"""Multi-harness rule emitters (Claude, Codex, Copilot, Antigravity 24 KiB cap, Cursor, Windsurf)."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from typing import Final, assert_never

from artagon_agent_gen.domain.errors import DomainError, ExitCode, ReasonCode
from artagon_agent_gen.domain.harnesses.ids import HarnessId
from artagon_agent_gen.domain.harnesses.registry import HARNESS_REGISTRY
from artagon_agent_gen.domain.templates.rules import (
    AlwaysApplyRule,
    GlobScopedRule,
    ManualRule,
    RuleBundle,
    RuleTemplate,
    project_rule_for_harness,
)
from artagon_agent_gen.ports.templates import TemplatePort
from artagon_agent_gen.shell.jinja import StrictJinjaTemplateAdapter
from artagon_agent_gen.shell.templates._common import (
    TemplateArtifact,
    TemplateCompileResult,
    dump_yaml_frontmatter_doc,
    make_template_artifact,
    render_role_document_body,
)
from artagon_agent_gen.shell.templates._io import check_template_collisions

DEFAULT_RULE_TARGETS: Final[tuple[HarnessId, ...]] = (
    HarnessId.CLAUDE,
    HarnessId.CODEX,
    HarnessId.COPILOT,
    HarnessId.ANTIGRAVITY,
    HarnessId.CURSOR,
    HarnessId.WINDSURF,
)


def _build_claude_rule_frontmatter(rule: RuleTemplate) -> dict[str, object]:
    fm: dict[str, object] = {"description": rule.description}
    act = rule.activation
    match act:
        case AlwaysApplyRule():
            return fm
        case GlobScopedRule():
            fm["paths"] = list(act.globs)
            return fm
        case ManualRule():
            fm["manual"] = True
            return fm
    assert_never(act)


def _build_copilot_rule_frontmatter(rule: RuleTemplate) -> dict[str, object]:
    fm: dict[str, object] = {"description": rule.description}
    act = rule.activation
    match act:
        case AlwaysApplyRule():
            fm["applyTo"] = "**"
            return fm
        case GlobScopedRule():
            fm["applyTo"] = ",".join(act.globs)
            return fm
        case ManualRule():
            return fm
    assert_never(act)


def _build_cursor_rule_frontmatter(rule: RuleTemplate) -> dict[str, object]:
    fm: dict[str, object] = {"description": rule.description}
    act = rule.activation
    match act:
        case AlwaysApplyRule():
            fm["alwaysApply"] = True
            return fm
        case GlobScopedRule():
            fm["globs"] = list(act.globs)
            fm["alwaysApply"] = False
            return fm
        case ManualRule():
            fm["alwaysApply"] = False
            return fm
    assert_never(act)


def _render_rule_text_for_harness(
    rule: RuleTemplate,
    *,
    harness: HarnessId,
    body: str,
) -> tuple[str, str]:
    slug = str(rule.slug)
    if harness is HarnessId.CLAUDE:
        return f"claude/rules/{slug}.md", dump_yaml_frontmatter_doc(
            _build_claude_rule_frontmatter(rule), body
        )
    if harness is HarnessId.CODEX:
        return f"codex/rules/{slug}.md", f"# {slug}\n\n{rule.description}\n\n{body.strip()}\n"
    if harness is HarnessId.COPILOT:
        return f"com.github.copilot/instructions/{slug}.instructions.md", dump_yaml_frontmatter_doc(
            _build_copilot_rule_frontmatter(rule), body
        )
    if harness is HarnessId.ANTIGRAVITY:
        return f"rules/{slug}.md", body
    if harness is HarnessId.CURSOR:
        return f"cursor/rules/{slug}.mdc", dump_yaml_frontmatter_doc(
            _build_cursor_rule_frontmatter(rule), body
        )
    if harness is HarnessId.WINDSURF:
        return ".windsurfrules", body
    raise DomainError(
        "Target harness does not have a standalone rule file emitter",
        exit_code=ExitCode.POLICY,
        reason_code=ReasonCode.POLICY_VIOLATION,
    )


def emit_rule_for_harness(
    rule: RuleTemplate,
    *,
    harness: HarnessId,
    templates: TemplatePort | None = None,
) -> tuple[TemplateArtifact, tuple[str, ...]]:
    """Render, budget-check (<= 24,000 B on Antigravity), and emit one RuleTemplate."""
    profile = HARNESS_REGISTRY[harness]
    eff_templates: TemplatePort = StrictJinjaTemplateAdapter() if templates is None else templates
    slug = str(rule.slug)
    body = render_role_document_body(
        rule.body,
        slug=slug,
        description=rule.description,
        target=harness,
        templates=eff_templates,
    )
    rel_path, rendered_text = _render_rule_text_for_harness(rule, harness=harness, body=body)
    projected = project_rule_for_harness(rule, profile, rendered_text=rendered_text)
    art = make_template_artifact(
        rel_path=rel_path,
        text=rendered_text,
        surface="rules",
        owner=slug,
        harness=harness,
    )
    return art, projected.warnings


def _resolve_rule_targets(
    rule: RuleTemplate,
    explicit_targets: tuple[HarnessId, ...] | None,
    default_targets: tuple[HarnessId, ...],
) -> tuple[HarnessId, ...]:
    if rule.targets:
        if explicit_targets is None:
            return rule.targets
        allowed = set(explicit_targets)
        return tuple(t for t in rule.targets if t in allowed)
    return default_targets if explicit_targets is None else explicit_targets


def _render_aggregated_markdown(sections: Sequence[tuple[str, str, str]]) -> str:
    if len(sections) == 1:
        _, _, body = sections[0]
        return body.strip("\n") + "\n"
    blocks = [f"## {slug}\n\n{desc}\n\n{body.strip()}" for slug, desc, body in sections]
    return "\n\n".join(blocks) + "\n"


def _emit_single_rule_target(
    rule: RuleTemplate,
    harness: HarnessId,
    *,
    templates: TemplatePort,
    artifacts: list[TemplateArtifact],
    warnings: list[str],
    codex_sections: list[tuple[str, str, str]],
    windsurf_sections: list[tuple[str, str, str]],
) -> None:
    art, rule_warns = emit_rule_for_harness(rule, harness=harness, templates=templates)
    for warn in rule_warns:
        tagged = f"{harness.value}/{rule.slug}: {warn}"
        if tagged not in warnings:
            warnings.append(tagged)
    if harness is HarnessId.WINDSURF:
        windsurf_sections.append((str(rule.slug), rule.description, art.content.decode("utf-8")))
        return
    artifacts.append(art)
    if harness is HarnessId.CODEX:
        body = render_role_document_body(
            rule.body,
            slug=str(rule.slug),
            description=rule.description,
            target=harness,
            templates=templates,
        )
        codex_sections.append((str(rule.slug), rule.description, body))


def compile_rule_templates(
    rules: Sequence[RuleTemplate],
    *,
    targets: Iterable[HarnessId] | None = None,
    default_targets: Sequence[HarnessId] = DEFAULT_RULE_TARGETS,
    emit_codex_agents_md: bool = True,
    owner: str = "rules",
    templates: TemplatePort | None = None,
) -> TemplateCompileResult:
    """Compile RuleTemplates across targets, aggregating AGENTS.md and .windsurfrules cleanly."""
    eff_templates: TemplatePort = StrictJinjaTemplateAdapter() if templates is None else templates
    explicit = tuple(dict.fromkeys(targets)) if targets is not None else None
    defaults = tuple(dict.fromkeys(default_targets))
    artifacts: list[TemplateArtifact] = []
    warnings: list[str] = []
    codex_sections: list[tuple[str, str, str]] = []
    windsurf_sections: list[tuple[str, str, str]] = []

    for rule in rules:
        for harness in _resolve_rule_targets(rule, explicit, defaults):
            _emit_single_rule_target(
                rule,
                harness,
                templates=eff_templates,
                artifacts=artifacts,
                warnings=warnings,
                codex_sections=codex_sections,
                windsurf_sections=windsurf_sections,
            )

    if emit_codex_agents_md and codex_sections:
        artifacts.append(
            make_template_artifact(
                rel_path="AGENTS.md",
                text=_render_aggregated_markdown(codex_sections),
                surface="rules",
                owner=owner,
                harness=HarnessId.CODEX,
            )
        )
    if windsurf_sections:
        artifacts.append(
            make_template_artifact(
                rel_path=".windsurfrules",
                text=_render_aggregated_markdown(windsurf_sections),
                surface="rules",
                owner=owner,
                harness=HarnessId.WINDSURF,
            )
        )
    check_template_collisions(artifacts)
    ordered = tuple(sorted(artifacts, key=lambda item: str(item.rel_path)))
    return TemplateCompileResult(artifacts=ordered, warnings=tuple(warnings))


def compile_rule_bundle(
    bundle: RuleBundle,
    *,
    targets: Iterable[HarnessId] | None = None,
    emit_codex_agents_md: bool = True,
    templates: TemplatePort | None = None,
) -> TemplateCompileResult:
    """Compile a canonical RuleBundle across selected rule-capable harnesses."""
    return compile_rule_templates(
        bundle.rules,
        targets=targets,
        emit_codex_agents_md=emit_codex_agents_md,
        owner=str(bundle.name),
        templates=templates,
    )


__all__ = [
    "DEFAULT_RULE_TARGETS",
    "compile_rule_bundle",
    "compile_rule_templates",
    "emit_rule_for_harness",
]
