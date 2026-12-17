"""WP2 D1-D4: 11 agent targets, 12 MCP providers, descriptor consistency, one JSON emitter."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, cast

import pytest
from typer.testing import CliRunner

from artagon_agent_gen.cli import main as cli_main
from artagon_agent_gen.cli.commands.mcp import mcp_app
from artagon_agent_gen.domain.collections import pmap_from
from artagon_agent_gen.domain.errors import DomainError, ExitCode, ReasonCode
from artagon_agent_gen.domain.harnesses import registry as harness_registry
from artagon_agent_gen.domain.harnesses.capabilities import JsonMcpCaps, UnsupportedMcpCaps
from artagon_agent_gen.domain.harnesses.descriptors import (
    STAGED_COMMAND_REL_TEMPLATES,
    describe_harness,
    find_descriptor_inconsistencies,
)
from artagon_agent_gen.domain.harnesses.ids import (
    ACTIVE_AGENT_TARGETS,
    ACTIVE_MCP_TARGETS,
    ALL_MCP_TARGETS,
    HarnessId,
)
from artagon_agent_gen.domain.harnesses.profile import HarnessProfile
from artagon_agent_gen.domain.harnesses.registry import (
    assert_all_descriptors_consistent,
    get_harness_profile,
    list_all_harnesses,
    list_harness_descriptors,
)
from artagon_agent_gen.shell.mcp import get_mcp_emitter
from artagon_agent_gen.shell.mcp._json_emitter import DataDrivenJsonMcpEmitter
from artagon_agent_gen.shell.targets.registry import AGENT_EMITTER_REGISTRY, get_agent_emitter

_JSON_PROVIDERS = frozenset(
    {
        HarnessId.CLAUDE,
        HarnessId.COPILOT,
        HarnessId.ANTIGRAVITY,
        HarnessId.ANTIGRAVITY_IDE,
        HarnessId.KIMI,
        HarnessId.GEMINI,
        HarnessId.QWEN,
        HarnessId.CURSOR,
        HarnessId.WINDSURF,
        HarnessId.OPENCODE,
    }
)
_CONTEXT7_URL = "http://127.0.0.1:8090/servers/context7/mcp"


def _agent_spec(path: Path, targets: str) -> Path:
    path.write_text(
        "schema_version: agent-gen/v2\nname: wp2-demo\nagents:\n"
        "  - slug: scout\n    description: Read-only scout.\n"
        "    policy:\n      kind: read_only\n"
        "    capabilities:\n      - kind: file_read\n"
        f"    targets: [{targets}]\n"
        "    body:\n      kind: markdown\n      markdown: |\n        # scout\n\n        Inspect.\n",
        encoding="utf-8",
    )
    return path


def test_eleven_agent_targets_have_emitters_and_compile_end_to_end(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert len(ACTIVE_AGENT_TARGETS) == len(set(ACTIVE_AGENT_TARGETS)) == 11
    assert {HarnessId.CURSOR, HarnessId.ANTIGRAVITY_IDE} <= set(ACTIVE_AGENT_TARGETS)
    assert set(AGENT_EMITTER_REGISTRY) == set(ACTIVE_AGENT_TARGETS)
    for target in ACTIVE_AGENT_TARGETS:
        assert get_agent_emitter(target) is AGENT_EMITTER_REGISTRY[target]
        assert get_harness_profile(target).agents.format != "unsupported"

    spec = _agent_spec(tmp_path / "all.yaml", ", ".join(t.value for t in ACTIVE_AGENT_TARGETS))
    assert cli_main(["compile", str(spec), "-o", str(tmp_path / "all"), "-f", "json"]) == 0
    payload = cast("dict[str, Any]", json.loads(capsys.readouterr().out))
    by_path = {art["rel_path"]: art["target"] for art in payload["artifacts"]}
    assert by_path[".cursor/agents/scout.md"] == "cursor"
    assert by_path["agents/scout.md"] == "antigravity"
    emitted = set(by_path.values())
    warned = {warn["target"] for warn in payload["warnings"]}
    assert emitted | warned == {t.value for t in ACTIVE_AGENT_TARGETS}

    subset = ["compile", str(spec), "-o", str(tmp_path / "ide"), "-t", "cursor,antigravity_ide"]
    assert cli_main([*subset, "-f", "json"]) == int(ExitCode.OK)
    payload = cast("dict[str, Any]", json.loads(capsys.readouterr().out))
    assert {art["rel_path"]: art["target"] for art in payload["artifacts"]} == {
        ".cursor/agents/scout.md": "cursor",
        "agents/scout.md": "antigravity_ide",
    }
    assert cli_main(["check", str(spec), "-o", str(tmp_path / "ide"), "-t", "cursor"]) == 0
    _ = capsys.readouterr()


def test_twelve_mcp_providers_share_one_data_driven_json_emitter(tmp_path: Path) -> None:
    assert len(ALL_MCP_TARGETS) == len(set(ALL_MCP_TARGETS)) == 12
    assert ALL_MCP_TARGETS[: len(ACTIVE_MCP_TARGETS)] == ACTIVE_MCP_TARGETS
    assert len(ACTIVE_MCP_TARGETS) == 6
    json_backed = {
        provider
        for provider in ALL_MCP_TARGETS
        if isinstance(get_mcp_emitter(provider), DataDrivenJsonMcpEmitter)
    }
    assert json_backed == _JSON_PROVIDERS
    assert set(ALL_MCP_TARGETS) - json_backed == {HarnessId.CODEX, HarnessId.GROK}

    spec = tmp_path / "spec.json"
    spec.write_text(
        json.dumps(
            {
                "scope": {"kind": "user"},
                "servers": {"context7": {"transport": "http", "url": _CONTEXT7_URL}},
            }
        )
        + "\n",
        encoding="utf-8",
    )
    runner = CliRunner()
    for provider in ALL_MCP_TARGETS:
        root = tmp_path / f"root-{provider.value}"
        root.mkdir()
        args = ["compile", "--spec", str(spec), "-o", str(root), "--provider", provider.value]
        result = runner.invoke(mcp_app, [*args, "--no-permissions", "--format", "json"])
        assert result.exit_code == int(ExitCode.OK), (provider, result.output)
        files = [path for path in sorted(root.rglob("*")) if path.is_file()]
        assert len(files) == 1, (provider, files)
        caps = get_harness_profile(provider).mcp
        if provider not in _JSON_PROVIDERS:
            assert caps.kind == "toml"
            continue
        assert isinstance(caps, JsonMcpCaps)
        doc = json.loads(files[0].read_text(encoding="utf-8"))
        entry = doc[caps.top_key]["context7"]
        assert _CONTEXT7_URL in entry.values(), (provider, entry)
        clean = runner.invoke(
            mcp_app,
            ["check", "--spec", str(spec), "-o", str(root), "--provider", provider.value],
        )
        assert clean.exit_code == int(ExitCode.OK), (provider, clean.output)


def test_descriptors_are_derived_from_profiles_and_consistent() -> None:
    assert_all_descriptors_consistent()
    assert find_descriptor_inconsistencies(list_all_harnesses()) == ()
    descriptors = list_harness_descriptors()
    assert [d.harness_id for d in descriptors] == [p.harness_id for p in list_all_harnesses()]
    assert len(descriptors) == len(HarnessId)
    assert {d.harness_id for d in descriptors if d.is_agent_target} == set(ACTIVE_AGENT_TARGETS)
    assert {d.harness_id for d in descriptors if d.is_standalone_mcp_target} == set(ALL_MCP_TARGETS)
    assert {d.harness_id for d in descriptors if d.is_default_mcp_target} == set(ACTIVE_MCP_TARGETS)
    for desc in descriptors:
        profile = get_harness_profile(desc.harness_id)
        assert desc == describe_harness(profile)
        assert desc.mcp_kind == profile.mcp.kind
        assert desc.mcp_scope_paths == profile.paths.get("mcp")
        assert desc.manifest_paths == profile.plugins.manifest_paths
        if desc.is_standalone_mcp_target:
            assert desc.mcp_scope_paths is not None
            assert desc.leak_scan_paths == desc.mcp_scope_paths.project

    claude = describe_harness(get_harness_profile(HarnessId.CLAUDE))
    assert claude.command_rel_template(staged=True) == "claude/commands/{slug}.md"
    assert claude.command_rel_template(staged=False) == ".claude/commands"
    ntm = describe_harness(get_harness_profile(HarnessId.NTM))
    assert ntm.command_rel_template(staged=True) is None
    assert ntm.command_rel_template(staged=False) is None
    for harness in STAGED_COMMAND_REL_TEMPLATES:
        assert get_harness_profile(harness).commands.supported is True


def _without_mcp_paths(profile: HarnessProfile) -> HarnessProfile:
    kept = {key: value for key, value in profile.paths.items() if key != "mcp"}
    return profile.evolve(paths=pmap_from(kept))


def test_descriptor_consistency_fails_closed_on_every_disagreement(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    claude = get_harness_profile(HarnessId.CLAUDE)
    ntm = get_harness_profile(HarnessId.NTM)
    claude_caps = claude.mcp
    assert isinstance(claude_caps, JsonMcpCaps)
    claude_mcp_paths = claude.paths["mcp"]
    unsupported = UnsupportedMcpCaps(kind="unsupported")
    cases: list[tuple[HarnessProfile, str]] = [
        (claude.evolve(mcp=unsupported), "claude: standalone MCP target without a file-based"),
        (_without_mcp_paths(claude), "claude: standalone MCP target without MCP scope paths"),
        (ntm.evolve(mcp=claude_caps), "ntm: file-based MCP format is not a registered MCP"),
        (
            claude.evolve(mcp=claude_caps.evolve(project_scope_supported=False)),
            "claude: project_scope_supported disagrees with MCP project paths",
        ),
        (
            claude.evolve(
                mcp=claude_caps.evolve(jsonc_refusal=True),
                paths=pmap_from({**claude.paths, "mcp": claude_mcp_paths.evolve(user=())}),
            ),
            "claude: jsonc_refusal requires a user-scope MCP path",
        ),
        (
            claude.evolve(agents=claude.agents.evolve(format="unsupported")),
            "claude: agent target with unsupported agent format",
        ),
        (
            claude.evolve(commands=claude.commands.evolve(supported=False, format="unsupported")),
            "claude: staged command template for unsupported commands surface",
        ),
    ]
    for broken, expected in cases:
        problems = find_descriptor_inconsistencies((broken,))
        assert any(problem.startswith(expected) for problem in problems), (expected, problems)

    broken_all = tuple(case[0] for case in cases)
    assert list(find_descriptor_inconsistencies(broken_all)) == sorted(
        find_descriptor_inconsistencies(tuple(reversed(broken_all)))
    )
    monkeypatch.setattr(harness_registry, "list_all_harnesses", lambda: broken_all)
    with pytest.raises(DomainError) as exc_info:
        assert_all_descriptors_consistent()
    assert exc_info.value.exit_code is ExitCode.VALIDATION
    assert exc_info.value.reason_code is ReasonCode.VALIDATION_FAILED
