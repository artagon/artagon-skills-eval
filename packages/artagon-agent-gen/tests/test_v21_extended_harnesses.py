"""Comprehensive v2.1 tests for extended MCP emitters (6) and extended agent emitters (2)."""

from __future__ import annotations

import ast
import json
import os
import stat
import subprocess
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import cast

import pytest
from pydantic import SecretStr

from artagon_agent_gen.domain.agents.builder import agent, agent_bundle
from artagon_agent_gen.domain.agents.capabilities import (
    FileEdit,
    FileRead,
    McpTool,
    ShellExec,
)
from artagon_agent_gen.domain.agents.policies import FullWritePolicy, RestrictedWritePolicy
from artagon_agent_gen.domain.agents.targets.antigravity import AntigravityTargetConfig
from artagon_agent_gen.domain.collections import PersistentMap, pmap_empty, pmap_from
from artagon_agent_gen.domain.config.drift import DriftKind
from artagon_agent_gen.domain.config.scope import PinnedRootId, ProjectScope, UserScope
from artagon_agent_gen.domain.errors import DomainError, ExitCode, ReasonCode
from artagon_agent_gen.domain.harnesses.ids import (
    ACTIVE_AGENT_TARGETS,
    ACTIVE_MCP_TARGETS,
    HarnessId,
)
from artagon_agent_gen.domain.hooks.models import OperatorTrustContext
from artagon_agent_gen.domain.mcp.catalog import (
    McpPresetDefinition,
    McpToolGroupEntry,
    McpToolGroupsCatalog,
)
from artagon_agent_gen.domain.mcp.policy import (
    ActiveMcpServerKey,
    McpAccessMode,
    McpPolicyPreset,
    McpPolicySpec,
)
from artagon_agent_gen.domain.mcp.servers import (
    McpServerSpec,
    McpTimeouts,
    McpToolFilter,
    SseMcpServer,
    StdioMcpServer,
    StreamableHttpMcpServer,
)
from artagon_agent_gen.domain.primitives import (
    RawEnvVarName,
    RawMcpArgStr,
    RawMcpCommandStr,
    RawMcpHeaderName,
    RawMcpServerKey,
    RawMcpToolPattern,
    RawSafeRelPath,
)
from artagon_agent_gen.domain.security.secrets import EnvRefValue, LiteralSecretValue
from artagon_agent_gen.ports.emitter import ConfigMergeEmitter, PermissionView
from artagon_agent_gen.shell.bootstrap import build_app_context
from artagon_agent_gen.shell.jinja import StrictJinjaTemplateAdapter
from artagon_agent_gen.shell.loaders.mcp import load_tool_groups_catalog, strict_yaml_loads
from artagon_agent_gen.shell.mcp import (
    ALL_MCP_PROVIDERS,
    EXTENDED_ONLY_MCP_PROVIDERS,
    AntigravityIdeMcpEmitter,
    AnyMcpProviderId,
    CursorMcpEmitter,
    ExtendedOnlyMcpProviderId,
    GeminiMcpEmitter,
    McpEmitSpec,
    OpenCodeMcpEmitter,
    QwenMcpEmitter,
    WindsurfMcpEmitter,
    check_mcp,
    get_mcp_emitter,
    parse_extended_mcp_provider,
    plan_mcp_sync,
    print_mcp_permissions,
    sync_mcp,
)
from artagon_agent_gen.shell.targets import (
    AGENT_EMITTER_REGISTRY,
    ALL_AGENT_EMITTER_REGISTRY,
    EXTENDED_AGENT_EMITTER_REGISTRY,
    AntigravityEmitter,
    AntigravityIdeEmitter,
    CursorEmitter,
    CursorTargetConfig,
    compile_agent_for_target,
    compile_bundle_extras_for_target,
    get_agent_emitter,
)
from artagon_agent_gen.shims.parsing import split_frontmatter

from ._support.fakes.env_git import FrozenEnvFake, StaticGitFake
from ._support.fakes.filesystem import InMemoryFilesystemFake

PACKAGE_ROOT = Path(__file__).resolve().parents[1]


class _FlatTemplatePort:
    """Minimal TemplatePort without RichTemplateRenderer for flat-vars fallback testing."""

    def render(self, template: str, variables: Mapping[str, str]) -> str:
        out = template
        for key, value in variables.items():
            out = out.replace(f"{{{{ {key} }}}}", value)
        return out


def _make_stdio_and_http_servers() -> PersistentMap[ActiveMcpServerKey, McpServerSpec]:
    return pmap_from(
        {
            RawMcpServerKey("context7"): StreamableHttpMcpServer(
                transport="http",
                url="http://127.0.0.1:8090/servers/context7/mcp",
                bearer_token_env_var=RawEnvVarName("CONTEXT7_TOKEN"),
                headers=pmap_from(
                    {
                        RawMcpHeaderName("X-Client"): EnvRefValue(
                            kind="env_ref", env_var=RawEnvVarName("ARTAGON_CLIENT_ID")
                        )
                    }
                ),
                timeouts=McpTimeouts(tool_timeout_sec=45),
            ),
            RawMcpServerKey("github"): StdioMcpServer(
                transport="stdio",
                command=RawMcpCommandStr("github-mcp-server"),
                args=(RawMcpArgStr("stdio"),),
                env=pmap_from(
                    {
                        RawEnvVarName("GITHUB_TOKEN"): EnvRefValue(
                            kind="env_ref", env_var=RawEnvVarName("GITHUB_PERSONAL_ACCESS_TOKEN")
                        )
                    }
                ),
                cwd=RawSafeRelPath("workspace"),
                timeouts=McpTimeouts(tool_timeout_ms=15_000),
            ),
        }
    )


def _make_sse_server_map() -> PersistentMap[ActiveMcpServerKey, McpServerSpec]:
    return pmap_from(
        {
            RawMcpServerKey("events"): SseMcpServer(
                transport="sse",
                url="http://127.0.0.1:64342/sse",
                headers=pmap_from(
                    {
                        RawMcpHeaderName("X-Trace"): EnvRefValue(
                            kind="env_ref", env_var=RawEnvVarName("TRACE_KEY")
                        )
                    }
                ),
                timeouts=McpTimeouts(request_timeout_ms=12_000),
            )
        }
    )


