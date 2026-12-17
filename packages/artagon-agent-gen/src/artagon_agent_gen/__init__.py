"""Minimal lazy PEP 562 v2.1 public library facade for artagon-agent-gen (zero eager heavy imports)."""

from __future__ import annotations

import importlib
from typing import TYPE_CHECKING, Final, cast

from artagon_agent_gen._exports import LAZY_EXPORTS as _LAZY_EXPORTS

__version__: Final[str] = "2.1.0"

if TYPE_CHECKING:
    from artagon_agent_gen.domain.agents import (
        AccessPolicy,
        AgentBundle,
        AgentOverrides,
        AgentTemplate,
        Capabilities,
        CapabilitySet,
        FullWritePolicy,
        ManifestSyncConfig,
        MarkdownRoleBody,
        ReadOnlyPolicy,
        RestrictedWritePolicy,
        RoleBody,
        RoleSection,
        StructuredRoleBody,
        TemplateRoleBody,
        ToolCapability,
        project_capabilities,
    )
    from artagon_agent_gen.domain.agents.builder import AgentBuilder, agent, agent_bundle
    from artagon_agent_gen.domain.base import ExactInt, FiniteFloat, FrozenBase, FrozenModel
    from artagon_agent_gen.domain.collections import (
        JsonValue,
        PersistentMap,
        PersistentSet,
        pmap_empty,
        pmap_from,
        pmap_merge,
        pmap_set,
        pset_empty,
        pset_from,
    )
    from artagon_agent_gen.domain.config import (
        AdditiveJsonObject,
        AdminScope,
        CliJsonScope,
        ConfigScope,
        MergeStrategy,
        OwnedReplace,
        OwnedTomlTables,
        PluginStagedScope,
        ProjectScope,
        ReadDestination,
        RefuseOverwrite,
        UserScope,
        WritableScope,
        WriteDestination,
    )
    from artagon_agent_gen.domain.config.drift import DriftEntry, DriftKind, DriftReport
    from artagon_agent_gen.domain.config.plan import ConfigPlan, PlannedFile
    from artagon_agent_gen.domain.errors import (
        BatchResult,
        DomainError,
        Err,
        ExitCode,
        FatalInvariantError,
        Ok,
        ReasonCode,
        Result,
    )
    from artagon_agent_gen.domain.harnesses import (
        ACTIVE_AGENT_TARGETS,
        ACTIVE_HOOK_TARGETS,
        ACTIVE_MCP_TARGETS,
        ALL_HARNESS_IDS,
        HARNESS_REGISTRY,
        AgentTargetId,
        HarnessId,
        McpTargetId,
        get_harness_profile,
        list_all_harnesses,
        list_harnesses_by_surface,
        parse_harness_id,
        parse_mcp_target_id,
    )
    from artagon_agent_gen.domain.harnesses.profile import HarnessProfile, VersionPin
    from artagon_agent_gen.domain.hooks import (
        HookBundle,
        HookEventRef,
        HookHandler,
        HookRule,
        OperatorTrustContext,
        project_hooks,
    )
    from artagon_agent_gen.domain.mcp import (
        McpBundleSpec,
        McpServerSpec,
        McpTimeouts,
        McpToolFilter,
        McpToolGroupsCatalog,
        SseMcpServer,
        StdioMcpServer,
        StreamableHttpMcpServer,
        resolve_mcp_permissions,
    )
    from artagon_agent_gen.domain.mcp.policy import McpAccessMode, McpPolicyPreset, McpPolicySpec
    from artagon_agent_gen.domain.security import EnvRefValue, LiteralSecretValue, McpSecretOrRef
    from artagon_agent_gen.domain.skills.apm import ApmExportsManifest, ApmLockfile, ApmManifest
    from artagon_agent_gen.domain.skills.diagnostics import SkillComplianceProfile
    from artagon_agent_gen.domain.skills.frontmatter import SkillFrontmatterSpec
    from artagon_agent_gen.domain.skills.names import SkillLicense
    from artagon_agent_gen.domain.skills.scanner import evaluate_skill_compliance
    from artagon_agent_gen.domain.skills.sidecar import OpenAiSkillSidecar
    from artagon_agent_gen.domain.skills.template import SkillBundle, SkillTemplate
    from artagon_agent_gen.domain.templates.bundle import PluginBundle
    from artagon_agent_gen.domain.templates.commands import CommandTemplate
    from artagon_agent_gen.domain.templates.marketplace import MarketplaceSpec
    from artagon_agent_gen.domain.templates.plugins import PluginManifestFormat, PluginManifestSpec
    from artagon_agent_gen.domain.templates.rules import RuleActivation, RuleTemplate
    from artagon_agent_gen.ports import (
        ConfinedRoot,
        EnvPort,
        ExistingFileSnapshot,
        FilesystemPort,
        GitPort,
        TemplatePort,
        WriteEntry,
        WriteReport,
    )
    from artagon_agent_gen.ports.emitter import (
        ArtifactEmitter,
        ConfigMergeEmitter,
        GeneratedArtifact,
    )

