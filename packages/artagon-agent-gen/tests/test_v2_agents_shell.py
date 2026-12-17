"""Comprehensive v2 Phase 3B tests: Jinja2 sandbox, loaders, Python DSL security, 9 emitters, golden parity."""

from __future__ import annotations

import difflib
import hashlib
import importlib.util
import json
import marshal
import os
import struct
import tomllib
from collections.abc import Mapping
from functools import lru_cache
from pathlib import Path
from typing import cast
from urllib.parse import urlsplit

import jsonschema
import pytest
from referencing import Registry, Resource
from referencing.jsonschema import DRAFT7, DRAFT202012

from artagon_agent_gen.domain.agents.body import (
    MarkdownRoleBody,
    RoleSection,
    StructuredRoleBody,
    TemplateRoleBody,
)
from artagon_agent_gen.domain.agents.builder import agent, agent_bundle
from artagon_agent_gen.domain.agents.capabilities import (
    FileEdit,
    FileGlob,
    FileRead,
    FileSearch,
    McpTool,
    ShellExec,
    SubagentSpawn,
    WebSearch,
)
from artagon_agent_gen.domain.agents.policies import FullWritePolicy, ReadOnlyPolicy
from artagon_agent_gen.domain.agents.spec import AgentBundle
from artagon_agent_gen.domain.agents.targets.antigravity import AntigravityTargetConfig
from artagon_agent_gen.domain.agents.targets.cao import (
    CaoClaudeConfig,
    CaoContainerConfig,
    CaoKiroConfig,
    CaoPathMap,
    CaoProfileConfig,
)
from artagon_agent_gen.domain.agents.targets.claude import (
    ClaudeCliJsonConfig,
    ClaudeExperimentalConfig,
    ClaudePluginConfig,
    ClaudeStandaloneConfig,
)
from artagon_agent_gen.domain.agents.targets.codex import (
    CodexDefaultPermissions,
    CodexFeaturesConfig,
    CodexInheritParentPermission,
    CodexSandboxPermission,
    CodexTargetConfig,
    OpenAiSkillSidecar,
    OpenAiSkillToolDep,
)
from artagon_agent_gen.domain.agents.targets.copilot import CopilotHandoff, CopilotTargetConfig
from artagon_agent_gen.domain.agents.targets.kimi_opencode_gemini import (
    GeminiTargetConfig,
    KimiTargetConfig,
    OpenCodeTargetConfig,
)
from artagon_agent_gen.domain.agents.targets.ntm import NtmPersonaConfig, NtmPersonaSetDef
from artagon_agent_gen.domain.collections import pmap_from
from artagon_agent_gen.domain.config.drift import DriftKind
from artagon_agent_gen.domain.errors import DomainError, ExitCode, ReasonCode
from artagon_agent_gen.domain.harnesses.ids import ACTIVE_AGENT_TARGETS, HarnessId
from artagon_agent_gen.domain.hooks.events import CanonicalHookEvent, CoreHookEvent
from artagon_agent_gen.domain.hooks.models import (
    AgentHook,
    CommandHook,
    HookRule,
    HttpHook,
    PromptHook,
)
from artagon_agent_gen.domain.hooks.trust import mint_operator_trust_context
from artagon_agent_gen.domain.mcp.servers import (
    McpServerSpec,
    McpTimeouts,
    StdioMcpServer,
    StreamableHttpMcpServer,
)
from artagon_agent_gen.domain.primitives import (
    RawAgentSlug,
    RawEnvVarName,
    RawKebabSlug,
    RawMcpArgStr,
    RawMcpCommandStr,
    RawMcpHeaderName,
    RawMcpServerKey,
    RawMcpToolPattern,
    RawSafeRelPath,
    RawSha256Hex,
)
from artagon_agent_gen.domain.security.secrets import EnvRefValue
from artagon_agent_gen.ports.filesystem import ExistingFileSnapshot
from artagon_agent_gen.ports.templates import TemplatePort
from artagon_agent_gen.shell.fs import DirFdFilesystemAdapter
from artagon_agent_gen.shell.jinja import StrictJinjaTemplateAdapter
from artagon_agent_gen.shell.loaders.agents import (
    load_agent_bundle,
    load_agent_bundle_from_root,
    load_agent_markdown,
    load_agent_toml,
    load_agent_yaml,
)
from artagon_agent_gen.shell.loaders.mcp import strict_yaml_loads
from artagon_agent_gen.shell.loaders.python_dsl import load_python_dsl
from artagon_agent_gen.shell.targets._shared import CompiledArtifact
from artagon_agent_gen.shell.targets.compiler import (
    check_compiled_bundle,
    compile_bundle,
    read_manifest_snapshots,
    write_compiled_bundle,
)
from artagon_agent_gen.shell.targets.manifests import plan_manifest_sync_artifacts
from artagon_agent_gen.shell.targets.registry import AGENT_EMITTER_REGISTRY, get_agent_emitter
from artagon_agent_gen.shell.targets.schema import (
    DRAFT_2020_12_URI,
    AgentSchemaScope,
    export_agent_schema,
    render_agent_schema,
)
from artagon_agent_gen.shims.constants import NTM_PROTOCOL_LINT_RE
from artagon_agent_gen.shims.parsing import split_frontmatter

from ._support.fakes.filesystem import InMemoryFilesystemFake

TESTS_DIR = Path(__file__).resolve().parent
PACKAGE_ROOT = TESTS_DIR.parent
SCHEMAS_DIR = PACKAGE_ROOT / "src" / "artagon_agent_gen" / "data" / "schemas" / "providers"
GOLDEN_ROOT = TESTS_DIR / "fixtures" / "golden_v1"
GOLDEN_MANIFEST = GOLDEN_ROOT / "manifest.json"
QMD_PLUGIN_DIR = TESTS_DIR / "fixtures" / "upstream" / "qmd_plugin"
QMD_AGENTS_YAML = QMD_PLUGIN_DIR / "agent-gen" / "agents.yaml"

_SCHEMA_BASE_URI = "https://schemas.artagon.invalid/"


# ---------------------------------------------------------------------------
# Offline vendored JSON Schema validator helpers ([ASTRA-3])
# ---------------------------------------------------------------------------


def _draft_for_schema(doc: Mapping[str, object]) -> tuple[type[object], object]:
    uri = str(doc.get("$schema", ""))
    if "draft-07" in uri:
        return jsonschema.Draft7Validator, DRAFT7
    return jsonschema.Draft202012Validator, DRAFT202012


@lru_cache(maxsize=1)
def _schema_registry() -> Registry[object]:
    resources: list[tuple[str, Resource[object]]] = []
    for path in sorted(SCHEMAS_DIR.rglob("*.schema.json")):
        rel = path.relative_to(SCHEMAS_DIR).as_posix()
        doc = cast("dict[str, object]", json.loads(path.read_text(encoding="utf-8")))
        uri = str(doc.get("$schema", ""))
        spec = DRAFT7 if "draft-07" in uri else DRAFT202012
        res = Resource.from_contents(doc, default_specification=spec)
        resources.append((f"{_SCHEMA_BASE_URI}{rel}", res))
        if isinstance(doc.get("$id"), str):
            resources.append((str(doc["$id"]), res))
    return Registry().with_resources(resources)


def _is_valid_uri(value: object) -> bool:
    if not isinstance(value, str) or not value:
        return False
    if any(ord(ch) <= 0x20 or ord(ch) == 0x7F for ch in value):
        return False
    parsed = urlsplit(value)
    return bool(parsed.scheme) and bool(parsed.netloc or parsed.path)


@lru_cache(maxsize=64)
def _validator_for(rel_schema_path: str) -> jsonschema.Draft202012Validator:
    doc = cast("dict[str, object]", json.loads((SCHEMAS_DIR / rel_schema_path).read_text("utf-8")))
    jsonschema.Draft202012Validator.check_schema(doc)
    effective = {**doc}
    effective.setdefault("$id", f"{_SCHEMA_BASE_URI}{rel_schema_path}")
    checker = jsonschema.FormatChecker(
        formats=jsonschema.Draft202012Validator.FORMAT_CHECKER.checkers.keys()
    )
    for name, (func, raises) in jsonschema.Draft202012Validator.FORMAT_CHECKER.checkers.items():
        checker.checks(name, raises)(func)
    checker.checks("uri")(_is_valid_uri)
    return jsonschema.Draft202012Validator(
        effective,
        registry=_schema_registry(),
        format_checker=checker,
    )


