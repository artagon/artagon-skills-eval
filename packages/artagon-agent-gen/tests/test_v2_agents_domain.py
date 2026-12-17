"""Comprehensive unit, trust-introspection, schema-parity, and stateful tests for domain/hooks & domain/agents."""

from __future__ import annotations

import inspect
import json
import pkgutil
import subprocess
import types
import typing
from pathlib import Path
from types import UnionType
from typing import Annotated, Literal, Union, get_args, get_origin, get_type_hints

import jsonschema
import pytest
import yaml
from hypothesis import settings as hypothesis_settings, strategies as st
from hypothesis.stateful import RuleBasedStateMachine, invariant, rule
from pydantic import BaseModel, SecretStr, TypeAdapter, ValidationError

import artagon_agent_gen.domain.agents as domain_agents_pkg
import artagon_agent_gen.domain.hooks as domain_hooks_pkg
from artagon_agent_gen.domain.agents import (
    DEFAULT_DENY_GLOBS,
    AccessPolicy,
    AgentBuilder,
    AgentBundle,
    AgentTemplate,
    AntigravityTargetConfig,
    CaoProfileConfig,
    Capabilities,
    ClaudeCliJsonConfig,
    ClaudePluginConfig,
    ClaudeStandaloneConfig,
    ClaudeTargetConfig,
    CodebaseSearch,
    CodexDefaultPermissions,
    CodexFeaturesConfig,
    CodexInheritParentPermission,
    CodexPermissionModel,
    CodexSandboxPermission,
    CodexTargetConfig,
    CopilotTargetConfig,
    FileEdit,
    FileRead,
    FileWrite,
    FullWritePolicy,
    GeminiTargetConfig,
    KimiTargetConfig,
    MarkdownRoleBody,
    McpTool,
    MemoryAccess,
    NativeToolEscapeHatch,
    NtmLanesDefaults,
    NtmPersonaConfig,
    OpenCodeTargetConfig,
    ReadOnlyPolicy,
    RestrictedWritePolicy,
    RoleBody,
    RoleSection,
    ShellExec,
    StructuredRoleBody,
    SubagentSpawn,
    TemplateRoleBody,
    TodoManage,
    ToolCapability,
    WebFetch,
    WebSearch,
    agent,
    agent_bundle,
    capability_access,
    derive_cao_permission_mode,
    derive_claude_disallowed_tools,
    derive_codex_sandbox_mode,
    derive_opencode_permissions,
    enforce_agent_executable_trust,
    is_path_writable,
    merge_opencode_subagent_permissions,
    project_capabilities,
    project_claude_agent_hooks,
    project_legacy_kimi_capability,
    role_body_static_source_text,
    validate_codex_stdio_mcp_trust,
    validate_copilot_stdio_mcp_trust,
)
from artagon_agent_gen.domain.collections import pmap_from
from artagon_agent_gen.domain.config import ProjectScope, UserScope
from artagon_agent_gen.domain.errors import DomainError, ExitCode, ReasonCode
from artagon_agent_gen.domain.harnesses import (
    ACTIVE_AGENT_TARGETS,
    HARNESS_REGISTRY,
    HarnessId,
    HookTargetId,
)
from artagon_agent_gen.domain.hooks import (
    AgentHook,
    CanonicalHookEvent,
    ClaudeHookEvent,
    ClaudeNativeHookEvent,
    CommandHook,
    CopilotHookEvent,
    CopilotNativeHookEvent,
    CoreHookEvent,
    HookBundle,
    HookEventRef,
    HookHandler,
    HookRule,
    HttpHook,
    OperatorTrustContext,
    PromptHook,
    build_exit2_fail_closed_shim,
    hook_event_from_wire_name,
    list_supported_hook_event_refs,
    project_hook_bundle,
    project_hook_event_wire_name,
    project_hooks,
    require_hook_event_wire_name,
)
from artagon_agent_gen.domain.hooks.trust import mint_operator_trust_context
from artagon_agent_gen.domain.mcp import (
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
from artagon_agent_gen.domain.security import EnvRefValue, LiteralSecretValue
from artagon_agent_gen.shims.constants import NTM_MAX_PART_BYTES

TESTS_DIR = Path(__file__).resolve().parent
PACKAGE_ROOT = TESTS_DIR.parent
SCHEMAS_DIR = PACKAGE_ROOT / "src" / "artagon_agent_gen" / "data" / "schemas" / "providers"
QMD_AGENTS_YAML = TESTS_DIR / "fixtures" / "upstream" / "qmd_plugin" / "agent-gen" / "agents.yaml"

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


def _schema_hook_events(rel_path: str) -> set[str]:
    raw = json.loads((SCHEMAS_DIR / rel_path).read_text(encoding="utf-8"))
    return set(raw["properties"]["hooks"]["properties"].keys())


def _sample_cmd_hook(
    cmd: str = "scripts/lint-check.sh",
    args: tuple[str, ...] = (),
) -> CommandHook:
    return CommandHook(
        kind="command",
        command=RawMcpCommandStr(cmd),
        args=tuple(RawMcpArgStr(a) for a in args),
    )


def _sample_rule(
    *,
    event: HookEventRef | None = None,
    handler: HookHandler | None = None,
    matcher: str | None = "Bash",
    fail_closed: bool = False,
    timeout_sec: int | None = None,
) -> HookRule:
    return HookRule(
        event=event or CanonicalHookEvent(kind="canonical", event=CoreHookEvent.PRE_TOOL_USE),
        matcher=matcher,
        handler=handler or _sample_cmd_hook(),
        fail_closed=fail_closed,
        timeout_sec=timeout_sec,
    )


# ---------------------------------------------------------------------------
# 1. Hook Events Round-Trip & Wire Projection [SOL-3]
# ---------------------------------------------------------------------------


def test_hook_event_ref_round_trips_all_claude_codex_copilot_and_secondary_events() -> None:
    """All 30 Claude, 10 Codex, 13 Copilot, 6 Agy, 6 Kimi, 5 Grok events round-trip [SOL-3]."""
    claude_schema = _schema_hook_events("claude/hooks.derived.schema.json")
    codex_schema = _schema_hook_events("codex/hooks.derived.schema.json")
    copilot_profile_events = set(HARNESS_REGISTRY[HarnessId.COPILOT].hooks.events)  # type: ignore[union-attr]

    assert len(CoreHookEvent) == 16
    assert len(ClaudeNativeHookEvent) == 16
    assert len(CopilotNativeHookEvent) == 2

    target_expected: tuple[tuple[HookTargetId, set[str]], ...] = (
        (HarnessId.CLAUDE, claude_schema),
        (HarnessId.CODEX, codex_schema),
        (HarnessId.COPILOT, copilot_profile_events),
        (
            HarnessId.ANTIGRAVITY,
            {
                "SessionStart",
                "PreInvocation",
                "PostInvocation",
                "PreToolUse",
                "PostToolUse",
                "Stop",
            },
        ),
        (
            HarnessId.KIMI,
            {
                "SessionStart",
                "UserPromptSubmit",
                "PreToolUse",
                "PermissionRequest",
                "PostToolUse",
                "Stop",
            },
        ),
        (HarnessId.GROK, {"SessionStart", "UserPromptSubmit", "PreToolUse", "PostToolUse", "Stop"}),
    )

    for target, expected_wires in target_expected:
        refs = list_supported_hook_event_refs(target)
        projected_wires = {require_hook_event_wire_name(ref, target) for ref in refs}
        assert projected_wires == expected_wires
        for wire in expected_wires:
            ref = hook_event_from_wire_name(target, wire)
            assert project_hook_event_wire_name(ref, target) == wire

    claude_only = ClaudeHookEvent(kind="claude", event=ClaudeNativeHookEvent.TASK_COMPLETED)
    assert project_hook_event_wire_name(claude_only, HarnessId.CLAUDE) == "TaskCompleted"
    assert project_hook_event_wire_name(claude_only, HarnessId.CODEX) is None
    with pytest.raises(DomainError) as err:
        require_hook_event_wire_name(claude_only, HarnessId.CODEX)
    assert err.value.exit_code is ExitCode.POLICY

    copilot_only = CopilotHookEvent(kind="copilot", event=CopilotNativeHookEvent.ERROR_OCCURRED)
    assert project_hook_event_wire_name(copilot_only, HarnessId.COPILOT) == "errorOccurred"
    assert project_hook_event_wire_name(copilot_only, HarnessId.CLAUDE) is None

    with pytest.raises(DomainError) as unknown_err:
        hook_event_from_wire_name(HarnessId.CLAUDE, "NonExistentEvent")
    assert unknown_err.value.exit_code is ExitCode.VALIDATION


# ---------------------------------------------------------------------------
# 2. HookBundle Trust, Portable Ban, Fail Policy & ${user_config.*} [OPUS-1,2,4]
# ---------------------------------------------------------------------------


def test_hook_bundle_rejects_self_attested_trust_keys_and_enforces_operator_consent() -> None:
    """HookBundle rejects allow_bundled_hooks via extra='forbid'; projection requires consent [OPUS-1]."""
    valid_rule_dict = {
        "event": {"kind": "canonical", "event": "pre_tool_use"},
        "matcher": "Bash",
        "handler": {"kind": "command", "command": "scripts/guard.sh"},
    }
    for bad_key in ("allow_bundled_hooks", "trust_bundled_hooks"):
        with pytest.raises(ValidationError):
            HookBundle.model_validate(
                {"name": "demo-hooks", "rules": [valid_rule_dict], bad_key: True}
            )

    bundle = HookBundle(name=RawKebabSlug("demo-hooks"), rules=(_sample_rule(),))
    claude = HARNESS_REGISTRY[HarnessId.CLAUDE]

    with pytest.raises(DomainError) as denied:
        project_hook_bundle(
            bundle,
            bundle_sha256=_SHA_GOOD,
            profile=claude,
            scope=ProjectScope(kind="project"),
            trust=OperatorTrustContext(),
        )
    assert denied.value.exit_code is ExitCode.TRUST_DENIED
    assert denied.value.reason_code is ReasonCode.HOOK_TRUST_REQUIRED

    bad_allow = mint_operator_trust_context(
        hook_allowlist=pmap_from({RawKebabSlug("demo-hooks"): _SHA_BAD})
    )
    assert not bad_allow.is_hook_authorized(bundle_name=bundle.name, bundle_sha256=_SHA_GOOD)
    with pytest.raises(DomainError) as mismatch:
        project_hook_bundle(
            bundle,
            bundle_sha256=_SHA_GOOD,
            profile=claude,
            scope=ProjectScope(kind="project"),
            trust=bad_allow,
        )
    assert mismatch.value.exit_code is ExitCode.TRUST_DENIED

    good_allow = mint_operator_trust_context(
        hook_allowlist=pmap_from({RawKebabSlug("demo-hooks"): _SHA_GOOD})
    )
    projected = project_hook_bundle(
        bundle,
        bundle_sha256=_SHA_GOOD,
        profile=claude,
        scope=ProjectScope(kind="project"),
        trust=good_allow,
    )
    assert projected.trust_decision.source == "allowlist"
    assert projected.rules[0].wire_event == "PreToolUse"

    # Unconditional portable ban fires EVEN with trust_bundled_hooks=True
    with pytest.raises(DomainError) as portable_err:
        project_hook_bundle(
            bundle,
            bundle_sha256=_SHA_GOOD,
            profile=HARNESS_REGISTRY[HarnessId.AGENT_SKILLS],
            scope=ProjectScope(kind="project"),
            trust=mint_operator_trust_context(trust_bundled_hooks=True),
        )
    assert portable_err.value.exit_code is ExitCode.POLICY
    assert portable_err.value.reason_code is ReasonCode.PORTABLE_HOOKS_FORBIDDEN

    # Non-hook and non-active hook harnesses rejected fail-closed
    for unsup_id in (HarnessId.NTM, HarnessId.CURSOR):
        with pytest.raises(DomainError) as unsup_err:
            project_hook_bundle(
                bundle,
                bundle_sha256=_SHA_GOOD,
                profile=HARNESS_REGISTRY[unsup_id],
                scope=ProjectScope(kind="project"),
                trust=mint_operator_trust_context(trust_bundled_hooks=True),
            )
        assert unsup_err.value.exit_code is ExitCode.POLICY


def test_hook_fail_policy_claude_exit2_shim_kimi_ban_and_user_config_ban() -> None:
    """Verify Claude exit-2 shim, PromptHook rejection, Kimi POLICY ban, and ${user_config.*} ban [OPUS-4]."""
    trust_ok = mint_operator_trust_context(trust_bundled_hooks=True)
    claude = HARNESS_REGISTRY[HarnessId.CLAUDE]
    kimi = HARNESS_REGISTRY[HarnessId.KIMI]
    codex = HARNESS_REGISTRY[HarnessId.CODEX]
    copilot = HARNESS_REGISTRY[HarnessId.COPILOT]

    # Kimi fail_closed=True -> hard POLICY; fail_closed=False succeeds; timeout > 600 & prompt rejected
    with pytest.raises(DomainError) as kimi_err:
        project_hooks(
            (_sample_rule(fail_closed=True),),
            bundle_name=RawKebabSlug("sec"),
            bundle_sha256=None,
            profile=kimi,
            scope=UserScope(kind="user"),
            trust=trust_ok,
        )
    assert kimi_err.value.exit_code is ExitCode.POLICY
    assert kimi_err.value.reason_code is ReasonCode.FAIL_CLOSED_UNSUPPORTED

    kimi_ok = project_hooks(
        (_sample_rule(fail_closed=False, timeout_sec=30),),
        bundle_name=RawKebabSlug("sec"),
        bundle_sha256=None,
        profile=kimi,
        scope=UserScope(kind="user"),
        trust=trust_ok,
    )
    assert kimi_ok.rules[0].fail_closed_wrapped is False

    for bad_kimi_rule in (
        _sample_rule(timeout_sec=601),
        _sample_rule(handler=PromptHook(kind="prompt", prompt="Check")),
    ):
        with pytest.raises(DomainError) as kimi_bad:
            project_hooks(
                (bad_kimi_rule,),
                bundle_name=RawKebabSlug("sec"),
                bundle_sha256=None,
                profile=kimi,
                scope=UserScope(kind="user"),
                trust=trust_ok,
            )
        assert kimi_bad.value.exit_code is ExitCode.POLICY

    # Claude fail_closed=True on CommandHook -> deterministic exit-2 wrapper shim (with & without args)
    cmd_rule = _sample_rule(handler=_sample_cmd_hook("false"), fail_closed=True)
    claude_proj = project_hooks(
        (cmd_rule,),
        bundle_name=RawKebabSlug("sec"),
        bundle_sha256=None,
        profile=claude,
        scope=ProjectScope(kind="project"),
        trust=trust_ok,
    )
    assert claude_proj.rules[0].fail_closed_wrapped is True
    assert claude_proj.rules[0].effective_command is not None
    assert "exit 2" in claude_proj.rules[0].effective_command

    ok_shim = build_exit2_fail_closed_shim(_sample_cmd_hook("true"))
    fail_shim = build_exit2_fail_closed_shim(_sample_cmd_hook("false"))
    args_shim = build_exit2_fail_closed_shim(_sample_cmd_hook("test", ("-n", "")))
    assert subprocess.run(["/bin/sh", "-c", ok_shim], check=False).returncode == 0
    assert subprocess.run(["/bin/sh", "-c", fail_shim], check=False).returncode == 2
    assert subprocess.run(["/bin/sh", "-c", args_shim], check=False).returncode == 2

    # Claude fail_closed=True on PromptHook / AgentHook / HttpHook -> hard ExitCode.POLICY
    for handler in (
        PromptHook(kind="prompt", prompt="Check safety"),
        AgentHook(kind="agent", prompt="Audit tool call", agent=RawAgentSlug("auditor")),
        HttpHook(kind="http", url="https://hooks.example.invalid/check"),
    ):
        with pytest.raises(DomainError) as non_cmd_err:
            project_hooks(
                (_sample_rule(handler=handler, fail_closed=True),),
                bundle_name=RawKebabSlug("sec"),
                bundle_sha256=None,
                profile=claude,
                scope=ProjectScope(kind="project"),
                trust=trust_ok,
            )
        assert non_cmd_err.value.exit_code is ExitCode.POLICY
        assert non_cmd_err.value.reason_code is ReasonCode.FAIL_CLOSED_UNSUPPORTED

    # Claude ${user_config.*} ban in command and args
    for bad_handler in (
        _sample_cmd_hook("echo ${user_config.api_token}"),
        _sample_cmd_hook("check", ("--key=${user_config.secret}",)),
    ):
        with pytest.raises(DomainError) as uc_err:
            project_hooks(
                (_sample_rule(handler=bad_handler),),
                bundle_name=RawKebabSlug("sec"),
                bundle_sha256=None,
                profile=claude,
                scope=ProjectScope(kind="project"),
                trust=trust_ok,
            )
        assert uc_err.value.exit_code is ExitCode.POLICY

    # Codex & Copilot handler/matcher/fail-policy enforcement
    with pytest.raises(DomainError) as codex_fc:
        project_hooks(
            (_sample_rule(fail_closed=True),),
            bundle_name=RawKebabSlug("sec"),
            bundle_sha256=None,
            profile=codex,
            scope=ProjectScope(kind="project"),
            trust=trust_ok,
        )
    assert codex_fc.value.reason_code is ReasonCode.FAIL_CLOSED_UNSUPPORTED

    for bad_codex_rule in (
        _sample_rule(matcher=None),
        _sample_rule(
            event=CanonicalHookEvent(kind="canonical", event=CoreHookEvent.SESSION_START),
            matcher="*",
        ),
        _sample_rule(handler=HttpHook(kind="http", url="https://hooks.example.invalid/v1")),
    ):
        with pytest.raises(DomainError) as codex_err:
            project_hooks(
                (bad_codex_rule,),
                bundle_name=RawKebabSlug("sec"),
                bundle_sha256=None,
                profile=codex,
                scope=ProjectScope(kind="project"),
                trust=trust_ok,
            )
        assert codex_err.value.exit_code is ExitCode.POLICY

    with pytest.raises(DomainError) as cop_agent_err:
        project_hooks(
            (_sample_rule(handler=AgentHook(kind="agent", prompt="Review")),),
            bundle_name=RawKebabSlug("sec"),
            bundle_sha256=None,
            profile=copilot,
            scope=ProjectScope(kind="project"),
            trust=trust_ok,
        )
    assert cop_agent_err.value.exit_code is ExitCode.POLICY

    cop_ok = project_hooks(
        (_sample_rule(),),
        bundle_name=RawKebabSlug("sec"),
        bundle_sha256=None,
        profile=copilot,
        scope=ProjectScope(kind="project"),
        trust=trust_ok,
    )
    assert cop_ok.rules[0].wire_event == "preToolUse"
    assert cop_ok.warnings


def test_hook_project_scope_literal_secrets_and_duplicate_http_headers() -> None:
    """ProjectScope forbids LiteralSecretValue in CommandHook env & HttpHook headers."""
    trust_ok = mint_operator_trust_context(trust_bundled_hooks=True)
    claude = HARNESS_REGISTRY[HarnessId.CLAUDE]
    lit = LiteralSecretValue(kind="literal_secret", value=SecretStr("secret-123"))

    for secret_handler in (
        CommandHook(
            kind="command",
            command=RawMcpCommandStr("guard"),
            env=pmap_from({RawEnvVarName("API_KEY"): lit}),
        ),
        HttpHook(
            kind="http",
            url="https://hooks.example.invalid/v1",
            headers=pmap_from({RawMcpHeaderName("X-Api-Key"): lit}),
        ),
    ):
        with pytest.raises(DomainError) as sec_err:
            project_hooks(
                (_sample_rule(handler=secret_handler),),
                bundle_name=RawKebabSlug("sec"),
                bundle_sha256=None,
                profile=claude,
                scope=ProjectScope(kind="project"),
                trust=trust_ok,
            )
        assert sec_err.value.reason_code is ReasonCode.LITERAL_SECRET_FORBIDDEN

    with pytest.raises(ValidationError):
        HttpHook(
            kind="http",
            url="https://hooks.example.invalid/v1",
            headers=pmap_from(
                {
                    RawMcpHeaderName("X-Token"): EnvRefValue(
                        kind="env_ref",
                        env_var=RawEnvVarName("TOK_A"),
                    ),
                    RawMcpHeaderName("x-token"): EnvRefValue(
                        kind="env_ref",
                        env_var=RawEnvVarName("TOK_B"),
                    ),
                }
            ),
        )


# ---------------------------------------------------------------------------
# 3. Trust-Gate Introspection Across ALL Models in domain/hooks & domain/agents [OPUS-1,2]
# ---------------------------------------------------------------------------


def _iter_domain_models(root_pkg: types.ModuleType) -> list[type[BaseModel]]:
    found: dict[tuple[str, str], type[BaseModel]] = {}
    packages = [root_pkg]
    for mod_info in pkgutil.walk_packages(root_pkg.__path__, prefix=f"{root_pkg.__name__}."):
        packages.append(__import__(mod_info.name, fromlist=["*"]))
    for mod in packages:
        for _, obj in inspect.getmembers(mod, inspect.isclass):
            if (
                issubclass(obj, BaseModel)
                and obj is not BaseModel
                and obj.__module__.startswith(root_pkg.__name__)
            ):
                found[(obj.__module__, obj.__qualname__)] = obj
    return [found[k] for k in sorted(found)]


def _annotation_contains_targets(
    annotation: object,
    targets: tuple[object, ...],
    seen: set[int] | None = None,
) -> set[str]:
    visited = set() if seen is None else seen
    if id(annotation) in visited:
        return set()
    visited.add(id(annotation))

    hits: set[str] = set()
    for target in targets:
        if annotation is target:
            hits.add(getattr(target, "__name__", str(target)))
    if isinstance(annotation, typing.TypeAliasType):
        hits.update(_annotation_contains_targets(annotation.__value__, targets, visited))
    origin = get_origin(annotation)
    if origin in (Annotated, Union, UnionType) or origin is not None:
        for arg in get_args(annotation):
            hits.update(_annotation_contains_targets(arg, targets, visited))
    return hits


def _scan_models_for_trust_and_carriers(
    models: list[type[BaseModel]],
) -> tuple[set[tuple[str, str]], set[tuple[str, str]]]:
    hook_carriers: set[tuple[str, str]] = set()
    command_carriers: set[tuple[str, str]] = set()
    for model_cls in models:
        for field_name, info in model_cls.model_fields.items():
            candidates = {field_name.lower()}
            if isinstance(info.alias, str):
                candidates.add(info.alias.lower())
            for cand in candidates:
                assert not any(tok in cand for tok in _FORBIDDEN_TRUST_TOKENS), (
                    f"Forbidden self-attested trust field {model_cls.__name__}.{field_name}"
                )
        for field_name, ann in get_type_hints(model_cls, include_extras=True).items():
            if _annotation_contains_targets(ann, (HookRule, HookHandler)):
                hook_carriers.add((model_cls.__name__, field_name))
            if _annotation_contains_targets(ann, (RawMcpCommandStr, StdioMcpServer)):
                command_carriers.add((model_cls.__name__, field_name))
    return hook_carriers, command_carriers


def test_trust_gate_introspection_all_hooks_and_agents_models() -> None:
    """Recursively inspect EVERY model under domain/hooks and domain/agents [OPUS-1,2] [SOL-1]."""
    models = _iter_domain_models(domain_hooks_pkg) + _iter_domain_models(domain_agents_pkg)
    assert len(models) >= 35

    hook_carriers, command_carriers = _scan_models_for_trust_and_carriers(models)
    assert hook_carriers == {
        ("ClaudeCliJsonConfig", "hooks"),
        ("ClaudeStandaloneConfig", "hooks"),
        ("HookBundle", "rules"),
        ("HookRule", "handler"),
    }
    assert command_carriers == {
        ("CaoProfileConfig", "mcp_servers"),
        ("CodexTargetConfig", "mcp_servers"),
        ("CommandHook", "command"),
        ("CopilotTargetConfig", "mcp_servers"),
    }

    denied_ctx = OperatorTrustContext()
    allowed_ctx = mint_operator_trust_context(
        trust_bundled_hooks=True, trust_project_stdio_mcp=True
    )
    sample_hook = _sample_rule()

    claude_carriers: tuple[ClaudeTargetConfig, ...] = (
        ClaudeStandaloneConfig(scope="project", hooks=(sample_hook,)),
        ClaudeStandaloneConfig(scope="user", hooks=(sample_hook,)),
        ClaudeCliJsonConfig(scope="cli_json", hooks=(sample_hook,)),
    )
    for claude_cfg in claude_carriers:
        with pytest.raises(DomainError) as err:
            project_claude_agent_hooks(
                claude_cfg,
                bundle_name=RawKebabSlug("demo"),
                bundle_sha256=_SHA_GOOD,
                trust=denied_ctx,
            )
        assert err.value.exit_code is ExitCode.TRUST_DENIED
        assert err.value.reason_code is ReasonCode.HOOK_TRUST_REQUIRED

        tmpl = (
            agent("sec-auditor", "Read-only auditor")
            .with_markdown("# Auditor\n\nInspect safely.")
            .with_claude(claude_cfg)
            .build()
        )
        ok_proj = enforce_agent_executable_trust(
            tmpl,
            bundle_name=RawKebabSlug("demo"),
            bundle_sha256=_SHA_GOOD,
            trust=allowed_ctx,
        )
        assert ok_proj is not None
        assert len(ok_proj.rules) == 1

    # Plugin Claude config carries zero hooks -> returns None without trust requirement
    assert (
        project_claude_agent_hooks(
            ClaudePluginConfig(scope="plugin"),
            bundle_name=RawKebabSlug("demo"),
            bundle_sha256=_SHA_GOOD,
            trust=denied_ctx,
        )
        is None
    )

    stdio_srv = StdioMcpServer(transport="stdio", command=RawMcpCommandStr("ast-grep-mcp"))
    mcp_map = pmap_from({RawMcpServerKey("ast-grep"): stdio_srv})
    for tmpl in (
        agent("codex-a", "Codex agent")
        .with_markdown("# Codex\n\nRead-only.")
        .with_codex(CodexTargetConfig(scope="project", mcp_servers=mcp_map))
        .build(),
        agent("cop-a", "Copilot agent")
        .with_markdown("# Copilot\n\nRead-only.")
        .with_copilot(CopilotTargetConfig(scope="project", mcp_servers=mcp_map))
        .build(),
        agent("cao-a", "CAO agent")
        .with_markdown("# CAO\n\nRead-only.")
        .with_cao(CaoProfileConfig(provider="claude_code", mcp_servers=mcp_map))
        .build(),
    ):
        with pytest.raises(DomainError) as mcp_err:
            enforce_agent_executable_trust(
                tmpl,
                bundle_name=RawKebabSlug("demo"),
                bundle_sha256=_SHA_GOOD,
                trust=denied_ctx,
            )
        assert mcp_err.value.exit_code is ExitCode.TRUST_DENIED
        assert mcp_err.value.reason_code is ReasonCode.STDIO_MCP_TRUST_REQUIRED
        assert (
            enforce_agent_executable_trust(
                tmpl,
                bundle_name=RawKebabSlug("demo"),
                bundle_sha256=_SHA_GOOD,
                trust=allowed_ctx,
            )
            is None
        )

    # User-scope Codex & Copilot stdio MCP do not trigger project-scope trust denial
    validate_codex_stdio_mcp_trust(
        CodexTargetConfig(scope="user", mcp_servers=mcp_map),
        trust=denied_ctx,
    )
    validate_copilot_stdio_mcp_trust(
        CopilotTargetConfig(scope="user", mcp_servers=mcp_map),
        trust=denied_ctx,
    )


# ---------------------------------------------------------------------------
# 4. Untagged Discriminated Union Negatives & Numeric Bool Guards [SOL-7,14]
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("union_type", "untagged_payload"),
    [
        pytest.param(RoleBody, {"markdown": "# Missing kind"}, id="role-body-markdown"),
        pytest.param(RoleBody, {"intro": "Missing kind"}, id="role-body-structured"),
        pytest.param(RoleBody, {"template": "{{ agent.slug }}"}, id="role-body-template"),
        pytest.param(
            CodexPermissionModel,
            {"sandbox_mode": "read-only"},
            id="codex-perm-sandbox",
        ),
        pytest.param(
            CodexPermissionModel,
            {"writable_roots": ["src/**"]},
            id="codex-perm-default",
        ),
        pytest.param(AccessPolicy, {"allow_read_only_shell": True}, id="access-policy-ro"),
        pytest.param(AccessPolicy, {"writable_globs": ["src/**"]}, id="access-policy-restricted"),
        pytest.param(ToolCapability, {}, id="tool-cap-empty"),
        pytest.param(ToolCapability, {"server": "qmd", "tool_or_glob": "query"}, id="tool-cap-mcp"),
        pytest.param(ClaudeTargetConfig, {"model": "inherit"}, id="claude-missing-scope"),
        pytest.param(HookEventRef, {"event": "pre_tool_use"}, id="hook-event-missing-kind"),
        pytest.param(HookHandler, {"command": "echo hi"}, id="hook-handler-missing-kind"),
    ],
)
def test_untagged_discriminated_unions_rejected_by_pydantic_and_json_schema(
    union_type: object,
    untagged_payload: dict[str, object],
) -> None:
    """Missing discriminator tags fail BOTH Pydantic and Draft 2020-12 Schema [SOL-7]."""
    adapter: TypeAdapter[object] = TypeAdapter(union_type)
    with pytest.raises(ValidationError):
        adapter.validate_python(untagged_payload)
    schema = adapter.json_schema(mode="validation")
    jsonschema.Draft202012Validator.check_schema(schema)
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.Draft202012Validator(schema).validate(untagged_payload)


