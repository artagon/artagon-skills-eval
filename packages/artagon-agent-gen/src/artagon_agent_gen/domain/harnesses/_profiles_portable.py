"""Extended IDE and portable harness profiles: Cursor, Windsurf, Qwen, and Agent Skills."""

from __future__ import annotations

from artagon_agent_gen.domain.harnesses._hook_events import (
    CURSOR_HOOK_EVENTS,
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
    UnsupportedHookCaps,
    UnsupportedMcpCaps,
)
from artagon_agent_gen.domain.harnesses.ids import HarnessId
from artagon_agent_gen.domain.harnesses.profile import (
    HarnessProfile,
    ScopePaths,
    VersionPin,
)

_SPEC_SKILL = SkillCapabilities(frontmatter_profile="spec_6key", closed_frontmatter=False)
_NO_CMDS = CommandCapabilities(supported=False, format="unsupported")
_NO_RULES = RuleCapabilities(supported=False, format="unsupported")
_NO_PLUGINS = PluginCapabilities(supported=False)
_UNSUP_AGENTS = AgentCapabilities(format="unsupported", tool_enforcement="none")

CURSOR_PROFILE = HarnessProfile(
    harness_id=HarnessId.CURSOR,
    display_name="Cursor",
    version_pin=VersionPin(
        schema_baseline_version="1.7",
        pinned_date="2026-05-01",
        provenance="docs_snapshot",
        mcp_wire_compat="url",
    ),
    paths=paths_map(
        {
            "skills": ScopePaths(
                project=rel_paths(".agents/skills", ".cursor/skills"),
                user=path_templates("~/.agents/skills"),
                legacy_user=path_templates("~/.cursor/skills"),
            ),
            "agents": ScopePaths(project=rel_paths(".cursor/agents")),
            "commands": ScopePaths(project=rel_paths(".cursor/commands")),
            "rules": ScopePaths(project=rel_paths(".cursor/rules")),
            "hooks": ScopePaths(
                project=rel_paths(".cursor/hooks.json"),
                user=path_templates("~/.cursor/hooks.json"),
            ),
            "mcp": ScopePaths(
                project=rel_paths(".cursor/mcp.json"),
                user=path_templates("~/.cursor/mcp.json"),
                is_secret_bearing=True,
            ),
        }
    ),
    skills=_SPEC_SKILL,
    agents=AgentCapabilities(format="md_yaml", tool_enforcement="approximate"),
    commands=CommandCapabilities(supported=True, format="md_yaml"),
    rules=RuleCapabilities(supported=True, format="mdc", supports_path_scoping=True),
    hooks=JsonGroupedHookCaps(
        kind="json_grouped",
        events=CURSOR_HOOK_EVENTS,
        handler_types=("command",),
        stable_handler_types=("command",),
        fail_policy="unverified_fail_open_risk",
        supports_ask_verdict=True,
    ),
    mcp=JsonMcpCaps(
        kind="json",
        top_key="mcpServers",
        transports=("stdio", "http"),
        remote_url_key="url",
        permission_surface="none",
        project_scope_supported=True,
    ),
    plugins=_NO_PLUGINS,
)

WINDSURF_PROFILE = HarnessProfile(
    harness_id=HarnessId.WINDSURF,
    display_name="Windsurf",
    version_pin=VersionPin(
        pinned_date="2026-05-01",
        provenance="docs_snapshot",
        mcp_wire_compat="serverUrl",
    ),
    paths=paths_map(
        {
            "skills": ScopePaths(
                project=rel_paths(".windsurf/skills"),
                user=path_templates("~/.agents/skills"),
                legacy_user=path_templates("~/.codeium/windsurf/skills"),
            ),
            "rules": ScopePaths(project=rel_paths(".windsurfrules")),
            "hooks": ScopePaths(
                project=rel_paths(".windsurf/hooks.json"),
                user=path_templates("~/.codeium/windsurf/hooks.json"),
                admin=admin_map({"darwin": ("/Library/Application Support/Windsurf/hooks.json",)}),
            ),
            "mcp": ScopePaths(
                user=path_templates("~/.codeium/windsurf/mcp_config.json"),
                is_secret_bearing=True,
            ),
        }
    ),
    skills=_SPEC_SKILL,
    agents=_UNSUP_AGENTS,
    commands=CommandCapabilities(supported=True, format="md_yaml"),
    rules=RuleCapabilities(supported=True, format="md", instruction_filenames=(".windsurfrules",)),
    hooks=JsonGroupedHookCaps(
        kind="json_grouped",
        events=("model_response", "post_tool_use", "pre_tool_use", "user_prompt"),
        handler_types=("command",),
        stable_handler_types=("command",),
        fail_policy="unverified_fail_open_risk",
        supports_ask_verdict=False,
    ),
    mcp=JsonMcpCaps(
        kind="json",
        top_key="mcpServers",
        transports=("stdio", "http"),
        remote_url_key="serverUrl",
        permission_surface="none",
        project_scope_supported=False,
        max_tools_cap=100,
    ),
    plugins=_NO_PLUGINS,
)

