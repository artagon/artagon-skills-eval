"""Unit tests for v2 types, capability algebra, policies, and per-target metadata contracts."""

from __future__ import annotations

from collections.abc import Mapping

import pytest
from pydantic import SecretStr, ValidationError

from artagon_agent_gen import (
    AgentTemplate,
    Capabilities,
    EnvRefValue,
    FullWritePolicy,
    HarnessId,
    LiteralSecretValue,
    MarkdownRoleBody,
    ReadOnlyPolicy,
    RestrictedWritePolicy,
    SseMcpServer,
    StdioMcpServer,
    StreamableHttpMcpServer,
    agent,
    pmap_from,
    project_capabilities,
)
from artagon_agent_gen.domain.agents import (
    AntigravityTargetConfig,
    CaoClaudeConfig,
    CaoProfileConfig,
    ClaudeCliJsonConfig,
    ClaudeExperimentalConfig,
    ClaudePluginConfig,
    ClaudeStandaloneConfig,
    CodexTargetConfig,
    CopilotTargetConfig,
    DirList,
    FileEdit,
    FileGlob,
    FileRead,
    FileSearch,
    FileWrite,
    GeminiTargetConfig,
    McpTool,
    NativeToolEscapeHatch,
    NotebookEdit,
    NtmLanesDefaults,
    NtmPersonaConfig,
    OpenCodeTargetConfig,
    ShellExec,
    SubagentSpawn,
    UserPrompt,
    WebFetch,
    WebSearch,
    capability_access,
    derive_cao_permission_mode,
    derive_claude_disallowed_tools,
    derive_codex_sandbox_mode,
    derive_opencode_permissions,
    is_mutating_capability,
)
from artagon_agent_gen.domain.primitives import (
    RawAgentSlug,
    RawEnvVarName,
    RawKebabSlug,
    RawSafeRelPath,
)


def test_frozen_model_and_persistent_map_immutability() -> None:
    cfg = CopilotTargetConfig(metadata=pmap_from({"team": "platform"}))
    assert isinstance(cfg.metadata, Mapping)
    assert cfg.metadata["team"] == "platform"
    with pytest.raises(TypeError):
        cfg.metadata["team"] = "mutated"  # type: ignore[index]
    with pytest.raises(ValidationError):
        cfg.user_invocable = False  # type: ignore[misc]
    dumped = cfg.model_dump(mode="json")
    assert dumped["metadata"] == {"team": "platform"}


@pytest.mark.parametrize(
    "bad_slug",
    ["", "Upper", "bad_slug", "-leading", "trailing-", "double--dash", "a" * 65],
)
def test_kebab_slug_rejects_invalid_values(bad_slug: str) -> None:
    with pytest.raises(ValidationError):
        AgentTemplate.model_validate(
            {
                "slug": bad_slug,
                "description": "Valid description.",
                "body": {"kind": "markdown", "markdown": "Valid role."},
            }
        )


@pytest.mark.parametrize(
    "bad_path",
    ["/abs/path", "../escape", "a/../b", "a/./b", "a//b", "~/home", r"win\path", "/Users/alice/x"],
)
def test_safe_rel_path_rejects_unsafe_paths(bad_path: str) -> None:
    with pytest.raises(ValidationError):
        ClaudePluginConfig.model_validate({"scope": "plugin", "output_path": bad_path})


def test_lf_text_and_machine_local_paths_rejected() -> None:
    with pytest.raises(ValidationError, match="CR/CRLF"):
        MarkdownRoleBody(kind="markdown", markdown="line1\r\nline2")
    with pytest.raises(ValidationError, match="Control characters"):
        MarkdownRoleBody(kind="markdown", markdown="bad\x07bell")
    with pytest.raises(ValidationError, match=r"machine-local|Machine-local"):
        MarkdownRoleBody(kind="markdown", markdown="Read /Users/alice/secret.txt")
    with pytest.raises(ValidationError, match="Control characters"):
        AgentTemplate(
            slug=RawAgentSlug("clean"),
            description="line1\nline2",
            body=MarkdownRoleBody(kind="markdown", markdown="Valid body."),
        )


def test_disabled_research_mcp_servers_rejected() -> None:
    for server in ("google-devknowledge", "gemini-search"):
        with pytest.raises(ValidationError, match="disabled by fleet policy"):
            McpTool.model_validate({"kind": "mcp_tool", "server": server, "tool_or_glob": "*"})


