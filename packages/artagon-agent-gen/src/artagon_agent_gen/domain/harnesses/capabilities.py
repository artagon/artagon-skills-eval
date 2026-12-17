"""Frozen capability ADTs and discriminated MCP union for HarnessProfile."""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import AfterValidator, BeforeValidator, Field, StrictBool, StrictInt

from artagon_agent_gen.domain.base import FrozenModel, _reject_bool
from artagon_agent_gen.domain.collections import SortedUniqueStrTuple
from artagon_agent_gen.domain.harnesses._caps_hooks import (
    CopilotHookHandlerKind,
    HookCapabilities,
    HookFailPolicy,
    HookHandlerKind,
    JsonGroupedHookCaps,
    JsonNamedGroupsHookCaps,
    JsonVersionedHookCaps,
    PluginSdkHookCaps,
    TomlArrayHookCaps,
    UnsupportedHookCaps,
)
from artagon_agent_gen.domain.primitives import PositiveInt, SafeRelPath

type ProvenanceKind = Literal[
    "official",
    "derived",
    "source_derived",
    "docs_snapshot",
    "unpinned",
]
type ArtifactSurface = Literal[
    "skills",
    "agents",
    "commands",
    "rules",
    "hooks",
    "mcp",
    "plugins",
    "settings",
]
type McpWireCompatMode = Literal["url", "serverUrl", "httpUrl"]
type McpTransportKind = Literal["stdio", "http", "sse", "websocket"]
type McpPermissionSurface = Literal[
    "native_file",
    "cli_flags_snippet",
    "toml_snippet",
    "tool_filter_snippet",
    "inline_profile",
    "none",
]


def _sort_unique_surfaces(
    values: tuple[ArtifactSurface, ...],
) -> tuple[ArtifactSurface, ...]:
    seen: dict[ArtifactSurface, None] = {v: None for v in sorted(values)}
    return tuple(seen)


class SkillCapabilities(FrozenModel):
    """Per-harness skill frontmatter, sidecar, and upload/listing capability constraints."""

    frontmatter_profile: Literal[
        "spec_6key",
        "claude_19key",
        "copilot_ext",
        "kimi_ext",
        "open_min",
    ]
    closed_frontmatter: StrictBool
    sidecar_rel_path: SafeRelPath | None = None
    supports_flat_md: StrictBool = False
    listing_char_cap: PositiveInt | None = None
    listing_ctx_percent: (
        Annotated[StrictInt, BeforeValidator(_reject_bool), Field(ge=1, le=100)] | None
    ) = None
    api_upload_bytes_cap: PositiveInt | None = None
    api_max_files_cap: PositiveInt | None = None
    reserved_name_substrings: SortedUniqueStrTuple = ()
    collides_with_claude_skills_dir: StrictBool = False


class AgentCapabilities(FrozenModel):
    """Per-harness custom agent format, tool enforcement, sandbox, and size constraints."""

    format: Literal["md_yaml", "toml", "json", "plain_md", "unsupported"]
    tool_enforcement: Literal["native", "approximate", "prompt_only", "none"]
    sandbox_modes: SortedUniqueStrTuple = ()
    approval_policies: SortedUniqueStrTuple = ()
    effort_levels: SortedUniqueStrTuple = ()
    effort_in_model_id: StrictBool = False
    supports_edits_only_mode: StrictBool = True
    supports_subagent_sandbox_inherit: StrictBool = False
    body_char_cap: PositiveInt | None = None
    max_bytes_cap: PositiveInt | None = None
    plugin_forbidden_fields: SortedUniqueStrTuple = ()
    plugin_exact_keys: SortedUniqueStrTuple | None = None


class CommandCapabilities(FrozenModel):
    """Per-harness slash-command / reusable prompt capability profile."""

    supported: StrictBool
    format: Literal["md_yaml", "toml", "skill_backed", "unsupported"]
    supports_arguments: StrictBool = False
    supports_allowed_tools: StrictBool = False
    supports_disable_model_invocation: StrictBool = False


