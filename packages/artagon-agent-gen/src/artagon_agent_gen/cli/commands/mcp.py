"""Hardened Typer v2.1 `agent-gen mcp` subcommand group (sync, init, check, print-permissions, schema)."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

import typer

from artagon_agent_gen.cli.app import make_hardened_typer
from artagon_agent_gen.cli.commands._mcp_extra import (
    build_mcp_app_context,
    parse_cli_mcp_providers,
    register_mcp_extra_commands,
)
from artagon_agent_gen.cli.output import (
    OutputFormat,
    emit_domain_error,
    emit_json,
    emit_mcp_check_failure,
    emit_mcp_sync_text,
    emit_raw_stdout,
    make_stdout_console,
)
from artagon_agent_gen.domain.errors import DomainError, ExitCode
from artagon_agent_gen.shell.mcp._change_report import (
    change_payload,
    change_text,
    mcp_check_view,
    plan_expected_text,
)
from artagon_agent_gen.shell.mcp._cli_inputs import resolve_mcp_cli_inputs
from artagon_agent_gen.shell.mcp._ext_registry import AnyMcpProviderId
from artagon_agent_gen.shell.mcp.pipeline import check_mcp, sync_mcp

mcp_app: typer.Typer = make_hardened_typer(
    name="mcp",
    help_text="MCP server declarations, tool-group permissions, and per-provider additive sync.",
)

_SpecOpt = Annotated[
    Path | None, typer.Option("--spec", "-s", help="Optional v2 MCP YAML/JSON bundle.")
]
_ProviderOpt = Annotated[
    list[str] | None,
    typer.Option(
        "--provider",
        "--agent",
        help="Repeatable provider filter (active + extended: gemini, cursor, windsurf, qwen, opencode, antigravity_ide).",
    ),
]
_PolicyOpt = Annotated[
    Path | None, typer.Option("--policy", help="Explicit `.mcp-policy.json` path.")
]
_ServersOpt = Annotated[
    Path | None, typer.Option("--servers", help="Explicit MCP servers JSON/YAML path.")
]
_ToolGroupsOpt = Annotated[
    Path | None, typer.Option("--tool-groups", help="Explicit `mcp-tool-groups.json` path.")
]
_PresetOpt = Annotated[str | None, typer.Option("--preset", help="Permission preset override.")]
_FormatOpt = Annotated[
    OutputFormat, typer.Option("--format", "-f", help="Output format: text or json.")
]
_StatOpt = Annotated[bool, typer.Option("--stat", help="Summarize per-file change counts.")]


@mcp_app.command("compile", help="Alias of `mcp sync` with uniform compile flags.")
@mcp_app.command("sync")
def cmd_mcp_sync(
    ctx: typer.Context,
    spec: _SpecOpt = None,
    is_global: Annotated[
        bool, typer.Option("--global", help="Sync user-global MCP configs.")
    ] = False,
    project: Annotated[
        Path | None, typer.Option("--project", help="Sync project-local MCP configs.")
    ] = None,
    output_root: Annotated[
        Path | None,
        typer.Option("--output-root", "-o", help="Isolated root directory for writes."),
    ] = None,
    provider: _ProviderOpt = None,
    policy: _PolicyOpt = None,
    servers: _ServersOpt = None,
    tool_groups: _ToolGroupsOpt = None,
    preset: _PresetOpt = None,
    shared_permissions: Annotated[
        bool,
        typer.Option(
            "--shared-permissions",
            help="Write Claude project permissions to .claude/settings.json.",
        ),
    ] = False,
    trust_policy: Annotated[
        bool, typer.Option("--trust-policy", help="Allow project policy auto-allow rules.")
    ] = False,
    allow_project_stdio_mcp: Annotated[
        bool,
        typer.Option(
            "--allow-project-stdio-mcp",
            help="Authorize emitting project-scope stdio MCP commands.",
        ),
    ] = False,
    no_permissions: Annotated[
        bool, typer.Option("--no-permissions", help="Skip permission file rendering.")
    ] = False,
    dry_run: Annotated[
        bool,
        typer.Option("--dry-run", help="Preview redacted outputs without writing disk."),
    ] = False,
    force: Annotated[
        bool,
        typer.Option("--force", help="Allow mode widening or overwrite where permitted."),
    ] = False,
    diff: Annotated[bool, typer.Option("--diff", help="Show redacted unified diffs.")] = False,
    stat: _StatOpt = False,
    prune: Annotated[
        bool,
        typer.Option("--prune", help="Remove ledger-owned servers that policy now excludes."),
    ] = False,
    output_format: _FormatOpt = OutputFormat.TEXT,
) -> None:
    """Sync MCP server configs and tool-group permissions atomically across providers."""
    app_ctx = build_mcp_app_context(ctx, allow_project_stdio_mcp=allow_project_stdio_mcp)
    command = f"mcp {ctx.info_name or 'sync'}"
    try:
        cli_providers = parse_cli_mcp_providers(provider)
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
            shared_permissions=shared_permissions,
            trust_policy=trust_policy,
        )
        eff_providers: tuple[AnyMcpProviderId, ...] = (
            cli_providers if cli_providers is not None else resolved.providers
        )
        outcome = sync_mcp(
            target_root=resolved.target_root,
            scope=resolved.scope,
            servers=resolved.servers,
            policy=resolved.policy,
            catalog=resolved.catalog,
            ctx=app_ctx,
            providers=eff_providers,
            preset_override=resolved.preset,
            trust_policy=trust_policy,
            render_permissions=not no_permissions,
            dry_run=dry_run,
            force=force,
            prune=prune,
            collect_changes=diff or stat,
        )
    except DomainError as exc:
        emit_domain_error(output_format, command, exc)
        raise typer.Exit(code=int(exc.exit_code)) from None

    expected = plan_expected_text(outcome.planned.plan)
    if output_format is OutputFormat.JSON:
        emit_json(
            {
                "ok": True,
                "command": command,
                "exit_code": int(ExitCode.OK),
                **outcome.to_dict(),
                **change_payload(outcome.changes, expected, diff=diff, stat=stat),
            }
        )
        return
    emit_mcp_sync_text(outcome)
    emit_raw_stdout(change_text(outcome.changes, expected, diff=diff, stat=stat))
    if outcome.prune is not None:
        emit_raw_stdout(
            f"pruned={len(outcome.prune.pruned)} skipped={len(outcome.prune.skipped)}\n"
        )


@mcp_app.command("check")
def cmd_mcp_check(
    ctx: typer.Context,
    spec: _SpecOpt = None,
    is_global: Annotated[
        bool, typer.Option("--global", help="Check user-global MCP configs.")
    ] = False,
    project: Annotated[
        Path | None, typer.Option("--project", help="Check project-local MCP configs.")
    ] = None,
    output_root: Annotated[
        Path | None,
        typer.Option("--output-root", "-o", help="Isolated root directory to check."),
    ] = None,
    provider: _ProviderOpt = None,
    policy: _PolicyOpt = None,
    servers: _ServersOpt = None,
    tool_groups: _ToolGroupsOpt = None,
    preset: _PresetOpt = None,
    shared_permissions: Annotated[
        bool,
        typer.Option("--shared-permissions", help="Check shared .claude/settings.json."),
    ] = False,
    trust_policy: Annotated[
        bool,
        typer.Option("--trust-policy", help="Evaluate project policy with trust enabled."),
    ] = False,
    allow_project_stdio_mcp: Annotated[
        bool,
        typer.Option(
            "--allow-project-stdio-mcp",
            help="Authorize checking project-scope stdio MCP commands.",
        ),
    ] = False,
    ci: Annotated[
        bool,
        typer.Option("--ci", help="Scan non-local project MCP files outside a git worktree."),
    ] = False,
    stat: _StatOpt = False,
    no_diff: Annotated[
        bool, typer.Option("--no-diff", help="Omit diff bodies from drift output.")
    ] = False,
    output_format: _FormatOpt = OutputFormat.TEXT,
) -> None:
    """Read-only check for policy errors, home-path leaks (exit 3), and drift (exit 10)."""
    app_ctx = build_mcp_app_context(ctx, allow_project_stdio_mcp=allow_project_stdio_mcp)
    try:
        cli_providers = parse_cli_mcp_providers(provider)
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
            shared_permissions=shared_permissions,
            trust_policy=trust_policy,
        )
        eff_providers: tuple[AnyMcpProviderId, ...] = (
            cli_providers if cli_providers is not None else resolved.providers
        )
        checked = check_mcp(
            target_root=resolved.target_root,
            scope=resolved.scope,
            servers=resolved.servers,
            policy=resolved.policy,
            catalog=resolved.catalog,
            ctx=app_ctx,
            providers=eff_providers,
            preset_override=resolved.preset,
            trust_policy=trust_policy,
            ci_mode=ci,
        )
    except DomainError as exc:
        emit_domain_error(output_format, "mcp check", exc)
        raise typer.Exit(code=int(exc.exit_code)) from None

    outcome = mcp_check_view(checked, stat=stat, no_diff=no_diff)
    stat_text = change_text(
        checked.drift, plan_expected_text(checked.planned.plan), diff=False, stat=stat
    )
    if not outcome.clean:
        code = emit_mcp_check_failure(output_format, outcome)
        if output_format is OutputFormat.TEXT:
            emit_raw_stdout(stat_text)
        raise typer.Exit(code=code)
    if output_format is OutputFormat.JSON:
        emit_json({"ok": True, "command": "mcp check", **outcome.to_dict()})
        return
    make_stdout_console().print(
        f"[green][OK][/green] command=mcp check "
        f"files={len(outcome.planned.plan.files)} drifts=0 leaks=0"
    )
    emit_raw_stdout(stat_text)


register_mcp_extra_commands(mcp_app)

__all__ = ["mcp_app"]