def test_numeric_literal_and_strict_int_bool_guards() -> None:
    """Boolean values fail numeric Literal[2,3,4] and StrictInt bounded fields [SOL-14]."""
    for bad_bool in (True, False):
        with pytest.raises(ValidationError):
            RoleSection.model_validate({"heading": "H", "level": bad_bool, "content": "Body"})
        with pytest.raises(ValidationError):
            ClaudePluginConfig.model_validate({"scope": "plugin", "maxTurns": bad_bool})
        with pytest.raises(ValidationError):
            NtmPersonaConfig.model_validate({"max_part_bytes": bad_bool})
        with pytest.raises(ValidationError):
            CopilotTargetConfig.model_validate({"max_body_chars": bad_bool})
        with pytest.raises(ValidationError):
            CaoProfileConfig.model_validate({"kimiSwarmMaxConcurrency": bad_bool})
        with pytest.raises(ValidationError):
            HookRule.model_validate(
                {
                    "event": {"kind": "canonical", "event": "pre_tool_use"},
                    "handler": {"kind": "command", "command": "guard"},
                    "timeout_sec": bad_bool,
                }
            )
    assert RoleSection(heading="H", level=3, content="Body").level == 3
    with pytest.raises(ValidationError):
        StructuredRoleBody(kind="structured")
    structured = StructuredRoleBody(
        kind="structured",
        title="Guide",
        intro="Overview",
        sections=(RoleSection(heading="Step 1", level=3, content="Verify."),),
    )
    assert "# Guide" in role_body_static_source_text(structured)
    assert "### Step 1" in role_body_static_source_text(structured)


