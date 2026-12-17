"""Unified PluginBundle compiler, confined write/check, and Draft 2020-12 JSON Schema export."""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from enum import StrEnum
from typing import Final, assert_never

from pydantic import TypeAdapter

from artagon_agent_gen.domain.config.drift import DriftReport
from artagon_agent_gen.domain.config.scope import ConfigScope, ProjectScope
from artagon_agent_gen.domain.harnesses.ids import ACTIVE_HOOK_TARGETS, HarnessId
from artagon_agent_gen.domain.hooks.models import OperatorTrustContext
from artagon_agent_gen.domain.primitives import KebabSlug, SafeRelPath, Sha256Hex
from artagon_agent_gen.domain.templates.bundle import PluginBundle
from artagon_agent_gen.domain.templates.commands import CommandBundle
from artagon_agent_gen.domain.templates.marketplace import MarketplaceSpec
from artagon_agent_gen.domain.templates.plugins import PluginManifestSpec
from artagon_agent_gen.domain.templates.rules import RuleBundle
from artagon_agent_gen.ports.filesystem import ConfinedRoot, FilesystemPort, WriteReport
from artagon_agent_gen.ports.templates import TemplatePort
from artagon_agent_gen.shell.hooks.emitters import emit_hook_bundles_for_harness
from artagon_agent_gen.shell.jinja import StrictJinjaTemplateAdapter
from artagon_agent_gen.shell.templates._common import TemplateArtifact, TemplateCompileResult
from artagon_agent_gen.shell.templates._components import compile_components
from artagon_agent_gen.shell.templates._io import (
    check_template_artifacts,
    check_template_collisions,
    write_template_artifacts,
)
from artagon_agent_gen.shell.templates.commands import (
    DEFAULT_COMMAND_TARGETS,
    compile_command_templates,
)
from artagon_agent_gen.shell.templates.manifests import (
    MANIFEST_FORMAT_HARNESS,
    emit_plugin_manifests,
)
from artagon_agent_gen.shell.templates.marketplace import emit_marketplace_files
from artagon_agent_gen.shell.templates.rules import DEFAULT_RULE_TARGETS, compile_rule_templates

DRAFT_2020_12_URI: Final[str] = "https://json-schema.org/draft/2020-12/schema"


class PluginSchemaScope(StrEnum):
    """Typed Draft 2020-12 JSON Schema scopes for plugin/template specifications."""

    BUNDLE = "bundle"
    MANIFEST = "manifest"
    COMMANDS = "commands"
    RULES = "rules"
    MARKETPLACE = "marketplace"


def _harnesses_from_manifest(manifest: PluginManifestSpec) -> tuple[HarnessId, ...]:
    ordered: list[HarnessId] = []
    for fmt in manifest.resolved_formats():
        harness = MANIFEST_FORMAT_HARNESS[fmt]
        if harness not in ordered:
            ordered.append(harness)
    return tuple(ordered)


def _compile_bundle_hooks(
    bundle: PluginBundle,
    *,
    hook_targets: Iterable[HarnessId] | None,
    manifest_harnesses: tuple[HarnessId, ...],
    scope: ConfigScope,
    trust: OperatorTrustContext,
    bundle_digests: Mapping[KebabSlug, Sha256Hex] | None,
) -> tuple[list[TemplateArtifact], list[str], dict[HarnessId, SafeRelPath]]:
    if not bundle.hooks:
        return [], [], {}
    active_hook_set = set(ACTIVE_HOOK_TARGETS)
    selected: tuple[HarnessId, ...] = (
        tuple(dict.fromkeys(hook_targets))
        if hook_targets is not None
        else tuple(h for h in manifest_harnesses if h in active_hook_set)
    )
    if not selected:
        selected = (HarnessId.CLAUDE,)
    artifacts: list[TemplateArtifact] = []
    warnings: list[str] = []
    derived_hooks: dict[HarnessId, SafeRelPath] = {}
    owner = str(bundle.manifest.name)
    for harness in selected:
        hook_art = emit_hook_bundles_for_harness(
            bundle.hooks,
            harness=harness,
            scope=scope,
            trust=trust,
            bundle_digests=bundle_digests,
        )
        derived_hooks[harness] = hook_art.rel_path
        artifacts.append(
            TemplateArtifact(
                artifact=hook_art.artifact,
                sha256=hook_art.sha256,
                surface="hooks",
                owner=owner,
                harness=harness,
            )
        )
        for warn in hook_art.warnings:
            tagged = f"{harness.value}: {warn}"
            if tagged not in warnings:
                warnings.append(tagged)
    return artifacts, warnings, derived_hooks


def _compile_bundle_commands_and_rules(
    bundle: PluginBundle,
    *,
    command_targets: Iterable[HarnessId] | None,
    rule_targets: Iterable[HarnessId] | None,
    manifest_harnesses: tuple[HarnessId, ...],
    templates: TemplatePort,
) -> tuple[list[TemplateArtifact], list[str]]:
    artifacts: list[TemplateArtifact] = []
    warnings: list[str] = []
    if bundle.commands:
        cmd_defaults = (
            tuple(h for h in manifest_harnesses if h in DEFAULT_COMMAND_TARGETS)
            or DEFAULT_COMMAND_TARGETS
        )
        cmd_res = compile_command_templates(
            bundle.commands,
            targets=command_targets,
            default_targets=cmd_defaults,
            templates=templates,
        )
        artifacts.extend(cmd_res.artifacts)
        warnings.extend(cmd_res.warnings)
    if bundle.rules:
        rule_defaults = (
            tuple(h for h in manifest_harnesses if h in DEFAULT_RULE_TARGETS)
            or DEFAULT_RULE_TARGETS
        )
        rule_res = compile_rule_templates(
            bundle.rules,
            targets=rule_targets,
            default_targets=rule_defaults,
            owner=str(bundle.manifest.name),
            templates=templates,
        )
        artifacts.extend(rule_res.artifacts)
        warnings.extend(rule_res.warnings)
    return artifacts, warnings


