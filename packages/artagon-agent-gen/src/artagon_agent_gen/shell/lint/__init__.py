"""Confined shell adapters for unified `agent-gen lint`, safe `--fix`, and offline schemas."""

from __future__ import annotations

from artagon_agent_gen.shell.lint.fixer import apply_fixes_under_root
from artagon_agent_gen.shell.lint.provider_schemas import (
    EXPECTED_PROVIDER_SCHEMA_COUNT,
    SCHEMA_BASE_URI,
    ProviderSchemaCatalog,
    ProviderSchemaEntry,
    load_provider_schema_catalog,
    packaged_provider_schemas_dir,
    validate_instance_with_provider_schema,
)
from artagon_agent_gen.shell.lint.runner import LintOptions, run_lint

__all__ = [
    "EXPECTED_PROVIDER_SCHEMA_COUNT",
    "SCHEMA_BASE_URI",
    "LintOptions",
    "ProviderSchemaCatalog",
    "ProviderSchemaEntry",
    "apply_fixes_under_root",
    "load_provider_schema_catalog",
    "packaged_provider_schemas_dir",
    "run_lint",
    "validate_instance_with_provider_schema",
]
