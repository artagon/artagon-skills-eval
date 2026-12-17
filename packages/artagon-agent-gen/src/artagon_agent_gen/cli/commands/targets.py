"""Lazy top-level `agent-gen targets` command backed by the single-source HarnessProfile registry."""

from __future__ import annotations

from typing import Annotated, Final

import typer

from artagon_agent_gen.cli.app import make_hardened_typer
from artagon_agent_gen.cli.output import (
    OutputFormat,
    emit_json,
    escape_markup,
    make_stdout_console,
)
from artagon_agent_gen.domain.errors import ExitCode
from artagon_agent_gen.domain.harnesses.ids import (
    ACTIVE_AGENT_TARGETS,
    ACTIVE_HOOK_TARGETS,
    ACTIVE_MCP_TARGETS,
    HarnessId,
)
from artagon_agent_gen.domain.harnesses.profile import HarnessProfile
from artagon_agent_gen.domain.harnesses.registry import HARNESS_REGISTRY, list_all_harnesses
from artagon_agent_gen.shell.mcp._ext_registry import EXTENDED_ONLY_MCP_PROVIDERS
from artagon_agent_gen.shell.targets.registry import EXTENDED_AGENT_EMITTER_REGISTRY

targets_app: Final[typer.Typer] = make_hardened_typer(
    name="targets",
    help_text="List supported compilation targets and harness capability matrix.",
)

_ACTIVE_AGENT_SET: Final[frozenset[HarnessId]] = frozenset(ACTIVE_AGENT_TARGETS)
_EXTENDED_AGENT_SET: Final[frozenset[HarnessId]] = frozenset(EXTENDED_AGENT_EMITTER_REGISTRY)
_ACTIVE_MCP_SET: Final[frozenset[HarnessId]] = frozenset(ACTIVE_MCP_TARGETS)
_EXTENDED_MCP_SET: Final[frozenset[HarnessId]] = frozenset(EXTENDED_ONLY_MCP_PROVIDERS)
_ACTIVE_HOOK_SET: Final[frozenset[HarnessId]] = frozenset(ACTIVE_HOOK_TARGETS)


def _agent_emitter_tier(hid: HarnessId) -> str:
    if hid in _ACTIVE_AGENT_SET:
        return "default"
    if hid in _EXTENDED_AGENT_SET:
        return "extended"
    return "none"


def _mcp_emitter_tier(hid: HarnessId) -> str:
    if hid in _ACTIVE_MCP_SET:
        return "default"
    if hid in _EXTENDED_MCP_SET:
        return "extended"
    return "none"


def _profile_row(profile: HarnessProfile) -> dict[str, object]:
    hid = profile.harness_id
    return {
        "display_name": profile.display_name,
        "agent_format": profile.agents.format,
        "agent_emitter": _agent_emitter_tier(hid),
        "tool_enforcement": profile.agents.tool_enforcement,
        "sandbox_modes": list(profile.agents.sandbox_modes),
        "mcp_kind": profile.mcp.kind,
        "mcp_emitter": _mcp_emitter_tier(hid),
        "hooks_kind": profile.hooks.kind,
        "hook_emitter": "active" if hid in _ACTIVE_HOOK_SET else "none",
        "skills_profile": (
            profile.skills.frontmatter_profile if profile.skills is not None else "none"
        ),
        "plugins_supported": profile.plugins.supported,
        "provenance": profile.version_pin.provenance,
        "schema_baseline_version": profile.version_pin.schema_baseline_version,
        "runtime_verified_version": profile.version_pin.runtime_verified_version,
    }


def _select_profiles(*, include_all_harnesses: bool) -> tuple[HarnessProfile, ...]:
    if include_all_harnesses:
        return list_all_harnesses()
    return tuple(HARNESS_REGISTRY[target] for target in ACTIVE_AGENT_TARGETS)


def _format_cell(kind: str, tier: str) -> str:
    return f"{kind} ({tier})" if tier != "none" else kind


@targets_app.command("targets")
def cmd_targets(
    output_format: Annotated[
        OutputFormat,
        typer.Option("--format", "-f", help="Output format: text or json."),
    ] = OutputFormat.TEXT,
    all_harnesses: Annotated[
        bool,
        typer.Option(
            "--all-harnesses",
            help="Include all 15 registered HarnessProfile entries instead of default 9 agent targets.",
        ),
    ] = False,
) -> None:
    """List supported compilation targets and their capability enforcement matrix."""
    profiles = _select_profiles(include_all_harnesses=all_harnesses)
    matrix: dict[str, object] = {
        profile.harness_id.value: _profile_row(profile) for profile in profiles
    }
    ext_agents = [t.value for t in EXTENDED_AGENT_EMITTER_REGISTRY]
    ext_mcp = [p.value for p in EXTENDED_ONLY_MCP_PROVIDERS]
    if output_format is OutputFormat.JSON:
        emit_json(
            {
                "ok": True,
                "command": "targets",
                "exit_code": int(ExitCode.OK),
                "targets": matrix,
                "extended_agent_targets": ext_agents,
                "extended_mcp_providers": ext_mcp,
            }
        )
        return

    from rich.table import Table

    console = make_stdout_console()
    title = (
        "Registered Harnesses & Capability Matrix (15 Harnesses)"
        if all_harnesses
        else "Supported Agent Targets & Enforcement Matrix (9 Default Targets)"
    )
    table = Table(title=title)
    table.add_column("Target", no_wrap=True)
    table.add_column("Agent Format")
    table.add_column("Enforcement")
    table.add_column("MCP Emitter")
    table.add_column("Hooks")
    table.add_column("Skills")
    table.add_column("Plugins")
    for profile in profiles:
        hid = profile.harness_id
        agent_cell = _format_cell(profile.agents.format, _agent_emitter_tier(hid))
        mcp_cell = _format_cell(profile.mcp.kind, _mcp_emitter_tier(hid))
        skills_cell = profile.skills.frontmatter_profile if profile.skills is not None else "-"
        table.add_row(
            escape_markup(hid.value),
            escape_markup(agent_cell),
            escape_markup(profile.agents.tool_enforcement),
            escape_markup(mcp_cell),
            escape_markup(profile.hooks.kind),
            escape_markup(skills_cell),
            "yes" if profile.plugins.supported else "no",
        )
    console.print(table)
    if not all_harnesses:
        console.print(
            f"Extended agent targets (-t): {', '.join(ext_agents)} | "
            f"Extended MCP providers (--provider): {', '.join(ext_mcp)} "
            "(pass --all-harnesses for all 15)",
            markup=False,
        )


__all__ = ["targets_app"]