def _assert_matches_schema(instance: object, rel_schema_path: str, label: str) -> None:
    validator = _validator_for(rel_schema_path)
    errors = sorted(validator.iter_errors(instance), key=lambda err: list(err.path))
    if errors:
        joined = "; ".join(
            f"{'/'.join(str(p) for p in err.path) or '<root>'}: {err.message}" for err in errors[:5]
        )
        raise AssertionError(f"{label} failed {rel_schema_path}: {joined}")


def _parse_frontmatter(text: str) -> tuple[dict[str, object], str]:
    fm_raw, body = split_frontmatter(text)
    parsed = strict_yaml_loads(fm_raw)
    assert isinstance(parsed, dict)
    return cast("dict[str, object]", parsed), body


def _validate_opencode_bytes(_rel: str, _raw: bytes, text: str) -> None:
    fm, body = _parse_frontmatter(text)
    assert body.strip()
    assert fm.get("mode") in ("primary", "subagent", "all")


def _validate_cursor_bytes(text: str) -> None:
    fm, body = _parse_frontmatter(text)
    assert body.strip()
    assert isinstance(fm.get("name"), str)
    assert isinstance(fm.get("description"), str)


def _validate_cao_bytes(rel: str, _raw: bytes, text: str) -> None:
    fm, body = _parse_frontmatter(text)
    assert body.strip()
    _assert_matches_schema(fm, "cao/agent_profile.schema.json", rel)


def _validate_emitted_artifact(art: CompiledArtifact) -> None:
    text = art.content.decode("utf-8")
    assert "\r" not in text
    assert text.endswith("\n")
    rel = str(art.rel_path)
    dispatch = {
        HarnessId.CLAUDE: lambda: _validate_claude_bytes(rel, text),
        HarnessId.ANTIGRAVITY: lambda: _validate_antigravity_bytes(rel, text),
        HarnessId.COPILOT: lambda: _validate_copilot_bytes(rel, text),
        HarnessId.CODEX: lambda: _validate_codex_bytes(rel, text),
        HarnessId.KIMI: lambda: _validate_kimi_bytes(rel, text),
        HarnessId.OPENCODE: lambda: _validate_opencode_bytes(rel, art.content, text),
        HarnessId.GEMINI: lambda: _validate_gemini_bytes(text),
        HarnessId.NTM: lambda: _validate_ntm_bytes(rel, art.content, text),
        HarnessId.CAO: lambda: _validate_cao_bytes(rel, art.content, text),
        HarnessId.CURSOR: lambda: _validate_cursor_bytes(text),
        HarnessId.ANTIGRAVITY_IDE: lambda: _validate_antigravity_bytes(rel, text),
    }
    dispatch[art.target]()


def _validate_claude_bytes(rel: str, text: str) -> None:
    if rel.endswith("plugin.json"):
        _assert_matches_schema(
            json.loads(text),
            "claude/plugin-manifest.official-ref.schema.json",
            rel,
        )
        return
    if rel.endswith(".json"):
        parsed = cast("dict[str, dict[str, object]]", json.loads(text))
        assert parsed
        for slug, entry in parsed.items():
            assert isinstance(entry.get("prompt"), str)
            assert str(entry["prompt"]).strip()
            fm_view = {"name": slug, **{k: v for k, v in entry.items() if k != "prompt"}}
            _assert_matches_schema(fm_view, "claude/agent-frontmatter.derived.schema.json", rel)
            if "hooks" in entry:
                _assert_matches_schema(
                    {"hooks": entry["hooks"]},
                    "claude/hooks.derived.schema.json",
                    f"{rel}#hooks",
                )
        return
    fm, body = _parse_frontmatter(text)
    assert body.strip()
    _assert_matches_schema(fm, "claude/agent-frontmatter.derived.schema.json", rel)
    if "hooks" in fm:
        _assert_matches_schema({"hooks": fm["hooks"]}, "claude/hooks.derived.schema.json", rel)


def _validate_antigravity_bytes(rel: str, text: str) -> None:
    fm, body = _parse_frontmatter(text)
    assert body.strip()
    assert fm.get("model") in ("inherit", "flash", "pro")
    _assert_matches_schema(fm, "antigravity/agent-config.source-derived.schema.json", rel)
    subagent_view: dict[str, object] = {
        "name": fm["name"],
        "description": fm["description"],
        "system_instructions": body.strip(),
    }
    if "tools" in fm:
        subagent_view["tools"] = fm["tools"]
    _assert_matches_schema(
        subagent_view,
        "antigravity/subagent-config.source-derived.schema.json",
        rel,
    )


def _validate_copilot_bytes(rel: str, text: str) -> None:
    if rel.endswith("plugin.json"):
        _assert_matches_schema(
            json.loads(text),
            "copilot/plugin-manifest.derived.schema.json",
            rel,
        )
        return
    fm, body = _parse_frontmatter(text)
    assert body.strip()
    assert len(body.strip("\n")) <= 30_000
    _assert_matches_schema(fm, "copilot/agent-frontmatter.derived.schema.json", rel)
    if "mcp-servers" in fm:
        _assert_matches_schema(
            {"mcpServers": fm["mcp-servers"]},
            "copilot/mcp-config.derived.schema.json",
            f"{rel}#mcp-servers",
        )


def _validate_codex_bytes(rel: str, text: str) -> None:
    if rel.endswith(".yaml"):
        parsed_yaml = strict_yaml_loads(text)
        _assert_matches_schema(parsed_yaml, "codex/openai-skill-metadata.derived.schema.json", rel)
        return
    parsed_toml = tomllib.loads(text)
    _assert_matches_schema(parsed_toml, "codex/custom-agent-toml.derived.schema.json", rel)
    if "mcp_servers" in parsed_toml:
        _assert_matches_schema(
            {"mcp_servers": parsed_toml["mcp_servers"]},
            "codex/mcp-config-toml.derived.schema.json",
            rel,
        )


def _validate_kimi_bytes(rel: str, text: str) -> None:
    if rel.endswith(".yaml"):
        parsed = cast("dict[str, object]", strict_yaml_loads(text))
        assert parsed.get("version") == 1
        assert isinstance(parsed.get("agent"), dict)
        return
    if rel.startswith("kimi/legacy/"):
        assert text.strip()
        return
    fm, body = _parse_frontmatter(text)
    assert body.strip()
    _assert_matches_schema(fm, "kimi/agent-frontmatter.derived.schema.json", rel)


def _validate_gemini_bytes(text: str) -> None:
    fm, body = _parse_frontmatter(text)
    assert body.strip()
    assert isinstance(fm.get("name"), str)
    kind = fm.get("kind")
    assert kind in ("local", "remote")
    if kind == "remote":
        assert isinstance(fm.get("agent_card_url"), str)
    else:
        assert "agent_card_url" not in fm


def _validate_ntm_bytes(rel: str, raw: bytes, text: str) -> None:
    assert NTM_PROTOCOL_LINT_RE.search(text) is None
    if rel.endswith(".toml"):
        parsed = tomllib.loads(text)
        personas = parsed.get("personas")
        assert isinstance(personas, list)
        assert len(personas) >= 1
        for entry in personas:
            assert isinstance(entry, dict)
            assert ("system_prompt" in entry) != ("system_prompt_append" in entry)
        return
    assert not text.startswith("---")
    assert len(raw) <= 4096


# ---------------------------------------------------------------------------
# 1. Golden v1 byte-parity test ([FABLE-5])
# ---------------------------------------------------------------------------


def test_golden_v1_qmd_agents_byte_for_byte_parity(tmp_path: Path) -> None:
    """All 16 generated QMD files from migrated v2 agents.yaml match golden_v1 byte-for-byte."""
    loaded_bundle = load_agent_yaml(QMD_AGENTS_YAML)

    out_dir = tmp_path / "out"
    out_dir.mkdir()
    for manifest_rel in (
        ".claude-plugin/plugin.json",
        ".plugin/plugin.json",
        ".copilot-plugin/plugin.json",
    ):
        dst = out_dir / manifest_rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_bytes((QMD_PLUGIN_DIR / manifest_rel).read_bytes())

    fs = DirFdFilesystemAdapter()
    root = fs.open_root(out_dir, writable=True)
    try:
        snapshots = read_manifest_snapshots(root, fs, loaded_bundle)
        result = compile_bundle(
            loaded_bundle,
            sync_manifests=True,
            existing_snapshots=snapshots,
        )
        report = write_compiled_bundle(result, root, fs)
        assert report.error is None
        assert check_compiled_bundle(result, root, fs).has_drift is False
    finally:
        fs.close_root(root)

    manifest = cast("dict[str, object]", json.loads(GOLDEN_MANIFEST.read_text("utf-8")))
    qmd_files = cast(
        "dict[str, dict[str, object]]",
        cast("dict[str, dict[str, object]]", manifest["suites"])["qmd_agents"]["files"],
    )
    assert len(result.artifacts) == 16
    assert {str(a.rel_path) for a in result.artifacts} == set(qmd_files.keys())

    for art in result.artifacts:
        rel = str(art.rel_path)
        _validate_emitted_artifact(art)
        meta = qmd_files[rel]
        expected_bytes = (GOLDEN_ROOT / str(meta["fixture_file"])).read_bytes()
        if art.content != expected_bytes:
            diff = "".join(
                difflib.unified_diff(
                    expected_bytes.decode("utf-8").splitlines(keepends=True),
                    art.content.decode("utf-8").splitlines(keepends=True),
                    fromfile=f"golden/{rel}",
                    tofile=f"v2/{rel}",
                )
            )
            raise AssertionError(f"Byte drift in {rel}:\n{diff}")
        assert hashlib.sha256(art.content).hexdigest() == str(meta["sha256"])
        assert len(art.content) == int(cast("int", meta["byte_length"]))