def test_capability_access_and_cross_harness_projections() -> None:
    caps = (
        Capabilities.read_only_fs()
        | Capabilities.shell_ro("qmd")
        | Capabilities.web()
        | Capabilities.subagents("helper")
        | Capabilities.user_prompt()
        | Capabilities.mcp("qmd", "query", "get", access="read")
    ).to_tuple()

    assert capability_access(FileRead(kind="file_read")) == "read"
    assert capability_access(FileWrite(kind="file_write")) == "write"
    assert capability_access(ShellExec(kind="shell_exec", mode="read_only")) == "exec"
    assert capability_access(ShellExec(kind="shell_exec", mode="read_write")) == "write"
    assert is_mutating_capability(FileEdit(kind="file_edit")) is True
    assert is_mutating_capability(NotebookEdit(kind="notebook_edit")) is True
    assert is_mutating_capability(ShellExec(kind="shell_exec", mode="read_only")) is False

    assert project_capabilities(caps, HarnessId.CLAUDE) == (
        "Read",
        "Grep",
        "Glob",
        "Bash",
        "WebSearch",
        "WebFetch",
        "Agent",
        "AskUserQuestion",
        "mcp__qmd__query",
        "mcp__qmd__get",
    )
    assert project_capabilities(caps, HarnessId.COPILOT) == (
        "read",
        "search",
        "execute",
        "web",
        "agent",
        "qmd/query",
        "qmd/get",
    )
    assert project_capabilities(caps, HarnessId.ANTIGRAVITY) == (
        "view_file",
        "grep_search",
        "find_by_name",
        "list_dir",
        "run_command",
        "search_web",
        "read_url_content",
        "invoke_subagent",
        "ask_question",
    )
    assert project_capabilities(caps, HarnessId.OPENCODE) == (
        "read",
        "grep",
        "glob",
        "bash",
        "websearch",
        "webfetch",
        "task",
        "qmd_query",
        "qmd_get",
    )
    assert project_capabilities(caps, HarnessId.GEMINI) == (
        "read_file",
        "grep_search",
        "glob",
        "list_directory",
        "run_shell_command",
        "google_web_search",
        "web_fetch",
        "mcp_qmd_query",
        "mcp_qmd_get",
    )
    assert project_capabilities(caps, HarnessId.CAO) == (
        "fs_read",
        "fs_list",
        "execute_bash",
        "web_fetch",
        "@qmd/query",
        "@qmd/get",
    )
    assert project_capabilities(caps, HarnessId.CODEX) == ()
    assert project_capabilities(caps, HarnessId.NTM) == ()

    # Wildcard MCP and escape hatch projection
    extra = (
        McpTool(kind="mcp_tool", server=RawKebabSlug("docs"), tool_or_glob="*"),
        NativeToolEscapeHatch(
            kind="native_tool",
            harness=HarnessId.CLAUDE,
            raw_name="LSP",
            access="read",
        ),
    )
    assert project_capabilities(extra, HarnessId.CLAUDE) == ("mcp__docs__*", "LSP")
    assert project_capabilities(extra, HarnessId.CAO) == ("@docs",)
    assert project_capabilities(extra, HarnessId.COPILOT) == ("docs/*",)


@pytest.mark.parametrize(
    "bad_cap",
    [
        FileWrite(kind="file_write"),
        FileEdit(kind="file_edit"),
        NotebookEdit(kind="notebook_edit"),
        ShellExec(kind="shell_exec", mode="read_write"),
        McpTool(kind="mcp_tool", server=RawKebabSlug("qmd"), tool_or_glob="update", access="write"),
        NativeToolEscapeHatch(
            kind="native_tool",
            harness=HarnessId.CLAUDE,
            raw_name="Write",
            access="write",
        ),
    ],
)
def test_read_only_policy_rejects_mutating_capabilities(bad_cap: object) -> None:
    with pytest.raises(ValidationError, match="ReadOnlyPolicy forbids"):
        AgentTemplate(
            slug=RawAgentSlug("ro-agent"),
            description="Read-only agent.",
            policy=ReadOnlyPolicy(kind="read_only"),
            capabilities=(FileRead(kind="file_read"), bad_cap),  # type: ignore[arg-type]
            body=MarkdownRoleBody(kind="markdown", markdown="Read only."),
        )


def test_read_only_policy_no_shell_rejects_ro_shell_and_derives_denies() -> None:
    policy = ReadOnlyPolicy(kind="read_only", allow_read_only_shell=False)
    with pytest.raises(ValidationError, match="forbids shell execution"):
        AgentTemplate(
            slug=RawAgentSlug("no-shell"),
            description="No shell agent.",
            policy=policy,
            capabilities=(ShellExec(kind="shell_exec", mode="read_only"),),
            body=MarkdownRoleBody(kind="markdown", markdown="No shell."),
        )
    assert derive_claude_disallowed_tools(policy) == ("Write", "Edit", "NotebookEdit", "Bash")
    assert derive_codex_sandbox_mode(policy) == "read-only"
    assert derive_cao_permission_mode(policy) == "plan"
    assert dict(derive_opencode_permissions((FileRead(kind="file_read"),), policy)) == {
        "read": "allow",
        "edit": "deny",
        "bash": "deny",
    }