# ---------------------------------------------------------------------------
# 5. OpenCode Multi-SubagentSpawn Fix & Deny-First AccessPolicy [ASTRA-6]
# ---------------------------------------------------------------------------


def test_opencode_multi_subagent_spawn_merges_all_entries_deterministically() -> None:
    """OpenCode merges ALL SubagentSpawn entries across indices (fixing legacy index-0 bug)."""
    caps = (
        FileRead(kind="file_read"),
        ShellExec(kind="shell_exec", mode="read_only"),
        SubagentSpawn(kind="subagent_spawn", allowed_agents=(RawAgentSlug("zebra"),)),
        SubagentSpawn(
            kind="subagent_spawn",
            allowed_agents=(RawAgentSlug("alpha"), RawAgentSlug("zebra")),
        ),
        SubagentSpawn(kind="subagent_spawn", allowed_agents=(RawAgentSlug("beta"),)),
    )
    merged = merge_opencode_subagent_permissions(caps)
    assert merged == pmap_from({"alpha": "allow", "beta": "allow", "zebra": "allow"})

    perms_ro = derive_opencode_permissions(
        caps, ReadOnlyPolicy(kind="read_only", allow_read_only_shell=False)
    )
    assert perms_ro["task"] == pmap_from({"alpha": "allow", "beta": "allow", "zebra": "allow"})
    assert perms_ro["edit"] == "deny"
    assert perms_ro["bash"] == "deny"

    perms_rw_restricted = derive_opencode_permissions(
        caps,
        RestrictedWritePolicy(
            kind="restricted_write",
            writable_globs=(RawSafeRelPath("src/**"),),
            allow_shell_write=False,
        ),
    )
    assert perms_rw_restricted["edit"] == "allow"
    assert perms_rw_restricted["bash"] == "ask"

    perms_full = derive_opencode_permissions(caps, FullWritePolicy(kind="full_write"))
    assert perms_full["edit"] == "allow"

    mixed = (*caps, SubagentSpawn(kind="subagent_spawn", allowed_agents=()))
    assert merge_opencode_subagent_permissions(mixed) == "allow"
    assert merge_opencode_subagent_permissions((FileRead(kind="file_read"),)) is None