__all__ = [
    "ACTIVE_AGENT_TARGETS",
    "ACTIVE_HOOK_TARGETS",
    "ACTIVE_MCP_TARGETS",
    "ALL_HARNESS_IDS",
    "HARNESS_REGISTRY",
    "AccessPolicy",
    "AdditiveJsonObject",
    "AdminScope",
    "AgentBuilder",
    "AgentBundle",
    "AgentOverrides",
    "AgentTargetId",
    "AgentTemplate",
    "ApmExportsManifest",
    "ApmLockfile",
    "ApmManifest",
    "ArtifactEmitter",
    "BatchResult",
    "Capabilities",
    "CapabilitySet",
    "CliJsonScope",
    "CommandTemplate",
    "ConfigMergeEmitter",
    "ConfigPlan",
    "ConfigScope",
    "ConfinedRoot",
    "DomainError",
    "DriftEntry",
    "DriftKind",
    "DriftReport",
    "EnvPort",
    "EnvRefValue",
    "Err",
    "ExactInt",
    "ExistingFileSnapshot",
    "ExitCode",
    "FatalInvariantError",
    "FilesystemPort",
    "FiniteFloat",
    "FrozenBase",
    "FrozenModel",
    "FullWritePolicy",
    "GeneratedArtifact",
    "GitPort",
    "HarnessId",
    "HarnessProfile",
    "HookBundle",
    "HookEventRef",
    "HookHandler",
    "HookRule",
    "JsonValue",
    "LiteralSecretValue",
    "ManifestSyncConfig",
    "MarkdownRoleBody",
    "MarketplaceSpec",
    "McpAccessMode",
    "McpBundleSpec",
    "McpPolicyPreset",
    "McpPolicySpec",
    "McpSecretOrRef",
    "McpServerSpec",
    "McpTargetId",
    "McpTimeouts",
    "McpToolFilter",
    "McpToolGroupsCatalog",
    "MergeStrategy",
    "Ok",
    "OpenAiSkillSidecar",
    "OperatorTrustContext",
    "OwnedReplace",
    "OwnedTomlTables",
    "PersistentMap",
    "PersistentSet",
    "PlannedFile",
    "PluginBundle",
    "PluginManifestFormat",
    "PluginManifestSpec",
    "PluginStagedScope",
    "ProjectScope",
    "ReadDestination",
    "ReadOnlyPolicy",
    "ReasonCode",
    "RefuseOverwrite",
    "RestrictedWritePolicy",
    "Result",
    "RoleBody",
    "RoleSection",
    "RuleActivation",
    "RuleTemplate",
    "SkillBundle",
    "SkillComplianceProfile",
    "SkillFrontmatterSpec",
    "SkillLicense",
    "SkillTemplate",
    "SseMcpServer",
    "StdioMcpServer",
    "StreamableHttpMcpServer",
    "StructuredRoleBody",
    "TemplatePort",
    "TemplateRoleBody",
    "ToolCapability",
    "UserScope",
    "VersionPin",
    "WritableScope",
    "WriteDestination",
    "WriteEntry",
    "WriteReport",
    "__version__",
    "agent",
    "agent_bundle",
    "evaluate_skill_compliance",
    "get_harness_profile",
    "list_all_harnesses",
    "list_harnesses_by_surface",
    "parse_harness_id",
    "parse_mcp_target_id",
    "pmap_empty",
    "pmap_from",
    "pmap_merge",
    "pmap_set",
    "project_capabilities",
    "project_hooks",
    "pset_empty",
    "pset_from",
    "resolve_mcp_permissions",
]


def __getattr__(name: str) -> object:
    """Resolve v2.1 domain and ports public symbols lazily without eager heavy imports."""
    module_name = _LAZY_EXPORTS.get(name)
    if module_name is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module = importlib.import_module(module_name)
    value = cast("object", getattr(module, name))
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))
