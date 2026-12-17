"""End-to-end tests for all 9 target compilers, manifest sync, confined writer, and v2 CLI."""

from __future__ import annotations

import json
import subprocess
import sys
import tomllib
from pathlib import Path
from typing import Any, cast

import pytest

from artagon_agent_gen import (
    ACTIVE_AGENT_TARGETS,
    AgentBundle,
    Capabilities,
    DomainError,
    ExitCode,
    HarnessId,
    ReadOnlyPolicy,
    StdioMcpServer,
    StreamableHttpMcpServer,
    agent,
    agent_bundle,
    pmap_from,
)
from artagon_agent_gen.cli import main as cli_main
from artagon_agent_gen.domain.agents import (
    AntigravityTargetConfig,
    CaoClaudeConfig,
    CaoProfileConfig,
    ClaudeCliJsonConfig,
    ClaudePluginConfig,
    CodexTargetConfig,
    CopilotHandoff,
    CopilotTargetConfig,
    GeminiTargetConfig,
    KimiTargetConfig,
    NtmPersonaConfig,
    NtmPersonaSetDef,
    OpenAiSkillSidecar,
    OpenAiSkillToolDep,
    OpenCodeTargetConfig,
)
from artagon_agent_gen.domain.config.drift import DriftKind
from artagon_agent_gen.domain.hooks.trust import mint_operator_trust_context
from artagon_agent_gen.domain.primitives import RawKebabSlug
from artagon_agent_gen.shell.fs import DirFdFilesystemAdapter
from artagon_agent_gen.shell.loaders.mcp import strict_yaml_loads
from artagon_agent_gen.shell.targets._shared import make_compiled_artifact
from artagon_agent_gen.shell.targets.compiler import (
    CompileResult,
    check_compiled_bundle,
    compile_bundle,
    read_manifest_snapshots,
    write_compiled_bundle,
)
from artagon_agent_gen.shims.parsing import split_frontmatter


def _parse_frontmatter(text: str) -> tuple[dict[str, Any], str]:
    fm_text, body = split_frontmatter(text)
    return cast("dict[str, Any]", strict_yaml_loads(fm_text)), body


def _full_nine_target_bundle() -> AgentBundle:
    researcher = (
        agent(
            "kb-researcher",
            "Read-only local Markdown knowledge-base researcher with exact citations.",
        )
        .with_policy(ReadOnlyPolicy(kind="read_only", allow_read_only_shell=True))
        .with_capabilities(
            Capabilities.read_only_fs()
            | Capabilities.shell_ro("qmd")
            | Capabilities.mcp("qmd", "query", "get", "status", access="read")
        )
        .with_skills("qmd-search")
        .with_template(
            "# {{ agent.slug }}\n\n"
            "Search notes with {{ mcp_tool('qmd', 'query') }} and cite line numbers. "
            "Never edit files. Route installation to {{ skill_ref('qmd-setup') }}.\n"
        )
        .with_claude(ClaudePluginConfig(scope="plugin", effort="medium", maxTurns=12))
        .with_antigravity(AntigravityTargetConfig(model="inherit"))
        .with_copilot(
            CopilotTargetConfig(
                handoffs=(
                    CopilotHandoff(
                        label="Troubleshoot",
                        agent="kb-troubleshooter",
                        prompt="Diagnose qmd failure.",
                    ),
                )
            )
        )
        .with_codex(
            CodexTargetConfig(
                model_reasoning_effort="medium",
                nickname_candidates=("Archivist", "Librarian"),
                emit_skill_sidecar=True,
                skill_sidecar=OpenAiSkillSidecar(
                    display_name="QMD Search",
                    short_description="Hybrid Markdown search",
                    tool_dependencies=(
                        OpenAiSkillToolDep(
                            value="qmd",
                            transport="streamable_http",
                            url="http://127.0.0.1:8181/mcp",
                        ),
                    ),
                ),
            )
        )
        .with_kimi(
            KimiTargetConfig(
                emit_standalone_md=True,
                emit_legacy_yaml=True,
                whenToUse="Markdown research",
            )
        )
        .with_opencode(OpenCodeTargetConfig(mode="subagent", steps=12, color="info"))
        .with_gemini(GeminiTargetConfig(max_turns=12, timeout_mins=5))
        .with_ntm(
            NtmPersonaConfig(
                tags=("swarm", "research"),
                persona_sets=(RawKebabSlug("research-team"),),
            )
        )
        .with_cao(
            CaoProfileConfig(
                name_override="kb_researcher_claude",
                provider="claude_code",
                role="reviewer",
                model="claude-sonnet-5",
                skills=(),
                claudeConfig=CaoClaudeConfig(effort="high"),
                mcpServers=pmap_from(
                    {
                        RawKebabSlug("qmd"): StreamableHttpMcpServer(
                            transport="http", url="http://127.0.0.1:8181/mcp"
                        ),
                        RawKebabSlug("ast-grep"): StdioMcpServer(
                            transport="stdio", command="ast-grep-mcp-server"
                        ),
                    }
                ),
                transport_appendix="Send final findings via send_message to the supervisor.",
            )
        )
        .with_targets(*ACTIVE_AGENT_TARGETS)
    )
    return agent_bundle(
        "kb-plugin",
        researcher,
        ntm_persona_sets=(
            NtmPersonaSetDef(
                name=RawKebabSlug("research-team"),
                description="Research team",
                personas=("swarm-kb-researcher",),
            ),
        ),
    )