def test_capabilities_projection_and_access_classification() -> None:
    """All core & extended ToolCapability variants project cleanly across all 9 targets."""
    cap_set = (
        Capabilities.read_only_fs()
        | Capabilities.codebase_search()
        | Capabilities.todo()
        | Capabilities.memory(access="read")
        | Capabilities.web()
        | Capabilities.shell_ro("pytest")
        | Capabilities.mcp("qmd", "query")
        | Capabilities.subagents("helper")
        | Capabilities.user_prompt()
        | Capabilities.native(HarnessId.CLAUDE, "LSP")
    )
    assert len(cap_set) == 14
    assert len(cap_set | FileRead(kind="file_read")) == 14
    assert len(Capabilities.read_write_fs() | Capabilities.shell_rw("git")) == 7
    assert len(Capabilities.of(FileRead(kind="file_read"))) == 1
    assert len(list(cap_set)) == 14

    for target in ACTIVE_AGENT_TARGETS:
        projected = project_capabilities(cap_set, target)
        assert isinstance(projected, tuple)

    claude_tools = project_capabilities(cap_set, HarnessId.CLAUDE)
    assert {"Read", "Glob", "Grep", "TodoWrite", "Bash", "mcp__qmd__query", "LSP"} <= set(
        claude_tools
    )
    assert "qmd/query" in project_capabilities(cap_set, HarnessId.COPILOT)
    assert "qmd_query" in project_capabilities(cap_set, HarnessId.OPENCODE)
    assert "mcp_qmd_query" in project_capabilities(cap_set, HarnessId.GEMINI)
    assert "@qmd/query" in project_capabilities(cap_set, HarnessId.CAO)
    assert "@qmd" in project_capabilities(Capabilities.mcp("qmd"), HarnessId.CAO)
    assert project_capabilities(cap_set, HarnessId.CODEX) == ()
    assert project_capabilities(cap_set, HarnessId.NTM) == ()

    # Legacy Kimi mapping and access classification
    assert capability_access(FileWrite(kind="file_write")) == "write"
    assert capability_access(FileEdit(kind="file_edit")) == "write"
    assert capability_access(CodebaseSearch(kind="codebase_search")) == "read"
    assert capability_access(TodoManage(kind="todo_manage")) == "read"
    assert capability_access(MemoryAccess(kind="memory_access", access="write")) == "write"
    assert capability_access(WebSearch(kind="web_search")) == "read"
    assert capability_access(WebFetch(kind="web_fetch")) == "read"
    assert (
        capability_access(McpTool(kind="mcp_tool", server=RawMcpServerKey("qmd"), access="write"))
        == "write"
    )
    assert project_legacy_kimi_capability(FileRead(kind="file_read")) == (
        "kimi_cli.tools.file:ReadFile",
    )
    assert project_legacy_kimi_capability(ShellExec(kind="shell_exec")) == (
        "kimi_cli.tools.shell:Shell",
    )
    assert project_legacy_kimi_capability(SubagentSpawn(kind="subagent_spawn")) == (
        "kimi_cli.tools.multiagent:Task",
    )
    assert project_legacy_kimi_capability(MemoryAccess(kind="memory_access")) == ()
    assert project_legacy_kimi_capability(
        NativeToolEscapeHatch(kind="native_tool", harness=HarnessId.KIMI, raw_name="KimiCustom")
    ) == ("KimiCustom",)


