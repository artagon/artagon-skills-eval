"""Data-driven and Hypothesis property tests validating every emitted artifact against real provider JSON Schemas."""

from __future__ import annotations

import hashlib
import json
import re
import tempfile
import tomllib
from collections.abc import Mapping
from functools import lru_cache
from pathlib import Path
from typing import Any, cast
from urllib.parse import urlsplit

import jsonschema
import pytest
from hypothesis import given, strategies as st
from pydantic import ValidationError
from referencing import Registry, Resource
from referencing.jsonschema import DRAFT7, DRAFT202012

from artagon_agent_gen import (
    ACTIVE_AGENT_TARGETS,
    AgentBundle,
    EnvRefValue,
    ExitCode,
    FullWritePolicy,
    HarnessId,
    MarkdownRoleBody,
    ReadOnlyPolicy,
    RestrictedWritePolicy,
    RoleBody,
    RoleSection,
    SseMcpServer,
    StdioMcpServer,
    StreamableHttpMcpServer,
    StructuredRoleBody,
    TemplateRoleBody,
    ToolCapability,
    agent,
    agent_bundle,
    pmap_from,
)
from artagon_agent_gen.cli import main as cli_main
from artagon_agent_gen.domain.agents import (
    AntigravityTargetConfig,
    CaoClaudeConfig,
    CaoContainerConfig,
    CaoKiroConfig,
    CaoPathMap,
    CaoProfileConfig,
    ClaudeCliJsonConfig,
    ClaudePluginConfig,
    ClaudeStandaloneConfig,
    ClaudeTargetConfig,
    CodexFeaturesConfig,
    CodexSandboxPermission,
    CodexTargetConfig,
    CopilotHandoff,
    CopilotTargetConfig,
    DirList,
    FileEdit,
    FileGlob,
    FileRead,
    FileSearch,
    FileWrite,
    GeminiTargetConfig,
    KimiTargetConfig,
    McpTool,
    NativeToolEscapeHatch,
    NotebookEdit,
    NtmPersonaConfig,
    NtmPersonaSetDef,
    OpenAiSkillSidecar,
    OpenAiSkillToolDep,
    OpenCodeTargetConfig,
    ShellExec,
    SubagentSpawn,
    UserPrompt,
    WebFetch,
    WebSearch,
)
from artagon_agent_gen.domain.hooks.events import CanonicalHookEvent, CoreHookEvent
from artagon_agent_gen.domain.hooks.models import CommandHook, HookRule
from artagon_agent_gen.domain.hooks.trust import mint_operator_trust_context
from artagon_agent_gen.domain.mcp.servers import McpServerSpec, McpTimeouts
from artagon_agent_gen.domain.primitives import (
    RawEnvVarName,
    RawKebabSlug,
    RawSafeRelPath,
)
from artagon_agent_gen.shell.fs import DirFdFilesystemAdapter
from artagon_agent_gen.shell.loaders.agents import load_agent_bundle
from artagon_agent_gen.shell.loaders.mcp import strict_yaml_loads
from artagon_agent_gen.shell.targets._shared import CompiledArtifact
from artagon_agent_gen.shell.targets.compiler import (
    check_compiled_bundle,
    compile_bundle,
    read_manifest_snapshots,
    write_compiled_bundle,
)
from artagon_agent_gen.shims.constants import NTM_PROTOCOL_LINT_RE
from artagon_agent_gen.shims.parsing import split_frontmatter

TESTS_DIR = Path(__file__).resolve().parent
PACKAGE_ROOT = TESTS_DIR.parent
SCHEMAS_DIR = PACKAGE_ROOT / "src" / "artagon_agent_gen" / "data" / "schemas" / "providers"
PROVENANCE_PATH = SCHEMAS_DIR / "PROVENANCE.json"
VALID_CASES_DIR = TESTS_DIR / "fixtures" / "cases" / "valid"
INVALID_CASES_DIR = TESTS_DIR / "fixtures" / "cases" / "invalid"
QMD_PLUGIN_DIR = TESTS_DIR / "fixtures" / "upstream" / "qmd_plugin"
QMD_AGENTS_YAML = QMD_PLUGIN_DIR / "agent-gen" / "agents.yaml"

_SCHEMA_BASE_URI = "https://schemas.artagon.invalid/"
_PERSONAL_PATH_RE = re.compile(r"/Users/|/home/|/opt/homebrew/|file://")

_SAFE_WORDS = (
    "audit",
    "build",
    "check",
    "docs",
    "facts",
    "index",
    "notes",
    "query",
    "report",
    "scope",
    "source",
    "trace",
    "verify",
)

_TEST_TRUST = mint_operator_trust_context(
    trust_bundled_hooks=True,
    trust_project_stdio_mcp=True,
)


def _parse_frontmatter(text: str) -> tuple[dict[str, Any], str]:
    fm_text, body = split_frontmatter(text)
    return cast("dict[str, Any]", strict_yaml_loads(fm_text)), body


def _draft_for_schema(doc: Mapping[str, Any]) -> tuple[type[Any], Any]:
    uri = str(doc.get("$schema", ""))
    if "draft-07" in uri:
        return jsonschema.Draft7Validator, DRAFT7
    return jsonschema.Draft202012Validator, DRAFT202012


@lru_cache(maxsize=1)
def _build_schema_registry() -> Registry[Any]:
    resources: list[tuple[str, Resource[Any]]] = []
    for path in sorted(SCHEMAS_DIR.rglob("*.schema.json")):
        rel = path.relative_to(SCHEMAS_DIR).as_posix()
        doc = cast("dict[str, Any]", json.loads(path.read_text(encoding="utf-8")))
        _, spec = _draft_for_schema(doc)
        uri = f"{_SCHEMA_BASE_URI}{rel}"
        res = Resource.from_contents(doc, default_specification=spec)
        resources.append((uri, res))
        if isinstance(doc.get("$id"), str):
            resources.append((doc["$id"], res))
    return Registry().with_resources(resources)


def _is_valid_uri(value: object) -> bool:
    if not isinstance(value, str) or not value:
        return False
    if any(ord(ch) <= 0x20 or ord(ch) == 0x7F for ch in value):
        return False
    parsed = urlsplit(value)
    return bool(parsed.scheme) and bool(parsed.netloc or parsed.path)


@lru_cache(maxsize=2)
def _build_format_checker(validator_cls: type[Any]) -> jsonschema.FormatChecker:
    checker = jsonschema.FormatChecker(formats=validator_cls.FORMAT_CHECKER.checkers.keys())
    for name, (func, raises) in validator_cls.FORMAT_CHECKER.checkers.items():
        checker.checks(name, raises)(func)
    checker.checks("uri")(_is_valid_uri)
    return checker


@lru_cache(maxsize=64)
def _load_validator(rel_schema_path: str) -> Any:
    path = SCHEMAS_DIR / rel_schema_path
    doc = cast("dict[str, Any]", json.loads(path.read_text(encoding="utf-8")))
    validator_cls, _ = _draft_for_schema(doc)
    validator_cls.check_schema(doc)
    effective = dict(doc)
    effective.setdefault("$id", f"{_SCHEMA_BASE_URI}{rel_schema_path}")
    return validator_cls(
        effective,
        registry=_build_schema_registry(),
        format_checker=_build_format_checker(validator_cls),
    )


def _validate_instance(instance: object, rel_schema_path: str, label: str) -> None:
    validator = _load_validator(rel_schema_path)
    errors = sorted(validator.iter_errors(instance), key=lambda e: list(e.path))
    if errors:
        formatted = "; ".join(
            f"{'/'.join(str(p) for p in err.path) or '<root>'}: {err.message}" for err in errors[:5]
        )
        raise AssertionError(f"{label} failed {rel_schema_path}: {formatted}")


def _validate_claude_artifact(art: CompiledArtifact, text: str) -> None:
    rel_path = str(art.rel_path)
    if rel_path.endswith("plugin.json"):
        parsed = json.loads(text)
        _validate_instance(parsed, "claude/plugin-manifest.official-ref.schema.json", rel_path)
        return
    if rel_path.endswith(".json"):
        parsed_cli = cast("dict[str, dict[str, Any]]", json.loads(text))
        assert parsed_cli, f"{rel_path}: empty cli_json payload"
        for slug, entry in parsed_cli.items():
            assert isinstance(entry.get("prompt"), str)
            assert entry["prompt"].strip()
            fm_view = {"name": slug, **{k: v for k, v in entry.items() if k != "prompt"}}
            _validate_instance(fm_view, "claude/agent-frontmatter.derived.schema.json", rel_path)
        return
    fm, body = _parse_frontmatter(text)
    assert body.strip(), f"{rel_path}: empty body"
    _validate_instance(fm, "claude/agent-frontmatter.derived.schema.json", rel_path)


def _validate_antigravity_artifact(art: CompiledArtifact, text: str) -> None:
    rel_path = str(art.rel_path)
    fm, body = _parse_frontmatter(text)
    assert body.strip(), f"{rel_path}: empty body"
    assert fm.get("model") in ("inherit", "flash", "pro")
    _validate_instance(fm, "antigravity/agent-config.source-derived.schema.json", rel_path)
    subagent_view: dict[str, object] = {
        "name": fm["name"],
        "description": fm["description"],
        "system_instructions": body.strip(),
    }
    if "tools" in fm:
        subagent_view["tools"] = fm["tools"]
    _validate_instance(
        subagent_view, "antigravity/subagent-config.source-derived.schema.json", rel_path
    )


