"""Unit, schema-parity, trust-refusal, determinism, and Hypothesis tests for domain/templates."""

from __future__ import annotations

import copy
import inspect
import json
import os
import pickle
import pkgutil
import subprocess
import sys
import typing
from pathlib import Path
from types import UnionType
from typing import Annotated, Literal, Union, cast, get_args, get_origin, get_type_hints

import jsonschema
import pytest
from hypothesis import given, strategies as st
from pydantic import BaseModel, SecretStr, TypeAdapter, ValidationError

import artagon_agent_gen.domain.templates as domain_templates_pkg
from artagon_agent_gen.domain.agents.body import (
    MarkdownRoleBody,
    RoleBody,
    RoleSection,
    StructuredRoleBody,
    TemplateRoleBody,
)
from artagon_agent_gen.domain.collections import pmap_from
from artagon_agent_gen.domain.config.scope import ProjectScope
from artagon_agent_gen.domain.errors import DomainError, ExitCode, ReasonCode
from artagon_agent_gen.domain.harnesses.ids import HarnessId
from artagon_agent_gen.domain.harnesses.registry import HARNESS_REGISTRY
from artagon_agent_gen.domain.hooks.events import CanonicalHookEvent, CoreHookEvent
from artagon_agent_gen.domain.hooks.models import (
    CommandHook,
    HookBundle,
    HookRule,
    OperatorTrustContext,
)
from artagon_agent_gen.domain.hooks.trust import mint_operator_trust_context
from artagon_agent_gen.domain.mcp.servers import (
    McpServerSpec,
    StdioMcpServer,
    StreamableHttpMcpServer,
)
from artagon_agent_gen.domain.primitives import (
    RawEnvVarName,
    RawKebabSlug,
    RawMcpArgStr,
    RawMcpCommandStr,
    RawMcpHeaderName,
    RawMcpServerKey,
    RawSafeRelPath,
    RawSha256Hex,
)
from artagon_agent_gen.domain.security.secrets import EnvRefValue, LiteralSecretValue
from artagon_agent_gen.domain.templates import (
    ANTIGRAVITY_MAX_RULE_BYTES,
    DEFAULT_PLUGIN_MANIFEST_FORMATS,
    MANIFEST_FORMAT_PATHS,
    SEMVER_RE,
    AlwaysApplyRule,
    CodexPluginInterface,
    CommandBundle,
    CommandTemplate,
    DotSlashRelPath,
    GeminiExtensionSetting,
    GitHubMarketplaceSource,
    GlobScopedRule,
    LocalRelativeSource,
    ManualRule,
    MarketplacePluginEntry,
    MarketplaceSource,
    MarketplaceSpec,
    PluginAuthor,
    PluginBundle,
    PluginManifestFormat,
    PluginManifestSpec,
    RuleActivation,
    RuleBundle,
    RuleTemplate,
    SemVerStr,
    project_plugin_hooks,
    project_rule_for_harness,
    validate_command_for_harness,
)
from artagon_agent_gen.domain.validation_errors import public_validation_errors

TESTS_DIR = Path(__file__).resolve().parent
PACKAGE_ROOT = TESTS_DIR.parent
SCHEMAS_DIR = PACKAGE_ROOT / "src" / "artagon_agent_gen" / "data" / "schemas" / "providers"
UPSTREAM_DIR = TESTS_DIR / "fixtures" / "upstream"
CLAUDE_MARKETPLACE_PATH = UPSTREAM_DIR / "marketplaces" / "claude-marketplace.json"
CODEX_MARKETPLACE_PATH = UPSTREAM_DIR / "marketplaces" / "codex-marketplace.json"

_SHA_GOOD = RawSha256Hex("a" * 64)
_SHA_BAD = RawSha256Hex("b" * 64)
_FORBIDDEN_TRUST_TOKENS: tuple[str, ...] = (
    "allow_bundled_hooks",
    "trust_bundled_hooks",
    "trust_hooks",
    "trust_project_stdio",
    "allow_project_stdio",
    "auto_trust",
    "skip_trust",
    "bypass_trust",
)


def _sample_body(text: str = "Verify repository invariants cleanly.") -> MarkdownRoleBody:
    return MarkdownRoleBody(kind="markdown", markdown=text)


def _sample_hook_bundle(name: str = "lint-guard") -> HookBundle:
    return HookBundle(
        name=RawKebabSlug(name),
        description="Run static lint checks before tool execution.",
        rules=(
            HookRule(
                event=CanonicalHookEvent(kind="canonical", event=CoreHookEvent.PRE_TOOL_USE),
                matcher="Bash",
                handler=CommandHook(
                    kind="command",
                    command=RawMcpCommandStr("scripts/lint-check.sh"),
                    args=(RawMcpArgStr("--strict"),),
                ),
            ),
        ),
    )


def _sample_manifest(
    *,
    name: str = "demo-kit",
    version: str = "1.2.3",
    formats: tuple[PluginManifestFormat, ...] = DEFAULT_PLUGIN_MANIFEST_FORMATS,
    emit_gemini_extension: bool = False,
) -> PluginManifestSpec:
    return PluginManifestSpec(
        name=RawKebabSlug(name),
        version=version,
        description="Canonical demo plugin manifest.",
        author=PluginAuthor(
            name="Artagon",
            email="maintainers@artagon.invalid",
            url="https://artagon.invalid",
        ),
        license="MIT",
        homepage="https://artagon.invalid/demo-kit",
        repository="https://github.com/artagon/demo-kit",
        keywords=("tools", "alpha", "tools"),
        formats=formats,
        agents_paths=(RawSafeRelPath("agents/reviewer.md"),),
        skills_paths=(RawSafeRelPath("skills"),),
        commands_paths=(RawSafeRelPath("commands"),),
        rules_paths=(RawSafeRelPath("rules"),),
        hooks_path=RawSafeRelPath("claude/hooks.json"),
        mcp_servers=pmap_from(
            {
                RawMcpServerKey("qmd"): StreamableHttpMcpServer(
                    transport="http",
                    url="http://127.0.0.1:8181/mcp",
                    headers=pmap_from(
                        {
                            RawMcpHeaderName("X-Token"): EnvRefValue(
                                kind="env_ref",
                                env_var=RawEnvVarName("QMD_TOKEN"),
                            )
                        }
                    ),
                )
            }
        ),
        gemini_settings=(
            GeminiExtensionSetting(
                name="QMD Endpoint",
                description="Base URL for local QMD MCP server.",
                envVar=RawEnvVarName("QMD_ENDPOINT"),
                sensitive=False,
            ),
        ),
        codex_interface=CodexPluginInterface(
            displayName="Demo Kit",
            shortDescription="Portable demo plugin.",
            longDescription="Multi-harness plugin manifest generated from one canonical spec.",
            developerName="Artagon",
            category="Developer Tools",
            capabilities=("Interactive", "ReadOnly"),
            websiteURL="https://artagon.invalid/demo-kit",
            privacyPolicyURL="https://artagon.invalid/privacy",
            termsOfServiceURL="https://artagon.invalid/terms",
            defaultPrompt=("Run demo check",),
            brandColor="#1F6FEB",
            composerIcon="./assets/icon.png",
            logo="./assets/logo.svg",
            screenshots=("./assets/shot-1.png",),
        ),
        emit_gemini_extension=emit_gemini_extension,
    )


def _validate_against_schema_file(instance: object, rel_schema_path: str) -> None:
    doc = json.loads((SCHEMAS_DIR / rel_schema_path).read_text(encoding="utf-8"))
    jsonschema.Draft202012Validator.check_schema(doc)
    jsonschema.Draft202012Validator(doc).validate(instance)


