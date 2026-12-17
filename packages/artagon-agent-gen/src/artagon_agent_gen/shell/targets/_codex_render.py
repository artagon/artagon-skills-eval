"""TOML and openai.yaml skill-sidecar rendering helpers for the Codex v2 emitter."""

from __future__ import annotations

from collections.abc import Mapping
from typing import assert_never

import tomlkit
from tomlkit.items import Table
from tomlkit.toml_document import TOMLDocument

from artagon_agent_gen.domain.agents.capabilities import ShellExec, WebSearch
from artagon_agent_gen.domain.agents.policies import ReadOnlyPolicy, derive_codex_sandbox_mode
from artagon_agent_gen.domain.agents.spec import AgentTemplate
from artagon_agent_gen.domain.agents.targets.codex import (
    CodexDefaultPermissions,
    CodexInheritParentPermission,
    CodexSandboxPermission,
    CodexTargetConfig,
    OpenAiSkillSidecar,
)
from artagon_agent_gen.domain.mcp.servers import (
    McpServerSpec,
    SseMcpServer,
    StdioMcpServer,
    StreamableHttpMcpServer,
)
from artagon_agent_gen.domain.security.secrets import EnvRefValue, LiteralSecretValue
from artagon_agent_gen.shell.targets._shared import format_secret_map, safe_yaml_dump


def _resolve_permission_scalars(
    spec: AgentTemplate,
    meta: CodexTargetConfig,
) -> tuple[str | None, str | None, CodexDefaultPermissions | None]:
    perms = meta.permissions
    match perms:
        case None:
            return derive_codex_sandbox_mode(spec.policy), None, None
        case CodexSandboxPermission():
            return perms.sandbox_mode, perms.approval_policy, None
        case CodexDefaultPermissions():
            return None, perms.approval_policy, perms
        case CodexInheritParentPermission():
            return None, None, None
    assert_never(perms)


def _add_optional_scalars(
    doc: TOMLDocument,
    meta: CodexTargetConfig,
    sandbox_mode: str | None,
    approval_policy: str | None,
    web_search: str | None,
) -> None:
    pairs: tuple[tuple[str, object | None], ...] = (
        ("model", meta.model if meta.scope != "plugin_staged" else None),
        ("model_reasoning_effort", meta.model_reasoning_effort),
        ("model_reasoning_summary", meta.model_reasoning_summary),
        ("model_verbosity", meta.model_verbosity),
        ("service_tier", meta.service_tier),
        ("sandbox_mode", sandbox_mode),
        ("approval_policy", approval_policy),
        (
            "nickname_candidates",
            list(meta.nickname_candidates) if meta.nickname_candidates else None,
        ),
        ("web_search", web_search),
    )
    for key, val in pairs:
        if val is not None:
            doc[key] = val


def _bool_entries(raw: Mapping[str, object]) -> dict[str, bool]:
    return {key: val for key, val in raw.items() if isinstance(val, bool)}


def _build_features_table(spec: AgentTemplate, meta: CodexTargetConfig) -> dict[str, bool]:
    features: dict[str, bool] = {}
    has_shell = any(isinstance(cap, ShellExec) for cap in spec.capabilities)
    if meta.features is not None:
        features.update(_bool_entries(meta.features.model_dump(mode="python", exclude_none=True)))
    if isinstance(spec.policy, ReadOnlyPolicy) and (
        not spec.policy.allow_read_only_shell or not has_shell
    ):
        features["shell_tool"] = False
    return features


def _attach_common_mcp_fields(srv_tbl: Table, srv: McpServerSpec) -> None:
    if not srv.enabled or "enabled" in srv.model_fields_set:
        srv_tbl["enabled"] = srv.enabled
    if srv.timeouts.startup_timeout_sec is not None:
        srv_tbl["startup_timeout_sec"] = srv.timeouts.startup_timeout_sec
    if srv.timeouts.tool_timeout_sec is not None:
        srv_tbl["tool_timeout_sec"] = srv.timeouts.tool_timeout_sec
    if srv.tool_filter.enabled_tools is not None:
        srv_tbl["enabled_tools"] = [str(t) for t in srv.tool_filter.enabled_tools]
    if srv.tool_filter.disabled_tools:
        srv_tbl["disabled_tools"] = [str(t) for t in srv.tool_filter.disabled_tools]