def test_restricted_and_full_write_policies() -> None:
    with pytest.raises(ValidationError, match="overlap deny_globs"):
        RestrictedWritePolicy(
            kind="restricted_write",
            writable_globs=(RawSafeRelPath(".git/**"),),
        )

    scoped = RestrictedWritePolicy(
        kind="restricted_write",
        writable_globs=(RawSafeRelPath("docs/**"),),
        allow_shell_write=False,
    )
    with pytest.raises(ValidationError, match="forbids read_write shell_exec"):
        AgentTemplate(
            slug=RawAgentSlug("writer"),
            description="Scoped docs writer.",
            policy=scoped,
            capabilities=(
                FileWrite(kind="file_write"),
                ShellExec(kind="shell_exec", mode="read_write"),
            ),
            body=MarkdownRoleBody(kind="markdown", markdown="Write docs."),
        )
    assert derive_codex_sandbox_mode(scoped) == "workspace-write"
    assert derive_cao_permission_mode(FullWritePolicy(kind="full_write")) == "acceptEdits"


def test_claude_scope_invariants() -> None:
    # Scope-discriminated ADTs reject plugin-forbidden fields structurally via extra="forbid"
    with pytest.raises(ValidationError):
        ClaudePluginConfig.model_validate({"scope": "plugin", "permissionMode": "plan"})
    with pytest.raises(ValidationError):
        ClaudePluginConfig.model_validate({"scope": "plugin", "mcpServers": ["qmd"]})
    with pytest.raises(ValidationError):
        ClaudePluginConfig.model_validate({"scope": "plugin", "hooks": []})
    with pytest.raises(ValidationError):
        ClaudePluginConfig.model_validate({"scope": "plugin", "initialPrompt": "Start now"})
    with pytest.raises(ValidationError):
        ClaudeCliJsonConfig.model_validate({"scope": "cli_json", "color": "blue"})
    with pytest.raises(ValidationError):
        ClaudeCliJsonConfig.model_validate(
            {
                "scope": "cli_json",
                "experimental": ClaudeExperimentalConfig(cacheTtl="5m").model_dump(by_alias=True),
            }
        )
    with pytest.raises(ValidationError, match="max 32"):
        ClaudePluginConfig(
            scope="plugin",
            skills=tuple(RawKebabSlug(f"skill-{i}") for i in range(33)),
        )
    with pytest.raises(ValidationError):
        ClaudePluginConfig(scope="plugin", autoCompactWindow=50_000)

    valid_project = ClaudeStandaloneConfig(
        scope="project",
        permissionMode="plan",
        autoCompactWindow=200_000,
        effort="xhigh",
    )
    assert valid_project.auto_compact_window == 200_000


def test_antigravity_copilot_codex_opencode_gemini_invariants() -> None:
    with pytest.raises(ValidationError):
        AntigravityTargetConfig(model="sonnet")  # type: ignore[arg-type]
    with pytest.raises(ValidationError, match="strictly permits"):
        AntigravityTargetConfig(scope="plugin", emit_tools=True)

    with pytest.raises(ValidationError, match="deprecated"):
        CopilotTargetConfig.model_validate({"infer": True})
    with pytest.raises(ValidationError, match="forbid mcp-servers"):
        CopilotTargetConfig(
            scope="plugin",
            **{
                "mcp-servers": pmap_from(
                    {
                        RawKebabSlug("qmd"): StreamableHttpMcpServer(
                            transport="http",
                            url="http://127.0.0.1:8181/mcp",
                        )
                    }
                )
            },
        )
    with pytest.raises(ValidationError):
        CopilotTargetConfig(max_body_chars=30_001)

    with pytest.raises(ValidationError, match="forbids hardcoded model"):
        CodexTargetConfig(scope="plugin_staged", model="gpt-5.6-sol")
    with pytest.raises(ValidationError, match="forbids per-role tools"):
        CodexTargetConfig.model_validate({"tools": ["Read"]})

    with pytest.raises(ValidationError, match="OpenCode color"):
        OpenCodeTargetConfig(color="magenta")
    assert OpenCodeTargetConfig(color="#112233").color == "#112233"

    with pytest.raises(ValidationError, match="requires agent_card_url"):
        GeminiTargetConfig(kind="remote")


