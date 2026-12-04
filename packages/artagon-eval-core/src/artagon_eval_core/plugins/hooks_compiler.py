"""Resolve hook paths and compile harness lifecycle hook contributions."""

from __future__ import annotations

import re
import shlex
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Final, Literal

import pluggy

from artagon_eval_core.domain.capability import HookDialectName, HookTargetRouting
from artagon_eval_core.domain.types import FrozenModel
from artagon_eval_core.plugins.hooks_dialects import encode_hooks_for_routing, merge_hook_text
from artagon_eval_core.plugins.hookspecs import (
    HOOKSPEC_NAMESPACE,
    HarnessHookSpec,
    HookBuildContext,
    HookContribution,
    hookimpl,
)

__all__ = [
    "EvalTraceHookPlugin",
    "HookResolvedPaths",
    "build_shim_module_command",
    "create_hook_plugin_manager",
    "encode_hooks_for_routing",
    "merge_hook_text",
    "resolve_hook_target_paths",
]

HOOK_SINK_MODULE: Final[str] = "artagon_eval_core.shims.hook_sink"
_MODULE_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*")


class HookResolvedPaths(FrozenModel):
    """Hook configuration paths selected for a harness and its workspace."""

    user_hook_path: Path
    workspace_hook_path: Path | None = None
    format: Literal["json", "toml"] = "json"
    dialect: HookDialectName


def build_shim_module_command(
    shim_python_executable: str,
    pythonpath_src: str,
    module_name: str,
    extra_args: Sequence[str] = (),
) -> str:
    """Build the shell command while preserving the interpreter and argument boundaries."""
    if not _MODULE_NAME.fullmatch(module_name):
        msg = "invalid Python module name for hook command"
        raise ValueError(msg)
    if not shim_python_executable or not pythonpath_src:
        msg = "hook command requires an interpreter and source path"
        raise ValueError(msg)
    args = (
        "env",
        "PYTHONSAFEPATH=1",
        f"PYTHONPATH={pythonpath_src}",
        shim_python_executable,
        "-P",
        "-s",
        "-m",
        module_name,
        *extra_args,
    )
    if any("\0" in arg for arg in args):
        msg = "hook command contains a NUL byte"
        raise ValueError(msg)
    return shlex.join(args)


def _relative_path(value: str) -> Path:
    relative = Path(value)
    if relative.is_absolute() or ".." in relative.parts or "\0" in value:
        msg = "hook routing path must stay inside its base directory"
        raise ValueError(msg)
    return relative


def _user_hook_base(
    routing: HookTargetRouting,
    env: Mapping[str, str],
    home_dir: Path | None,
    harness_home_dir: Path | None,
) -> Path:
    if routing.home_env_var.is_some():
        if harness_home_dir is not None:
            return harness_home_dir
        override = env.get(routing.home_env_var.value, "").strip()
        if override:
            return Path(override).expanduser()
    env_home = env.get("HOME")
    home = home_dir or (Path(env_home).expanduser() if env_home else Path.home())
    return home / _relative_path(routing.default_home_rel)


def resolve_hook_target_paths(
    routing: HookTargetRouting,
    *,
    env: Mapping[str, str] | None = None,
    home_dir: Path | None = None,
    harness_home_dir: Path | None = None,
    workspace_dir: Path | None = None,
) -> HookResolvedPaths:
    """Apply explicit harness home, declared environment, and default home in order."""
    home = _user_hook_base(routing, env or {}, home_dir, harness_home_dir)
    workspace_hook_rel = routing.workspace_hook_rel
    workspace_hook_path = (
        workspace_dir / _relative_path(workspace_hook_rel.value)
        if workspace_dir is not None and workspace_hook_rel.is_some()
        else None
    )
    return HookResolvedPaths(
        user_hook_path=home / _relative_path(routing.user_hook_rel),
        workspace_hook_path=workspace_hook_path,
        format=routing.format,
        dialect=routing.dialect,
    )


def _matcher_for_event(routing: HookTargetRouting, event: str) -> str | None:
    if event in routing.special_matchers:
        return routing.special_matchers[event]
    if event in routing.empty_matcher_events:
        return ""
    if event in routing.matcher_events:
        return ".*"
    return None


def _trace_hook(ctx: HookBuildContext, routing: HookTargetRouting, event: str) -> HookContribution:
    args = ("--descriptor", ctx.descriptor_path) if ctx.descriptor_path else ()
    ack = ("--agy-allow",) if event in routing.stdout_ack_events else ()
    return HookContribution(
        plugin_id="eval-trace",
        managed_by=ctx.managed_by,
        event_name=event,
        command=build_shim_module_command(
            ctx.shim_python_executable,
            ctx.pythonpath_src,
            HOOK_SINK_MODULE,
            (*args, "--event", event, *ack),
        ),
        matcher=_matcher_for_event(routing, event),
        timeout_seconds=routing.timeout_seconds,
        namespace_key=routing.namespace_key.default_value(None),
    )


class EvalTraceHookPlugin:
    """Built-in hook contributor for the ADR-0012 trace shim."""

    @hookimpl
    def collect_hook_contributions(self, ctx: HookBuildContext) -> tuple[HookContribution, ...]:
        if not ctx.routing.is_some():
            return ()
        routing = ctx.routing.value
        return tuple(_trace_hook(ctx, routing, event) for event in routing.events)


def create_hook_plugin_manager(plugins: Sequence[object] | None = None) -> pluggy.PluginManager:
    """Register built-in or explicitly selected contributors for one build."""
    manager = pluggy.PluginManager(HOOKSPEC_NAMESPACE)
    manager.add_hookspecs(HarnessHookSpec)
    for plugin in (EvalTraceHookPlugin(),) if plugins is None else plugins:
        _ = manager.register(plugin)
    return manager
