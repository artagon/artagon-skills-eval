"""Secondary harness profiles: GitHub Copilot, Antigravity CLI, and Antigravity IDE."""

from __future__ import annotations

from artagon_agent_gen.domain.harnesses._hook_events import (
    ANTIGRAVITY_HOOK_EVENTS,
    COPILOT_HOOK_EVENTS,
    COPILOT_PASCAL_HOOK_EVENTS,
    env_vars,
    path_templates,
    paths_map,
    rel_paths,
)
from artagon_agent_gen.domain.harnesses._profiles_portable import build_antigravity_ide_profile
from artagon_agent_gen.domain.harnesses.capabilities import (
    AgentCapabilities,
    CommandCapabilities,
    JsonMcpCaps,
    JsonNamedGroupsHookCaps,
    JsonVersionedHookCaps,
    PluginCapabilities,
    RuleCapabilities,
    SkillCapabilities,
)
from artagon_agent_gen.domain.harnesses.ids import HarnessId
from artagon_agent_gen.domain.harnesses.profile import (
    HarnessProfile,
    ScopePaths,
    VersionPin,
)
from artagon_agent_gen.domain.primitives import RawSafeRelPath

_COP_ENV = env_vars("COPILOT_HOME")
_COP_MANIFESTS = rel_paths(
    ".plugin/plugin.json",
    "plugin.json",
    ".github/plugin/plugin.json",
    ".claude-plugin/plugin.json",
)
_AGY_SKILLS_PROJ = rel_paths(".agents/skills")
_AGY_MANIFESTS = rel_paths(
    "plugin.json", ".antigravity-plugin/plugin.json", ".gemini-plugin/plugin.json"
)

