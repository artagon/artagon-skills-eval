"""Secondary `agent-gen mcp` subcommands: init, print-permissions, and schema."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

import typer

from artagon_agent_gen.cli.app import extract_root_trust_flags
from artagon_agent_gen.cli.output import (
    OutputFormat,
    emit_domain_error,
    emit_json,
    emit_raw_stdout,
    escape_markup,
    make_stdout_console,
)
from artagon_agent_gen.domain.config.scope import UserScope
from artagon_agent_gen.domain.errors import DomainError, ExitCode
from artagon_agent_gen.domain.mcp.policy import McpPolicyPreset
from artagon_agent_gen.shell.bootstrap import AppContext, build_app_context
from artagon_agent_gen.shell.mcp._cli_inputs import (
    build_mcp_schema_envelope,
    parse_cli_mcp_providers,
    resolve_init_fleet_policy,
    resolve_mcp_cli_inputs,
    write_mcp_schema_file,
)
from artagon_agent_gen.shell.mcp._ext_registry import AnyMcpProviderId
from artagon_agent_gen.shell.mcp._helpers import (
    SNIPPET_MCP_PROVIDERS,
    McpSchemaScope,
    export_mcp_schema,
    parse_preset_token,
    parse_provider_tokens,
    resolve_scope_and_root,
)
from artagon_agent_gen.shell.mcp.pipeline import (
    McpPermissionsOutcome,
    init_mcp_policy,
    print_mcp_permissions,
)


def build_mcp_app_context(
    ctx: typer.Context,
    *,
    allow_project_stdio_mcp: bool = False,
) -> AppContext:
    """Assemble AppContext from root CLI trust flags plus subcommand override."""
    flags = extract_root_trust_flags(ctx)
    return build_app_context(
        trust_python_dsl=flags.trust_python_dsl,
        trust_bundled_hooks=flags.trust_bundled_hooks,
        trust_project_stdio_mcp=bool(flags.trust_project_stdio_mcp or allow_project_stdio_mcp),
    )


def cmd_mcp_init(
    ctx: typer.Context,
    is_global: Annotated[bool, typer.Option("--global", help="Scaffold global policy.")] = False,
    project: Annotated[
        Path | None, typer.Option("--project", help="Scaffold project policy in <dir>.")
    ] = None,
    output_root: Annotated[
        Path | None,
        typer.Option("--output-root", "-o", help="Isolated root directory for scaffolding."),
    ] = None,
    provider: Annotated[
        list[str] | None,
        typer.Option("--provider", "--agent", help="Repeatable provider list."),
    ] = None,
    preset: Annotated[
        str, typer.Option("--preset", help="Initial permission preset.")
    ] = "developer",
    detect: Annotated[
        bool,
        typer.Option(
            "--detect",
            help="Detect workspace markers (serena, ast-grep, idea, context7).",
        ),
    ] = False,
    force: Annotated[bool, typer.Option("--force", help="Overwrite existing policy file.")] = False,
    dry_run: Annotated[
        bool,
        typer.Option("--dry-run", help="Preview scaffolded policy without writing disk."),
    ] = False,
    tool_groups: Annotated[
        Path | None,
        typer.Option("--tool-groups", help="Explicit `mcp-tool-groups.json` marker catalog."),
    ] = None,
    output_format: Annotated[
        OutputFormat, typer.Option("--format", "-f", help="Output format: text or json.")
    ] = OutputFormat.TEXT,
) -> None:
    """Scaffold a validated global or project MCP policy file."""
    app_ctx = build_mcp_app_context(ctx)
    try:
        fleet = resolve_init_fleet_policy(tool_groups, app_ctx, detect=detect)
        explicit_scope, target_root = resolve_scope_and_root(
            is_global=is_global,
            project=project,
            output_root=output_root,
            home_dir=app_ctx.env.home_dir(),
        )
        eff_scope = explicit_scope if explicit_scope is not None else UserScope(kind="user")
        preset_enum = parse_preset_token(preset) or McpPolicyPreset.DEVELOPER
        selected_providers = parse_provider_tokens(provider) or ()
        outcome = init_mcp_policy(
            target_root=target_root,
            scope=eff_scope,
            ctx=app_ctx,
            preset=preset_enum,
            providers=selected_providers,
            detect=detect,
            force=force,
            dry_run=dry_run,
            fleet=fleet,
        )
    except DomainError as exc:
        emit_domain_error(output_format, "mcp init", exc)
        raise typer.Exit(code=int(exc.exit_code)) from None

    if output_format is OutputFormat.JSON:
        emit_json(
            {
                "ok": True,
                "command": "mcp init",
                "exit_code": int(ExitCode.OK),
                "dry_run": outcome.dry_run,
                "rel_path": str(outcome.rel_path),
                "policy": outcome.policy.model_dump(mode="json", exclude_none=True),
            }
        )
        return
    action = "would write" if outcome.dry_run else "initialized"
    safe_path = escape_markup(str(outcome.rel_path))
    make_stdout_console().print(f"[green][OK][/green] command=mcp init {action} {safe_path}")
    if outcome.dry_run:
        emit_raw_stdout(outcome.preview)


def _emit_print_permissions_output(
    output_format: OutputFormat,
    snippet_providers: tuple[AnyMcpProviderId, ...],
    outcome: McpPermissionsOutcome,
) -> None:
    resolved_by_name: dict[str, object] = {
        k.value: v.to_dict() for k, v in outcome.resolved.items()
    }
    snippets_by_name: dict[str, str] = {k.value: text for k, text in outcome.snippets.items()}
    if output_format is OutputFormat.JSON:
        emit_json(
            {
                "ok": True,
                "command": "mcp print-permissions",
                "exit_code": int(ExitCode.OK),
                "resolved": {p.value: resolved_by_name[p.value] for p in snippet_providers},
                "snippets": snippets_by_name,
                "warnings": list(outcome.warnings),
            }
        )
        return
    blocks = [
        snippets_by_name[p.value].rstrip("\n")
        for p in snippet_providers
        if p.value in snippets_by_name
    ]
    if blocks:
        emit_raw_stdout("\n\n".join(blocks) + "\n")


def cmd_mcp_print_permissions(
    ctx: typer.Context,
    spec: Annotated[
        Path | None, typer.Option("--spec", "-s", help="Optional v2 MCP YAML/JSON bundle.")
    ] = None,
    is_global: Annotated[
        bool, typer.Option("--global", help="Evaluate global policy (trusted).")
    ] = False,
    project: Annotated[
        Path | None, typer.Option("--project", help="Evaluate project policy in <dir>.")
    ] = None,
    output_root: Annotated[
        Path | None,
        typer.Option("--output-root", "-o", help="Isolated root directory for policy discovery."),
    ] = None,
    provider: Annotated[
        list[str] | None,
        typer.Option("--provider", "--agent", help="Repeatable active or extended provider."),
    ] = None,
    policy: Annotated[
        Path | None, typer.Option("--policy", help="Explicit `.mcp-policy.json` path.")
    ] = None,
    servers: Annotated[
        Path | None, typer.Option("--servers", help="Explicit MCP servers JSON/YAML path.")
    ] = None,
    tool_groups: Annotated[
        Path | None, typer.Option("--tool-groups", help="Explicit `mcp-tool-groups.json` path.")
    ] = None,
    preset: Annotated[
        str | None, typer.Option("--preset", help="Permission preset override.")
    ] = None,
    trust_policy: Annotated[
        bool, typer.Option("--trust-policy", help="Allow project policy auto-allow rules.")
    ] = False,
    output_format: Annotated[
        OutputFormat, typer.Option("--format", "-f", help="Output format: text or json.")
    ] = OutputFormat.TEXT,
) -> None:
    """Print resolved permissions and provider permission snippets."""
    app_ctx = build_mcp_app_context(ctx)
    try:
        snippet_providers: tuple[AnyMcpProviderId, ...] = (
            parse_cli_mcp_providers(provider) or SNIPPET_MCP_PROVIDERS
        )
        resolved = resolve_mcp_cli_inputs(
            ctx=app_ctx,
            spec=spec,
            policy_path=policy,
            servers_path=servers,
            tool_groups=tool_groups,
            is_global=is_global,
            project=project,
            output_root=output_root,
            raw_providers=None,
            raw_preset=preset,
            trust_policy=trust_policy,
        )
        eff_servers = tuple(
            sorted({str(k) for k in resolved.servers} | set(resolved.policy.expanded_include()))
        )
        outcome = print_mcp_permissions(
            policy=resolved.policy,
            servers=eff_servers,
            catalog=resolved.catalog,
            trusted=resolved.trusted,
            providers=snippet_providers,
            preset_override=resolved.preset,
            scope=resolved.scope,
        )
    except DomainError as exc:
        emit_domain_error(output_format, "mcp print-permissions", exc)
        raise typer.Exit(code=int(exc.exit_code)) from None
    _emit_print_permissions_output(output_format, snippet_providers, outcome)


def cmd_mcp_schema(
    ctx: typer.Context,
    scope: Annotated[
        McpSchemaScope, typer.Option("--scope", help="Schema root: bundle, policy, or tool-groups.")
    ] = "bundle",
    output: Annotated[
        Path | None, typer.Option("--output", "-o", help="Optional path to write JSON Schema.")
    ] = None,
    output_format: Annotated[
        OutputFormat, typer.Option("--format", "-f", help="Output format: text or json.")
    ] = OutputFormat.TEXT,
) -> None:
    """Export deterministic Draft 2020-12 JSON Schema for MCP models."""
    app_ctx = build_mcp_app_context(ctx)
    if output is not None:
        try:
            _ = write_mcp_schema_file(output, scope, app_ctx)
        except DomainError as exc:
            emit_domain_error(output_format, "mcp schema", exc)
            raise typer.Exit(code=int(exc.exit_code)) from None
    if output_format is OutputFormat.JSON:
        emit_json(build_mcp_schema_envelope(scope, output))
    elif output is None:
        emit_raw_stdout(export_mcp_schema(scope=scope))


def register_mcp_extra_commands(mcp_app: typer.Typer) -> None:
    """Register `init`, `print-permissions`, and `schema` on the hardened `mcp_app`."""
    _ = mcp_app.command("init")(cmd_mcp_init)
    _ = mcp_app.command("print-permissions")(cmd_mcp_print_permissions)
    _ = mcp_app.command("schema")(cmd_mcp_schema)


__all__ = ["build_mcp_app_context", "parse_cli_mcp_providers", "register_mcp_extra_commands"]
