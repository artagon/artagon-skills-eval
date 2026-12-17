"""Multi-harness command, rule, 8-manifest, marketplace, and PluginBundle shell emitters."""

from __future__ import annotations

from artagon_agent_gen.shell.templates._common import (
    TemplateArtifact,
    TemplateCompileResult,
    TemplateSurface,
    make_template_artifact,
)
from artagon_agent_gen.shell.templates._io import (
    check_template_artifacts,
    check_template_collisions,
    write_template_artifacts,
)
from artagon_agent_gen.shell.templates.commands import (
    DEFAULT_COMMAND_TARGETS,
    compile_command_bundle,
    compile_command_templates,
    emit_command_for_harness,
)
from artagon_agent_gen.shell.templates.compiler import (
    DRAFT_2020_12_URI,
    PluginSchemaScope,
    check_plugin_bundle,
    compile_plugin_bundle,
    export_plugin_schema,
    render_plugin_schema,
    write_plugin_bundle,
)
from artagon_agent_gen.shell.templates.manifests import (
    MANIFEST_FORMAT_HARNESS,
    build_manifest_payload,
    emit_plugin_manifests,
)
from artagon_agent_gen.shell.templates.marketplace import (
    CLAUDE_MARKETPLACE_REL_PATH,
    CODEX_MARKETPLACE_REL_PATH,
    build_claude_marketplace_payload,
    build_codex_marketplace_payload,
    emit_marketplace_files,
)
from artagon_agent_gen.shell.templates.rules import (
    DEFAULT_RULE_TARGETS,
    compile_rule_bundle,
    compile_rule_templates,
    emit_rule_for_harness,
)

__all__ = [
    "CLAUDE_MARKETPLACE_REL_PATH",
    "CODEX_MARKETPLACE_REL_PATH",
    "DEFAULT_COMMAND_TARGETS",
    "DEFAULT_RULE_TARGETS",
    "DRAFT_2020_12_URI",
    "MANIFEST_FORMAT_HARNESS",
    "PluginSchemaScope",
    "TemplateArtifact",
    "TemplateCompileResult",
    "TemplateSurface",
    "build_claude_marketplace_payload",
    "build_codex_marketplace_payload",
    "build_manifest_payload",
    "check_plugin_bundle",
    "check_template_artifacts",
    "check_template_collisions",
    "compile_command_bundle",
    "compile_command_templates",
    "compile_plugin_bundle",
    "compile_rule_bundle",
    "compile_rule_templates",
    "emit_command_for_harness",
    "emit_marketplace_files",
    "emit_plugin_manifests",
    "emit_rule_for_harness",
    "export_plugin_schema",
    "make_template_artifact",
    "render_plugin_schema",
    "write_plugin_bundle",
    "write_template_artifacts",
]
