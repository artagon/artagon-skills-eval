"""Project nested package specifications into unified plugin artifacts."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path

from artagon_agent_gen.domain.agents.spec import AgentBundle
from artagon_agent_gen.domain.config.scope import ConfigScope, PinnedRootId
from artagon_agent_gen.domain.errors import DomainError, ExitCode, ReasonCode
from artagon_agent_gen.domain.hooks.models import OperatorTrustContext
from artagon_agent_gen.domain.mcp.bundle import McpBundleSpec
from artagon_agent_gen.domain.templates.bundle import PluginBundle
from artagon_agent_gen.ports.filesystem import ExistingFileSnapshot, FilesystemPort
from artagon_agent_gen.ports.templates import TemplatePort
from artagon_agent_gen.shell.bootstrap import build_app_context
from artagon_agent_gen.shell.loaders.mcp import load_tool_groups_catalog
from artagon_agent_gen.shell.loaders.skills import load_skill_bundle
from artagon_agent_gen.shell.mcp.pipeline import plan_mcp_sync
from artagon_agent_gen.shell.skills._archive_checks import ArchiveEntry
from artagon_agent_gen.shell.skills._cli_helpers import parse_skill_targets
from artagon_agent_gen.shell.skills._common import SkillCompileResult
from artagon_agent_gen.shell.skills.compiler import compile_skill_bundle
from artagon_agent_gen.shell.targets._shared import CompiledArtifact
from artagon_agent_gen.shell.targets.compiler import compile_bundle
from artagon_agent_gen.shell.targets.manifests import plan_manifest_sync_artifacts
from artagon_agent_gen.shell.templates._apm import compile_apm, load_and_compile_apm
from artagon_agent_gen.shell.templates._common import (
    TemplateArtifact,
    TemplateCompileResult,
    TemplateSurface,
    make_template_artifact,
)


def skill_artifacts(result: SkillCompileResult, surface: TemplateSurface) -> list[TemplateArtifact]:
    return [
        TemplateArtifact(
            artifact=a.artifact,
            sha256=a.sha256,
            surface=surface,
            owner=a.skill_name,
            harness=a.target,
        )
        for a in result.artifacts
    ]


def _compile_mcp(
    spec: McpBundleSpec, owner: str, trust: OperatorTrustContext
) -> TemplateCompileResult:
    if spec.allow_literal_secrets:
        raise DomainError(
            "Plugin packages forbid literal MCP secrets",
            exit_code=ExitCode.POLICY,
            reason_code=ReasonCode.POLICY_VIOLATION,
        )
    if spec.has_stdio_servers() and not trust.is_project_stdio_mcp_authorized():
        raise DomainError(
            "Plugin stdio MCP requires operator authorization",
            exit_code=ExitCode.POLICY,
            reason_code=ReasonCode.POLICY_VIOLATION,
        )
    ctx = build_app_context(trust_project_stdio_mcp=trust.is_project_stdio_mcp_authorized())
    result = plan_mcp_sync(
        scope=spec.scope,
        servers=spec.servers,
        policy=spec.policy,
        catalog=load_tool_groups_catalog(fs=ctx.fs, env=ctx.env),
        ctx=ctx,
        root=None,
        root_id=PinnedRootId(dev=0, ino=0, canonical_root="plugin"),
        providers=spec.effective_providers(),
    )
    artifacts = tuple(
        make_template_artifact(
            rel_path=str(f.destination.rel_path),
            text=f.content,
            surface="mcp",
            owner=owner,
            is_secret_bearing=f.is_secret_bearing,
        )
        for f in result.plan.files
    )
    return TemplateCompileResult(artifacts=artifacts, warnings=result.warnings)


def _sync_manifests(
    bundle: AgentBundle, agents: tuple[CompiledArtifact, ...], manifests: Sequence[TemplateArtifact]
) -> list[TemplateArtifact]:
    snapshots = {
        m.rel_path: ExistingFileSnapshot(
            rel_path=m.rel_path, exists=True, content=m.content, mode=m.mode
        )
        for m in manifests
    }
    synced = {a.rel_path: a for a in plan_manifest_sync_artifacts(bundle, agents, snapshots)}
    return [
        replace(m, artifact=synced[m.rel_path].artifact, sha256=synced[m.rel_path].sha256)
        if m.rel_path in synced
        else m
        for m in manifests
    ]


def compile_components(
    bundle: PluginBundle,
    scope: ConfigScope,
    trust: OperatorTrustContext,
    templates: TemplatePort,
    manifests: tuple[TemplateArtifact, ...],
) -> TemplateCompileResult:
    artifacts = list(manifests)
    warnings: list[str] = []
    if bundle.agents is not None:
        agents = compile_bundle(bundle.agents, trust=trust, templates=templates)
        artifacts = _sync_manifests(bundle.agents, agents.artifacts, manifests)
        warnings.extend(w.message for w in agents.warnings)
        artifacts.extend(
            TemplateArtifact(
                artifact=a.artifact,
                sha256=a.sha256,
                surface="agents",
                owner=a.agent,
                harness=a.target,
            )
            for a in agents.artifacts
        )
    if bundle.skills is not None:
        skills = compile_skill_bundle(bundle.skills, scope=scope, trust=trust, templates=templates)
        artifacts.extend(skill_artifacts(skills, "skills"))
        warnings.extend(skills.warnings)
    if bundle.mcp is not None:
        mcp = _compile_mcp(bundle.mcp, str(bundle.manifest.name), trust)
        artifacts.extend(mcp.artifacts)
        warnings.extend(mcp.warnings)
    if bundle.apm is not None:
        entries = tuple(
            ArchiveEntry(rel_path=a.rel_path, payload=a.content, mode=a.mode) for a in artifacts
        )
        artifacts.extend(skill_artifacts(compile_apm(bundle.apm, entries), "apm"))
    return TemplateCompileResult(artifacts=tuple(artifacts), warnings=tuple(warnings))


def load_skill_projection(
    path: Path, fs: FilesystemPort, targets: str | None, trust: OperatorTrustContext, *, apm: bool
) -> tuple[TemplateCompileResult, dict[str, object]]:
    result = (
        load_and_compile_apm(path, fs)
        if apm
        else compile_skill_bundle(
            load_skill_bundle(path, fs=fs), targets=parse_skill_targets(targets), trust=trust
        )
    )
    projected = TemplateCompileResult(
        artifacts=tuple(skill_artifacts(result, "apm" if apm else "skills")),
        warnings=result.warnings,
    )
    return projected, result.to_summary_dict()
