"""Primary harness profiles: Claude Code and OpenAI Codex CLI."""

from __future__ import annotations

from artagon_agent_gen.domain.harnesses._hook_events import (
    CLAUDE_HOOK_EVENTS,
    CODEX_HOOK_EVENTS,
    admin_map,
    env_vars,
    path_templates,
    paths_map,
    rel_paths,
)
from artagon_agent_gen.domain.harnesses.capabilities import (
    AgentCapabilities,
    CommandCapabilities,
    JsonGroupedHookCaps,
    JsonMcpCaps,
    PluginCapabilities,
    RuleCapabilities,
    SkillCapabilities,
    TomlMcpCaps,
)
from artagon_agent_gen.domain.harnesses.ids import HarnessId
from artagon_agent_gen.domain.harnesses.profile import HarnessProfile, ScopePaths, VersionPin
from artagon_agent_gen.domain.primitives import RawSafeRelPath

_CC_ENV = env_vars("CLAUDE_CONFIG_DIR")
_CC_SETTINGS_PROJ = rel_paths(".claude/settings.json", ".claude/settings.local.json")
_CC_SETTINGS_USER = path_templates("~/.claude/settings.json")
_CC_FORBIDDEN_AGENT_FIELDS = ("hooks", "initialPrompt", "mcpServers", "permissionMode")
_CC_SANDBOX = ("acceptEdits", "auto", "bypassPermissions", "default", "dontAsk", "manual", "plan")

CLAUDE_PROFILE = HarnessProfile(
    harness_id=HarnessId.CLAUDE,
    display_name="Claude Code",
    version_pin=VersionPin(
        schema_baseline_version="2.1.207",
        runtime_verified_version="2.1.329",
        pinned_date="2026-11-20",
        provenance="derived",
        vendored_schema_ids=(
            "claude/agent-frontmatter.derived.schema.json",
            "claude/command-frontmatter.derived.schema.json",
            "claude/hooks.derived.schema.json",
            "claude/mcp-config.derived.schema.json",
            "claude/plugin-manifest.official-ref.schema.json",
            "claude/skill-frontmatter.derived.schema.json",
        ),
        mcp_wire_compat="url",
    ),
    paths=paths_map(
        {
            "skills": ScopePaths(
                project=rel_paths(".claude/skills"),
                user=path_templates("~/.claude/skills", "${CLAUDE_CONFIG_DIR}/skills"),
                env_overrides=_CC_ENV,
                walks_to_repo_root=True,
            ),
            "agents": ScopePaths(
                project=rel_paths(".claude/agents"),
                user=path_templates("~/.claude/agents", "${CLAUDE_CONFIG_DIR}/agents"),
                env_overrides=_CC_ENV,
            ),
            "commands": ScopePaths(
                project=rel_paths(".claude/commands"),
                user=path_templates("~/.claude/commands", "${CLAUDE_CONFIG_DIR}/commands"),
                env_overrides=_CC_ENV,
            ),
            "rules": ScopePaths(
                project=rel_paths("CLAUDE.md", ".claude/rules"),
                user=path_templates("~/.claude/CLAUDE.md", "~/.claude/rules"),
                env_overrides=_CC_ENV,
            ),
            "hooks": ScopePaths(
                project=_CC_SETTINGS_PROJ,
                user=_CC_SETTINGS_USER,
                env_overrides=_CC_ENV,
                trust_gated_project=True,
            ),
            "mcp": ScopePaths(
                project=rel_paths(".mcp.json"),
                user=path_templates("~/.claude.json"),
                env_overrides=env_vars(
                    "CLAUDE_CONFIG_DIR", "SYNC_MCP_CLAUDE_GLOBAL", "SYNC_MCP_CLAUDE_USER_SETTINGS"
                ),
                trust_gated_project=True,
                is_secret_bearing=True,
            ),
            "plugins": ScopePaths(
                project=rel_paths(".claude-plugin/plugin.json"),
                user=path_templates("~/.claude/plugins"),
                env_overrides=_CC_ENV,
            ),
            "settings": ScopePaths(
                project=_CC_SETTINGS_PROJ,
                user=_CC_SETTINGS_USER,
                admin=admin_map(
                    {
                        "darwin": (
                            "/Library/Application Support/ClaudeCode/managed-settings.json",
                        ),
                        "linux": ("/etc/claude-code/managed-settings.json",),
                        "windows": (r"C:\Program Files\ClaudeCode\managed-settings.json",),
                    }
                ),
                env_overrides=_CC_ENV,
                trust_gated_project=True,
            ),
        }
    ),
    skills=SkillCapabilities(
        frontmatter_profile="claude_19key",
        closed_frontmatter=True,
        listing_char_cap=1536,
        api_upload_bytes_cap=31_457_280,
        reserved_name_substrings=("anthropic", "claude"),
    ),
    agents=AgentCapabilities(
        format="md_yaml",
        tool_enforcement="native",
        sandbox_modes=_CC_SANDBOX,
        effort_levels=("high", "low", "max", "medium", "xhigh"),
        plugin_forbidden_fields=_CC_FORBIDDEN_AGENT_FIELDS,
    ),
    commands=CommandCapabilities(
        supported=True,
        format="md_yaml",
        supports_arguments=True,
        supports_allowed_tools=True,
        supports_disable_model_invocation=True,
    ),
    rules=RuleCapabilities(
        supported=True,
        format="md_yaml",
        instruction_filenames=("CLAUDE.md",),
        supports_path_scoping=True,
        supported_in_plugins=False,
    ),
    hooks=JsonGroupedHookCaps(
        kind="json_grouped",
        events=CLAUDE_HOOK_EVENTS,
        handler_types=("command", "http", "mcp_tool", "prompt", "agent"),
        stable_handler_types=("command", "http", "mcp_tool", "prompt", "agent"),
        fail_policy="fail_open_unless_exit_2",
        supports_ask_verdict=True,
        forbids_user_config_in_shell=True,
    ),
    mcp=JsonMcpCaps(
        kind="json",
        top_key="mcpServers",
        transports=("stdio", "http", "sse", "websocket"),
        remote_url_key="url",
        permission_surface="native_file",
        project_scope_supported=True,
        supports_env_interpolation=True,
    ),
    plugins=PluginCapabilities(
        supported=True,
        manifest_paths=rel_paths(".claude-plugin/plugin.json"),
        marketplace_path=RawSafeRelPath(".claude-plugin/marketplace.json"),
        root_vars=("CLAUDE_PLUGIN_DATA", "CLAUDE_PLUGIN_ROOT"),
        supported_components=("agents", "commands", "hooks", "mcp", "settings", "skills"),
        forbidden_agent_fields=("hooks", "initialPrompt", "mcpServers", "permissionMode"),
    ),
)

