"""Extended harness profiles: Gemini CLI, OpenCode, and Grok Build."""

from __future__ import annotations

from artagon_agent_gen.domain.harnesses._hook_events import (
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
    PluginSdkHookCaps,
    RuleCapabilities,
    SkillCapabilities,
    TomlMcpCaps,
)
from artagon_agent_gen.domain.harnesses.ids import HarnessId
from artagon_agent_gen.domain.harnesses.profile import (
    HarnessProfile,
    ScopePaths,
    VersionPin,
)

_SPEC_SKILL = SkillCapabilities(frontmatter_profile="spec_6key", closed_frontmatter=False)

GEMINI_PROFILE = HarnessProfile(
    harness_id=HarnessId.GEMINI,
    display_name="Gemini CLI",
    version_pin=VersionPin(
        runtime_verified_version="0.71.0",
        pinned_date="2026-06-18",
        provenance="docs_snapshot",
        mcp_wire_compat="httpUrl",
        drift_note="Enterprise-only since 2026-06-18",
    ),
    paths=paths_map(
        {
            "skills": ScopePaths(
                project=rel_paths(".agents/skills", ".gemini/skills"),
                user=path_templates(
                    "~/.agents/skills", "~/.gemini/skills", "${GEMINI_HOME}/skills"
                ),
                env_overrides=env_vars("GEMINI_HOME", "GEMINI_SKILLS_DIR"),
            ),
            "agents": ScopePaths(project=rel_paths(".gemini/agents")),
            "commands": ScopePaths(project=rel_paths(".gemini/commands")),
            "rules": ScopePaths(project=rel_paths("GEMINI.md")),
            "hooks": ScopePaths(
                project=rel_paths(".gemini/settings.json"),
                user=path_templates("~/.gemini/settings.json"),
                trust_gated_project=True,
            ),
            "mcp": ScopePaths(
                project=rel_paths(".gemini/settings.json"),
                user=path_templates("~/.gemini/settings.json"),
                admin=admin_map(
                    {
                        "darwin": ("/Library/Application Support/GeminiCli/system-defaults.json",),
                        "linux": ("/etc/gemini-cli/system-defaults.json",),
                    }
                ),
                env_overrides=env_vars("GEMINI_HOME", "GEMINI_CLI_SYSTEM_DEFAULTS_PATH"),
                trust_gated_project=True,
                is_secret_bearing=True,
            ),
            "plugins": ScopePaths(project=rel_paths("gemini-extension.json")),
            "settings": ScopePaths(
                project=rel_paths(".gemini/settings.json"),
                user=path_templates("~/.gemini/settings.json"),
                trust_gated_project=True,
            ),
        }
    ),
    skills=_SPEC_SKILL,
    agents=AgentCapabilities(format="md_yaml", tool_enforcement="native"),
    commands=CommandCapabilities(supported=True, format="toml"),
    rules=RuleCapabilities(supported=True, format="md", instruction_filenames=("GEMINI.md",)),
    hooks=JsonGroupedHookCaps(
        kind="json_grouped",
        events=("postToolUse", "preToolUse", "userPromptSubmit"),
        handler_types=("command",),
        stable_handler_types=("command",),
        fail_policy="unverified_fail_open_risk",
        supports_ask_verdict=False,
    ),
    mcp=JsonMcpCaps(
        kind="json",
        top_key="mcpServers",
        transports=("stdio", "http", "sse"),
        remote_url_key="httpUrl",
        extension_remote_url_key="httpUrl",
        permission_surface="native_file",
        project_scope_supported=True,
    ),
    plugins=PluginCapabilities(
        supported=True,
        manifest_paths=rel_paths("gemini-extension.json"),
        root_vars=("extensionPath", "workspacePath"),
        supported_components=("commands", "mcp", "rules", "skills"),
    ),
)

