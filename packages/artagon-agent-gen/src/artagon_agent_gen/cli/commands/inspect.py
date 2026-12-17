"""Lazy top-level `agent-gen validate` and `agent-gen inspect` commands."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated, Final, cast

import typer

from artagon_agent_gen.cli.app import make_hardened_typer
from artagon_agent_gen.cli.commands._agent_ops import (
    ACTIVE_AGENT_TARGET_MAP,
    EXTENDED_AGENT_TARGET_MAP,
    build_cli_trust,
    load_and_compile_agents,
)
from artagon_agent_gen.cli.commands._migration_audit_cmd import run_migration_audit_command
from artagon_agent_gen.cli.output import (
    OutputFormat,
    emit_compile_text,
    emit_domain_error,
    emit_json,
    escape_markup,
    make_stdout_console,
)
from artagon_agent_gen.domain.agents.capabilities import ToolCapability, project_capabilities
from artagon_agent_gen.domain.agents.spec import AgentBundle, AgentTemplate
from artagon_agent_gen.domain.errors import DomainError, ExitCode
from artagon_agent_gen.domain.harnesses.ids import HarnessId
from artagon_agent_gen.shell.targets.compiler import CompileResult
from artagon_agent_gen.shell.targets.registry import AnyAgentTargetId

validate_app: Final[typer.Typer] = make_hardened_typer(
    name="validate",
    help_text="Validate spec schema, policies, templates, and dry-run compilation in memory.",
)
inspect_app: Final[typer.Typer] = make_hardened_typer(
    name="inspect",
    help_text="Inspect agents, access policies, projected tools per target, and planned artifacts.",
)


def _project_tools(
    capabilities: tuple[ToolCapability, ...], target: AnyAgentTargetId
) -> tuple[str, ...]:
    active = ACTIVE_AGENT_TARGET_MAP.get(target)
    if active is not None:
        return project_capabilities(capabilities, active)
    if target is HarnessId.ANTIGRAVITY_IDE:
        return project_capabilities(capabilities, HarnessId.ANTIGRAVITY)
    return ()


def _summarize_one_agent(
    ag: AgentTemplate,
    selected: tuple[AnyAgentTargetId, ...] | None,
    ext_selected: tuple[AnyAgentTargetId, ...],
) -> dict[str, object]:
    active: list[AnyAgentTargetId] = [t for t in ag.targets if selected is None or t in selected]
    active.extend(t for t in ext_selected if t not in active)
    return {
        "slug": str(ag.slug),
        "policy": ag.policy.kind,
        "targets": [t.value for t in active],
        "projected_tools": {t.value: list(_project_tools(ag.capabilities, t)) for t in active},
    }


def build_inspect_summaries(
    loaded: AgentBundle, selected: tuple[AnyAgentTargetId, ...] | None
) -> list[dict[str, object]]:
    """Build deterministic JSON-safe agent inspection rows across selected targets."""
    ext_selected: tuple[AnyAgentTargetId, ...] = (
        tuple(EXTENDED_AGENT_TARGET_MAP[t] for t in selected if t in EXTENDED_AGENT_TARGET_MAP)
        if selected is not None
        else ()
    )
    return [_summarize_one_agent(ag, selected, ext_selected) for ag in loaded.agents]


def _render_inspect_table(
    bundle_name: str,
    agent_summaries: list[dict[str, object]],
    result: CompileResult,
) -> None:
    from rich.table import Table

    console = make_stdout_console()
    table = Table(title=f"Bundle: {escape_markup(bundle_name)}")
    table.add_column("Agent")
    table.add_column("Policy")
    table.add_column("Targets")
    for row in agent_summaries:
        raw_targets = row["targets"]
        tstr = (
            ", ".join(str(x) for x in cast("list[object]", raw_targets))
            if isinstance(raw_targets, list)
            else ""
        )
        table.add_row(
            escape_markup(str(row["slug"])),
            escape_markup(str(row["policy"])),
            escape_markup(tstr),
        )
    console.print(table)
    emit_compile_text("inspect", result)


@validate_app.command("validate")
def cmd_validate(
    ctx: typer.Context,
    spec: Annotated[
        str | None,
        typer.Argument(help="Spec path (.yaml, .yml, .json, .toml, .md, or .py[:fn])."),
    ] = None,
    targets: Annotated[
        str | None,
        typer.Option("--targets", "-t", help="Comma-separated target subset."),
    ] = None,
    strict_projections: Annotated[
        bool,
        typer.Option(
            "--strict-projections",
            help="Fail on unacknowledged lossy projections.",
        ),
    ] = False,
    allow_python_dsl: Annotated[
        bool,
        typer.Option(
            "--allow-python-dsl",
            help="Authorize executing confined Python DSL specs.",
        ),
    ] = False,
    allow_bundled_hooks: Annotated[
        bool,
        typer.Option(
            "--allow-bundled-hooks",
            help="Authorize emitting executable bundled hooks.",
        ),
    ] = False,
    allow_project_stdio_mcp: Annotated[
        bool,
        typer.Option(
            "--allow-project-stdio-mcp",
            help="Authorize project-scope stdio MCP servers.",
        ),
    ] = False,
    output_format: Annotated[
        OutputFormat,
        typer.Option("--format", "-f", help="Output format: text or json."),
    ] = OutputFormat.TEXT,
    migration_audit: Annotated[
        Path | None,
        typer.Option(
            "--migration-audit",
            help="Read-only audit of a directory for legacy .py specs and YAML 1.1 scalars.",
        ),
    ] = None,
) -> None:
    """Validate spec schema, policies, templates, and dry-run compilation in memory."""
    if migration_audit is not None:
        run_migration_audit_command(migration_audit, output_format)
    if spec is None:
        raise typer.BadParameter("SPEC is required unless --migration-audit is given")
    app_ctx, trust = build_cli_trust(
        ctx,
        allow_python_dsl=allow_python_dsl,
        allow_bundled_hooks=allow_bundled_hooks,
        allow_project_stdio_mcp=allow_project_stdio_mcp,
    )
    try:
        _, _, result, _ = load_and_compile_agents(
            spec,
            targets=targets,
            output_dir=None,
            sync_manifests=False,
            strict_projections=strict_projections,
            app_ctx=app_ctx,
            trust=trust,
        )
    except DomainError as exc:
        emit_domain_error(output_format, "validate", exc)
        raise typer.Exit(code=int(exc.exit_code)) from None

    if output_format is OutputFormat.JSON:
        emit_json(
            {
                "ok": True,
                "command": "validate",
                "exit_code": int(ExitCode.OK),
                "artifact_count": len(result.artifacts),
                "warnings": [warn.to_dict() for warn in result.warnings],
            }
        )
        return
    emit_compile_text("validate", result)


@inspect_app.command("inspect")
def cmd_inspect(
    ctx: typer.Context,
    spec: Annotated[
        str,
        typer.Argument(help="Spec path (.yaml, .yml, .json, .toml, .md, or .py[:fn])."),
    ],
    targets: Annotated[
        str | None,
        typer.Option("--targets", "-t", help="Comma-separated target subset."),
    ] = None,
    allow_python_dsl: Annotated[
        bool,
        typer.Option(
            "--allow-python-dsl",
            help="Authorize executing confined Python DSL specs.",
        ),
    ] = False,
    allow_bundled_hooks: Annotated[
        bool,
        typer.Option(
            "--allow-bundled-hooks",
            help="Authorize emitting executable bundled hooks.",
        ),
    ] = False,
    allow_project_stdio_mcp: Annotated[
        bool,
        typer.Option(
            "--allow-project-stdio-mcp",
            help="Authorize project-scope stdio MCP servers.",
        ),
    ] = False,
    output_format: Annotated[
        OutputFormat,
        typer.Option("--format", "-f", help="Output format: text or json."),
    ] = OutputFormat.TEXT,
) -> None:
    """Inspect agents, access policies, projected tools per target, and planned artifacts."""
    app_ctx, trust = build_cli_trust(
        ctx,
        allow_python_dsl=allow_python_dsl,
        allow_bundled_hooks=allow_bundled_hooks,
        allow_project_stdio_mcp=allow_project_stdio_mcp,
    )
    try:
        loaded, selected, result, _ = load_and_compile_agents(
            spec,
            targets=targets,
            output_dir=None,
            sync_manifests=False,
            strict_projections=False,
            app_ctx=app_ctx,
            trust=trust,
        )
    except DomainError as exc:
        emit_domain_error(output_format, "inspect", exc)
        raise typer.Exit(code=int(exc.exit_code)) from None

    summaries = build_inspect_summaries(loaded, selected)
    if output_format is OutputFormat.JSON:
        emit_json(
            {
                "ok": True,
                "command": "inspect",
                "exit_code": int(ExitCode.OK),
                "bundle": str(loaded.name),
                "agents": summaries,
                "artifacts": [art.to_summary_dict() for art in result.artifacts],
                "warnings": [warn.to_dict() for warn in result.warnings],
            }
        )
        return
    _render_inspect_table(str(loaded.name), summaries, result)


__all__ = ["build_inspect_summaries", "inspect_app", "validate_app"]
