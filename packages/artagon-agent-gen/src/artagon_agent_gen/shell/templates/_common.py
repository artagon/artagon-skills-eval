"""Shared DTOs and deterministic frontmatter/JSON/body renderers for shell/templates."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Literal, Protocol, assert_never, cast, runtime_checkable

import yaml

from artagon_agent_gen.domain.agents.body import (
    FileRoleBody,
    MarkdownRoleBody,
    RoleBody,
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
from artagon_agent_gen.ports.emitter import GeneratedArtifact
from artagon_agent_gen.ports.templates import TemplatePort
from artagon_agent_gen.shims.paths import (
    check_no_control_or_surrogate,
    check_no_machine_local_paths,
    validate_safe_rel_path,
)

type TemplateSurface = Literal[
    "commands", "rules", "manifests", "marketplace", "hooks", "agents", "skills", "apm", "mcp"
]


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
class RichBodyRenderer(Protocol):
    """Optional extension on TemplatePort supporting structured nested context dicts."""

    def render_rich(self, template: str, variables: Mapping[str, object]) -> str: ...


@dataclass(frozen=True, slots=True, kw_only=True)
class TemplateArtifact:
    """Single compiled plugin/template artifact with surface, harness, owner, and SHA-256."""

    artifact: GeneratedArtifact
    sha256: Sha256Hex
    surface: TemplateSurface
    owner: str
    harness: HarnessId | None = None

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
            "surface": self.surface,
            "harness": self.harness.value if self.harness is not None else None,
            "owner": self.owner,
        }


@dataclass(frozen=True, slots=True, kw_only=True)
class TemplateCompileResult:
    """Immutable deterministic output envelope of a template/plugin bundle compilation."""

    artifacts: tuple[TemplateArtifact, ...] = ()
    warnings: tuple[str, ...] = ()

    def to_summary_dict(self) -> dict[str, object]:
        return {
            "artifacts": [art.to_summary_dict() for art in self.artifacts],
            "warnings": list(self.warnings),
        }


def dump_json_pretty(data: object, *, sort_keys: bool = False) -> str:
    """Render deterministic LF-only pretty JSON."""
    return json.dumps(data, indent=2, sort_keys=sort_keys, ensure_ascii=False) + "\n"


def dump_yaml_frontmatter_doc(frontmatter: Mapping[str, object], body: str) -> str:
    """Render deterministic block-style YAML frontmatter + LF-only Markdown body."""
    dumper = cast("_YamlSafeDumper", yaml.safe_dump)
    dumped = dumper(
        dict(frontmatter),
        sort_keys=False,
        allow_unicode=True,
        width=10_000,
        default_flow_style=False,
    )
    clean_body = body.strip("\n")
    return f"---\n{dumped}---\n\n{clean_body}\n"


def make_template_artifact(
    *,
    rel_path: str,
    text: str,
    surface: TemplateSurface,
    owner: str,
    harness: HarnessId | None = None,
    mode: FileMode = 0o644,
    is_secret_bearing: bool = False,
) -> TemplateArtifact:
    """Build a LF-only UTF-8 TemplateArtifact enforcing safe relative paths."""
    if "\r" in text:
        raise DomainError(
            "Compiled template artifact contains forbidden CR/CRLF line endings",
            exit_code=ExitCode.VALIDATION,
            reason_code=ReasonCode.VALIDATION_FAILED,
        )
    try:
        clean_path = RawSafeRelPath(validate_safe_rel_path(rel_path))
    except ValueError as exc:
        raise DomainError(
            "Compiled template artifact path is not a safe relative POSIX path",
            exit_code=ExitCode.PATH_SAFETY,
            reason_code=ReasonCode.PATH_SAFETY_VIOLATION,
        ) from exc
    normalized = text if text.endswith("\n") else text + "\n"
    raw = normalized.encode("utf-8")
    digest = RawSha256Hex(hashlib.sha256(raw).hexdigest())
    return TemplateArtifact(
        artifact=GeneratedArtifact(
            rel_path=clean_path,
            content=raw,
            mode=mode,
            is_secret_bearing=is_secret_bearing,
        ),
        sha256=digest,
        surface=surface,
        owner=owner,
        harness=harness,
    )


def _validate_rendered_document(rendered: str) -> str:
    try:
        check_no_control_or_surrogate(rendered, allow_lf_tab=True)
        check_no_machine_local_paths(rendered)
    except ValueError as exc:
        raise DomainError(
            "Rendered template body failed output safety validation",
            exit_code=ExitCode.VALIDATION,
            reason_code=ReasonCode.TEMPLATE_RENDER_ERROR,
        ) from exc
    if not rendered.strip():
        raise DomainError(
            "Rendered template body must not be empty",
            exit_code=ExitCode.VALIDATION,
            reason_code=ReasonCode.TEMPLATE_RENDER_ERROR,
        )
    return rendered.strip("\n") + "\n"


def render_role_document_body(
    body: RoleBody,
    *,
    slug: str,
    description: str,
    target: HarnessId,
    templates: TemplatePort,
) -> str:
    """Exhaustively render a RoleBody for a command or rule template with LF trailing newline."""
    match body:
        case MarkdownRoleBody() | StructuredRoleBody():
            return _validate_rendered_document(body.static_source_text())
        case TemplateRoleBody():
            flat_vars: dict[str, str] = {
                str(k): str(v) for k, v in sorted(body.template_vars.items())
            }
            if isinstance(templates, RichBodyRenderer):
                rich_vars: dict[str, object] = {
                    **flat_vars,
                    "target": target.value,
                    "slug": slug,
                    "description": description,
                    "vars": dict(flat_vars),
                }
                rendered = templates.render_rich(body.template, rich_vars)
            else:
                ctx_vars: dict[str, str] = {
                    **flat_vars,
                    "target": target.value,
                    "slug": slug,
                    "description": description,
                }
                rendered = templates.render(body.template, ctx_vars)
            return _validate_rendered_document(rendered)
        case FileRoleBody():
            raise DomainError(
                "FileRoleBody must be resolved through a confined ReadRoot before rendering",
                exit_code=ExitCode.IO_CONFIG,
                reason_code=ReasonCode.IO_CONFIG_ERROR,
            )
    assert_never(body)


__all__ = [
    "RichBodyRenderer",
    "TemplateArtifact",
    "TemplateCompileResult",
    "TemplateSurface",
    "dump_json_pretty",
    "dump_yaml_frontmatter_doc",
    "make_template_artifact",
    "render_role_document_body",
]