COPILOT_PROFILE = HarnessProfile(
    harness_id=HarnessId.COPILOT,
    display_name="GitHub Copilot CLI",
    version_pin=VersionPin(
        schema_baseline_version="1.0.70",
        runtime_verified_version="1.0.113",
        pinned_date="2026-11-20",
        provenance="derived",
        vendored_schema_ids=(
            "copilot/agent-frontmatter.derived.schema.json",
            "copilot/command-frontmatter.derived.schema.json",
            "copilot/hooks.derived.schema.json",
            "copilot/mcp-config.derived.schema.json",
            "copilot/plugin-manifest.derived.schema.json",
            "copilot/skill-frontmatter.derived.schema.json",
        ),
        mcp_wire_compat="url",
    ),
    paths=paths_map(
        {
            "skills": ScopePaths(
                project=rel_paths(".agents/skills", ".github/skills", ".claude/skills"),
                user=path_templates(
                    "~/.agents/skills", "~/.copilot/skills", "${COPILOT_HOME}/skills"
                ),
                env_overrides=_COP_ENV,
                walks_to_repo_root=True,
            ),
            "agents": ScopePaths(
                project=rel_paths(".github/agents"),
                user=path_templates("~/.copilot/agents", "${COPILOT_HOME}/agents"),
                env_overrides=_COP_ENV,
            ),
            "commands": ScopePaths(project=rel_paths(".github/prompts"), env_overrides=_COP_ENV),
            "rules": ScopePaths(
                project=rel_paths(".github/copilot-instructions.md", ".github/instructions"),
                env_overrides=_COP_ENV,
            ),
            "hooks": ScopePaths(
                project=rel_paths(".github/hooks"),
                user=path_templates("~/.copilot/hooks", "${COPILOT_HOME}/hooks"),
                env_overrides=env_vars("COPILOT_HOME", "GITHUB_COPILOT_PROMPT_MODE_REPO_HOOKS"),
                trust_gated_project=True,
            ),
            "mcp": ScopePaths(
                project=rel_paths(".mcp.json", ".github/mcp.json"),
                user=path_templates(
                    "~/.copilot/mcp-config.json", "${COPILOT_HOME}/mcp-config.json"
                ),
                env_overrides=env_vars(
                    "COPILOT_HOME",
                    "GITHUB_COPILOT_PROMPT_MODE_WORKSPACE_MCP",
                    "SYNC_MCP_COPILOT_GLOBAL",
                ),
                walks_to_repo_root=True,
                trust_gated_project=True,
                is_secret_bearing=True,
            ),
            "plugins": ScopePaths(project=_COP_MANIFESTS, env_overrides=_COP_ENV),
            "settings": ScopePaths(
                project=rel_paths(
                    ".github/copilot/settings.json", ".github/copilot/settings.local.json"
                ),
                user=path_templates(
                    "~/.copilot/config.json",
                    "~/.copilot/settings.json",
                    "~/.copilot/permissions-config.json",
                ),
                env_overrides=env_vars("COPILOT_HOME", "COPILOT_ALLOW_ALL"),
                trust_gated_project=True,
            ),
        }
    ),
    skills=SkillCapabilities(
        frontmatter_profile="copilot_ext",
        closed_frontmatter=False,
        collides_with_claude_skills_dir=True,
    ),
    agents=AgentCapabilities(
        format="md_yaml",
        tool_enforcement="approximate",
        effort_levels=("high", "low", "max", "medium", "xhigh"),
        body_char_cap=30_000,
        plugin_forbidden_fields=("mcp-servers",),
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
        instruction_filenames=("AGENTS.md", "CLAUDE.md", "GEMINI.md", "copilot-instructions.md"),
        supports_path_scoping=True,
        supported_in_plugins=False,
    ),
    hooks=JsonVersionedHookCaps(
        kind="json_v1",
        schema_version=1,
        events=COPILOT_HOOK_EVENTS,
        compat_pascal_events=COPILOT_PASCAL_HOOK_EVENTS,
        handler_types=("command", "http", "prompt"),
        fail_policy="unverified_fail_open_risk",
        supports_ask_verdict=True,
    ),
    mcp=JsonMcpCaps(
        kind="json",
        top_key="mcpServers",
        transports=("stdio", "http", "sse"),
        remote_url_key="url",
        permission_surface="cli_flags_snippet",
        project_scope_supported=True,
        supports_env_interpolation=False,
    ),
    plugins=PluginCapabilities(
        supported=True,
        manifest_paths=_COP_MANIFESTS,
        marketplace_path=RawSafeRelPath(".github/plugin/marketplace.json"),
        root_vars=("PLUGIN_ROOT",),
        supported_components=("agents", "commands", "hooks", "mcp", "skills"),
        forbidden_agent_fields=("mcp-servers",),
    ),
)

