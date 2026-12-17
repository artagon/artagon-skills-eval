"""Multi-harness SKILL.md, Codex openai.yaml sidecar, and skill resource emitters."""

from __future__ import annotations

import base64

from artagon_agent_gen.domain.collections import thaw_json_value
from artagon_agent_gen.domain.config.scope import ConfigScope, ProjectScope
from artagon_agent_gen.domain.errors import DomainError, ExitCode, ReasonCode
from artagon_agent_gen.domain.harnesses.ids import HarnessId
from artagon_agent_gen.domain.harnesses.registry import HARNESS_REGISTRY
from artagon_agent_gen.domain.hooks.models import OperatorTrustContext
from artagon_agent_gen.domain.hooks.projector import ProjectedHooks
from artagon_agent_gen.domain.primitives import FileMode, KebabSlug, Sha256Hex
from artagon_agent_gen.domain.skills.frontmatter import (
    ClaudeSkillExtension,
    CopilotSkillExtension,
    KimiSkillExtension,
    project_claude_skill_hooks,
)
from artagon_agent_gen.domain.skills.scanner import find_forbidden_skill_path_components
from artagon_agent_gen.domain.skills.template import (
    SkillResourceFile,
    SkillTemplate,
    enforce_skill_executable_trust,
)
from artagon_agent_gen.ports.templates import TemplatePort
from artagon_agent_gen.shell.jinja import StrictJinjaTemplateAdapter
from artagon_agent_gen.shell.skills._claude_hooks import serialize_claude_skill_hooks
from artagon_agent_gen.shell.skills._common import (
    SKILL_TARGET_PREFIXES,
    CompiledSkillArtifact,
    SkillCompileResult,
    check_skill_artifact_collisions,
    dump_skill_frontmatter,
    make_skill_bytes_artifact,
    make_skill_text_artifact,
    render_skill_body,
    safe_yaml_dump,
)


def _apply_claude_extension(
    fm: dict[str, object],
    ext: ClaudeSkillExtension,
    *,
    projected_hooks: ProjectedHooks | None,
    warnings: list[str],
) -> None:
    scalars: tuple[tuple[str, object | None], ...] = (
        ("when_to_use", ext.when_to_use),
        ("argument-hint", ext.argument_hint),
        ("disable-model-invocation", ext.disable_model_invocation),
        ("user-invocable", ext.user_invocable),
        ("model", ext.model),
        ("effort", ext.effort),
        ("context", ext.context),
        ("agent", ext.agent),
        ("shell", ext.shell),
    )
    for key, val in scalars:
        if val is not None:
            fm[key] = val
    for key, seq in (
        ("arguments", ext.arguments),
        ("disallowed-tools", ext.disallowed_tools),
        ("paths", ext.paths),
    ):
        if seq:
            fm[key] = [str(item) for item in seq]
    if projected_hooks is not None and projected_hooks.rules:
        fm["hooks"] = serialize_claude_skill_hooks(projected_hooks)
    if ext.background is not None:
        warnings.append("claude: 'background' omitted from closed 19-key Claude SKILL.md schema")


def _apply_copilot_extension(fm: dict[str, object], ext: CopilotSkillExtension) -> None:
    if ext.argument_hint is not None:
        fm["argument-hint"] = ext.argument_hint
    if ext.allowed_tools:
        fm["allowed-tools"] = [str(item) for item in ext.allowed_tools]
    fm["user-invocable"] = ext.user_invocable
    fm["disable-model-invocation"] = ext.disable_model_invocation


def _apply_kimi_extension(fm: dict[str, object], ext: KimiSkillExtension) -> None:
    fm["type"] = ext.type
    if ext.when_to_use is not None:
        fm["whenToUse"] = ext.when_to_use
    if ext.disable_model_invocation is not None:
        fm["disableModelInvocation"] = ext.disable_model_invocation
    if ext.arguments:
        if isinstance(ext.arguments, tuple):
            fm["arguments"] = [str(item) for item in ext.arguments]
        else:
            fm["arguments"] = thaw_json_value(ext.arguments)


