"""Standalone multi-harness hook emitters, compiler, drift checks, and JSON Schema export."""

from __future__ import annotations

from artagon_agent_gen.shell.hooks.compiler import (
    DRAFT_2020_12_URI,
    HookCompileResult,
    HookSchemaScope,
    check_hook_bundle,
    compile_hook_bundle,
    export_hook_schema,
    render_hook_schema,
    write_hook_bundle,
)
from artagon_agent_gen.shell.hooks.emitters import (
    HOOK_TARGET_REL_PATHS,
    CompiledHookArtifact,
    emit_hook_bundle_for_harness,
    emit_hook_bundles_for_harness,
    make_hook_artifact,
)

__all__ = [
    "DRAFT_2020_12_URI",
    "HOOK_TARGET_REL_PATHS",
    "CompiledHookArtifact",
    "HookCompileResult",
    "HookSchemaScope",
    "check_hook_bundle",
    "compile_hook_bundle",
    "emit_hook_bundle_for_harness",
    "emit_hook_bundles_for_harness",
    "export_hook_schema",
    "make_hook_artifact",
    "render_hook_schema",
    "write_hook_bundle",
]
