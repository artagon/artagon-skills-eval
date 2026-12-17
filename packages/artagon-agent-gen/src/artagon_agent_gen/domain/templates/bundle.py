"""Unified PluginBundle ADT (`plugin-gen/v2`) and operator-gated hook projection."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Literal

from pydantic import model_validator

from artagon_agent_gen.domain.agents.body import (
    MarkdownRoleBody,
    StructuredRoleBody,
    role_body_static_source_text,
)
from artagon_agent_gen.domain.agents.spec import AgentBundle
from artagon_agent_gen.domain.base import FrozenBase
from artagon_agent_gen.domain.config.scope import ConfigScope
from artagon_agent_gen.domain.harnesses.profile import HarnessProfile
from artagon_agent_gen.domain.hooks.models import HookBundle, OperatorTrustContext
from artagon_agent_gen.domain.hooks.projector import ProjectedHooks, project_hook_bundle
from artagon_agent_gen.domain.mcp.bundle import McpBundleSpec
from artagon_agent_gen.domain.primitives import KebabSlug, Sha256Hex
from artagon_agent_gen.domain.skills.apm import ApmManifest
from artagon_agent_gen.domain.skills.template import SkillBundle
from artagon_agent_gen.domain.templates.commands import CommandTemplate
from artagon_agent_gen.domain.templates.marketplace import MarketplaceSpec
from artagon_agent_gen.domain.templates.plugins import (
    PluginManifestFormat,
    PluginManifestSpec,
)
from artagon_agent_gen.domain.templates.rules import (
    ANTIGRAVITY_MAX_RULE_BYTES,
    RuleTemplate,
)


def _validate_bundle_antigravity_rules(
    rules: tuple[RuleTemplate, ...],
    formats: tuple[PluginManifestFormat, ...],
) -> None:
    if PluginManifestFormat.ANTIGRAVITY_ROOT not in formats:
        return
    for rule in rules:
        if rule.targets:
            continue
        if not isinstance(rule.body, (MarkdownRoleBody, StructuredRoleBody)):
            continue
        byte_len = len(role_body_static_source_text(rule.body).encode("utf-8"))
        if byte_len > ANTIGRAVITY_MAX_RULE_BYTES:
            raise ValueError("Antigravity rule body exceeds 24,000 UTF-8 byte budget")


class PluginBundle(FrozenBase):
    """Canonical `plugin-gen/v2` plugin bundle with zero self-attested trust flags."""

    schema_version: Literal["plugin-gen/v2"] = "plugin-gen/v2"
    manifest: PluginManifestSpec
    commands: tuple[CommandTemplate, ...] = ()
    rules: tuple[RuleTemplate, ...] = ()
    hooks: tuple[HookBundle, ...] = ()
    marketplace: MarketplaceSpec | None = None
    agents: AgentBundle | None = None
    skills: SkillBundle | None = None
    mcp: McpBundleSpec | None = None
    apm: ApmManifest | None = None

    @model_validator(mode="after")
    def _validate_bundle_uniqueness_and_budgets(self) -> PluginBundle:
        cmd_slugs = [str(cmd.slug) for cmd in self.commands]
        if len(cmd_slugs) != len(set(cmd_slugs)):
            raise ValueError("PluginBundle must not contain duplicate command slugs")
        rule_slugs = [str(rule.slug) for rule in self.rules]
        if len(rule_slugs) != len(set(rule_slugs)):
            raise ValueError("PluginBundle must not contain duplicate rule slugs")
        hook_names = [str(bundle.name) for bundle in self.hooks]
        if len(hook_names) != len(set(hook_names)):
            raise ValueError("PluginBundle must not contain duplicate hook bundle names")
        _validate_bundle_antigravity_rules(self.rules, self.manifest.resolved_formats())
        return self


def project_plugin_hooks(
    bundle: PluginBundle,
    *,
    bundle_digests: Mapping[KebabSlug, Sha256Hex] | None = None,
    profile: HarnessProfile,
    scope: ConfigScope,
    trust: OperatorTrustContext,
) -> tuple[ProjectedHooks, ...]:
    """Project all HookBundles in a PluginBundle through the unified operator trust gate."""
    if not bundle.hooks:
        return ()
    projected: list[ProjectedHooks] = []
    for hook_bundle in bundle.hooks:
        digest = None if bundle_digests is None else bundle_digests.get(hook_bundle.name)
        projected.append(
            project_hook_bundle(
                hook_bundle,
                bundle_sha256=digest,
                profile=profile,
                scope=scope,
                trust=trust,
            )
        )
    return tuple(projected)


__all__ = [
    "PluginBundle",
    "project_plugin_hooks",
]