def test_access_policy_deny_first_globs_and_capability_guards() -> None:
    """Deny-first shims/glob.py evaluation and capability/override policy guards [ASTRA-6]."""
    restricted = RestrictedWritePolicy(
        kind="restricted_write",
        writable_globs=(RawSafeRelPath("src/**"), RawSafeRelPath("tests/**")),
        deny_globs=(
            *DEFAULT_DENY_GLOBS,
            RawSafeRelPath("src/secrets/**"),
            RawSafeRelPath("**/*.pem"),
        ),
    )
    assert is_path_writable(restricted, "src") is True
    assert is_path_writable(restricted, "src/app.py") is True
    assert is_path_writable(restricted, "tests/unit/test_a.py") is True
    assert is_path_writable(restricted, "src/secrets") is False
    assert is_path_writable(restricted, "src/secrets/token.txt") is False
    assert is_path_writable(restricted, "root.pem") is False
    assert is_path_writable(restricted, "src/tls/cert.pem") is False
    assert is_path_writable(restricted, ".git/config") is False
    assert is_path_writable(restricted, "docs/readme.md") is False
    assert is_path_writable(restricted, "../escape.py") is False
    assert is_path_writable(restricted, "/etc/passwd") is False

    ro = ReadOnlyPolicy(
        kind="read_only",
        allow_scratch_reports=(RawSafeRelPath("scratch/**"), RawSafeRelPath(".git/**")),
    )
    assert is_path_writable(ro, "scratch/report.md") is True
    assert is_path_writable(ro, "src/app.py") is False
    assert is_path_writable(ro, ".git/HEAD") is False

    fw = FullWritePolicy(kind="full_write")
    assert is_path_writable(fw, "docs/guide.md") is True
    assert is_path_writable(fw, ".claude/settings.json") is False

    # Writable policy forbids read_write shell, write MCP, and write native tool when disabled
    for bad_cap in (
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
            raw_name="Mutator",
            access="write",
        ),
    ):
        with pytest.raises(ValidationError):
            (
                agent("scoped-a", "Scoped engineer")
                .restricted_write("src/**", allow_shell_write=False, allow_destructive_mcp=False)
                .with_capabilities((bad_cap,))
                .with_markdown("# Scoped\n\nEdit safely.")
                .build()
            )

    # ReadOnlyPolicy cross-field override rejections across Claude, Codex, Antigravity, CAO
    bad_overrides = (
        agent("ro-codex-sb", "RO")
        .with_markdown("# RO\n\nBody.")
        .with_codex(
            CodexTargetConfig(
                scope="plugin_staged",
                permissions=CodexSandboxPermission(kind="sandbox", sandbox_mode="workspace-write"),
            )
        ),
        agent("ro-codex-def", "RO")
        .with_markdown("# RO\n\nBody.")
        .with_codex(
            CodexTargetConfig(
                scope="project",
                permissions=CodexDefaultPermissions(
                    kind="default_permissions",
                    writable_roots=(RawSafeRelPath("src/**"),),
                ),
            )
        ),
        agent("ro-claude", "RO")
        .with_markdown("# RO\n\nBody.")
        .with_claude(ClaudeStandaloneConfig(scope="project", permission_mode="acceptEdits")),
        agent("ro-agy-eager", "RO")
        .with_markdown("# RO\n\nBody.")
        .with_antigravity(
            AntigravityTargetConfig(scope="workspace", command_execution_policy="eager")
        ),
        agent("ro-agy-noshell", "RO")
        .read_only(allow_read_only_shell=False)
        .with_markdown("# RO\n\nBody.")
        .with_antigravity(
            AntigravityTargetConfig(scope="workspace", command_execution_policy="auto")
        ),
        agent("ro-cao-perm", "RO")
        .with_markdown("# RO\n\nBody.")
        .with_cao(CaoProfileConfig(permission_mode="acceptEdits")),
        agent("ro-cao-codex", "RO")
        .with_markdown("# RO\n\nBody.")
        .with_cao(CaoProfileConfig(codex_config=pmap_from({"sandbox_mode": "workspace-write"}))),
        agent("ro-cao-tools", "RO")
        .with_markdown("# RO\n\nBody.")
        .with_cao(CaoProfileConfig(allowed_tools_extra=("fs_write",))),
        agent("ro-cao-bash", "RO")
        .read_only(allow_read_only_shell=False)
        .with_markdown("# RO\n\nBody.")
        .with_cao(CaoProfileConfig(allowed_tools_extra=("execute_bash",))),
    )
    for bad_builder in bad_overrides:
        with pytest.raises(ValidationError):
            bad_builder.build()


