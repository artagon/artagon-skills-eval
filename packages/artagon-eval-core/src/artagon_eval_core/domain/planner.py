"""Pure deterministic trial planner: argv, spawn env, scrubbed env keys, and MCP server plans."""

from __future__ import annotations

import posixpath
import re
from collections.abc import Iterable
from typing import Final, assert_never

from expression import NOTHING, Error, Ok, Option, Some
from rpds import HashTrieMap

from artagon_eval_core.domain import auth as au
from artagon_eval_core.domain.capability import HarnessCapability, SystemPromptModeRule
from artagon_eval_core.domain.errors import EvalResult, SchemaUsageError
from artagon_eval_core.domain.planner_env import (
    api_key_env,
    build_scrubbed_env_keys,
    build_spawn_env,
    check_billing_guard,
)
from artagon_eval_core.domain.planner_models import (
    DEFAULT_PATH,
    PASSTHROUGH_ENV_KEYS,
    PinnedBinaryIdentity,
    PlannedMcpServer,
    RawText,
    TrialPlan,
    TrialPlanRequest,
    sanitize_agent_slug,
)
from artagon_eval_core.domain.primitives import RedactedStr, static_redacted_literal

__all__ = [
    "DEFAULT_PATH",
    "PASSTHROUGH_ENV_KEYS",
    "PinnedBinaryIdentity",
    "PlannedMcpServer",
    "RawText",
    "TrialPlan",
    "TrialPlanRequest",
    "build_trial_plan",
    "sanitize_agent_slug",
]

_SECRET_ENV_KEY_RE: Final[re.Pattern[str]] = re.compile(
    r"TOKEN|SECRET|API_KEY|PRIVATE_KEY|PASSWORD|HEADERS|AUTHORIZATION", re.IGNORECASE
)
_TEMPLATE_RE: Final[re.Pattern[str]] = re.compile(r"\{(text|path|agent_slug)\}")


def _flags(flag: Option[str], values: Iterable[str]) -> tuple[str, ...]:
    """Emit `flag value` once per value; emit nothing when the capability has no such flag."""
    return tuple(part for value in values for name in flag.to_seq() for part in (name, value))


def _render(template: tuple[str, ...], values: HashTrieMap[str, str]) -> tuple[str, ...]:
    def fill(match: re.Match[str]) -> str:
        return values.get(match.group(1), match.group(0))

    return tuple(_TEMPLATE_RE.sub(fill, token) for token in template)


def _prompt_rule(request: TrialPlanRequest, capability: HarnessCapability) -> SystemPromptModeRule:
    rules, mode = capability.system_prompt, request.system_prompt_mode
    return (
        rules.append if mode == "append" else rules.replace if mode == "replace" else rules.default
    )


def _prompt_values(request: TrialPlanRequest, rule: SystemPromptModeRule) -> HashTrieMap[str, str]:
    slug = request.agent_name.map(sanitize_agent_slug).default_value("eval-agent")
    root = request.harness_home_dir
    if rule.target_root != "harness_home":
        root = request.home_dir if rule.target_root == "home" else request.workspace_dir
    path = rule.write_rel_path.map(
        lambda rel: posixpath.join(root, rel.replace("{agent_slug}", slug))
    )
    pairs = (("text", request.system_prompt_text), ("path", path), ("agent_slug", Some(slug)))
    return HashTrieMap((key, item) for key, value in pairs for item in value.to_seq())


def _skip_effort(request: TrialPlanRequest, capability: HarnessCapability) -> Option[bool]:
    """`Nothing` marks a capability pattern that is not a valid regular expression."""
    patterns = capability.headless.skip_effort_when_model_matches.to_seq()
    try:
        return Some(any(re.search(pattern, request.model) for pattern in patterns))
    except re.error:
        return NOTHING


def _plan_mcp(server: au.McpServerSpec) -> PlannedMcpServer:
    name, kind = server.name, server.transport
    match server:
        case au.HttpMcpServer():
            return PlannedMcpServer(name=name, transport=kind, url=Some(server.url), env=server.env)
        case au.StdioMcpServer():
            command = (*server.command.to_seq(), *server.args)
            return PlannedMcpServer(name=name, transport=kind, command=command, env=server.env)
        case au.CassetteReplayMcpServer():
            path = Some(server.cassette_path)
            return PlannedMcpServer(name=name, transport=kind, cassette_path=path)
        case au.CassetteRecordMcpServer():
            command, path = (server.command, *server.args), Some(server.cassette_path)
            return PlannedMcpServer(
                name=name, transport=kind, command=command, cassette_path=path, env=server.env
            )
    assert_never(server)


def _prompt_unresolved(request: TrialPlanRequest, capability: HarnessCapability) -> bool:
    rule = _prompt_rule(request, capability)
    known = frozenset(_prompt_values(request, rule).keys())
    needed = frozenset(m.group(1) for token in rule.flags for m in _TEMPLATE_RE.finditer(token))
    return not needed <= known


def _mcp_unplannable(servers: tuple[au.McpServerSpec, ...]) -> bool:
    names = frozenset(server.name for server in servers)
    no_command = any(isinstance(s, au.StdioMcpServer) and s.command.is_none() for s in servers)
    return len(names) != len(servers) or no_command