def _make_secret_canary_servers() -> tuple[
    PersistentMap[ActiveMcpServerKey, McpServerSpec], tuple[str, ...]
]:
    canaries = (
        "CANARY_EXT_ENV_ALPHA_1111",
        "CANARY_EXT_ARG_BETA_2222",
        "CANARY_EXT_HDR_GAMMA_3333",
        "CANARY_EXT_URL_DELTA_4444",
    )
    servers: PersistentMap[ActiveMcpServerKey, McpServerSpec] = pmap_from(
        {
            RawMcpServerKey("local-secret"): StdioMcpServer(
                transport="stdio",
                command=RawMcpCommandStr("demo-mcp"),
                args=(RawMcpArgStr("--token"), RawMcpArgStr(canaries[1])),
                env=pmap_from(
                    {
                        RawEnvVarName("CUSTOM_OPAQUE_SETTING"): LiteralSecretValue(
                            kind="literal_secret", value=SecretStr(canaries[0])
                        )
                    }
                ),
            ),
            RawMcpServerKey("remote-secret"): StreamableHttpMcpServer(
                transport="http",
                url=f"https://mcp.example.invalid/v1?api_key={canaries[3]}",
                headers=pmap_from(
                    {
                        RawMcpHeaderName("X-Custom-Auth"): LiteralSecretValue(
                            kind="literal_secret", value=SecretStr(canaries[2])
                        )
                    }
                ),
            ),
        }
    )
    return servers, canaries


def _parse_frontmatter(text: str) -> tuple[dict[str, object], str]:
    fm_raw, body = split_frontmatter(text)
    parsed = strict_yaml_loads(fm_raw)
    assert isinstance(parsed, dict)
    return cast("dict[str, object]", parsed), body


# ---------------------------------------------------------------------------
# 1. Registry, Alias Resolution, Protocol Compliance & Zero Downcasts
# ---------------------------------------------------------------------------


def test_extended_mcp_registry_aliases_and_zero_downcasts(tmp_path: Path) -> None:
    """Verify all 12 MCP providers dispatch cleanly without breaking the 6 active targets."""
    assert len(ACTIVE_MCP_TARGETS) == 6
    assert len(EXTENDED_ONLY_MCP_PROVIDERS) == 6
    assert len(ALL_MCP_PROVIDERS) == 12
    assert set(ALL_MCP_PROVIDERS) == set(ACTIVE_MCP_TARGETS) | set(EXTENDED_ONLY_MCP_PROVIDERS)

    assert parse_extended_mcp_provider("gemini") is HarnessId.GEMINI
    assert parse_extended_mcp_provider("  AGY-IDE ") is HarnessId.ANTIGRAVITY_IDE
    assert parse_extended_mcp_provider("antigravity-ide") is HarnessId.ANTIGRAVITY_IDE
    assert parse_extended_mcp_provider("cursor") is HarnessId.CURSOR
    assert parse_extended_mcp_provider("windsurf") is HarnessId.WINDSURF
    assert parse_extended_mcp_provider("qwen") is HarnessId.QWEN
    assert parse_extended_mcp_provider("opencode") is HarnessId.OPENCODE
    assert parse_extended_mcp_provider("agy") is HarnessId.ANTIGRAVITY
    assert parse_extended_mcp_provider("grok-build") is HarnessId.GROK
    assert parse_extended_mcp_provider(HarnessId.CURSOR) is HarnessId.CURSOR

    for bad, pattern in (
        ("cao", "standalone MCP config emitter"),
        ("ntm", "not an extended MCP target"),
        ("agent_skills", "not an extended MCP target"),
        ("unknown-harness", "Unknown harness identifier"),
    ):
        with pytest.raises(ValueError, match=pattern):
            parse_extended_mcp_provider(bad)

    root_id = PinnedRootId(dev=1, ino=1, canonical_root=str(tmp_path))
    http_only = pmap_from(
        {
            RawMcpServerKey("context7"): StreamableHttpMcpServer(
                transport="http",
                url="http://127.0.0.1:8090/servers/context7/mcp",
            )
        }
    )
    emit_spec = McpEmitSpec(scope=UserScope(kind="user"), servers=http_only, root_id=root_id)
    for provider in ALL_MCP_PROVIDERS:
        emitter: ConfigMergeEmitter[McpEmitSpec] = get_mcp_emitter(provider)
        assert emitter.harness == provider.value
        assert emitter.surface == "mcp"
        ops = emitter.plan(emit_spec, {}, PermissionView())
        assert ops
        assert all(op.mode == 0o600 and op.is_secret_bearing for op in ops)

    # Empty servers + no existing snapshot emits nothing across all 6 extended emitters
    empty_spec = McpEmitSpec(scope=UserScope(kind="user"), servers=pmap_empty(), root_id=root_id)
    for provider in EXTENDED_ONLY_MCP_PROVIDERS:
        files, warnings = get_mcp_emitter(provider).plan_files(empty_spec, {})
        assert files == ()
        assert warnings == ()

    # Zero emitter isinstance downcasts in _planner.py, pipeline.py, _ext_registry.py
    for mod_name in ("_planner.py", "pipeline.py", "_ext_registry.py"):
        src_path = PACKAGE_ROOT / "src" / "artagon_agent_gen" / "shell" / "mcp" / mod_name
        tree = ast.parse(src_path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id == "isinstance"
                and len(node.args) == 2
            ):
                assert "Emitter" not in ast.unparse(node.args[1])