def _validate_copilot_artifact(art: CompiledArtifact, text: str) -> None:
    rel_path = str(art.rel_path)
    if rel_path.endswith("plugin.json"):
        parsed = json.loads(text)
        _validate_instance(parsed, "copilot/plugin-manifest.derived.schema.json", rel_path)
        return
    fm, body = _parse_frontmatter(text)
    assert body.strip(), f"{rel_path}: empty body"
    assert len(body.strip("\n")) <= 30_000
    _validate_instance(fm, "copilot/agent-frontmatter.derived.schema.json", rel_path)
    if "mcp-servers" in fm:
        raw_servers = cast("dict[str, dict[str, Any]]", fm["mcp-servers"])
        normalized: dict[str, dict[str, Any]] = {}
        for name, cfg in raw_servers.items():
            copied = dict(cfg)
            if copied.get("type") == "local":
                copied["type"] = "stdio"
            normalized[name] = copied
        _validate_instance(
            {"mcpServers": normalized},
            "copilot/mcp-config.derived.schema.json",
            f"{rel_path}#mcp-servers",
        )


def _validate_codex_artifact(art: CompiledArtifact, text: str) -> None:
    rel_path = str(art.rel_path)
    if rel_path.endswith(".yaml"):
        parsed_yaml = strict_yaml_loads(text)
        _validate_instance(parsed_yaml, "codex/openai-skill-metadata.derived.schema.json", rel_path)
        return
    parsed_toml = tomllib.loads(text)
    _validate_instance(parsed_toml, "codex/custom-agent-toml.derived.schema.json", rel_path)
    if "mcp_servers" in parsed_toml:
        _validate_instance(
            {"mcp_servers": parsed_toml["mcp_servers"]},
            "codex/mcp-config-toml.derived.schema.json",
            rel_path,
        )


def _validate_kimi_artifact(art: CompiledArtifact, text: str) -> None:
    rel_path = str(art.rel_path)
    if rel_path.endswith(".yaml"):
        parsed_yaml = cast("dict[str, Any]", strict_yaml_loads(text))
        assert parsed_yaml.get("version") == 1
        assert isinstance(parsed_yaml.get("agent"), dict)
        return
    if rel_path.startswith("kimi/legacy/"):
        assert text.strip()
        return
    fm, body = _parse_frontmatter(text)
    assert body.strip(), f"{rel_path}: empty body"
    _validate_instance(fm, "kimi/agent-frontmatter.derived.schema.json", rel_path)


def _validate_cao_artifact(art: CompiledArtifact, text: str) -> None:
    rel_path = str(art.rel_path)
    fm, body = _parse_frontmatter(text)
    assert body.strip(), f"{rel_path}: empty body"
    _validate_instance(fm, "cao/agent_profile.schema.json", rel_path)


def _validate_ntm_artifact(art: CompiledArtifact, text: str) -> None:
    rel_path = str(art.rel_path)
    assert NTM_PROTOCOL_LINT_RE.search(text) is None
    if rel_path.endswith(".toml"):
        parsed = tomllib.loads(text)
        personas = parsed.get("personas")
        assert isinstance(personas, list)
        assert len(personas) >= 1
        for entry in personas:
            assert isinstance(entry, dict)
            assert isinstance(entry.get("name"), str)
            assert entry["name"]
            assert isinstance(entry.get("description"), str)
            assert entry["description"]
            assert ("system_prompt" in entry) != ("system_prompt_append" in entry)
            if entry.get("agent_type") == "agy":
                assert "model" not in entry
        return
    assert not text.startswith("---")
    assert len(art.content) <= 4096


def _validate_extended_markdown_artifact(art: CompiledArtifact, text: str) -> None:
    rel_path = str(art.rel_path)
    fm, body = _parse_frontmatter(text)
    assert body.strip(), f"{rel_path}: empty body"
    if art.target is HarnessId.OPENCODE:
        assert isinstance(fm.get("description"), str)
        assert fm.get("mode") in ("primary", "subagent", "all")
    elif art.target is HarnessId.GEMINI:
        assert isinstance(fm.get("name"), str)
        assert isinstance(fm.get("description"), str)
        kind = fm.get("kind")
        assert kind in ("local", "remote")
        if kind == "remote":
            card_url = fm.get("agent_card_url")
            assert isinstance(card_url, str)
            assert card_url.strip()
        else:
            assert "agent_card_url" not in fm


def validate_compiled_artifact(art: CompiledArtifact) -> None:
    """Parse and validate one compiled artifact against its real vendored provider schema."""
    text = art.content.decode("utf-8")
    assert "\r" not in text
    assert text.endswith("\n")
    validators = {
        HarnessId.CLAUDE: _validate_claude_artifact,
        HarnessId.ANTIGRAVITY: _validate_antigravity_artifact,
        HarnessId.COPILOT: _validate_copilot_artifact,
        HarnessId.CODEX: _validate_codex_artifact,
        HarnessId.KIMI: _validate_kimi_artifact,
        HarnessId.CAO: _validate_cao_artifact,
        HarnessId.NTM: _validate_ntm_artifact,
        HarnessId.OPENCODE: _validate_extended_markdown_artifact,
        HarnessId.GEMINI: _validate_extended_markdown_artifact,
        HarnessId.CURSOR: _validate_extended_markdown_artifact,
        HarnessId.ANTIGRAVITY_IDE: _validate_antigravity_artifact,
    }
    validators[art.target](art, text)


