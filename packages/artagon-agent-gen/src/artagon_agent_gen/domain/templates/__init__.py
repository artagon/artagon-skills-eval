"""Pure domain templates for commands, rules, plugin manifests, marketplaces, and bundles."""

from __future__ import annotations

from artagon_agent_gen.domain.templates._types import (
    DOT_SLASH_SCHEMA_PATTERN,
    SEMVER_RE,
    SEMVER_SCHEMA_PATTERN,
    DotSlashRelPath,
    SemVerStr,
)
from artagon_agent_gen.domain.templates.bundle import (
    PluginBundle,
    project_plugin_hooks,
)
from artagon_agent_gen.domain.templates.commands import (
    CommandBundle,
    CommandTemplate,
    validate_command_for_harness,
)
from artagon_agent_gen.domain.templates.marketplace import (
    GitHubMarketplaceSource,
    HttpsMarketplaceSource,
    LocalRelativeSource,
    MarketplaceAuthPolicy,
    MarketplaceInstallationPolicy,
    MarketplacePluginEntry,
    MarketplaceSource,
    MarketplaceSpec,
)
from artagon_agent_gen.domain.templates.plugins import (
    DEFAULT_PLUGIN_MANIFEST_FORMATS,
    MANIFEST_DESCRIPTORS,
    MANIFEST_FORMAT_PATHS,
    CodexPluginInterface,
    GeminiExtensionSetting,
    ManifestFormatDescriptor,
    ManifestOverride,
    PluginAuthor,
    PluginManifestFormat,
    PluginManifestSpec,
)
from artagon_agent_gen.domain.templates.rules import (
    ANTIGRAVITY_MAX_RULE_BYTES,
    AlwaysApplyRule,
    GlobScopedRule,
    ManualRule,
    ProjectedRule,
    RuleActivation,
    RuleBundle,
    RuleTemplate,
    project_rule_for_harness,
)

__all__ = [
    "ANTIGRAVITY_MAX_RULE_BYTES",
    "DEFAULT_PLUGIN_MANIFEST_FORMATS",
    "DOT_SLASH_SCHEMA_PATTERN",
    "MANIFEST_DESCRIPTORS",
    "MANIFEST_FORMAT_PATHS",
    "SEMVER_RE",
    "SEMVER_SCHEMA_PATTERN",
    "AlwaysApplyRule",
    "CodexPluginInterface",
    "CommandBundle",
    "CommandTemplate",
    "DotSlashRelPath",
    "GeminiExtensionSetting",
    "GitHubMarketplaceSource",
    "GlobScopedRule",
    "HttpsMarketplaceSource",
    "LocalRelativeSource",
    "ManifestFormatDescriptor",
    "ManifestOverride",
    "ManualRule",
    "MarketplaceAuthPolicy",
    "MarketplaceInstallationPolicy",
    "MarketplacePluginEntry",
    "MarketplaceSource",
    "MarketplaceSpec",
    "PluginAuthor",
    "PluginBundle",
    "PluginManifestFormat",
    "PluginManifestSpec",
    "ProjectedRule",
    "RuleActivation",
    "RuleBundle",
    "RuleTemplate",
    "SemVerStr",
    "project_plugin_hooks",
    "project_rule_for_harness",
    "validate_command_for_harness",
]