def _validate(request: TrialPlanRequest, capability: HarnessCapability) -> EvalResult[None]:
    secret_keys = tuple(key for key in request.injected_env if _SECRET_ENV_KEY_RE.search(key))
    checks: tuple[tuple[bool, str, RedactedStr], ...] = (
        (
            not frozenset(request.host_env.keys()) <= PASSTHROUGH_ENV_KEYS,
            "planner_host_env_not_allowlisted",
            static_redacted_literal("host_env may carry only passthrough variables"),
        ),
        (
            bool(secret_keys),
            "planner_secret_env_value",
            static_redacted_literal("injected_env must not carry secret-bearing variables"),
        ),
        (
            _prompt_unresolved(request, capability),
            "planner_system_prompt_unresolved",
            static_redacted_literal("System prompt mode needs a value the request lacks"),
        ),
        (
            _mcp_unplannable(request.mcp_servers),
            "unsupported_mcp_mode",
            static_redacted_literal("MCP servers need unique names and a runnable command"),
        ),
        (
            _skip_effort(request, capability).is_none(),
            "planner_invalid_capability_pattern",
            static_redacted_literal("Capability skip-effort pattern is not a valid regex"),
        ),
    )
    failures = tuple((code, message) for failed, code, message in checks if failed)
    if failures:
        return Error(SchemaUsageError(reason_code=failures[0][0], message=failures[0][1]))
    return Ok(None)


def _system_prompt_flags(
    request: TrialPlanRequest, capability: HarnessCapability
) -> tuple[str, ...]:
    rule = _prompt_rule(request, capability)
    values = _prompt_values(request, rule)
    agents = (values["agent_slug"] for _ in request.agent_name.to_seq())
    return (*_render(rule.flags, values), *_flags(rule.agent_flag, agents))


def _limit_flags(request: TrialPlanRequest, capability: HarnessCapability) -> tuple[str, ...]:
    head, auth = capability.headless, request.auth
    budget = auth.budget.max_cost_usd if isinstance(auth, au.ApiKeyAuth) else NOTHING
    return (
        *_flags(head.max_calls_flag, (str(calls) for calls in request.max_calls.to_seq())),
        *_flags(head.max_cost_flag, (str(cost) for cost in budget.to_seq())),
    )


def _argv(
    request: TrialPlanRequest, capability: HarnessCapability, mcp_config: Option[str]
) -> tuple[str, ...]:
    head = capability.headless
    flag_prompt = head.prompt_position == "flag" and head.prompt_flag.is_some()
    skip_effort = _skip_effort(request, capability).default_value(False)
    efforts = () if skip_effort else tuple(request.effort.to_seq())
    mcp_values = HashTrieMap(("path", path) for path in mcp_config.to_seq())
    usage_path = posixpath.join(request.trace_dir, "usage.json")
    return (
        posixpath.join(request.shim_bin_dir, capability.binary_name),
        *head.subcommand,
        *_flags(head.prompt_flag, (request.prompt,) if flag_prompt else ()),
        *head.base_flags,
        *_flags(head.cwd_flag, (request.workspace_dir,)),
        *_flags(capability.otel.usage_output_flag, (usage_path,)),
        *head.tier2_common_flags,
        *(_render(head.mcp_config_flag, mcp_values) if mcp_values else ()),
        head.model_flag,
        request.model,
        *_flags(head.effort_flag, efforts),
        *_system_prompt_flags(request, capability),
        *_flags(head.plugin_dir_flag, request.plugin_dirs),
        *_limit_flags(request, capability),
        *request.extra_args,
        *(() if flag_prompt else (request.prompt,)),
    )


def _assemble(
    request: TrialPlanRequest, capability: HarnessCapability, env: HashTrieMap[str, str]
) -> TrialPlan:
    servers = tuple(_plan_mcp(server) for server in request.mcp_servers)
    wants_config = bool(servers) and bool(capability.headless.mcp_config_flag)
    mcp_config = Some(posixpath.join(request.trial_root, "mcp.json")) if wants_config else NOTHING
    auth, secret_keys = request.auth, capability.auth.subscription_env_vars
    if isinstance(auth, au.ApiKeyAuth):
        secret_keys = (api_key_env(auth, capability),)
    values = _prompt_values(request, _prompt_rule(request, capability))
    return TrialPlan(
        trial_id=request.trial_id,
        harness=capability.harness,
        binary=request.binary,
        argv=_argv(request, capability, mcp_config),
        cwd=request.workspace_dir,
        env=env,
        secret_env_keys=secret_keys,
        scrubbed_env_keys=build_scrubbed_env_keys(request, capability),
        mcp_servers=servers,
        mcp_config_path=mcp_config,
        system_prompt_path=Some(values["path"]) if "path" in values else NOTHING,
    )


def build_trial_plan(
    request: TrialPlanRequest, capability: HarnessCapability
) -> EvalResult[TrialPlan]:
    """Compile a deterministic trial plan with zero filesystem, subprocess, or PATH lookups.

    Fails closed with `BillingGuardError` (exit 4) when a subscription plan would carry metered
    billing env or argv, or when an API-key plan would leave keyring IPC enabled.
    """
    env = build_spawn_env(request, capability)
    return (
        check_billing_guard(request, capability, env)  # first: metered leak always reports exit 4
        .bind(lambda _: _validate(request, capability))
        .map(lambda _: _assemble(request, capability, env))
    )