_CODEX_ENV = env_vars("CODEX_HOME")
_CODEX_ADMIN = admin_map({"linux": ("/etc/codex/config.toml", "/etc/codex/requirements.toml")})
_CODEX_CFG_PROJ = rel_paths(".codex/config.toml")
_CODEX_CFG_USER = path_templates("~/.codex/config.toml", "${CODEX_HOME}/config.toml")
_CODEX_MANIFESTS = rel_paths("plugin.json", ".codex-plugin/plugin.json")

CODEX_PROFILE = HarnessProfile(
    harness_id=HarnessId.CODEX,
    display_name="OpenAI Codex CLI",
    version_pin=VersionPin(
        schema_baseline_version="0.144.3",
        runtime_verified_version="0.172.0",
        pinned_date="2026-11-20",
        provenance="derived",
        vendored_schema_ids=(
            "codex/custom-agent-toml.derived.schema.json",
            "codex/hooks.derived.schema.json",
            "codex/mcp-config-toml.derived.schema.json",
            "codex/openai-skill-metadata.derived.schema.json",
            "codex/plugin-manifest.derived.schema.json",
            "codex/skill-frontmatter.derived.schema.json",
        ),
        mcp_wire_compat="url",
    ),
    paths=paths_map(
        {
            "skills": ScopePaths(
                project=rel_paths(".agents/skills"),
                user=path_templates("~/.agents/skills", "${AGENTS_HOME}/skills"),
                legacy_user=path_templates("~/.codex/skills", "${CODEX_HOME}/skills"),
                admin=admin_map({"linux": ("/etc/codex/skills",)}),
                env_overrides=env_vars("AGENTS_HOME", "CODEX_HOME"),
                walks_to_repo_root=True,
            ),
            "agents": ScopePaths(
                project=rel_paths(".codex/agents"),
                user=path_templates("~/.codex/agents", "${CODEX_HOME}/agents"),
                env_overrides=_CODEX_ENV,
            ),
            "rules": ScopePaths(
                project=rel_paths("AGENTS.md", "AGENTS.override.md", ".codex/rules"),
                user=path_templates("~/.codex/AGENTS.md", "${CODEX_HOME}/AGENTS.md"),
                env_overrides=_CODEX_ENV,
            ),
            "hooks": ScopePaths(
                project=rel_paths(".codex/hooks.json"),
                user=path_templates("~/.codex/hooks.json", "${CODEX_HOME}/hooks.json"),
                admin=admin_map({"linux": ("/etc/codex/requirements.toml",)}),
                env_overrides=_CODEX_ENV,
                trust_gated_project=True,
            ),
            "mcp": ScopePaths(
                project=_CODEX_CFG_PROJ,
                user=_CODEX_CFG_USER,
                admin=_CODEX_ADMIN,
                env_overrides=env_vars("CODEX_HOME", "SYNC_MCP_CODEX_GLOBAL"),
                trust_gated_project=True,
                is_secret_bearing=True,
            ),
            "plugins": ScopePaths(project=_CODEX_MANIFESTS, env_overrides=_CODEX_ENV),
            "settings": ScopePaths(
                project=_CODEX_CFG_PROJ,
                user=_CODEX_CFG_USER,
                admin=_CODEX_ADMIN,
                env_overrides=_CODEX_ENV,
                trust_gated_project=True,
                is_secret_bearing=True,
            ),
        }
    ),
    skills=SkillCapabilities(
        frontmatter_profile="open_min",
        closed_frontmatter=False,
        sidecar_rel_path=RawSafeRelPath("agents/openai.yaml"),
        listing_char_cap=8000,
        listing_ctx_percent=2,
        api_upload_bytes_cap=52_428_800,
        api_max_files_cap=500,
    ),
    agents=AgentCapabilities(
        format="toml",
        tool_enforcement="approximate",
        sandbox_modes=("danger-full-access", "read-only", "workspace-write"),
        approval_policies=("never", "on-request", "untrusted"),
        effort_levels=("high", "low", "max", "medium", "minimal", "none", "xhigh"),
        supports_subagent_sandbox_inherit=True,
        plugin_forbidden_fields=("mcp_servers", "model"),
    ),
    commands=CommandCapabilities(supported=False, format="unsupported"),
    rules=RuleCapabilities(
        supported=True,
        format="rules_dsl",
        instruction_filenames=("AGENTS.md", "AGENTS.override.md"),
        supported_in_plugins=False,
    ),
    hooks=JsonGroupedHookCaps(
        kind="json_grouped",
        events=CODEX_HOOK_EVENTS,
        matcher_required_events=("PostToolUse", "PreToolUse"),
        matcher_forbidden_events=("SessionStart", "Stop"),
        handler_types=("command", "prompt", "agent"),
        stable_handler_types=("command",),
        fail_policy="unverified_fail_open_risk",
        supports_ask_verdict=False,
        requires_feature_flag="codex_hooks",
    ),
    mcp=TomlMcpCaps(
        kind="toml",
        table_prefix="mcp_servers",
        transports=("stdio", "http"),
        remote_url_key="url",
        permission_surface="native_file",
        project_scope_supported=True,
        requires_bare_toml_server_keys=True,
        forbids_scheme_prefixed_headers=True,
    ),
    plugins=PluginCapabilities(
        supported=True,
        manifest_paths=_CODEX_MANIFESTS,
        marketplace_path=RawSafeRelPath(".agents/plugins/marketplace.json"),
        root_vars=("PLUGIN_ROOT",),
        supported_components=("hooks", "mcp", "skills"),
        forbidden_agent_fields=("mcp_servers", "model"),
    ),
)

PRIMARY_PROFILES: tuple[HarnessProfile, ...] = (CLAUDE_PROFILE, CODEX_PROFILE)

__all__ = ["CLAUDE_PROFILE", "CODEX_PROFILE", "PRIMARY_PROFILES"]