class RuleCapabilities(FrozenModel):
    """Per-harness rules and instruction file capability profile."""

    supported: StrictBool
    format: Literal["md", "md_yaml", "mdc", "rules_dsl", "unsupported"]
    instruction_filenames: SortedUniqueStrTuple = ()
    max_file_bytes: PositiveInt | None = None
    aggregate_token_budget: PositiveInt | None = None
    supports_path_scoping: StrictBool = False
    supported_in_plugins: StrictBool = False


class JsonMcpCaps(FrozenModel):
    """JSON/JSONC MCP server configuration capabilities."""

    kind: Literal["json", "jsonc"]
    top_key: Literal["mcpServers", "mcp", "servers"] = "mcpServers"
    transports: tuple[McpTransportKind, ...] = Field(min_length=1)
    remote_url_key: McpWireCompatMode = "url"
    extension_remote_url_key: McpWireCompatMode | None = None
    permission_surface: McpPermissionSurface
    project_scope_supported: StrictBool = True
    max_tools_cap: PositiveInt | None = None
    supports_env_interpolation: StrictBool = False
    mutually_exclusive_tool_filters: StrictBool = False
    jsonc_refusal: StrictBool = False


class TomlMcpCaps(FrozenModel):
    """TOML `[mcp_servers.<name>]` capabilities (Codex, Grok)."""

    kind: Literal["toml"]
    table_prefix: Literal["mcp_servers"] = "mcp_servers"
    transports: tuple[McpTransportKind, ...] = Field(min_length=1)
    remote_url_key: Literal["url"] = "url"
    permission_surface: Literal["native_file", "toml_snippet"]
    project_scope_supported: StrictBool = True
    requires_bare_toml_server_keys: StrictBool = True
    forbids_scheme_prefixed_headers: StrictBool = True


class YamlInlineMcpCaps(FrozenModel):
    """Inline YAML `mcpServers` capabilities embedded in CAO agent profiles."""

    kind: Literal["yaml_inline"]
    top_key: Literal["mcpServers"] = "mcpServers"
    transports: tuple[McpTransportKind, ...] = ("stdio", "http", "sse")
    remote_url_key: Literal["url"] = "url"
    permission_surface: Literal["inline_profile"] = "inline_profile"
    requires_zero_secret_env_headers: Literal[True] = True
    max_headers: Annotated[Literal[32], BeforeValidator(_reject_bool)] = 32


class UnsupportedMcpCaps(FrozenModel):
    """Marker variant for harnesses without native MCP config surfaces."""

    kind: Literal["unsupported"]
    forbids_in_portable_bundle: StrictBool = False


type McpCapabilities = Annotated[
    JsonMcpCaps | TomlMcpCaps | YamlInlineMcpCaps | UnsupportedMcpCaps,
    Field(discriminator="kind"),
]


class PluginCapabilities(FrozenModel):
    """Per-harness plugin/extension manifest paths, root vars, and supported components."""

    supported: StrictBool
    manifest_paths: tuple[SafeRelPath, ...] = ()
    marketplace_path: SafeRelPath | None = None
    root_vars: SortedUniqueStrTuple = ()
    supported_components: Annotated[
        tuple[ArtifactSurface, ...],
        AfterValidator(_sort_unique_surfaces),
    ] = ()
    forbidden_agent_fields: SortedUniqueStrTuple = ()
    omits_schema_url: StrictBool = False


__all__ = [
    "AgentCapabilities",
    "ArtifactSurface",
    "CommandCapabilities",
    "CopilotHookHandlerKind",
    "HookCapabilities",
    "HookFailPolicy",
    "HookHandlerKind",
    "JsonGroupedHookCaps",
    "JsonMcpCaps",
    "JsonNamedGroupsHookCaps",
    "JsonVersionedHookCaps",
    "McpCapabilities",
    "McpPermissionSurface",
    "McpTransportKind",
    "McpWireCompatMode",
    "PluginCapabilities",
    "PluginSdkHookCaps",
    "ProvenanceKind",
    "RuleCapabilities",
    "SkillCapabilities",
    "TomlArrayHookCaps",
    "TomlMcpCaps",
    "UnsupportedHookCaps",
    "UnsupportedMcpCaps",
    "YamlInlineMcpCaps",
]