# ---------------------------------------------------------------------------
# 2. All 9 agent targets validated against vendored provider schemas ([ASTRA-3])
# ---------------------------------------------------------------------------


def _build_all_nine_targets_bundle() -> AgentBundle:
    http_srv: McpServerSpec = StreamableHttpMcpServer(
        transport="http",
        url="http://127.0.0.1:8181/mcp",
        headers=pmap_from(
            {
                RawMcpHeaderName("X-Api-Key"): EnvRefValue(
                    kind="env_ref", env_var=RawEnvVarName("QMD_API_KEY")
                )
            }
        ),
        bearer_token_env_var=RawEnvVarName("QMD_BEARER_TOKEN"),
    )
    stdio_srv: McpServerSpec = StdioMcpServer(
        transport="stdio",
        command=RawMcpCommandStr("uvx"),
        args=(RawMcpArgStr("qmd-mcp"),),
        timeouts=McpTimeouts(tool_timeout_sec=30),
    )
    hook_rule = HookRule(
        event=CanonicalHookEvent(kind="canonical", event=CoreHookEvent.PRE_TOOL_USE),
        matcher="Bash",
        handler=CommandHook(
            kind="command",
            command=RawMcpCommandStr("scripts/guard.sh"),
            args=(RawMcpArgStr("--strict"),),
        ),
        fail_closed=True,
        timeout_sec=15,
    )

    researcher = (
        agent("alpha-researcher", "Multi-target researcher across all 9 active harnesses.")
        .read_only(allow_read_only_shell=True)
        .with_capabilities(
            (
                FileRead(kind="file_read"),
                FileGlob(kind="file_glob"),
                FileSearch(kind="file_search"),
                ShellExec(kind="shell_exec", mode="read_only"),
                WebSearch(kind="web_search"),
                McpTool(
                    kind="mcp_tool",
                    server=RawMcpServerKey("qmd"),
                    tool_or_glob=RawMcpToolPattern("query"),
                    access="read",
                ),
                SubagentSpawn(
                    kind="subagent_spawn",
                    allowed_agents=(RawAgentSlug("beta-worker"),),
                ),
                SubagentSpawn(
                    kind="subagent_spawn",
                    allowed_agents=(RawAgentSlug("alpha-helper"),),
                ),
            )
        )
        .with_skills("qmd-search")
        .with_template(
            "# `{{ agent.slug }}`\n\nUse {{ mcp_tool('qmd', 'query') }} and {{ skill_ref('qmd-search') }} ({{ vars.tier }}).",
            template_vars={"tier": "v2"},
        )
        .with_claude(
            ClaudePluginConfig(scope="plugin", model="inherit", effort="medium", max_turns=12)
        )
        .with_antigravity(AntigravityTargetConfig(scope="plugin", model="inherit"))
        .with_copilot(
            CopilotTargetConfig(
                scope="project",
                model="gpt-5",
                handoffs=(
                    CopilotHandoff(
                        label="Escalate",
                        agent="beta-worker",
                        prompt="Continue investigation.",
                    ),
                ),
                metadata=pmap_from({"team": "platform"}),
                mcp_servers=pmap_from(
                    {
                        RawMcpServerKey("qmd"): http_srv,
                        RawMcpServerKey("local-tool"): stdio_srv,
                    }
                ),
            )
        )
        .with_codex(
            CodexTargetConfig(
                scope="project",
                model="gpt-5",
                permissions=CodexDefaultPermissions(
                    kind="default_permissions",
                    approval_policy="on-request",
                    network_access=False,
                ),
                features=CodexFeaturesConfig(shell_tool=True),
                mcp_servers=pmap_from(
                    {
                        RawMcpServerKey("qmd"): http_srv,
                        RawMcpServerKey("local-tool"): stdio_srv,
                    }
                ),
                emit_skill_sidecar=True,
                skill_sidecar=OpenAiSkillSidecar(
                    display_name="Alpha Researcher",
                    short_description="Cited local research.",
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
                model_preference="primary",
                when_to_use="Local research tasks",
            )
        )
        .with_opencode(OpenCodeTargetConfig(mode="subagent", color="#22aa88"))
        .with_gemini(GeminiTargetConfig(kind="local", model="inherit"))
        .with_ntm(
            NtmPersonaConfig(
                emit_part=True, emit_native_toml=True, persona_sets=(RawKebabSlug("core"),)
            )
        )
        .with_cao(
            CaoProfileConfig(
                provider="claude_code",
                role="reviewer",
                claude_config=CaoClaudeConfig(effort="medium"),
                mcp_servers=pmap_from(
                    {
                        RawMcpServerKey("qmd"): http_srv,
                        RawMcpServerKey("local-tool"): stdio_srv,
                    }
                ),
                container=CaoContainerConfig(
                    path_maps=(CaoPathMap(host="/workspace", guest="/app"),)
                ),
            )
        )
        .with_targets(*ACTIVE_AGENT_TARGETS)
    )

    cli_agent = (
        agent(
            "beta-cli", "Ephemeral CLI JSON, workspace Agy, remote Gemini, and Codex inherit agent."
        )
        .with_policy(FullWritePolicy(kind="full_write"))
        .with_capabilities(
            (
                FileRead(kind="file_read"),
                FileEdit(kind="file_edit"),
                SubagentSpawn(kind="subagent_spawn"),
            )
        )
        .with_sections(("Role", "Perform scoped operations."), title="Beta CLI")
        .with_claude(
            ClaudeCliJsonConfig(
                scope="cli_json",
                permission_mode="acceptEdits",
                mcp_servers=(RawMcpServerKey("qmd"),),
                hooks=(hook_rule,),
            )
        )
        .with_antigravity(
            AntigravityTargetConfig(
                scope="workspace",
                model="pro",
                emit_tools=True,
                command_execution_policy="auto",
                skills=(RawKebabSlug("qmd-search"),),
            )
        )
        .with_codex(
            CodexTargetConfig(
                scope="plugin_staged",
                permissions=CodexInheritParentPermission(kind="inherit_parent"),
            )
        )
        .with_kimi(KimiTargetConfig())
        .with_opencode(OpenCodeTargetConfig(mode="primary"))
        .with_gemini(
            GeminiTargetConfig(
                kind="remote",
                agent_card_url="https://agents.example.invalid/beta",
            )
        )
        .with_cao(CaoProfileConfig(provider="codex", role="developer"))
        .with_targets(
            HarnessId.CLAUDE,
            HarnessId.ANTIGRAVITY,
            HarnessId.CODEX,
            HarnessId.KIMI,
            HarnessId.OPENCODE,
            HarnessId.GEMINI,
            HarnessId.CAO,
        )
    )
    return agent_bundle(
        "all-nine-kit",
        researcher,
        cli_agent,
        ntm_persona_sets=(
            NtmPersonaSetDef(
                name=RawKebabSlug("core"),
                description="Core swarm personas",
                personas=("swarm-alpha-researcher",),
            ),
        ),
    )


def test_all_nine_targets_emit_schema_valid_bytes_and_exact_paths() -> None:
    bundle = _build_all_nine_targets_bundle()
    assert set(AGENT_EMITTER_REGISTRY.keys()) == set(ACTIVE_AGENT_TARGETS)
    for target in ACTIVE_AGENT_TARGETS:
        assert get_agent_emitter(target).harness == target.value

    trust = mint_operator_trust_context(trust_bundled_hooks=True, trust_project_stdio_mcp=True)
    result = compile_bundle(bundle, trust=trust)

    expected_paths = {
        ".cursor/agents/alpha-researcher.md",
        "agents/alpha-researcher.md",
        "agents/beta-cli.md",
        "assets/personas/alpha-researcher.md",
        "cao-profiles/alpha-researcher.md",
        "cao-profiles/beta-cli.md",
        "claude/agents/alpha-researcher.md",
        "claude/agents/beta-cli.json",
        "codex/agents/alpha-researcher.toml",
        "codex/agents/beta-cli.toml",
        "com.github.copilot/agents/alpha-researcher.agent.md",
        "gemini/agents/alpha-researcher.md",
        "gemini/agents/beta-cli.md",
        "kimi/agents/alpha-researcher.md",
        "kimi/legacy/alpha-researcher.md",
        "kimi/legacy/alpha-researcher.yaml",
        "ntm/personas.toml",
        "opencode/agents/alpha-researcher.md",
        "opencode/agents/beta-cli.md",
        "skills/alpha-researcher/agents/openai.yaml",
    }
    actual_paths = {str(art.rel_path) for art in result.artifacts}
    assert actual_paths == expected_paths
    assert len(result.artifacts) == len(expected_paths)

    by_path = {str(art.rel_path): art for art in result.artifacts}
    for art in result.artifacts:
        _validate_emitted_artifact(art)

    # Antigravity plugin scope: exact 3 keys {description, model, name}
    agy_plugin_fm, _ = _parse_frontmatter(by_path["agents/alpha-researcher.md"].content.decode())
    assert set(agy_plugin_fm.keys()) == {"name", "description", "model"}

    # Codex discriminated permissions: NEVER emit both sandbox_mode & default_permissions
    codex_dp = tomllib.loads(by_path["codex/agents/alpha-researcher.toml"].content.decode())
    assert "default_permissions" in codex_dp
    assert "sandbox_mode" not in codex_dp
    codex_inherit = tomllib.loads(by_path["codex/agents/beta-cli.toml"].content.decode())
    assert "sandbox_mode" not in codex_inherit
    assert "default_permissions" not in codex_inherit

    # OpenCode deterministic merge of ALL SubagentSpawn entries
    oc_alpha, _ = _parse_frontmatter(
        by_path["opencode/agents/alpha-researcher.md"].content.decode()
    )
    oc_perms = cast("dict[str, object]", oc_alpha["permission"])
    assert oc_perms["task"] == {"alpha-helper": "allow", "beta-worker": "allow"}
    oc_beta, _ = _parse_frontmatter(by_path["opencode/agents/beta-cli.md"].content.decode())
    assert cast("dict[str, object]", oc_beta["permission"])["task"] == "allow"

    # Claude CLI JSON fail-closed exit-2 wrapper on CommandHook
    cli_json = cast(
        "dict[str, dict[str, object]]",
        json.loads(by_path["claude/agents/beta-cli.json"].content.decode()),
    )
    hooks_obj = cast("dict[str, list[dict[str, object]]]", cli_json["beta-cli"]["hooks"])
    cmd_hook = cast("list[dict[str, object]]", hooks_obj["PreToolUse"][0]["hooks"])[0]
    assert str(cmd_hook["command"]).startswith("sh -c ")
    assert "exit 2" in str(cmd_hook["command"])

    # Kimi reuse warning emitted for beta-cli
    assert any(
        w.code == "kimi_reuses_claude_artifact" and w.agent == "beta-cli" for w in result.warnings
    )


# ---------------------------------------------------------------------------
# 3. Hook & project-scope stdio MCP trust gates in compiler ([OPUS-2])
# ---------------------------------------------------------------------------


def test_claude_cli_json_hooks_require_operator_trust() -> None:
    hook_rule = HookRule(
        event=CanonicalHookEvent(kind="canonical", event=CoreHookEvent.PRE_TOOL_USE),
        matcher="Bash",
        handler=CommandHook(kind="command", command=RawMcpCommandStr("scripts/check.sh")),
    )
    bundle = agent_bundle(
        "hook-gate",
        agent("guarded", "Agent carrying CLI JSON hooks.")
        .with_markdown("Run guarded tasks.")
        .with_claude(ClaudeCliJsonConfig(scope="cli_json", hooks=(hook_rule,)))
        .with_targets(HarnessId.CLAUDE),
    )

    with pytest.raises(DomainError) as exc_info:
        compile_bundle(bundle)
    assert exc_info.value.exit_code is ExitCode.TRUST_DENIED
    assert exc_info.value.reason_code is ReasonCode.HOOK_TRUST_REQUIRED

    allowed = compile_bundle(bundle, trust=mint_operator_trust_context(trust_bundled_hooks=True))
    assert len(allowed.artifacts) == 1
    _validate_emitted_artifact(allowed.artifacts[0])


def test_claude_standalone_hooks_allowlist_digest_gate() -> None:
    hook_rule = HookRule(
        event=CanonicalHookEvent(kind="canonical", event=CoreHookEvent.SESSION_START),
        handler=CommandHook(kind="command", command=RawMcpCommandStr("scripts/init.sh")),
    )
    bundle = agent_bundle(
        "pinned-kit",
        agent("pinned", "Standalone Claude agent with allowlist-pinned hook.")
        .with_markdown("Pinned hook agent.")
        .with_claude(ClaudeStandaloneConfig(scope="project", hooks=(hook_rule,)))
        .with_targets(HarnessId.CLAUDE),
    )
    digest = RawSha256Hex("a" * 64)
    wrong_digest = RawSha256Hex("b" * 64)

    with pytest.raises(DomainError) as exc_info:
        compile_bundle(
            bundle,
            bundle_sha256=wrong_digest,
            trust=mint_operator_trust_context(
                hook_allowlist=pmap_from({RawKebabSlug("pinned-kit"): digest})
            ),
        )
    assert exc_info.value.exit_code is ExitCode.TRUST_DENIED

    ok = compile_bundle(
        bundle,
        bundle_sha256=digest,
        trust=mint_operator_trust_context(
            hook_allowlist=pmap_from({RawKebabSlug("pinned-kit"): digest})
        ),
    )
    assert len(ok.artifacts) == 1
    _validate_emitted_artifact(ok.artifacts[0])


@pytest.mark.parametrize(
    "target",
    [
        pytest.param(HarnessId.CODEX, id="codex-project-stdio"),
        pytest.param(HarnessId.COPILOT, id="copilot-project-stdio"),
        pytest.param(HarnessId.CAO, id="cao-stdio"),
    ],
)
def test_project_stdio_mcp_requires_operator_trust(target: HarnessId) -> None:
    stdio_srv: McpServerSpec = StdioMcpServer(transport="stdio", command=RawMcpCommandStr("uvx"))
    builder = agent("stdio-test", "Stdio MCP trust test.").with_markdown("Body.")
    if target is HarnessId.CODEX:
        builder = builder.with_codex(
            CodexTargetConfig(
                scope="project",
                mcp_servers=pmap_from({RawMcpServerKey("srv"): stdio_srv}),
            )
        ).with_targets(HarnessId.CODEX)
    elif target is HarnessId.COPILOT:
        builder = builder.with_copilot(
            CopilotTargetConfig(
                scope="project",
                mcp_servers=pmap_from({RawMcpServerKey("srv"): stdio_srv}),
            )
        ).with_targets(HarnessId.COPILOT)
    else:
        builder = builder.with_cao(
            CaoProfileConfig(
                provider="claude_code",
                mcp_servers=pmap_from({RawMcpServerKey("srv"): stdio_srv}),
            )
        ).with_targets(HarnessId.CAO)
    bundle = agent_bundle("stdio-kit", builder)

    with pytest.raises(DomainError) as exc_info:
        compile_bundle(bundle)
    assert exc_info.value.exit_code is ExitCode.TRUST_DENIED
    assert exc_info.value.reason_code is ReasonCode.STDIO_MCP_TRUST_REQUIRED

    ok = compile_bundle(bundle, trust=mint_operator_trust_context(trust_project_stdio_mcp=True))
    assert len(ok.artifacts) == 1


# ---------------------------------------------------------------------------
# 4. Jinja2 ImmutableSandboxedEnvironment security suite ([OPUS-17])
# ---------------------------------------------------------------------------


def test_jinja_sandbox_blocks_mutation_and_preserves_shared_state() -> None:
    adapter = StrictJinjaTemplateAdapter()
    shared_list = ["a"]
    with pytest.raises(DomainError) as exc_info:
        adapter.render_rich("{{ items.append('x') }}", {"items": shared_list})
    assert exc_info.value.exit_code is ExitCode.VALIDATION
    assert exc_info.value.reason_code is ReasonCode.TEMPLATE_RENDER_ERROR
    assert shared_list == ["a"]

    shared_dict = {"k": "v"}
    with pytest.raises(DomainError) as dict_exc:
        adapter.render_rich("{{ data.update({'pwn': '1'}) }}", {"data": shared_dict})
    assert dict_exc.value.exit_code is ExitCode.VALIDATION
    assert dict_exc.value.reason_code is ReasonCode.TEMPLATE_RENDER_ERROR
    assert shared_dict == {"k": "v"}


def test_jinja_sandbox_rejects_undeclared_variables_without_leaks() -> None:
    adapter = StrictJinjaTemplateAdapter()
    secret_canary = "TOP_SECRET_CANARY_9981"
    with pytest.raises(DomainError) as exc_info:
        adapter.render("Hello {{ missing_var }}", {"safe": secret_canary})
    assert exc_info.value.exit_code is ExitCode.VALIDATION
    assert exc_info.value.reason_code is ReasonCode.TEMPLATE_RENDER_ERROR
    assert secret_canary not in str(exc_info.value)
    assert "missing_var" not in str(exc_info.value)


def test_plain_template_port_adapter_works_in_compiler() -> None:
    class _StubTemplates:
        def render(self, template: str, variables: Mapping[str, str]) -> str:
            return template.replace("{{ name }}", variables["name"])

    stub: TemplatePort = _StubTemplates()
    bundle = agent_bundle(
        "stub-kit",
        agent("stub-agent", "Rendered with plain TemplatePort.")
        .with_template("# {{ name }}\n\nRendered via stub.", template_vars={"name": "Stubbed"})
        .with_targets(HarnessId.CLAUDE),
    )
    res = compile_bundle(bundle, templates=stub)
    assert "# Stubbed" in res.artifacts[0].content.decode("utf-8")


# ---------------------------------------------------------------------------
# 5. Python DSL security suite including PEP 552 .pyc poisoning ([OPUS-3])
# ---------------------------------------------------------------------------


_VALID_DSL_SOURCE = """from artagon_agent_gen.domain.agents.builder import agent, agent_bundle
from artagon_agent_gen.domain.harnesses.ids import HarnessId

def build_bundle():
    return agent_bundle(
        "clean-dsl-bundle",
        agent("dsl-agent", "Built from trusted Python DSL.")
        .with_markdown("# DSL Agent\\n\\nClean body.")
        .with_targets(HarnessId.CLAUDE),
    )
"""


def _write_clean_dsl(path: Path, source: str = _VALID_DSL_SOURCE) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(source, encoding="utf-8")
    os.chmod(path.parent, 0o700)
    os.chmod(path, 0o600)
    return path


def test_python_dsl_refuses_without_explicit_trust(tmp_path: Path) -> None:
    root = tmp_path / "proj"
    dsl = _write_clean_dsl(root / "spec.py")

    with pytest.raises(DomainError) as exc_info:
        load_python_dsl(dsl, project_root=root, trust_python_dsl=False)
    assert exc_info.value.exit_code is ExitCode.TRUST_DENIED
    assert exc_info.value.reason_code is ReasonCode.DSL_TRUST_REQUIRED


def test_python_dsl_executes_cleanly_and_emits_stderr_audit(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    root = tmp_path / "proj"
    dsl = _write_clean_dsl(root / "spec.py")

    loaded = load_python_dsl(dsl, project_root=root, trust_python_dsl=True)
    captured = capsys.readouterr()
    assert str(loaded.name) == "clean-dsl-bundle"
    assert captured.out == ""
    audit = cast("dict[str, object]", json.loads(captured.err.strip()))
    assert audit["event"] == "python_dsl_exec"
    assert audit["rel_path"] == "spec.py"
    assert audit["sha256"] == hashlib.sha256(dsl.read_bytes()).hexdigest()


def test_python_dsl_refuses_outside_root_symlink_hardlink_and_writable(tmp_path: Path) -> None:
    root = tmp_path / "proj"
    root.mkdir(mode=0o700)
    os.chmod(root, 0o700)
    outside = _write_clean_dsl(tmp_path / "outside.py")

    # 1. Outside project_root (absolute and traversal)
    for bad_ref in (outside, "../outside.py"):
        with pytest.raises(DomainError) as exc_info:
            load_python_dsl(bad_ref, project_root=root, trust_python_dsl=True)
        assert exc_info.value.exit_code is ExitCode.PATH_SAFETY

    # 2. Symlink leaf inside project_root
    symlink_leaf = root / "link.py"
    symlink_leaf.symlink_to(outside)
    with pytest.raises(DomainError) as sym_exc:
        load_python_dsl(symlink_leaf, project_root=root, trust_python_dsl=True)
    assert sym_exc.value.exit_code is ExitCode.PATH_SAFETY
    assert sym_exc.value.reason_code is ReasonCode.SYMLINK_REJECTED

    # 3. Hardlink (st_nlink > 1)
    hard_src = _write_clean_dsl(root / "hard_src.py")
    hard_dst = root / "hard_dst.py"
    os.link(hard_src, hard_dst)
    with pytest.raises(DomainError) as hl_exc:
        load_python_dsl(hard_dst, project_root=root, trust_python_dsl=True)
    assert hl_exc.value.exit_code is ExitCode.PATH_SAFETY
    assert hl_exc.value.reason_code is ReasonCode.HARDLINK_REJECTED

    # 4. Group-writable & world-writable DSL file
    writable_file = _write_clean_dsl(root / "writable.py")
    os.chmod(writable_file, 0o664)
    with pytest.raises(DomainError) as gw_exc:
        load_python_dsl(writable_file, project_root=root, trust_python_dsl=True)
    assert gw_exc.value.exit_code is ExitCode.PATH_SAFETY

    # 5. Group/world-writable parent directory
    bad_dir = root / "open_dir"
    bad_dir.mkdir()
    nested = _write_clean_dsl(bad_dir / "spec.py")
    os.chmod(bad_dir, 0o775)  # noqa: S103
    with pytest.raises(DomainError) as dir_exc:
        load_python_dsl(nested, project_root=root, trust_python_dsl=True)
    assert dir_exc.value.exit_code is ExitCode.PATH_SAFETY


def test_python_dsl_ignores_pep552_unchecked_hash_poisoned_pyc(tmp_path: Path) -> None:
    """PEP 552 unchecked-hash __pycache__/*.pyc payload is NEVER executed ([OPUS-3])."""
    root = tmp_path / "proj"
    dsl = _write_clean_dsl(root / "spec.py")
    canary_path = tmp_path / "pwned_canary.txt"

    poison_source = (
        f"from pathlib import Path\n"
        f"Path({str(canary_path)!r}).write_text('POISONED', encoding='utf-8')\n"
        f"raise RuntimeError('poisoned pyc executed!')\n"
    )
    poison_code = compile(poison_source, str(dsl), "exec")
    pyc_path = Path(importlib.util.cache_from_source(str(dsl)))
    pyc_path.parent.mkdir(parents=True, exist_ok=True)
    # PEP 552 unchecked-hash header: magic (4) + bit_field=0b01 (4) + siphash/8-byte hash (8)
    header = (
        importlib.util.MAGIC_NUMBER + struct.pack("<I", 0b01) + b"\xde\xad\xbe\xef\xca\xfe\xba\xbe"
    )
    pyc_path.write_bytes(header + marshal.dumps(poison_code))

    loaded = load_python_dsl(dsl, project_root=root, trust_python_dsl=True)
    assert str(loaded.name) == "clean-dsl-bundle"
    assert not canary_path.exists()


# ---------------------------------------------------------------------------
# 6. Manifest sync purity, APFS/NFC collision, write/check & drift ([SOL-12])
# ---------------------------------------------------------------------------


def test_manifest_sync_purity_over_in_memory_filesystem_fake() -> None:
    """manifests.py merges solely from pre-read snapshots over InMemoryFilesystemFake (0 disk I/O)."""
    fake_fs = InMemoryFilesystemFake()
    virtual_root = Path("/virtual/plugin-root")
    fake_fs.add_file(
        virtual_root,
        ".claude-plugin/plugin.json",
        json.dumps(
            {"name": "mem-kit", "version": "1.0.0", "skills": "./skills/", "agents": []}
        ).encode()
        + b"\n",
    )
    fake_fs.add_file(
        virtual_root,
        ".copilot-plugin/plugin.json",
        json.dumps({"name": "mem-kit", "version": "1.0.0", "skills": "./skills/"}).encode() + b"\n",
    )
    bundle = agent_bundle(
        "mem-kit",
        agent("mem-agent", "Pure in-memory manifest sync test.")
        .with_markdown("# Mem\n\nBody.")
        .with_targets(HarnessId.CLAUDE, HarnessId.COPILOT),
    )

    root = fake_fs.open_root(virtual_root, writable=True)
    snapshots = read_manifest_snapshots(root, fake_fs, bundle)
    result = compile_bundle(bundle, sync_manifests=True, existing_snapshots=snapshots)
    paths = {str(a.rel_path) for a in result.artifacts}
    # .plugin/plugin.json was absent so it must NOT be created!
    assert paths == {
        ".claude-plugin/plugin.json",
        ".copilot-plugin/plugin.json",
        "claude/agents/mem-agent.md",
        "com.github.copilot/agents/mem-agent.agent.md",
    }

    claude_manifest = json.loads(
        next(
            a for a in result.artifacts if str(a.rel_path) == ".claude-plugin/plugin.json"
        ).content.decode()
    )
    assert claude_manifest["agents"] == ["./claude/agents/mem-agent.md"]
    assert claude_manifest["skills"] == "./skills/"

    write_rep = write_compiled_bundle(result, root, fake_fs)
    assert write_rep.error is None
    assert len(write_rep.written) == 4
    assert check_compiled_bundle(result, root, fake_fs).has_drift is False

    # Second write is idempotent -> all unchanged
    second_rep = write_compiled_bundle(result, root, fake_fs)
    assert second_rep.written == ()
    assert len(second_rep.unchanged) == 4

    # Drift detection: modify one file and replace another with a symlink
    fake_fs.add_file(virtual_root, "claude/agents/mem-agent.md", b"drifted\n")
    fake_fs.add_symlink(virtual_root, ".copilot-plugin/plugin.json", "/etc/hosts")
    drift = check_compiled_bundle(result, root, fake_fs)
    assert drift.has_drift is True
    assert drift.exit_code is ExitCode.DRIFT
    kinds = {str(e.rel_path): e.kind for e in drift.entries}
    assert kinds == {
        ".copilot-plugin/plugin.json": DriftKind.SYMLINK_REJECTED,
        "claude/agents/mem-agent.md": DriftKind.MODIFIED,
    }
    fake_fs.close_root(root)


def test_manifest_sync_rejects_duplicate_json_keys() -> None:
    bundle = agent_bundle(
        "dup-kit",
        agent("a", "Desc.").with_markdown("Body.").with_targets(HarnessId.CLAUDE),
    )
    compiled = compile_bundle(bundle)
    bad_snap = ExistingFileSnapshot(
        rel_path=RawSafeRelPath(".claude-plugin/plugin.json"),
        exists=True,
        content=b'{"name": "dup-kit", "name": "dup-kit"}\n',
    )
    with pytest.raises(DomainError) as exc_info:
        plan_manifest_sync_artifacts(
            bundle,
            compiled.artifacts,
            {RawSafeRelPath(".claude-plugin/plugin.json"): bad_snap},
        )
    assert exc_info.value.exit_code is ExitCode.VALIDATION
    assert exc_info.value.reason_code is ReasonCode.SCHEMA_PARSE_ERROR


@pytest.mark.parametrize(
    ("path_a", "path_b"),
    [
        pytest.param("agents/Demo.md", "agents/demo.md", id="apfs-casefold"),
        pytest.param("agents/caf\u00e9.md", "agents/cafe\u0301.md", id="nfc-nfd-collision"),
    ],
)
def test_compiler_detects_apfs_and_nfc_output_collisions(path_a: str, path_b: str) -> None:
    bundle = agent_bundle(
        "collision-kit",
        agent("agent-one", "First agent.")
        .with_markdown("One.")
        .with_antigravity(AntigravityTargetConfig(output_path=RawSafeRelPath(path_a)))
        .with_targets(HarnessId.ANTIGRAVITY),
        agent("agent-two", "Second agent.")
        .with_markdown("Two.")
        .with_antigravity(AntigravityTargetConfig(output_path=RawSafeRelPath(path_b)))
        .with_targets(HarnessId.ANTIGRAVITY),
    )
    with pytest.raises(DomainError) as exc_info:
        compile_bundle(bundle)
    assert exc_info.value.exit_code is ExitCode.PATH_SAFETY
    assert exc_info.value.reason_code is ReasonCode.PATH_COLLISION


def test_strict_projections_and_ntm_runtime_caps() -> None:
    bundle = agent_bundle(
        "strict-kit",
        agent("agy-strict", "Strict warning gate.")
        .with_capabilities((FileRead(kind="file_read"),))
        .with_markdown("Body.")
        .with_targets(HarnessId.ANTIGRAVITY),
    )
    with pytest.raises(DomainError) as exc_info:
        compile_bundle(bundle, strict_projections=True)
    assert exc_info.value.exit_code is ExitCode.POLICY

    ok = compile_bundle(
        bundle,
        strict_projections=True,
        acknowledged_warnings=("agy_plugin_tools_stripped",),
    )
    assert len(ok.artifacts) == 1

    # NTM template rendering exceeding 4096 bytes fails POLICY
    oversized = agent_bundle(
        "ntm-cap",
        agent("ntm-big", "Oversized template after expansion.")
        .with_template("{{ vars.pad }}", template_vars={"pad": "x" * 4200})
        .with_targets(HarnessId.NTM),
    )
    with pytest.raises(DomainError) as cap_exc:
        compile_bundle(oversized)
    assert cap_exc.value.exit_code is ExitCode.POLICY

    # NTM template rendering introducing forbidden protocol token fails POLICY
    leaky_ntm = agent_bundle(
        "ntm-proto",
        agent("ntm-bad", "Template expanding forbidden token.")
        .with_template("Use {{ vars.fn }} now.", template_vars={"fn": "fetch_inbox"})
        .with_targets(HarnessId.NTM),
    )
    with pytest.raises(DomainError) as proto_exc:
        compile_bundle(leaky_ntm)
    assert proto_exc.value.exit_code is ExitCode.POLICY


# ---------------------------------------------------------------------------
# 7. Declarative loaders (YAML, JSON, TOML, .agent-template.md) & schema export
# ---------------------------------------------------------------------------


def test_loaders_support_yaml_json_toml_markdown_and_redact_validation_errors(
    tmp_path: Path,
) -> None:
    fake_fs = InMemoryFilesystemFake()
    vroot = Path("/virtual/specs")

    yaml_text = (
        "schema_version: agent-gen/v2\n"
        "name: yaml-kit\n"
        "agents:\n"
        "  - slug: yaml-agent\n"
        "    description: Loaded from YAML.\n"
        "    policy:\n"
        "      kind: read_only\n"
        "    body:\n"
        "      kind: markdown\n"
        "      markdown: '# YAML'\n"
    )
    toml_text = (
        'schema_version = "agent-gen/v2"\n'
        'name = "toml-kit"\n'
        "[[agents]]\n"
        'slug = "toml-agent"\n'
        'description = "Loaded from TOML."\n'
        "[agents.policy]\n"
        'kind = "read_only"\n'
        "[agents.body]\n"
        'kind = "markdown"\n'
        'markdown = "# TOML"\n'
    )
    md_text = (
        "---\n"
        "slug: md-agent\n"
        "description: Loaded from Markdown frontmatter.\n"
        "policy:\n"
        "  kind: read_only\n"
        "template_vars:\n"
        "  label: ok\n"
        "---\n\n"
        "# `{{ agent.slug }}` ({{ vars.label }})\n"
    )
    fake_fs.add_file(vroot, "bundle.yaml", yaml_text.encode())
    fake_fs.add_file(vroot, "bundle.toml", toml_text.encode())
    fake_fs.add_file(vroot, "one.agent-template.md", md_text.encode())

    assert str(load_agent_yaml(vroot / "bundle.yaml", fs=fake_fs).name) == "yaml-kit"
    assert str(load_agent_toml(vroot / "bundle.toml", fs=fake_fs).name) == "toml-kit"
    md_bundle = load_agent_markdown(vroot / "one.agent-template.md", fs=fake_fs)
    assert isinstance(md_bundle.agents[0].body, TemplateRoleBody)

    root = fake_fs.open_root(vroot)
    from_root, digest = load_agent_bundle_from_root(root, RawSafeRelPath("bundle.yaml"), fake_fs)
    assert str(from_root.name) == "yaml-kit"
    assert len(str(digest)) == 64
    fake_fs.close_root(root)

    # Auto-dispatch on disk + zero-leak validation error canary ([OPUS-7])
    canary = "SECRET_UNION_TAG_CANARY_4242"
    bad_json = tmp_path / "bad.json"
    bad_json.write_text(
        json.dumps(
            {
                "slug": "bad-agent",
                "description": "Invalid body tag.",
                "body": {"kind": canary, "markdown": "hi"},
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(DomainError) as val_exc:
        load_agent_bundle(bad_json)
    assert val_exc.value.exit_code is ExitCode.VALIDATION
    serialized = json.dumps(val_exc.value.to_dict())
    assert canary not in serialized


def test_export_agent_schema_draft_2020_12_for_all_scopes() -> None:
    for scope in AgentSchemaScope:
        doc = export_agent_schema(scope)
        assert doc["$schema"] == DRAFT_2020_12_URI
        jsonschema.Draft202012Validator.check_schema(doc)
        rendered = render_agent_schema(scope)
        assert rendered.endswith("\n")
        assert "\r" not in rendered
        assert json.loads(rendered) == doc


def test_role_body_variants_cover_markdown_structured_and_template() -> None:
    bodies = (
        MarkdownRoleBody(kind="markdown", markdown="# MD\n\nBody."),
        StructuredRoleBody(
            kind="structured",
            title="Struct",
            intro="Intro.",
            sections=(RoleSection(heading="Steps", content="1. Check."),),
        ),
        TemplateRoleBody(
            kind="template",
            template="# {{ agent.slug }}\n\n{{ vars.note }}",
            template_vars=pmap_from({"note": "Rendered."}),
        ),
    )
    for idx, body in enumerate(bodies):
        b = agent_bundle(
            f"body-{idx}",
            agent(f"agent-{idx}", "Body variant test.")
            .with_policy(ReadOnlyPolicy(kind="read_only"))
            .with_body(body)
            .with_targets(HarnessId.CLAUDE),
        )
        res = compile_bundle(b)
        assert len(res.artifacts) == 1
        _validate_emitted_artifact(res.artifacts[0])


# ---------------------------------------------------------------------------
# 8. Extended branch coverage: hook handlers, emitters, loaders, DSL & drift
# ---------------------------------------------------------------------------


def test_claude_all_hook_handlers_and_direct_artifact_emitter_protocol() -> None:
    rules = (
        HookRule(
            event=CanonicalHookEvent(kind="canonical", event=CoreHookEvent.PRE_TOOL_USE),
            matcher="Bash",
            handler=CommandHook(
                kind="command",
                command=RawMcpCommandStr("scripts/guard.sh"),
                args=(RawMcpArgStr("--check"),),
                cwd=RawSafeRelPath("scripts"),
                env=pmap_from(
                    {
                        RawEnvVarName("GUARD_TOKEN"): EnvRefValue(
                            kind="env_ref", env_var=RawEnvVarName("GUARD_TOKEN")
                        )
                    }
                ),
                statusMessage="Running guard",
                once=True,
                **{"async": True},
            ),
            timeout_sec=10,
        ),
        HookRule(
            event=CanonicalHookEvent(kind="canonical", event=CoreHookEvent.STOP),
            handler=PromptHook(kind="prompt", prompt="Summarize findings.", statusMessage="Check"),
        ),
        HookRule(
            event=CanonicalHookEvent(kind="canonical", event=CoreHookEvent.SUBAGENT_STOP),
            handler=AgentHook(
                kind="agent",
                prompt="Verify child result.",
                agent=RawAgentSlug("verifier"),
                statusMessage="Verify",
            ),
        ),
        HookRule(
            event=CanonicalHookEvent(kind="canonical", event=CoreHookEvent.NOTIFICATION),
            handler=HttpHook(
                kind="http",
                url="https://hooks.example.invalid/notify",
                headers=pmap_from(
                    {
                        RawMcpHeaderName("X-Hook"): EnvRefValue(
                            kind="env_ref", env_var=RawEnvVarName("HOOK_SECRET")
                        )
                    }
                ),
                allowedEnvVars=(RawEnvVarName("HOOK_SECRET"),),
                statusMessage="Notify",
            ),
        ),
    )
    spec = (
        agent("hook-full", "Agent exercising all Claude hook handler variants.")
        .read_only(allow_read_only_shell=True)
        .with_markdown("# Hook Full\n\nBody.")
        .with_claude(
            ClaudeStandaloneConfig(
                scope="project",
                color="cyan",
                experimental=ClaudeExperimentalConfig(cacheTtl="1h"),
                memory="project",
                hooks=rules,
            )
        )
        .with_targets(HarnessId.CLAUDE)
        .build()
    )
    bundle = agent_bundle("hook-full-kit", spec)
    res = compile_bundle(bundle, trust=mint_operator_trust_context(trust_bundled_hooks=True))
    assert any(w.code == "claude_memory_enables_fs_writes" for w in res.warnings)
    summary = res.to_summary_dict()
    assert len(cast("list[object]", summary["artifacts"])) == 1
    fm, _ = _parse_frontmatter(res.artifacts[0].content.decode("utf-8"))
    _assert_matches_schema({"hooks": fm["hooks"]}, "claude/hooks.derived.schema.json", "hook-full")

    # Exercise direct ArtifactEmitter.emit() on all 9 emitters
    templates = StrictJinjaTemplateAdapter()
    plain_spec = (
        agent("plain-emit", "Direct ArtifactEmitter protocol check.")
        .with_markdown("# Plain\n\nBody.")
        .with_codex(
            CodexTargetConfig(
                scope="plugin_staged",
                permissions=CodexSandboxPermission(
                    kind="sandbox",
                    sandbox_mode="read-only",
                    approval_policy="on-request",
                ),
            )
        )
        .with_cao(
            CaoProfileConfig(
                provider="codex",
                native_agent="codex-native",
                kiro_config=CaoKiroConfig(effort="medium"),
                transport_appendix="Appendix note.",
            )
        )
        .with_copilot(
            CopilotTargetConfig(
                scope="plugin",
                agents=("helper",),
                argument_hint="query",
                handoffs=(
                    CopilotHandoff(
                        label="Next",
                        agent="helper",
                        prompt="Continue.",
                        model="gpt-5",
                    ),
                ),
            )
        )
        .with_kimi(
            KimiTargetConfig(
                emit_standalone_md=True, override=True, subagents=(RawAgentSlug("sub"),)
            )
        )
        .with_targets(*ACTIVE_AGENT_TARGETS)
        .build()
    )
    from artagon_agent_gen.ports.emitter import ArtifactEmitter, EmissionResult

    def _emit_via_port[MetaT](
        emitter: ArtifactEmitter[object, MetaT],
        item: object,
    ) -> EmissionResult:
        meta = emitter.extract_meta(item)
        return emitter.emit(item, meta, templates=templates)

    for target in ACTIVE_AGENT_TARGETS:
        emitter = get_agent_emitter(target)
        assert emitter.surface == "agents"
        emitted = _emit_via_port(
            cast("ArtifactEmitter[object, object]", emitter),
            plain_spec,
        )
        assert emitted.artifacts or emitted.warnings


def test_copilot_body_cap_and_cao_compensating_prose() -> None:
    too_big = agent_bundle(
        "big-cop",
        agent("cop-huge", "Exceeds Copilot body cap.")
        .with_markdown("x" * 200)
        .with_copilot(CopilotTargetConfig(max_body_chars=64))
        .with_targets(HarnessId.COPILOT),
    )
    with pytest.raises(DomainError) as exc_info:
        compile_bundle(too_big)
    assert exc_info.value.exit_code is ExitCode.POLICY

    cao_ro = agent_bundle(
        "cao-ro",
        agent("cao-codex-ro", "Prompt-only CAO read-only agent.")
        .read_only(allow_read_only_shell=False)
        .with_markdown("# Core\n\nInspect.")
        .with_cao(CaoProfileConfig(provider="codex", native_agent="codex-ro"))
        .with_targets(HarnessId.CAO),
    )
    res = compile_bundle(cao_ro)
    text = res.artifacts[0].content.decode("utf-8")
    assert "## Runtime Access Boundary" in text
    codes = {w.code for w in res.warnings}
    assert {"cao_prompt_only_enforcement", "cao_native_agent_skips_overrides"} <= codes


def test_jinja_syntax_error_and_undefined_attr_map_to_template_render_error() -> None:
    adapter = StrictJinjaTemplateAdapter()
    with pytest.raises(DomainError) as syn_exc:
        adapter.render("{% if unclosed %}", {})
    assert syn_exc.value.exit_code is ExitCode.VALIDATION
    assert syn_exc.value.reason_code is ReasonCode.TEMPLATE_RENDER_ERROR

    with pytest.raises(DomainError) as attr_exc:
        adapter.render_rich("{{ obj.nonexistent }}", {"obj": {}})
    assert attr_exc.value.exit_code is ExitCode.VALIDATION
    assert attr_exc.value.reason_code is ReasonCode.TEMPLATE_RENDER_ERROR


def test_loaders_error_paths_and_plain_markdown_and_dsl_dispatch(tmp_path: Path) -> None:
    fake_fs = InMemoryFilesystemFake()
    vroot = Path("/virtual/err-specs")
    fake_fs.add_file(vroot, "bad_utf8.yaml", b"\xff\xfe")
    fake_fs.add_file(vroot, "crlf.toml", b'name = "x"\r\n')
    fake_fs.add_file(vroot, "bad.toml", b"not = [valid")
    fake_fs.add_file(vroot, "bad.txt", b"hello\n")
    fake_fs.add_file(
        vroot, "plain.md", b"---\nslug: plain\ndescription: Plain MD.\n---\n\n# Plain\n"
    )
    fake_fs.add_file(
        vroot, "dup_body.md", b"---\nslug: dup\ndescription: Dup.\nbody: {}\n---\n\nHi\n"
    )
    fake_fs.add_file(vroot, "bad_fm.md", b"No frontmatter here\n")
    fake_fs.add_file(vroot, "list_fm.md", b"---\n- a\n- b\n---\n\nHi\n")

    assert isinstance(
        load_agent_markdown(vroot / "plain.md", fs=fake_fs).agents[0].body, MarkdownRoleBody
    )

    for rel, loader in (
        ("bad_utf8.yaml", lambda p: load_agent_yaml(p, fs=fake_fs)),
        ("crlf.toml", lambda p: load_agent_toml(p, fs=fake_fs)),
        ("bad.toml", lambda p: load_agent_toml(p, fs=fake_fs)),
        ("bad.txt", lambda p: load_agent_bundle(p, fs=fake_fs)),
        ("dup_body.md", lambda p: load_agent_markdown(p, fs=fake_fs)),
        ("bad_fm.md", lambda p: load_agent_markdown(p, fs=fake_fs)),
        ("list_fm.md", lambda p: load_agent_markdown(p, fs=fake_fs)),
    ):
        with pytest.raises(DomainError) as exc_info:
            loader(vroot / rel)
        assert exc_info.value.exit_code is ExitCode.VALIDATION

    with pytest.raises(DomainError) as missing_exc:
        load_agent_yaml(vroot / "does_not_exist.yaml", fs=fake_fs)
    assert missing_exc.value.exit_code is ExitCode.IO_CONFIG

    # Auto-dispatch Python DSL through load_agent_bundle
    proj = tmp_path / "dsl_dispatch"
    dsl = _write_clean_dsl(proj / "spec.py")
    assert (
        str(load_agent_bundle(dsl, project_root=proj, trust_python_dsl=True).name)
        == "clean-dsl-bundle"
    )


def test_python_dsl_entrypoint_variants_and_error_handling(tmp_path: Path) -> None:
    root = tmp_path / "dsl_err"
    root.mkdir(mode=0o700)
    os.chmod(root, 0o700)

    # Custom :fn returning AgentBuilder, BUNDLE returning AgentTemplate
    custom_src = (
        "from artagon_agent_gen.domain.agents.builder import agent\n"
        "from artagon_agent_gen.domain.harnesses.ids import HarnessId\n"
        "BUNDLE = agent('from-tpl', 'Template').with_markdown('Hi.').with_targets(HarnessId.CLAUDE).build()\n"
        "def make_builder():\n"
        "    return agent('from-bldr', 'Builder').with_markdown('Hi.').with_targets(HarnessId.CLAUDE)\n"
        "def bad_return():\n"
        "    return 123\n"
        "def raise_val():\n"
        "    return agent('BAD SLUG!', 'Bad').with_markdown('Hi.').build()\n"
        "def raise_boom():\n"
        "    raise RuntimeError('boom')\n"
    )
    dsl = _write_clean_dsl(root / "variants.py", custom_src)
    assert str(load_python_dsl(dsl, project_root=root, trust_python_dsl=True).name) == "from-tpl"
    assert (
        str(load_python_dsl(f"{dsl}:make_builder", project_root=root, trust_python_dsl=True).name)
        == "from-bldr"
    )

    for bad_ref in (
        f"{dsl}:missing_fn",
        f"{dsl}:bad_return",
        f"{dsl}:raise_val",
        f"{dsl}:raise_boom",
    ):
        with pytest.raises(DomainError) as exc_info:
            load_python_dsl(bad_ref, project_root=root, trust_python_dsl=True)
        assert exc_info.value.exit_code is ExitCode.VALIDATION

    syn_dsl = _write_clean_dsl(root / "syntax.py", "def broken(:\n")
    with pytest.raises(DomainError) as syn_exc:
        load_python_dsl(syn_dsl, project_root=root, trust_python_dsl=True)
    assert syn_exc.value.exit_code is ExitCode.VALIDATION

    with pytest.raises(DomainError) as ext_exc:
        load_python_dsl(root / "not_py.yaml", project_root=root, trust_python_dsl=True)
    assert ext_exc.value.exit_code is ExitCode.VALIDATION

    with pytest.raises(DomainError) as nul_exc:
        load_python_dsl("bad\x00.py", project_root=root, trust_python_dsl=True)
    assert nul_exc.value.exit_code is ExitCode.PATH_SAFETY

    with pytest.raises(DomainError) as missing_exc:
        load_python_dsl(root / "missing.py", project_root=root, trust_python_dsl=True)
    assert missing_exc.value.exit_code is ExitCode.IO_CONFIG


def test_write_fault_injection_and_check_drift_missing_malformed_mode() -> None:
    fake_fs = InMemoryFilesystemFake()
    vroot = Path("/virtual/drift-root")
    bundle = agent_bundle(
        "drift-kit",
        agent("drift-agent", "Drift and fault injection test.")
        .with_markdown("# Drift\n\nBody.")
        .with_targets(HarnessId.CLAUDE, HarnessId.COPILOT),
    )
    res = compile_bundle(bundle)
    root = fake_fs.open_root(vroot, writable=True)

    # All missing before write
    before = check_compiled_bundle(res, root, fake_fs)
    assert {e.kind for e in before.entries} == {DriftKind.MISSING}

    # Inject failure on write #2 -> partial WriteReport
    fake_fs.inject_fail_on_write_index(2)
    partial = write_compiled_bundle(res, root, fake_fs)
    assert len(partial.written) == 1
    assert partial.failed_at == res.artifacts[1].rel_path
    assert partial.error is not None

    # Clear fault and converge
    fake_fs.inject_fail_on_write_index(None)
    full = write_compiled_bundle(res, root, fake_fs)
    assert full.error is None
    assert len(full.written) == 1
    assert len(full.unchanged) == 1

    # Malformed non-UTF-8 on file 1 + mode drift on file 2
    fake_fs.add_file(vroot, str(res.artifacts[0].rel_path), b"\xff\xfe\xfd")
    fake_fs.add_file(vroot, str(res.artifacts[1].rel_path), res.artifacts[1].content, mode=0o600)
    drift = check_compiled_bundle(res, root, fake_fs)
    by_rel = {str(e.rel_path): e.kind for e in drift.entries}
    assert by_rel[str(res.artifacts[0].rel_path)] is DriftKind.MALFORMED_EXISTING
    assert by_rel[str(res.artifacts[1].rel_path)] is DriftKind.MODE_CHANGED
    fake_fs.close_root(root)


@pytest.mark.parametrize(
    "bad_bytes",
    [
        pytest.param(b"\xff\xfe", id="invalid-utf8"),
        pytest.param(b'{"name": "x"}\r\n', id="crlf"),
        pytest.param(b'["not-an-object"]\n', id="non-object-root"),
    ],
)
def test_manifest_sync_rejects_malformed_snapshots(bad_bytes: bytes) -> None:
    bundle = agent_bundle(
        "m-err",
        agent("a", "Desc.").with_markdown("Body.").with_targets(HarnessId.CLAUDE),
    )
    compiled = compile_bundle(bundle)
    snap = ExistingFileSnapshot(
        rel_path=RawSafeRelPath(".claude-plugin/plugin.json"),
        exists=True,
        content=bad_bytes,
    )
    with pytest.raises(DomainError) as exc_info:
        plan_manifest_sync_artifacts(
            bundle,
            compiled.artifacts,
            {RawSafeRelPath(".claude-plugin/plugin.json"): snap},
        )
    assert exc_info.value.exit_code is ExitCode.VALIDATION
    assert exc_info.value.reason_code is ReasonCode.SCHEMA_PARSE_ERROR