def _build_remote_mcp_table(srv: StreamableHttpMcpServer | SseMcpServer) -> Table:
    tbl = tomlkit.table()
    tbl["url"] = srv.url
    if srv.bearer_token_env_var is not None:
        tbl["bearer_token_env_var"] = str(srv.bearer_token_env_var)
    _attach_common_mcp_fields(tbl, srv)
    env_headers: dict[str, str] = {}
    literal_headers: dict[str, str] = {}
    for key in sorted(srv.headers, key=str):
        val = srv.headers[key]
        match val:
            case EnvRefValue():
                env_headers[str(key)] = str(val.env_var)
            case LiteralSecretValue():
                literal_headers[str(key)] = val.value.get_secret_value()
            case _:
                assert_never(val)
    if env_headers:
        tbl["env_http_headers"] = env_headers
    if literal_headers:
        tbl["http_headers"] = literal_headers
    return tbl


def _build_codex_mcp_table(srv: McpServerSpec) -> Table:
    match srv:
        case StdioMcpServer():
            tbl = tomlkit.table()
            tbl["command"] = str(srv.command)
            if srv.args:
                tbl["args"] = [str(arg) for arg in srv.args]
            if srv.cwd is not None:
                tbl["cwd"] = str(srv.cwd)
            _attach_common_mcp_fields(tbl, srv)
            if srv.env:
                tbl["env"] = format_secret_map(srv.env)
            return tbl
        case StreamableHttpMcpServer() | SseMcpServer():
            return _build_remote_mcp_table(srv)
    assert_never(srv)


def _append_codex_mcp_tables(doc: TOMLDocument, meta: CodexTargetConfig) -> None:
    if meta.scope == "plugin_staged" or not meta.mcp_servers:
        return
    _ = doc.add(tomlkit.nl())
    mcp_table = tomlkit.table(is_super_table=True)
    for srv_key in sorted(meta.mcp_servers, key=str):
        mcp_table[str(srv_key)] = _build_codex_mcp_table(meta.mcp_servers[srv_key])
    doc["mcp_servers"] = mcp_table


def _append_default_permissions(
    doc: TOMLDocument,
    default_perms: CodexDefaultPermissions | None,
) -> None:
    if default_perms is None:
        return
    _ = doc.add(tomlkit.nl())
    ptable = tomlkit.table()
    if default_perms.writable_roots:
        ptable["writable_roots"] = [str(root) for root in default_perms.writable_roots]
    ptable["network_access"] = default_perms.network_access
    doc["default_permissions"] = ptable


def render_codex_toml(spec: AgentTemplate, meta: CodexTargetConfig, body: str) -> str:
    """Render a deterministic Codex standalone TOML document honoring CodexPermissionModel."""
    doc = tomlkit.document()
    doc["name"] = str(spec.slug)
    doc["description"] = meta.description_override or spec.description

    sandbox_mode, approval_policy, default_perms = _resolve_permission_scalars(spec, meta)
    has_web = any(isinstance(cap, WebSearch) for cap in spec.capabilities)
    web_search = meta.web_search if meta.web_search is not None else ("cached" if has_web else None)
    _add_optional_scalars(doc, meta, sandbox_mode, approval_policy, web_search)

    _ = doc.add(tomlkit.nl())
    clean_body = body.strip("\n") + "\n"
    use_literal = (
        "'''" not in clean_body and not clean_body.startswith("'") and not clean_body.endswith("'")
    )
    doc["developer_instructions"] = tomlkit.string(
        clean_body,
        multiline=True,
        literal=use_literal,
    )

    _append_default_permissions(doc, default_perms)
    features = _build_features_table(spec, meta)
    if features:
        _ = doc.add(tomlkit.nl())
        ftable = tomlkit.table()
        for key, val in features.items():
            ftable[key] = val
        doc["features"] = ftable

    _append_codex_mcp_tables(doc, meta)
    return tomlkit.dumps(doc).rstrip("\n") + "\n"


def render_skill_sidecar(sidecar: OpenAiSkillSidecar) -> str:
    """Render deterministic Codex `skills/<slug>/agents/openai.yaml` metadata."""
    interface: dict[str, object] = {}
    if sidecar.display_name is not None:
        interface["display_name"] = sidecar.display_name
    if sidecar.short_description is not None:
        interface["short_description"] = sidecar.short_description
    if sidecar.default_prompt is not None:
        interface["default_prompt"] = sidecar.default_prompt

    payload: dict[str, object] = {}
    if interface:
        payload["interface"] = interface
    payload["policy"] = {"allow_implicit_invocation": sidecar.allow_implicit_invocation}
    if sidecar.tool_dependencies:
        payload["dependencies"] = {
            "tools": [
                dep.model_dump(mode="python", exclude_none=True)
                for dep in sidecar.tool_dependencies
            ]
        }
    return safe_yaml_dump(payload)


__all__ = [
    "render_codex_toml",
    "render_skill_sidecar",
]
