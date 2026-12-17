"""Claude Code v2 ArtifactEmitter (plugin, standalone, and cli_json with project_hooks gate)."""

from __future__ import annotations

import json
from typing import assert_never

from artagon_agent_gen.domain.agents.capabilities import ShellExec, project_capabilities
from artagon_agent_gen.domain.agents.policies import ReadOnlyPolicy, derive_claude_disallowed_tools
from artagon_agent_gen.domain.agents.spec import AgentBundle, AgentTemplate
from artagon_agent_gen.domain.agents.targets.claude import (
    ClaudeCliJsonConfig,
    ClaudePluginConfig,
    ClaudeStandaloneConfig,
    ClaudeTargetConfig,
    project_claude_agent_hooks,
)
from artagon_agent_gen.domain.harnesses.ids import AgentTargetId, HarnessId
from artagon_agent_gen.domain.hooks.models import (
    AgentHook,
    CommandHook,
    HttpHook,
    OperatorTrustContext,
    PolicyHook,
    PromptHook,
)
from artagon_agent_gen.domain.hooks.policy import policy_hook_not_natively_projectable
from artagon_agent_gen.domain.hooks.projector import ProjectedHookRule, ProjectedHooks
from artagon_agent_gen.domain.primitives import KebabSlug, Sha256Hex
from artagon_agent_gen.ports.emitter import EmissionResult
from artagon_agent_gen.ports.templates import TemplatePort
from artagon_agent_gen.shell.targets._shared import (
    ProjectionWarning,
    TargetCompileOutput,
    dedupe_preserve_order,
    dump_yaml_frontmatter,
    format_secret_map,
    make_compiled_artifact,
    render_role_body,
)


def _set_if_not_none(target: dict[str, object], key: str, value: object | None) -> None:
    if value is not None:
        target[key] = value


def _serialize_command_hook(
    handler: CommandHook,
    projected: ProjectedHookRule,
) -> dict[str, object]:
    entry: dict[str, object] = {
        "type": "command",
        "command": projected.effective_command or str(handler.command),
    }
    if handler.args and not projected.fail_closed_wrapped:
        entry["args"] = [str(arg) for arg in handler.args]
    if handler.cwd is not None:
        entry["cwd"] = str(handler.cwd)
    if handler.env:
        entry["env"] = format_secret_map(handler.env)
    _set_if_not_none(entry, "statusMessage", handler.status_message)
    if handler.once:
        entry["once"] = True
    if handler.async_exec:
        entry["async"] = True
    return entry


def _serialize_http_hook(handler: HttpHook) -> dict[str, object]:
    entry: dict[str, object] = {"type": "http", "url": handler.url}
    if handler.headers:
        entry["headers"] = format_secret_map(handler.headers)
    if handler.allowed_env_vars:
        entry["allowedEnvVars"] = [str(var) for var in handler.allowed_env_vars]
    _set_if_not_none(entry, "statusMessage", handler.status_message)
    return entry


def _serialize_projected_handler(projected: ProjectedHookRule) -> dict[str, object]:
    handler = projected.rule.handler
    entry: dict[str, object]
    match handler:
        case CommandHook():
            entry = _serialize_command_hook(handler, projected)
        case PromptHook():
            entry = {"type": "prompt", "prompt": handler.prompt}
            _set_if_not_none(entry, "statusMessage", handler.status_message)
        case AgentHook():
            entry = {"type": "agent", "prompt": handler.prompt}
            if handler.agent is not None:
                entry["agent"] = str(handler.agent)
            _set_if_not_none(entry, "statusMessage", handler.status_message)
        case HttpHook():
            entry = _serialize_http_hook(handler)
        case PolicyHook():
            raise policy_hook_not_natively_projectable()
        case _:
            assert_never(handler)
    _set_if_not_none(entry, "timeout", projected.rule.timeout_sec)
    return entry


def _serialize_claude_hooks(projected: ProjectedHooks) -> dict[str, list[dict[str, object]]]:
    grouped: dict[str, list[dict[str, object]]] = {}
    for item in projected.rules:
        group_entry: dict[str, object] = {}
        if item.rule.matcher is not None:
            group_entry["matcher"] = item.rule.matcher
        group_entry["hooks"] = [_serialize_projected_handler(item)]
        grouped.setdefault(item.wire_event, []).append(group_entry)
    return grouped


def _append_scoped_fields(
    fields: dict[str, object],
    meta: ClaudeTargetConfig,
    projected_hooks: ProjectedHooks | None,
) -> None:
    if isinstance(meta, (ClaudePluginConfig, ClaudeStandaloneConfig)):
        _set_if_not_none(fields, "color", meta.color)
        if meta.experimental is not None:
            fields["experimental"] = {"cacheTtl": meta.experimental.cache_ttl}
    if isinstance(meta, (ClaudeStandaloneConfig, ClaudeCliJsonConfig)):
        _set_if_not_none(fields, "permissionMode", meta.permission_mode)
        if meta.mcp_servers is not None:
            fields["mcpServers"] = [str(srv) for srv in meta.mcp_servers]
        if projected_hooks is not None and projected_hooks.rules:
            fields["hooks"] = _serialize_claude_hooks(projected_hooks)
        _set_if_not_none(fields, "initialPrompt", meta.initial_prompt)


