"""Kimi Code, NTM, and CAO harness profiles."""

from __future__ import annotations

from artagon_agent_gen.domain.harnesses._hook_events import (
    KIMI_HOOK_EVENTS,
    env_vars,
    path_templates,
    paths_map,
    rel_paths,
)
from artagon_agent_gen.domain.harnesses.capabilities import (
    AgentCapabilities,
    CommandCapabilities,
    JsonMcpCaps,
    PluginCapabilities,
    RuleCapabilities,
    SkillCapabilities,
    TomlArrayHookCaps,
    UnsupportedHookCaps,
    UnsupportedMcpCaps,
    YamlInlineMcpCaps,
)
from artagon_agent_gen.domain.harnesses.ids import HarnessId
from artagon_agent_gen.domain.harnesses.profile import (
    HarnessProfile,
    ScopePaths,
    VersionPin,
)

_NO_CMDS = CommandCapabilities(supported=False, format="unsupported")
_NO_RULES = RuleCapabilities(supported=False, format="unsupported")
_NO_PLUGINS = PluginCapabilities(supported=False)

KIMI_PROFILE = HarnessProfile(
    harness_id=HarnessId.KIMI,
    display_name="Kimi Code",
    version_pin=VersionPin(
        schema_baseline_version="0.30.0",
        runtime_verified_version="2.7.2",
        pinned_date="2026-07-29",
        provenance="derived",
        vendored_schema_ids=(
            "kimi/agent-frontmatter.derived.schema.json",
            "kimi/mcp-config.derived.schema.json",
            "kimi/permission-rules.derived.schema.json",
            "kimi/skill-frontmatter.derived.schema.json",
        ),
        mcp_wire_compat="url",
        drift_note="Derived schemas pin 0.30.0 while runtime targets 2.7.2",
    ),
    paths=paths_map(
        {
            "skills": ScopePaths(
                project=rel_paths(".kimi-code/skills", ".agents/skills"),
                user=path_templates(
                    "~/.kimi-code/skills",
                    "${KIMI_CODE_HOME}/skills",
                    "~/.agents/skills",
                ),
                legacy_user=path_templates("~/.kimi/skills"),
                env_overrides=env_vars("KIMI_CODE_HOME"),
            ),
            "agents": ScopePaths(
                project=rel_paths(".kimi-code/agents", ".agents/agents"),
                user=path_templates("~/.kimi-code/agents", "${KIMI_CODE_HOME}/agents"),
                env_overrides=env_vars("KIMI_CODE_HOME"),
            ),
            "rules": ScopePaths(
                project=rel_paths("AGENTS.md", ".kimi-code/AGENTS.md"),
                user=path_templates("~/.kimi-code/AGENTS.md", "~/.agents/AGENTS.md"),
                env_overrides=env_vars("KIMI_CODE_HOME"),
            ),
            "hooks": ScopePaths(
                user=path_templates("~/.kimi-code/config.toml", "${KIMI_CODE_HOME}/config.toml"),
                env_overrides=env_vars("KIMI_CODE_HOME"),
            ),
            "mcp": ScopePaths(
                project=rel_paths(".kimi-code/mcp.json"),
                user=path_templates("~/.kimi-code/mcp.json", "${KIMI_CODE_HOME}/mcp.json"),
                env_overrides=env_vars("KIMI_CODE_HOME"),
                is_secret_bearing=True,
            ),
            "plugins": ScopePaths(
                project=rel_paths("kimi.plugin.json", ".kimi-plugin/plugin.json"),
                user=path_templates("~/.kimi-code/plugins/managed"),
                env_overrides=env_vars("KIMI_CODE_HOME"),
            ),
            "settings": ScopePaths(
                project=rel_paths(".kimi-code/local.toml"),
                user=path_templates("~/.kimi-code/config.toml", "~/.kimi-code/tui.toml"),
                env_overrides=env_vars("KIMI_CODE_HOME"),
                is_secret_bearing=True,
            ),
        }
    ),
    skills=SkillCapabilities(
        frontmatter_profile="kimi_ext",
        closed_frontmatter=False,
        supports_flat_md=True,
    ),
    agents=AgentCapabilities(
        format="md_yaml",
        tool_enforcement="native",
        sandbox_modes=("auto", "manual", "yolo"),
        supports_edits_only_mode=False,
    ),
    commands=CommandCapabilities(supported=True, format="skill_backed"),
    rules=RuleCapabilities(supported=True, format="md", instruction_filenames=("AGENTS.md",)),
    hooks=TomlArrayHookCaps(
        kind="toml_array",
        events=KIMI_HOOK_EVENTS,
        blockable_events=("PreToolUse", "Stop", "UserPromptSubmit"),
        fail_policy="fail_open",
        supports_ask_verdict=False,
        max_timeout_sec=600,
    ),
    mcp=JsonMcpCaps(
        kind="json",
        top_key="mcpServers",
        transports=("stdio", "http", "sse"),
        remote_url_key="url",
        permission_surface="toml_snippet",
        project_scope_supported=True,
    ),
    plugins=PluginCapabilities(
        supported=True,
        manifest_paths=rel_paths("kimi.plugin.json", ".kimi-plugin/plugin.json"),
        root_vars=("KIMI_SKILL_DIR",),
        supported_components=("commands", "hooks", "mcp", "skills"),
    ),
)