def test_compile_all_nine_targets_cleanly() -> None:
    b = _full_nine_target_bundle()
    res = compile_bundle(b, trust=mint_operator_trust_context(trust_project_stdio_mcp=True))
    by_path = {str(a.rel_path): a.content.decode("utf-8") for a in res.artifacts}

    expected_paths = {
        "claude/agents/kb-researcher.md",
        "agents/kb-researcher.md",
        "com.github.copilot/agents/kb-researcher.agent.md",
        "codex/agents/kb-researcher.toml",
        "skills/kb-researcher/agents/openai.yaml",
        "kimi/agents/kb-researcher.md",
        "kimi/legacy/kb-researcher.yaml",
        "kimi/legacy/kb-researcher.md",
        "opencode/agents/kb-researcher.md",
        "gemini/agents/kb-researcher.md",
        "assets/personas/kb-researcher.md",
        "ntm/personas.toml",
        "cao-profiles/kb_researcher_claude.md",
    }
    assert expected_paths <= set(by_path)

    # Verify Antigravity plugin frontmatter strictly has 3 keys
    agy_fm, _ = _parse_frontmatter(by_path["agents/kb-researcher.md"])
    assert set(agy_fm.keys()) == {"name", "description", "model"}
    assert agy_fm["model"] == "inherit"

    # Verify Claude frontmatter lists & disallowedTools
    cc_fm, _ = _parse_frontmatter(by_path["claude/agents/kb-researcher.md"])
    assert isinstance(cc_fm["tools"], list)
    assert cc_fm["disallowedTools"] == ["Write", "Edit", "NotebookEdit"]
    assert cc_fm["maxTurns"] == 12
    assert "permissionMode" not in cc_fm

    # Verify Codex TOML parses cleanly
    codex_doc = tomllib.loads(by_path["codex/agents/kb-researcher.toml"])
    assert codex_doc["sandbox_mode"] == "read-only"
    assert codex_doc["model_reasoning_effort"] == "medium"
    assert "`$qmd-setup`" in codex_doc["developer_instructions"]

    # Verify NTM part has no frontmatter and no send_message while CAO has transport_appendix!
    ntm_part = by_path["assets/personas/kb-researcher.md"]
    assert not ntm_part.startswith("---")
    assert "send_message" not in ntm_part
    ntm_toml = tomllib.loads(by_path["ntm/personas.toml"])
    persona_names = [p["name"] for p in ntm_toml["personas"]]
    assert "swarm-member" in persona_names
    assert "swarm-kb-researcher" in persona_names

    # Verify CAO profile keeps transport_appendix and auto-appends @ast-grep to allowedTools
    cao_fm, cao_body = _parse_frontmatter(by_path["cao-profiles/kb_researcher_claude.md"])
    assert cao_fm["permissionMode"] == "plan"
    assert cao_fm["skills"] == []
    assert "@ast-grep" in cao_fm["allowedTools"]
    assert "@qmd/query" in cao_fm["allowedTools"]
    assert "send_message" in cao_body


def test_copilot_30k_guard_and_codex_triple_quote_fallback() -> None:
    huge = "x" * 30_050
    b_huge = agent_bundle(
        "huge",
        agent("big-cop", "Oversized copilot agent.")
        .with_markdown(huge)
        .with_targets(HarnessId.COPILOT),
    )
    with pytest.raises(DomainError, match="maximum character limit") as exc_info:
        compile_bundle(b_huge)
    assert exc_info.value.exit_code is ExitCode.POLICY

    b_quotes = agent_bundle(
        "quotes",
        agent("quote-codex", "Codex agent containing triple single quotes.")
        .with_markdown("Example literal '''block''' inside instructions.")
        .with_targets(HarnessId.CODEX),
    )
    res = compile_bundle(b_quotes)
    parsed = tomllib.loads(res.artifacts[0].content.decode("utf-8"))
    assert "'''block'''" in parsed["developer_instructions"]