def compile_plugin_bundle(
    bundle: PluginBundle,
    *,
    command_targets: Iterable[HarnessId] | None = None,
    rule_targets: Iterable[HarnessId] | None = None,
    hook_targets: Iterable[HarnessId] | None = None,
    scope: ConfigScope | None = None,
    trust: OperatorTrustContext | None = None,
    bundle_digests: Mapping[KebabSlug, Sha256Hex] | None = None,
    templates: TemplatePort | None = None,
) -> TemplateCompileResult:
    """Compile manifests, commands, rules, trust-gated hooks, and marketplaces deterministically."""
    eff_templates: TemplatePort = StrictJinjaTemplateAdapter() if templates is None else templates
    eff_scope: ConfigScope = ProjectScope(kind="project") if scope is None else scope
    eff_trust = OperatorTrustContext() if trust is None else trust
    manifest_harnesses = _harnesses_from_manifest(bundle.manifest)

    hook_arts, hook_warns, derived_hooks = _compile_bundle_hooks(
        bundle,
        hook_targets=hook_targets,
        manifest_harnesses=manifest_harnesses,
        scope=eff_scope,
        trust=eff_trust,
        bundle_digests=bundle_digests,
    )
    all_artifacts: list[TemplateArtifact] = list(hook_arts)
    all_warnings: list[str] = list(hook_warns)
    manifests = emit_plugin_manifests(
        bundle.manifest,
        derived_hooks=derived_hooks if derived_hooks else None,
    )
    cr_arts, cr_warns = _compile_bundle_commands_and_rules(
        bundle,
        command_targets=command_targets,
        rule_targets=rule_targets,
        manifest_harnesses=manifest_harnesses,
        templates=eff_templates,
    )
    all_artifacts.extend(cr_arts)
    all_warnings.extend(cr_warns)
    if bundle.marketplace is not None:
        all_artifacts.extend(emit_marketplace_files(bundle.marketplace))

    components = compile_components(bundle, eff_scope, eff_trust, eff_templates, manifests)
    all_artifacts.extend(components.artifacts)
    all_warnings.extend(components.warnings)
    check_template_collisions(all_artifacts)
    ordered = tuple(sorted(all_artifacts, key=lambda item: str(item.rel_path)))
    return TemplateCompileResult(artifacts=ordered, warnings=tuple(all_warnings))


def write_plugin_bundle(
    result: TemplateCompileResult,
    root: ConfinedRoot,
    fs: FilesystemPort,
) -> WriteReport:
    """Atomically write compiled plugin/template artifacts via FilesystemPort CAS."""
    return write_template_artifacts(result.artifacts, root, fs)


def check_plugin_bundle(
    result: TemplateCompileResult,
    root: ConfinedRoot,
    fs: FilesystemPort,
) -> DriftReport:
    """Strictly read-only drift verification for compiled plugin/template artifacts."""
    return check_template_artifacts(result.artifacts, root, fs)


def export_plugin_schema(
    scope: PluginSchemaScope = PluginSchemaScope.BUNDLE,
) -> dict[str, object]:
    """Export deterministic Draft 2020-12 JSON Schema for plugin/template domain specs."""
    match scope:
        case PluginSchemaScope.BUNDLE:
            schema = TypeAdapter(PluginBundle).json_schema(mode="validation", by_alias=True)
            title = "ArtagonPluginBundleV2"
        case PluginSchemaScope.MANIFEST:
            schema = TypeAdapter(PluginManifestSpec).json_schema(mode="validation", by_alias=True)
            title = "ArtagonPluginManifestSpecV2"
        case PluginSchemaScope.COMMANDS:
            schema = TypeAdapter(CommandBundle).json_schema(mode="validation", by_alias=True)
            title = "ArtagonCommandBundleV1"
        case PluginSchemaScope.RULES:
            schema = TypeAdapter(RuleBundle).json_schema(mode="validation", by_alias=True)
            title = "ArtagonRuleBundleV1"
        case PluginSchemaScope.MARKETPLACE:
            schema = TypeAdapter(MarketplaceSpec).json_schema(mode="validation", by_alias=True)
            title = "ArtagonMarketplaceSpecV2"
        case _:
            assert_never(scope)
    return {
        "$schema": DRAFT_2020_12_URI,
        "title": title,
        **schema,
    }


def render_plugin_schema(scope: PluginSchemaScope = PluginSchemaScope.BUNDLE) -> str:
    """Serialize deterministic LF-only Draft 2020-12 JSON Schema text for plugins."""
    return json.dumps(export_plugin_schema(scope), indent=2, sort_keys=True) + "\n"


__all__ = [
    "DRAFT_2020_12_URI",
    "PluginSchemaScope",
    "check_plugin_bundle",
    "compile_plugin_bundle",
    "export_plugin_schema",
    "render_plugin_schema",
    "write_plugin_bundle",
]
