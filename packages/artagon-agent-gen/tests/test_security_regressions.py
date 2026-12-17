"""Targeted security, policy, confinement, and CLI regressions migrated cleanly to v2."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from artagon_agent_gen.cli import main as cli_main
from artagon_agent_gen.domain.agents.body import MarkdownRoleBody, TemplateRoleBody
from artagon_agent_gen.domain.agents.builder import agent, agent_bundle
from artagon_agent_gen.domain.agents.capabilities import (
    Capabilities,
    FileRead,
    FileWrite,
    McpTool,
    NativeToolEscapeHatch,
    ShellExec,
)
from artagon_agent_gen.domain.agents.policies import (
    FullWritePolicy,
    ReadOnlyPolicy,
    RestrictedWritePolicy,
)
from artagon_agent_gen.domain.agents.spec import AgentTemplate
from artagon_agent_gen.domain.agents.targets.antigravity import AntigravityTargetConfig
from artagon_agent_gen.domain.agents.targets.cao import CaoProfileConfig
from artagon_agent_gen.domain.agents.targets.codex import CodexFeaturesConfig, CodexTargetConfig
from artagon_agent_gen.domain.agents.targets.ntm import NtmPersonaConfig
from artagon_agent_gen.domain.collections import pmap_from
from artagon_agent_gen.domain.errors import DomainError, ExitCode, ReasonCode
from artagon_agent_gen.domain.harnesses.ids import HarnessId
from artagon_agent_gen.domain.primitives import (
    RawAgentSlug,
    RawMcpServerKey,
    RawMcpToolPattern,
    RawSafeRelPath,
)
from artagon_agent_gen.shell.fs import DirFdFilesystemAdapter
from artagon_agent_gen.shell.loaders.agents import load_agent_bundle
from artagon_agent_gen.shell.targets.compiler import compile_bundle, read_manifest_snapshots


def test_reg1_json_format_serializes_custom_value_errors_without_crashing(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    bad_yaml = tmp_path / "bad.yaml"
    bad_yaml.write_text(
        """schema_version: agent-gen/v2
name: bad-bundle
agents:
  - slug: ro-violation
    description: Read-only agent attempting write capability.
    policy:
      kind: read_only
    capabilities:
      - kind: file_write
    targets: [claude]
    body:
      kind: markdown
      markdown: Read only.
