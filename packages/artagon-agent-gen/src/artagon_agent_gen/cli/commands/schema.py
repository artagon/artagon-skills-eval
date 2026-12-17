"""Lazy top-level `agent-gen schema` command exporting Draft 2020-12 JSON Schemas."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated, Final

import typer

from artagon_agent_gen.cli.app import make_hardened_typer
from artagon_agent_gen.cli.commands._agent_ops import build_cli_trust, write_confined_file
from artagon_agent_gen.cli.output import OutputFormat, emit_domain_error, emit_raw_stdout
from artagon_agent_gen.domain.errors import DomainError
from artagon_agent_gen.shell.targets.schema import AgentSchemaScope, render_agent_schema

schema_app: Final[typer.Typer] = make_hardened_typer(
    name="schema",
    help_text="Export deterministic Draft 2020-12 JSON Schema (bundle, agent, or harnesses).",
)


@schema_app.command("schema")
def cmd_schema(
    ctx: typer.Context,
    scope: Annotated[
        AgentSchemaScope,
        typer.Option("--scope", help="Schema root: bundle, agent, or harnesses."),
    ] = AgentSchemaScope.BUNDLE,
    output: Annotated[
        Path | None,
        typer.Option("--output", "-o", help="Optional confined path to write JSON Schema."),
    ] = None,
    output_format: Annotated[
        OutputFormat,
        typer.Option("--format", "-f", help="Error output format: text or json."),
    ] = OutputFormat.TEXT,
) -> None:
    """Export deterministic Draft 2020-12 JSON Schema for v2 bundle, agent, or harnesses."""
    app_ctx, _ = build_cli_trust(ctx)
    rendered = render_agent_schema(scope)
    if output is not None:
        try:
            write_confined_file(output, rendered.encode("utf-8"), app_ctx)
        except DomainError as exc:
            emit_domain_error(output_format, "schema", exc)
            raise typer.Exit(code=int(exc.exit_code)) from None
        return
    emit_raw_stdout(rendered)


__all__ = ["schema_app"]