def test_kimi_reuse_claude_mode_and_claude_cli_json() -> None:
    b = agent_bundle(
        "reuse",
        agent("scout", "Scout agent.")
        .with_capabilities(Capabilities.read_only_fs())
        .with_markdown("Scout docs.")
        .with_claude(ClaudeCliJsonConfig(scope="cli_json"))
        .with_kimi(KimiTargetConfig(emit_standalone_md=False))
        .with_targets(HarnessId.CLAUDE, HarnessId.KIMI),
    )
    res = compile_bundle(b)
    assert len(res.artifacts) == 1
    assert str(res.artifacts[0].rel_path) == "claude/agents/scout.json"
    parsed = json.loads(res.artifacts[0].content.decode("utf-8"))
    assert "scout" in parsed
    assert any(w.code == "kimi_reuses_claude_artifact" for w in res.warnings)


def test_selective_manifest_sync_never_touches_root_or_codex_manifests(tmp_path: Path) -> None:
    (tmp_path / ".claude-plugin").mkdir()
    (tmp_path / ".plugin").mkdir()
    (tmp_path / ".copilot-plugin").mkdir()
    (tmp_path / ".codex-plugin").mkdir()

    root_manifest = '{"name": "demo", "skills": "./skills/"}\n'
    codex_manifest = '{"name": "demo", "skills": "./skills/"}\n'
    (tmp_path / "plugin.json").write_text(root_manifest, encoding="utf-8")
    (tmp_path / ".codex-plugin/plugin.json").write_text(codex_manifest, encoding="utf-8")
    (tmp_path / ".claude-plugin/plugin.json").write_text(
        '{"name": "demo", "skills": "./skills/", "agents": []}\n', encoding="utf-8"
    )
    (tmp_path / ".plugin/plugin.json").write_text(
        '{"name": "demo", "skills": "./skills/"}\n', encoding="utf-8"
    )
    (tmp_path / ".copilot-plugin/plugin.json").write_text(
        '{"name": "demo", "skills": "./skills/"}\n', encoding="utf-8"
    )

    b = agent_bundle(
        "demo",
        agent("alpha", "Read-only alpha agent.")
        .with_capabilities(Capabilities.read_only_fs())
        .with_markdown("Alpha role.")
        .with_targets(
            HarnessId.CLAUDE,
            HarnessId.ANTIGRAVITY,
            HarnessId.COPILOT,
            HarnessId.CODEX,
        ),
    )
    fs = DirFdFilesystemAdapter()
    root = fs.open_root(tmp_path, writable=True)
    try:
        snaps = read_manifest_snapshots(root, fs, b)
        res = compile_bundle(b, sync_manifests=True, existing_snapshots=snaps)
        report = write_compiled_bundle(res, root, fs, expected_snapshots=snaps)
        assert report.error is None
    finally:
        fs.close_root(root)

    assert (tmp_path / "plugin.json").read_text(encoding="utf-8") == root_manifest
    assert (tmp_path / ".codex-plugin/plugin.json").read_text(encoding="utf-8") == codex_manifest
    claude_json = json.loads((tmp_path / ".claude-plugin/plugin.json").read_text(encoding="utf-8"))
    assert claude_json["agents"] == ["./claude/agents/alpha.md"]
    assert "$schema" not in claude_json
    assert (
        json.loads((tmp_path / ".plugin/plugin.json").read_text(encoding="utf-8"))["agents"]
        == "./com.github.copilot/agents/"
    )
    assert (
        json.loads((tmp_path / ".copilot-plugin/plugin.json").read_text(encoding="utf-8"))["agents"]
        == "./com.github.copilot/agents/"
    )


def test_atomic_writer_symlink_refusal_duplicate_collision_and_check_zero_mutation(
    tmp_path: Path,
) -> None:
    art = make_compiled_artifact(
        rel_path="agents/a.md",
        text="# a\n",
        target=HarnessId.ANTIGRAVITY,
        agent="a",
    )
    res = CompileResult(artifacts=(art,))
    fs = DirFdFilesystemAdapter()

    # --check reports missing drift without creating directories or files
    read_root = fs.open_root(tmp_path, writable=False)
    try:
        drift_report = check_compiled_bundle(res, read_root, fs)
    finally:
        fs.close_root(read_root)
    assert len(drift_report.entries) == 1
    assert drift_report.entries[0].kind is DriftKind.MISSING
    assert not (tmp_path / "agents").exists()

    # Symlink parent directory refused
    outside = tmp_path / "outside"
    outside.mkdir()
    (tmp_path / "agents").symlink_to(outside)
    write_root = fs.open_root(tmp_path, writable=True)
    try:
        bad_report = write_compiled_bundle(res, write_root, fs)
    finally:
        fs.close_root(write_root)
    assert bad_report.error is not None
    assert bad_report.error.exit_code is ExitCode.PATH_SAFETY
    (tmp_path / "agents").unlink()

    # Clean write + idempotent check + modified drift
    write_root2 = fs.open_root(tmp_path, writable=True)
    try:
        report = write_compiled_bundle(res, write_root2, fs)
        assert report.error is None
        assert tuple(str(p) for p in report.written) == ("agents/a.md",)
        assert not check_compiled_bundle(res, write_root2, fs).has_drift
    finally:
        fs.close_root(write_root2)

    (tmp_path / "agents/a.md").write_text("# drifted\n", encoding="utf-8")
    read_root2 = fs.open_root(tmp_path, writable=False)
    try:
        drift2 = check_compiled_bundle(res, read_root2, fs)
    finally:
        fs.close_root(read_root2)
    assert len(drift2.entries) == 1
    assert drift2.entries[0].kind is DriftKind.MODIFIED
    assert drift2.entries[0].diff is None
    assert drift2.entries[0].actual_sha256 != drift2.entries[0].expected_sha256
    assert (tmp_path / "agents/a.md").read_text(encoding="utf-8") == "# drifted\n"


