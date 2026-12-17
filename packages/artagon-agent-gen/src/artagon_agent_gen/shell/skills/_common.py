"""Shared DTOs, deterministic YAML/JSON/body renderers, and target paths for shell/skills."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from types import MappingProxyType
from typing import Final, Protocol, assert_never, cast, runtime_checkable

import yaml

from artagon_agent_gen.domain.agents.body import (
    FileRoleBody,
    MarkdownRoleBody,
    StructuredRoleBody,
    TemplateRoleBody,
)
from artagon_agent_gen.domain.errors import DomainError, ExitCode, ReasonCode
from artagon_agent_gen.domain.harnesses.ids import HarnessId
from artagon_agent_gen.domain.primitives import (
    FileMode,
    RawSafeRelPath,
    RawSha256Hex,
    SafeRelPath,
    Sha256Hex,
)
from artagon_agent_gen.domain.skills.template import SkillTemplate
from artagon_agent_gen.ports.emitter import GeneratedArtifact
from artagon_agent_gen.ports.templates import TemplatePort
from artagon_agent_gen.shims.paths import (
    check_no_control_or_surrogate,
    check_no_machine_local_paths,
    collision_key,
    validate_safe_rel_path,
)

SKILL_TARGET_PREFIXES: Final[Mapping[HarnessId, str]] = MappingProxyType(
    {
        HarnessId.AGENT_SKILLS: "skills",
        HarnessId.CLAUDE: "claude/skills",
        HarnessId.CODEX: "codex/skills",
        HarnessId.COPILOT: "com.github.copilot/skills",
        HarnessId.ANTIGRAVITY: "antigravity/skills",
        HarnessId.ANTIGRAVITY_IDE: "antigravity-ide/skills",
        HarnessId.KIMI: "kimi/skills",
        HarnessId.GEMINI: "gemini/skills",
        HarnessId.OPENCODE: "opencode/skills",
        HarnessId.GROK: "grok/skills",
        HarnessId.CURSOR: "cursor/skills",
        HarnessId.WINDSURF: "windsurf/skills",
        HarnessId.QWEN: "qwen/skills",
        HarnessId.CAO: "cao/skills",
    }
)

DEFAULT_SKILL_TARGETS: Final[tuple[HarnessId, ...]] = (HarnessId.AGENT_SKILLS,)


class _YamlSafeDumper(Protocol):
    def __call__(
        self,
        data: object,
        *,
        sort_keys: bool,
        allow_unicode: bool,
        width: int,
        default_flow_style: bool,
    ) -> str: ...


@runtime_checkable
class RichSkillTemplateRenderer(Protocol):
    """Optional extension on TemplatePort supporting structured nested contexts."""

    def render_rich(self, template: str, variables: Mapping[str, object]) -> str: ...


@dataclass(frozen=True, slots=True, kw_only=True)
class CompiledSkillArtifact:
    """Single compiled skill, sidecar, resource, or APM artifact with digest metadata."""

    artifact: GeneratedArtifact
    sha256: Sha256Hex
    target: HarnessId
    skill_name: str

    @property
    def rel_path(self) -> SafeRelPath:
        return self.artifact.rel_path

    @property
    def content(self) -> bytes:
        return self.artifact.content

    @property
    def mode(self) -> FileMode:
        return self.artifact.mode

    @property
    def is_secret_bearing(self) -> bool:
        return self.artifact.is_secret_bearing

    def to_summary_dict(self) -> dict[str, object]:
        return {
            "rel_path": str(self.rel_path),
            "bytes": len(self.content),
            "mode": oct(self.mode),
            "sha256": str(self.sha256),
            "target": self.target.value,
            "skill": self.skill_name,
        }


@dataclass(frozen=True, slots=True, kw_only=True)
class SkillCompileResult:
    """Immutable deterministic output envelope of a SkillBundle compilation."""

    artifacts: tuple[CompiledSkillArtifact, ...] = ()
    warnings: tuple[str, ...] = ()

    def to_summary_dict(self) -> dict[str, object]:
        return {
            "artifacts": [art.to_summary_dict() for art in self.artifacts],
            "warnings": list(self.warnings),
        }


def safe_yaml_dump(data: object, *, sort_keys: bool = False) -> str:
    """Emit deterministic block-style LF-only YAML without exposing Any."""
    dumper = cast("_YamlSafeDumper", yaml.safe_dump)
    return dumper(
        data, sort_keys=sort_keys, allow_unicode=True, width=10_000, default_flow_style=False
    )


def dump_skill_frontmatter(frontmatter: Mapping[str, object], body: str) -> str:
    """Render deterministic YAML frontmatter + LF-only Markdown body."""
    dumped = safe_yaml_dump(dict(frontmatter), sort_keys=False)
    return f"---\n{dumped}---\n\n{body.strip(chr(10))}\n"


def dump_skill_json(data: object, *, sort_keys: bool = True) -> str:
    """Render deterministic LF-only pretty JSON."""
    return json.dumps(data, indent=2, sort_keys=sort_keys, ensure_ascii=False) + "\n"


def validate_artifact_rel_path(rel_path: str) -> SafeRelPath:
    """Validate an emitted skill artifact path as a clean POSIX SafeRelPath."""
    try:
        return RawSafeRelPath(validate_safe_rel_path(rel_path))
    except ValueError as exc:
        raise DomainError(
            "Compiled skill artifact path is not a safe relative POSIX path",
            exit_code=ExitCode.PATH_SAFETY,
            reason_code=ReasonCode.PATH_SAFETY_VIOLATION,
        ) from exc


def make_skill_bytes_artifact(
    *,
    rel_path: str,
    payload: bytes,
    target: HarnessId,
    skill_name: str,
    mode: FileMode = 0o644,
    is_secret_bearing: bool = False,
) -> CompiledSkillArtifact:
    """Build a CompiledSkillArtifact from exact bytes with SHA-256 and safe path check."""
    clean_path = validate_artifact_rel_path(rel_path)
    art = GeneratedArtifact(
        rel_path=clean_path, content=payload, mode=mode, is_secret_bearing=is_secret_bearing
    )
    return CompiledSkillArtifact(
        artifact=art,
        sha256=RawSha256Hex(hashlib.sha256(payload).hexdigest()),
        target=target,
        skill_name=skill_name,
    )


def make_skill_text_artifact(
    *,
    rel_path: str,
    text: str,
    target: HarnessId,
    skill_name: str,
    mode: FileMode = 0o644,
    is_secret_bearing: bool = False,
) -> CompiledSkillArtifact:
    """Build a LF-only UTF-8 CompiledSkillArtifact enforcing safe relative paths."""
    if "\r" in text:
        raise DomainError(
            "Compiled skill artifact contains forbidden CR/CRLF line endings",
            exit_code=ExitCode.VALIDATION,
            reason_code=ReasonCode.VALIDATION_FAILED,
        )
    normalized = text if text.endswith("\n") else text + "\n"
    return make_skill_bytes_artifact(
        rel_path=rel_path,
        payload=normalized.encode("utf-8"),
        target=target,
        skill_name=skill_name,
        mode=mode,
        is_secret_bearing=is_secret_bearing,
    )


def _validate_rendered_skill_body(rendered: str) -> str:
    try:
        check_no_control_or_surrogate(rendered, allow_lf_tab=True)
        check_no_machine_local_paths(rendered)
    except ValueError as exc:
        raise DomainError(
            "Rendered skill body failed output safety validation",
            exit_code=ExitCode.VALIDATION,
            reason_code=ReasonCode.TEMPLATE_RENDER_ERROR,
        ) from exc
    if not rendered.strip():
        raise DomainError(
            "Rendered skill body must not be empty",
            exit_code=ExitCode.VALIDATION,
            reason_code=ReasonCode.TEMPLATE_RENDER_ERROR,
        )
    return rendered.strip("\n") + "\n"


def render_skill_body(
    template: SkillTemplate,
    target: HarnessId,
    *,
    templates: TemplatePort,
) -> str:
    """Exhaustively render a SkillTemplate RoleBody with LF trailing newline."""
    body = template.body
    skill_name = str(template.frontmatter.name)
    match body:
        case MarkdownRoleBody() | StructuredRoleBody():
            return _validate_rendered_skill_body(body.static_source_text())
        case TemplateRoleBody():
            flat_vars = {str(k): str(v) for k, v in sorted(body.template_vars.items())}
            if isinstance(templates, RichSkillTemplateRenderer):
                rich_vars: dict[str, object] = {
                    **flat_vars,
                    "target": target.value,
                    "skill": {
                        "name": skill_name,
                        "description": template.frontmatter.description,
                    },
                    "vars": dict(flat_vars),
                }
                rendered = templates.render_rich(body.template, rich_vars)
            else:
                ctx_vars: dict[str, str] = {
                    **flat_vars,
                    "target": target.value,
                    "skill_name": skill_name,
                    "skill_description": template.frontmatter.description,
                }
                rendered = templates.render(body.template, ctx_vars)
            return _validate_rendered_skill_body(rendered)
        case FileRoleBody():
            msg = "FileRoleBody requires a confined ReadRoot before rendering"
            raise DomainError(
                msg, exit_code=ExitCode.IO_CONFIG, reason_code=ReasonCode.IO_CONFIG_ERROR
            )
    assert_never(body)


def check_skill_artifact_collisions(artifacts: Sequence[CompiledSkillArtifact]) -> None:
    """Reject duplicate or APFS/NFC-colliding output artifact paths."""
    seen: set[tuple[int, int, str]] = set()
    for art in artifacts:
        key = collision_key(0, 0, str(art.rel_path))
        if key in seen:
            raise DomainError(
                "APFS/NFC or duplicate skill output artifact path collision detected",
                exit_code=ExitCode.PATH_SAFETY,
                reason_code=ReasonCode.PATH_COLLISION,
            )
        seen.add(key)


__all__ = [
    "DEFAULT_SKILL_TARGETS",
    "SKILL_TARGET_PREFIXES",
    "CompiledSkillArtifact",
    "RichSkillTemplateRenderer",
    "SkillCompileResult",
    "check_skill_artifact_collisions",
    "dump_skill_frontmatter",
    "dump_skill_json",
    "make_skill_bytes_artifact",
    "make_skill_text_artifact",
    "render_skill_body",
    "safe_yaml_dump",
    "validate_artifact_rel_path",
]