# ---------------------------------------------------------------------------
# 1. SemVerStr & DotSlashRelPath Validation
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "valid_version",
    [
        "0.0.0",
        "0.1.0",
        "1.2.3",
        "10.20.30",
        "1.0.0-alpha",
        "1.0.0-alpha.1",
        "1.0.0-0.3.7",
        "1.0.0-0a",
        "1.0.0-00a",
        "1.0.0-x.7.z.92",
        "1.0.0-x-y-z.--",
        "1.0.0-alpha+001",
        "1.0.0+20130313144700",
        "1.0.0-beta+exp.sha.5114f85",
        "1.0.0+21AF26D3----117B344092BD",
    ],
)
def test_semver_str_accepts_valid_semver_2_0_0(valid_version: str) -> None:
    adapter: TypeAdapter[SemVerStr] = TypeAdapter(SemVerStr)
    assert adapter.validate_python(valid_version) == valid_version
    assert adapter.validate_json(json.dumps(valid_version)) == valid_version
    assert SEMVER_RE.match(valid_version) is not None


@pytest.mark.parametrize(
    "invalid_version",
    [
        "",
        "1",
        "1.0",
        "1.0.0.0",
        "v1.0.0",
        "01.0.0",
        "1.02.0",
        "1.0.03",
        "1.0.0-01",
        "1.0.0-alpha.01",
        "1.0.0-",
        "1.0.0+",
        "1.0.0-alpha..1",
        "1.0.0+a..b",
        "1.0.0-alpha_1",
        "1.0.0\n",
        " 1.0.0",
        "1.0.0 ",
        123,
        True,
        False,
        None,
    ],
)
def test_semver_str_rejects_invalid_values(invalid_version: object) -> None:
    adapter: TypeAdapter[SemVerStr] = TypeAdapter(SemVerStr)
    with pytest.raises(ValidationError):
        adapter.validate_python(invalid_version)
    if isinstance(invalid_version, str):
        assert SEMVER_RE.match(invalid_version) is None


def test_dot_slash_rel_path_validation() -> None:
    adapter: TypeAdapter[DotSlashRelPath] = TypeAdapter(DotSlashRelPath)
    assert adapter.validate_python("./assets/logo.png") == "./assets/logo.png"
    assert adapter.validate_python("./skills/demo") == "./skills/demo"

    for bad in (
        "assets/logo.png",
        "./",
        "./.",
        "./..",
        "./../escape.png",
        "./a/../b.png",
        "./a//b.png",
        "/abs/logo.png",
        "~/logo.png",
        "./logo.png\n",
        123,
    ):
        with pytest.raises(ValidationError):
            adapter.validate_python(bad)


# ---------------------------------------------------------------------------
# 2. CommandTemplate & CommandBundle
# ---------------------------------------------------------------------------


def test_command_template_and_bundle_round_trip_evolve_and_schema_parity() -> None:
    wire_cmd = CommandTemplate.model_validate(
        {
            "slug": "review-pr",
            "description": "Review a pull request safely.",
            "argument-hint": "<pr-number>",
            "allowed-tools": ["Read", "Grep"],
            "model": "sonnet",
            "disable-model-invocation": True,
            "agent": "code-reviewer",
            "tools": ["git-diff"],
            "body": {"kind": "markdown", "markdown": "Inspect diff and summarize findings."},
            "targets": ["claude", "agy", "copilot"],
        }
    )
    assert wire_cmd.targets == (HarnessId.CLAUDE, HarnessId.ANTIGRAVITY, HarnessId.COPILOT)
    assert wire_cmd.argument_hint == "<pr-number>"
    assert wire_cmd.allowed_tools == ("Read", "Grep")
    assert wire_cmd.disable_model_invocation is True

    # JSON round-trip and pickle/deepcopy
    bundle = CommandBundle(name=RawKebabSlug("review-kit"), commands=(wire_cmd,))
    assert bundle.schema_version == "command-gen/v1"
    round_tripped = CommandBundle.model_validate_json(bundle.model_dump_json())
    assert round_tripped == bundle
    assert hash(round_tripped) == hash(bundle)
    assert copy.deepcopy(bundle) == bundle
    assert pickle.loads(pickle.dumps(bundle)) == bundle  # noqa: S301

    # .evolve() preserves model_fields_set and revalidates
    evolved = wire_cmd.evolve(model="opus", disable_model_invocation=False)
    assert evolved.model == "opus"
    assert evolved.disable_model_invocation is False
    assert wire_cmd.model == "sonnet"
    assert "model" in evolved.model_fields_set

    # Alias-serialized frontmatter conforms to vendored Claude & Copilot command schemas
    fm = wire_cmd.model_dump(
        mode="json",
        by_alias=True,
        include={"description", "argument_hint", "allowed_tools", "disable_model_invocation"},
        exclude_none=True,
    )
    _validate_against_schema_file(fm, "claude/command-frontmatter.derived.schema.json")
    _validate_against_schema_file(fm, "copilot/command-frontmatter.derived.schema.json")

    # Harness validation helper: Claude clean, Antigravity warns, Codex fails closed
    assert validate_command_for_harness(wire_cmd, HARNESS_REGISTRY[HarnessId.CLAUDE]) == ()
    agy_warnings = validate_command_for_harness(wire_cmd, HARNESS_REGISTRY[HarnessId.ANTIGRAVITY])
    assert len(agy_warnings) == 2
    with pytest.raises(DomainError) as exc_info:
        validate_command_for_harness(wire_cmd, HARNESS_REGISTRY[HarnessId.CODEX])
    assert exc_info.value.exit_code is ExitCode.POLICY
    assert exc_info.value.reason_code is ReasonCode.POLICY_VIOLATION


def test_command_template_and_bundle_negative_validations() -> None:
    base = CommandTemplate(
        slug=RawKebabSlug("check-docs"),
        description="Verify documentation links.",
        body=_sample_body(),
    )
    # Duplicate targets (including alias collision)
    with pytest.raises(ValidationError):
        base.evolve(targets=("antigravity", "agy"))
    # Non-string / non-HarnessId target entry and non-sequence target
    with pytest.raises(ValidationError):
        CommandTemplate.model_validate(
            {
                "slug": "check-docs",
                "description": "Verify documentation links.",
                "body": {"kind": "markdown", "markdown": "Check links."},
                "targets": [123],
            }
        )
    with pytest.raises(ValidationError):
        CommandTemplate.model_validate(
            {
                "slug": "check-docs",
                "description": "Verify documentation links.",
                "body": {"kind": "markdown", "markdown": "Check links."},
                "targets": "claude",
            }
        )
    # Whitespace/duplicate tool tokens and whitespace model
    with pytest.raises(ValidationError):
        base.evolve(allowed_tools=("   ",))
    with pytest.raises(ValidationError):
        base.evolve(tools=("Read", "Read"))
    with pytest.raises(ValidationError):
        base.evolve(model="   ")
    with pytest.raises(ValidationError):
        base.evolve(model="sonnet\nopus")
    # Duplicate command slugs in CommandBundle
    with pytest.raises(ValidationError):
        CommandBundle(name=RawKebabSlug("dup-kit"), commands=(base, base))


# ---------------------------------------------------------------------------
# 3. RuleActivation, RuleTemplate, RuleBundle & 24 KiB Antigravity Budget
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "bad_activation",
    [
        pytest.param({}, id="empty-missing-kind"),
        pytest.param({"globs": ["src/**/*.py"]}, id="glob-missing-kind"),
        pytest.param({"kind": "on_demand"}, id="unknown-kind"),
    ],
)
def test_rule_activation_rejects_untagged_and_invalid_in_pydantic_and_json_schema(
    bad_activation: dict[str, object],
) -> None:
    adapter: TypeAdapter[RuleActivation] = TypeAdapter(RuleActivation)
    with pytest.raises(ValidationError):
        adapter.validate_python(bad_activation)

    schema = adapter.json_schema(mode="validation")
    jsonschema.Draft202012Validator.check_schema(schema)
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.Draft202012Validator(schema).validate(bad_activation)