QWEN_PROFILE = HarnessProfile(
    harness_id=HarnessId.QWEN,
    display_name="Qwen Code",
    version_pin=VersionPin(
        pinned_date="2026-05-01",
        provenance="docs_snapshot",
        mcp_wire_compat="httpUrl",
    ),
    paths=paths_map(
        {
            "skills": ScopePaths(
                project=rel_paths(".qwen/skills"),
                user=path_templates("~/.qwen/skills", "${QWEN_HOME}/skills"),
                env_overrides=env_vars("QWEN_HOME"),
            ),
            "mcp": ScopePaths(
                project=rel_paths(".qwen/settings.json"),
                user=path_templates("~/.qwen/settings.json", "${QWEN_HOME}/settings.json"),
                env_overrides=env_vars("QWEN_HOME"),
                is_secret_bearing=True,
            ),
        }
    ),
    skills=_SPEC_SKILL,
    agents=_UNSUP_AGENTS,
    commands=_NO_CMDS,
    rules=_NO_RULES,
    hooks=UnsupportedHookCaps(kind="unsupported"),
    mcp=JsonMcpCaps(
        kind="json",
        top_key="mcpServers",
        transports=("stdio", "http", "sse"),
        remote_url_key="httpUrl",
        permission_surface="native_file",
        project_scope_supported=True,
    ),
    plugins=_NO_PLUGINS,
)

AGENT_SKILLS_PROFILE = HarnessProfile(
    harness_id=HarnessId.AGENT_SKILLS,
    display_name="Agent Skills Portable (APM)",
    cli_aliases=("agent-skills",),
    version_pin=VersionPin(
        schema_baseline_version="0.1.0",
        pinned_date="2026-11-04",
        provenance="derived",
        vendored_schema_ids=("antigravity/agent-skill-frontmatter.spec-derived.schema.json",),
        mcp_wire_compat="url",
    ),
    paths=paths_map(
        {
            "skills": ScopePaths(
                project=rel_paths(".agents/skills"),
                user=path_templates("~/.agents/skills", "${AGENTS_HOME}/skills"),
                env_overrides=env_vars("AGENTS_HOME", "APM_LEGACY_SKILL_PATHS"),
            ),
            "plugins": ScopePaths(project=rel_paths("plugin.json", "apm.yml")),
        }
    ),
    skills=SkillCapabilities(frontmatter_profile="spec_6key", closed_frontmatter=True),
    agents=_UNSUP_AGENTS,
    commands=_NO_CMDS,
    rules=RuleCapabilities(supported=True, format="md", instruction_filenames=("AGENTS.md",)),
    hooks=UnsupportedHookCaps(kind="unsupported", forbids_in_portable_bundle=True),
    mcp=UnsupportedMcpCaps(kind="unsupported", forbids_in_portable_bundle=True),
    plugins=PluginCapabilities(
        supported=True,
        manifest_paths=rel_paths("plugin.json", "apm.yml"),
        root_vars=("PLUGIN_DATA", "PLUGIN_ROOT"),
        supported_components=("skills",),
    ),
)


def build_antigravity_ide_profile(base: HarnessProfile) -> HarnessProfile:
    """Derive Antigravity IDE profile from the canonical Antigravity CLI profile."""
    return base.evolve(
        harness_id=HarnessId.ANTIGRAVITY_IDE,
        display_name="Antigravity IDE",
        cli_aliases=("agy-ide", "antigravity-ide"),
        version_pin=VersionPin(
            pinned_date="2026-11-20",
            provenance="docs_snapshot",
            vendored_schema_ids=("antigravity/agent-skill-frontmatter.spec-derived.schema.json",),
            mcp_wire_compat="serverUrl",
            drift_note="IDE build unpinned; shares engine and mcp_config.json with agy CLI",
        ),
        paths=paths_map(
            {
                **dict(base.paths),
                "skills": ScopePaths(
                    project=rel_paths(".agents/skills"),
                    user=path_templates("~/.gemini/config/skills"),
                    walks_to_repo_root=True,
                ),
            }
        ),
    )


PORTABLE_IDE_PROFILES: tuple[HarnessProfile, ...] = (
    CURSOR_PROFILE,
    WINDSURF_PROFILE,
    QWEN_PROFILE,
    AGENT_SKILLS_PROFILE,
)

__all__ = [
    "AGENT_SKILLS_PROFILE",
    "CURSOR_PROFILE",
    "PORTABLE_IDE_PROFILES",
    "QWEN_PROFILE",
    "WINDSURF_PROFILE",
    "build_antigravity_ide_profile",
]