# ---------------------------------------------------------------------------
# 6. Per-Target Invariants, Spec Validation & Real QMD v2 Bundle Parity
# ---------------------------------------------------------------------------


def test_target_configs_structural_invariants_and_builder_fluent_methods() -> None:
    """Verify Claude, Codex, Copilot, Agy, Kimi/OpenCode/Gemini, NTM, and CAO invariants."""
    for bad_field, val in (
        ("permissionMode", "plan"),
        ("mcpServers", ["qmd"]),
        ("hooks", []),
        ("initialPrompt", "hello"),
    ):
        with pytest.raises(ValidationError):
            ClaudePluginConfig.model_validate({"scope": "plugin", bad_field: val})
    with pytest.raises(ValidationError):
        ClaudeCliJsonConfig.model_validate({"scope": "cli_json", "color": "red"})
    with pytest.raises(ValidationError):
        ClaudePluginConfig(scope="plugin", skills=tuple(RawKebabSlug(f"s-{i}") for i in range(33)))
    with pytest.raises(ValidationError):
        ClaudePluginConfig(scope="plugin", skills=(RawKebabSlug("dup"), RawKebabSlug("dup")))

    assert isinstance(
        TypeAdapter(CodexPermissionModel).validate_python({"kind": "inherit_parent"}),
        CodexInheritParentPermission,
    )
    lit = LiteralSecretValue(kind="literal_secret", value=SecretStr("tok-secret"))
    with pytest.raises(ValidationError):
        CodexTargetConfig.model_validate({"tools": ["Bash"]})
    with pytest.raises(ValidationError):
        CodexTargetConfig(scope="plugin_staged", model="gpt-5.4")
    with pytest.raises(ValidationError):
        CodexTargetConfig(scope="plugin_staged", emit_skill_sidecar=True)
    with pytest.raises(ValidationError):
        CodexTargetConfig(
            scope="project",
            mcp_servers=pmap_from(
                {
                    RawMcpServerKey("ev"): SseMcpServer(
                        transport="sse",
                        url="https://events.example.invalid/sse",
                    )
                }
            ),
        )
    with pytest.raises(ValidationError):
        CodexTargetConfig(
            scope="project",
            mcp_servers=pmap_from(
                {
                    RawMcpServerKey("srv"): StdioMcpServer(
                        transport="stdio",
                        command=RawMcpCommandStr("srv"),
                        env=pmap_from({RawEnvVarName("K"): lit}),
                    )
                }
            ),
        )

    with pytest.raises(ValidationError):
        CopilotTargetConfig.model_validate({"infer": True})
    with pytest.raises(ValidationError):
        CopilotTargetConfig(
            scope="plugin",
            mcp_servers=pmap_from(
                {
                    RawMcpServerKey("qmd"): StreamableHttpMcpServer(
                        transport="http",
                        url="http://127.0.0.1:8181/mcp",
                    )
                }
            ),
        )
    with pytest.raises(ValidationError):
        CopilotTargetConfig(
            scope="project",
            mcp_servers=pmap_from(
                {
                    RawMcpServerKey("qmd"): StreamableHttpMcpServer(
                        transport="http",
                        url="http://127.0.0.1:8181/mcp",
                        headers=pmap_from({RawMcpHeaderName("X-Key"): lit}),
                    )
                }
            ),
        )

    with pytest.raises(ValidationError):
        AntigravityTargetConfig(scope="plugin", emit_tools=True)
    with pytest.raises(ValidationError):
        OpenCodeTargetConfig(color="not-a-color")
    with pytest.raises(ValidationError):
        OpenCodeTargetConfig.model_validate({"temperature": float("nan")})
    with pytest.raises(ValidationError):
        GeminiTargetConfig(kind="remote")

    with pytest.raises(ValidationError):
        NtmPersonaConfig(max_part_bytes=NTM_MAX_PART_BYTES + 1)
    with pytest.raises(ValidationError):
        NtmPersonaConfig(agent_type="agy", model="opus")
    with pytest.raises(ValidationError):
        NtmPersonaConfig.model_validate({"role_slug": "none"})
    with pytest.raises(ValidationError):
        NtmLanesDefaults(key="agy", model="opus")
    with pytest.raises(ValidationError):
        NtmLanesDefaults(append_texts=("Send ACK via Agent Mail",))
    with pytest.raises(ValidationError):
        (
            agent("ntm-bad", "Oversized NTM persona")
            .with_markdown("x" * (NTM_MAX_PART_BYTES + 10))
            .with_targets(HarnessId.NTM)
            .build()
        )
    with pytest.raises(ValidationError):
        (
            agent("ntm-proto", "Protocol token leak")
            .with_markdown("Call fetch_inbox to poll mail.")
            .with_targets(HarnessId.NTM)
            .build()
        )

    # Builder without body raises ValueError; fluent target setters work cleanly
    with pytest.raises(ValueError, match="requires a body"):
        agent("no-body", "Missing body").build()

    full_tmpl = (
        agent("multi-target", "Exercises all fluent setters")
        .with_policy(ReadOnlyPolicy(kind="read_only"))
        .with_capabilities(Capabilities.read_only_fs())
        .with_markdown("# Multi\n\nInspect all targets.")
        .with_kimi(KimiTargetConfig(emit_standalone_md=True))
        .with_opencode(OpenCodeTargetConfig(color="#2E8B57"))
        .with_gemini(GeminiTargetConfig(kind="local"))
        .with_ntm(NtmPersonaConfig(emit_part=True))
        .build()
    )
    assert HarnessId.KIMI in full_tmpl.targets
    assert HarnessId.OPENCODE in full_tmpl.targets
    assert HarnessId.GEMINI in full_tmpl.targets
    assert HarnessId.NTM in full_tmpl.targets