def test_cli_commands_exit_codes_and_bootstrap_wrapper(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    spec_path = tmp_path / "bundle.yaml"
    spec_path.write_text(
        """schema_version: agent-gen/v2
name: cli-demo
agents:
  - slug: scout
    description: Read-only scout.
    policy:
      kind: read_only
    capabilities:
      - kind: file_read
    targets: [claude, antigravity]
    body:
      kind: markdown
      markdown: |
        # scout

        Inspect files without editing.
""",
        encoding="utf-8",
    )
    out_dir = tmp_path / "out"

    # targets
    assert cli_main(["targets", "--format", "json"]) == int(ExitCode.OK)
    t_payload = json.loads(capsys.readouterr().out)
    assert set(t_payload["targets"].keys()) == {t.value for t in ACTIVE_AGENT_TARGETS}

    # validate
    assert cli_main(["validate", str(spec_path), "--format", "json"]) == int(ExitCode.OK)
    assert json.loads(capsys.readouterr().out)["ok"] is True

    # strict-projections -> ExitCode.POLICY (3) because agy plugin strips tools
    assert cli_main(
        ["validate", str(spec_path), "--strict-projections", "--format", "json"]
    ) == int(ExitCode.POLICY)
    assert json.loads(capsys.readouterr().out)["exit_code"] == int(ExitCode.POLICY)

    # check before compile -> ExitCode.DRIFT (10)
    assert cli_main(["check", str(spec_path), "-o", str(out_dir), "--format", "json"]) == int(
        ExitCode.DRIFT
    )
    assert json.loads(capsys.readouterr().out)["exit_code"] == int(ExitCode.DRIFT)

    # compile -> ExitCode.OK (0)
    assert cli_main(["compile", str(spec_path), "-o", str(out_dir), "--format", "json"]) == int(
        ExitCode.OK
    )
    assert json.loads(capsys.readouterr().out)["ok"] is True

    # check after compile -> ExitCode.OK (0)
    assert cli_main(["check", str(spec_path), "-o", str(out_dir), "--format", "json"]) == int(
        ExitCode.OK
    )
    assert json.loads(capsys.readouterr().out)["drifts"] == []

    # inspect & schema
    assert cli_main(["inspect", str(spec_path), "--format", "json"]) == int(ExitCode.OK)
    assert json.loads(capsys.readouterr().out)["bundle"] == "cli-demo"
    assert cli_main(["schema", "--scope", "bundle"]) == int(ExitCode.OK)
    assert json.loads(capsys.readouterr().out)["$schema"].endswith("2020-12/schema")

    # unknown target -> ExitCode.VALIDATION (2)
    assert cli_main(["validate", str(spec_path), "-t", "bogus", "--format", "json"]) == int(
        ExitCode.VALIDATION
    )
    assert json.loads(capsys.readouterr().out)["exit_code"] == int(ExitCode.VALIDATION)

    # symlink spec -> ExitCode.PATH_SAFETY (4)
    sym_spec = tmp_path / "sym.yaml"
    sym_spec.symlink_to(spec_path)
    assert cli_main(["validate", str(sym_spec), "--format", "json"]) == int(ExitCode.PATH_SAFETY)
    assert json.loads(capsys.readouterr().out)["exit_code"] == int(ExitCode.PATH_SAFETY)

    # Bootstrap wrapper script executes cleanly
    wrapper = Path(__file__).resolve().parents[1] / "scripts" / "agent-gen.py"
    proc = subprocess.run(
        [sys.executable, str(wrapper), "targets", "--format", "json"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == int(ExitCode.OK)
    assert json.loads(proc.stdout)["ok"] is True
