"""Hypothesis property-based test suite proving v2 read-only invariants across all 9 targets."""

from __future__ import annotations

import json
import tempfile
import tomllib
from pathlib import Path
from typing import Any

from hypothesis import given, strategies as st

from artagon_agent_gen.domain.agents.body import MarkdownRoleBody
from artagon_agent_gen.domain.agents.builder import agent, agent_bundle
from artagon_agent_gen.domain.agents.capabilities import (
    DirList,
    FileGlob,
    FileRead,
    FileSearch,
    McpTool,
    ShellExec,
    ToolCapability,
    UserPrompt,
    WebFetch,
    WebSearch,
)
from artagon_agent_gen.domain.agents.policies import ReadOnlyPolicy
from artagon_agent_gen.domain.agents.spec import AgentBundle
from artagon_agent_gen.domain.agents.targets.antigravity import AntigravityTargetConfig
from artagon_agent_gen.domain.agents.targets.cao import CaoProfileConfig
from artagon_agent_gen.domain.agents.targets.claude import ClaudePluginConfig
from artagon_agent_gen.domain.agents.targets.codex import CodexTargetConfig
from artagon_agent_gen.domain.agents.targets.copilot import CopilotTargetConfig
from artagon_agent_gen.domain.agents.targets.kimi_opencode_gemini import (
    GeminiTargetConfig,
    KimiTargetConfig,
    OpenCodeTargetConfig,
)
from artagon_agent_gen.domain.agents.targets.ntm import NtmPersonaConfig
from artagon_agent_gen.domain.harnesses.ids import ACTIVE_AGENT_TARGETS, AgentTargetId, HarnessId
from artagon_agent_gen.domain.primitives import RawMcpServerKey, RawMcpToolPattern
from artagon_agent_gen.shell.fs import DirFdFilesystemAdapter
from artagon_agent_gen.shell.loaders.mcp import strict_yaml_loads
from artagon_agent_gen.shell.targets.compiler import (
    check_compiled_bundle,
    compile_bundle,
    write_compiled_bundle,
)
from artagon_agent_gen.shims.constants import NTM_PROTOCOL_LINT_RE
from artagon_agent_gen.shims.parsing import split_frontmatter

_SAFE_WORDS = (
    "audit",
    "docs",
    "index",
    "notes",
    "query",
    "check",
    "facts",
    "trace",
    "scope",
    "verify",
    "report",
    "source",
)


@st.composite
def safe_slug_strategy(draw: st.DrawFn) -> str:
    parts = draw(st.lists(st.sampled_from(_SAFE_WORDS), min_size=1, max_size=3))
    return "-".join(parts)[:28]


@st.composite
def safe_sentence_strategy(draw: st.DrawFn) -> str:
    words = draw(st.lists(st.sampled_from(_SAFE_WORDS), min_size=3, max_size=10))
    return " ".join(words).capitalize() + "."


@st.composite
def read_only_bundle_strategy(draw: st.DrawFn) -> AgentBundle:
    slug = draw(safe_slug_strategy())
    desc = draw(safe_sentence_strategy())
    body_lines = draw(st.lists(safe_sentence_strategy(), min_size=1, max_size=5))
    allow_ro_shell = draw(st.booleans())
    agy_model = draw(st.sampled_from(("inherit", "flash", "pro")))
    cao_provider = draw(
        st.sampled_from(
            ("claude_code", "codex", "antigravity_cli", "kimi_cli", "copilot_cli", "opencode_cli")
        )
    )

    ro_cap_choices: list[ToolCapability] = [
        FileRead(kind="file_read"),
        DirList(kind="dir_list"),
        FileGlob(kind="file_glob"),
        FileSearch(kind="file_search"),
        WebSearch(kind="web_search"),
        WebFetch(kind="web_fetch"),
        UserPrompt(kind="user_prompt"),
    ]
    if allow_ro_shell:
        ro_cap_choices.append(ShellExec(kind="shell_exec", mode="read_only"))
    chosen_caps = draw(
        st.lists(st.sampled_from(ro_cap_choices), min_size=1, max_size=5, unique=True)
    )
    if draw(st.booleans()):
        chosen_caps.append(
            McpTool(
                kind="mcp_tool",
                server=RawMcpServerKey("qmd"),
                tool_or_glob=RawMcpToolPattern("query"),
                access="read",
            )
        )

    spec = (
        agent(slug, desc)
        .with_policy(ReadOnlyPolicy(kind="read_only", allow_read_only_shell=allow_ro_shell))
        .with_capabilities(chosen_caps)
        .with_body(
            MarkdownRoleBody(kind="markdown", markdown=f"# {slug}\n\n" + "\n".join(body_lines))
        )
        .with_claude(ClaudePluginConfig(scope="plugin"))
        .with_antigravity(AntigravityTargetConfig(scope="plugin", model=agy_model))
        .with_copilot(CopilotTargetConfig(scope="plugin"))
        .with_codex(CodexTargetConfig(scope="plugin_staged"))
        .with_kimi(KimiTargetConfig(emit_standalone_md=True))
        .with_opencode(OpenCodeTargetConfig())
        .with_gemini(GeminiTargetConfig())
        .with_ntm(NtmPersonaConfig(emit_part=True, emit_native_toml=True))
        .with_cao(CaoProfileConfig(provider=cao_provider, role="reviewer"))
        .with_targets(*ACTIVE_AGENT_TARGETS)
    )
    return agent_bundle(f"bundle-{slug}", spec)