def _seed_plugin_manifests(root: Path, bundle_name: str) -> None:
    (root / ".claude-plugin").mkdir(parents=True, exist_ok=True)
    (root / ".plugin").mkdir(parents=True, exist_ok=True)
    (root / ".copilot-plugin").mkdir(parents=True, exist_ok=True)
    (root / ".claude-plugin" / "plugin.json").write_text(
        json.dumps(
            {
                "name": bundle_name,
                "version": "0.1.0",
                "description": f"Claude manifest for {bundle_name}.",
                "author": {"name": "Artagon"},
                "skills": "./skills/",
                "agents": [],
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    for manifest_rel in (".plugin/plugin.json", ".copilot-plugin/plugin.json"):
        (root / manifest_rel).write_text(
            json.dumps(
                {
                    "name": bundle_name,
                    "version": "0.1.0",
                    "description": f"Copilot manifest for {bundle_name}.",
                    "author": {"name": "Artagon"},
                    "license": "MIT",
                    "skills": "./skills/",
                },
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )


# ---------------------------------------------------------------------------
# 1. Vendored Schema Provenance, Meta-Schema Integrity & Strictness Checks
# ---------------------------------------------------------------------------


def test_vendored_schemas_provenance_and_meta_validity() -> None:
    raw_prov = PROVENANCE_PATH.read_text(encoding="utf-8")
    assert _PERSONAL_PATH_RE.search(raw_prov) is None
    provenance = cast("dict[str, Any]", json.loads(raw_prov))
    entries = cast("list[dict[str, Any]]", provenance["schemas"])
    assert len(entries) == 31

    on_disk = {p.relative_to(SCHEMAS_DIR).as_posix() for p in SCHEMAS_DIR.rglob("*.schema.json")}
    recorded = {str(entry["vendored_path"]) for entry in entries}
    assert recorded == on_disk

    for entry in entries:
        rel_path = str(entry["vendored_path"])
        upstream_path = str(entry.get("upstream_path") or entry.get("upstream_rel_path") or "")
        assert upstream_path
        assert not upstream_path.startswith("/")
        actual_sha = hashlib.sha256((SCHEMAS_DIR / rel_path).read_bytes()).hexdigest()
        assert actual_sha == entry["sha256"], f"SHA-256 mismatch for {rel_path}"
        _load_validator(rel_path)


_ADVERSARIAL_SCHEMA_CASES: tuple[tuple[str, str, object, str], ...] = (
    (
        "claude-agent-extra-key",
        "claude/agent-frontmatter.derived.schema.json",
        {"name": "x", "description": "d", "autoCompactWindow": 200_000},
        "Additional properties are not allowed",
    ),
    (
        "claude-manifest-missing-name",
        "claude/plugin-manifest.official-ref.schema.json",
        {"version": "0.1.0"},
        "'name' is a required property",
    ),
    (
        "claude-mcp-config-both-command-and-url",
        "claude/mcp-config.derived.schema.json",
        {
            "mcpServers": {
                "bad": {
                    "type": "http",
                    "command": "bin",
                    "url": "https://example.invalid/mcp",
                }
            }
        },
        "is valid under each of",
    ),
    (
        "agy-agent-config-bad-tools-type",
        "antigravity/agent-config.source-derived.schema.json",
        {"tools": "not-a-list"},
        "is not of type 'array'",
    ),
    (
        "agy-agent-config-ref-capabilities-mutex",
        "antigravity/agent-config.source-derived.schema.json",
        {"capabilities": {"enabled_tools": ["view_file"], "disabled_tools": ["run_command"]}},
        "should not be valid under",
    ),
    (
        "agy-agent-config-ref-http-mcp-bad-uri",
        "antigravity/agent-config.source-derived.schema.json",
        {"mcp_servers": [{"name": "srv", "type": "http", "url": "not a uri"}]},
        "is not valid under any of the given schemas",
    ),
    (
        "agy-subagent-config-extra-model",
        "antigravity/subagent-config.source-derived.schema.json",
        {"name": "s", "description": "d", "model": "inherit"},
        "Additional properties are not allowed",
    ),
    (
        "agy-subagent-config-ref-capabilities-bad-tool",
        "antigravity/subagent-config.source-derived.schema.json",
        {"name": "s", "description": "d", "capabilities": {"enabled_tools": ["nonexistent_tool"]}},
        "is not valid under any of the given schemas",
    ),
    (
        "agy-subagent-config-ref-instruction-section-missing-content",
        "antigravity/subagent-config.source-derived.schema.json",
        {"name": "s", "description": "d", "system_instructions": [{"title": "header"}]},
        "is not valid under any of the given schemas",
    ),
    (
        "agy-capabilities-config-mutex",
        "antigravity/capabilities-config.source-derived.schema.json",
        {"enabled_tools": ["view_file"], "disabled_tools": ["run_command"]},
        "should not be valid under",
    ),
    (
        "agy-mcp-stdio-server-missing-command",
        "antigravity/mcp-stdio-server.source-derived.schema.json",
        {"name": "srv", "type": "stdio"},
        "'command' is a required property",
    ),
    (
        "agy-mcp-http-server-bad-uri",
        "antigravity/mcp-http-server.source-derived.schema.json",
        {"name": "srv", "type": "http", "url": "not a uri"},
        "is not a 'uri'",
    ),
    (
        "agy-subagent-capabilities-mutex",
        "antigravity/subagent-capabilities.source-derived.schema.json",
        {"enabled_tools": ["view_file"], "disabled_tools": ["edit_file"]},
        "should not be valid under",
    ),
    (
        "agy-system-instruction-section-extra-key",
        "antigravity/system-instruction-section.source-derived.schema.json",
        {"content": "ok", "unexpected": True},
        "Additional properties are not allowed",
    ),
    (
        "copilot-agent-array-model",
        "copilot/agent-frontmatter.derived.schema.json",
        {"name": "x", "description": "d", "model": ["gpt-5", "sonnet"]},
        "is not of type 'string'",
    ),
    (
        "copilot-manifest-extra-key",
        "copilot/plugin-manifest.derived.schema.json",
        {"name": "demo", "unknownKey": True},
        "Additional properties are not allowed",
    ),
    (
        "copilot-mcp-config-bad-uri",
        "copilot/mcp-config.derived.schema.json",
        {"mcpServers": {"qmd": {"type": "http", "url": "not a uri"}}},
        "is not a 'uri'",
    ),
    (
        "copilot-mcp-config-extra-key",
        "copilot/mcp-config.derived.schema.json",
        {"mcpServers": {"qmd": {"type": "stdio", "command": "bin", "bogus": 1}}},
        "Additional properties are not allowed",
    ),
    (
        "codex-agent-missing-instructions",
        "codex/custom-agent-toml.derived.schema.json",
        {"name": "x", "description": "d"},
        "'developer_instructions' is a required property",
    ),
    (
        "codex-sidecar-extra-command",
        "codex/openai-skill-metadata.derived.schema.json",
        {
            "policy": {"allow_implicit_invocation": True},
            "dependencies": {"tools": [{"type": "mcp", "value": "srv", "command": "bin"}]},
        },
        "Additional properties are not allowed",
    ),
    (
        "codex-sidecar-bad-uri",
        "codex/openai-skill-metadata.derived.schema.json",
        {
            "policy": {"allow_implicit_invocation": True},
            "dependencies": {"tools": [{"type": "mcp", "value": "srv", "url": "not a uri"}]},
        },
        "is not a 'uri'",
    ),
    (
        "codex-mcp-toml-command-and-url",
        "codex/mcp-config-toml.derived.schema.json",
        {"mcp_servers": {"s": {"command": "bin", "url": "https://example.invalid/mcp"}}},
        "is not valid under any of the given schemas",
    ),
    (
        "codex-mcp-toml-bad-uri",
        "codex/mcp-config-toml.derived.schema.json",
        {"mcp_servers": {"s": {"url": "not a uri"}}},
        "is not a 'uri'",
    ),
    (
        "kimi-agent-invalid-model-preference",
        "kimi/agent-frontmatter.derived.schema.json",
        {"name": "k", "description": "d", "model_preference": "tertiary"},
        "is not one of",
    ),
    (
        "kimi-mcp-config-invalid-transport",
        "kimi/mcp-config.derived.schema.json",
        {"mcpServers": {"bad": {"url": "https://example.invalid/mcp", "transport": "websocket"}}},
        "is not one of",
    ),
    (
        "kimi-permission-rules-invalid-decision",
        "kimi/permission-rules.derived.schema.json",
        {"permission": {"rules": [{"decision": "approve", "pattern": "mcp__github__*"}]}},
        "is not one of",
    ),
    (
        "cao-agent-profile-forbidden-key",
        "cao/agent_profile.schema.json",
        {"name": "bad", "autoApproveTools": ["fs_read"]},
        "Additional properties are not allowed",
    ),
    (
        "agy-skill-frontmatter-bad-name",
        "antigravity/agent-skill-frontmatter.spec-derived.schema.json",
        {"name": "Bad_Name", "description": "desc"},
        "does not match",
    ),
    (
        "claude-command-frontmatter-bad-bool",
        "claude/command-frontmatter.derived.schema.json",
        {"disable-model-invocation": "yes"},
        "is not of type 'boolean'",
    ),
    (
        "claude-hooks-invalid-handler-type",
        "claude/hooks.derived.schema.json",
        {"hooks": {"SessionStart": [{"hooks": [{"type": "invalid_handler"}]}]}},
        "is not one of",
    ),
    (
        "claude-skill-frontmatter-extra-key",
        "claude/skill-frontmatter.derived.schema.json",
        {"name": "demo", "description": "desc", "unexpectedKey": True},
        "Additional properties are not allowed",
    ),
    (
        "codex-hooks-command-missing-command",
        "codex/hooks.derived.schema.json",
        {"hooks": {"SessionStart": [{"hooks": [{"type": "command"}]}]}},
        "'command' is a required property",
    ),
    (
        "codex-plugin-manifest-extra-key",
        "codex/plugin-manifest.derived.schema.json",
        {"name": "demo", "unknownField": True},
        "Additional properties are not allowed",
    ),
    (
        "codex-skill-frontmatter-missing-description",
        "codex/skill-frontmatter.derived.schema.json",
        {"name": "only-name"},
        "'description' is a required property",
    ),
    (
        "copilot-command-frontmatter-bad-bool",
        "copilot/command-frontmatter.derived.schema.json",
        {"disable-model-invocation": "yes"},
        "is not of type 'boolean'",
    ),
    (
        "copilot-hooks-bad-version",
        "copilot/hooks.derived.schema.json",
        {"version": 2, "hooks": {}},
        "1 was expected",
    ),
    (
        "copilot-skill-frontmatter-bad-name",
        "copilot/skill-frontmatter.derived.schema.json",
        {"name": "bad name!", "description": "desc"},
        "does not match",
    ),
    (
        "kimi-skill-frontmatter-bad-type",
        "kimi/skill-frontmatter.derived.schema.json",
        {"name": "demo", "type": "unknown"},
        "is not one of",
    ),
)


def test_adversarial_negative_suite_covers_all_vendored_schemas() -> None:
    on_disk = {p.relative_to(SCHEMAS_DIR).as_posix() for p in SCHEMAS_DIR.rglob("*.schema.json")}
    covered = {schema_path for _, schema_path, _, _ in _ADVERSARIAL_SCHEMA_CASES}
    assert covered == on_disk


@pytest.mark.parametrize(
    ("label", "rel_schema_path", "bad_payload", "error_pattern"),
    _ADVERSARIAL_SCHEMA_CASES,
    ids=[case[0] for case in _ADVERSARIAL_SCHEMA_CASES],
)
def test_vendored_schemas_reject_known_invalid_documents(
    label: str,
    rel_schema_path: str,
    bad_payload: object,
    error_pattern: str,
) -> None:
    with pytest.raises(AssertionError, match=error_pattern):
        _validate_instance(bad_payload, rel_schema_path, label)


def test_schema_bug_regressions_copilot_codex_and_sidecar() -> None:
    # 1. OpenAiSkillToolDep rejects stray command key & non-URI url
    with pytest.raises(ValidationError, match="Extra inputs are not permitted"):
        OpenAiSkillToolDep.model_validate({"value": "srv", "command": "srv-bin"})
    with pytest.raises(ValidationError):
        OpenAiSkillToolDep(value="srv", url="not-a-uri")

    # 2. Unified McpServerSpec enforces transport discrimination, valid URI, and no args on HTTP
    with pytest.raises(ValidationError):
        StreamableHttpMcpServer.model_validate({"transport": "http", "command": "srv"})
    with pytest.raises(ValidationError):
        StreamableHttpMcpServer.model_validate(
            {"transport": "http", "url": "http://127.0.0.1:8181/mcp", "args": ["--bad"]}
        )
    with pytest.raises(ValidationError):
        StreamableHttpMcpServer(transport="http", url="ftp://127.0.0.1/mcp")

    # 3. CopilotTargetConfig.model requires single string & rejects invalid server definitions
    with pytest.raises(ValidationError, match="Input should be a valid string"):
        CopilotTargetConfig.model_validate({"model": ["gpt-5", "sonnet"]})
    with pytest.raises(ValidationError):
        StreamableHttpMcpServer.model_validate({"transport": "http"})
    with pytest.raises(ValidationError):
        StdioMcpServer.model_validate({"transport": "stdio"})

    # 4. StrictInt rejects booleans on MCP timeouts
    with pytest.raises(ValidationError):
        McpTimeouts.model_validate({"startup_timeout_sec": True})
    with pytest.raises(ValidationError):
        StdioMcpServer.model_validate(
            {"transport": "stdio", "command": "bin", "timeouts": {"startup_timeout_sec": True}}
        )

    # 5. ReadOnlyPolicy forbids Antigravity eager & no-shell auto/sandbox escalation
    with pytest.raises(ValidationError, match="commandExecutionPolicy='eager'"):
        (
            agent("agy-ro-eager", "Read-only Antigravity eager test.")
            .with_policy(ReadOnlyPolicy(kind="read_only", allow_read_only_shell=True))
            .with_markdown("Read only.")
            .with_antigravity(
                AntigravityTargetConfig(scope="workspace", commandExecutionPolicy="eager")
            )
            .build()
        )
    with pytest.raises(ValidationError, match="forbids antigravity shell"):
        (
            agent("agy-ro-auto", "Read-only no-shell Antigravity auto test.")
            .with_policy(ReadOnlyPolicy(kind="read_only", allow_read_only_shell=False))
            .with_markdown("Read only.")
            .with_antigravity(
                AntigravityTargetConfig(scope="workspace", commandExecutionPolicy="auto")
            )
            .build()
        )
    ok_agy = (
        agent("agy-ro-off", "Read-only no-shell Antigravity off test.")
        .with_policy(ReadOnlyPolicy(kind="read_only", allow_read_only_shell=False))
        .with_markdown("Read only.")
        .with_antigravity(AntigravityTargetConfig(scope="workspace", commandExecutionPolicy="off"))
        .build()
    )
    assert ok_agy.overrides.antigravity is not None

    # 6. Codex TOML safely escapes leading single quote (no '''' delimiter corruption)
    leading_quote_spec = (
        agent("quote-start", "Leading single quote body.")
        .with_markdown("'Quoted first line\nSecond line.")
        .with_targets(HarnessId.CODEX)
    )
    quote_res = compile_bundle(agent_bundle("quote-start-kit", leading_quote_spec))
    raw_toml = quote_res.artifacts[0].content.decode("utf-8")
    assert "''''" not in raw_toml
    parsed_toml = tomllib.loads(raw_toml)
    assert parsed_toml["developer_instructions"].startswith("'Quoted first line")
    validate_compiled_artifact(quote_res.artifacts[0])

    # 7. Copilot standalone MCP servers omit None/empty keys and pass copilot/mcp-config schema
    spec = (
        agent("cop-mcp", "Standalone Copilot agent with HTTP and local MCP servers.")
        .with_capabilities((FileRead(kind="file_read"),))
        .with_markdown("# cop-mcp\n\nInspect files read-only.")
        .with_copilot(
            CopilotTargetConfig(
                scope="project",
                model="gpt-5",
                **{
                    "mcp-servers": pmap_from(
                        {
                            RawKebabSlug("qmd"): StreamableHttpMcpServer(
                                transport="http", url="http://127.0.0.1:8181/mcp"
                            ),
                            RawKebabSlug("lint"): StdioMcpServer(
                                transport="stdio", command="lint-mcp", args=("--ro",)
                            ),
                        }
                    )
                },
            )
        )
        .with_targets(HarnessId.COPILOT)
    )
    res = compile_bundle(agent_bundle("cop-mcp-bundle", spec), trust=_TEST_TRUST)
    fm, _ = _parse_frontmatter(res.artifacts[0].content.decode("utf-8"))
    validate_compiled_artifact(res.artifacts[0])
    qmd_srv = cast("dict[str, object]", cast("dict[str, object]", fm["mcp-servers"])["qmd"])
    assert "command" not in qmd_srv
    assert "timeout" not in qmd_srv
    assert "args" not in qmd_srv
    lint_srv = cast("dict[str, object]", cast("dict[str, object]", fm["mcp-servers"])["lint"])
    assert "url" not in lint_srv
    assert "headers" not in lint_srv


# ---------------------------------------------------------------------------
# 2. Data-Driven External YAML Fixtures (Valid + Invalid + Live artagon-qmd)
# ---------------------------------------------------------------------------


def _discover_valid_cases() -> list[Path]:
    return sorted(VALID_CASES_DIR.glob("*.yaml"))


def _load_invalid_expectations() -> list[dict[str, Any]]:
    raw = (INVALID_CASES_DIR / "expectations.yaml").read_text(encoding="utf-8")
    parsed = cast("dict[str, Any]", strict_yaml_loads(raw))
    return cast("list[dict[str, Any]]", parsed["cases"])


@pytest.mark.parametrize(
    "case_path",
    _discover_valid_cases(),
    ids=lambda p: p.stem,
)
def test_data_driven_valid_yaml_fixtures_pass_real_provider_schemas(
    case_path: Path,
    tmp_path: Path,
) -> None:
    loaded = load_agent_bundle(case_path)
    _seed_plugin_manifests(tmp_path, str(loaded.name))

    fs = DirFdFilesystemAdapter()
    root = fs.open_root(tmp_path, writable=True)
    try:
        snaps = read_manifest_snapshots(root, fs, loaded)
        res = compile_bundle(
            loaded,
            sync_manifests=True,
            trust=_TEST_TRUST,
            existing_snapshots=snaps,
        )
        assert res.artifacts, f"{case_path.name}: produced zero artifacts"
        for art in res.artifacts:
            validate_compiled_artifact(art)

        report = write_compiled_bundle(res, root, fs, expected_snapshots=snaps)
        assert report.error is None
        assert not check_compiled_bundle(res, root, fs).has_drift
    finally:
        fs.close_root(root)


@pytest.mark.parametrize(
    "case",
    _load_invalid_expectations(),
    ids=lambda c: str(c["file"]).removesuffix(".yaml"),
)
def test_data_driven_invalid_yaml_fixtures_return_expected_exit_code(
    case: dict[str, Any],
    capsys: pytest.CaptureFixture[str],
) -> None:
    case_path = INVALID_CASES_DIR / str(case["file"])
    assert case_path.is_file(), f"Missing negative fixture: {case_path}"
    extra_args = [str(arg) for arg in cast("list[object]", case.get("extra_args", []))]
    argv = [str(case["command"]), str(case_path), *extra_args, "--format", "json"]

    rc = cli_main(argv)
    payload = cast("dict[str, Any]", json.loads(capsys.readouterr().out))
    assert rc == int(case["expected_exit_code"])
    assert payload["ok"] is False
    assert payload["exit_code"] == int(case["expected_exit_code"])
    assert payload["reason_code"] == str(case["expected_reason_code"])
    assert str(case["error_substring"]) in str(payload["error"])


def test_live_artagon_qmd_bundle_validates_against_all_real_provider_schemas(
    tmp_path: Path,
) -> None:
    assert QMD_AGENTS_YAML.is_file(), f"Missing real plugin spec: {QMD_AGENTS_YAML}"
    for manifest_rel in (
        ".claude-plugin/plugin.json",
        ".plugin/plugin.json",
        ".copilot-plugin/plugin.json",
    ):
        src = QMD_PLUGIN_DIR / manifest_rel
        dst = tmp_path / manifest_rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_bytes(src.read_bytes())

    loaded = load_agent_bundle(QMD_AGENTS_YAML)
    fs = DirFdFilesystemAdapter()
    root = fs.open_root(tmp_path, writable=True)
    try:
        snaps = read_manifest_snapshots(root, fs, loaded)
        res = compile_bundle(loaded, sync_manifests=True, existing_snapshots=snaps)
        assert len(res.artifacts) == 16
        for art in res.artifacts:
            validate_compiled_artifact(art)

        report = write_compiled_bundle(res, root, fs, expected_snapshots=snaps)
        assert report.error is None
        assert not check_compiled_bundle(res, root, fs).has_drift
    finally:
        fs.close_root(root)
    assert cli_main(
        ["check", str(QMD_AGENTS_YAML), "-o", str(tmp_path), "--sync-manifests"]
    ) == int(ExitCode.OK)


# ---------------------------------------------------------------------------
# 3. Hypothesis Property-Based Provider-Schema Validation Suite
# ---------------------------------------------------------------------------


@st.composite
def _slug_st(draw: st.DrawFn) -> str:
    parts = draw(st.lists(st.sampled_from(_SAFE_WORDS), min_size=1, max_size=3))
    return "-".join(parts)[:24]


@st.composite
def _sentence_st(draw: st.DrawFn) -> str:
    words = draw(st.lists(st.sampled_from(_SAFE_WORDS), min_size=3, max_size=9))
    return " ".join(words).capitalize() + "."


@st.composite
def _policy_st(draw: st.DrawFn) -> ReadOnlyPolicy | RestrictedWritePolicy | FullWritePolicy:
    kind = draw(st.sampled_from(("read_only", "restricted_write", "full_write")))
    if kind == "read_only":
        return ReadOnlyPolicy(kind="read_only", allow_read_only_shell=draw(st.booleans()))
    if kind == "restricted_write":
        raw_globs = draw(st.sampled_from((("src/**",), ("src/**", "tests/**"), ("docs/**",))))
        return RestrictedWritePolicy(
            kind="restricted_write",
            writable_globs=tuple(RawSafeRelPath(g) for g in raw_globs),
            allow_shell_write=draw(st.booleans()),
            allow_destructive_mcp=draw(st.booleans()),
        )
    return FullWritePolicy(
        kind="full_write",
        allow_shell_write=draw(st.booleans()),
        allow_destructive_mcp=draw(st.booleans()),
    )


def _policy_compatible_capabilities(
    policy: ReadOnlyPolicy | RestrictedWritePolicy | FullWritePolicy,
) -> list[ToolCapability]:
    base: list[ToolCapability] = [
        FileRead(kind="file_read"),
        DirList(kind="dir_list"),
        FileGlob(kind="file_glob"),
        FileSearch(kind="file_search"),
        WebSearch(kind="web_search"),
        WebFetch(kind="web_fetch"),
        SubagentSpawn(kind="subagent_spawn", allowed_agents=("helper",)),
        UserPrompt(kind="user_prompt"),
        McpTool(kind="mcp_tool", server=RawKebabSlug("qmd"), tool_or_glob="query", access="read"),
        NativeToolEscapeHatch(
            kind="native_tool", harness=HarnessId.CLAUDE, raw_name="LSP", access="read"
        ),
    ]
    if isinstance(policy, ReadOnlyPolicy):
        if policy.allow_read_only_shell:
            base.append(ShellExec(kind="shell_exec", mode="read_only", allowed_commands=("qmd",)))
        return base
    base.extend(
        (
            FileWrite(kind="file_write"),
            FileEdit(kind="file_edit"),
            NotebookEdit(kind="notebook_edit"),
            ShellExec(kind="shell_exec", mode="read_only"),
        )
    )
    if policy.allow_shell_write:
        base.append(ShellExec(kind="shell_exec", mode="read_write", allowed_commands=("pytest",)))
        base.append(
            NativeToolEscapeHatch(
                kind="native_tool", harness=HarnessId.CLAUDE, raw_name="Bash", access="write"
            )
        )
    if policy.allow_destructive_mcp:
        base.append(
            McpTool(
                kind="mcp_tool",
                server=RawKebabSlug("tracker"),
                tool_or_glob="update",
                access="write",
            )
        )
    return base


@st.composite
def _claude_cfg_st(
    draw: st.DrawFn,
    policy: ReadOnlyPolicy | RestrictedWritePolicy | FullWritePolicy,
) -> ClaudeTargetConfig:
    scope = draw(st.sampled_from(("plugin", "project", "user", "cli_json")))
    perm_choices: tuple[Any, ...] = (
        ("default", "manual", "plan")
        if isinstance(policy, ReadOnlyPolicy)
        else ("default", "acceptEdits", "plan", "auto")
    )
    model = draw(st.sampled_from(("inherit", "sonnet", "haiku", "opus")))
    effort = draw(st.sampled_from((None, "low", "medium", "high", "xhigh", "max")))
    max_turns = draw(st.sampled_from((None, 8, 20)))
    memory = draw(st.sampled_from((None, "user", "project", "local")))
    background = draw(st.sampled_from((None, False, True)))
    isolation = draw(st.sampled_from((None, "worktree")))
    color = draw(st.sampled_from((None, "blue", "green", "cyan")))
    if scope == "plugin":
        return ClaudePluginConfig(
            scope="plugin",
            model=model,
            effort=effort,
            maxTurns=max_turns,
            memory=memory,
            background=background,
            isolation=isolation,
            color=color,
        )
    sample_hooks = (
        (
            HookRule(
                event=CanonicalHookEvent(kind="canonical", event=CoreHookEvent.PRE_TOOL_USE),
                matcher="Bash",
                handler=CommandHook(kind="command", command="echo ok"),
            ),
        )
        if draw(st.booleans())
        else ()
    )
    perm_mode = draw(st.sampled_from((None, *perm_choices)))
    mcp_srvs = (RawKebabSlug("qmd"),) if draw(st.booleans()) else None
    init_prompt = "Start audit." if draw(st.booleans()) else None
    if scope == "cli_json":
        return ClaudeCliJsonConfig(
            scope="cli_json",
            model=model,
            effort=effort,
            maxTurns=max_turns,
            memory=memory,
            background=background,
            isolation=isolation,
            permissionMode=perm_mode,
            mcpServers=mcp_srvs,
            hooks=sample_hooks,
            initialPrompt=init_prompt,
        )
    return ClaudeStandaloneConfig(
        scope=scope,
        model=model,
        effort=effort,
        maxTurns=max_turns,
        memory=memory,
        background=background,
        isolation=isolation,
        color=color,
        permissionMode=perm_mode,
        mcpServers=mcp_srvs,
        hooks=sample_hooks,
        initialPrompt=init_prompt,
    )


@st.composite
def _antigravity_cfg_st(
    draw: st.DrawFn,
    policy: ReadOnlyPolicy | RestrictedWritePolicy | FullWritePolicy,
) -> AntigravityTargetConfig:
    scope = draw(st.sampled_from(("plugin", "workspace", "user")))
    model = draw(st.sampled_from(("inherit", "flash", "pro")))
    if scope == "plugin":
        return AntigravityTargetConfig(scope="plugin", model=model)
    if isinstance(policy, ReadOnlyPolicy):
        cmd_choices: tuple[Any, ...] = (
            (None, "off") if not policy.allow_read_only_shell else (None, "off", "auto", "sandbox")
        )
    else:
        cmd_choices = (None, "off", "auto", "eager", "sandbox")
    return AntigravityTargetConfig(
        scope=scope,
        model=model,
        emit_tools=draw(st.booleans()),
        mainAgent=draw(st.sampled_from((None, False, True))),
        subagent=draw(st.sampled_from((None, True))),
        commandExecutionPolicy=draw(st.sampled_from(cmd_choices)),
        skills=(RawKebabSlug("qmd-search"),) if draw(st.booleans()) else (),
        plugins=(RawKebabSlug("artagon-qmd"),) if draw(st.booleans()) else (),
    )


@st.composite
def _copilot_cfg_st(draw: st.DrawFn) -> CopilotTargetConfig:
    scope = draw(st.sampled_from(("plugin", "project", "user")))
    mcp_servers: dict[RawKebabSlug, McpServerSpec] = {}
    if scope != "plugin" and draw(st.booleans()):
        transport = draw(st.sampled_from(("http", "sse", "stdio")))
        if transport == "http":
            mcp_servers[RawKebabSlug("qmd")] = StreamableHttpMcpServer(
                transport="http", url="http://127.0.0.1:8181/mcp"
            )
        elif transport == "sse":
            mcp_servers[RawKebabSlug("qmd")] = SseMcpServer(
                transport="sse", url="http://127.0.0.1:8181/mcp"
            )
        else:
            mcp_servers[RawKebabSlug("local-lint")] = StdioMcpServer(
                transport="stdio",
                command="lint-mcp",
                args=("--stdio",),
                timeouts=McpTimeouts(startup_timeout_sec=30),
            )
    return CopilotTargetConfig(
        scope=scope,
        target=draw(st.sampled_from((None, "vscode", "github-copilot"))),
        model=draw(st.sampled_from((None, "auto", "gpt-5"))),
        **{
            "disable-model-invocation": draw(st.booleans()),
            "user-invocable": draw(st.booleans()),
            "argument-hint": "Provide scope" if draw(st.booleans()) else None,
            "mcp-servers": pmap_from(mcp_servers),
        },
        handoffs=(
            (CopilotHandoff(label="Verify", agent="verifier", prompt="Check outputs."),)
            if draw(st.booleans())
            else ()
        ),
        metadata=pmap_from({"owner": "platform"}) if draw(st.booleans()) else pmap_from({}),
    )


@st.composite
def _codex_cfg_st(
    draw: st.DrawFn,
    policy: ReadOnlyPolicy | RestrictedWritePolicy | FullWritePolicy,
) -> CodexTargetConfig:
    scope = draw(st.sampled_from(("plugin_staged", "project", "user")))
    sandbox = (
        "read-only"
        if isinstance(policy, ReadOnlyPolicy)
        else draw(st.sampled_from(("read-only", "workspace-write")))
    )
    emit_sidecar = draw(st.booleans())
    sidecar = (
        OpenAiSkillSidecar(
            display_name="Generated Skill",
            short_description="Schema-checked Codex sidecar",
            default_prompt="Run read-only lookup.",
            allow_implicit_invocation=draw(st.booleans()),
            tool_dependencies=(
                (
                    OpenAiSkillToolDep(
                        value="qmd",
                        description="Local MCP server",
                        transport="streamable_http",
                        url="http://127.0.0.1:8181/mcp",
                    ),
                )
                if draw(st.booleans())
                else ()
            ),
        )
        if emit_sidecar
        else None
    )
    mcp_servers: dict[RawKebabSlug, McpServerSpec] = {}
    if scope != "plugin_staged" and draw(st.booleans()):
        mcp_servers[RawKebabSlug("qmd")] = StreamableHttpMcpServer(
            transport="http", url="http://127.0.0.1:8181/mcp", enabled=True
        )
        if draw(st.booleans()):
            mcp_servers[RawKebabSlug("ast-grep")] = StdioMcpServer(
                transport="stdio", command="ast-grep-mcp-server", args=("--stdio",)
            )
    shell_flag = (
        False if (isinstance(policy, ReadOnlyPolicy) and not policy.allow_read_only_shell) else None
    )
    return CodexTargetConfig(
        scope=scope,
        model=draw(st.sampled_from((None, "gpt-5.4"))) if scope != "plugin_staged" else None,
        model_reasoning_effort=draw(st.sampled_from((None, "low", "medium", "high", "xhigh"))),
        permissions=CodexSandboxPermission(
            kind="sandbox",
            sandbox_mode=sandbox,
            approval_policy=draw(st.sampled_from((None, "on-request", "untrusted"))),
        ),
        nickname_candidates=("Archivist",) if draw(st.booleans()) else (),
        features=CodexFeaturesConfig(shell_tool=shell_flag, apps=False)
        if draw(st.booleans())
        else None,
        mcp_servers=pmap_from(mcp_servers),
        emit_skill_sidecar=emit_sidecar,
        skill_sidecar=sidecar,
    )


@st.composite
def _cao_cfg_st(
    draw: st.DrawFn,
    policy: ReadOnlyPolicy | RestrictedWritePolicy | FullWritePolicy,
) -> CaoProfileConfig:
    provider = draw(
        st.sampled_from(
            (
                "claude_code",
                "codex",
                "kimi_cli",
                "kiro_cli",
                "copilot_cli",
                "opencode_cli",
                "antigravity_cli",
                "grok_cli",
            )
        )
    )
    role = draw(st.sampled_from(("supervisor", "developer", "reviewer", "workflow_scout")))
    perm = (
        "plan"
        if isinstance(policy, ReadOnlyPolicy)
        else draw(st.sampled_from(("default", "acceptEdits", "plan")))
    )
    mcp_servers: dict[RawKebabSlug, McpServerSpec] = {}
    if draw(st.booleans()):
        mcp_servers[RawKebabSlug("ast-grep")] = StdioMcpServer(
            transport="stdio",
            command="ast-grep-mcp-server",
            args=("--stdio",),
            timeouts=McpTimeouts(startup_timeout_sec=30),
        )
    if provider in ("claude_code", "codex", "antigravity_cli", "kimi_cli", "grok_cli") and draw(
        st.booleans()
    ):
        hdr = (
            pmap_from({"X-Token": EnvRefValue(kind="env_ref", env_var=RawEnvVarName("API_TOKEN"))})
            if provider in ("claude_code", "codex", "antigravity_cli", "grok_cli")
            else pmap_from({})
        )
        mcp_servers[RawKebabSlug("serena")] = StreamableHttpMcpServer(
            transport="http", url="http://127.0.0.1:9871/mcp", headers=hdr
        )
    if provider in ("claude_code", "grok_cli") and draw(st.booleans()):
        mcp_servers[RawKebabSlug("events")] = SseMcpServer(
            transport="sse",
            url="https://events.example.invalid/sse",
            headers=pmap_from(
                {
                    "Authorization": EnvRefValue(
                        kind="env_ref", env_var=RawEnvVarName("EVENTS_TOKEN")
                    )
                }
            ),
        )
    return CaoProfileConfig(
        provider=provider,
        role=role,
        permissionMode=perm,
        capabilities=("schema-checked", "automated") if draw(st.booleans()) else (),
        tags=("prop_test", provider) if draw(st.booleans()) else (),
        mcpServers=pmap_from(mcp_servers),
        claudeConfig=CaoClaudeConfig(effort="medium") if provider == "claude_code" else None,
        codexConfig=pmap_from({"model_reasoning_effort": "high"})
        if provider == "codex"
        else pmap_from({}),
        engine="v3" if provider == "kiro_cli" else None,
        kiroConfig=CaoKiroConfig(effort="high") if provider == "kiro_cli" else None,
        kimiSwarm=True if provider == "kimi_cli" else None,
        kimiSwarmMaxConcurrency=3 if provider == "kimi_cli" else None,
        grokNativeWorkflows=False if provider == "grok_cli" else None,
        provider_init_timeout=60 if draw(st.booleans()) else None,
        container=(
            CaoContainerConfig(path_maps=(CaoPathMap(host="/srv/work", guest="/workspace"),))
            if draw(st.booleans())
            else None
        ),
        transport_appendix="Return receipt via send_message." if draw(st.booleans()) else None,
    )


@st.composite
def _role_body_st(draw: st.DrawFn, slug: str) -> RoleBody:
    body_lines = draw(st.lists(_sentence_st(), min_size=1, max_size=3))
    mode = draw(
        st.sampled_from(("markdown", "leading_quote", "triple_quote", "sections", "template"))
    )
    if mode == "leading_quote":
        return MarkdownRoleBody(
            kind="markdown", markdown="'Quoted start line.\n\n" + "\n".join(body_lines)
        )
    if mode == "triple_quote":
        return MarkdownRoleBody(
            kind="markdown",
            markdown=f"# {slug}\n\nLiteral '''snippet''' check.\n" + "\n".join(body_lines),
        )
    if mode == "sections":
        return StructuredRoleBody(
            kind="structured",
            title=slug,
            intro="Structured role body.",
            sections=(RoleSection(heading="Scope", content=body_lines[0]),),
        )
    if mode == "template":
        return TemplateRoleBody(
            kind="template",
            template=(
                "# {{ agent.slug }}\n\n"
                "Use {{ mcp_tool('qmd', 'query') }} and {{ skill_ref('qmd-search') }}.\n"
            ),
        )
    return MarkdownRoleBody(kind="markdown", markdown=f"# {slug}\n\n" + "\n".join(body_lines))


@st.composite
def _gemini_cfg_st(draw: st.DrawFn) -> GeminiTargetConfig:
    if draw(st.booleans()):
        return GeminiTargetConfig(
            kind="remote", agent_card_url="https://agents.example.invalid/card.json"
        )
    return GeminiTargetConfig(kind="local")


@st.composite
def _ntm_cfg_st(draw: st.DrawFn) -> NtmPersonaConfig:
    extends_val = draw(st.sampled_from(("swarm-member", None)))
    agent_type = draw(st.sampled_from((None, "claude", "codex", "agy")))
    model = (
        None if agent_type in (None, "agy") else ("opus" if agent_type == "claude" else "gpt-5.4")
    )
    return NtmPersonaConfig(
        emit_part=True,
        emit_native_toml=True,
        extends=extends_val,
        agent_type=agent_type,
        model=model,
        tags=("swarm", "prop"),
        persona_sets=(RawKebabSlug("prop-team"),),
    )


@st.composite
def full_matrix_bundle_strategy(draw: st.DrawFn) -> AgentBundle:
    slug = draw(_slug_st())
    desc = draw(_sentence_st())
    policy = draw(_policy_st())
    cap_pool = _policy_compatible_capabilities(policy)
    caps = draw(
        st.lists(st.sampled_from(cap_pool), min_size=1, max_size=len(cap_pool), unique=True)
    )

    spec = (
        agent(slug, desc)
        .with_policy(policy)
        .with_capabilities(caps)
        .with_skills(*(["qmd-search"] if draw(st.booleans()) else []))
        .with_body(draw(_role_body_st(slug)))
        .with_claude(draw(_claude_cfg_st(policy)))
        .with_antigravity(draw(_antigravity_cfg_st(policy)))
        .with_copilot(draw(_copilot_cfg_st()))
        .with_codex(draw(_codex_cfg_st(policy)))
        .with_kimi(
            KimiTargetConfig(
                emit_standalone_md=True,
                override=draw(st.booleans()),
                model_preference=draw(st.sampled_from((None, "primary", "secondary"))),
            )
        )
        .with_opencode(
            OpenCodeTargetConfig(mode=draw(st.sampled_from(("primary", "subagent", "all"))))
        )
        .with_gemini(draw(_gemini_cfg_st()))
        .with_ntm(draw(_ntm_cfg_st()))
        .with_cao(draw(_cao_cfg_st(policy)))
        .with_targets(*ACTIVE_AGENT_TARGETS)
    )
    return agent_bundle(
        f"prop-{slug}",
        spec,
        ntm_persona_sets=(
            NtmPersonaSetDef(
                name=RawKebabSlug("prop-team"),
                description="Generated property test persona set",
                personas=(f"swarm-{slug}",),
            ),
        ),
    )


@given(b=full_matrix_bundle_strategy())
def test_property_all_compiled_artifacts_conform_to_real_provider_schemas(b: AgentBundle) -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root_dir = Path(tmp)
        _seed_plugin_manifests(root_dir, str(b.name))
        fs = DirFdFilesystemAdapter()
        root = fs.open_root(root_dir, writable=True)
        try:
            snaps = read_manifest_snapshots(root, fs, b)
            res1 = compile_bundle(
                b, sync_manifests=True, trust=_TEST_TRUST, existing_snapshots=snaps
            )
            res2 = compile_bundle(
                b, sync_manifests=True, trust=_TEST_TRUST, existing_snapshots=snaps
            )
            assert res1.artifacts == res2.artifacts
            assert res1.artifacts

            for art in res1.artifacts:
                validate_compiled_artifact(art)

            report = write_compiled_bundle(res1, root, fs, expected_snapshots=snaps)
            assert report.error is None
            assert not check_compiled_bundle(res1, root, fs).has_drift
        finally:
            fs.close_root(root)


@given(
    slug=_slug_st(),
    desc=_sentence_st(),
    allow_implicit=st.booleans(),
)
def test_property_all_fourteen_tool_capabilities_validate_across_all_targets(
    slug: str,
    desc: str,
    allow_implicit: bool,
) -> None:
    all_fourteen: tuple[ToolCapability, ...] = (
        FileRead(kind="file_read"),
        DirList(kind="dir_list"),
        FileGlob(kind="file_glob"),
        FileSearch(kind="file_search"),
        FileWrite(kind="file_write"),
        FileEdit(kind="file_edit"),
        NotebookEdit(kind="notebook_edit"),
        ShellExec(kind="shell_exec", mode="read_write", allowed_commands=("pytest",)),
        WebSearch(kind="web_search"),
        WebFetch(kind="web_fetch"),
        SubagentSpawn(kind="subagent_spawn", allowed_agents=("helper",)),
        UserPrompt(kind="user_prompt"),
        McpTool(
            kind="mcp_tool", server=RawKebabSlug("tracker"), tool_or_glob="update", access="write"
        ),
        NativeToolEscapeHatch(
            kind="native_tool", harness=HarnessId.CLAUDE, raw_name="LSP", access="read"
        ),
    )
    spec = (
        agent(slug, desc)
        .with_policy(
            FullWritePolicy(kind="full_write", allow_shell_write=True, allow_destructive_mcp=True)
        )
        .with_capabilities(all_fourteen)
        .with_markdown(f"# {slug}\n\nExercise every capability safely.")
        .with_codex(
            CodexTargetConfig(
                emit_skill_sidecar=True,
                skill_sidecar=OpenAiSkillSidecar(
                    display_name="All Caps",
                    short_description="All fourteen capabilities",
                    allow_implicit_invocation=allow_implicit,
                    tool_dependencies=(
                        OpenAiSkillToolDep(
                            value="tracker",
                            transport="streamable_http",
                            url="https://tracker.example.invalid/mcp",
                        ),
                    ),
                ),
            )
        )
        .with_kimi(KimiTargetConfig(emit_standalone_md=True))
        .with_cao(CaoProfileConfig(provider="claude_code", role="developer"))
        .with_targets(*ACTIVE_AGENT_TARGETS)
    )
    res = compile_bundle(agent_bundle(f"all14-{slug}", spec), trust=_TEST_TRUST)
    for art in res.artifacts:
        validate_compiled_artifact(art)


# ---------------------------------------------------------------------------
# 4. Complete 31/31 Emitted-Artifact + $ref Sub-Schema Coverage Gate (v2.1.0)
# ---------------------------------------------------------------------------

_EXPECTED_REF_HELPER_SCHEMAS: frozenset[str] = frozenset(
    {
        "antigravity/capabilities-config.source-derived.schema.json",
        "antigravity/mcp-http-server.source-derived.schema.json",
        "antigravity/mcp-stdio-server.source-derived.schema.json",
        "antigravity/subagent-capabilities.source-derived.schema.json",
        "antigravity/system-instruction-section.source-derived.schema.json",
    }
)


def _record_validated(
    covered: set[str],
    instance: object,
    rel_schema_path: str,
    label: str,
) -> None:
    _validate_instance(instance, rel_schema_path, label)
    covered.add(rel_schema_path)


def _record_agent_artifact_schema(art: CompiledArtifact, covered: set[str]) -> None:
    text = art.content.decode("utf-8")
    rel = str(art.rel_path)
    validate_compiled_artifact(art)
    if art.target is HarnessId.CLAUDE:
        if rel.endswith("plugin.json"):
            _record_validated(
                covered, json.loads(text), "claude/plugin-manifest.official-ref.schema.json", rel
            )
        elif rel.endswith(".md"):
            fm, _ = _parse_frontmatter(text)
            _record_validated(covered, fm, "claude/agent-frontmatter.derived.schema.json", rel)
        return
    if art.target is HarnessId.ANTIGRAVITY:
        fm, body = _parse_frontmatter(text)
        _record_validated(covered, fm, "antigravity/agent-config.source-derived.schema.json", rel)
        _record_validated(
            covered,
            {
                "name": fm["name"],
                "description": fm["description"],
                "system_instructions": body.strip(),
            },
            "antigravity/subagent-config.source-derived.schema.json",
            rel,
        )
        return
    _record_other_agent_artifact_schema(art, text, rel, covered)


def _record_codex_artifact_schema(text: str, rel: str, covered: set[str]) -> None:
    if rel.endswith(".toml"):
        parsed_toml = tomllib.loads(text)
        _record_validated(covered, parsed_toml, "codex/custom-agent-toml.derived.schema.json", rel)
        _record_validated(
            covered,
            {"mcp_servers": parsed_toml["mcp_servers"]},
            "codex/mcp-config-toml.derived.schema.json",
            rel,
        )
    elif rel.endswith(".yaml"):
        _record_validated(
            covered,
            strict_yaml_loads(text),
            "codex/openai-skill-metadata.derived.schema.json",
            rel,
        )


def _record_other_agent_artifact_schema(
    art: CompiledArtifact, text: str, rel: str, covered: set[str]
) -> None:
    if art.target is HarnessId.COPILOT:
        if rel.endswith("plugin.json"):
            _record_validated(
                covered, json.loads(text), "copilot/plugin-manifest.derived.schema.json", rel
            )
        elif rel.endswith(".agent.md"):
            fm, _ = _parse_frontmatter(text)
            _record_validated(covered, fm, "copilot/agent-frontmatter.derived.schema.json", rel)
        return
    if art.target is HarnessId.CODEX:
        _record_codex_artifact_schema(text, rel, covered)
        return
    if art.target is HarnessId.KIMI and rel.endswith(".md"):
        fm, _ = _parse_frontmatter(text)
        _record_validated(covered, fm, "kimi/agent-frontmatter.derived.schema.json", rel)
    elif art.target is HarnessId.CAO:
        fm, _ = _parse_frontmatter(text)
        _record_validated(covered, fm, "cao/agent_profile.schema.json", rel)


def _validate_v21_agents_for_coverage(tmp_path: Path, covered: set[str]) -> None:
    _seed_plugin_manifests(tmp_path, "v21-full-agents")
    spec = (
        agent("full-scout", "Full-coverage agent exercising every agent schema.")
        .with_capabilities((FileRead(kind="file_read"), FileSearch(kind="file_search")))
        .with_markdown("# full-scout\n\nInspect workspace safely.")
        .with_claude(ClaudePluginConfig(scope="plugin", model="sonnet"))
        .with_antigravity(AntigravityTargetConfig(scope="plugin", model="inherit"))
        .with_copilot(
            CopilotTargetConfig(
                scope="project",
                model="gpt-5",
                **{
                    "mcp-servers": pmap_from(
                        {
                            RawKebabSlug("qmd"): StreamableHttpMcpServer(
                                transport="http", url="http://127.0.0.1:8181/mcp"
                            )
                        }
                    )
                },
            )
        )
        .with_codex(
            CodexTargetConfig(
                scope="project",
                mcp_servers=pmap_from(
                    {
                        RawKebabSlug("qmd"): StreamableHttpMcpServer(
                            transport="http", url="http://127.0.0.1:8181/mcp"
                        )
                    }
                ),
                emit_skill_sidecar=True,
                skill_sidecar=OpenAiSkillSidecar(
                    display_name="Full Scout",
                    short_description="Schema coverage sidecar",
                    allow_implicit_invocation=True,
                ),
            )
        )
        .with_kimi(KimiTargetConfig(emit_standalone_md=True))
        .with_cao(CaoProfileConfig(provider="claude_code", role="reviewer"))
        .with_targets(*ACTIVE_AGENT_TARGETS)
    )
    bundle = agent_bundle("v21-full-agents", spec)
    fs = DirFdFilesystemAdapter()
    root = fs.open_root(tmp_path, writable=True)
    try:
        snaps = read_manifest_snapshots(root, fs, bundle)
        res = compile_bundle(
            bundle, sync_manifests=True, trust=_TEST_TRUST, existing_snapshots=snaps
        )
    finally:
        fs.close_root(root)

    for art in res.artifacts:
        _record_agent_artifact_schema(art, covered)


def _validate_v21_mcp_for_coverage(tmp_path: Path, covered: set[str]) -> None:
    from artagon_agent_gen.domain.config.scope import ProjectScope, UserScope
    from artagon_agent_gen.domain.mcp.policy import (
        ActiveMcpServerKey,
        McpPolicyPreset,
        McpPolicySpec,
    )
    from artagon_agent_gen.domain.primitives import RawMcpCommandStr, RawMcpServerKey
    from artagon_agent_gen.shell.bootstrap import build_app_context
    from artagon_agent_gen.shell.loaders.mcp import load_tool_groups_catalog
    from artagon_agent_gen.shell.mcp.pipeline import print_mcp_permissions, sync_mcp

    from ._support.fakes.env_git import FrozenEnvFake, StaticGitFake

    catalog = load_tool_groups_catalog()
    servers: dict[ActiveMcpServerKey, McpServerSpec] = {
        RawMcpServerKey("context7"): StreamableHttpMcpServer(
            transport="http", url="http://127.0.0.1:8090/servers/context7/mcp"
        ),
        RawMcpServerKey("local-tool"): StdioMcpServer(
            transport="stdio", command=RawMcpCommandStr("demo-mcp")
        ),
    }
    ctx = build_app_context(
        env=FrozenEnvFake(home=tmp_path),
        git=StaticGitFake(),
        trust_project_stdio_mcp=True,
    )
    proj_dir = tmp_path / "mcp-proj"
    proj_dir.mkdir(parents=True, exist_ok=True)
    proj_res = sync_mcp(
        target_root=proj_dir,
        scope=ProjectScope(kind="project"),
        servers=pmap_from(servers),
        policy=McpPolicySpec(),
        catalog=catalog,
        ctx=ctx,
        providers=(HarnessId.CLAUDE, HarnessId.CODEX, HarnessId.KIMI),
        render_permissions=False,
    )
    assert proj_res.report.error is None
    _record_validated(
        covered,
        json.loads((proj_dir / ".mcp.json").read_text(encoding="utf-8")),
        "claude/mcp-config.derived.schema.json",
        ".mcp.json",
    )
    _record_validated(
        covered,
        tomllib.loads((proj_dir / ".codex/config.toml").read_text(encoding="utf-8")),
        "codex/mcp-config-toml.derived.schema.json",
        ".codex/config.toml",
    )
    _record_validated(
        covered,
        json.loads((proj_dir / ".kimi-code/mcp.json").read_text(encoding="utf-8")),
        "kimi/mcp-config.derived.schema.json",
        ".kimi-code/mcp.json",
    )

    user_dir = tmp_path / "mcp-user"
    user_dir.mkdir(parents=True, exist_ok=True)
    user_res = sync_mcp(
        target_root=user_dir,
        scope=UserScope(kind="user"),
        servers=pmap_from(servers),
        policy=McpPolicySpec(),
        catalog=catalog,
        ctx=ctx,
        providers=(HarnessId.COPILOT,),
        render_permissions=False,
    )
    assert user_res.report.error is None
    copilot_doc = json.loads((user_dir / ".copilot/mcp-config.json").read_text(encoding="utf-8"))
    _record_validated(
        covered,
        copilot_doc,
        "copilot/mcp-config.derived.schema.json",
        ".copilot/mcp-config.json",
    )

    perms = print_mcp_permissions(
        policy=McpPolicySpec(preset=McpPolicyPreset.DEVELOPER),
        servers=("context7", "github"),
        catalog=catalog,
        trusted=True,
        providers=(HarnessId.KIMI,),
    )
    kimi_toml = tomllib.loads(perms.snippets[HarnessId.KIMI])
    _record_validated(
        covered,
        kimi_toml,
        "kimi/permission-rules.derived.schema.json",
        "kimi-permission-snippet",
    )


def _validate_v21_skills_for_coverage(covered: set[str]) -> None:
    from artagon_agent_gen.domain.primitives import RawSpecSkillName
    from artagon_agent_gen.domain.skills import (
        ClaudeSkillExtension,
        CopilotSkillExtension,
        KimiSkillExtension,
        OpenAiSkillInterface,
        OpenAiSkillPolicy,
        OpenAiSkillSidecar as SkillSidecar,
        SkillBundle,
        SkillFrontmatterSpec,
        SkillTemplate,
        SpdxSkillLicense,
    )
    from artagon_agent_gen.shell.skills.compiler import compile_skill_bundle

    skill = SkillTemplate(
        frontmatter=SkillFrontmatterSpec(
            name=RawSpecSkillName("coverage-skill"),
            description="Use when verifying 31/31 emitted skill schemas.",
            license=SpdxSkillLicense(kind="spdx", spdx_id="MIT"),
        ),
        body=MarkdownRoleBody(kind="markdown", markdown="# Coverage Skill\n\nFollow steps.\n"),
        sidecar=SkillSidecar(
            interface=OpenAiSkillInterface(
                display_name="Coverage Skill",
                short_description="Verifies sidecar schema",
            ),
            policy=OpenAiSkillPolicy(allow_implicit_invocation=True),
        ),
        claude_ext=ClaudeSkillExtension(model="claude-sonnet-4-6", effort="medium"),
        copilot_ext=CopilotSkillExtension(user_invocable=True, disable_model_invocation=False),
        kimi_ext=KimiSkillExtension(type="prompt", when_to_use="Use on coverage checks."),
        targets=(
            HarnessId.AGENT_SKILLS,
            HarnessId.CLAUDE,
            HarnessId.CODEX,
            HarnessId.COPILOT,
            HarnessId.KIMI,
        ),
    )
    res = compile_skill_bundle(
        SkillBundle(name=RawKebabSlug("coverage-skills"), skills=(skill,)),
        trust=_TEST_TRUST,
    )
    skill_schema_by_target: dict[HarnessId, str] = {
        HarnessId.AGENT_SKILLS: "antigravity/agent-skill-frontmatter.spec-derived.schema.json",
        HarnessId.CLAUDE: "claude/skill-frontmatter.derived.schema.json",
        HarnessId.CODEX: "codex/skill-frontmatter.derived.schema.json",
        HarnessId.COPILOT: "copilot/skill-frontmatter.derived.schema.json",
        HarnessId.KIMI: "kimi/skill-frontmatter.derived.schema.json",
    }
    for art in res.artifacts:
        rel = str(art.rel_path)
        if rel.endswith("SKILL.md") and art.target in skill_schema_by_target:
            fm, _ = _parse_frontmatter(art.content.decode("utf-8"))
            _record_validated(covered, fm, skill_schema_by_target[art.target], rel)
        elif rel.endswith("agents/openai.yaml"):
            _record_validated(
                covered,
                strict_yaml_loads(art.content.decode("utf-8")),
                "codex/openai-skill-metadata.derived.schema.json",
                rel,
            )


def _validate_v21_hooks_for_coverage(covered: set[str]) -> None:
    from artagon_agent_gen.domain.hooks.models import HookBundle
    from artagon_agent_gen.domain.primitives import RawMcpCommandStr
    from artagon_agent_gen.shell.hooks.compiler import compile_hook_bundle

    hook_bundle = HookBundle(
        name=RawKebabSlug("coverage-hooks"),
        description="Coverage hook bundle.",
        rules=(
            HookRule(
                event=CanonicalHookEvent(kind="canonical", event=CoreHookEvent.PRE_TOOL_USE),
                matcher="Bash",
                handler=CommandHook(kind="command", command=RawMcpCommandStr("scripts/guard.sh")),
                timeout_sec=10,
            ),
        ),
    )
    hook_res = compile_hook_bundle(
        hook_bundle,
        targets=(HarnessId.CLAUDE, HarnessId.CODEX, HarnessId.COPILOT),
        trust=_TEST_TRUST,
    )
    hook_schema_by_target: dict[HarnessId, str] = {
        HarnessId.CLAUDE: "claude/hooks.derived.schema.json",
        HarnessId.CODEX: "codex/hooks.derived.schema.json",
        HarnessId.COPILOT: "copilot/hooks.derived.schema.json",
    }
    for art in hook_res.artifacts:
        if art.target in hook_schema_by_target:
            _record_validated(
                covered,
                json.loads(art.content.decode("utf-8")),
                hook_schema_by_target[art.target],
                str(art.rel_path),
            )


def _validate_v21_plugins_commands_for_coverage(covered: set[str]) -> None:
    from artagon_agent_gen.domain.templates import (
        CodexPluginInterface,
        CommandTemplate,
        PluginAuthor,
        PluginBundle,
        PluginManifestSpec,
    )
    from artagon_agent_gen.shell.templates.compiler import compile_plugin_bundle

    plugin_bundle = PluginBundle(
        manifest=PluginManifestSpec(
            name=RawKebabSlug("coverage-plugin"),
            version="2.1.0",
            description="Coverage plugin bundle emitting all manifest schemas.",
            author=PluginAuthor(name="Artagon"),
            license="MIT",
            codex_interface=CodexPluginInterface(
                displayName="Coverage Plugin",
                shortDescription="Covers Codex plugin manifest schema.",
                category="Developer Tools",
            ),
        ),
        commands=(
            CommandTemplate(
                slug=RawKebabSlug("doctor"),
                description="Run health checks.",
                body=MarkdownRoleBody(kind="markdown", markdown="# doctor\n\nCheck status.\n"),
            ),
        ),
    )
    plugin_res = compile_plugin_bundle(
        plugin_bundle,
        command_targets=(HarnessId.CLAUDE, HarnessId.COPILOT),
        rule_targets=(),
        hook_targets=(),
        trust=_TEST_TRUST,
    )
    manifest_schemas: dict[str, str] = {
        ".claude-plugin/plugin.json": "claude/plugin-manifest.official-ref.schema.json",
        ".plugin/plugin.json": "copilot/plugin-manifest.derived.schema.json",
        ".copilot-plugin/plugin.json": "copilot/plugin-manifest.derived.schema.json",
        ".codex-plugin/plugin.json": "codex/plugin-manifest.derived.schema.json",
    }
    command_schemas: dict[HarnessId, str] = {
        HarnessId.CLAUDE: "claude/command-frontmatter.derived.schema.json",
        HarnessId.COPILOT: "copilot/command-frontmatter.derived.schema.json",
    }
    for art in plugin_res.artifacts:
        rel = str(art.rel_path)
        text = art.content.decode("utf-8")
        if rel in manifest_schemas:
            _record_validated(covered, json.loads(text), manifest_schemas[rel], rel)
        elif art.surface == "commands" and art.harness in command_schemas:
            fm, _ = _parse_frontmatter(text)
            _record_validated(covered, fm, command_schemas[art.harness], rel)


def test_all_31_vendored_schemas_covered_by_emitted_v21_artifacts_and_local_refs(
    tmp_path: Path,
) -> None:
    """Prove 31/31 vendored schemas are covered by real emitted v2.1 bytes (26) + local $refs (5)."""
    covered_emitted: set[str] = set()
    _validate_v21_agents_for_coverage(tmp_path / "agents", covered_emitted)
    _validate_v21_mcp_for_coverage(tmp_path / "mcp", covered_emitted)
    _validate_v21_skills_for_coverage(covered_emitted)
    _validate_v21_hooks_for_coverage(covered_emitted)
    _validate_v21_plugins_commands_for_coverage(covered_emitted)

    provenance = cast("dict[str, Any]", json.loads(PROVENANCE_PATH.read_text(encoding="utf-8")))
    entries = {
        str(item["vendored_path"]): item
        for item in cast("list[dict[str, Any]]", provenance["schemas"])
    }
    on_disk = {p.relative_to(SCHEMAS_DIR).as_posix() for p in SCHEMAS_DIR.rglob("*.schema.json")}
    assert len(on_disk) == 31
    assert set(entries) == on_disk

    ref_helpers: set[str] = set()
    for root_schema in sorted(covered_emitted):
        parent_dir = Path(root_schema).parent
        for raw_ref in cast("list[str]", entries[root_schema]["local_refs"]):
            resolved_ref = (parent_dir / raw_ref.removeprefix("./")).as_posix()
            if resolved_ref not in covered_emitted:
                ref_helpers.add(resolved_ref)

    assert len(covered_emitted) == 26, (
        f"Expected 26 root schemas validated on emitted bytes, got {len(covered_emitted)}: "
        f"missing={sorted(on_disk - covered_emitted - _EXPECTED_REF_HELPER_SCHEMAS)}"
    )
    assert ref_helpers == _EXPECTED_REF_HELPER_SCHEMAS
    assert len(ref_helpers) == 5
    assert covered_emitted.isdisjoint(ref_helpers)
    uncovered = on_disk - (covered_emitted | ref_helpers)
    assert uncovered == set(), f"Uncovered vendored schemas: {sorted(uncovered)}"
