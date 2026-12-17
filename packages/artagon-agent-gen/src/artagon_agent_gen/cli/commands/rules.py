"""Hardened Typer v2.2 `agent-gen rules` subcommand group (compile, check, validate, schema)."""

from __future__ import annotations

from enum import StrEnum
from pathlib import Path
from typing import Annotated, Final

import typer
from pydantic import TypeAdapter

from artagon_agent_gen.cli.app import make_hardened_typer
from artagon_agent_gen.cli.output import (
    OutputFormat,
    emit_domain_error,
    emit_json,
    make_stderr_console,
    make_stdout_console,
    safe_text,
)
from artagon_agent_gen.domain.config.drift import DriftReport
from artagon_agent_gen.domain.errors import DomainError, ExitCode
from artagon_agent_gen.domain.primitives import RawEnvVarName
from artagon_agent_gen.domain.templates.workspace_rules import (
    WorkspaceRuleBundle,
    WorkspaceRulePolicy,
)
from artagon_agent_gen.shell.bootstrap import build_app_context
from artagon_agent_gen.shell.templates.workspace_rules import (
    check_workspace_rules,
    compile_workspace_rules,
    validate_workspace_rules,
)

DEFAULT_BUNDLE_PATH: Final[Path] = Path("authoring/rules/bundle.yaml")
_CODEX_RUNTIME_ENV_KEYS: Final[tuple[RawEnvVarName, ...]] = (
    RawEnvVarName("PATH"),
    RawEnvVarName("LANG"),
    RawEnvVarName("LC_ALL"),
    RawEnvVarName("LC_CTYPE"),
)
_BUNDLE_SCHEMA_ADAPTER: Final[TypeAdapter[WorkspaceRuleBundle]] = TypeAdapter(WorkspaceRuleBundle)
_POLICY_SCHEMA_ADAPTER: Final[TypeAdapter[WorkspaceRulePolicy]] = TypeAdapter(WorkspaceRulePolicy)


def _read_codex_runtime_env() -> dict[str, str]:
    env = build_app_context().env
    return {
        str(key): value for key in _CODEX_RUNTIME_ENV_KEYS if (value := env.get(key)) is not None
    }


rules_app: Final[typer.Typer] = make_hardened_typer(
    name="rules",
    help_text="Compile, check, validate, and export schemas for workspace rules (rule-gen/v2).",
)


class RulesLayout(StrEnum):
    """Supported target directory layout for workspace rule compilation."""

    WORKSPACE = "workspace"


class RulesSchemaTarget(StrEnum):
    """Selectable Draft 2020-12 JSON Schema target for `agent-gen rules schema`."""

    BUNDLE = "bundle"
    POLICY = "policy"


_BundleArg = Annotated[
    Path,
    typer.Argument(help="Workspace rule bundle YAML path (default: authoring/rules/bundle.yaml)."),
]
_PolicyOpt = Annotated[
    Path | None,
    typer.Option("--policy", help="Optional independent anti-self-weakening policy YAML path."),
]
_LayoutOpt = Annotated[
    RulesLayout,
    typer.Option("--layout", help="Target directory layout (strictly 'workspace')."),
]
_RootOpt = Annotated[
    Path,
    typer.Option("--root", help="Workspace root directory (default: current directory)."),
]
_FormatOpt = Annotated[
    OutputFormat,
    typer.Option("--format", "-f", help="Output format: text or json."),
]
_DryRunOpt = Annotated[
    bool,
    typer.Option("--dry-run", help="Preview changes without modifying disk."),
]
_CodexEngineOpt = Annotated[
    bool,
    typer.Option("--codex-engine", help="Verify staged .codex/rules/*.rules via codex execpolicy."),
]
_RequireCodexOpt = Annotated[
    bool,
    typer.Option("--require-codex", help="Fail closed when the codex binary is unavailable."),
]
_SchemaTargetOpt = Annotated[
    RulesSchemaTarget,
    typer.Option("--target", help="Schema model to export: bundle or policy."),
]


def _emit_redacted_drift_text(drift: DriftReport) -> None:
    console = make_stderr_console()
    for entry in drift.entries:
        exp_sha = "-" if entry.expected_sha256 is None else str(entry.expected_sha256)[:12]
        act_sha = "-" if entry.actual_sha256 is None else str(entry.actual_sha256)[:12]
        line = (
            f"DRIFT {entry.kind.value} {entry.rel_path} expected_sha={exp_sha} actual_sha={act_sha}"
        )
        console.print(safe_text(line), markup=False)


def _handle_error(fmt: OutputFormat, command: str, err: DomainError) -> None:
    emit_domain_error(fmt, command, err)
    raise typer.Exit(code=int(err.exit_code))