OPENCODE_PROFILE = HarnessProfile(
    harness_id=HarnessId.OPENCODE,
    display_name="OpenCode",
    version_pin=VersionPin(
        runtime_verified_version="1.19.0",
        pinned_date="2026-05-01",
        provenance="docs_snapshot",
        mcp_wire_compat="url",
    ),
    paths=paths_map(
        {
            "skills": ScopePaths(
                project=rel_paths(".agents/skills"),
                user=path_templates("~/.config/opencode/skills"),
                legacy_user=path_templates("~/.opencode/skills"),
                env_overrides=env_vars("XDG_CONFIG_HOME", "OPENCODE_SKILLS_DIR"),
            ),
            "agents": ScopePaths(project=rel_paths(".opencode/agents")),
            "commands": ScopePaths(project=rel_paths(".opencode/commands")),
            "rules": ScopePaths(project=rel_paths("AGENTS.md")),
            "mcp": ScopePaths(
                project=rel_paths("opencode.json", "opencode.jsonc"),
                user=path_templates("~/.config/opencode/opencode.json"),
                env_overrides=env_vars(
                    "XDG_CONFIG_HOME",
                    "OPENCODE_CONFIG",
                    "OPENCODE_CONFIG_DIR",
                    "OPENCODE_CONFIG_CONTENT",
                ),
                is_secret_bearing=True,
            ),
            "plugins": ScopePaths(
                project=rel_paths(".opencode/plugins"),
                user=path_templates("~/.config/opencode/plugins"),
            ),
        }
    ),
    skills=_SPEC_SKILL,
    agents=AgentCapabilities(format="md_yaml", tool_enforcement="native"),
    commands=CommandCapabilities(supported=True, format="md_yaml"),
    rules=RuleCapabilities(supported=True, format="md", instruction_filenames=("AGENTS.md",)),
    hooks=PluginSdkHookCaps(
        kind="plugin_sdk",
        runtime="typescript_js",
        events=(
            "chat.message",
            "chat.params",
            "event",
            "permission.ask",
            "tool.execute.after",
            "tool.execute.before",
        ),
        fail_policy="unverified_fail_open_risk",
    ),
    mcp=JsonMcpCaps(
        kind="jsonc",
        top_key="mcp",
        transports=("stdio", "http"),
        remote_url_key="url",
        permission_surface="native_file",
        project_scope_supported=True,
        jsonc_refusal=True,
    ),
    plugins=PluginCapabilities(supported=True, supported_components=("hooks", "skills")),
)

GROK_PROFILE = HarnessProfile(
    harness_id=HarnessId.GROK,
    display_name="Grok Build",
    cli_aliases=("grok-build",),
    version_pin=VersionPin(
        runtime_verified_version="1.0.70",
        pinned_date="2026-11-20",
        provenance="docs_snapshot",
        mcp_wire_compat="url",
    ),
    paths=paths_map(
        {
            "skills": ScopePaths(
                project=rel_paths(".grok/skills"),
                user=path_templates("~/.grok/skills", "${GROK_HOME}/skills"),
                env_overrides=env_vars("GROK_HOME"),
            ),
            "hooks": ScopePaths(
                project=rel_paths(".grok/hooks"),
                user=path_templates("~/.grok/hooks", "${GROK_HOME}/hooks"),
                env_overrides=env_vars("GROK_HOME"),
                trust_gated_project=True,
            ),
            "mcp": ScopePaths(
                project=rel_paths(".grok/config.toml"),
                user=path_templates("~/.grok/config.toml", "${GROK_HOME}/config.toml"),
                env_overrides=env_vars("GROK_HOME", "SYNC_MCP_GROK_GLOBAL"),
                trust_gated_project=True,
                is_secret_bearing=True,
            ),
            "settings": ScopePaths(
                project=rel_paths(".grok/settings.json", ".grok/config.toml"),
                user=path_templates(
                    "~/.grok/trusted_folders.toml",
                    "${GROK_HOME}/trusted_folders.toml",
                ),
                env_overrides=env_vars("GROK_HOME"),
                is_secret_bearing=True,
            ),
        }
    ),
    skills=_SPEC_SKILL,
    agents=AgentCapabilities(
        format="unsupported",
        tool_enforcement="none",
        sandbox_modes=("acceptEdits", "auto", "bypassPermissions", "default", "plan"),
        effort_levels=("high", "low", "max", "medium", "xhigh"),
    ),
    commands=CommandCapabilities(supported=False, format="unsupported"),
    rules=RuleCapabilities(supported=False, format="unsupported"),
    hooks=JsonGroupedHookCaps(
        kind="json_grouped",
        events=("PostToolUse", "PreToolUse", "SessionStart", "Stop", "UserPromptSubmit"),
        handler_types=("command",),
        stable_handler_types=("command",),
        fail_policy="unverified_fail_open_risk",
        supports_ask_verdict=True,
    ),
    mcp=TomlMcpCaps(
        kind="toml",
        table_prefix="mcp_servers",
        transports=("stdio", "http"),
        remote_url_key="url",
        permission_surface="toml_snippet",
        project_scope_supported=True,
    ),
    plugins=PluginCapabilities(supported=False),
)

EXTENDED_PROFILES: tuple[HarnessProfile, ...] = (
    GEMINI_PROFILE,
    OPENCODE_PROFILE,
    GROK_PROFILE,
)

__all__ = [
    "EXTENDED_PROFILES",
    "GEMINI_PROFILE",
    "GROK_PROFILE",
    "OPENCODE_PROFILE",
]