ANTIGRAVITY_PROFILE = HarnessProfile(
    harness_id=HarnessId.ANTIGRAVITY,
    display_name="Antigravity CLI (agy)",
    cli_aliases=("agy",),
    version_pin=VersionPin(
        schema_baseline_version="1.1.10",
        runtime_verified_version="1.5.13",
        pinned_date="2026-11-20",
        provenance="source_derived",
        vendored_schema_ids=(
            "antigravity/agent-config.source-derived.schema.json",
            "antigravity/agent-skill-frontmatter.spec-derived.schema.json",
            "antigravity/capabilities-config.source-derived.schema.json",
            "antigravity/mcp-http-server.source-derived.schema.json",
            "antigravity/mcp-stdio-server.source-derived.schema.json",
            "antigravity/subagent-capabilities.source-derived.schema.json",
            "antigravity/subagent-config.source-derived.schema.json",
            "antigravity/system-instruction-section.source-derived.schema.json",
        ),
        mcp_wire_compat="serverUrl",
        drift_note="mcp_config.json pins serverUrl; gemini-extension.json requires httpUrl",
    ),
    paths=paths_map(
        {
            "skills": ScopePaths(
                project=_AGY_SKILLS_PROJ,
                user=path_templates("~/.gemini/antigravity-cli/skills"),
                env_overrides=env_vars("AGY_SKILLS_DIR"),
                walks_to_repo_root=True,
            ),
            "agents": ScopePaths(
                project=rel_paths(".agents/agents"), user=path_templates("~/.gemini/config/agents")
            ),
            "rules": ScopePaths(
                project=rel_paths("GEMINI.md", "AGENTS.md", ".agents/rules"),
                user=path_templates("~/.gemini/config"),
            ),
            "hooks": ScopePaths(
                project=rel_paths(".agents/hooks.json", "hooks.json"),
                user=path_templates(
                    "~/.gemini/config/hooks.json", "${GEMINI_CLI_HOME}/.gemini/config/hooks.json"
                ),
                env_overrides=env_vars("GEMINI_CLI_HOME"),
                trust_gated_project=True,
            ),
            "mcp": ScopePaths(
                project=rel_paths(".agents/mcp_config.json"),
                user=path_templates("~/.gemini/config/mcp_config.json"),
                env_overrides=env_vars("SYNC_MCP_AGY_GLOBAL", "SYNC_MCP_ANTIGRAVITY_GLOBAL"),
                trust_gated_project=True,
                is_secret_bearing=True,
            ),
            "plugins": ScopePaths(
                project=rel_paths(".agents/plugins"),
                user=path_templates("~/.gemini/config/plugins"),
            ),
            "settings": ScopePaths(user=path_templates("~/.gemini/antigravity-cli/settings.json")),
        }
    ),
    skills=SkillCapabilities(frontmatter_profile="spec_6key", closed_frontmatter=False),
    agents=AgentCapabilities(
        format="md_yaml",
        tool_enforcement="approximate",
        sandbox_modes=("always-proceed", "proceed-in-sandbox", "request-review", "strict"),
        effort_levels=("high", "low", "medium", "xhigh"),
        effort_in_model_id=True,
        plugin_exact_keys=("description", "model", "name"),
    ),
    commands=CommandCapabilities(supported=True, format="skill_backed"),
    rules=RuleCapabilities(
        supported=True,
        format="md",
        instruction_filenames=("AGENTS.md", "GEMINI.md"),
        max_file_bytes=24_000,
        aggregate_token_budget=20_000,
        supported_in_plugins=True,
    ),
    hooks=JsonNamedGroupsHookCaps(
        kind="json_named_groups",
        events=ANTIGRAVITY_HOOK_EVENTS,
        flat_array_events=("PostInvocation", "PreInvocation", "SessionStart", "Stop"),
        grouped_matcher_events=("PostToolUse", "PreToolUse"),
        fail_policy="unverified_fail_open_risk",
        supports_ask_verdict=True,
    ),
    mcp=JsonMcpCaps(
        kind="json",
        top_key="mcpServers",
        transports=("stdio", "http"),
        remote_url_key="serverUrl",
        extension_remote_url_key="httpUrl",
        permission_surface="tool_filter_snippet",
        project_scope_supported=True,
        mutually_exclusive_tool_filters=True,
    ),
    plugins=PluginCapabilities(
        supported=True,
        manifest_paths=_AGY_MANIFESTS,
        root_vars=("PLUGIN_DATA", "PLUGIN_ROOT"),
        supported_components=("agents", "hooks", "mcp", "rules", "skills"),
        omits_schema_url=True,
    ),
)

ANTIGRAVITY_IDE_PROFILE = build_antigravity_ide_profile(ANTIGRAVITY_PROFILE)
SECONDARY_PROFILES: tuple[HarnessProfile, ...] = (
    COPILOT_PROFILE,
    ANTIGRAVITY_PROFILE,
    ANTIGRAVITY_IDE_PROFILE,
)

__all__ = [
    "ANTIGRAVITY_IDE_PROFILE",
    "ANTIGRAVITY_PROFILE",
    "COPILOT_PROFILE",
    "SECONDARY_PROFILES",
]