# ---------------------------------------------------------------------------
# 2. End-to-End Sync, Additive Merge, Drift, 0o600 Clamping & Redaction (All 6)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("provider", "expected_rel", "top_key", "expected_url_key"),
    [
        pytest.param(
            HarnessId.GEMINI, ".gemini/settings.json", "mcpServers", "httpUrl", id="gemini"
        ),
        pytest.param(
            HarnessId.ANTIGRAVITY_IDE,
            ".gemini/config/mcp_config.json",
            "mcpServers",
            "serverUrl",
            id="antigravity_ide",
        ),
        pytest.param(HarnessId.CURSOR, ".cursor/mcp.json", "mcpServers", "url", id="cursor"),
        pytest.param(
            HarnessId.WINDSURF,
            ".codeium/windsurf/mcp_config.json",
            "mcpServers",
            "serverUrl",
            id="windsurf",
        ),
        pytest.param(HarnessId.QWEN, ".qwen/settings.json", "mcpServers", "httpUrl", id="qwen"),
        pytest.param(
            HarnessId.OPENCODE,
            ".config/opencode/opencode.json",
            "mcp",
            "url",
            id="opencode",
        ),
    ],
)
def test_extended_mcp_user_scope_sync_drift_mode_clamping_and_redaction(
    tmp_path: Path,
    provider: ExtendedOnlyMcpProviderId,
    expected_rel: str,
    top_key: str,
    expected_url_key: str,
) -> None:
    """Real-disk sync, additive preservation, 0o600 clamping, drift, and secret redaction."""
    catalog = load_tool_groups_catalog()
    ctx = build_app_context(env=FrozenEnvFake(home=tmp_path), git=StaticGitFake())
    servers = _make_stdio_and_http_servers()

    # Seed pre-existing config at permissive 0o644 with unmanaged key + sibling server
    target_file = tmp_path / expected_rel
    target_file.parent.mkdir(parents=True, exist_ok=True)
    target_file.write_text(
        json.dumps(
            {
                "theme": "dark",
                top_key: {"existing-custom": {"command": "custom-bin"}},
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    os.chmod(target_file, 0o644)

    res = sync_mcp(
        target_root=tmp_path,
        scope=UserScope(kind="user"),
        servers=servers,
        policy=McpPolicySpec(),
        catalog=catalog,
        ctx=ctx,
        providers=(provider,),
    )
    assert res.report.error is None
    assert res.report.written == (RawSafeRelPath(expected_rel),)
    assert stat.S_IMODE(target_file.stat().st_mode) == 0o600

    raw_text = target_file.read_text(encoding="utf-8")
    assert "\r" not in raw_text
    assert raw_text.endswith("\n")
    doc = cast("dict[str, object]", json.loads(raw_text))
    assert doc["theme"] == "dark"
    mcp_map = cast("dict[str, dict[str, object]]", doc[top_key])
    assert "existing-custom" in mcp_map
    assert "context7" in mcp_map
    assert "github" in mcp_map

    http_entry = mcp_map["context7"]
    assert http_entry[expected_url_key] == "http://127.0.0.1:8090/servers/context7/mcp"
    headers = cast("dict[str, str]", http_entry["headers"])
    assert headers["Authorization"] == "Bearer ${CONTEXT7_TOKEN}"
    assert headers["X-Client"] == "${ARTAGON_CLIENT_ID}"

    stdio_entry = mcp_map["github"]
    if provider is HarnessId.OPENCODE:
        assert stdio_entry["type"] == "local"
        assert stdio_entry["command"] == ["github-mcp-server", "stdio"]
        assert stdio_entry["environment"] == {"GITHUB_TOKEN": "${GITHUB_PERSONAL_ACCESS_TOKEN}"}
        assert http_entry["type"] == "remote"
        assert http_entry["timeout"] == 45_000
        assert stdio_entry["timeout"] == 15_000
    else:
        assert stdio_entry["command"] == "github-mcp-server"
        assert stdio_entry["args"] == ["stdio"]
        assert stdio_entry["env"] == {"GITHUB_TOKEN": "${GITHUB_PERSONAL_ACCESS_TOKEN}"}
        assert stdio_entry["cwd"] == "workspace"

    # Read-only check is clean & second sync is idempotent
    clean = check_mcp(
        target_root=tmp_path,
        scope=UserScope(kind="user"),
        servers=servers,
        policy=McpPolicySpec(),
        catalog=catalog,
        ctx=ctx,
        providers=(provider,),
    )
    assert clean.clean is True
    assert clean.exit_code is ExitCode.OK

    second = sync_mcp(
        target_root=tmp_path,
        scope=UserScope(kind="user"),
        servers=servers,
        policy=McpPolicySpec(),
        catalog=catalog,
        ctx=ctx,
        providers=(provider,),
    )
    assert second.report.written == ()
    assert second.report.unchanged == (RawSafeRelPath(expected_rel),)

    # Mutating file triggers MODIFIED drift (exit 10)
    target_file.write_text(json.dumps({top_key: {}}) + "\n", encoding="utf-8")
    os.chmod(target_file, 0o600)
    drifted = check_mcp(
        target_root=tmp_path,
        scope=UserScope(kind="user"),
        servers=servers,
        policy=McpPolicySpec(),
        catalog=catalog,
        ctx=ctx,
        providers=(provider,),
    )
    assert drifted.clean is False
    assert drifted.exit_code is ExitCode.DRIFT
    assert drifted.drift.entries[0].kind is DriftKind.MODIFIED

    # Dry-run redaction: ZERO canary leakage across env/environment, args/command, headers, URLs
    canary_servers, canaries = _make_secret_canary_servers()
    dry = sync_mcp(
        target_root=tmp_path / "nonexistent-staging",
        scope=UserScope(kind="user"),
        servers=canary_servers,
        policy=McpPolicySpec(),
        catalog=catalog,
        ctx=ctx,
        providers=(provider,),
        dry_run=True,
    )
    preview_dump = json.dumps(dry.to_dict(), sort_keys=True)
    for canary in canaries:
        assert canary not in preview_dump, f"Secret canary leaked for {provider.value}: {canary}"
    assert "<redacted>" in preview_dump


def test_gemini_and_qwen_support_http_and_sse_wire_keys_and_tool_filters(tmp_path: Path) -> None:
    """Gemini and Qwen emit httpUrl for HTTP, url for SSE, timeout ms, includeTools/excludeTools."""
    catalog = load_tool_groups_catalog()
    ctx = build_app_context(
        fs=InMemoryFilesystemFake(),
        env=FrozenEnvFake(home=tmp_path),
        git=StaticGitFake(),
        trust_project_stdio_mcp=True,
    )
    servers: PersistentMap[ActiveMcpServerKey, McpServerSpec] = pmap_from(
        {
            RawMcpServerKey("docs"): StreamableHttpMcpServer(
                transport="http",
                url="https://docs.example.invalid/mcp",
                timeouts=McpTimeouts(tool_timeout_sec=30),
                tool_filter=McpToolFilter(
                    enabled_tools=(RawMcpToolPattern("search"),),
                    disabled_tools=(RawMcpToolPattern("delete"),),
                ),
            ),
            RawMcpServerKey("events"): SseMcpServer(
                transport="sse",
                url="http://127.0.0.1:64342/sse",
                timeouts=McpTimeouts(request_timeout_ms=9_000),
            ),
        }
    )
    for provider, rel in (
        (HarnessId.GEMINI, ".gemini/settings.json"),
        (HarnessId.QWEN, ".qwen/settings.json"),
    ):
        outcome = sync_mcp(
            target_root=tmp_path,
            scope=ProjectScope(kind="project"),
            servers=servers,
            policy=McpPolicySpec(),
            catalog=catalog,
            ctx=ctx,
            providers=(provider,),
        )
        assert outcome.report.written == (RawSafeRelPath(rel),)
        planned_doc = cast("dict[str, object]", json.loads(outcome.planned.plan.files[0].content))
        mcp_servers = cast("dict[str, dict[str, object]]", planned_doc["mcpServers"])
        assert mcp_servers["docs"]["httpUrl"] == "https://docs.example.invalid/mcp"
        assert "url" not in mcp_servers["docs"]
        assert mcp_servers["docs"]["timeout"] == 30_000
        assert mcp_servers["docs"]["includeTools"] == ["search"]
        assert mcp_servers["docs"]["excludeTools"] == ["delete"]
        assert mcp_servers["events"]["url"] == "http://127.0.0.1:64342/sse"
        assert "httpUrl" not in mcp_servers["events"]
        assert mcp_servers["events"]["timeout"] == 9_000


def test_antigravity_ide_project_paths_tool_filters_and_permission_snippet(tmp_path: Path) -> None:
    """Antigravity IDE uses .agents/mcp_config.json, mutually exclusive filters, and snippets."""
    catalog = load_tool_groups_catalog()
    ctx = build_app_context(
        fs=InMemoryFilesystemFake(),
        env=FrozenEnvFake(home=tmp_path),
        git=StaticGitFake(),
        trust_project_stdio_mcp=True,
    )
    servers: PersistentMap[ActiveMcpServerKey, McpServerSpec] = pmap_from(
        {
            RawMcpServerKey("allow-only"): StreamableHttpMcpServer(
                transport="http",
                url="http://127.0.0.1:8090/a",
                tool_filter=McpToolFilter(
                    enabled_tools=(RawMcpToolPattern("read_doc"),),
                    disabled_tools=(RawMcpToolPattern("write_doc"),),
                ),
            ),
            RawMcpServerKey("deny-only"): StdioMcpServer(
                transport="stdio",
                command=RawMcpCommandStr("demo-mcp"),
                tool_filter=McpToolFilter(disabled_tools=(RawMcpToolPattern("drop_all"),)),
            ),
        }
    )
    res = sync_mcp(
        target_root=tmp_path,
        scope=ProjectScope(kind="project"),
        servers=servers,
        policy=McpPolicySpec(),
        catalog=catalog,
        ctx=ctx,
        providers=(HarnessId.ANTIGRAVITY_IDE,),
    )
    assert res.report.written == (RawSafeRelPath(".agents/mcp_config.json"),)
    doc = cast(
        "dict[str, dict[str, dict[str, object]]]", json.loads(res.planned.plan.files[0].content)
    )
    allow_entry = doc["mcpServers"]["allow-only"]
    assert allow_entry["serverUrl"] == "http://127.0.0.1:8090/a"
    assert allow_entry["enabled_tools"] == ["read_doc"]
    assert "disabled_tools" not in allow_entry
    deny_entry = doc["mcpServers"]["deny-only"]
    assert deny_entry["disabled_tools"] == ["drop_all"]
    assert "enabled_tools" not in deny_entry

    # Permission snippet rendering for antigravity_ide
    perms = print_mcp_permissions(
        policy=McpPolicySpec(preset=McpPolicyPreset.DEVELOPER),
        servers=("github", "context7"),
        catalog=catalog,
        trusted=True,
        providers=(HarnessId.ANTIGRAVITY_IDE,),
    )
    snippet = perms.snippets[cast("HarnessId", HarnessId.ANTIGRAVITY_IDE)]
    assert "Antigravity IDE" in snippet
    assert "disabled_tools" in snippet


# ---------------------------------------------------------------------------
# 3. Explicit Fail-Closed Security & Policy Gates
# ---------------------------------------------------------------------------


def test_windsurf_fail_closed_project_scope_and_max_tools_cap(tmp_path: Path) -> None:
    """Windsurf refuses ProjectScope (ExitCode.POLICY) and >100 resolved tools (ExitCode.POLICY)."""
    catalog = load_tool_groups_catalog()
    ctx = build_app_context(
        fs=InMemoryFilesystemFake(),
        env=FrozenEnvFake(home=tmp_path),
        git=StaticGitFake(),
        trust_project_stdio_mcp=True,
    )
    http_servers = pmap_from(
        {
            RawMcpServerKey("context7"): StreamableHttpMcpServer(
                transport="http",
                url="http://127.0.0.1:8090/servers/context7/mcp",
            )
        }
    )

    # 1. ProjectScope refusal via sync_mcp and direct emitter
    with pytest.raises(DomainError) as proj_err:
        sync_mcp(
            target_root=tmp_path,
            scope=ProjectScope(kind="project"),
            servers=http_servers,
            policy=McpPolicySpec(),
            catalog=catalog,
            ctx=ctx,
            providers=(HarnessId.WINDSURF,),
        )
    assert proj_err.value.exit_code is ExitCode.POLICY
    assert proj_err.value.reason_code is ReasonCode.POLICY_VIOLATION

    emitter = WindsurfMcpEmitter()
    with pytest.raises(DomainError) as path_err:
        emitter.target_paths(ProjectScope(kind="project"))
    assert path_err.value.exit_code is ExitCode.POLICY
    assert path_err.value.reason_code is ReasonCode.POLICY_VIOLATION

    # 2. Custom catalog with exactly 100 tools succeeds, 101 tools fails closed
    def _catalog_with_n_tools(count: int) -> McpToolGroupsCatalog:
        tools = tuple(RawMcpToolPattern(f"tool_{idx:03d}") for idx in range(count))
        return McpToolGroupsCatalog(
            presets=pmap_from(
                {McpPolicyPreset.DEVELOPER: McpPresetDefinition(default=McpAccessMode.READ_ONLY)}
            ),
            servers=pmap_from({RawMcpServerKey("big-srv"): McpToolGroupEntry(read=tools)}),
        )

    big_servers = pmap_from(
        {
            RawMcpServerKey("big-srv"): StreamableHttpMcpServer(
                transport="http",
                url="http://127.0.0.1:8090/big",
            )
        }
    )
    ok_100 = sync_mcp(
        target_root=tmp_path,
        scope=UserScope(kind="user"),
        servers=big_servers,
        policy=McpPolicySpec(preset=McpPolicyPreset.DEVELOPER),
        catalog=_catalog_with_n_tools(100),
        ctx=ctx,
        providers=(HarnessId.WINDSURF,),
    )
    assert ok_100.report.error is None

    with pytest.raises(DomainError) as cap_err:
        sync_mcp(
            target_root=tmp_path,
            scope=UserScope(kind="user"),
            servers=big_servers,
            policy=McpPolicySpec(preset=McpPolicyPreset.DEVELOPER),
            catalog=_catalog_with_n_tools(101),
            ctx=ctx,
            providers=(HarnessId.WINDSURF,),
        )
    assert cap_err.value.exit_code is ExitCode.POLICY
    assert cap_err.value.reason_code is ReasonCode.POLICY_VIOLATION
    assert cap_err.value.details["resolved_tools"] == 101
    assert cap_err.value.details["max_tools_cap"] == 100

    # Disabling 1 tool in tool_filter brings 101 -> 100 and succeeds
    trimmed_servers = pmap_from(
        {
            RawMcpServerKey("big-srv"): StreamableHttpMcpServer(
                transport="http",
                url="http://127.0.0.1:8090/big",
                tool_filter=McpToolFilter(disabled_tools=(RawMcpToolPattern("tool_100"),)),
            )
        }
    )
    ok_trimmed = sync_mcp(
        target_root=tmp_path,
        scope=UserScope(kind="user"),
        servers=trimmed_servers,
        policy=McpPolicySpec(preset=McpPolicyPreset.DEVELOPER),
        catalog=_catalog_with_n_tools(101),
        ctx=ctx,
        providers=(HarnessId.WINDSURF,),
    )
    assert ok_trimmed.report.error is None
    doc = cast(
        "dict[str, dict[str, dict[str, object]]]",
        json.loads(ok_trimmed.planned.plan.files[0].content),
    )
    assert doc["mcpServers"]["big-srv"]["disabledTools"] == ["tool_100"]

    # Explicit enabled_tools list with 101 entries fails even with render_permissions=False
    explicit_101 = pmap_from(
        {
            RawMcpServerKey("explicit-big"): StreamableHttpMcpServer(
                transport="http",
                url="http://127.0.0.1:8090/explicit",
                tool_filter=McpToolFilter(
                    enabled_tools=tuple(RawMcpToolPattern(f"fn_{i:03d}") for i in range(101))
                ),
            )
        }
    )
    with pytest.raises(DomainError) as filter_cap_err:
        sync_mcp(
            target_root=tmp_path,
            scope=UserScope(kind="user"),
            servers=explicit_101,
            policy=McpPolicySpec(),
            catalog=catalog,
            ctx=ctx,
            providers=(HarnessId.WINDSURF,),
            render_permissions=False,
        )
    assert filter_cap_err.value.exit_code is ExitCode.POLICY
    assert filter_cap_err.value.reason_code is ReasonCode.POLICY_VIOLATION

    # Disabled server (enabled=False), empty enabled_tools=(), wildcard enabled_tools=("*",),
    # and stdio disabledTools all handled accurately under cap
    edge_servers: PersistentMap[ActiveMcpServerKey, McpServerSpec] = pmap_from(
        {
            RawMcpServerKey("big-srv"): StreamableHttpMcpServer(
                transport="http",
                url="http://127.0.0.1:8090/big",
                enabled=False,
            ),
            RawMcpServerKey("empty-allow"): StdioMcpServer(
                transport="stdio",
                command=RawMcpCommandStr("bare-mcp"),
                tool_filter=McpToolFilter(
                    enabled_tools=(),
                    disabled_tools=(RawMcpToolPattern("blocked"),),
                ),
            ),
            RawMcpServerKey("wildcard-srv"): StreamableHttpMcpServer(
                transport="http",
                url="http://127.0.0.1:8090/wild",
                tool_filter=McpToolFilter(enabled_tools=(RawMcpToolPattern("*"),)),
            ),
        }
    )
    ok_disabled = sync_mcp(
        target_root=tmp_path,
        scope=UserScope(kind="user"),
        servers=edge_servers,
        policy=McpPolicySpec(preset=McpPolicyPreset.DEVELOPER),
        catalog=_catalog_with_n_tools(150),
        ctx=ctx,
        providers=(HarnessId.WINDSURF,),
    )
    assert ok_disabled.report.error is None
    edge_doc = cast(
        "dict[str, dict[str, dict[str, object]]]",
        json.loads(ok_disabled.planned.plan.files[0].content),
    )
    assert edge_doc["mcpServers"]["empty-allow"]["disabledTools"] == ["blocked"]
    assert "args" not in edge_doc["mcpServers"]["empty-allow"]


def test_opencode_options_and_minimal_stdio_across_extended_emitters(tmp_path: Path) -> None:
    """Cover OpenCode config_rel_path, enabled=False, request_timeout_ms, and minimal stdio."""
    default_oc = OpenCodeMcpEmitter()
    assert default_oc.config_rel_path(ProjectScope(kind="project")) == RawSafeRelPath(
        "opencode.json"
    )
    assert default_oc.config_rel_path(UserScope(kind="user")) == RawSafeRelPath(
        ".config/opencode/opencode.json"
    )

    catalog = load_tool_groups_catalog()
    ctx = build_app_context(
        fs=InMemoryFilesystemFake(),
        env=FrozenEnvFake(home=tmp_path),
        git=StaticGitFake(),
    )
    servers: PersistentMap[ActiveMcpServerKey, McpServerSpec] = pmap_from(
        {
            RawMcpServerKey("bare"): StdioMcpServer(
                transport="stdio",
                command=RawMcpCommandStr("bare-bin"),
                enabled=False,
            ),
            RawMcpServerKey("remote-req"): StreamableHttpMcpServer(
                transport="http",
                url="http://127.0.0.1:8090/req",
                timeouts=McpTimeouts(request_timeout_ms=7_500),
            ),
        }
    )
    for provider in (HarnessId.GEMINI, HarnessId.QWEN, HarnessId.CURSOR, HarnessId.OPENCODE):
        out = sync_mcp(
            target_root=tmp_path,
            scope=UserScope(kind="user"),
            servers=servers,
            policy=McpPolicySpec(),
            catalog=catalog,
            ctx=ctx,
            providers=(provider,),
        )
        assert out.report.error is None
        if provider is HarnessId.OPENCODE:
            oc_doc = cast(
                "dict[str, dict[str, dict[str, object]]]",
                json.loads(out.planned.plan.files[0].content),
            )
            assert oc_doc["mcp"]["bare"] == {
                "type": "local",
                "command": ["bare-bin"],
                "enabled": False,
            }
            assert oc_doc["mcp"]["remote-req"] == {
                "type": "remote",
                "url": "http://127.0.0.1:8090/req",
                "timeout": 7_500,
            }


def test_opencode_fail_closed_jsonc_refusal_project_user_and_explicit(tmp_path: Path) -> None:
    """OpenCode fails closed with ExitCode.IO_CONFIG / JSONC_MERGE_UNSUPPORTED on .jsonc [OPUS-15]."""
    catalog = load_tool_groups_catalog()
    servers = pmap_from(
        {
            RawMcpServerKey("context7"): StreamableHttpMcpServer(
                transport="http",
                url="http://127.0.0.1:8090/servers/context7/mcp",
            )
        }
    )

    # 1. Project scope with existing opencode.jsonc on disk
    proj = tmp_path / "proj"
    proj.mkdir()
    (proj / "opencode.jsonc").write_text('// comment\n{\n  "mcp": {}\n}\n', encoding="utf-8")
    ctx = build_app_context(env=FrozenEnvFake(home=tmp_path), git=StaticGitFake())
    with pytest.raises(DomainError) as proj_jsonc_err:
        sync_mcp(
            target_root=proj,
            scope=ProjectScope(kind="project"),
            servers=servers,
            policy=McpPolicySpec(),
            catalog=catalog,
            ctx=ctx,
            providers=(HarnessId.OPENCODE,),
        )
    assert proj_jsonc_err.value.exit_code is ExitCode.IO_CONFIG
    assert proj_jsonc_err.value.reason_code is ReasonCode.JSONC_MERGE_UNSUPPORTED

    # 2. User scope with existing ~/.config/opencode/opencode.jsonc
    home = tmp_path / "home"
    (home / ".config" / "opencode").mkdir(parents=True)
    (home / ".config" / "opencode" / "opencode.jsonc").write_text("// user\n{}\n", encoding="utf-8")
    with pytest.raises(DomainError) as user_jsonc_err:
        check_mcp(
            target_root=home,
            scope=UserScope(kind="user"),
            servers=servers,
            policy=McpPolicySpec(),
            catalog=catalog,
            ctx=build_app_context(env=FrozenEnvFake(home=home), git=StaticGitFake()),
            providers=(HarnessId.OPENCODE,),
        )
    assert user_jsonc_err.value.exit_code is ExitCode.IO_CONFIG
    assert user_jsonc_err.value.reason_code is ReasonCode.JSONC_MERGE_UNSUPPORTED

    # 3. Direct OpenCodeMcpEmitter targeting opencode.jsonc even when absent
    explicit_emitter = OpenCodeMcpEmitter(target_rel_path=RawSafeRelPath("opencode.jsonc"))
    assert explicit_emitter.config_rel_path(ProjectScope(kind="project")) == RawSafeRelPath(
        "opencode.jsonc"
    )
    assert explicit_emitter.target_paths(ProjectScope(kind="project")) == (
        RawSafeRelPath("opencode.jsonc"),
    )
    spec = McpEmitSpec(
        scope=ProjectScope(kind="project"),
        servers=servers,
        root_id=PinnedRootId(dev=1, ino=1, canonical_root=str(proj)),
    )
    with pytest.raises(DomainError) as explicit_err:
        explicit_emitter.plan_files(spec, {})
    assert explicit_err.value.exit_code is ExitCode.IO_CONFIG
    assert explicit_err.value.reason_code is ReasonCode.JSONC_MERGE_UNSUPPORTED


@pytest.mark.parametrize(
    "provider",
    [
        pytest.param(HarnessId.ANTIGRAVITY_IDE, id="antigravity_ide"),
        pytest.param(HarnessId.CURSOR, id="cursor"),
        pytest.param(HarnessId.WINDSURF, id="windsurf"),
        pytest.param(HarnessId.OPENCODE, id="opencode"),
    ],
)
def test_sse_rejected_fail_closed_for_non_sse_extended_providers(
    tmp_path: Path,
    provider: ExtendedOnlyMcpProviderId,
) -> None:
    """Antigravity IDE, Cursor, Windsurf, and OpenCode reject SSE MCP servers fail-closed."""
    catalog = load_tool_groups_catalog()
    ctx = build_app_context(
        fs=InMemoryFilesystemFake(),
        env=FrozenEnvFake(home=tmp_path),
        git=StaticGitFake(),
    )
    with pytest.raises(DomainError) as sse_err:
        sync_mcp(
            target_root=tmp_path,
            scope=UserScope(kind="user"),
            servers=_make_sse_server_map(),
            policy=McpPolicySpec(),
            catalog=catalog,
            ctx=ctx,
            providers=(provider,),
        )
    assert sse_err.value.exit_code is ExitCode.POLICY
    assert sse_err.value.reason_code is ReasonCode.POLICY_VIOLATION


def test_antigravity_ide_rejects_lossy_tool_filter_widening(tmp_path: Path) -> None:
    """Antigravity IDE fails closed with ExitCode.POLICY / LOSSY_TOOL_FILTER on lossy widening."""
    catalog = load_tool_groups_catalog()
    ctx = build_app_context(
        fs=InMemoryFilesystemFake(),
        env=FrozenEnvFake(home=tmp_path),
        git=StaticGitFake(),
    )
    lossy = pmap_from(
        {
            RawMcpServerKey("context7"): StreamableHttpMcpServer(
                transport="http",
                url="http://127.0.0.1:8090/servers/context7/mcp",
                tool_filter=McpToolFilter(
                    enabled_tools=(RawMcpToolPattern("read_*"),),
                    disabled_tools=(RawMcpToolPattern("read_secret"),),
                ),
            )
        }
    )
    with pytest.raises(DomainError) as exc_info:
        sync_mcp(
            target_root=tmp_path,
            scope=UserScope(kind="user"),
            servers=lossy,
            policy=McpPolicySpec(),
            catalog=catalog,
            ctx=ctx,
            providers=(HarnessId.ANTIGRAVITY_IDE,),
        )
    assert exc_info.value.exit_code is ExitCode.POLICY
    assert exc_info.value.reason_code is ReasonCode.LOSSY_TOOL_FILTER


@pytest.mark.parametrize(
    "provider",
    [
        pytest.param(HarnessId.GEMINI, id="gemini"),
        pytest.param(HarnessId.ANTIGRAVITY_IDE, id="antigravity_ide"),
        pytest.param(HarnessId.CURSOR, id="cursor"),
        pytest.param(HarnessId.QWEN, id="qwen"),
        pytest.param(HarnessId.OPENCODE, id="opencode"),
    ],
)
def test_project_scope_stdio_mcp_trust_denial_across_extended_providers(
    tmp_path: Path,
    provider: ExtendedOnlyMcpProviderId,
) -> None:
    """Project-scope stdio MCP server is denied (ExitCode.TRUST_DENIED) without explicit trust."""
    catalog = load_tool_groups_catalog()
    stdio_servers = pmap_from(
        {
            RawMcpServerKey("ast-grep"): StdioMcpServer(
                transport="stdio",
                command=RawMcpCommandStr("ast-grep-mcp"),
                args=(RawMcpArgStr("--project-local"),),
            )
        }
    )
    untrusted_ctx = build_app_context(
        fs=InMemoryFilesystemFake(),
        env=FrozenEnvFake(home=tmp_path),
        git=StaticGitFake(),
        trust_project_stdio_mcp=False,
    )
    with pytest.raises(DomainError) as trust_err:
        sync_mcp(
            target_root=tmp_path,
            scope=ProjectScope(kind="project"),
            servers=stdio_servers,
            policy=McpPolicySpec(),
            catalog=catalog,
            ctx=untrusted_ctx,
            providers=(provider,),
        )
    assert trust_err.value.exit_code is ExitCode.TRUST_DENIED
    assert trust_err.value.reason_code is ReasonCode.STDIO_MCP_TRUST_REQUIRED

    trusted_ctx = build_app_context(
        fs=InMemoryFilesystemFake(),
        env=FrozenEnvFake(home=tmp_path),
        git=StaticGitFake(),
        trust_project_stdio_mcp=True,
    )
    ok = sync_mcp(
        target_root=tmp_path,
        scope=ProjectScope(kind="project"),
        servers=stdio_servers,
        policy=McpPolicySpec(),
        catalog=catalog,
        ctx=trusted_ctx,
        providers=(provider,),
    )
    assert ok.report.error is None
    assert len(ok.report.written) == 1


def test_direct_emitter_classes_and_plan_mcp_sync_multi_extended(tmp_path: Path) -> None:
    """Direct emitter instantiation and multi-provider plan_mcp_sync work without collisions."""
    assert isinstance(get_mcp_emitter(HarnessId.GEMINI), GeminiMcpEmitter)
    assert isinstance(get_mcp_emitter(HarnessId.ANTIGRAVITY_IDE), AntigravityIdeMcpEmitter)
    assert isinstance(get_mcp_emitter(HarnessId.CURSOR), CursorMcpEmitter)
    assert isinstance(get_mcp_emitter(HarnessId.WINDSURF), WindsurfMcpEmitter)
    assert isinstance(get_mcp_emitter(HarnessId.QWEN), QwenMcpEmitter)
    assert isinstance(get_mcp_emitter(HarnessId.OPENCODE), OpenCodeMcpEmitter)

    catalog = load_tool_groups_catalog()
    ctx = build_app_context(
        fs=InMemoryFilesystemFake(),
        env=FrozenEnvFake(home=tmp_path),
        git=StaticGitFake(),
    )
    planned = plan_mcp_sync(
        scope=UserScope(kind="user"),
        servers=_make_stdio_and_http_servers(),
        policy=McpPolicySpec(preset=McpPolicyPreset.READ_ONLY),
        catalog=catalog,
        ctx=ctx,
        root=None,
        root_id=PinnedRootId(dev=1, ino=1, canonical_root=str(tmp_path)),
        providers=EXTENDED_ONLY_MCP_PROVIDERS,
    )
    assert len(planned.plan.files) == 6
    assert set(planned.to_dict()["providers"]) == {p.value for p in EXTENDED_ONLY_MCP_PROVIDERS}
    # Render permission snippets across extended providers: only antigravity_ide yields one
    perms = print_mcp_permissions(
        policy=McpPolicySpec(preset=McpPolicyPreset.READ_ONLY),
        servers=("github",),
        catalog=catalog,
        trusted=True,
        providers=EXTENDED_ONLY_MCP_PROVIDERS,
    )
    assert set(cast("Mapping[AnyMcpProviderId, str]", perms.snippets).keys()) == {
        HarnessId.ANTIGRAVITY_IDE
    }


# ---------------------------------------------------------------------------
# 4. Extended Agent Emitters (`cursor` & `antigravity_ide`) & Determinism
# ---------------------------------------------------------------------------


def test_extended_agent_registry_preserves_active_nine_and_exposes_two_new() -> None:
    """AGENT_EMITTER_REGISTRY keeps 9 active targets; get_agent_emitter resolves all 11."""
    assert set(AGENT_EMITTER_REGISTRY.keys()) == set(ACTIVE_AGENT_TARGETS)
    assert set(EXTENDED_AGENT_EMITTER_REGISTRY.keys()) == {
        HarnessId.CURSOR,
        HarnessId.ANTIGRAVITY_IDE,
    }
    assert set(ALL_AGENT_EMITTER_REGISTRY.keys()) == set(ACTIVE_AGENT_TARGETS) | {
        HarnessId.CURSOR,
        HarnessId.ANTIGRAVITY_IDE,
    }
    cursor_em = get_agent_emitter(HarnessId.CURSOR)
    assert isinstance(cursor_em, CursorEmitter)
    assert cursor_em.target is HarnessId.CURSOR
    assert cursor_em.harness == "cursor"
    assert cursor_em.surface == "agents"

    agy_ide_em = get_agent_emitter(HarnessId.ANTIGRAVITY_IDE)
    assert isinstance(agy_ide_em, AntigravityIdeEmitter)
    assert agy_ide_em.target is HarnessId.ANTIGRAVITY_IDE
    assert agy_ide_em.harness == "antigravity_ide"
    assert agy_ide_em.surface == "agents"


def test_cursor_agent_emitter_readonly_writable_templates_and_errors() -> None:
    """CursorEmitter emits .cursor/agents/<slug>.md with readonly flag, templates, and safety."""
    templates = StrictJinjaTemplateAdapter()
    trust = OperatorTrustContext()

    ro_spec = (
        agent("code-auditor", "Read-only code auditor.")
        .read_only(allow_read_only_shell=True)
        .with_capabilities(
            (
                FileRead(kind="file_read"),
                ShellExec(kind="shell_exec", mode="read_only"),
                McpTool(
                    kind="mcp_tool",
                    server=RawMcpServerKey("qmd"),
                    tool_or_glob=RawMcpToolPattern("query"),
                    access="read",
                ),
            )
        )
        .with_skills("qmd-search")
        .with_template(
            "# `{{ agent.slug }}` ({{ target }})\n\nUse {{ mcp_tool('qmd', 'query') }} and {{ skill_ref('qmd-search') }} ({{ vars.mode }}).",
            template_vars={"mode": "strict"},
        )
        .build()
    )
    out_ro = compile_agent_for_target(ro_spec, HarnessId.CURSOR, templates=templates, trust=trust)
    assert len(out_ro.artifacts) == 1
    art_ro = out_ro.artifacts[0]
    assert str(art_ro.rel_path) == ".cursor/agents/code-auditor.md"
    assert art_ro.target is HarnessId.CURSOR
    text_ro = art_ro.content.decode("utf-8")
    assert "\r" not in text_ro
    assert text_ro.endswith("\n")
    fm_ro, body_ro = _parse_frontmatter(text_ro)
    assert fm_ro == {
        "name": "code-auditor",
        "description": "Read-only code auditor.",
        "model": "inherit",
        "readonly": True,
    }
    assert "(cursor)" in body_ro
    assert "MCP `query`" in body_ro
    assert "`qmd-search`" in body_ro
    assert "(strict)" in body_ro

    # FullWritePolicy and RestrictedWritePolicy omit `readonly`
    for slug, policy in (
        ("full-editor", FullWritePolicy(kind="full_write")),
        (
            "scoped-editor",
            RestrictedWritePolicy(
                kind="restricted_write",
                writable_globs=(RawSafeRelPath("src/**"),),
            ),
        ),
    ):
        spec = (
            agent(slug, "Writable Cursor subagent.")
            .with_policy(policy)
            .with_capabilities((FileRead(kind="file_read"), FileEdit(kind="file_edit")))
            .with_sections(("Role", "Perform scoped edits."), title=slug)
            .build()
        )
        out = compile_agent_for_target(spec, HarnessId.CURSOR, templates=templates, trust=trust)
        fm, body = _parse_frontmatter(out.artifacts[0].content.decode("utf-8"))
        assert fm == {
            "name": slug,
            "description": "Writable Cursor subagent.",
            "model": "inherit",
        }
        assert "readonly" not in fm
        assert "Perform scoped edits." in body

    # Custom CursorTargetConfig, emit() port method, flat TemplatePort fallback, and bundle extras
    emitter = CursorEmitter()
    flat_spec = (
        agent("flat-agent", "Flat template test.")
        .with_template(
            "Target={{ target }} Slug={{ agent_slug }} Var={{ tag }}", template_vars={"tag": "ok"}
        )
        .build()
    )
    custom_meta = CursorTargetConfig(
        model="sonnet",
        description_override="Custom desc.",
        output_path=RawSafeRelPath(".cursor/agents/custom-flat.md"),
    )
    emitted = emitter.emit(flat_spec, custom_meta, templates=_FlatTemplatePort())
    assert len(emitted.artifacts) == 1
    assert str(emitted.artifacts[0].rel_path) == ".cursor/agents/custom-flat.md"
    fm_flat, body_flat = _parse_frontmatter(emitted.artifacts[0].content.decode("utf-8"))
    assert fm_flat["model"] == "sonnet"
    assert fm_flat["description"] == "Custom desc."
    assert body_flat.strip() == "Target=cursor Slug=flat-agent Var=ok"

    bundle = agent_bundle("cursor-kit", ro_spec)
    extras = compile_bundle_extras_for_target(
        HarnessId.CURSOR, bundle, templates=templates, trust=trust
    )
    assert extras.artifacts == ()

    # Unsafe / empty rendered template fails closed with TEMPLATE_RENDER_ERROR
    leaking_spec = (
        agent("leaky", "Leaks path.")
        .with_template(
            "Inspect {{ vars.p1 }}{{ vars.p2 }}",
            template_vars={"p1": "/Use", "p2": "rs/alice/secret"},
        )
        .build()
    )
    with pytest.raises(DomainError) as leak_err:
        compile_agent_for_target(leaking_spec, HarnessId.CURSOR, templates=templates, trust=trust)
    assert leak_err.value.exit_code is ExitCode.VALIDATION
    assert leak_err.value.reason_code is ReasonCode.TEMPLATE_RENDER_ERROR

    empty_spec = (
        agent("empty-out", "Renders blank.").with_template("{% if false %}x{% endif %}").build()
    )
    with pytest.raises(DomainError) as empty_err:
        compile_agent_for_target(empty_spec, HarnessId.CURSOR, templates=templates, trust=trust)
    assert empty_err.value.exit_code is ExitCode.VALIDATION
    assert empty_err.value.reason_code is ReasonCode.TEMPLATE_RENDER_ERROR


def test_antigravity_ide_agent_emitter_delegates_byte_identically() -> None:
    """AntigravityIdeEmitter delegates to AntigravityEmitter with harness=='antigravity_ide'."""
    templates = StrictJinjaTemplateAdapter()
    trust = OperatorTrustContext()
    agy = AntigravityEmitter()
    agy_ide = AntigravityIdeEmitter()

    # 1. Plugin scope: exact 3-key frontmatter {description, model, name} + warning re-tagged
    plugin_spec = (
        agent("qmd-researcher", "Cited local research agent.")
        .read_only()
        .with_capabilities((FileRead(kind="file_read"),))
        .with_markdown("# Research\n\nVerify citations before answering.")
        .with_antigravity(AntigravityTargetConfig(scope="plugin", model="inherit"))
        .build()
    )
    base_out = agy.compile_agent(
        plugin_spec, agy.extract_meta(plugin_spec), templates=templates, trust=trust
    )
    ide_out = compile_agent_for_target(
        plugin_spec, HarnessId.ANTIGRAVITY_IDE, templates=templates, trust=trust
    )
    assert len(ide_out.artifacts) == 1
    assert ide_out.artifacts[0].rel_path == RawSafeRelPath("agents/qmd-researcher.md")
    assert ide_out.artifacts[0].content == base_out.artifacts[0].content
    assert ide_out.artifacts[0].sha256 == base_out.artifacts[0].sha256
    assert ide_out.artifacts[0].target is HarnessId.ANTIGRAVITY_IDE
    assert ide_out.warnings[0].code == "agy_plugin_tools_stripped"
    assert ide_out.warnings[0].target is HarnessId.ANTIGRAVITY_IDE

    fm, body = _parse_frontmatter(ide_out.artifacts[0].content.decode("utf-8"))
    assert set(fm.keys()) == {"name", "description", "model"}
    assert fm == {
        "name": "qmd-researcher",
        "description": "Cited local research agent.",
        "model": "inherit",
    }
    assert "Verify citations" in body

    # 2. Workspace scope + emit() port + compile_bundle_extras
    ws_spec = (
        agent("ws-builder", "Workspace scoped agent.")
        .with_policy(FullWritePolicy(kind="full_write"))
        .with_capabilities((FileRead(kind="file_read"), FileEdit(kind="file_edit")))
        .with_markdown("Build safely.")
        .with_antigravity(AntigravityTargetConfig(scope="workspace", model="pro", emit_tools=True))
        .build()
    )
    ws_base = agy.emit(ws_spec, agy.extract_meta(ws_spec), templates=templates)
    ws_ide = agy_ide.emit(ws_spec, agy_ide.extract_meta(ws_spec), templates=templates)
    assert ws_ide.artifacts == ws_base.artifacts

    bundle = agent_bundle("agy-ide-kit", plugin_spec)
    extras = compile_bundle_extras_for_target(
        HarnessId.ANTIGRAVITY_IDE, bundle, templates=templates, trust=trust
    )
    assert extras.artifacts == ()


def test_extended_agent_emitters_pythonhashseed_determinism() -> None:
    """Two-process PYTHONHASHSEED=1 vs 2 proves byte-identical output for cursor & antigravity_ide."""
    script = (
        "import json\n"
        "from artagon_agent_gen.domain.agents.builder import agent\n"
        "from artagon_agent_gen.domain.agents.capabilities import FileRead\n"
        "from artagon_agent_gen.domain.harnesses.ids import HarnessId\n"
        "from artagon_agent_gen.domain.hooks.models import OperatorTrustContext\n"
        "from artagon_agent_gen.shell.jinja import StrictJinjaTemplateAdapter\n"
        "from artagon_agent_gen.shell.targets.registry import compile_agent_for_target\n"
        "spec = (\n"
        "    agent('det-agent', 'Deterministic check.')\n"
        "    .read_only()\n"
        "    .with_capabilities((FileRead(kind='file_read'),))\n"
        "    .with_markdown('Deterministic body.')\n"
        "    .build()\n"
        ")\n"
        "tpl = StrictJinjaTemplateAdapter()\n"
        "tr = OperatorTrustContext()\n"
        "out = {\n"
        "    t.value: [\n"
        "        (str(a.rel_path), a.content.decode('utf-8'), str(a.sha256))\n"
        "        for a in compile_agent_for_target(spec, t, templates=tpl, trust=tr).artifacts\n"
        "    ]\n"
        "    for t in (HarnessId.CURSOR, HarnessId.ANTIGRAVITY_IDE)\n"
        "}\n"
        "print(json.dumps(out, sort_keys=True))\n"
    )
    outputs: list[bytes] = []
    for seed in ("1", "2"):
        env = {**os.environ, "PYTHONHASHSEED": seed, "PYTHONPATH": str(PACKAGE_ROOT / "src")}
        proc = subprocess.run(
            [sys.executable, "-c", script],
            env=env,
            capture_output=True,
            check=True,
        )
        outputs.append(proc.stdout)
    assert outputs[0] == outputs[1]