def test_ntm_and_cao_security_invariants() -> None:
    with pytest.raises(ValidationError, match="omit model"):
        NtmPersonaConfig(agent_type="agy", model="gemini-pro")
    with pytest.raises(ValidationError, match=r"omit lanes_defaults\.model"):
        NtmLanesDefaults(key="agy", model="gemini-pro")
    with pytest.raises(ValidationError, match="forbidden NTM transport token"):
        (
            agent("reviewer", "Read-only reviewer.")
            .with_markdown("Call send_message when finished.")
            .with_ntm(NtmPersonaConfig())
            .build()
        )

    # CAO rejects retired providers, deprecated keys, literal secrets, hop-by-hop headers, loopback /mcp/ops Auth
    for retired in ("q_cli", "gemini_cli", "peer", "retired"):
        with pytest.raises(ValidationError):
            CaoProfileConfig(provider=retired)  # type: ignore[arg-type]
    with pytest.raises(ValidationError, match="autoApproveTools"):
        CaoProfileConfig.model_validate({"autoApproveTools": ["fs_read"]})
    with pytest.raises(ValidationError, match="x-cao-source-stem"):
        CaoProfileConfig.model_validate({"x-cao-source-stem": "foo"})
    with pytest.raises(ValidationError, match="ephemeral name pattern"):
        CaoProfileConfig(name_override="Claude-reviewer-a1b2")
    with pytest.raises(ValidationError, match="Hop-by-hop"):
        StreamableHttpMcpServer(
            transport="http",
            url="http://127.0.0.1:8181/mcp",
            headers=pmap_from({"Host": EnvRefValue(kind="env_ref", env_var=RawEnvVarName("H"))}),
        )
    with pytest.raises(ValidationError, match=r"LiteralSecretValue|zero-secret|EnvRefValue"):
        CaoProfileConfig(
            provider="claude_code",
            mcpServers=pmap_from(
                {
                    RawKebabSlug("docs"): StreamableHttpMcpServer(
                        transport="http",
                        url="http://127.0.0.1:8181/mcp",
                        headers=pmap_from(
                            {
                                "Authorization": LiteralSecretValue(
                                    kind="literal_secret",
                                    value=SecretStr("Bearer secret123"),
                                )
                            }
                        ),
                    )
                }
            ),
        )
    with pytest.raises(ValidationError, match=r"loopback /mcp/ops"):
        CaoProfileConfig(
            provider="claude_code",
            mcpServers=pmap_from(
                {
                    RawKebabSlug("ops"): StreamableHttpMcpServer(
                        transport="http",
                        url="http://127.0.0.1:9889/mcp/ops",
                        headers=pmap_from(
                            {
                                "Authorization": EnvRefValue(
                                    kind="env_ref",
                                    env_var=RawEnvVarName("OPS_TOKEN"),
                                )
                            }
                        ),
                    )
                }
            ),
        )
    with pytest.raises(ValidationError, match=r"reserved CAO_\*"):
        CaoProfileConfig(
            provider="codex",
            mcpServers=pmap_from(
                {
                    RawKebabSlug("docs"): StreamableHttpMcpServer(
                        transport="http",
                        url="https://example.invalid/mcp",
                        headers=pmap_from(
                            {
                                "Authorization": EnvRefValue(
                                    kind="env_ref",
                                    env_var=RawEnvVarName("CAO_TOKEN"),
                                )
                            }
                        ),
                    )
                }
            ),
        )
    with pytest.raises(ValidationError, match="requires bypassPermissions"):
        CaoProfileConfig(
            provider="codex",
            codexConfig=pmap_from({"default_tools_approval_mode": "auto"}),
        )

    # Valid CAO profile with stdio + http + sse MCP + separate transport_appendix works alongside NTM!
    spec = (
        agent("reviewer", "Read-only adversarial reviewer.")
        .with_capabilities(Capabilities.read_only_fs())
        .with_markdown("Audit code for defects. Never edit files.")
        .with_ntm(NtmPersonaConfig())
        .with_cao(
            CaoProfileConfig(
                provider="claude_code",
                role="reviewer",
                claudeConfig=CaoClaudeConfig(effort="high"),
                mcpServers=pmap_from(
                    {
                        RawKebabSlug("ast-grep"): StdioMcpServer(
                            transport="stdio", command="ast-grep-mcp-server"
                        ),
                        RawKebabSlug("serena"): StreamableHttpMcpServer(
                            transport="http", url="http://127.0.0.1:9871/mcp"
                        ),
                        RawKebabSlug("events"): SseMcpServer(
                            transport="sse", url="https://events.example.invalid/sse"
                        ),
                    }
                ),
                transport_appendix="Report findings via send_message to the supervisor.",
            )
        )
        .build()
    )
    assert HarnessId.NTM in spec.targets
    assert HarnessId.CAO in spec.targets
    assert len(spec.capabilities) == 4
    assert isinstance(spec.capabilities[3], DirList)
    assert WebSearch(kind="web_search") != WebFetch(kind="web_fetch")
    assert SubagentSpawn(kind="subagent_spawn").kind == "subagent_spawn"
    assert UserPrompt(kind="user_prompt").kind == "user_prompt"
    assert FileGlob(kind="file_glob").kind == "file_glob"
    assert FileSearch(kind="file_search").kind == "file_search"