NTM_PROFILE = HarnessProfile(
    harness_id=HarnessId.NTM,
    display_name="Named Tmux Manager (NTM)",
    version_pin=VersionPin(
        schema_baseline_version="ntm-personas/v1",
        provenance="unpinned",
        mcp_wire_compat="url",
    ),
    paths=paths_map(
        {
            "agents": ScopePaths(
                project=rel_paths("assets/personas", ".ntm/personas.toml"),
                user=path_templates("~/.config/ntm/agents"),
                env_overrides=env_vars("NTM_AGENT_MODE", "NTM_SWARM_MODE", "XDG_CONFIG_HOME"),
            ),
            "settings": ScopePaths(
                user=path_templates("~/.config/ntm/config.toml"),
                env_overrides=env_vars("XDG_CONFIG_HOME", "NTM_AGENT_MODE_CONFIRMED"),
            ),
        }
    ),
    skills=None,
    agents=AgentCapabilities(
        format="plain_md",
        tool_enforcement="prompt_only",
        sandbox_modes=("auto", "default", "edits", "plan", "yolo"),
        effort_levels=("high", "low", "max", "medium", "xhigh"),
        max_bytes_cap=4096,
    ),
    commands=_NO_CMDS,
    rules=_NO_RULES,
    hooks=UnsupportedHookCaps(kind="unsupported"),
    mcp=UnsupportedMcpCaps(kind="unsupported"),
    plugins=_NO_PLUGINS,
)

CAO_PROFILE = HarnessProfile(
    harness_id=HarnessId.CAO,
    display_name="CLI Agent Orchestrator (CAO)",
    version_pin=VersionPin(
        schema_baseline_version="2.5.4",
        runtime_verified_version="2.5.4",
        pinned_date="2026-11-20",
        provenance="official",
        vendored_schema_ids=("cao/agent_profile.schema.json",),
        mcp_wire_compat="url",
    ),
    paths=paths_map(
        {
            "skills": ScopePaths(
                user=path_templates(
                    "~/.aws/cli-agent-orchestrator/skills",
                    "${CAO_HOME_DIR}/skills",
                ),
                env_overrides=env_vars("CAO_HOME_DIR"),
            ),
            "agents": ScopePaths(
                project=rel_paths("cao-profiles"),
                user=path_templates(
                    "~/.aws/cli-agent-orchestrator/agent-store",
                    "${CAO_HOME_DIR}/agent-store",
                ),
                env_overrides=env_vars("CAO_HOME_DIR", "CAO_AGENTS_DIR"),
            ),
            "settings": ScopePaths(
                user=path_templates("~/.aws/cli-agent-orchestrator/.env", "${CAO_HOME_DIR}/.env"),
                env_overrides=env_vars("CAO_HOME_DIR", "CAO_TMUX_HISTORY_LIMIT"),
                is_secret_bearing=True,
            ),
        }
    ),
    skills=SkillCapabilities(frontmatter_profile="spec_6key", closed_frontmatter=False),
    agents=AgentCapabilities(
        format="md_yaml",
        tool_enforcement="native",
        sandbox_modes=("acceptEdits", "auto", "bypassPermissions", "default", "plan"),
        effort_levels=("high", "low", "medium", "xhigh"),
        max_bytes_cap=1_000_000,
    ),
    commands=_NO_CMDS,
    rules=_NO_RULES,
    hooks=UnsupportedHookCaps(kind="unsupported"),
    mcp=YamlInlineMcpCaps(
        kind="yaml_inline",
        top_key="mcpServers",
        transports=("stdio", "http", "sse"),
        remote_url_key="url",
        permission_surface="inline_profile",
        requires_zero_secret_env_headers=True,
        max_headers=32,
    ),
    plugins=_NO_PLUGINS,
)

KIMI_ORCH_PROFILES: tuple[HarnessProfile, ...] = (KIMI_PROFILE, NTM_PROFILE, CAO_PROFILE)

__all__ = [
    "CAO_PROFILE",
    "KIMI_ORCH_PROFILES",
    "KIMI_PROFILE",
    "NTM_PROFILE",
]
