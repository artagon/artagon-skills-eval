"""Comprehensive shell, schema-validation, loader, drift, and CLI tests for hooks & templates."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tomllib
from collections.abc import Mapping
from pathlib import Path
from typing import Any, cast

import jsonschema
import pytest
from pydantic import SecretStr
from typer.testing import CliRunner

from artagon_agent_gen.cli.app import RootTrustFlags
from artagon_agent_gen.cli.commands.hooks import hooks_app
from artagon_agent_gen.cli.commands.plugins import plugins_app
from artagon_agent_gen.domain.agents.body import (
    MarkdownRoleBody,
    RoleSection,
    StructuredRoleBody,
    TemplateRoleBody,
)
from artagon_agent_gen.domain.collections import pmap_from
from artagon_agent_gen.domain.config.drift import DriftKind
from artagon_agent_gen.domain.config.scope import ProjectScope, UserScope
from artagon_agent_gen.domain.errors import DomainError, ExitCode, ReasonCode
from artagon_agent_gen.domain.harnesses.ids import HarnessId
from artagon_agent_gen.domain.hooks.events import (
    CanonicalHookEvent,
    ClaudeHookEvent,
    ClaudeNativeHookEvent,
    CopilotHookEvent,
    CopilotNativeHookEvent,
    CoreHookEvent,
)
from artagon_agent_gen.domain.hooks.models import (
    AgentHook,
    CommandHook,
    HookBundle,
    HookRule,
    HttpHook,
    PromptHook,
)
from artagon_agent_gen.domain.hooks.trust import mint_operator_trust_context
from artagon_agent_gen.domain.mcp.servers import (
    McpToolFilter,
    SseMcpServer,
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
from artagon_agent_gen.domain.security.secrets import EnvRefValue, LiteralSecretValue
from artagon_agent_gen.domain.templates.bundle import PluginBundle
from artagon_agent_gen.domain.templates.commands import CommandBundle, CommandTemplate
from artagon_agent_gen.domain.templates.marketplace import (
    GitHubMarketplaceSource,
    LocalRelativeSource,
    MarketplacePluginEntry,
    MarketplaceSpec,
)
from artagon_agent_gen.domain.templates.plugins import (
    DEFAULT_PLUGIN_MANIFEST_FORMATS,
    CodexPluginInterface,
    GeminiExtensionSetting,
    PluginAuthor,
    PluginManifestFormat,
    PluginManifestSpec,
)
from artagon_agent_gen.domain.templates.rules import (
    ANTIGRAVITY_MAX_RULE_BYTES,
    AlwaysApplyRule,
    GlobScopedRule,
    ManualRule,
    RuleBundle,
    RuleTemplate,
)
from artagon_agent_gen.shell.bootstrap import build_app_context
from artagon_agent_gen.shell.fs import DirFdFilesystemAdapter
from artagon_agent_gen.shell.hooks import (
    HookSchemaScope,
    check_hook_bundle,
    compile_hook_bundle,
    emit_hook_bundle_for_harness,
    emit_hook_bundles_for_harness,
    export_hook_schema,
    make_hook_artifact,
    render_hook_schema,
    write_hook_bundle,
)
from artagon_agent_gen.shell.hooks._cli_helpers import (
    parse_config_scope,
    parse_harness_targets_csv,
)
from artagon_agent_gen.shell.loaders.hooks_templates import (
    load_command_bundle,
    load_command_bundle_from_root,
    load_hook_bundle,
    load_hook_bundle_from_root,
    load_hook_bundle_with_sha256,
    load_plugin_bundle,
    load_plugin_bundle_from_root,
    load_plugin_bundle_with_sha256,
    load_rule_bundle,
    load_rule_bundle_from_root,
)
from artagon_agent_gen.shell.templates import (
    CLAUDE_MARKETPLACE_REL_PATH,
    CODEX_MARKETPLACE_REL_PATH,
    PluginSchemaScope,
    check_plugin_bundle,
    check_template_collisions,
    compile_command_bundle,
    compile_plugin_bundle,
    compile_rule_bundle,
    emit_command_for_harness,
    emit_marketplace_files,
    emit_plugin_manifests,
    emit_rule_for_harness,
    export_plugin_schema,
    make_template_artifact,
    render_plugin_schema,
    write_plugin_bundle,
)
from artagon_agent_gen.shims.parsing import split_frontmatter

TESTS_DIR = Path(__file__).resolve().parent
PACKAGE_ROOT = TESTS_DIR.parent
SCHEMAS_DIR = PACKAGE_ROOT / "src" / "artagon_agent_gen" / "data" / "schemas" / "providers"
ANSI_ESCAPE_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
TRUST_ALL = mint_operator_trust_context(trust_bundled_hooks=True, trust_project_stdio_mcp=True)


def _validate_vendored_schema(instance: object, rel_schema: str) -> None:
    schema_doc = json.loads((SCHEMAS_DIR / rel_schema).read_text(encoding="utf-8"))
    jsonschema.Draft202012Validator.check_schema(schema_doc)
    jsonschema.Draft202012Validator(schema_doc).validate(instance)


def _parse_yaml_fm(raw_bytes: bytes) -> tuple[dict[str, Any], str]:
    import yaml

    fm_text, body = split_frontmatter(raw_bytes.decode("utf-8"))
    parsed = yaml.safe_load(fm_text)
    assert isinstance(parsed, dict)
    return cast("dict[str, Any]", parsed), body


class _SimpleTemplatePort:
    def render(self, template: str, variables: Mapping[str, str]) -> str:
        out = template
        for key, val in variables.items():
            out = out.replace(f"{{{{ {key} }}}}", val)
        return out


def _portable_hook_bundle(
    name: str = "lint-guard",
    *,
    fail_closed: bool = False,
) -> HookBundle:
    return HookBundle(
        name=RawKebabSlug(name),
        description="Portable static lint hooks.",
        rules=(
            HookRule(
                event=CanonicalHookEvent(kind="canonical", event=CoreHookEvent.SESSION_START),
                handler=CommandHook(
                    kind="command",
                    command=RawMcpCommandStr("scripts/session-init.sh"),
                    cwd=RawSafeRelPath("scripts"),
                    env=pmap_from(
                        {
                            RawEnvVarName("HOOK_MODE"): EnvRefValue(
                                kind="env_ref", env_var=RawEnvVarName("HOOK_MODE")
                            )
                        }
                    ),
                ),
                timeout_sec=5,
            ),
            HookRule(
                event=CanonicalHookEvent(kind="canonical", event=CoreHookEvent.PRE_TOOL_USE),
                matcher="Bash",
                handler=CommandHook(
                    kind="command",
                    command=RawMcpCommandStr("scripts/lint-check.sh"),
                    args=(RawMcpArgStr("--strict"), RawMcpArgStr("--quiet")),
                    statusMessage="Running lint guard",
                    once=True,
                    **{"async": True},
                ),
                fail_closed=fail_closed,
                timeout_sec=15,
            ),
        ),
    )


def _sample_manifest(
    *,
    emit_gemini_extension: bool = False,
    formats: tuple[PluginManifestFormat, ...] = DEFAULT_PLUGIN_MANIFEST_FORMATS,
) -> PluginManifestSpec:
    return PluginManifestSpec(
        name=RawKebabSlug("demo-kit"),
        version="1.2.3",
        description="Multi-harness canonical demo plugin.",
        author=PluginAuthor(
            name="Artagon",
            email="team@artagon.invalid",
            url="https://artagon.invalid",
        ),
        license="MIT",
        homepage="https://artagon.invalid/demo-kit",
        repository="https://github.com/artagon/demo-kit",
        keywords=("tools", "alpha"),
        formats=formats,
        agents_paths=(RawSafeRelPath("claude/agents/reviewer.md"),),
        skills_paths=(RawSafeRelPath("skills"),),
        commands_paths=(RawSafeRelPath("claude/commands"),),
        rules_paths=(RawSafeRelPath("rules"),),
        hooks_path=RawSafeRelPath("claude/hooks.json"),
        mcp_servers=pmap_from(
            {
                RawMcpServerKey("local-cli"): StdioMcpServer(
                    transport="stdio",
                    command=RawMcpCommandStr("demo-mcp"),
                    args=(RawMcpArgStr("--stdio"),),
                    cwd=RawSafeRelPath("bin"),
                    env=pmap_from(
                        {
                            RawEnvVarName("DEMO_ENV"): EnvRefValue(
                                kind="env_ref", env_var=RawEnvVarName("DEMO_ENV")
                            )
                        }
                    ),
                ),
                RawMcpServerKey("qmd-http"): StreamableHttpMcpServer(
                    transport="http",
                    url="http://127.0.0.1:8181/mcp",
                    bearerTokenEnvVar=RawEnvVarName("QMD_BEARER"),
                    headers=pmap_from(
                        {
                            RawMcpHeaderName("X-Client"): EnvRefValue(
                                kind="env_ref", env_var=RawEnvVarName("QMD_CLIENT")
                            )
                        }
                    ),
                ),
                RawMcpServerKey("events-sse"): SseMcpServer(
                    transport="sse",
                    url="https://events.artagon.invalid/sse",
                ),
            }
        ),
        gemini_settings=(
            GeminiExtensionSetting(
                name="QMD Endpoint",
                description="Base URL for QMD HTTP MCP.",
                envVar=RawEnvVarName("QMD_ENDPOINT"),
                sensitive=False,
            ),
            GeminiExtensionSetting(
                name="QMD Token",
                description="Bearer token env var.",
                envVar=RawEnvVarName("QMD_BEARER"),
                sensitive=True,
            ),
        ),
        codex_interface=CodexPluginInterface(
            displayName="Demo Kit",
            shortDescription="Portable plugin.",
            longDescription="Full multi-harness plugin bundle.",
            developerName="Artagon",
            category="Developer Tools",
            capabilities=("Interactive", "ReadOnly"),
            websiteURL="https://artagon.invalid/demo-kit",
            privacyPolicyURL="https://artagon.invalid/privacy",
            termsOfServiceURL="https://artagon.invalid/terms",
            defaultPrompt=("Run demo diagnostics",),
            brandColor="#1F6FEB",
            composerIcon="./assets/icon.png",
            logo="./assets/logo.svg",
            screenshots=("./assets/shot-1.png",),
        ),
        emit_gemini_extension=emit_gemini_extension,
    )


def _sample_commands() -> tuple[CommandTemplate, ...]:
    return (
        CommandTemplate(
            slug=RawKebabSlug("doctor"),
            description="Run workspace health checks.",
            **{
                "argument-hint": "[--strict]",
                "allowed-tools": ("Read", "Bash"),
                "disable-model-invocation": True,
            },
            model="sonnet",
            agent=RawKebabSlug("auditor"),
            tools=("rg", "uv"),
            body=TemplateRoleBody(
                kind="template",
                template="# {{ slug }} ({{ target }})\n\nCheck mode={{ mode }} ({{ vars.mode }}).",
                template_vars=pmap_from({"mode": "strict"}),
            ),
        ),
        CommandTemplate(
            slug=RawKebabSlug("summary"),
            description="Summarize repository state.",
            body=StructuredRoleBody(
                kind="structured",
                title="Summary",
                intro="Inspect changes.",
                sections=(RoleSection(heading="Steps", level=2, content="Report findings."),),
            ),
        ),
    )


def _sample_rules() -> tuple[RuleTemplate, ...]:
    return (
        RuleTemplate(
            slug=RawKebabSlug("always-clean"),
            description="Keep changes minimal and verified.",
            activation=AlwaysApplyRule(kind="always"),
            body=MarkdownRoleBody(kind="markdown", markdown="Run focused checks before finish."),
        ),
        RuleTemplate(
            slug=RawKebabSlug("python-strict"),
            description="Enforce Python strict typing.",
            activation=GlobScopedRule(kind="glob", globs=("src/**/*.py", "tests/**/*.py")),
            body=MarkdownRoleBody(kind="markdown", markdown="Never add type ignore comments."),
        ),
        RuleTemplate(
            slug=RawKebabSlug("manual-audit"),
            description="Deep audit checklist.",
            activation=ManualRule(kind="manual"),
            body=MarkdownRoleBody(kind="markdown", markdown="Verify threat boundaries."),
        ),
    )


def _sample_marketplace() -> MarketplaceSpec:
    return MarketplaceSpec(
        name=RawKebabSlug("artagon-local"),
        owner=PluginAuthor(
            name="Artagon",
            email="team@artagon.invalid",
            url="https://artagon.invalid",
        ),
        description="Local Artagon plugin catalog.",
        displayName="Artagon Local",
        plugin_root=RawSafeRelPath("plugins"),
        plugins=(
            MarketplacePluginEntry(
                name=RawKebabSlug("demo-kit"),
                source=LocalRelativeSource(kind="local", path=RawSafeRelPath("plugins/demo-kit")),
                description="Demo plugin.",
                version="1.2.3",
                category="Developer Tools",
                installation_policy="AVAILABLE",
                authentication_policy="ON_INSTALL",
            ),
            MarketplacePluginEntry(
                name=RawKebabSlug("remote-kit"),
                source=GitHubMarketplaceSource(
                    kind="github",
                    owner=RawKebabSlug("artagon"),
                    repo=RawKebabSlug("remote-kit"),
                    git_ref="v1.0.0",
                ),
                installation_policy="INSTALLED_BY_DEFAULT",
                authentication_policy="NONE",
            ),
        ),
    )


def _sample_plugin_bundle(*, emit_gemini: bool = False, include_hooks: bool = True) -> PluginBundle:
    return PluginBundle(
        manifest=_sample_manifest(emit_gemini_extension=emit_gemini),
        commands=_sample_commands(),
        rules=_sample_rules(),
        hooks=(_portable_hook_bundle(),) if include_hooks else (),
        marketplace=_sample_marketplace(),
    )


# ---------------------------------------------------------------------------
# 1. Actual Emitted-Bytes Schema Validation (ALL 8 Vendored Schemas!)
# ---------------------------------------------------------------------------


def test_claude_hooks_emitted_bytes_validate_against_vendored_schema_and_exit2_shim() -> None:
    bundle = HookBundle(
        name=RawKebabSlug("claude-full"),
        description="Full Claude handler matrix.",
        rules=(
            HookRule(
                event=CanonicalHookEvent(kind="canonical", event=CoreHookEvent.PRE_TOOL_USE),
                matcher="Bash",
                handler=CommandHook(
                    kind="command",
                    command=RawMcpCommandStr("scripts/guard.sh"),
                    args=(RawMcpArgStr("--strict"),),
                    statusMessage="Guard command",
                ),
                fail_closed=True,
                timeout_sec=10,
            ),
            HookRule(
                event=ClaudeHookEvent(kind="claude", event=ClaudeNativeHookEvent.SETUP),
                handler=HttpHook(
                    kind="http",
                    url="https://hooks.artagon.invalid/setup",
                    headers=pmap_from(
                        {
                            RawMcpHeaderName("X-Auth"): EnvRefValue(
                                kind="env_ref", env_var=RawEnvVarName("HOOK_TOKEN")
                            )
                        }
                    ),
                    allowedEnvVars=(RawEnvVarName("HOOK_TOKEN"),),
                    statusMessage="Webhook setup",
                ),
                timeout_sec=5,
            ),
            HookRule(
                event=CanonicalHookEvent(kind="canonical", event=CoreHookEvent.STOP),
                handler=PromptHook(
                    kind="prompt",
                    prompt="Verify all checks passed.",
                    statusMessage="Prompt verification",
                ),
                timeout_sec=30,
            ),
            HookRule(
                event=CanonicalHookEvent(kind="canonical", event=CoreHookEvent.POST_TOOL_USE),
                matcher="Edit",
                handler=AgentHook(
                    kind="agent",
                    prompt="Review edited files.",
                    agent=RawAgentSlug("reviewer"),
                    statusMessage="Subagent review",
                ),
                timeout_sec=20,
            ),
        ),
    )
    art = emit_hook_bundle_for_harness(bundle, harness=HarnessId.CLAUDE, trust=TRUST_ALL)
    assert str(art.rel_path) == "claude/hooks.json"
    parsed = json.loads(art.content.decode("utf-8"))
    _validate_vendored_schema(parsed, "claude/hooks.derived.schema.json")

    pre_handler = parsed["hooks"]["PreToolUse"][0]["hooks"][0]
    assert pre_handler["command"].startswith("sh -c ")
    assert "exit 2" in pre_handler["command"]
    assert "args" not in pre_handler
    assert parsed["hooks"]["Setup"][0]["hooks"][0]["type"] == "http"
    assert parsed["hooks"]["Stop"][0]["hooks"][0]["type"] == "prompt"
    assert parsed["hooks"]["PostToolUse"][0]["hooks"][0]["agent"] == "reviewer"


def test_codex_hooks_emitted_bytes_validate_against_vendored_schema() -> None:
    bundle = HookBundle(
        name=RawKebabSlug("codex-hooks"),
        rules=(
            *_portable_hook_bundle().rules,
            HookRule(
                event=CanonicalHookEvent(kind="canonical", event=CoreHookEvent.STOP),
                handler=PromptHook(
                    kind="prompt",
                    prompt="Verify completion.",
                    statusMessage="Stop prompt",
                ),
                timeout_sec=10,
            ),
        ),
    )
    art = emit_hook_bundle_for_harness(bundle, harness=HarnessId.CODEX, trust=TRUST_ALL)
    assert str(art.rel_path) == "codex/hooks.json"
    parsed = json.loads(art.content.decode("utf-8"))
    _validate_vendored_schema(parsed, "codex/hooks.derived.schema.json")
    assert "description" not in parsed
    pre_cmd = parsed["hooks"]["PreToolUse"][0]["hooks"][0]["command"]
    assert "--strict" in pre_cmd
    assert any("unverified" in w for w in art.warnings)


def test_copilot_hooks_emitted_bytes_validate_against_vendored_schema() -> None:
    bundle = HookBundle(
        name=RawKebabSlug("copilot-hooks"),
        rules=(
            *_portable_hook_bundle().rules,
            HookRule(
                event=CopilotHookEvent(kind="copilot", event=CopilotNativeHookEvent.AGENT_STOP),
                handler=HttpHook(
                    kind="http",
                    url="http://127.0.0.1:9000/hook",
                    headers=pmap_from(
                        {
                            RawMcpHeaderName("X-Key"): EnvRefValue(
                                kind="env_ref", env_var=RawEnvVarName("COP_KEY")
                            )
                        }
                    ),
                    allowedEnvVars=(RawEnvVarName("COP_KEY"),),
                ),
                matcher="default",
                timeout_sec=8,
            ),
            HookRule(
                event=CopilotHookEvent(kind="copilot", event=CopilotNativeHookEvent.ERROR_OCCURRED),
                handler=PromptHook(kind="prompt", prompt="Summarize the failure."),
            ),
        ),
    )
    art = emit_hook_bundle_for_harness(bundle, harness=HarnessId.COPILOT, trust=TRUST_ALL)
    assert str(art.rel_path) == "com.github.copilot/hooks.json"
    parsed = json.loads(art.content.decode("utf-8"))
    _validate_vendored_schema(parsed, "copilot/hooks.derived.schema.json")
    assert parsed["version"] == 1
    assert "preToolUse" in parsed["hooks"]
    assert "agentStop" in parsed["hooks"]
    assert "errorOccurred" in parsed["hooks"]


def test_antigravity_kimi_grok_hooks_emitted_bytes_and_empty_bundle() -> None:
    bundle = HookBundle(
        name=RawKebabSlug("multi-guard"),
        description="Cross-harness guard.",
        rules=(
            *_portable_hook_bundle("multi-guard").rules,
            HookRule(
                event=CanonicalHookEvent(kind="canonical", event=CoreHookEvent.STOP),
                handler=CommandHook(kind="command", command=RawMcpCommandStr("scripts/stop.sh")),
            ),
        ),
    )
    agy_bundle = HookBundle(
        name=RawKebabSlug("agy-guard"),
        rules=(
            HookRule(
                event=CanonicalHookEvent(kind="canonical", event=CoreHookEvent.PRE_INVOCATION),
                handler=CommandHook(kind="command", command=RawMcpCommandStr("scripts/pre.sh")),
                timeout_sec=5,
            ),
            HookRule(
                event=CanonicalHookEvent(kind="canonical", event=CoreHookEvent.POST_TOOL_USE),
                matcher="run_command",
                handler=CommandHook(kind="command", command=RawMcpCommandStr("scripts/post.sh")),
                timeout_sec=5,
            ),
        ),
    )
    agy_art = emit_hook_bundle_for_harness(
        agy_bundle, harness=HarnessId.ANTIGRAVITY, trust=TRUST_ALL
    )
    assert str(agy_art.rel_path) == "hooks.json"
    agy_doc = json.loads(agy_art.content.decode("utf-8"))
    assert "agy-guard" in agy_doc
    assert "preInvocation" in agy_doc["agy-guard"]
    assert agy_doc["agy-guard"]["preInvocation"][0]["type"] == "command"
    assert "postToolUse" in agy_doc["agy-guard"]
    assert agy_doc["agy-guard"]["postToolUse"][0]["matcher"] == "run_command"

    kimi_art = emit_hook_bundle_for_harness(bundle, harness=HarnessId.KIMI, trust=TRUST_ALL)
    assert str(kimi_art.rel_path) == "kimi/hooks.toml"
    kimi_doc = tomllib.loads(kimi_art.content.decode("utf-8"))
    assert len(kimi_doc["hooks"]) == 3
    assert kimi_doc["hooks"][0]["event"] == "SessionStart"
    assert kimi_doc["hooks"][0]["env"] == {"HOOK_MODE": "${HOOK_MODE}"}

    grok_art = emit_hook_bundle_for_harness(bundle, harness=HarnessId.GROK, trust=TRUST_ALL)
    assert str(grok_art.rel_path) == "grok/hooks.json"
    grok_doc = json.loads(grok_art.content.decode("utf-8"))
    assert grok_doc["description"] == "Cross-harness guard."
    assert "PreToolUse" in grok_doc["hooks"]

    # Empty rules bundle produces valid empty TOML for Kimi
    empty_kimi = emit_hook_bundle_for_harness(
        HookBundle(name=RawKebabSlug("empty"), rules=()),
        harness=HarnessId.KIMI,
        trust=TRUST_ALL,
    )
    assert tomllib.loads(empty_kimi.content.decode("utf-8")) == {}


def test_hook_trust_gate_and_policy_refusals() -> None:
    bundle = _portable_hook_bundle()

    # 1. Fail-closed TRUST_DENIED without operator trust
    with pytest.raises(DomainError) as denied:
        compile_hook_bundle(bundle, targets=(HarnessId.CLAUDE,))
    assert denied.value.exit_code is ExitCode.TRUST_DENIED
    assert denied.value.reason_code is ReasonCode.HOOK_TRUST_REQUIRED

    # 2. Pinned SHA-256 allowlist succeeds on match and refuses on mismatch
    good_sha = RawSha256Hex("a" * 64)
    bad_sha = RawSha256Hex("b" * 64)
    allow_trust = mint_operator_trust_context(hook_allowlist=pmap_from({bundle.name: good_sha}))
    res_ok = compile_hook_bundle(
        bundle, targets=(HarnessId.CLAUDE,), trust=allow_trust, bundle_sha256=good_sha
    )
    assert len(res_ok.artifacts) == 1

    with pytest.raises(DomainError) as bad_pin:
        compile_hook_bundle(
            bundle, targets=(HarnessId.CLAUDE,), trust=allow_trust, bundle_sha256=bad_sha
        )
    assert bad_pin.value.exit_code is ExitCode.TRUST_DENIED

    # 3. Kimi refuses fail_closed=True with ExitCode.POLICY
    with pytest.raises(DomainError) as kimi_fc:
        compile_hook_bundle(
            _portable_hook_bundle(fail_closed=True),
            targets=(HarnessId.KIMI,),
            trust=TRUST_ALL,
        )
    assert kimi_fc.value.exit_code is ExitCode.POLICY
    assert kimi_fc.value.reason_code is ReasonCode.FAIL_CLOSED_UNSUPPORTED

    # 4. AGENT_SKILLS portable bundle unconditionally forbids hooks even with trust=True
    with pytest.raises(DomainError) as portable:
        compile_hook_bundle(bundle, targets=(HarnessId.AGENT_SKILLS,), trust=TRUST_ALL)
    assert portable.value.exit_code is ExitCode.POLICY
    assert portable.value.reason_code is ReasonCode.PORTABLE_HOOKS_FORBIDDEN

    # 5. Claude forbids ${user_config.*} in shell commands
    uc_bundle = HookBundle(
        name=RawKebabSlug("bad-uc"),
        rules=(
            HookRule(
                event=CanonicalHookEvent(kind="canonical", event=CoreHookEvent.SESSION_START),
                handler=CommandHook(
                    kind="command",
                    command=RawMcpCommandStr("echo ${user_config.api_key}"),
                ),
            ),
        ),
    )
    with pytest.raises(DomainError) as uc_err:
        emit_hook_bundle_for_harness(uc_bundle, harness=HarnessId.CLAUDE, trust=TRUST_ALL)
    assert uc_err.value.exit_code is ExitCode.POLICY

    # 6. ProjectScope rejects LiteralSecretValue while UserScope allows it
    secret_bundle = HookBundle(
        name=RawKebabSlug("sec-hook"),
        rules=(
            HookRule(
                event=CanonicalHookEvent(kind="canonical", event=CoreHookEvent.SESSION_START),
                handler=CommandHook(
                    kind="command",
                    command=RawMcpCommandStr("scripts/run.sh"),
                    env=pmap_from(
                        {
                            RawEnvVarName("API_SECRET"): LiteralSecretValue(
                                kind="literal_secret",
                                value=SecretStr("top-secret-value"),
                            )
                        }
                    ),
                ),
            ),
        ),
    )
    with pytest.raises(DomainError) as sec_err:
        emit_hook_bundle_for_harness(
            secret_bundle,
            harness=HarnessId.CLAUDE,
            scope=ProjectScope(kind="project"),
            trust=TRUST_ALL,
        )
    assert sec_err.value.exit_code is ExitCode.POLICY
    assert sec_err.value.reason_code is ReasonCode.LITERAL_SECRET_FORBIDDEN

    user_art = emit_hook_bundle_for_harness(
        secret_bundle,
        harness=HarnessId.CLAUDE,
        scope=UserScope(kind="user"),
        trust=TRUST_ALL,
    )
    assert "top-secret-value" in user_art.content.decode("utf-8")

    # 7. Empty bundles sequence rejected + CR/CRLF and unsafe paths rejected in make_hook_artifact
    with pytest.raises(DomainError) as empty_err:
        emit_hook_bundles_for_harness((), harness=HarnessId.CLAUDE, trust=TRUST_ALL)
    assert empty_err.value.exit_code is ExitCode.VALIDATION

    with pytest.raises(DomainError) as crlf_err:
        make_hook_artifact(
            rel_path="claude/hooks.json",
            text="line1\r\nline2",
            target=HarnessId.CLAUDE,
            bundle_name="x",
        )
    assert crlf_err.value.exit_code is ExitCode.VALIDATION

    with pytest.raises(DomainError) as path_err:
        make_hook_artifact(
            rel_path="../escape.json",
            text="{}\n",
            target=HarnessId.CLAUDE,
            bundle_name="x",
        )
    assert path_err.value.exit_code is ExitCode.PATH_SAFETY


# ---------------------------------------------------------------------------
# 2. Commands, Rules (Antigravity 24 KiB Rendered Cap), 8 Manifests & Marketplaces
# ---------------------------------------------------------------------------


def test_commands_all_5_targets_and_vendored_frontmatter_schemas() -> None:
    cmd_bundle = CommandBundle(name=RawKebabSlug("ops-cmds"), commands=_sample_commands())
    result = compile_command_bundle(cmd_bundle)
    by_path = {str(art.rel_path): art for art in result.artifacts}
    expected_paths = {
        "claude/commands/doctor.md",
        "claude/commands/summary.md",
        "com.github.copilot/prompts/doctor.prompt.md",
        "com.github.copilot/prompts/summary.prompt.md",
        "opencode/commands/doctor.md",
        "opencode/commands/summary.md",
        "cursor/commands/doctor.md",
        "cursor/commands/summary.md",
        "gemini/commands/doctor.toml",
        "gemini/commands/summary.toml",
    }
    assert set(by_path) == expected_paths
    assert any("allowed_tools" in w for w in result.warnings)

    # Validate ACTUAL emitted Claude & Copilot command frontmatter against vendored schemas!
    claude_fm, claude_body = _parse_yaml_fm(by_path["claude/commands/doctor.md"].content)
    _validate_vendored_schema(claude_fm, "claude/command-frontmatter.derived.schema.json")
    assert claude_fm["allowed-tools"] == ["Read", "Bash"]
    assert claude_fm["disable-model-invocation"] is True
    assert "mode=strict (strict)" in claude_body

    copilot_fm, _ = _parse_yaml_fm(by_path["com.github.copilot/prompts/doctor.prompt.md"].content)
    _validate_vendored_schema(copilot_fm, "copilot/command-frontmatter.derived.schema.json")
    assert copilot_fm["argument-hint"] == "[--strict]"

    # Parse actual emitted Gemini TOML bytes via stdlib tomllib
    gem_doc = tomllib.loads(by_path["gemini/commands/doctor.toml"].content.decode("utf-8"))
    assert gem_doc["description"] == "Run workspace health checks."
    assert "(gemini)" in gem_doc["prompt"]

    # Plain TemplatePort (without render_rich) also renders cleanly
    plain_art, _ = emit_command_for_harness(
        _sample_commands()[0].evolve(
            body=TemplateRoleBody(
                kind="template",
                template="Run {{ mode }} on {{ target }}.",
                template_vars=pmap_from({"mode": "fast"}),
            )
        ),
        harness=HarnessId.CLAUDE,
        templates=_SimpleTemplatePort(),
    )
    assert "Run fast on claude." in plain_art.content.decode("utf-8")

    # Unsupported command harness fails closed with ExitCode.POLICY
    with pytest.raises(DomainError) as unsup:
        emit_command_for_harness(_sample_commands()[0], harness=HarnessId.CODEX)
    assert unsup.value.exit_code is ExitCode.POLICY


def test_rules_all_6_targets_and_antigravity_24kb_rendered_cap() -> None:
    rule_bundle = RuleBundle(name=RawKebabSlug("style-rules"), rules=_sample_rules())
    result = compile_rule_bundle(rule_bundle)
    by_path = {str(art.rel_path): art for art in result.artifacts}
    assert "claude/rules/always-clean.md" in by_path
    assert "claude/rules/python-strict.md" in by_path
    assert "claude/rules/manual-audit.md" in by_path
    assert "codex/rules/always-clean.md" in by_path
    assert "AGENTS.md" in by_path
    assert "com.github.copilot/instructions/python-strict.instructions.md" in by_path
    assert "rules/always-clean.md" in by_path
    assert "cursor/rules/python-strict.mdc" in by_path
    assert ".windsurfrules" in by_path

    claude_glob_fm, _ = _parse_yaml_fm(by_path["claude/rules/python-strict.md"].content)
    assert claude_glob_fm["paths"] == ["src/**/*.py", "tests/**/*.py"]
    cop_glob_fm, _ = _parse_yaml_fm(
        by_path["com.github.copilot/instructions/python-strict.instructions.md"].content
    )
    assert cop_glob_fm["applyTo"] == "src/**/*.py,tests/**/*.py"
    cursor_always_fm, _ = _parse_yaml_fm(by_path["cursor/rules/always-clean.mdc"].content)
    assert cursor_always_fm["alwaysApply"] is True
    assert "## always-clean" in by_path["AGENTS.md"].content.decode("utf-8")
    assert "## python-strict" in by_path[".windsurfrules"].content.decode("utf-8")

    # Antigravity dynamic rendered rule > 24,000 UTF-8 bytes MUST fail closed with ExitCode.POLICY!
    oversized_tmpl_rule = RuleTemplate(
        slug=RawKebabSlug("huge-rendered"),
        description="Template expanding beyond 24 KiB.",
        activation=AlwaysApplyRule(kind="always"),
        body=TemplateRoleBody(
            kind="template",
            template="{% for i in range(601) %}" + ("é" * 20) + "{% endfor %}",
        ),
    )
    with pytest.raises(DomainError) as cap_err:
        emit_rule_for_harness(oversized_tmpl_rule, harness=HarnessId.ANTIGRAVITY)
    assert cap_err.value.exit_code is ExitCode.POLICY
    assert ANTIGRAVITY_MAX_RULE_BYTES == 24_000

    # Unsupported rule harness fails closed
    with pytest.raises(DomainError) as unsup_rule:
        emit_rule_for_harness(_sample_rules()[0], harness=HarnessId.GROK)
    assert unsup_rule.value.exit_code is ExitCode.POLICY


def test_all_8_plugin_manifests_gemini_opt_in_and_vendored_schema_validation() -> None:
    # Default: emit_gemini_extension=False -> exactly 7 manifests, NO gemini-extension.json
    default_arts = emit_plugin_manifests(_sample_manifest(emit_gemini_extension=False))
    default_paths = {str(a.rel_path) for a in default_arts}
    assert default_paths == {
        "plugin.json",
        ".claude-plugin/plugin.json",
        ".plugin/plugin.json",
        ".copilot-plugin/plugin.json",
        ".codex-plugin/plugin.json",
        "kimi.plugin.json",
        ".kimi-plugin/plugin.json",
    }
    assert "gemini-extension.json" not in default_paths

    # Opt-in: emit_gemini_extension=True -> all 8 manifests including gemini-extension.json
    all8 = emit_plugin_manifests(_sample_manifest(emit_gemini_extension=True))
    by_path = {str(a.rel_path): json.loads(a.content.decode("utf-8")) for a in all8}
    assert len(by_path) == 8
    assert "gemini-extension.json" in by_path

    # Validate ACTUAL emitted manifest bytes against all 3 vendored plugin-manifest schemas!
    _validate_vendored_schema(
        by_path[".claude-plugin/plugin.json"],
        "claude/plugin-manifest.official-ref.schema.json",
    )
    _validate_vendored_schema(
        by_path[".plugin/plugin.json"],
        "copilot/plugin-manifest.derived.schema.json",
    )
    _validate_vendored_schema(
        by_path[".copilot-plugin/plugin.json"],
        "copilot/plugin-manifest.derived.schema.json",
    )
    _validate_vendored_schema(
        by_path[".codex-plugin/plugin.json"],
        "codex/plugin-manifest.derived.schema.json",
    )

    # Verify wire-key nuances across manifests
    assert "$schema" not in by_path["plugin.json"]
    assert (
        by_path["plugin.json"]["mcpServers"]["qmd-http"]["serverUrl"] == "http://127.0.0.1:8181/mcp"
    )
    gem = by_path["gemini-extension.json"]
    assert gem["mcpServers"]["qmd-http"]["httpUrl"] == "http://127.0.0.1:8181/mcp"
    assert gem["mcpServers"]["events-sse"]["url"] == "https://events.artagon.invalid/sse"
    assert gem["settings"][0]["envVar"] == "QMD_ENDPOINT"
    assert gem["settings"][1]["sensitive"] is True
    assert by_path[".codex-plugin/plugin.json"]["interface"]["displayName"] == "Demo Kit"
    assert "agents" not in by_path[".codex-plugin/plugin.json"]


def test_marketplace_emission_and_unified_plugin_bundle_compiler() -> None:
    mkt_arts = emit_marketplace_files(_sample_marketplace())
    mkt_map = {str(a.rel_path): json.loads(a.content.decode("utf-8")) for a in mkt_arts}
    assert set(mkt_map) == {str(CLAUDE_MARKETPLACE_REL_PATH), str(CODEX_MARKETPLACE_REL_PATH)}

    claude_mkt = mkt_map[str(CLAUDE_MARKETPLACE_REL_PATH)]
    assert claude_mkt["metadata"] == {"pluginRoot": "./plugins"}
    assert claude_mkt["plugins"][0]["source"] == "./plugins/demo-kit"
    assert claude_mkt["plugins"][1]["source"] == {
        "source": "github",
        "repo": "artagon/remote-kit",
        "ref": "v1.0.0",
    }

    codex_mkt = mkt_map[str(CODEX_MARKETPLACE_REL_PATH)]
    assert codex_mkt["interface"] == {"displayName": "Artagon Local"}
    assert codex_mkt["plugins"][0]["source"] == {"source": "local", "path": "./plugins/demo-kit"}
    assert codex_mkt["plugins"][0]["policy"] == {
        "installation": "AVAILABLE",
        "authentication": "ON_INSTALL",
    }
    assert codex_mkt["plugins"][1]["source"]["owner"] == "artagon"

    # PluginBundle with hooks MUST fail closed without trust!
    bundle = _sample_plugin_bundle(emit_gemini=True, include_hooks=True)
    with pytest.raises(DomainError) as denied:
        compile_plugin_bundle(bundle)
    assert denied.value.exit_code is ExitCode.TRUST_DENIED

    # With trust, emits manifests + commands + rules + hooks + marketplaces cleanly
    compiled = compile_plugin_bundle(bundle, trust=TRUST_ALL)
    paths = {str(a.rel_path) for a in compiled.artifacts}
    assert ".claude-plugin/plugin.json" in paths
    assert "gemini-extension.json" in paths
    assert "claude/hooks.json" in paths
    assert "codex/hooks.json" in paths
    assert "com.github.copilot/hooks.json" in paths
    assert "hooks.json" in paths
    assert "kimi/hooks.toml" in paths
    assert "claude/commands/doctor.md" in paths
    assert "gemini/commands/doctor.toml" in paths
    assert "rules/always-clean.md" in paths
    assert "AGENTS.md" in paths
    assert ".claude-plugin/marketplace.json" in paths
    assert ".agents/plugins/marketplace.json" in paths

    # Derived hook paths are wired into provider manifests and STILL pass vendored schemas!
    by_path = {str(a.rel_path): a for a in compiled.artifacts}
    _validate_vendored_schema(
        json.loads(by_path["claude/hooks.json"].content.decode("utf-8")),
        "claude/hooks.derived.schema.json",
    )
    _validate_vendored_schema(
        json.loads(by_path["codex/hooks.json"].content.decode("utf-8")),
        "codex/hooks.derived.schema.json",
    )
    _validate_vendored_schema(
        json.loads(by_path["com.github.copilot/hooks.json"].content.decode("utf-8")),
        "copilot/hooks.derived.schema.json",
    )
    codex_manifest = json.loads(by_path[".codex-plugin/plugin.json"].content.decode("utf-8"))
    assert codex_manifest["hooks"] == "./codex/hooks.json"
    _validate_vendored_schema(codex_manifest, "codex/plugin-manifest.derived.schema.json")


# ---------------------------------------------------------------------------
# 3. Confined Loaders, Zero-Leak Error Redaction, Drift & Schema Export
# ---------------------------------------------------------------------------


def test_confined_loaders_round_trip_and_zero_leak_validation_errors(tmp_path: Path) -> None:
    fs = DirFdFilesystemAdapter()
    hook_json = tmp_path / "hooks.json"
    hook_json.write_text(_portable_hook_bundle().model_dump_json(by_alias=True), encoding="utf-8")
    loaded_hook, sha = load_hook_bundle_with_sha256(hook_json, fs=fs)
    assert loaded_hook == load_hook_bundle(hook_json, fs=fs)
    assert len(str(sha)) == 64

    cmd_yaml = tmp_path / "commands.yaml"
    cmd_bundle = CommandBundle(name=RawKebabSlug("cmds"), commands=_sample_commands()[:1])
    cmd_yaml.write_text(cmd_bundle.model_dump_json(by_alias=True), encoding="utf-8")
    assert load_command_bundle(cmd_yaml, fs=fs) == cmd_bundle

    rule_json = tmp_path / "rules.json"
    rule_bundle = RuleBundle(name=RawKebabSlug("rules"), rules=_sample_rules()[:1])
    rule_json.write_text(rule_bundle.model_dump_json(by_alias=True), encoding="utf-8")
    assert load_rule_bundle(rule_json, fs=fs) == rule_bundle

    plugin_json = tmp_path / "plugin.json"
    plugin_bundle = _sample_plugin_bundle(emit_gemini=True, include_hooks=True)
    plugin_json.write_text(plugin_bundle.model_dump_json(by_alias=True), encoding="utf-8")
    loaded_plugin, p_sha = load_plugin_bundle_with_sha256(plugin_json, fs=fs)
    assert loaded_plugin == load_plugin_bundle(plugin_json, fs=fs)
    assert len(str(p_sha)) == 64

    # *_from_root loaders
    root = fs.open_root(tmp_path, writable=False)
    try:
        h_root, _ = load_hook_bundle_from_root(root, RawSafeRelPath("hooks.json"), fs)
        c_root, _ = load_command_bundle_from_root(root, RawSafeRelPath("commands.yaml"), fs)
        r_root, _ = load_rule_bundle_from_root(root, RawSafeRelPath("rules.json"), fs)
        p_root, _ = load_plugin_bundle_from_root(root, RawSafeRelPath("plugin.json"), fs)
    finally:
        fs.close_root(root)
    assert h_root == loaded_hook
    assert c_root == cmd_bundle
    assert r_root == rule_bundle
    assert p_root == plugin_bundle

    # Zero-leak validation error canary check ([OPUS-7])
    canary = "SECRET_CANARY_TOKEN_424242"
    bad_plugin = tmp_path / "bad-plugin.json"
    bad_plugin.write_text(
        json.dumps(
            {
                "manifest": {"name": "demo-kit", "version": canary, "description": "Bad."},
                "allow_bundled_hooks": True,
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(DomainError) as leak_err:
        load_plugin_bundle(bad_plugin, fs=fs)
    assert leak_err.value.exit_code is ExitCode.VALIDATION
    serialized = json.dumps(leak_err.value.to_dict())
    assert canary not in serialized
    assert "allow_bundled_hooks" not in serialized

    # Symlink, missing file, bad UTF-8, unsupported extension, non-mapping root
    sym = tmp_path / "sym.json"
    sym.symlink_to(hook_json)
    with pytest.raises(DomainError) as sym_err:
        load_hook_bundle(sym, fs=fs)
    assert sym_err.value.reason_code is ReasonCode.SYMLINK_REJECTED

    with pytest.raises(DomainError) as miss_err:
        load_hook_bundle(tmp_path / "missing.json", fs=fs)
    assert miss_err.value.exit_code is ExitCode.IO_CONFIG

    bad_utf8 = tmp_path / "bad.json"
    bad_utf8.write_bytes(b"\xff\xfe")
    with pytest.raises(DomainError) as utf_err:
        load_hook_bundle(bad_utf8, fs=fs)
    assert utf_err.value.reason_code is ReasonCode.SCHEMA_PARSE_ERROR

    bad_ext = tmp_path / "bad.txt"
    bad_ext.write_text("{}", encoding="utf-8")
    with pytest.raises(DomainError) as ext_err:
        load_hook_bundle(bad_ext, fs=fs)
    assert ext_err.value.reason_code is ReasonCode.SCHEMA_PARSE_ERROR

    list_root = tmp_path / "list.json"
    list_root.write_text("[]\n", encoding="utf-8")
    with pytest.raises(DomainError) as map_err:
        load_hook_bundle(list_root, fs=fs)
    assert map_err.value.exit_code is ExitCode.VALIDATION


def test_confined_write_drift_collisions_and_draft_2020_12_schemas(tmp_path: Path) -> None:
    fs = DirFdFilesystemAdapter()
    hook_res = compile_hook_bundle(
        _portable_hook_bundle(),
        targets=(HarnessId.CLAUDE, HarnessId.KIMI),
        trust=TRUST_ALL,
    )
    out_dir = tmp_path / "hooks_out"
    out_dir.mkdir()
    root = fs.open_root(out_dir, writable=True)
    try:
        # Missing before write
        d_missing = check_hook_bundle(hook_res, root, fs)
        assert d_missing.has_drift
        assert all(e.kind is DriftKind.MISSING for e in d_missing.entries)

        # Write + idempotent re-write
        w1 = write_hook_bundle(hook_res, root, fs)
        assert len(w1.written) == 2
        assert w1.error is None
        w2 = write_hook_bundle(hook_res, root, fs)
        assert len(w2.unchanged) == 2
        assert len(w2.written) == 0
        assert not check_hook_bundle(hook_res, root, fs).has_drift

        # Modified + mode changed + non-UTF-8 + symlink drift detection
        claude_file = out_dir / "claude" / "hooks.json"
        claude_file.write_text('{"hooks": {}}\n', encoding="utf-8")
        d_mod = check_hook_bundle(hook_res, root, fs)
        assert any(
            e.kind is DriftKind.MODIFIED and e.diff is None and e.actual_sha256 != e.expected_sha256
            for e in d_mod.entries
        )

        claude_file.write_bytes(b"\x80\x81")
        d_bad = check_hook_bundle(hook_res, root, fs)
        assert any(e.kind is DriftKind.MALFORMED_EXISTING for e in d_bad.entries)

        claude_file.write_bytes(hook_res.artifacts[0].content)
        os.chmod(claude_file, 0o600)
        d_mode = check_hook_bundle(hook_res, root, fs)
        assert any(e.kind is DriftKind.MODE_CHANGED for e in d_mode.entries)

        claude_file.unlink()
        claude_file.symlink_to(out_dir / "kimi" / "hooks.toml")
        d_sym = check_hook_bundle(hook_res, root, fs)
        assert any(e.kind is DriftKind.SYMLINK_REJECTED for e in d_sym.entries)
    finally:
        fs.close_root(root)

    # Plugin write + check + APFS case collision check
    plugin_res = compile_plugin_bundle(
        _sample_plugin_bundle(emit_gemini=False, include_hooks=False)
    )
    p_dir = tmp_path / "plugins_out"
    p_dir.mkdir()
    p_root = fs.open_root(p_dir, writable=True)
    try:
        pw1 = write_plugin_bundle(plugin_res, p_root, fs)
        assert pw1.error is None
        assert len(pw1.written) == len(plugin_res.artifacts)
        assert not check_plugin_bundle(plugin_res, p_root, fs).has_drift
        (p_dir / "plugin.json").write_text('{"name": "drifted"}\n', encoding="utf-8")
        assert check_plugin_bundle(plugin_res, p_root, fs).has_drift
    finally:
        fs.close_root(p_root)

    a1 = make_template_artifact(rel_path="Rules/a.md", text="a\n", surface="rules", owner="a")
    a2 = make_template_artifact(rel_path="rules/a.md", text="b\n", surface="rules", owner="b")
    with pytest.raises(DomainError) as col_err:
        check_template_collisions((a1, a2))
    assert col_err.value.exit_code is ExitCode.PATH_SAFETY
    assert col_err.value.reason_code is ReasonCode.PATH_COLLISION

    # Draft 2020-12 schema exports
    for h_scope in HookSchemaScope:
        doc = export_hook_schema(h_scope)
        assert doc["$schema"] == "https://json-schema.org/draft/2020-12/schema"
        jsonschema.Draft202012Validator.check_schema(doc)
        assert json.loads(render_hook_schema(h_scope)) == doc
    for p_scope in PluginSchemaScope:
        doc = export_plugin_schema(p_scope)
        assert doc["$schema"] == "https://json-schema.org/draft/2020-12/schema"
        jsonschema.Draft202012Validator.check_schema(doc)
        assert json.loads(render_plugin_schema(p_scope)) == doc


# ---------------------------------------------------------------------------
# 4. Hardened CLI Tests (`hooks_app`, `plugins_app`, `FORCE_COLOR=1`, ExitCode)
# ---------------------------------------------------------------------------


def test_hooks_and_plugins_cli_apps_are_hardened_and_honor_trust_and_drift(tmp_path: Path) -> None:
    for sub_app in (hooks_app, plugins_app):
        assert sub_app.pretty_exceptions_enable is False
        assert sub_app.pretty_exceptions_show_locals is False
        assert sub_app.rich_markup_mode is None

    runner = CliRunner()
    hook_spec = tmp_path / "hooks.json"
    hook_spec.write_text(_portable_hook_bundle().model_dump_json(by_alias=True), encoding="utf-8")
    hook_out = tmp_path / "out_hooks"

    # Without --allow-bundled-hooks -> ExitCode.TRUST_DENIED (6)
    denied = runner.invoke(
        hooks_app,
        ["validate", str(hook_spec), "-t", "claude", "--format", "json"],
    )
    assert denied.exit_code == int(ExitCode.TRUST_DENIED)
    assert json.loads(denied.stdout)["reason_code"] == ReasonCode.HOOK_TRUST_REQUIRED.value

    # Root AppContext(trust_bundled_hooks=True) in ctx.obj authorizes subcommand!
    root_ctx_obj = build_app_context(trust_bundled_hooks=True)
    via_ctx = runner.invoke(
        hooks_app,
        ["validate", str(hook_spec), "-t", "claude,codex", "--format", "json"],
        obj=root_ctx_obj,
    )
    assert via_ctx.exit_code == 0
    assert json.loads(via_ctx.stdout)["artifact_count"] == 2

    # Check before compile (missing dir) -> DRIFT (10) and MUST NOT create output dir!
    drift_pre = runner.invoke(
        hooks_app,
        [
            "check",
            str(hook_spec),
            "-o",
            str(hook_out),
            "-t",
            "claude",
            "--allow-bundled-hooks",
            "-f",
            "json",
        ],
    )
    assert drift_pre.exit_code == int(ExitCode.DRIFT)
    assert not hook_out.exists()
    assert json.loads(drift_pre.stdout)["reason_code"] == ReasonCode.DRIFT_DETECTED.value

    # Compile -> OK (0), then check -> OK (0), then mutate -> DRIFT (10) text
    comp = runner.invoke(
        hooks_app,
        [
            "compile",
            str(hook_spec),
            "-o",
            str(hook_out),
            "-t",
            "claude,kimi",
            "--allow-bundled-hooks",
        ],
    )
    assert comp.exit_code == 0
    assert (hook_out / "claude" / "hooks.json").is_file()
    assert (hook_out / "kimi" / "hooks.toml").is_file()

    clean_chk = runner.invoke(
        hooks_app,
        [
            "check",
            str(hook_spec),
            "-o",
            str(hook_out),
            "-t",
            "claude,kimi",
            "--allow-bundled-hooks",
            "-f",
            "json",
        ],
    )
    assert clean_chk.exit_code == 0
    assert json.loads(clean_chk.stdout)["drifts"] == []

    (hook_out / "claude" / "hooks.json").write_text('{"hooks": {}}\n', encoding="utf-8")
    drift_txt = runner.invoke(
        hooks_app,
        [
            "check",
            str(hook_spec),
            "-o",
            str(hook_out),
            "-t",
            "claude,kimi",
            "--allow-bundled-hooks",
        ],
    )
    assert drift_txt.exit_code == int(ExitCode.DRIFT)

    # Schema stdout & confined file output
    h_schema_file = tmp_path / "schemas" / "hooks.schema.json"
    assert runner.invoke(hooks_app, ["schema", "--scope", "bundle"]).exit_code == 0
    assert (
        runner.invoke(hooks_app, ["schema", "--scope", "rule", "-o", str(h_schema_file)]).exit_code
        == 0
    )
    assert h_schema_file.is_file()

    # Plugins CLI full lifecycle
    plugin_spec = tmp_path / "plugin-bundle.json"
    plugin_spec.write_text(
        _sample_plugin_bundle(emit_gemini=True, include_hooks=True).model_dump_json(by_alias=True),
        encoding="utf-8",
    )
    plugin_out = tmp_path / "out_plugin"

    p_denied = runner.invoke(plugins_app, ["validate", str(plugin_spec), "-f", "json"])
    assert p_denied.exit_code == int(ExitCode.TRUST_DENIED)

    p_drift_pre = runner.invoke(
        plugins_app,
        ["check", str(plugin_spec), "-o", str(plugin_out), "--allow-bundled-hooks", "-f", "json"],
    )
    assert p_drift_pre.exit_code == int(ExitCode.DRIFT)
    assert not plugin_out.exists()

    p_comp = runner.invoke(
        plugins_app,
        ["compile", str(plugin_spec), "-o", str(plugin_out), "-f", "json"],
        obj=RootTrustFlags(trust_bundled_hooks=True),
    )
    assert p_comp.exit_code == 0
    comp_doc = json.loads(p_comp.stdout)
    assert comp_doc["ok"] is True
    assert (plugin_out / "gemini-extension.json").is_file()
    assert (plugin_out / ".claude-plugin" / "marketplace.json").is_file()
    assert (plugin_out / ".agents" / "plugins" / "marketplace.json").is_file()

    p_clean = runner.invoke(
        plugins_app,
        ["check", str(plugin_spec), "-o", str(plugin_out), "--allow-bundled-hooks"],
    )
    assert p_clean.exit_code == 0

    p_schema_file = tmp_path / "schemas" / "plugin.schema.json"
    assert runner.invoke(plugins_app, ["schema", "--scope", "marketplace"]).exit_code == 0
    assert (
        runner.invoke(
            plugins_app, ["schema", "--scope", "manifest", "-o", str(p_schema_file)]
        ).exit_code
        == 0
    )
    assert p_schema_file.is_file()

    # Invalid target / invalid scope -> ExitCode.VALIDATION (2)
    assert runner.invoke(
        hooks_app, ["validate", str(hook_spec), "-t", "nonexistent", "--allow-bundled-hooks"]
    ).exit_code == int(ExitCode.VALIDATION)
    assert parse_harness_targets_csv("claude, agy") == (HarnessId.CLAUDE, HarnessId.ANTIGRAVITY)
    assert isinstance(parse_config_scope("user"), UserScope)
    with pytest.raises(DomainError) as bad_scope:
        _ = parse_config_scope("admin")
    assert bad_scope.value.exit_code is ExitCode.VALIDATION


def test_force_color_1_json_cli_emits_zero_ansi_for_hooks_and_plugins(tmp_path: Path) -> None:
    hook_spec = tmp_path / "hooks.json"
    hook_spec.write_text(_portable_hook_bundle().model_dump_json(by_alias=True), encoding="utf-8")
    plugin_spec = tmp_path / "plugin.json"
    plugin_spec.write_text(
        _sample_plugin_bundle(emit_gemini=False, include_hooks=False).model_dump_json(
            by_alias=True
        ),
        encoding="utf-8",
    )

    env = {
        **os.environ,
        "FORCE_COLOR": "1",
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONPATH": str(PACKAGE_ROOT / "src"),
    }
    cases = (
        (
            "from artagon_agent_gen.cli.commands.hooks import hooks_app; "
            f"hooks_app(['validate', {str(hook_spec)!r}, '-t', 'claude', '--allow-bundled-hooks', '--format', 'json'], standalone_mode=False)"
        ),
        (
            "from artagon_agent_gen.cli.commands.plugins import plugins_app; "
            f"plugins_app(['validate', {str(plugin_spec)!r}, '--format', 'json'], standalone_mode=False)"
        ),
    )
    for script in cases:
        proc = subprocess.run(
            [sys.executable, "-c", script],
            capture_output=True,
            text=True,
            env=env,
            check=False,
        )
        assert proc.returncode == 0, f"stderr={proc.stderr}"
        assert ANSI_ESCAPE_RE.search(proc.stdout) is None, f"ANSI leak: {proc.stdout!r}"
        parsed = json.loads(proc.stdout)
        assert parsed["ok"] is True


# ---------------------------------------------------------------------------
# 5. Edge Cases, Minimal Models, Partial Write Errors & Full Branch Coverage
# ---------------------------------------------------------------------------


def test_minimal_hooks_manifests_marketplaces_and_target_intersections() -> None:
    # Minimal CommandHook, HttpHook, AgentHook across default all-6 targets and Claude/Copilot
    min_cmd_bundle = HookBundle(
        name=RawKebabSlug("min-hooks"),
        rules=(
            HookRule(
                event=CanonicalHookEvent(kind="canonical", event=CoreHookEvent.SESSION_START),
                handler=CommandHook(kind="command", command=RawMcpCommandStr("scripts/init.sh")),
            ),
        ),
    )
    all6 = compile_hook_bundle(min_cmd_bundle, trust=TRUST_ALL)
    assert len(all6.artifacts) == 6

    min_claude = HookBundle(
        name=RawKebabSlug("min-claude"),
        rules=(
            HookRule(
                event=CanonicalHookEvent(kind="canonical", event=CoreHookEvent.SESSION_START),
                handler=HttpHook(kind="http", url="https://hooks.artagon.invalid/min"),
            ),
            HookRule(
                event=CanonicalHookEvent(kind="canonical", event=CoreHookEvent.STOP),
                handler=AgentHook(kind="agent", prompt="Run minimal subagent."),
            ),
        ),
    )
    art_cl = emit_hook_bundle_for_harness(min_claude, harness=HarnessId.CLAUDE, trust=TRUST_ALL)
    _validate_vendored_schema(
        json.loads(art_cl.content.decode("utf-8")), "claude/hooks.derived.schema.json"
    )
    art_cop = emit_hook_bundle_for_harness(
        HookBundle(
            name=RawKebabSlug("min-cop"),
            rules=(
                HookRule(
                    event=CanonicalHookEvent(kind="canonical", event=CoreHookEvent.SESSION_START),
                    handler=HttpHook(kind="http", url="https://hooks.artagon.invalid/min"),
                ),
            ),
        ),
        harness=HarnessId.COPILOT,
        trust=TRUST_ALL,
    )
    _validate_vendored_schema(
        json.loads(art_cop.content.decode("utf-8")), "copilot/hooks.derived.schema.json"
    )

    # Minimal PluginManifestSpec (no optional fields, multi-path skills_paths -> list, minimal stdio)
    min_manifest = PluginManifestSpec(
        name=RawKebabSlug("bare-kit"),
        version="0.1.0",
        description="Bare plugin manifest.",
        skills_paths=(RawSafeRelPath("skills/a"), RawSafeRelPath("skills/b")),
        mcp_servers=pmap_from(
            {
                RawMcpServerKey("bare"): StdioMcpServer(
                    transport="stdio", command=RawMcpCommandStr("bare-bin")
                )
            }
        ),
        emit_gemini_extension=True,
    )
    min_arts = emit_plugin_manifests(min_manifest)
    min_map = {str(a.rel_path): json.loads(a.content.decode("utf-8")) for a in min_arts}
    assert min_map[".claude-plugin/plugin.json"]["skills"] == ["./skills/a", "./skills/b"]
    _validate_vendored_schema(
        min_map[".claude-plugin/plugin.json"], "claude/plugin-manifest.official-ref.schema.json"
    )
    _validate_vendored_schema(
        min_map[".codex-plugin/plugin.json"], "codex/plugin-manifest.derived.schema.json"
    )
    assert "settings" not in min_map["gemini-extension.json"]

    # Minimal MarketplaceSpec (no optional fields, no git_ref)
    min_mkt = MarketplaceSpec(
        name=RawKebabSlug("bare-mkt"),
        owner=PluginAuthor(name="Artagon"),
        plugins=(
            MarketplacePluginEntry(
                name=RawKebabSlug("gh-bare"),
                source=GitHubMarketplaceSource(
                    kind="github",
                    owner=RawKebabSlug("artagon"),
                    repo=RawKebabSlug("gh-bare"),
                ),
            ),
        ),
    )
    mkt_map = {
        str(a.rel_path): json.loads(a.content.decode("utf-8"))
        for a in emit_marketplace_files(min_mkt)
    }
    assert mkt_map[str(CODEX_MARKETPLACE_REL_PATH)]["interface"] == {"displayName": "bare-mkt"}
    assert "ref" not in mkt_map[str(CLAUDE_MARKETPLACE_REL_PATH)]["plugins"][0]["source"]

    # Command & rule target intersections + single-rule Windsurf + unsupported standalone emitters
    targeted_cmd = CommandBundle(
        name=RawKebabSlug("targeted-cmds"),
        commands=(
            CommandTemplate(
                slug=RawKebabSlug("one"),
                description="Targeted cmd.",
                targets=(HarnessId.CLAUDE, HarnessId.COPILOT),
                body=MarkdownRoleBody(kind="markdown", markdown="Run one."),
            ),
        ),
    )
    assert len(compile_command_bundle(targeted_cmd).artifacts) == 2
    assert len(compile_command_bundle(targeted_cmd, targets=(HarnessId.CLAUDE,)).artifacts) == 1
    with pytest.raises(DomainError) as agy_cmd_err:
        _ = emit_command_for_harness(targeted_cmd.commands[0], harness=HarnessId.ANTIGRAVITY)
    assert agy_cmd_err.value.exit_code is ExitCode.POLICY

    targeted_rule = RuleBundle(
        name=RawKebabSlug("targeted-rules"),
        rules=(
            RuleTemplate(
                slug=RawKebabSlug("solo"),
                description="Solo rule.",
                activation=AlwaysApplyRule(kind="always"),
                targets=(HarnessId.WINDSURF, HarnessId.CODEX),
                body=MarkdownRoleBody(kind="markdown", markdown="Keep it solo."),
            ),
        ),
    )
    r_all = compile_rule_bundle(targeted_rule)
    assert {str(a.rel_path) for a in r_all.artifacts} == {
        ".windsurfrules",
        "AGENTS.md",
        "codex/rules/solo.md",
    }
    r_one = compile_rule_bundle(targeted_rule, targets=(HarnessId.WINDSURF,))
    assert [str(a.rel_path) for a in r_one.artifacts] == [".windsurfrules"]
    with pytest.raises(DomainError) as kimi_rule_err:
        _ = emit_rule_for_harness(targeted_rule.rules[0], harness=HarnessId.KIMI)
    assert kimi_rule_err.value.exit_code is ExitCode.POLICY

    # Gemini-only manifest with hooks falls back to Claude target; bare PluginBundle w/o extras
    gem_only = PluginBundle(
        manifest=PluginManifestSpec(
            name=RawKebabSlug("gem-only"),
            version="1.0.0",
            description="Gemini-only.",
            formats=(PluginManifestFormat.GEMINI_EXTENSION,),
            emit_gemini_extension=True,
        ),
        hooks=(min_cmd_bundle,),
    )
    gem_res = compile_plugin_bundle(gem_only, trust=TRUST_ALL)
    assert {str(a.rel_path) for a in gem_res.artifacts} == {
        "claude/hooks.json",
        "gemini-extension.json",
    }


def test_template_body_safety_write_errors_and_cli_error_branches(tmp_path: Path) -> None:
    fs = DirFdFilesystemAdapter()

    # TemplateArtifact CR/CRLF, unsafe path, machine-local path & empty rendered body guards
    with pytest.raises(DomainError) as cr_err:
        _ = make_template_artifact(rel_path="rules/a.md", text="a\r\nb", surface="rules", owner="a")
    assert cr_err.value.exit_code is ExitCode.VALIDATION

    with pytest.raises(DomainError) as bad_path:
        _ = make_template_artifact(rel_path="../a.md", text="a\n", surface="rules", owner="a")
    assert bad_path.value.exit_code is ExitCode.PATH_SAFETY

    leak_cmd = CommandTemplate(
        slug=RawKebabSlug("leak"),
        description="Leaks home path.",
        body=TemplateRoleBody(
            kind="template",
            template="Path: {{ part_a }}{{ part_b }}alice/repo",
            template_vars=pmap_from({"part_a": "/Use", "part_b": "rs/"}),
        ),
    )
    with pytest.raises(DomainError) as leak_err:
        _ = emit_command_for_harness(leak_cmd, harness=HarnessId.CLAUDE)
    assert leak_err.value.reason_code is ReasonCode.TEMPLATE_RENDER_ERROR

    empty_cmd = CommandTemplate(
        slug=RawKebabSlug("empty"),
        description="Empty render.",
        body=TemplateRoleBody(kind="template", template="{% if false %}hidden{% endif %}"),
    )
    with pytest.raises(DomainError) as empty_err:
        _ = emit_command_for_harness(empty_cmd, harness=HarnessId.CLAUDE)
    assert empty_err.value.reason_code is ReasonCode.TEMPLATE_RENDER_ERROR

    # Template drift matrix (MISSING, MALFORMED_EXISTING, MODE_CHANGED, SYMLINK_REJECTED) + write error
    p_res = compile_plugin_bundle(_sample_plugin_bundle(emit_gemini=False, include_hooks=False))
    p_dir = tmp_path / "p_drift"
    p_dir.mkdir()
    root_ro = fs.open_root(p_dir, writable=False)
    try:
        assert all(
            e.kind is DriftKind.MISSING for e in check_plugin_bundle(p_res, root_ro, fs).entries
        )
        # Writing against read-only root captures DomainError in WriteReport
        w_err = write_plugin_bundle(p_res, root_ro, fs)
        assert w_err.error is not None
        assert w_err.failed_at is not None
    finally:
        fs.close_root(root_ro)

    root_rw = fs.open_root(p_dir, writable=True)
    try:
        _ = write_plugin_bundle(p_res, root_rw, fs)
        w_idem = write_plugin_bundle(p_res, root_rw, fs)
        assert len(w_idem.unchanged) == len(p_res.artifacts)
        p_json = p_dir / "plugin.json"
        p_json.write_bytes(b"\xff\xfe")
        assert any(
            e.kind is DriftKind.MALFORMED_EXISTING
            for e in check_plugin_bundle(p_res, root_rw, fs).entries
        )
        orig_bytes = next(a.content for a in p_res.artifacts if str(a.rel_path) == "plugin.json")
        p_json.write_bytes(orig_bytes)
        os.chmod(p_json, 0o600)
        assert any(
            e.kind is DriftKind.MODE_CHANGED
            for e in check_plugin_bundle(p_res, root_rw, fs).entries
        )
        p_json.unlink()
        p_json.symlink_to(p_dir / "kimi.plugin.json")
        assert any(
            e.kind is DriftKind.SYMLINK_REJECTED
            for e in check_plugin_bundle(p_res, root_rw, fs).entries
        )
    finally:
        fs.close_root(root_rw)

    # Hook write error on read-only root + loader missing from_root + invalid filename
    h_res = compile_hook_bundle(
        _portable_hook_bundle(), targets=(HarnessId.CLAUDE,), trust=TRUST_ALL
    )
    h_dir = tmp_path / "h_ro"
    h_dir.mkdir()
    h_root = fs.open_root(h_dir, writable=False)
    try:
        hw_err = write_hook_bundle(h_res, h_root, fs)
        assert hw_err.error is not None
        assert hw_err.failed_at is not None
        with pytest.raises(DomainError) as miss_root:
            _ = load_hook_bundle_from_root(h_root, RawSafeRelPath("nope.json"), fs)
        assert miss_root.value.exit_code is ExitCode.IO_CONFIG
    finally:
        fs.close_root(h_root)

    with pytest.raises(DomainError) as bad_fname:
        _ = load_hook_bundle(Path("/"), fs=fs)
    assert bad_fname.value.exit_code is ExitCode.PATH_SAFETY

    # CLI error & text-warning branches for hooks_app and plugins_app
    runner = CliRunner()
    hook_spec = tmp_path / "hooks.json"
    hook_spec.write_text(_portable_hook_bundle().model_dump_json(by_alias=True), encoding="utf-8")
    plugin_spec = tmp_path / "plugin.json"
    plugin_spec.write_text(
        _sample_plugin_bundle(emit_gemini=False, include_hooks=True).model_dump_json(by_alias=True),
        encoding="utf-8",
    )
    assert (
        runner.invoke(
            hooks_app, ["validate", str(hook_spec), "-t", "codex", "--allow-bundled-hooks"]
        ).exit_code
        == 0
    )
    assert runner.invoke(
        hooks_app, ["compile", str(hook_spec), "-o", str(tmp_path / "no_trust")]
    ).exit_code == int(ExitCode.TRUST_DENIED)
    assert runner.invoke(
        hooks_app, ["check", str(hook_spec), "-o", str(tmp_path / "no_trust")]
    ).exit_code == int(ExitCode.TRUST_DENIED)
    assert runner.invoke(
        plugins_app, ["compile", str(plugin_spec), "-o", str(tmp_path / "p_no_trust")]
    ).exit_code == int(ExitCode.TRUST_DENIED)
    assert runner.invoke(
        plugins_app, ["check", str(plugin_spec), "-o", str(tmp_path / "p_no_trust")]
    ).exit_code == int(ExitCode.TRUST_DENIED)
    assert (
        runner.invoke(
            plugins_app, ["validate", str(plugin_spec), "--allow-bundled-hooks"]
        ).exit_code
        == 0
    )
    assert runner.invoke(
        plugins_app,
        ["check", str(plugin_spec), "-o", str(tmp_path / "p_missing_dir"), "--allow-bundled-hooks"],
    ).exit_code == int(ExitCode.DRIFT)

    # Schema -o symlink refusal on both CLIs
    sym_out = tmp_path / "sym_schema.json"
    sym_out.symlink_to(hook_spec)
    assert runner.invoke(hooks_app, ["schema", "-o", str(sym_out)]).exit_code == int(
        ExitCode.PATH_SAFETY
    )
    assert runner.invoke(plugins_app, ["schema", "-o", str(sym_out)]).exit_code == int(
        ExitCode.PATH_SAFETY
    )

    assert parse_harness_targets_csv("  ") is None
    assert parse_harness_targets_csv("claude, , claude") == (HarnessId.CLAUDE,)


def test_manifest_mcp_omits_disabled_servers_and_enforces_tool_filters() -> None:
    disabled_only = PluginManifestSpec(
        name=RawKebabSlug("disabled-kit"),
        version="1.0.0",
        description="Plugin whose declared MCP server is disabled.",
        formats=(PluginManifestFormat.CLAUDE, PluginManifestFormat.GEMINI_EXTENSION),
        emit_gemini_extension=True,
        mcp_servers=pmap_from(
            {
                RawMcpServerKey("off"): StdioMcpServer(
                    transport="stdio",
                    command=RawMcpCommandStr("qmd"),
                    enabled=False,
                ),
            }
        ),
    )
    disabled_by_path = {
        str(a.rel_path): json.loads(a.content.decode("utf-8"))
        for a in emit_plugin_manifests(disabled_only)
    }
    assert "mcpServers" not in disabled_by_path[".claude-plugin/plugin.json"]
    assert "mcpServers" not in disabled_by_path["gemini-extension.json"]

    gemini_and_kimi = PluginManifestSpec(
        name=RawKebabSlug("filtered-kit"),
        version="1.0.0",
        description="Plugin carrying per-server MCP tool filters.",
        formats=(
            PluginManifestFormat.GEMINI_EXTENSION,
            PluginManifestFormat.KIMI_ROOT,
        ),
        emit_gemini_extension=True,
        mcp_servers=pmap_from(
            {
                RawMcpServerKey("search"): StdioMcpServer(
                    transport="stdio",
                    command=RawMcpCommandStr("qmd"),
                    tool_filter=McpToolFilter(
                        enabled_tools=(RawMcpToolPattern("search"),),
                        disabled_tools=(RawMcpToolPattern("delete_*"),),
                    ),
                ),
                RawMcpServerKey("remote"): StreamableHttpMcpServer(
                    transport="http",
                    url="http://127.0.0.1:8181/mcp",
                    tool_filter=McpToolFilter(
                        disabled_tools=(RawMcpToolPattern("write_*"),),
                    ),
                ),
                RawMcpServerKey("disabled-srv"): StdioMcpServer(
                    transport="stdio",
                    command=RawMcpCommandStr("qmd"),
                    enabled=False,
                ),
            }
        ),
    )
    filtered_by_path = {
        str(a.rel_path): json.loads(a.content.decode("utf-8"))
        for a in emit_plugin_manifests(gemini_and_kimi)
    }
    gem_mcp = filtered_by_path["gemini-extension.json"]["mcpServers"]
    assert set(gem_mcp) == {"remote", "search"}
    assert gem_mcp["search"]["includeTools"] == ["search"]
    assert gem_mcp["search"]["excludeTools"] == ["delete_*"]
    assert "includeTools" not in gem_mcp["remote"]
    assert gem_mcp["remote"]["excludeTools"] == ["write_*"]

    kimi_mcp = filtered_by_path["kimi.plugin.json"]["mcpServers"]
    assert set(kimi_mcp) == {"remote", "search"}
    assert kimi_mcp["search"]["enabledTools"] == ["search"]
    assert kimi_mcp["search"]["disabledTools"] == ["delete_*"]

    agy_manifest = PluginManifestSpec(
        name=RawKebabSlug("agy-filtered"),
        version="1.0.0",
        description="Antigravity mutually exclusive filter projection.",
        formats=(PluginManifestFormat.ANTIGRAVITY_ROOT,),
        mcp_servers=pmap_from(
            {
                RawMcpServerKey("allow-only"): StdioMcpServer(
                    transport="stdio",
                    command=RawMcpCommandStr("qmd"),
                    tool_filter=McpToolFilter(enabled_tools=(RawMcpToolPattern("search"),)),
                ),
                RawMcpServerKey("deny-only"): StdioMcpServer(
                    transport="stdio",
                    command=RawMcpCommandStr("qmd"),
                    tool_filter=McpToolFilter(disabled_tools=(RawMcpToolPattern("drop"),)),
                ),
            }
        ),
    )
    agy_doc = json.loads(emit_plugin_manifests(agy_manifest)[0].content.decode("utf-8"))
    assert agy_doc["mcpServers"]["allow-only"]["enabled_tools"] == ["search"]
    assert agy_doc["mcpServers"]["deny-only"]["disabled_tools"] == ["drop"]

    agy_widening = PluginManifestSpec(
        name=RawKebabSlug("agy-widen"),
        version="1.0.0",
        description="Wildcard allowlist plus denylist cannot project losslessly to Antigravity.",
        formats=(PluginManifestFormat.ANTIGRAVITY_ROOT,),
        mcp_servers=pmap_from(
            {
                RawMcpServerKey("wide"): StdioMcpServer(
                    transport="stdio",
                    command=RawMcpCommandStr("qmd"),
                    tool_filter=McpToolFilter(
                        enabled_tools=(RawMcpToolPattern("search_*"),),
                        disabled_tools=(RawMcpToolPattern("search_secret"),),
                    ),
                ),
            }
        ),
    )
    with pytest.raises(DomainError) as agy_exc:
        emit_plugin_manifests(agy_widening)
    assert agy_exc.value.reason_code is ReasonCode.LOSSY_TOOL_FILTER

    copilot_allow = PluginManifestSpec(
        name=RawKebabSlug("copilot-allow"),
        version="1.0.0",
        description="Copilot allowlist serialization.",
        formats=(PluginManifestFormat.COPILOT_PRIMARY,),
        mcp_servers=pmap_from(
            {
                RawMcpServerKey("search"): StdioMcpServer(
                    transport="stdio",
                    command=RawMcpCommandStr("qmd"),
                    tool_filter=McpToolFilter(enabled_tools=(RawMcpToolPattern("search"),)),
                ),
            }
        ),
    )
    cop_doc = json.loads(emit_plugin_manifests(copilot_allow)[0].content.decode("utf-8"))
    assert cop_doc["mcpServers"]["search"]["tools"] == ["search"]

    for bad_fmt, bad_filter in (
        (
            PluginManifestFormat.COPILOT_PRIMARY,
            McpToolFilter(disabled_tools=(RawMcpToolPattern("delete"),)),
        ),
        (
            PluginManifestFormat.COPILOT_PRIMARY,
            McpToolFilter(enabled_tools=()),
        ),
        (
            PluginManifestFormat.CLAUDE,
            McpToolFilter(enabled_tools=(RawMcpToolPattern("search"),)),
        ),
        (
            PluginManifestFormat.CODEX,
            McpToolFilter(disabled_tools=(RawMcpToolPattern("delete"),)),
        ),
    ):
        bad_spec = PluginManifestSpec(
            name=RawKebabSlug("fail-closed-filter"),
            version="1.0.0",
            description="Fail-closed test.",
            formats=(bad_fmt,),
            mcp_servers=pmap_from(
                {
                    RawMcpServerKey("srv"): StdioMcpServer(
                        transport="stdio",
                        command=RawMcpCommandStr("qmd"),
                        tool_filter=bad_filter,
                    ),
                }
            ),
        )
        with pytest.raises(DomainError) as exc_info:
            emit_plugin_manifests(bad_spec)
        assert exc_info.value.reason_code is ReasonCode.LOSSY_TOOL_FILTER