""",
        encoding="utf-8",
    )
    out_dir = tmp_path / "out"
    for cmd_argv in (
        ["validate", str(bad_yaml), "--format", "json"],
        ["compile", str(bad_yaml), "-o", str(out_dir), "--format", "json"],
        ["check", str(bad_yaml), "-o", str(out_dir), "--format", "json"],
        ["inspect", str(bad_yaml), "--format", "json"],
    ):
        rc = cli_main(cmd_argv)
        assert rc == int(ExitCode.VALIDATION)
        payload = json.loads(capsys.readouterr().out)
        assert payload["ok"] is False
        assert payload["exit_code"] == int(ExitCode.VALIDATION)
        assert payload["reason_code"] == ReasonCode.VALIDATION_FAILED.value
        assert isinstance(payload["details"]["errors"], list)
        assert payload["details"]["errors"]

    bad_dsl = tmp_path / "bad_dsl.py"
    bad_dsl.write_text(
        "from artagon_agent_gen import ReadOnlyPolicy, agent, agent_bundle\n"
        "from artagon_agent_gen.domain.agents.capabilities import FileWrite\n"
        "def build_bundle():\n"
        "    return agent_bundle('bad', agent('a', 'Desc.').with_policy(ReadOnlyPolicy(kind='read_only')).with_capabilities([FileWrite(kind='file_write')]).with_markdown('Body.'))\n",
        encoding="utf-8",
    )
    # Without --allow-python-dsl -> ExitCode.TRUST_DENIED (6)
    assert cli_main(["validate", f"{bad_dsl}:build_bundle", "--format", "json"]) == int(
        ExitCode.TRUST_DENIED
    )
    denied_payload = json.loads(capsys.readouterr().out)
    assert denied_payload["reason_code"] == ReasonCode.DSL_TRUST_REQUIRED.value

    # With --allow-python-dsl -> ExitCode.VALIDATION (2)
    assert cli_main(
        ["--allow-python-dsl", "validate", f"{bad_dsl}:build_bundle", "--format", "json"]
    ) == int(ExitCode.VALIDATION)
    dsl_payload = json.loads(capsys.readouterr().out)
    assert dsl_payload["ok"] is False
    assert dsl_payload["reason_code"] == ReasonCode.VALIDATION_FAILED.value


def test_reg2_full_write_and_restricted_policies_enforce_destructive_mcp_and_native_writes() -> (
    None
):
    with pytest.raises(ValidationError, match="allow_destructive_mcp=False"):
        AgentTemplate(
            slug=RawAgentSlug("rw-mcp"),
            description="RW agent with default allow_destructive_mcp=False.",
            policy=FullWritePolicy(kind="full_write"),
            capabilities=(
                McpTool(
                    kind="mcp_tool",
                    server=RawMcpServerKey("qmd"),
                    tool_or_glob=RawMcpToolPattern("update"),
                    access="write",
                ),
            ),
            body=MarkdownRoleBody(kind="markdown", markdown="Update index."),
        )

    with pytest.raises(ValidationError, match="allow_shell_write=False"):
        AgentTemplate(
            slug=RawAgentSlug("rw-native"),
            description="RW agent disallowing shell/native write.",
            policy=FullWritePolicy(kind="full_write", allow_shell_write=False),
            capabilities=(
                NativeToolEscapeHatch(
                    kind="native_tool",
                    harness=HarnessId.CLAUDE,
                    raw_name="Bash",
                    access="write",
                ),
            ),
            body=MarkdownRoleBody(kind="markdown", markdown="Run tool."),
        )

    scoped = RestrictedWritePolicy(
        kind="restricted_write",
        writable_globs=(RawSafeRelPath("docs/**"),),
        allow_shell_write=False,
    )
    with pytest.raises(ValidationError, match="allow_destructive_mcp=False"):
        AgentTemplate(
            slug=RawAgentSlug("scoped-mcp"),
            description="Scoped agent disallowing write MCP.",
            policy=scoped,
            capabilities=(
                McpTool(
                    kind="mcp_tool",
                    server=RawMcpServerKey("qmd"),
                    tool_or_glob=RawMcpToolPattern("update"),
                    access="write",
                ),
            ),
            body=MarkdownRoleBody(kind="markdown", markdown="Update docs."),
        )
    with pytest.raises(ValidationError, match="allow_shell_write=False"):
        AgentTemplate(
            slug=RawAgentSlug("scoped-native"),
            description="Scoped agent disallowing native write escape hatch.",
            policy=scoped,
            capabilities=(
                NativeToolEscapeHatch(
                    kind="native_tool",
                    harness=HarnessId.CLAUDE,
                    raw_name="Bash",
                    access="write",
                ),
            ),
            body=MarkdownRoleBody(kind="markdown", markdown="Write docs."),
        )

    allowed = AgentTemplate(
        slug=RawAgentSlug("rw-optin"),
        description="RW agent with explicit opt-in.",
        policy=FullWritePolicy(
            kind="full_write",
            allow_shell_write=True,
            allow_destructive_mcp=True,
        ),
        capabilities=(
            FileWrite(kind="file_write"),
            ShellExec(kind="shell_exec", mode="read_write"),
            McpTool(
                kind="mcp_tool",
                server=RawMcpServerKey("qmd"),
                tool_or_glob=RawMcpToolPattern("update"),
                access="write",
            ),
            NativeToolEscapeHatch(
                kind="native_tool",
                harness=HarnessId.CLAUDE,
                raw_name="Write",
                access="write",
            ),
        ),
        body=MarkdownRoleBody(kind="markdown", markdown="Explicit write agent."),
    )
    assert str(allowed.slug) == "rw-optin"


def test_reg3_manifest_sync_refuses_symlinked_parent_directory(tmp_path: Path) -> None:
    external_dir = tmp_path / "external"
    external_dir.mkdir()
    (external_dir / "plugin.json").write_text(
        '{"name": "secret", "agents": []}\n', encoding="utf-8"
    )

    out_dir = tmp_path / "out"
    out_dir.mkdir()
    (out_dir / ".claude-plugin").symlink_to(external_dir)

    b = agent_bundle(
        "demo",
        agent("alpha", "Read-only alpha.")
        .with_capabilities(Capabilities.read_only_fs())
        .with_markdown("Read only.")
        .with_targets(HarnessId.CLAUDE),
    )
    fs = DirFdFilesystemAdapter()
    root = fs.open_root(out_dir, writable=False)
    try:
        with pytest.raises(DomainError) as exc_info:
            read_manifest_snapshots(root, fs, b)
        assert exc_info.value.exit_code is ExitCode.PATH_SAFETY
    finally:
        fs.close_root(root)


@pytest.mark.parametrize("bad_token", ["fs_write", "fs_*", "*", "FS_WRITE"])
def test_reg4_read_only_blocks_cao_extra_tools_and_codex_shell_tool_escalation(
    bad_token: str,
) -> None:
    with pytest.raises(ValidationError, match="mutating cao allowed_tools_extra"):
        (
            agent("ro-cao", "Read-only CAO agent.")
            .with_policy(ReadOnlyPolicy(kind="read_only"))
            .with_capabilities((FileRead(kind="file_read"),))
            .with_markdown("Read only.")
            .with_cao(CaoProfileConfig(allowed_tools_extra=(bad_token,)))
            .build()
        )

    with pytest.raises(ValidationError, match="execute_bash"):
        (
            agent("ro-cao-noshell", "Read-only no-shell CAO agent.")
            .with_policy(ReadOnlyPolicy(kind="read_only", allow_read_only_shell=False))
            .with_capabilities((FileRead(kind="file_read"),))
            .with_markdown("Read only.")
            .with_cao(CaoProfileConfig(allowed_tools_extra=("execute_bash",)))
            .build()
        )

    with pytest.raises(ValidationError, match="forbids codex shell_tool"):
        (
            agent("ro-codex-noshell", "Read-only no-shell Codex agent.")
            .with_policy(ReadOnlyPolicy(kind="read_only", allow_read_only_shell=False))
            .with_capabilities((FileRead(kind="file_read"),))
            .with_markdown("Read only.")
            .with_codex(CodexTargetConfig(features=CodexFeaturesConfig(shell_tool=True)))
            .build()
        )

    with pytest.raises(ValidationError, match="eager"):
        (
            agent("ro-agy-eager", "Read-only Antigravity eager.")
            .with_policy(ReadOnlyPolicy(kind="read_only", allow_read_only_shell=True))
            .with_markdown("Read only.")
            .with_antigravity(
                AntigravityTargetConfig(scope="workspace", commandExecutionPolicy="eager")
            )
            .build()
        )


def test_reg5_evolve_revalidates_all_pydantic_invariants() -> None:
    base = (
        agent("a" * 35, "Long-slug Claude-only agent.")
        .with_markdown("Notify lead via send_message when done.")
        .with_targets(HarnessId.CLAUDE)
        .build()
    )
    with pytest.raises(ValidationError, match="at least one compilation target"):
        base.evolve(targets=())
    with pytest.raises(ValidationError, match="duplicate targets"):
        base.evolve(targets=(HarnessId.CLAUDE, HarnessId.CLAUDE))
    with pytest.raises(ValidationError, match="NTM role slug"):
        base.evolve(targets=(HarnessId.NTM,))

    short = (
        agent("short-slug", "Short-slug Claude-only agent.")
        .with_markdown("Call send_message when done.")
        .with_targets(HarnessId.CLAUDE)
        .build()
    )
    with pytest.raises(ValidationError, match="forbidden NTM transport token"):
        short.evolve(targets=(HarnessId.NTM,))


def test_reg6_template_vars_and_rendered_output_block_local_paths_and_controls() -> None:
    with pytest.raises(ValidationError, match="Machine-local"):
        TemplateRoleBody(
            kind="template",
            template="Path {{ vars.p }}",
            template_vars=pmap_from({"p": "/Users/alice/private"}),
        )
    with pytest.raises(ValidationError, match="Control characters"):
        TemplateRoleBody(
            kind="template",
            template="Ctrl {{ vars.c }}",
            template_vars=pmap_from({"c": "bad\x07char"}),
        )

    spec_path = (
        agent("dyn-path", "Dynamic local path test.")
        .with_template("Check {{ '/Use' ~ 'rs/alice/private' }}.\n")
        .with_targets(HarnessId.CLAUDE)
        .build()
    )
    with pytest.raises(DomainError) as path_err:
        compile_bundle(agent_bundle("dyn", spec_path))
    assert path_err.value.exit_code is ExitCode.VALIDATION

    spec_ctrl = (
        agent("dyn-ctrl", "Dynamic control char test.")
        .with_template("Bell {{ '\\x07' }}.\n")
        .with_targets(HarnessId.CLAUDE)
        .build()
    )
    with pytest.raises(DomainError) as ctrl_err:
        compile_bundle(agent_bundle("dyn2", spec_ctrl))
    assert ctrl_err.value.exit_code is ExitCode.VALIDATION


def test_reg7_schema_output_refuses_symlinks_and_writes_atomically(tmp_path: Path) -> None:
    external_file = tmp_path / "external.json"
    external_file.write_text("KEEP_ME\n", encoding="utf-8")

    sym_leaf = tmp_path / "link.json"
    sym_leaf.symlink_to(external_file)
    assert cli_main(["schema", "-o", str(sym_leaf)]) == int(ExitCode.PATH_SAFETY)
    assert external_file.read_text(encoding="utf-8") == "KEEP_ME\n"

    ext_dir = tmp_path / "ext_dir"
    ext_dir.mkdir()
    sym_dir = tmp_path / "sym_dir"
    sym_dir.symlink_to(ext_dir)
    assert cli_main(["schema", "-o", str(sym_dir / "out.json")]) == int(ExitCode.PATH_SAFETY)
    assert not (ext_dir / "out.json").exists()

    good_out = tmp_path / "nested" / "schema.json"
    assert cli_main(["schema", "-o", str(good_out)]) == int(ExitCode.OK)
    assert json.loads(good_out.read_text(encoding="utf-8"))["$schema"].endswith("2020-12/schema")


def test_reg8_loaders_refuse_symlinked_parent_directories(tmp_path: Path) -> None:
    real_dir = tmp_path / "real"
    real_dir.mkdir()
    yaml_spec = real_dir / "spec.yaml"
    yaml_spec.write_text(
        "slug: s\ndescription: D.\nbody:\n  kind: markdown\n  markdown: Hello.\n",
        encoding="utf-8",
    )
    py_spec = real_dir / "spec.py"
    py_spec.write_text(
        "from artagon_agent_gen import agent, agent_bundle\n"
        "def build_bundle(): return agent_bundle('b', agent('s', 'D.').with_markdown('Hi.'))\n",
        encoding="utf-8",
    )

    sym_dir = tmp_path / "sym_dir"
    sym_dir.symlink_to(real_dir)

    with pytest.raises(DomainError) as yaml_err:
        load_agent_bundle(sym_dir / "spec.yaml")
    assert yaml_err.value.exit_code is ExitCode.PATH_SAFETY

    with pytest.raises(DomainError) as py_err:
        load_agent_bundle(f"{sym_dir / 'spec.py'}:build_bundle", trust_python_dsl=True)
    assert py_err.value.exit_code is ExitCode.PATH_SAFETY


def test_reg9_conflicting_ntm_native_toml_paths_fail_closed() -> None:
    b = agent_bundle(
        "ntm-conflict",
        agent("alpha", "Alpha reviewer.")
        .with_markdown("Alpha role.")
        .with_ntm(NtmPersonaConfig(native_toml_path=RawSafeRelPath("ntm/a.toml")))
        .with_targets(HarnessId.NTM),
        agent("beta", "Beta reviewer.")
        .with_markdown("Beta role.")
        .with_ntm(NtmPersonaConfig(native_toml_path=RawSafeRelPath("ntm/b.toml")))
        .with_targets(HarnessId.NTM),
    )
    with pytest.raises(DomainError) as exc_info:
        compile_bundle(b)
    assert exc_info.value.exit_code is ExitCode.VALIDATION
