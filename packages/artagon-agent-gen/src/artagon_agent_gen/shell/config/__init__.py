"""Config merge engines (JSON, structural tomlkit AST) and confined plan executor."""

from __future__ import annotations

from artagon_agent_gen.shell.config.executor import check_config_drift, execute_config_plan
from artagon_agent_gen.shell.config.json_merge import JsonTargetKind, apply_additive_json_merge
from artagon_agent_gen.shell.config.toml_merge import (
    apply_owned_toml_tables,
    validate_existing_toml_ownership,
)

__all__ = [
    "JsonTargetKind",
    "apply_additive_json_merge",
    "apply_owned_toml_tables",
    "check_config_drift",
    "execute_config_plan",
    "validate_existing_toml_ownership",
]
