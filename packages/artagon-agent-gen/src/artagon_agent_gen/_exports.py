"""Lazy PEP 562 export registry for the artagon-agent-gen public library facade."""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType
from typing import Final

_EXPORT_GROUPS: Final[Mapping[str, str]] = MappingProxyType(
    {
        "domain.base": "ExactInt FiniteFloat FrozenBase FrozenModel",
        "domain.collections": "JsonValue PersistentMap PersistentSet pmap_empty pmap_from pmap_merge pmap_set pset_empty pset_from",
        "domain.errors": "BatchResult DomainError Err ExitCode FatalInvariantError Ok ReasonCode Result",
        "domain.harnesses": "ACTIVE_AGENT_TARGETS ACTIVE_HOOK_TARGETS ACTIVE_MCP_TARGETS ALL_HARNESS_IDS HARNESS_REGISTRY AgentTargetId HarnessId HarnessProfile McpTargetId VersionPin get_harness_profile list_all_harnesses list_harnesses_by_surface parse_harness_id parse_mcp_target_id",
        "domain.config": "AdditiveJsonObject AdminScope CliJsonScope ConfigPlan ConfigScope DriftEntry DriftKind DriftReport MergeStrategy OwnedReplace OwnedTomlTables PlannedFile PluginStagedScope ProjectScope ReadDestination RefuseOverwrite UserScope WritableScope WriteDestination",
        "domain.agents": "AccessPolicy AgentBuilder AgentBundle AgentOverrides AgentTemplate Capabilities CapabilitySet FullWritePolicy ManifestSyncConfig MarkdownRoleBody ReadOnlyPolicy RestrictedWritePolicy RoleBody RoleSection StructuredRoleBody TemplateRoleBody ToolCapability agent agent_bundle project_capabilities",
        "domain.mcp": "McpAccessMode McpBundleSpec McpPolicyPreset McpPolicySpec McpServerSpec McpTimeouts McpToolFilter McpToolGroupsCatalog SseMcpServer StdioMcpServer StreamableHttpMcpServer resolve_mcp_permissions",
        "domain.hooks": "HookBundle HookEventRef HookHandler HookRule OperatorTrustContext project_hooks",
        "domain.security": "EnvRefValue LiteralSecretValue McpSecretOrRef",
        "domain.skills": "ApmExportsManifest ApmLockfile ApmManifest OpenAiSkillSidecar SkillBundle SkillComplianceProfile SkillFrontmatterSpec SkillLicense SkillTemplate evaluate_skill_compliance",
        "domain.templates": "CommandTemplate MarketplaceSpec PluginBundle PluginManifestFormat PluginManifestSpec RuleActivation RuleTemplate",
        "ports": "ArtifactEmitter ConfigMergeEmitter ConfinedRoot EnvPort ExistingFileSnapshot FilesystemPort GeneratedArtifact GitPort TemplatePort WriteEntry WriteReport",
    }
)

LAZY_EXPORTS: Final[Mapping[str, str]] = MappingProxyType(
    {
        symbol: f"artagon_agent_gen.{submod}"
        for submod, names in _EXPORT_GROUPS.items()
        for symbol in names.split()
    }
)