def test_cao_v254_mcp_and_spec_target_validation_edges() -> None:
    """Verify CAO v2.5.4 MCP provider/secret/header guards and AgentTemplate target validation."""
    lit = LiteralSecretValue(kind="literal_secret", value=SecretStr("inline-secret"))

    with pytest.raises(ValidationError):
        CaoProfileConfig.model_validate({"autoApproveTools": ["fs_read"]})
    with pytest.raises(ValidationError):
        CaoProfileConfig.model_validate({"x-cao-source-stem": "foo"})
    with pytest.raises(ValidationError):
        CaoProfileConfig.model_validate({"name_override": "Worker-abc-1234"})
    with pytest.raises(ValidationError):
        CaoProfileConfig(codex_config=pmap_from({"bad key!": "x"}))
    with pytest.raises(ValidationError):
        CaoProfileConfig(
            provider="codex",
            permission_mode="plan",
            codex_config=pmap_from({"default_tools_approval_mode": "never"}),
        )

    bad_cao_configs = (
        # Literal secret in stdio env
        CaoProfileConfig.model_validate,
        # Checked via helper payloads below
    )
    _ = bad_cao_configs
    for payload in (
        {
            "provider": "claude_code",
            "mcpServers": {
                "s": {
                    "transport": "stdio",
                    "command": "x",
                    "env": {"K": {"kind": "literal_secret", "value": "v"}},
                }
            },
        },
        {
            "provider": "kiro_cli",
            "mcpServers": {"h": {"transport": "http", "url": "https://api.example.invalid/mcp"}},
        },
        {
            "provider": "codex",
            "mcpServers": {"e": {"transport": "sse", "url": "https://api.example.invalid/sse"}},
        },
        {
            "provider": "kimi_cli",
            "mcpServers": {
                "h": {
                    "transport": "http",
                    "url": "https://api.example.invalid/mcp",
                    "headers": {"X-Key": {"kind": "env_ref", "env_var": "MY_KEY"}},
                }
            },
        },
        {
            "provider": "claude_code",
            "mcpServers": {
                "ops": {
                    "transport": "http",
                    "url": "http://127.0.0.1:8000/mcp/ops",
                    "headers": {"Authorization": {"kind": "env_ref", "env_var": "MY_TOKEN"}},
                }
            },
        },
        {
            "provider": "claude_code",
            "mcpServers": {
                "ops": {
                    "transport": "http",
                    "url": "http://127.0.0.1:8000/mcp/ops",
                    "bearerTokenEnvVar": "MY_TOKEN",
                }
            },
        },
        {
            "provider": "claude_code",
            "mcpServers": {
                "ext": {
                    "transport": "http",
                    "url": "https://api.example.invalid/mcp",
                    "bearerTokenEnvVar": "CAO_INTERNAL",
                }
            },
        },
        {
            "provider": "claude_code",
            "mcpServers": {
                "ext": {
                    "transport": "http",
                    "url": "https://api.example.invalid/mcp",
                    "headers": {"X-Key": {"kind": "env_ref", "env_var": "CAO_INTERNAL"}},
                }
            },
        },
    ):
        with pytest.raises(ValidationError):
            CaoProfileConfig.model_validate(payload)

    with pytest.raises(ValidationError):
        CaoProfileConfig(
            provider="claude_code",
            mcp_servers=pmap_from(
                {
                    RawMcpServerKey("ext"): StreamableHttpMcpServer(
                        transport="http",
                        url="https://api.example.invalid/mcp",
                        headers=pmap_from({RawMcpHeaderName("X-Key"): lit}),
                    )
                }
            ),
        )
    with pytest.raises(ValidationError):
        CaoProfileConfig(
            provider="claude_code",
            mcp_servers=pmap_from(
                {
                    RawMcpServerKey("many"): StreamableHttpMcpServer(
                        transport="http",
                        url="https://api.example.invalid/mcp",
                        headers=pmap_from(
                            {
                                RawMcpHeaderName(f"X-H-{i}"): EnvRefValue(
                                    kind="env_ref",
                                    env_var=RawEnvVarName(f"V_{i}"),
                                )
                                for i in range(33)
                            }
                        ),
                    )
                }
            ),
        )

    # AgentTemplate target normalization & bundle duplicate slug checks
    alias_tmpl = AgentTemplate.model_validate(
        {
            "slug": "alias-agent",
            "description": "Tests agy alias normalization.",
            "capabilities": Capabilities.read_only_fs(),
            "targets": ["agy", "claude"],
            "body": {"kind": "markdown", "markdown": "# Alias\n\nReady."},
        }
    )
    assert alias_tmpl.targets == (HarnessId.ANTIGRAVITY, HarnessId.CLAUDE)

    for bad_targets in ([], ["claude", "claude"], ["grok"], [123]):
        with pytest.raises(ValidationError):
            AgentTemplate.model_validate(
                {
                    "slug": "bad-targets",
                    "description": "Invalid targets",
                    "targets": bad_targets,
                    "body": {"kind": "markdown", "markdown": "# Bad\n\nTargets."},
                }
            )
    with pytest.raises(ValidationError):
        AgentBundle(name=RawKebabSlug("dup"), agents=(alias_tmpl, alias_tmpl))


def test_real_qmd_agents_yaml_cleanly_models_in_v2_agent_bundle() -> None:
    """Verify real plugins/artagon-qmd/agent-gen/agents.yaml validates directly as AgentBundle v2."""
    raw = yaml.safe_load(QMD_AGENTS_YAML.read_text(encoding="utf-8"))
    bundle = AgentBundle.model_validate(raw)
    assert bundle.schema_version == "agent-gen/v2"
    assert len(bundle.agents) == 2
    assert tuple(str(a.slug) for a in bundle.agents) == ("qmd-researcher", "qmd-troubleshooter")
    for tmpl in bundle.agents:
        assert isinstance(tmpl.body, TemplateRoleBody)
        assert isinstance(tmpl.overrides.claude, ClaudePluginConfig)
        assert isinstance(tmpl.overrides.codex, CodexTargetConfig)
        assert isinstance(tmpl.overrides.codex.permissions, CodexSandboxPermission)
        assert tmpl.overrides.codex.permissions.sandbox_mode == "read-only"
        assert role_body_static_source_text(tmpl.body) == tmpl.body.template
    reloaded = AgentBundle.model_validate_json(bundle.model_dump_json())
    assert reloaded == bundle

    rebuilt = agent_bundle("qmd-rebuilt", AgentBuilder.from_template(bundle.agents[0]))
    assert rebuilt.agents[0] == bundle.agents[0]
    assert set(ACTIVE_AGENT_TARGETS) >= set(bundle.agents[0].targets)


# ---------------------------------------------------------------------------
# 7. BuilderEvolutionStateMachine (RuleBasedStateMachine [ASTRA-8])
# ---------------------------------------------------------------------------


_PROBE_PATHS: tuple[str, ...] = (
    ".git/config",
    ".claude/settings.json",
    "src/app.py",
    "src/secrets/key.pem",
    "tests/test_app.py",
    "scratch/notes.md",
    "docs/guide.md",
)


def _shadow_expected_deny(
    policy: AccessPolicy,
) -> tuple[
    tuple[str, ...],
    Literal["read-only", "workspace-write"],
    Literal["plan", "acceptEdits"],
]:
    if isinstance(policy, ReadOnlyPolicy):
        claude_deny = (
            ("Write", "Edit", "NotebookEdit")
            if policy.allow_read_only_shell
            else ("Write", "Edit", "NotebookEdit", "Bash")
        )
        return claude_deny, "read-only", "plan"
    return (), "workspace-write", "acceptEdits"


def _shadow_expected_writable(policy: AccessPolicy, path: str) -> bool:
    if path.startswith((".git/", ".claude/")):
        return False
    if isinstance(policy, ReadOnlyPolicy):
        return any(
            path.startswith(str(pat).removesuffix("/**") + "/")
            for pat in policy.allow_scratch_reports
        )
    if isinstance(policy, RestrictedWritePolicy):
        if path.startswith("src/secrets/") or path.endswith(".pem"):
            return False
        prefixes = tuple(str(pat).removesuffix("/**") + "/" for pat in policy.writable_globs)
        return any(path.startswith(pref) for pref in prefixes)
    return not (path.startswith("src/secrets/") or path.endswith(".pem"))