@given(b=read_only_bundle_strategy())
def test_property_read_only_safety_parse_validity_and_determinism(b: AgentBundle) -> None:
    res1 = compile_bundle(b)
    res2 = compile_bundle(b)
    assert res1.artifacts == res2.artifacts

    for art in res1.artifacts:
        text = art.content.decode("utf-8")
        rel = str(art.rel_path)
        assert "\r" not in text
        assert text.endswith("\n")

        if rel.endswith(".toml"):
            parsed_toml = tomllib.loads(text)
            if art.target is HarnessId.CODEX:
                assert parsed_toml["sandbox_mode"] == "read-only"
                assert "tools" not in parsed_toml
            elif art.target is HarnessId.NTM:
                assert "personas" in parsed_toml
                assert NTM_PROTOCOL_LINT_RE.search(text) is None
        elif rel.endswith(".json"):
            _ = json.loads(text)
        elif rel.endswith(".yaml"):
            _ = strict_yaml_loads(text)
        elif art.target is HarnessId.NTM:
            assert not text.startswith("---")
            assert len(art.content) <= 4096
            assert NTM_PROTOCOL_LINT_RE.search(text) is None
        else:
            fm_raw, body = split_frontmatter(text)
            fm = strict_yaml_loads(fm_raw)
            assert isinstance(fm, dict)
            _assert_markdown_target_invariants(art.target, fm, body)

    with tempfile.TemporaryDirectory() as tmp:
        root_dir = Path(tmp)
        fs = DirFdFilesystemAdapter()
        root = fs.open_root(root_dir, writable=True)
        try:
            report = write_compiled_bundle(res1, root, fs)
            assert report.error is None
            assert check_compiled_bundle(res1, root, fs).has_drift is False
        finally:
            fs.close_root(root)


def _assert_cao_invariants(fm: dict[str, Any]) -> None:
    assert fm["permissionMode"] == "plan"
    tools = fm.get("allowedTools", [])
    assert isinstance(tools, list)
    assert "fs_write" not in tools
    if fm.get("provider") == "codex":
        ccfg = fm.get("codexConfig", {})
        assert isinstance(ccfg, dict)
        assert ccfg.get("sandbox_mode") == "read-only"


def _assert_extended_markdown_invariants(target: AgentTargetId, fm: dict[str, Any]) -> None:
    if target is HarnessId.OPENCODE:
        perms = fm.get("permission", {})
        assert isinstance(perms, dict)
        assert perms.get("edit") == "deny"
    elif target is HarnessId.GEMINI:
        tools = fm.get("tools", [])
        assert isinstance(tools, list)
        assert "write_file" not in tools
        assert "replace" not in tools
    elif target is HarnessId.CAO:
        _assert_cao_invariants(fm)


def _assert_markdown_target_invariants(
    target: AgentTargetId,
    fm: dict[str, Any],
    body: str,
) -> None:
    if "tools" in fm:
        assert isinstance(fm["tools"], list)
    if "disallowedTools" in fm:
        assert isinstance(fm["disallowedTools"], list)

    if target is HarnessId.ANTIGRAVITY:
        assert set(fm.keys()) == {"name", "description", "model"}
        assert fm["model"] in ("inherit", "flash", "pro")
    elif target in (HarnessId.CLAUDE, HarnessId.KIMI):
        disallowed = fm.get("disallowedTools", [])
        assert isinstance(disallowed, list)
        assert {"Write", "Edit", "NotebookEdit"} <= set(disallowed)
        if target is HarnessId.CLAUDE:
            assert not ({"permissionMode", "mcpServers", "hooks", "initialPrompt"} & set(fm.keys()))
    elif target is HarnessId.COPILOT:
        assert len(body.strip("\n")) <= 30_000
        tools = fm.get("tools", [])
        assert isinstance(tools, list)
        assert "edit" not in tools
        assert "infer" not in fm
    else:
        _assert_extended_markdown_invariants(target, fm)
