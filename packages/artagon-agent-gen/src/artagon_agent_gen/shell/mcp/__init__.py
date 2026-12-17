"""Per-provider v2 MCP ConfigMergeEmitters and pure FCIS orchestration pipeline."""

from __future__ import annotations

from artagon_agent_gen.shell.mcp._ext_registry import (
    ALL_MCP_PROVIDERS,
    EXTENDED_ONLY_MCP_PROVIDERS,
    AnyMcpProviderId,
    ExtendedOnlyMcpProviderId,
    get_extended_mcp_emitter,
    parse_extended_mcp_provider,
)
from artagon_agent_gen.shell.mcp._helpers import (
    SNIPPET_MCP_PROVIDERS,
    McpSchemaScope,
    export_mcp_schema,
    export_mcp_schema_dict,
    parse_preset_token,
    parse_provider_tokens,
    policy_rel_path_for_scope,
    resolve_scope_and_root,
    scan_project_home_path_leaks,
)
from artagon_agent_gen.shell.mcp._shared import McpEmitSpec, McpProviderEmitter
from artagon_agent_gen.shell.mcp.agy import (
    AntigravityMcpEmitter,
    render_agy_permission_snippet,
    render_agy_permission_snippet_data,
)
from artagon_agent_gen.shell.mcp.antigravity_ide import (
    AntigravityIdeMcpEmitter,
    render_antigravity_ide_permission_snippet,
)
from artagon_agent_gen.shell.mcp.claude import ClaudeMcpEmitter, merge_claude_settings_doc
from artagon_agent_gen.shell.mcp.codex import CodexMcpEmitter, build_codex_tools_map
from artagon_agent_gen.shell.mcp.copilot import (
    CopilotMcpEmitter,
    render_copilot_permission_snippet,
)
from artagon_agent_gen.shell.mcp.cursor import CursorMcpEmitter
from artagon_agent_gen.shell.mcp.gemini import GeminiMcpEmitter
from artagon_agent_gen.shell.mcp.grok import GrokMcpEmitter, render_grok_permission_snippet
from artagon_agent_gen.shell.mcp.kimi import KimiMcpEmitter, render_kimi_permission_snippet
from artagon_agent_gen.shell.mcp.opencode import OpenCodeMcpEmitter
from artagon_agent_gen.shell.mcp.pipeline import (
    McpCheckOutcome,
    McpInitOutcome,
    McpPermissionsOutcome,
    McpPlanOutcome,
    McpSyncOutcome,
    check_mcp,
    get_mcp_emitter,
    init_mcp_policy,
    plan_mcp_sync,
    print_mcp_permissions,
    resolve_effective_bundle_scope,
    sync_mcp,
)
from artagon_agent_gen.shell.mcp.qwen import QwenMcpEmitter
from artagon_agent_gen.shell.mcp.windsurf import WindsurfMcpEmitter

__all__ = [
    "ALL_MCP_PROVIDERS",
    "EXTENDED_ONLY_MCP_PROVIDERS",
    "SNIPPET_MCP_PROVIDERS",
    "AntigravityIdeMcpEmitter",
    "AntigravityMcpEmitter",
    "AnyMcpProviderId",
    "ClaudeMcpEmitter",
    "CodexMcpEmitter",
    "CopilotMcpEmitter",
    "CursorMcpEmitter",
    "ExtendedOnlyMcpProviderId",
    "GeminiMcpEmitter",
    "GrokMcpEmitter",
    "KimiMcpEmitter",
    "McpCheckOutcome",
    "McpEmitSpec",
    "McpInitOutcome",
    "McpPermissionsOutcome",
    "McpPlanOutcome",
    "McpProviderEmitter",
    "McpSchemaScope",
    "McpSyncOutcome",
    "OpenCodeMcpEmitter",
    "QwenMcpEmitter",
    "WindsurfMcpEmitter",
    "build_codex_tools_map",
    "check_mcp",
    "export_mcp_schema",
    "export_mcp_schema_dict",
    "get_extended_mcp_emitter",
    "get_mcp_emitter",
    "init_mcp_policy",
    "merge_claude_settings_doc",
    "parse_extended_mcp_provider",
    "parse_preset_token",
    "parse_provider_tokens",
    "plan_mcp_sync",
    "policy_rel_path_for_scope",
    "print_mcp_permissions",
    "render_agy_permission_snippet",
    "render_agy_permission_snippet_data",
    "render_antigravity_ide_permission_snippet",
    "render_copilot_permission_snippet",
    "render_grok_permission_snippet",
    "render_kimi_permission_snippet",
    "resolve_effective_bundle_scope",
    "resolve_scope_and_root",
    "scan_project_home_path_leaks",
    "sync_mcp",
]