@rules_app.command("compile")
def compile_cmd(
    bundle: _BundleArg = DEFAULT_BUNDLE_PATH,
    policy: _PolicyOpt = None,
    layout: _LayoutOpt = RulesLayout.WORKSPACE,
    root: _RootOpt = Path("."),
    dry_run: _DryRunOpt = False,
    output_format: _FormatOpt = OutputFormat.TEXT,
) -> None:
    """Compile a rule-gen/v2 bundle transactionally into the closed 3-directory allowlist."""
    _ = layout
    try:
        outcome = compile_workspace_rules(
            bundle,
            root,
            policy_path=policy,
            dry_run=dry_run,
        )
    except DomainError as exc:
        _handle_error(output_format, "rules compile", exc)
        return
    if output_format is OutputFormat.JSON:
        emit_json({"command": "rules compile", **outcome.to_dict()})
        return
    console = make_stdout_console()
    mode = "dry-run" if outcome.dry_run else "ok"
    summary = (
        f"OK rules compile ({mode}): written={len(outcome.written)} "
        f"unchanged={len(outcome.unchanged)} recovered={outcome.recovered_journal}"
    )
    console.print(safe_text(summary), markup=False)


@rules_app.command("check")
def check_cmd(
    bundle: _BundleArg = DEFAULT_BUNDLE_PATH,
    policy: _PolicyOpt = None,
    layout: _LayoutOpt = RulesLayout.WORKSPACE,
    root: _RootOpt = Path("."),
    codex_engine: _CodexEngineOpt = False,
    require_codex: _RequireCodexOpt = False,
    output_format: _FormatOpt = OutputFormat.TEXT,
) -> None:
    """Verify workspace rules inventory, metadata-only drift (exit 10), and optional Codex engine."""
    _ = layout
    try:
        outcome = check_workspace_rules(
            bundle,
            root,
            policy_path=policy,
            codex_engine=codex_engine,
            require_codex=require_codex,
            base_env=_read_codex_runtime_env(),
        )
    except DomainError as exc:
        _handle_error(output_format, "rules check", exc)
        return
    if output_format is OutputFormat.JSON:
        emit_json({"command": "rules check", **outcome.to_dict()})
    elif outcome.drift.has_drift:
        _emit_redacted_drift_text(outcome.drift)
    else:
        if outcome.codex_engine.status == "skipped_absent":
            make_stderr_console().print(
                "SKIP codex-engine: 'codex' binary not found on PATH", markup=False
            )
        console = make_stdout_console()
        summary = (
            f"OK rules check: files={len(outcome.rendered)} "
            f"codex_engine={outcome.codex_engine.status}"
        )
        console.print(safe_text(summary), markup=False)
    if outcome.exit_code is not ExitCode.OK:
        raise typer.Exit(code=int(outcome.exit_code))


@rules_app.command("validate")
def validate_cmd(
    bundle: _BundleArg = DEFAULT_BUNDLE_PATH,
    policy: _PolicyOpt = None,
    codex_engine: _CodexEngineOpt = False,
    require_codex: _RequireCodexOpt = False,
    output_format: _FormatOpt = OutputFormat.TEXT,
) -> None:
    """Validate bundle, bodies, policy, and rendered payloads strictly in memory."""
    try:
        outcome = validate_workspace_rules(
            bundle,
            policy_path=policy,
            codex_engine=codex_engine,
            require_codex=require_codex,
            base_env=_read_codex_runtime_env(),
        )
    except DomainError as exc:
        _handle_error(output_format, "rules validate", exc)
        return
    if output_format is OutputFormat.JSON:
        emit_json({"command": "rules validate", **outcome.to_dict()})
        return
    console = make_stdout_console()
    summary = (
        f"OK rules validate: files={len(outcome.rendered)} "
        f"codex_engine={outcome.codex_engine.status}"
    )
    console.print(safe_text(summary), markup=False)


@rules_app.command("schema")
def schema_cmd(
    target: _SchemaTargetOpt = RulesSchemaTarget.BUNDLE,
    output_format: _FormatOpt = OutputFormat.JSON,
) -> None:
    """Export deterministic Draft 2020-12 JSON Schema for rule-gen/v2 bundle or policy."""
    _ = output_format
    schema = (
        _BUNDLE_SCHEMA_ADAPTER.json_schema(mode="validation")
        if target is RulesSchemaTarget.BUNDLE
        else _POLICY_SCHEMA_ADAPTER.json_schema(mode="validation")
    )
    emit_json(schema)


__all__ = ["RulesLayout", "RulesSchemaTarget", "rules_app"]
