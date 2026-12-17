"""v2 Agent target emitters, pure manifest sync, bundle compiler, and Draft 2020-12 schema export."""

from __future__ import annotations

from artagon_agent_gen.shell.targets._shared import (
    AgentTargetEmitter,
    CompiledArtifact,
    DiagnosticCode,
    DiagnosticSeverity,
    ProjectionWarning,
    TargetCompileOutput,
)
from artagon_agent_gen.shell.targets.antigravity import AntigravityEmitter
from artagon_agent_gen.shell.targets.antigravity_ide import AntigravityIdeEmitter
from artagon_agent_gen.shell.targets.cao import CaoEmitter
from artagon_agent_gen.shell.targets.claude import ClaudeEmitter
from artagon_agent_gen.shell.targets.codex import CodexEmitter
from artagon_agent_gen.shell.targets.compiler import (
    CompileResult,
    check_compiled_bundle,
    compile_bundle,
    read_manifest_snapshots,
    write_compiled_bundle,
)
from artagon_agent_gen.shell.targets.copilot import CopilotEmitter
from artagon_agent_gen.shell.targets.cursor import CursorEmitter, CursorTargetConfig
from artagon_agent_gen.shell.targets.gemini import GeminiEmitter
from artagon_agent_gen.shell.targets.kimi import KimiEmitter
from artagon_agent_gen.shell.targets.manifests import (
    manifest_sync_paths,
    plan_manifest_sync_artifacts,
)
from artagon_agent_gen.shell.targets.ntm import NtmEmitter
from artagon_agent_gen.shell.targets.opencode import OpenCodeEmitter
from artagon_agent_gen.shell.targets.registry import (
    AGENT_EMITTER_REGISTRY,
    ALL_AGENT_EMITTER_REGISTRY,
    EXTENDED_AGENT_EMITTER_REGISTRY,
    AnyAgentEmitter,
    AnyAgentTargetId,
    ExtendedOnlyAgentTarget,
    compile_agent_for_target,
    compile_agent_with,
    compile_bundle_extras_for_target,
    get_agent_emitter,
)
from artagon_agent_gen.shell.targets.schema import (
    AgentSchemaScope,
    export_agent_schema,
    render_agent_schema,
)

__all__ = [
    "AGENT_EMITTER_REGISTRY",
    "ALL_AGENT_EMITTER_REGISTRY",
    "EXTENDED_AGENT_EMITTER_REGISTRY",
    "AgentSchemaScope",
    "AgentTargetEmitter",
    "AntigravityEmitter",
    "AntigravityIdeEmitter",
    "AnyAgentEmitter",
    "AnyAgentTargetId",
    "CaoEmitter",
    "ClaudeEmitter",
    "CodexEmitter",
    "CompileResult",
    "CompiledArtifact",
    "CopilotEmitter",
    "CursorEmitter",
    "CursorTargetConfig",
    "DiagnosticCode",
    "DiagnosticSeverity",
    "ExtendedOnlyAgentTarget",
    "GeminiEmitter",
    "KimiEmitter",
    "NtmEmitter",
    "OpenCodeEmitter",
    "ProjectionWarning",
    "TargetCompileOutput",
    "check_compiled_bundle",
    "compile_agent_for_target",
    "compile_agent_with",
    "compile_bundle",
    "compile_bundle_extras_for_target",
    "export_agent_schema",
    "get_agent_emitter",
    "manifest_sync_paths",
    "plan_manifest_sync_artifacts",
    "read_manifest_snapshots",
    "render_agent_schema",
    "write_compiled_bundle",
]
