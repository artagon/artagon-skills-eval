"""Confined strict specification loaders for artagon-agent-gen (lazy PEP 562 exports).

Exports resolve on first attribute access so ``python -m
artagon_agent_gen.shell.loaders.dsl_worker`` does not import every loader (and the worker
itself) during package initialization, which would trigger runpy's double-import warning.
"""

from __future__ import annotations

import importlib
from collections.abc import Mapping
from types import MappingProxyType
from typing import TYPE_CHECKING, Final, cast

if TYPE_CHECKING:
    from artagon_agent_gen.shell.loaders.agents import (
        load_agent_bundle,
        load_agent_bundle_from_root,
        load_agent_json,
        load_agent_markdown,
        load_agent_toml,
        load_agent_yaml,
        strict_toml_loads,
    )
    from artagon_agent_gen.shell.loaders.hooks_templates import (
        load_command_bundle,
        load_command_bundle_from_root,
        load_hook_bundle,
        load_hook_bundle_from_root,
        load_hook_bundle_with_sha256,
        load_plugin_bundle,
        load_plugin_bundle_from_root,
        load_plugin_bundle_with_sha256,
        load_rule_bundle,
        load_rule_bundle_from_root,
    )
    from artagon_agent_gen.shell.loaders.mcp import (
        load_mcp_bundle,
        load_mcp_policy,
        load_mcp_policy_from_root,
        load_mcp_servers_map,
        load_tool_groups_catalog,
        strict_json_loads,
        strict_yaml_loads,
    )
    from artagon_agent_gen.shell.loaders.python_dsl import load_python_dsl, parse_python_spec_ref
    from artagon_agent_gen.shell.loaders.skills import (
        load_apm_exports,
        load_apm_lockfile,
        load_apm_manifest,
        load_skill_bundle,
        load_skill_bundle_from_root,
        load_skill_template,
    )

_EXPORTS: Final[Mapping[str, str]] = MappingProxyType(
    {
        "load_agent_bundle": "agents",
        "load_agent_bundle_from_root": "agents",
        "load_agent_json": "agents",
        "load_agent_markdown": "agents",
        "load_agent_toml": "agents",
        "load_agent_yaml": "agents",
        "strict_toml_loads": "agents",
        "load_command_bundle": "hooks_templates",
        "load_command_bundle_from_root": "hooks_templates",
        "load_hook_bundle": "hooks_templates",
        "load_hook_bundle_from_root": "hooks_templates",
        "load_hook_bundle_with_sha256": "hooks_templates",
        "load_plugin_bundle": "hooks_templates",
        "load_plugin_bundle_from_root": "hooks_templates",
        "load_plugin_bundle_with_sha256": "hooks_templates",
        "load_rule_bundle": "hooks_templates",
        "load_rule_bundle_from_root": "hooks_templates",
        "load_mcp_bundle": "mcp",
        "load_mcp_policy": "mcp",
        "load_mcp_policy_from_root": "mcp",
        "load_mcp_servers_map": "mcp",
        "load_tool_groups_catalog": "mcp",
        "strict_json_loads": "mcp",
        "strict_yaml_loads": "mcp",
        "load_python_dsl": "python_dsl",
        "parse_python_spec_ref": "python_dsl",
        "load_apm_exports": "skills",
        "load_apm_lockfile": "skills",
        "load_apm_manifest": "skills",
        "load_skill_bundle": "skills",
        "load_skill_bundle_from_root": "skills",
        "load_skill_template": "skills",
    }
)


def __getattr__(name: str) -> object:
    module_name = _EXPORTS.get(name)
    if module_name is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module = importlib.import_module(f"{__name__}.{module_name}")
    value = cast("object", getattr(module, name))
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted({*globals(), *_EXPORTS})


__all__ = [
    "load_agent_bundle",
    "load_agent_bundle_from_root",
    "load_agent_json",
    "load_agent_markdown",
    "load_agent_toml",
    "load_agent_yaml",
    "load_apm_exports",
    "load_apm_lockfile",
    "load_apm_manifest",
    "load_command_bundle",
    "load_command_bundle_from_root",
    "load_hook_bundle",
    "load_hook_bundle_from_root",
    "load_hook_bundle_with_sha256",
    "load_mcp_bundle",
    "load_mcp_policy",
    "load_mcp_policy_from_root",
    "load_mcp_servers_map",
    "load_plugin_bundle",
    "load_plugin_bundle_from_root",
    "load_plugin_bundle_with_sha256",
    "load_python_dsl",
    "load_rule_bundle",
    "load_rule_bundle_from_root",
    "load_skill_bundle",
    "load_skill_bundle_from_root",
    "load_skill_template",
    "load_tool_groups_catalog",
    "parse_python_spec_ref",
    "strict_json_loads",
    "strict_toml_loads",
    "strict_yaml_loads",
]