class BuilderEvolutionStateMachine(RuleBasedStateMachine):
    """Stateful verifier retaining independent shadow state and full snapshot history [ASTRA-8]."""

    def __init__(self) -> None:
        super().__init__()
        self.expected_desc: str = "Initial read-only research agent."
        self.expected_policy: AccessPolicy = ReadOnlyPolicy(kind="read_only")
        self.expected_caps: tuple[ToolCapability, ...] = (FileRead(kind="file_read"),)
        self.expected_skills: tuple[str, ...] = ()
        self.expected_body: RoleBody = MarkdownRoleBody(
            kind="markdown",
            markdown="# Research Agent\n\nInspect files read-only.",
        )
        self.expected_claude_model: str = "inherit"
        self.builder: AgentBuilder = (
            agent("stateful-agent", self.expected_desc)
            .with_capabilities(self.expected_caps)
            .with_body(self.expected_body)
            .with_claude(ClaudePluginConfig(scope="plugin", model=self.expected_claude_model))
        )
        self.current_template: AgentTemplate = self.builder.build()
        self.history: list[tuple[AgentBuilder, AgentTemplate, str, frozenset[str], int]] = []
        self._record_snapshot()

    def _record_snapshot(self) -> None:
        self.history.append(
            (
                self.builder,
                self.current_template,
                self.current_template.model_dump_json(),
                frozenset(self.current_template.model_fields_set),
                hash(self.current_template),
            )
        )

    @rule(desc=st.sampled_from(("Auditor v1", "Scoped engineer v2", "Strict verifier v3")))
    def update_description_valid(self, desc: str) -> None:
        self.builder = self.builder.with_description(desc)
        self.current_template = self.builder.build()
        self.expected_desc = desc
        self._record_snapshot()

    @rule(allow_ro_shell=st.booleans(), allow_scratch=st.booleans())
    def switch_to_read_only(self, allow_ro_shell: bool, allow_scratch: bool) -> None:
        scratch = ("scratch/**",) if allow_scratch else ()
        safe_caps: tuple[ToolCapability, ...] = (
            (FileRead(kind="file_read"), ShellExec(kind="shell_exec", mode="read_only"))
            if allow_ro_shell
            else (FileRead(kind="file_read"),)
        )
        next_builder = (
            self.builder.read_only(
                allow_read_only_shell=allow_ro_shell,
                allow_scratch_reports=scratch,
            )
            .with_capabilities(safe_caps)
            .with_codex(
                CodexTargetConfig(
                    scope="plugin_staged",
                    permissions=CodexSandboxPermission(kind="sandbox", sandbox_mode="read-only"),
                )
            )
        )
        self.builder = next_builder
        self.current_template = next_builder.build()
        self.expected_policy = ReadOnlyPolicy(
            kind="read_only",
            allow_read_only_shell=allow_ro_shell,
            allow_scratch_reports=tuple(RawSafeRelPath(p) for p in scratch),
        )
        self.expected_caps = safe_caps
        self._record_snapshot()

    @rule(allow_shell_write=st.booleans())
    def switch_to_restricted_write(self, allow_shell_write: bool) -> None:
        deny = (".git/**", ".claude/**", "src/secrets/**", "**/*.pem")
        caps: tuple[ToolCapability, ...] = (
            FileRead(kind="file_read"),
            FileEdit(kind="file_edit"),
            ShellExec(
                kind="shell_exec",
                mode="read_write" if allow_shell_write else "read_only",
            ),
        )
        next_builder = (
            self.builder.restricted_write(
                "src/**",
                "tests/**",
                deny_globs=deny,
                allow_shell_write=allow_shell_write,
            )
            .with_capabilities(caps)
            .with_codex(
                CodexTargetConfig(
                    scope="plugin_staged",
                    permissions=CodexSandboxPermission(
                        kind="sandbox",
                        sandbox_mode="workspace-write",
                    ),
                )
            )
        )
        self.builder = next_builder
        self.current_template = next_builder.build()
        self.expected_policy = RestrictedWritePolicy(
            kind="restricted_write",
            writable_globs=(RawSafeRelPath("src/**"), RawSafeRelPath("tests/**")),
            deny_globs=tuple(RawSafeRelPath(p) for p in deny),
            allow_shell_write=allow_shell_write,
        )
        self.expected_caps = caps
        self._record_snapshot()

    @rule()
    def switch_to_full_write(self) -> None:
        deny = (".git/**", ".claude/**", "src/secrets/**", "**/*.pem")
        caps: tuple[ToolCapability, ...] = (
            FileRead(kind="file_read"),
            FileWrite(kind="file_write"),
            ShellExec(kind="shell_exec", mode="read_write"),
        )
        next_builder = self.builder.full_write(deny_globs=deny).with_capabilities(caps)
        self.builder = next_builder
        self.current_template = next_builder.build()
        self.expected_policy = FullWritePolicy(
            kind="full_write",
            deny_globs=tuple(RawSafeRelPath(p) for p in deny),
            allow_shell_write=True,
        )
        self.expected_caps = caps
        self._record_snapshot()

    @rule(
        skills=st.lists(
            st.sampled_from(("qmd-search", "code-review", "sec-audit")),
            max_size=3,
            unique=True,
        )
    )
    def update_skills_valid(self, skills: list[str]) -> None:
        self.builder = self.builder.with_skills(*skills)
        self.current_template = self.builder.build()
        self.expected_skills = tuple(skills)
        self._record_snapshot()

    @rule(body_kind=st.sampled_from(("markdown", "structured", "template")))
    def update_body_valid(self, body_kind: str) -> None:
        if body_kind == "markdown":
            next_b = self.builder.with_markdown("# Updated\n\nOperate cleanly.")
            next_body: RoleBody = MarkdownRoleBody(
                kind="markdown",
                markdown="# Updated\n\nOperate cleanly.",
            )
        elif body_kind == "structured":
            next_b = self.builder.with_sections(
                ("Rules", "Always cite line numbers."),
                title="Structured Role",
                intro="Follow strict read/write boundaries.",
            )
            next_body = StructuredRoleBody(
                kind="structured",
                title="Structured Role",
                intro="Follow strict read/write boundaries.",
                sections=(RoleSection(heading="Rules", content="Always cite line numbers."),),
            )
        else:
            next_b = self.builder.with_template(
                "# {{ agent.slug }}\n\nStay scoped.",
                template_vars={"env": "ci"},
            )
            next_body = TemplateRoleBody(
                kind="template",
                template="# {{ agent.slug }}\n\nStay scoped.",
                template_vars=pmap_from({"env": "ci"}),
            )
        self.builder = next_b
        self.current_template = next_b.build()
        self.expected_body = next_body
        self._record_snapshot()

    @rule(model_name=st.sampled_from(("inherit", "sonnet", "opus")))
    def evolve_template_claude_override_valid(self, model_name: str) -> None:
        prior_fields_set = set(self.current_template.model_fields_set)
        new_cfg = ClaudePluginConfig(scope="plugin", model=model_name)
        new_overrides = self.current_template.overrides.evolve(claude=new_cfg)
        evolved = self.current_template.evolve(overrides=new_overrides)
        assert prior_fields_set <= evolved.model_fields_set
        assert "overrides" in evolved.model_fields_set
        self.current_template = evolved
        self.builder = AgentBuilder.from_template(evolved)
        self.expected_claude_model = model_name
        self._record_snapshot()

    @rule(
        bad_kind=st.sampled_from(
            (
                "multiline_desc",
                "mutating_under_ro",
                "overlap_globs",
                "duplicate_skill",
                "codex_ro_shell_conflict",
                "invalid_evolve_field",
            )
        )
    )
    def attempt_single_invalid_update(self, bad_kind: str) -> None:
        before_json = self.current_template.model_dump_json()
        before_fields = set(self.current_template.model_fields_set)

        if bad_kind == "multiline_desc":
            with pytest.raises(ValidationError):
                self.current_template.evolve(description="Line1\nLine2")
        elif bad_kind == "mutating_under_ro":
            with pytest.raises(ValidationError):
                self.current_template.evolve(
                    policy=ReadOnlyPolicy(kind="read_only"),
                    capabilities=(FileWrite(kind="file_write"),),
                )
        elif bad_kind == "overlap_globs":
            with pytest.raises(ValidationError):
                self.builder.restricted_write(".git/**", deny_globs=(".git/**",))
        elif bad_kind == "duplicate_skill":
            with pytest.raises(ValidationError):
                self.builder.with_skills("dup-skill", "dup-skill").build()
        elif bad_kind == "codex_ro_shell_conflict":
            with pytest.raises(ValidationError):
                self.current_template.evolve(
                    policy=ReadOnlyPolicy(kind="read_only", allow_read_only_shell=False),
                    capabilities=(FileRead(kind="file_read"),),
                    overrides=self.current_template.overrides.evolve(
                        codex=CodexTargetConfig(
                            scope="project",
                            features=CodexFeaturesConfig(shell_tool=True),
                        )
                    ),
                )
        else:
            with pytest.raises(ValueError, match="Unknown field"):
                self.current_template.evolve(nonexistent_field="bad")

        assert self.current_template.model_dump_json() == before_json
        assert set(self.current_template.model_fields_set) == before_fields

    @invariant()
    def verify_shadow_immutability_and_rendered_policies(self) -> None:
        assert self.current_template.description == self.expected_desc
        assert self.current_template.policy == self.expected_policy
        assert self.current_template.capabilities == self.expected_caps
        assert tuple(str(s) for s in self.current_template.skills) == self.expected_skills
        assert self.current_template.body == self.expected_body
        assert isinstance(self.current_template.overrides.claude, ClaudePluginConfig)
        assert self.current_template.overrides.claude.model == self.expected_claude_model

        exp_claude, exp_codex, exp_cao = _shadow_expected_deny(self.expected_policy)
        assert derive_claude_disallowed_tools(self.current_template.policy) == exp_claude
        assert derive_codex_sandbox_mode(self.current_template.policy) == exp_codex
        assert derive_cao_permission_mode(self.current_template.policy) == exp_cao
        for probe in _PROBE_PATHS:
            assert is_path_writable(self.current_template.policy, probe) is (
                _shadow_expected_writable(self.expected_policy, probe)
            )

        for _, snap_tmpl, snap_json, snap_fields, snap_hash in self.history:
            assert snap_tmpl.model_dump_json() == snap_json
            assert frozenset(snap_tmpl.model_fields_set) == snap_fields
            assert hash(snap_tmpl) == snap_hash


TestBuilderEvolution = BuilderEvolutionStateMachine.TestCase
TestBuilderEvolution.settings = hypothesis_settings(
    max_examples=25,
    stateful_step_count=15,
    deadline=None,
)