def _build_claude_fields(
    spec: AgentTemplate,
    meta: ClaudeTargetConfig,
    tools: tuple[str, ...],
    projected_hooks: ProjectedHooks | None,
) -> dict[str, object]:
    fields: dict[str, object] = {
        "name": str(spec.slug),
        "description": meta.description_override or spec.description,
    }
    if tools:
        fields["tools"] = list(tools)
    disallowed = dedupe_preserve_order(
        [*derive_claude_disallowed_tools(spec.policy), *meta.disallowed_tools_extra]
    )
    if disallowed:
        fields["disallowedTools"] = disallowed
    _set_if_not_none(fields, "model", meta.model)
    _set_if_not_none(fields, "effort", meta.effort)
    _set_if_not_none(fields, "maxTurns", meta.max_turns)
    _set_if_not_none(fields, "autoCompactWindow", meta.auto_compact_window)
    merged_skills = dedupe_preserve_order(
        [*(str(s) for s in spec.skills), *(str(s) for s in meta.skills)]
    )
    if merged_skills:
        fields["skills"] = merged_skills
    _set_if_not_none(fields, "memory", meta.memory)
    _set_if_not_none(fields, "background", meta.background)
    _set_if_not_none(fields, "omitClaudeMd", meta.omit_claude_md)
    _set_if_not_none(fields, "isolation", meta.isolation)
    _append_scoped_fields(fields, meta, projected_hooks)
    return fields


def _collect_claude_warnings(
    spec: AgentTemplate,
    meta: ClaudeTargetConfig,
) -> tuple[ProjectionWarning, ...]:
    warnings: list[ProjectionWarning] = []
    if meta.memory is not None and isinstance(spec.policy, ReadOnlyPolicy):
        warnings.append(
            ProjectionWarning(
                target=HarnessId.CLAUDE,
                agent=str(spec.slug),
                code="claude_memory_enables_fs_writes",
                severity="warning",
                field_path="overrides.claude.memory",
                message="Claude 'memory' auto-enables Read/Write/Edit even on a read-only agent.",
                remediation="Omit overrides.claude.memory or disable auto-memory.",
            )
        )
    if isinstance(spec.policy, ReadOnlyPolicy) and any(
        isinstance(cap, ShellExec) for cap in spec.capabilities
    ):
        warnings.append(
            ProjectionWarning(
                target=HarnessId.CLAUDE,
                agent=str(spec.slug),
                code="shell_not_os_sandboxed",
                severity="info",
                field_path="capabilities",
                message="Claude Bash tool is not OS-sandboxed to read-only commands by frontmatter alone.",
                remediation="Keep read-only shell bounds documented in role prompt and host permission rules.",
            )
        )
    return tuple(warnings)


class ClaudeEmitter:
    """ArtifactEmitter targeting Claude Code Markdown subagents and `--agents` CLI JSON."""

    @property
    def target(self) -> AgentTargetId:
        return HarnessId.CLAUDE

    @property
    def harness(self) -> str:
        return HarnessId.CLAUDE.value

    @property
    def surface(self) -> str:
        return "agents"

    def extract_meta(self, spec: AgentTemplate) -> ClaudeTargetConfig:
        if spec.overrides.claude is not None:
            return spec.overrides.claude
        return ClaudePluginConfig(scope="plugin")

    def compile_agent(
        self,
        spec: AgentTemplate,
        meta: ClaudeTargetConfig,
        *,
        templates: TemplatePort,
        trust: OperatorTrustContext,
        bundle_name: KebabSlug | None = None,
        bundle_sha256: Sha256Hex | None = None,
    ) -> TargetCompileOutput:
        projected_hooks = project_claude_agent_hooks(
            meta,
            bundle_name=bundle_name,
            bundle_sha256=bundle_sha256,
            trust=trust,
        )
        tools = project_capabilities(spec.capabilities, HarnessId.CLAUDE)
        body = render_role_body(spec, HarnessId.CLAUDE, tools, templates=templates)
        fields = _build_claude_fields(spec, meta, tools, projected_hooks)
        warnings = _collect_claude_warnings(spec, meta)
        slug = str(spec.slug)

        if isinstance(meta, ClaudeCliJsonConfig):
            rel_path = (
                str(meta.output_path)
                if meta.output_path is not None
                else f"claude/agents/{slug}.json"
            )
            cli_entry = {k: v for k, v in fields.items() if k != "name"}
            cli_entry["prompt"] = body.strip("\n")
            text = json.dumps({slug: cli_entry}, indent=2, sort_keys=False) + "\n"
        else:
            rel_path = (
                str(meta.output_path)
                if meta.output_path is not None
                else f"claude/agents/{slug}.md"
            )
            text = dump_yaml_frontmatter(fields, body)

        artifact = make_compiled_artifact(
            rel_path=rel_path,
            text=text,
            target=HarnessId.CLAUDE,
            agent=slug,
        )
        return TargetCompileOutput(artifacts=(artifact,), warnings=warnings)

    def emit(
        self,
        spec: AgentTemplate,
        meta: ClaudeTargetConfig,
        *,
        templates: TemplatePort,
    ) -> EmissionResult:
        return self.compile_agent(
            spec,
            meta,
            templates=templates,
            trust=OperatorTrustContext(),
        ).to_emission_result()

    def compile_bundle_extras(
        self,
        bundle: AgentBundle,
        *,
        templates: TemplatePort,
        trust: OperatorTrustContext,
    ) -> TargetCompileOutput:
        _ = (bundle, templates, trust)
        return TargetCompileOutput()


__all__ = ["ClaudeEmitter"]
