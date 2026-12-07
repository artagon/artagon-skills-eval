"""Stage trial-local MCP, system prompt, and hook configuration files (atomic, 0600).

Every destination must resolve inside the trial root. A destination outside the root, or one
reached through a symlink, fails closed with `Error(IsolationTamperError)` (exit 5).
"""

from __future__ import annotations

import json
import os
import tomllib
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path

from expression import Error, Ok

from artagon_eval_core.domain.capability import HookTargetRouting
from artagon_eval_core.domain.errors import EvalError, EvalResult, SchemaUsageError
from artagon_eval_core.domain.planner_models import PlannedMcpServer, TrialPlan
from artagon_eval_core.domain.primitives import static_redacted_literal
from artagon_eval_core.plugins.hooks_compiler import merge_hook_text, resolve_hook_target_paths
from artagon_eval_core.plugins.hookspecs import HookContribution
from artagon_eval_core.ports.effects import FilesystemPort
from artagon_eval_core.shell.cassette_io import is_mapping, is_sequence
from artagon_eval_core.shell.custody_fs import is_symlink, tamper

__all__ = [
    "CassetteCommand",
    "no_cassette_command",
    "render_mcp_config",
    "stage_hooks",
    "stage_mcp_config",
    "stage_system_prompt",
    "write_confined",
]

type CassetteCommand = Callable[[PlannedMcpServer], tuple[str, ...]]
type _Entry = dict[str, object]


def _usage(reason_code: str) -> EvalError:
    return SchemaUsageError(
        reason_code=reason_code,
        message=static_redacted_literal("Trial configuration could not be staged"),
    )


def no_cassette_command(server: PlannedMcpServer) -> tuple[str, ...]:
    """Default composer: no cassette proxy is available, so a cassette server is unplannable."""
    del server
    return ()


def write_confined(fs: FilesystemPort, root: Path, path: Path, text: str) -> EvalResult[str]:
    """Write `text` 0600 at `path` only when the resolved parent stays inside `root`."""
    real_root = Path(os.path.realpath(root))
    parent = Path(os.path.realpath(path.parent))
    inside = parent == real_root or real_root in parent.parents
    if not inside or is_symlink(path):
        return Error(tamper("staging_outside_trial_root"))
    target = parent / path.name
    return (
        fs.create_private_dir_0700(parent)
        .bind(lambda _: fs.atomic_write_0600(target, text.encode("utf-8")))
        .map(lambda _: str(target))
    )


def _stdio_entry(argv: tuple[str, ...], env: Mapping[str, str]) -> _Entry | None:
    if not argv:
        return None
    return {"command": argv[0], "args": list(argv[1:]), "env": dict(sorted(env.items()))}


def _server_entry(server: PlannedMcpServer, cassette_command: CassetteCommand) -> _Entry | None:
    match server.transport:
        case "http":
            return server.url.map(_http_entry).default_value(None)
        case "stdio":
            return _stdio_entry(server.command, server.env)
        case "cassette_replay" | "cassette_record":
            return _stdio_entry(cassette_command(server), server.env)


def _http_entry(url: str) -> _Entry | None:
    return {"type": "http", "url": url}


def _toml_value(value: object) -> str:
    if is_mapping(value):
        pairs = (f"{json.dumps(str(k))} = {_toml_value(v)}" for k, v in value.items())
        return "{ " + ", ".join(pairs) + " }" if value else "{}"
    if is_sequence(value):
        return "[" + ", ".join(_toml_value(item) for item in value) + "]"
    return json.dumps(str(value))


def _render_toml(entries: Mapping[str, _Entry]) -> EvalResult[str]:
    lines: list[str] = []
    for name, entry in entries.items():
        lines.append(f"[mcp_servers.{json.dumps(name)}]")
        lines.extend(f"{key} = {_toml_value(value)}" for key, value in entry.items())
        lines.append("")
    text = "\n".join(lines)
    try:
        _ = tomllib.loads(text)
    except ValueError:
        return Error(_usage("mcp_config_not_toml_safe"))
    return Ok(text)


def render_mcp_config(
    servers: tuple[PlannedMcpServer, ...],
    *,
    as_toml: bool = False,
    cassette_command: CassetteCommand = no_cassette_command,
) -> EvalResult[str]:
    """Render `{"mcpServers": ...}` JSON, or `[mcp_servers.<name>]` TOML tables."""
    entries: dict[str, _Entry] = {}
    for server in sorted(servers, key=lambda item: item.name):
        entry = _server_entry(server, cassette_command)
        if entry is None or server.name in entries:
            return Error(_usage("mcp_server_unplannable"))
        entries[server.name] = entry
    if as_toml:
        return _render_toml(entries)
    return Ok(json.dumps({"mcpServers": entries}, indent=2, sort_keys=True) + "\n")


def stage_mcp_config(
    fs: FilesystemPort,
    plan: TrialPlan,
    root: Path,
    *,
    cassette_command: CassetteCommand = no_cassette_command,
) -> EvalResult[tuple[str, ...]]:
    """Write the MCP config at `plan.mcp_config_path`; no path means nothing to stage."""
    if plan.mcp_config_path.is_none():
        return Ok(())
    path = Path(plan.mcp_config_path.value)
    rendered = render_mcp_config(
        plan.mcp_servers, as_toml=path.suffix == ".toml", cassette_command=cassette_command
    )
    return rendered.bind(lambda text: write_confined(fs, root, path, text)).map(
        lambda staged: (staged,)
    )


def stage_system_prompt(
    fs: FilesystemPort, plan: TrialPlan, root: Path, text: str | None
) -> EvalResult[tuple[str, ...]]:
    """Write the system prompt file the planned argv refers to."""
    if plan.system_prompt_path.is_none():
        return Ok(())
    if text is None:
        return Error(_usage("system_prompt_text_missing"))
    path = Path(plan.system_prompt_path.value)
    return write_confined(fs, root, path, text).map(lambda staged: (staged,))


def stage_hooks(
    fs: FilesystemPort,
    routing: HookTargetRouting | None,
    contributions: Sequence[HookContribution],
    *,
    root: Path,
    home: Path,
    harness_home: Path,
) -> EvalResult[tuple[str, ...]]:
    """Encode the hook contributions in the harness dialect and write the trial hook file."""
    if routing is None or not contributions:
        return Ok(())
    try:
        paths = resolve_hook_target_paths(
            routing, env={}, home_dir=home, harness_home_dir=harness_home
        )
        text = merge_hook_text("", routing, contributions)
    except ValueError:
        return Error(_usage("invalid_hook_routing"))
    return write_confined(fs, root, paths.user_hook_path, text).map(lambda staged: (staged,))