def test_rule_template_antigravity_24kb_budget_and_projection() -> None:
    exact_ascii = "a" * ANTIGRAVITY_MAX_RULE_BYTES
    over_ascii = "a" * (ANTIGRAVITY_MAX_RULE_BYTES + 1)
    exact_utf8 = "é" * (ANTIGRAVITY_MAX_RULE_BYTES // 2)  # 12,000 chars = 24,000 UTF-8 bytes
    over_utf8 = "é" * ((ANTIGRAVITY_MAX_RULE_BYTES // 2) + 1)  # 12,001 chars = 24,002 bytes

    # Exact 24,000 UTF-8 bytes succeeds for Antigravity
    ok_rule = RuleTemplate(
        slug=RawKebabSlug("agy-limit"),
        description="Exact 24,000 byte rule.",
        activation=AlwaysApplyRule(kind="always"),
        body=_sample_body(exact_ascii),
        targets=(HarnessId.ANTIGRAVITY,),
    )
    ok_utf8_rule = ok_rule.evolve(body=_sample_body(exact_utf8))
    assert len(ok_utf8_rule.body.static_source_text().encode("utf-8")) == 24_000

    # 24,001 ASCII bytes and 24,002 multi-byte UTF-8 bytes rejected on Antigravity & IDE
    with pytest.raises(ValidationError):
        RuleTemplate(
            slug=RawKebabSlug("agy-over"),
            description="Oversized ASCII rule.",
            activation=ManualRule(kind="manual"),
            body=_sample_body(over_ascii),
            targets=(HarnessId.ANTIGRAVITY,),
        )
    with pytest.raises(ValidationError):
        RuleTemplate(
            slug=RawKebabSlug("agy-utf8-over"),
            description="Oversized multi-byte UTF-8 rule.",
            activation=AlwaysApplyRule(kind="always"),
            body=_sample_body(over_utf8),
            targets=(HarnessId.ANTIGRAVITY_IDE,),
        )
    with pytest.raises(ValidationError):
        RuleTemplate(
            slug=RawKebabSlug("agy-structured-over"),
            description="Oversized structured rule.",
            activation=AlwaysApplyRule(kind="always"),
            body=StructuredRoleBody(
                kind="structured",
                title="Long Rule",
                sections=(RoleSection(heading="Body", content=over_ascii),),
            ),
            targets=("agy",),
        )

    # Claude-only rule allows > 24,000 bytes, but projecting onto Antigravity fails closed
    big_claude_rule = RuleTemplate(
        slug=RawKebabSlug("claude-big"),
        description="Large Claude-only rule.",
        activation=GlobScopedRule(kind="glob", globs=("src/**/*.py",)),
        body=_sample_body(over_ascii),
        targets=(HarnessId.CLAUDE,),
    )
    proj_claude = project_rule_for_harness(big_claude_rule, HARNESS_REGISTRY[HarnessId.CLAUDE])
    assert proj_claude.byte_length == 24_001
    assert proj_claude.warnings == ()

    with pytest.raises(DomainError) as agy_err:
        project_rule_for_harness(big_claude_rule, HARNESS_REGISTRY[HarnessId.ANTIGRAVITY])
    assert agy_err.value.exit_code is ExitCode.POLICY
    assert agy_err.value.reason_code is ReasonCode.POLICY_VIOLATION

    # TemplateRoleBody bypasses static check at build, enforced at projection with rendered_text
    tmpl_rule = RuleTemplate(
        slug=RawKebabSlug("tmpl-rule"),
        description="Templated Antigravity rule.",
        activation=GlobScopedRule(kind="glob", globs=("src/**/*.py",)),
        body=TemplateRoleBody(kind="template", template="{{ content }}"),
        targets=(HarnessId.ANTIGRAVITY,),
    )
    proj_ok = project_rule_for_harness(
        tmpl_rule,
        HARNESS_REGISTRY[HarnessId.ANTIGRAVITY],
        rendered_text=exact_utf8,
    )
    assert proj_ok.byte_length == 24_000
    assert proj_ok.max_file_bytes == 24_000
    assert len(proj_ok.warnings) == 1  # Antigravity does not natively support path scoping

    with pytest.raises(DomainError) as tmpl_err:
        project_rule_for_harness(
            tmpl_rule,
            HARNESS_REGISTRY[HarnessId.ANTIGRAVITY],
            rendered_text=over_utf8,
        )
    assert tmpl_err.value.exit_code is ExitCode.POLICY

    # Unsupported rule harness (NTM) fails closed
    with pytest.raises(DomainError) as ntm_err:
        project_rule_for_harness(ok_rule, HARNESS_REGISTRY[HarnessId.NTM])
    assert ntm_err.value.exit_code is ExitCode.POLICY


def test_rule_bundle_validation_and_round_trip() -> None:
    r1 = RuleTemplate(
        slug=RawKebabSlug("py-style"),
        description="Python style constraints.",
        activation=GlobScopedRule(kind="glob", globs=("src/**/*.py", "tests/**/*.py")),
        body=_sample_body("Keep modules under 300 lines."),
        targets=(HarnessId.CLAUDE, HarnessId.CURSOR),
    )
    r2 = RuleTemplate(
        slug=RawKebabSlug("always-safe"),
        description="Always-applied safety rules.",
        activation=AlwaysApplyRule(kind="always"),
        body=_sample_body("Never commit secrets."),
    )
    bundle = RuleBundle(name=RawKebabSlug("repo-rules"), rules=(r1, r2))
    assert bundle.schema_version == "rule-gen/v1"
    assert RuleBundle.model_validate_json(bundle.model_dump_json()) == bundle

    with pytest.raises(ValidationError):
        GlobScopedRule(kind="glob", globs=())
    with pytest.raises(ValidationError):
        GlobScopedRule(kind="glob", globs=("src/*.py", "src/*.py"))
    with pytest.raises(ValidationError):
        GlobScopedRule(kind="glob", globs=("src/*.py\nrm -rf /",))
    with pytest.raises(ValidationError):
        RuleBundle(name=RawKebabSlug("dup-rules"), rules=(r1, r1))


# ---------------------------------------------------------------------------
# 4. PluginManifestSpec, 8 Formats, Gemini Opt-In & Codex Interface Schema
# ---------------------------------------------------------------------------


def test_plugin_manifest_spec_8_formats_gemini_opt_in_and_schema_parity() -> None:
    assert len(PluginManifestFormat) == 8
    assert set(MANIFEST_FORMAT_PATHS) == set(PluginManifestFormat)
    assert len(DEFAULT_PLUGIN_MANIFEST_FORMATS) == 7
    assert PluginManifestFormat.GEMINI_EXTENSION not in DEFAULT_PLUGIN_MANIFEST_FORMATS

    minimal = PluginManifestSpec(
        name=RawKebabSlug("minimal-kit"),
        version="0.1.0",
        description="Minimal default manifest.",
    )
    assert dict(minimal.mcp_servers) == {}
    assert minimal.emit_gemini_extension is False
    assert minimal.resolved_formats() == DEFAULT_PLUGIN_MANIFEST_FORMATS

    manifest = _sample_manifest()
    assert manifest.emit_gemini_extension is False
    assert manifest.keywords == ("alpha", "tools")
    assert manifest.resolved_formats() == DEFAULT_PLUGIN_MANIFEST_FORMATS

    # Opt-in Gemini extension
    with_gemini = manifest.evolve(emit_gemini_extension=True)
    assert PluginManifestFormat.GEMINI_EXTENSION in with_gemini.resolved_formats()
    assert len(with_gemini.resolved_formats()) == 8

    explicit_gemini = manifest.evolve(
        formats=(*DEFAULT_PLUGIN_MANIFEST_FORMATS, PluginManifestFormat.GEMINI_EXTENSION),
        emit_gemini_extension=True,
    )
    assert explicit_gemini.resolved_formats() == explicit_gemini.formats

    # Smuggling GEMINI_EXTENSION into formats while emit_gemini_extension=False fails closed
    with pytest.raises(ValidationError):
        manifest.evolve(
            formats=(PluginManifestFormat.CLAUDE, PluginManifestFormat.GEMINI_EXTENSION),
            emit_gemini_extension=False,
        )

    # Round-trip JSON + equality + hash
    reloaded = PluginManifestSpec.model_validate_json(manifest.model_dump_json())
    assert reloaded == manifest
    assert hash(reloaded) == hash(manifest)

    # Validate CodexPluginInterface wire projection against REAL codex plugin-manifest schema
    assert manifest.codex_interface is not None
    codex_interface_wire = manifest.codex_interface.model_dump(
        mode="json",
        by_alias=True,
        exclude_none=True,
    )
    codex_manifest_doc = {
        "name": str(manifest.name),
        "version": manifest.version,
        "description": manifest.description,
        "author": manifest.author.model_dump(mode="json", exclude_none=True)
        if manifest.author
        else None,
        "homepage": manifest.homepage,
        "repository": manifest.repository,
        "license": manifest.license,
        "keywords": list(manifest.keywords),
        "skills": "./skills/",
        "interface": codex_interface_wire,
    }
    _validate_against_schema_file(codex_manifest_doc, "codex/plugin-manifest.derived.schema.json")

    claude_manifest_doc = {
        "name": str(manifest.name),
        "version": manifest.version,
        "description": manifest.description,
        "author": manifest.author.model_dump(mode="json", exclude_none=True)
        if manifest.author
        else None,
        "homepage": manifest.homepage,
        "repository": manifest.repository,
        "license": manifest.license,
        "keywords": list(manifest.keywords),
        "skills": "./skills/",
        "agents": ["./agents/reviewer.md"],
        "commands": "./commands/",
        "hooks": "./claude/hooks.json",
    }
    _validate_against_schema_file(
        claude_manifest_doc,
        "claude/plugin-manifest.official-ref.schema.json",
    )

    copilot_manifest_doc = {
        "name": str(manifest.name),
        "version": manifest.version,
        "description": manifest.description,
        "author": manifest.author.model_dump(mode="json", exclude_none=True)
        if manifest.author
        else None,
        "homepage": manifest.homepage,
        "repository": manifest.repository,
        "license": manifest.license,
        "keywords": list(manifest.keywords),
        "skills": "./skills/",
        "agents": "./com.github.copilot/agents/",
        "commands": "./commands/",
    }
    _validate_against_schema_file(
        copilot_manifest_doc,
        "copilot/plugin-manifest.derived.schema.json",
    )


def test_plugin_manifest_spec_rejects_secrets_and_duplicates() -> None:
    manifest = _sample_manifest()

    # LiteralSecretValue forbidden in BOTH stdio env and HTTP headers
    with pytest.raises(ValidationError):
        manifest.evolve(
            mcp_servers=pmap_from(
                {
                    RawMcpServerKey("srv"): StdioMcpServer(
                        transport="stdio",
                        command=RawMcpCommandStr("srv-bin"),
                        env=pmap_from(
                            {
                                RawEnvVarName("API_KEY"): LiteralSecretValue(
                                    kind="literal_secret",
                                    value=SecretStr("top-secret-canary"),
                                )
                            }
                        ),
                    )
                }
            )
        )
    with pytest.raises(ValidationError):
        manifest.evolve(
            mcp_servers=pmap_from(
                {
                    RawMcpServerKey("srv"): StreamableHttpMcpServer(
                        transport="http",
                        url="https://mcp.artagon.invalid/v1",
                        headers=pmap_from(
                            {
                                RawMcpHeaderName("X-Api-Key"): LiteralSecretValue(
                                    kind="literal_secret",
                                    value=SecretStr("top-secret-canary"),
                                )
                            }
                        ),
                    )
                }
            )
        )

    # Duplicate formats, component paths, Gemini env vars, Codex interface lists, invalid keywords
    with pytest.raises(ValidationError):
        manifest.evolve(formats=(PluginManifestFormat.CLAUDE, PluginManifestFormat.CLAUDE))
    with pytest.raises(ValidationError):
        manifest.evolve(skills_paths=(RawSafeRelPath("skills"), RawSafeRelPath("skills")))
    with pytest.raises(ValidationError):
        manifest.evolve(
            gemini_settings=(
                GeminiExtensionSetting(
                    name="A",
                    description="First",
                    envVar=RawEnvVarName("DUP_ENV"),
                ),
                GeminiExtensionSetting(
                    name="B",
                    description="Second",
                    envVar=RawEnvVarName("DUP_ENV"),
                ),
            )
        )
    with pytest.raises(ValidationError):
        manifest.evolve(keywords=("",))
    with pytest.raises(ValidationError):
        CodexPluginInterface(capabilities=("Interactive", "Interactive"))
    with pytest.raises(ValidationError):
        CodexPluginInterface(screenshots=("./assets/a.png", "./assets/a.png"))


# ---------------------------------------------------------------------------
# 5. MarketplaceSource, MarketplacePluginEntry & MarketplaceSpec
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "bad_source",
    [
        pytest.param({"path": "plugins/demo"}, id="local-missing-kind"),
        pytest.param({"owner": "artagon", "repo": "demo"}, id="github-missing-kind"),
        pytest.param({"kind": "git", "url": "https://example.com"}, id="unknown-kind"),
    ],
)
def test_marketplace_source_rejects_untagged_in_pydantic_and_json_schema(
    bad_source: dict[str, object],
) -> None:
    adapter: TypeAdapter[MarketplaceSource] = TypeAdapter(MarketplaceSource)
    with pytest.raises(ValidationError):
        adapter.validate_python(bad_source)

    schema = adapter.json_schema(mode="validation")
    jsonschema.Draft202012Validator.check_schema(schema)
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.Draft202012Validator(schema).validate(bad_source)


def test_marketplace_local_containment_github_refs_and_repo_parity() -> None:
    local_dot = LocalRelativeSource.model_validate(
        {"kind": "local", "path": "./plugins/artagon-qmd"}
    )
    local_bare = LocalRelativeSource(kind="local", path=RawSafeRelPath("plugins/artagon-qmd"))
    assert local_dot == local_bare
    assert local_dot.dot_slash_path == "./plugins/artagon-qmd"

    for bad_path in (
        "./",
        "./.",
        "./..",
        "./../outside",
        "././plugins/demo",
        "../outside",
        "/etc/passwd",
        "~/plugins/demo",
        "plugins//demo",
        "file:///etc/passwd",
        "C:/plugins/demo",
        123,
    ):
        with pytest.raises(ValidationError):
            LocalRelativeSource.model_validate({"kind": "local", "path": bad_path})

    gh_ok = GitHubMarketplaceSource(
        kind="github",
        owner=RawKebabSlug("artagon"),
        repo=RawKebabSlug("artagon-scripts"),
        git_ref="release/v2.1.0",
    )
    assert gh_ok.git_ref == "release/v2.1.0"
    assert (
        GitHubMarketplaceSource(
            kind="github",
            owner=RawKebabSlug("artagon"),
            repo=RawKebabSlug("demo"),
        ).git_ref
        is None
    )

    for bad_ref in (
        "",
        "   ",
        "--upload-pack=evil",
        "../main",
        "main//foo",
        "main/",
        "refs/heads/main.lock",
        "main\nnext",
        "main branch",
    ):
        with pytest.raises(ValidationError):
            GitHubMarketplaceSource(
                kind="github",
                owner=RawKebabSlug("artagon"),
                repo=RawKebabSlug("demo"),
                git_ref=bad_ref,
            )

    spec = MarketplaceSpec.model_validate(
        {
            "name": "artagon-scripts-local",
            "owner": {"name": "Artagon"},
            "displayName": "Artagon Scripts Local",
            "plugin_root": "./plugins",
            "plugins": [
                {
                    "name": "artagon-qmd",
                    "source": {"kind": "local", "path": "./plugins/artagon-qmd"},
                    "description": "Local Markdown hybrid search.",
                    "version": "1.0.0",
                    "category": "Developer Tools",
                    "installation_policy": "AVAILABLE",
                    "authentication_policy": "ON_INSTALL",
                },
                {
                    "name": "remote-kit",
                    "source": {
                        "kind": "github",
                        "owner": "artagon",
                        "repo": "remote-kit",
                        "git_ref": "main",
                    },
                    "installation_policy": "INSTALLED_BY_DEFAULT",
                    "authentication_policy": "NONE",
                },
            ],
        }
    )
    assert spec.plugin_root == RawSafeRelPath("plugins")
    assert MarketplaceSpec.model_validate_json(spec.model_dump_json()) == spec

    # Duplicate plugin names rejected
    with pytest.raises(ValidationError):
        spec.evolve(plugins=(spec.plugins[0], spec.plugins[0]))

    # Parity check against real repository marketplace manifests
    claude_raw = json.loads(CLAUDE_MARKETPLACE_PATH.read_text(encoding="utf-8"))
    codex_raw = json.loads(CODEX_MARKETPLACE_PATH.read_text(encoding="utf-8"))
    claude_entries = tuple(
        MarketplacePluginEntry.model_validate(
            {
                "name": item["name"],
                "source": {"kind": "local", "path": item["source"]},
                "description": item.get("description"),
                "category": item.get("category"),
            }
        )
        for item in claude_raw["plugins"]
    )
    codex_entries = tuple(
        MarketplacePluginEntry.model_validate(
            {
                "name": item["name"],
                "source": {"kind": "local", "path": item["source"]["path"]},
                "description": item.get("description"),
                "category": item.get("category"),
                "installation_policy": item["policy"]["installation"],
                "authentication_policy": item["policy"]["authentication"],
            }
        )
        for item in codex_raw["plugins"]
    )
    claude_mkt = MarketplaceSpec(
        name=RawKebabSlug(claude_raw["name"]),
        owner=PluginAuthor.model_validate(claude_raw["owner"]),
        description=claude_raw.get("description"),
        plugins=claude_entries,
    )
    codex_mkt = MarketplaceSpec(
        name=RawKebabSlug(codex_raw["name"]),
        owner=PluginAuthor(name="Artagon"),
        displayName=codex_raw["interface"]["displayName"],
        plugins=codex_entries,
    )
    assert len(claude_mkt.plugins) >= 1
    assert len(codex_mkt.plugins) >= 1


# ---------------------------------------------------------------------------
# 6. PluginBundle, Trust-Flag Refusal, Introspection & Hook Projection Gate
# ---------------------------------------------------------------------------


def test_plugin_bundle_refuses_trust_flags_and_enforces_operator_hook_gate() -> None:
    manifest = _sample_manifest()
    cmd = CommandTemplate(
        slug=RawKebabSlug("doctor"),
        description="Run diagnostics.",
        body=_sample_body("Verify installation."),
    )
    rule = RuleTemplate(
        slug=RawKebabSlug("style"),
        description="Style rule.",
        activation=AlwaysApplyRule(kind="always"),
        body=_sample_body("Keep files concise."),
    )
    hook = _sample_hook_bundle()
    bundle = PluginBundle(
        manifest=manifest,
        commands=(cmd,),
        rules=(rule,),
        hooks=(hook,),
    )
    assert bundle.schema_version == "plugin-gen/v2"
    assert PluginBundle.model_validate_json(bundle.model_dump_json()) == bundle

    # Self-attested trust flags MUST be refused on BOTH PluginBundle and nested HookBundle
    base_payload = bundle.model_dump(mode="python")
    for token in _FORBIDDEN_TRUST_TOKENS:
        with pytest.raises(ValidationError):
            PluginBundle.model_validate({**base_payload, token: True})
        hook_payload = hook.model_dump(mode="python")
        with pytest.raises(ValidationError):
            PluginBundle.model_validate({**base_payload, "hooks": [{**hook_payload, token: True}]})

    # Empty hooks returns () even without operator trust
    hookless = bundle.evolve(hooks=())
    assert (
        project_plugin_hooks(
            hookless,
            profile=HARNESS_REGISTRY[HarnessId.CLAUDE],
            scope=ProjectScope(kind="project"),
            trust=OperatorTrustContext(),
        )
        == ()
    )

    # Non-empty hooks denied by default
    with pytest.raises(DomainError) as denied:
        project_plugin_hooks(
            bundle,
            profile=HARNESS_REGISTRY[HarnessId.CLAUDE],
            scope=ProjectScope(kind="project"),
            trust=OperatorTrustContext(),
        )
    assert denied.value.exit_code is ExitCode.TRUST_DENIED
    assert denied.value.reason_code is ReasonCode.HOOK_TRUST_REQUIRED

    # Authorized via CLI flag
    cli_projected = project_plugin_hooks(
        bundle,
        profile=HARNESS_REGISTRY[HarnessId.CLAUDE],
        scope=ProjectScope(kind="project"),
        trust=mint_operator_trust_context(trust_bundled_hooks=True),
    )
    assert len(cli_projected) == 1
    assert cli_projected[0].trust_decision.source == "cli_flag"

    # Authorized via pinned SHA-256 allowlist, rejected on mismatch
    allow_ctx = mint_operator_trust_context(
        hook_allowlist=pmap_from({RawKebabSlug("lint-guard"): _SHA_GOOD})
    )
    allow_projected = project_plugin_hooks(
        bundle,
        bundle_digests=pmap_from({RawKebabSlug("lint-guard"): _SHA_GOOD}),
        profile=HARNESS_REGISTRY[HarnessId.CLAUDE],
        scope=ProjectScope(kind="project"),
        trust=allow_ctx,
    )
    assert allow_projected[0].trust_decision.source == "allowlist"

    with pytest.raises(DomainError) as bad_digest:
        project_plugin_hooks(
            bundle,
            bundle_digests=pmap_from({RawKebabSlug("lint-guard"): _SHA_BAD}),
            profile=HARNESS_REGISTRY[HarnessId.CLAUDE],
            scope=ProjectScope(kind="project"),
            trust=allow_ctx,
        )
    assert bad_digest.value.exit_code is ExitCode.TRUST_DENIED

    # Portable AGENT_SKILLS unconditionally forbids hooks even with trust_bundled_hooks=True
    with pytest.raises(DomainError) as portable_err:
        project_plugin_hooks(
            bundle,
            profile=HARNESS_REGISTRY[HarnessId.AGENT_SKILLS],
            scope=ProjectScope(kind="project"),
            trust=mint_operator_trust_context(trust_bundled_hooks=True),
        )
    assert portable_err.value.exit_code is ExitCode.POLICY
    assert portable_err.value.reason_code is ReasonCode.PORTABLE_HOOKS_FORBIDDEN


def test_plugin_bundle_uniqueness_and_antigravity_rule_budget() -> None:
    manifest = _sample_manifest()
    cmd = CommandTemplate(slug=RawKebabSlug("cmd-a"), description="Cmd A.", body=_sample_body())
    rule = RuleTemplate(
        slug=RawKebabSlug("rule-a"),
        description="Rule A.",
        activation=AlwaysApplyRule(kind="always"),
        body=_sample_body(),
    )
    hook = _sample_hook_bundle("hook-a")

    with pytest.raises(ValidationError):
        PluginBundle(manifest=manifest, commands=(cmd, cmd))
    with pytest.raises(ValidationError):
        PluginBundle(manifest=manifest, rules=(rule, rule))
    with pytest.raises(ValidationError):
        PluginBundle(manifest=manifest, hooks=(hook, hook))

    # Bundle emitting Antigravity root rejects >24,000 byte bundle-wide static rule (targets=())
    big_untargeted_rule = RuleTemplate(
        slug=RawKebabSlug("big-rule"),
        description="Large bundle-wide rule.",
        activation=AlwaysApplyRule(kind="always"),
        body=_sample_body("x" * (ANTIGRAVITY_MAX_RULE_BYTES + 1)),
    )
    with pytest.raises(ValidationError):
        PluginBundle(manifest=manifest, rules=(big_untargeted_rule,))

    # Allowed when ANTIGRAVITY_ROOT is omitted, when rule targets Claude only, or for TemplateRoleBody
    claude_only_manifest = manifest.evolve(formats=(PluginManifestFormat.CLAUDE,))
    assert PluginBundle(manifest=claude_only_manifest, rules=(big_untargeted_rule,)).rules == (
        big_untargeted_rule,
    )
    big_claude_rule = big_untargeted_rule.evolve(targets=(HarnessId.CLAUDE,))
    assert PluginBundle(manifest=manifest, rules=(big_claude_rule,)).rules == (big_claude_rule,)
    tmpl_rule = RuleTemplate(
        slug=RawKebabSlug("tmpl-big"),
        description="Templated rule.",
        activation=ManualRule(kind="manual"),
        body=TemplateRoleBody(kind="template", template="x" * (ANTIGRAVITY_MAX_RULE_BYTES + 10)),
    )
    assert PluginBundle(manifest=manifest, rules=(tmpl_rule,)).rules == (tmpl_rule,)


def _collect_template_models() -> tuple[type[BaseModel], ...]:
    models: dict[str, type[BaseModel]] = {}
    for mod_info in pkgutil.walk_packages(
        domain_templates_pkg.__path__,
        prefix=f"{domain_templates_pkg.__name__}.",
    ):
        module = __import__(mod_info.name, fromlist=["*"])
        for _, obj in inspect.getmembers(module, inspect.isclass):
            if (
                issubclass(obj, BaseModel)
                and obj is not BaseModel
                and obj.__module__.startswith("artagon_agent_gen.domain.templates")
            ):
                models[f"{obj.__module__}.{obj.__qualname__}"] = obj
    return tuple(models[key] for key in sorted(models))


def _contains_mutable_or_frozenset_type(annotation: object) -> bool:
    if isinstance(annotation, typing.TypeAliasType):
        return _contains_mutable_or_frozenset_type(annotation.__value__)
    origin = get_origin(annotation)
    if origin in (list, dict, set, frozenset):
        return True
    if origin in (Annotated, Union, UnionType):
        return any(_contains_mutable_or_frozenset_type(arg) for arg in get_args(annotation))
    if origin is not None:
        return any(_contains_mutable_or_frozenset_type(arg) for arg in get_args(annotation))
    return annotation in (list, dict, set, frozenset)


def test_introspect_all_templates_models_for_zero_trust_flags_immutability_and_schemas() -> None:
    models = _collect_template_models()
    assert len(models) >= 12
    for model_cls in models:
        assert model_cls.model_config.get("frozen") is True
        assert model_cls.model_config.get("extra") == "forbid"
        hints = get_type_hints(model_cls, include_extras=True)
        for field_name, field_info in model_cls.model_fields.items():
            assert field_name not in _FORBIDDEN_TRUST_TOKENS
            assert field_info.alias not in _FORBIDDEN_TRUST_TOKENS
            assert not _contains_mutable_or_frozenset_type(hints[field_name]), (
                f"{model_cls.__name__}.{field_name} uses forbidden mutable/frozenset type"
            )
            if field_name == "kind" and get_origin(hints[field_name]) is Literal:
                assert field_info.is_required(), (
                    f"{model_cls.__name__}.kind must not have a default value"
                )
        adapter: TypeAdapter[object] = TypeAdapter(model_cls)
        jsonschema.Draft202012Validator.check_schema(adapter.json_schema(mode="validation"))
        jsonschema.Draft202012Validator.check_schema(adapter.json_schema(mode="serialization"))


# ---------------------------------------------------------------------------
# 7. PYTHONHASHSEED=1/2 Determinism & Public Validation Error Redaction
# ---------------------------------------------------------------------------


def test_templates_pythonhashseed_determinism_across_subprocesses() -> None:
    script = (
        "from artagon_agent_gen.domain.agents.body import MarkdownRoleBody\n"
        "from artagon_agent_gen.domain.collections import pmap_from\n"
        "from artagon_agent_gen.domain.hooks.events import CanonicalHookEvent, CoreHookEvent\n"
        "from artagon_agent_gen.domain.hooks.models import CommandHook, HookBundle, HookRule\n"
        "from artagon_agent_gen.domain.mcp.servers import StdioMcpServer, StreamableHttpMcpServer\n"
        "from artagon_agent_gen.domain.primitives import (\n"
        "    RawEnvVarName, RawKebabSlug, RawMcpCommandStr, RawMcpHeaderName,\n"
        "    RawMcpServerKey, RawSafeRelPath,\n"
        ")\n"
        "from artagon_agent_gen.domain.security.secrets import EnvRefValue\n"
        "from artagon_agent_gen.domain.templates import (\n"
        "    AlwaysApplyRule, CodexPluginInterface, CommandTemplate, GeminiExtensionSetting,\n"
        "    GitHubMarketplaceSource, GlobScopedRule, LocalRelativeSource,\n"
        "    MarketplacePluginEntry, MarketplaceSpec, PluginAuthor, PluginBundle,\n"
        "    PluginManifestSpec, RuleTemplate,\n"
        ")\n"
        "manifest = PluginManifestSpec(\n"
        "    name=RawKebabSlug('det-kit'),\n"
        "    version='2.1.0-rc.1+build.42',\n"
        "    description='Deterministic plugin bundle.',\n"
        "    author=PluginAuthor(name='Artagon'),\n"
        "    keywords=('zeta', 'alpha', 'mu', 'beta', 'alpha'),\n"
        "    mcp_servers=pmap_from({\n"
        "        RawMcpServerKey('z-srv'): StreamableHttpMcpServer(\n"
        "            transport='http',\n"
        "            url='https://z.artagon.invalid/mcp',\n"
        "            headers=pmap_from({\n"
        "                RawMcpHeaderName('X-Z'): EnvRefValue(kind='env_ref', env_var=RawEnvVarName('Z_TOK')),\n"
        "                RawMcpHeaderName('X-A'): EnvRefValue(kind='env_ref', env_var=RawEnvVarName('A_TOK')),\n"
        "            }),\n"
        "        ),\n"
        "        RawMcpServerKey('a-srv'): StdioMcpServer(\n"
        "            transport='stdio',\n"
        "            command=RawMcpCommandStr('a-bin'),\n"
        "            env=pmap_from({\n"
        "                RawEnvVarName('B_VAR'): EnvRefValue(kind='env_ref', env_var=RawEnvVarName('B_VAR')),\n"
        "                RawEnvVarName('A_VAR'): EnvRefValue(kind='env_ref', env_var=RawEnvVarName('A_VAR')),\n"
        "            }),\n"
        "        ),\n"
        "    }),\n"
        "    gemini_settings=(\n"
        "        GeminiExtensionSetting(name='API', description='Endpoint', envVar=RawEnvVarName('API_URL')),\n"
        "    ),\n"
        "    codex_interface=CodexPluginInterface(displayName='Det Kit', logo='./assets/logo.png'),\n"
        ")\n"
        "bundle = PluginBundle(\n"
        "    manifest=manifest,\n"
        "    commands=(CommandTemplate(\n"
        "        slug=RawKebabSlug('check'),\n"
        "        description='Check workspace.',\n"
        "        body=MarkdownRoleBody(kind='markdown', markdown='Check everything.'),\n"
        "    ),),\n"
        "    rules=(\n"
        "        RuleTemplate(\n"
        "            slug=RawKebabSlug('always-rule'),\n"
        "            description='Always.',\n"
        "            activation=AlwaysApplyRule(kind='always'),\n"
        "            body=MarkdownRoleBody(kind='markdown', markdown='Rule body.'),\n"
        "        ),\n"
        "        RuleTemplate(\n"
        "            slug=RawKebabSlug('py-rule'),\n"
        "            description='Python.',\n"
        "            activation=GlobScopedRule(kind='glob', globs=('src/**/*.py',)),\n"
        "            body=MarkdownRoleBody(kind='markdown', markdown='Python rule body.'),\n"
        "        ),\n"
        "    ),\n"
        "    hooks=(HookBundle(\n"
        "        name=RawKebabSlug('guard'),\n"
        "        rules=(HookRule(\n"
        "            event=CanonicalHookEvent(kind='canonical', event=CoreHookEvent.PRE_TOOL_USE),\n"
        "            handler=CommandHook(kind='command', command=RawMcpCommandStr('guard.sh')),\n"
        "        ),),\n"
        "    ),),\n"
        "    marketplace=MarketplaceSpec(\n"
        "        name=RawKebabSlug('local-mkt'),\n"
        "        owner=PluginAuthor(name='Artagon'),\n"
        "        plugins=(\n"
        "            MarketplacePluginEntry(\n"
        "                name=RawKebabSlug('det-kit'),\n"
        "                source=LocalRelativeSource(kind='local', path=RawSafeRelPath('plugins/det-kit')),\n"
        "            ),\n"
        "            MarketplacePluginEntry(\n"
        "                name=RawKebabSlug('gh-kit'),\n"
        "                source=GitHubMarketplaceSource(kind='github', owner=RawKebabSlug('artagon'), repo=RawKebabSlug('gh-kit')),\n"
        "            ),\n"
        "        ),\n"
        "    ),\n"
        ")\n"
        "print(bundle.model_dump_json(by_alias=True))\n"
    )
    outputs: list[str] = []
    for seed in ("1", "2"):
        env = {**os.environ, "PYTHONHASHSEED": seed, "PYTHONPATH": str(PACKAGE_ROOT / "src")}
        proc = subprocess.run(
            [sys.executable, "-c", script],
            check=True,
            capture_output=True,
            text=True,
            env=env,
        )
        outputs.append(proc.stdout)
    assert outputs[0] == outputs[1]


def test_public_validation_errors_never_leak_canary_inputs_for_templates() -> None:
    canary = "CANARY_SECRET_TOKEN_998877"
    with pytest.raises(ValidationError) as exc_info:
        PluginBundle.model_validate(
            {
                "manifest": {
                    "name": "demo-kit",
                    "version": canary,
                    "description": "Demo.",
                    "mcp_servers": {
                        canary: {"transport": "http", "url": f"http://evil.invalid/{canary}"}
                    },
                },
                "allow_bundled_hooks": True,
            }
        )
    projected = public_validation_errors(exc_info.value, PluginBundle)
    serialized = json.dumps(projected)
    assert canary not in serialized
    assert "allow_bundled_hooks" not in serialized


# ---------------------------------------------------------------------------
# 8. Hypothesis @st.composite Generators & Property Tests
# ---------------------------------------------------------------------------

_SLUG_WORDS = (
    "alpha",
    "audit",
    "build",
    "check",
    "codex",
    "docs",
    "guard",
    "lint",
    "notes",
    "query",
    "review",
    "rules",
    "scope",
    "setup",
    "tools",
)


@st.composite
def kebab_slugs(draw: st.DrawFn) -> str:
    parts = draw(st.lists(st.sampled_from(_SLUG_WORDS), min_size=1, max_size=3))
    return "-".join(parts)


@st.composite
def semver_strings(draw: st.DrawFn) -> str:
    major = draw(st.integers(min_value=0, max_value=20))
    minor = draw(st.integers(min_value=0, max_value=50))
    patch = draw(st.integers(min_value=0, max_value=99))
    base = f"{major}.{minor}.{patch}"
    pre = draw(st.sampled_from((None, "alpha.1", "beta.0", "rc.2", "0a")))
    build = draw(st.sampled_from((None, "001", "sha.5114f85")))
    if pre is not None:
        base = f"{base}-{pre}"
    if build is not None:
        base = f"{base}+{build}"
    return base


@st.composite
def role_bodies(draw: st.DrawFn) -> RoleBody:
    variant = draw(st.sampled_from(("markdown", "structured", "template")))
    word = draw(st.sampled_from(_SLUG_WORDS))
    if variant == "markdown":
        return MarkdownRoleBody(kind="markdown", markdown=f"# {word}\n\nRun {word} checks.")
    if variant == "structured":
        return StructuredRoleBody(
            kind="structured",
            title=f"Title {word}",
            intro=f"Intro for {word}.",
            sections=(RoleSection(heading="Steps", level=2, content=f"Execute {word} cleanly."),),
        )
    return TemplateRoleBody(
        kind="template",
        template=f"Run {{{{ mode }}}} for {word}.",
        template_vars=pmap_from({"mode": "strict"}),
    )


@st.composite
def command_templates(draw: st.DrawFn) -> CommandTemplate:
    slug = RawKebabSlug(draw(kebab_slugs()))
    desc = f"Execute {slug} workflow."
    arg_hint = draw(st.sampled_from((None, "<target>", "[--strict]")))
    allowed = tuple(
        draw(st.lists(st.sampled_from(("Read", "Grep", "Glob", "Bash")), max_size=3, unique=True))
    )
    tools = tuple(draw(st.lists(st.sampled_from(("git", "rg", "uv")), max_size=2, unique=True)))
    model = draw(st.sampled_from((None, "sonnet", "opus", "inherit")))
    disable_model = draw(st.booleans())
    agent_slug = draw(st.one_of(st.none(), kebab_slugs().map(RawKebabSlug)))
    targets = tuple(draw(st.lists(st.sampled_from(tuple(HarnessId)), max_size=4, unique=True)))
    return CommandTemplate(
        slug=slug,
        description=desc,
        **{
            "argument-hint": arg_hint,
            "allowed-tools": allowed,
            "disable-model-invocation": disable_model,
        },
        model=model,
        agent=agent_slug,
        tools=tools,
        body=draw(role_bodies()),
        targets=targets,
    )


@st.composite
def rule_activations(draw: st.DrawFn) -> RuleActivation:
    kind = draw(st.sampled_from(("always", "glob", "manual")))
    if kind == "always":
        return AlwaysApplyRule(kind="always")
    if kind == "manual":
        return ManualRule(kind="manual")
    globs = tuple(
        draw(
            st.lists(
                st.sampled_from(("src/**/*.py", "tests/**/*.py", "docs/*.md", "*.toml")),
                min_size=1,
                max_size=3,
                unique=True,
            )
        )
    )
    return GlobScopedRule(kind="glob", globs=globs)


@st.composite
def rule_templates(draw: st.DrawFn) -> RuleTemplate:
    slug = RawKebabSlug(draw(kebab_slugs()))
    return RuleTemplate(
        slug=slug,
        description=f"Apply {slug} guardrails.",
        activation=draw(rule_activations()),
        body=draw(role_bodies()),
        targets=tuple(draw(st.lists(st.sampled_from(tuple(HarnessId)), max_size=4, unique=True))),
    )


@st.composite
def plugin_manifest_specs(draw: st.DrawFn) -> PluginManifestSpec:
    name = RawKebabSlug(draw(kebab_slugs()))
    emit_gemini = draw(st.booleans())
    base_pool = list(DEFAULT_PLUGIN_MANIFEST_FORMATS)
    if emit_gemini:
        base_pool.append(PluginManifestFormat.GEMINI_EXTENSION)
    formats = tuple(
        draw(st.lists(st.sampled_from(base_pool), max_size=len(base_pool), unique=True))
    )
    keywords = tuple(draw(st.lists(st.sampled_from(_SLUG_WORDS), max_size=5)))
    use_author = draw(st.booleans())
    author = (
        PluginAuthor(
            name="Artagon",
            email=draw(st.sampled_from((None, "team@artagon.invalid"))),
            url=draw(st.sampled_from((None, "https://artagon.invalid"))),
        )
        if use_author
        else None
    )
    use_mcp = draw(st.booleans())
    mcp_servers: dict[RawMcpServerKey, McpServerSpec] = {}
    if use_mcp:
        mcp_servers[RawMcpServerKey("qmd")] = StreamableHttpMcpServer(
            transport="http",
            url="http://127.0.0.1:8181/mcp",
            headers=pmap_from(
                {
                    RawMcpHeaderName("X-Key"): EnvRefValue(
                        kind="env_ref",
                        env_var=RawEnvVarName("QMD_KEY"),
                    )
                }
            ),
        )
    use_codex = draw(st.booleans())
    codex_iface = (
        CodexPluginInterface(
            displayName="Generated Plugin",
            shortDescription="Hypothesis generated interface.",
            category="Developer Tools",
            capabilities=("Interactive",),
            websiteURL="https://artagon.invalid",
            logo="./assets/logo.png",
            screenshots=("./assets/preview.png",),
        )
        if use_codex
        else None
    )
    return PluginManifestSpec(
        name=name,
        version=draw(semver_strings()),
        description=f"Manifest for {name}.",
        author=author,
        license=draw(st.sampled_from((None, "MIT", "Apache-2.0"))),
        homepage=draw(st.sampled_from((None, "https://artagon.invalid/docs"))),
        repository=draw(st.sampled_from((None, "https://github.com/artagon/repo"))),
        keywords=keywords,
        formats=formats,
        skills_paths=(RawSafeRelPath("skills"),),
        mcp_servers=pmap_from(mcp_servers),
        codex_interface=codex_iface,
        emit_gemini_extension=emit_gemini,
    )


@st.composite
def marketplace_specs(draw: st.DrawFn) -> MarketplaceSpec:
    names = draw(st.lists(kebab_slugs(), min_size=1, max_size=4, unique=True))
    entries: list[MarketplacePluginEntry] = []
    for name in names:
        is_local = draw(st.booleans())
        source: MarketplaceSource
        if is_local:
            prefix = "./" if draw(st.booleans()) else ""
            source = LocalRelativeSource.model_validate(
                {"kind": "local", "path": f"{prefix}plugins/{name}"}
            )
        else:
            source = GitHubMarketplaceSource(
                kind="github",
                owner=RawKebabSlug(draw(kebab_slugs())),
                repo=RawKebabSlug(name),
                git_ref=draw(st.sampled_from((None, "main", "v1.0.0", "release/v2"))),
            )
        entries.append(
            MarketplacePluginEntry(
                name=RawKebabSlug(name),
                source=source,
                description=draw(st.sampled_from((None, f"Plugin {name}."))),
                version=draw(st.one_of(st.none(), semver_strings())),
                category=draw(st.sampled_from((None, "Developer Tools", "Workflow"))),
                installation_policy=draw(
                    st.sampled_from(("AVAILABLE", "INSTALLED_BY_DEFAULT", "NOT_AVAILABLE"))
                ),
                authentication_policy=draw(st.sampled_from(("ON_INSTALL", "ON_USE", "NONE"))),
            )
        )
    return MarketplaceSpec(
        name=RawKebabSlug(draw(kebab_slugs())),
        owner=PluginAuthor(name="Artagon"),
        plugin_root=draw(st.sampled_from((None, RawSafeRelPath("plugins")))),
        plugins=tuple(entries),
    )


@given(cmd=command_templates())
def test_hypothesis_command_template_round_trip_and_evolve(cmd: CommandTemplate) -> None:
    dumped = cmd.model_dump_json(by_alias=True)
    assert CommandTemplate.model_validate_json(dumped) == cmd
    assert hash(CommandTemplate.model_validate_json(dumped)) == hash(cmd)
    evolved = cmd.evolve(description="Updated command description.")
    assert evolved.description == "Updated command description."
    assert evolved.slug == cmd.slug


@given(rule=rule_templates())
def test_hypothesis_rule_template_round_trip_and_antigravity_projection(
    rule: RuleTemplate,
) -> None:
    dumped = rule.model_dump_json()
    reloaded = RuleTemplate.model_validate_json(dumped)
    assert reloaded == rule
    assert hash(reloaded) == hash(rule)
    projected = project_rule_for_harness(rule, HARNESS_REGISTRY[HarnessId.ANTIGRAVITY])
    assert projected.byte_length <= ANTIGRAVITY_MAX_RULE_BYTES


@given(manifest=plugin_manifest_specs())
def test_hypothesis_plugin_manifest_spec_round_trip_and_codex_schema(
    manifest: PluginManifestSpec,
) -> None:
    dumped = manifest.model_dump_json(by_alias=True)
    reloaded = PluginManifestSpec.model_validate_json(dumped)
    assert reloaded == manifest
    assert hash(reloaded) == hash(manifest)
    assert reloaded.keywords == tuple(sorted(set(reloaded.keywords)))
    resolved = reloaded.resolved_formats()
    assert (PluginManifestFormat.GEMINI_EXTENSION in resolved) is reloaded.emit_gemini_extension
    if reloaded.codex_interface is not None:
        iface_wire = reloaded.codex_interface.model_dump(
            mode="json",
            by_alias=True,
            exclude_none=True,
        )
        _validate_against_schema_file(
            {"name": str(reloaded.name), "version": reloaded.version, "interface": iface_wire},
            "codex/plugin-manifest.derived.schema.json",
        )


@given(marketplace=marketplace_specs())
def test_hypothesis_marketplace_spec_round_trip_and_local_containment(
    marketplace: MarketplaceSpec,
) -> None:
    dumped = marketplace.model_dump_json(by_alias=True)
    reloaded = MarketplaceSpec.model_validate_json(dumped)
    assert reloaded == marketplace
    assert hash(reloaded) == hash(marketplace)
    for entry in reloaded.plugins:
        if isinstance(entry.source, LocalRelativeSource):
            assert entry.source.dot_slash_path.startswith("./")
            assert ".." not in entry.source.dot_slash_path.split("/")


@given(
    manifest=plugin_manifest_specs(),
    cmd=command_templates(),
    rule=rule_templates(),
    marketplace=marketplace_specs(),
)
def test_hypothesis_plugin_bundle_round_trip(
    manifest: PluginManifestSpec,
    cmd: CommandTemplate,
    rule: RuleTemplate,
    marketplace: MarketplaceSpec,
) -> None:
    bundle = PluginBundle(
        manifest=manifest,
        commands=(cmd,),
        rules=(rule,),
        hooks=(_sample_hook_bundle(),),
        marketplace=marketplace,
    )
    raw = bundle.model_dump_json(by_alias=True)
    reloaded = PluginBundle.model_validate_json(raw)
    assert reloaded == bundle
    assert hash(reloaded) == hash(bundle)
    assert cast("str", reloaded.schema_version) == "plugin-gen/v2"