def _build_skill_frontmatter(
    template: SkillTemplate,
    *,
    target: HarnessId,
    scope: ConfigScope,
    trust: OperatorTrustContext,
    bundle_name: KebabSlug | None,
    bundle_sha256: Sha256Hex | None,
    warnings: list[str],
) -> dict[str, object]:
    fm = template.frontmatter.to_wire_dict()
    if target is HarnessId.AGENT_SKILLS:
        _ = enforce_skill_executable_trust(
            template,
            bundle_name=bundle_name,
            bundle_sha256=bundle_sha256,
            scope=scope,
            trust=trust,
            target=HarnessId.AGENT_SKILLS,
        )
        return fm
    if target is HarnessId.CLAUDE and template.claude_ext is not None:
        projected = project_claude_skill_hooks(
            template.claude_ext,
            bundle_name=bundle_name,
            bundle_sha256=bundle_sha256,
            scope=scope,
            trust=trust,
        )
        if projected is not None:
            warnings.extend(projected.warnings)
        _apply_claude_extension(
            fm, template.claude_ext, projected_hooks=projected, warnings=warnings
        )
    elif target is HarnessId.COPILOT and template.copilot_ext is not None:
        _apply_copilot_extension(fm, template.copilot_ext)
    elif target is HarnessId.KIMI and template.kimi_ext is not None:
        _apply_kimi_extension(fm, template.kimi_ext)
    return fm


def _emit_skill_resource(
    res: SkillResourceFile,
    *,
    skill_dir: str,
    target: HarnessId,
    skill_name: str,
) -> CompiledSkillArtifact:
    rel_str = str(res.rel_path)
    if find_forbidden_skill_path_components(rel_str):
        raise DomainError(
            "Skill resource path contains a forbidden component",
            exit_code=ExitCode.POLICY,
            reason_code=ReasonCode.POLICY_VIOLATION,
        )
    mode: FileMode = 0o755 if (res.category == "script" and res.executable) else 0o644
    out_path = f"{skill_dir}/{rel_str}"
    if res.content is not None:
        return make_skill_text_artifact(
            rel_path=out_path,
            text=res.content,
            target=target,
            skill_name=skill_name,
            mode=mode,
        )
    raw = base64.b64decode((res.bytes_b64 or "").encode("ascii"), validate=True)
    return make_skill_bytes_artifact(
        rel_path=out_path,
        payload=raw,
        target=target,
        skill_name=skill_name,
        mode=mode,
    )


def emit_skill_for_harness(
    template: SkillTemplate,
    *,
    harness: HarnessId,
    scope: ConfigScope | None = None,
    templates: TemplatePort | None = None,
    trust: OperatorTrustContext | None = None,
    bundle_name: KebabSlug | None = None,
    bundle_sha256: Sha256Hex | None = None,
) -> SkillCompileResult:
    """Emit SKILL.md, optional Codex agents/openai.yaml sidecar, and bundled resources."""
    profile = HARNESS_REGISTRY[harness]
    prefix = SKILL_TARGET_PREFIXES.get(harness)
    if not profile.supports_surface("skills") or prefix is None:
        raise DomainError(
            "Target harness does not support Agent Skills",
            exit_code=ExitCode.POLICY,
            reason_code=ReasonCode.POLICY_VIOLATION,
        )
    eff_scope: ConfigScope = ProjectScope(kind="project") if scope is None else scope
    eff_templates: TemplatePort = StrictJinjaTemplateAdapter() if templates is None else templates
    eff_trust = OperatorTrustContext() if trust is None else trust
    skill_name = str(template.frontmatter.name)
    skill_dir = f"{prefix}/{skill_name}"
    warnings: list[str] = []

    fm = _build_skill_frontmatter(
        template,
        target=harness,
        scope=eff_scope,
        trust=eff_trust,
        bundle_name=bundle_name,
        bundle_sha256=bundle_sha256,
        warnings=warnings,
    )
    body = render_skill_body(template, harness, templates=eff_templates)
    artifacts: list[CompiledSkillArtifact] = [
        make_skill_text_artifact(
            rel_path=f"{skill_dir}/SKILL.md",
            text=dump_skill_frontmatter(fm, body),
            target=harness,
            skill_name=skill_name,
        )
    ]
    if harness in (HarnessId.CODEX, HarnessId.AGENT_SKILLS) and template.sidecar is not None:
        sidecar_yaml = safe_yaml_dump(template.sidecar.to_wire_dict(), sort_keys=False)
        artifacts.append(
            make_skill_text_artifact(
                rel_path=f"{skill_dir}/agents/openai.yaml",
                text=sidecar_yaml,
                target=harness,
                skill_name=skill_name,
            )
        )
    for res in template.resources:
        artifacts.append(
            _emit_skill_resource(res, skill_dir=skill_dir, target=harness, skill_name=skill_name)
        )
    check_skill_artifact_collisions(artifacts)
    ordered = tuple(sorted(artifacts, key=lambda item: str(item.rel_path)))
    return SkillCompileResult(artifacts=ordered, warnings=tuple(warnings))


__all__ = ["emit_skill_for_harness"]
