"""Multi-harness slash-command emitters (Claude, Copilot, OpenCode, Cursor, Gemini TOML)."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from typing import Final, Protocol, cast

import tomlkit
from tomlkit.toml_document import TOMLDocument

from artagon_agent_gen.domain.config.scope import ConfigScope, ProjectScope
from artagon_agent_gen.domain.errors import DomainError, ExitCode, ReasonCode
from artagon_agent_gen.domain.harnesses.ids import HarnessId
from artagon_agent_gen.domain.harnesses.registry import HARNESS_REGISTRY
from artagon_agent_gen.domain.templates.commands import (
    CommandBundle,
    CommandTemplate,
    validate_command_for_harness,
)
from artagon_agent_gen.ports.templates import TemplatePort
from artagon_agent_gen.shell.jinja import StrictJinjaTemplateAdapter
from artagon_agent_gen.shell.templates._common import (
    TemplateArtifact,
    TemplateCompileResult,
    dump_yaml_frontmatter_doc,
    make_template_artifact,
    render_role_document_body,
)
from artagon_agent_gen.shell.templates._io import check_template_collisions

DEFAULT_COMMAND_TARGETS: Final[tuple[HarnessId, ...]] = (
    HarnessId.CLAUDE,
    HarnessId.COPILOT,
    HarnessId.OPENCODE,
    HarnessId.CURSOR,
    HarnessId.GEMINI,
)


class _TomlDocAdder(Protocol):
    def add(self, key: str, item: object) -> object: ...


def _build_claude_frontmatter(command: CommandTemplate) -> dict[str, object]:
    fm: dict[str, object] = {"description": command.description}
    if command.argument_hint is not None:
        fm["argument-hint"] = command.argument_hint
    if command.allowed_tools:
        fm["allowed-tools"] = list(command.allowed_tools)
    if command.disable_model_invocation:
        fm["disable-model-invocation"] = True
    if command.model is not None:
        fm["model"] = command.model
    if command.agent is not None:
        fm["agent"] = str(command.agent)
    return fm


def _build_copilot_frontmatter(command: CommandTemplate) -> dict[str, object]:
    fm: dict[str, object] = {"description": command.description}
    if command.argument_hint is not None:
        fm["argument-hint"] = command.argument_hint
    if command.allowed_tools:
        fm["allowed-tools"] = list(command.allowed_tools)
    if command.disable_model_invocation:
        fm["disable-model-invocation"] = True
    if command.agent is not None:
        fm["agent"] = str(command.agent)
    if command.model is not None:
        fm["model"] = command.model
    if command.tools:
        fm["tools"] = list(command.tools)
    return fm


def _build_opencode_frontmatter(command: CommandTemplate) -> dict[str, object]:
    fm: dict[str, object] = {"description": command.description}
    if command.agent is not None:
        fm["agent"] = str(command.agent)
    if command.model is not None:
        fm["model"] = command.model
    return fm


def _build_cursor_frontmatter(command: CommandTemplate) -> dict[str, object]:
    fm: dict[str, object] = {"description": command.description}
    if command.argument_hint is not None:
        fm["argument-hint"] = command.argument_hint
    return fm


def _render_gemini_command_toml(command: CommandTemplate, body: str) -> str:
    doc: TOMLDocument = tomlkit.document()
    adder = cast("_TomlDocAdder", doc)
    _ = adder.add("description", command.description)
    prompt_text = body.strip("\n")
    is_multiline = "\n" in prompt_text
    _ = adder.add("prompt", tomlkit.string(prompt_text, multiline=is_multiline))
    rendered = tomlkit.dumps(doc)
    return rendered if rendered.endswith("\n") else rendered + "\n"


def emit_command_for_harness(
    command: CommandTemplate,
    *,
    harness: HarnessId,
    templates: TemplatePort | None = None,
    scope: ConfigScope | None = None,
) -> tuple[TemplateArtifact, tuple[str, ...]]:
    """Validate and emit one CommandTemplate for a single command-capable harness."""
    profile = HARNESS_REGISTRY[harness]
    warnings = validate_command_for_harness(command, profile)
    eff_templates: TemplatePort = StrictJinjaTemplateAdapter() if templates is None else templates
    slug = str(command.slug)
    body = render_role_document_body(
        command.body,
        slug=slug,
        description=command.description,
        target=harness,
        templates=eff_templates,
    )
    if harness is HarnessId.CLAUDE:
        rel_path = f"claude/commands/{slug}.md"
        text = dump_yaml_frontmatter_doc(_build_claude_frontmatter(command), body)
    elif harness is HarnessId.COPILOT:
        rel_path = f"com.github.copilot/prompts/{slug}.prompt.md"
        text = dump_yaml_frontmatter_doc(_build_copilot_frontmatter(command), body)
    elif harness is HarnessId.OPENCODE:
        rel_path = f"opencode/commands/{slug}.md"
        text = dump_yaml_frontmatter_doc(_build_opencode_frontmatter(command), body)
    elif harness is HarnessId.CURSOR:
        rel_path = f"cursor/commands/{slug}.md"
        text = dump_yaml_frontmatter_doc(_build_cursor_frontmatter(command), body)
    elif harness is HarnessId.GEMINI:
        prefix = ".gemini" if isinstance(scope, ProjectScope) else "gemini"
        rel_path = f"{prefix}/commands/{slug}.toml"
        text = _render_gemini_command_toml(command, body)
    else:
        raise DomainError(
            "Target harness does not have a standalone command file emitter",
            exit_code=ExitCode.POLICY,
            reason_code=ReasonCode.POLICY_VIOLATION,
        )
    art = make_template_artifact(
        rel_path=rel_path,
        text=text,
        surface="commands",
        owner=slug,
        harness=harness,
    )
    return art, warnings


def _resolve_command_targets(
    command: CommandTemplate,
    explicit_targets: tuple[HarnessId, ...] | None,
    default_targets: tuple[HarnessId, ...],
) -> tuple[HarnessId, ...]:
    if command.targets:
        if explicit_targets is None:
            return command.targets
        allowed = set(explicit_targets)
        return tuple(t for t in command.targets if t in allowed)
    return default_targets if explicit_targets is None else explicit_targets


def compile_command_templates(
    commands: Sequence[CommandTemplate],
    *,
    targets: Iterable[HarnessId] | None = None,
    default_targets: Sequence[HarnessId] = DEFAULT_COMMAND_TARGETS,
    templates: TemplatePort | None = None,
    scope: ConfigScope | None = None,
) -> TemplateCompileResult:
    """Compile a sequence of CommandTemplates across selected harnesses with collision checks."""
    eff_templates: TemplatePort = StrictJinjaTemplateAdapter() if templates is None else templates
    explicit = tuple(dict.fromkeys(targets)) if targets is not None else None
    defaults = tuple(dict.fromkeys(default_targets))
    artifacts: list[TemplateArtifact] = []
    warnings: list[str] = []
    for cmd in commands:
        for harness in _resolve_command_targets(cmd, explicit, defaults):
            art, cmd_warns = emit_command_for_harness(
                cmd,
                harness=harness,
                templates=eff_templates,
                scope=scope,
            )
            artifacts.append(art)
            for warn in cmd_warns:
                tagged = f"{harness.value}/{cmd.slug}: {warn}"
                if tagged not in warnings:
                    warnings.append(tagged)
    check_template_collisions(artifacts)
    ordered = tuple(sorted(artifacts, key=lambda item: str(item.rel_path)))
    return TemplateCompileResult(artifacts=ordered, warnings=tuple(warnings))


def compile_command_bundle(
    bundle: CommandBundle,
    *,
    targets: Iterable[HarnessId] | None = None,
    templates: TemplatePort | None = None,
    scope: ConfigScope | None = None,
) -> TemplateCompileResult:
    """Compile a canonical CommandBundle across selected command-capable harnesses."""
    return compile_command_templates(
        bundle.commands,
        targets=targets,
        templates=templates,
        scope=scope,
    )


__all__ = [
    "DEFAULT_COMMAND_TARGETS",
    "compile_command_bundle",
    "compile_command_templates",
    "emit_command_for_harness",
]
