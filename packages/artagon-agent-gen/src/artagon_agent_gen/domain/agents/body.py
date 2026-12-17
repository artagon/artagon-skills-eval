"""Discriminated RoleBody union and RoleSection ADT (zero defaults on kind tags)."""

from __future__ import annotations

from typing import Annotated, Literal, assert_never

from pydantic import BeforeValidator, Field, StrictBool, StrictStr, model_validator

from artagon_agent_gen.domain.base import FrozenBase, _reject_bool
from artagon_agent_gen.domain.collections import PersistentMap, pmap_empty
from artagon_agent_gen.domain.primitives import (
    NonEmptyPrompt,
    SafeRelPath,
    SafeText,
    SingleLineDescription,
)


def _empty_template_vars() -> PersistentMap[StrictStr, SafeText]:
    return pmap_empty()


class RoleSection(FrozenBase):
    """Structured Markdown section inside a StructuredRoleBody."""

    heading: SingleLineDescription
    level: Annotated[Literal[2, 3, 4], BeforeValidator(_reject_bool)] = 2
    content: NonEmptyPrompt


class MarkdownRoleBody(FrozenBase):
    """Raw Markdown agent prompt body (zero default on kind tag)."""

    kind: Literal["markdown"]
    markdown: NonEmptyPrompt

    def static_source_text(self) -> str:
        """Return static text representation for lint and byte-budget checks."""
        return self.markdown


class StructuredRoleBody(FrozenBase):
    """Structured title/intro/sections agent prompt body (zero default on kind tag)."""

    kind: Literal["structured"]
    title: SingleLineDescription | None = None
    intro: NonEmptyPrompt | None = None
    sections: tuple[RoleSection, ...] = ()

    @model_validator(mode="after")
    def _require_intro_or_sections(self) -> StructuredRoleBody:
        if self.intro is None and not self.sections:
            raise ValueError("StructuredRoleBody requires an intro or at least one section")
        return self

    def static_source_text(self) -> str:
        """Assemble deterministic Markdown text from title, intro, and sections."""
        parts: list[str] = []
        if self.title is not None:
            parts.append(f"# {self.title}")
        if self.intro is not None:
            parts.append(self.intro)
        for sec in self.sections:
            parts.append(f"{'#' * sec.level} {sec.heading}\n\n{sec.content}")
        return "\n\n".join(parts)


class TemplateRoleBody(FrozenBase):
    """Strict Jinja2 template agent prompt body (zero default on kind tag)."""

    kind: Literal["template"]
    template: NonEmptyPrompt
    template_vars: PersistentMap[StrictStr, SafeText] = Field(default_factory=_empty_template_vars)

    def static_source_text(self) -> str:
        """Return template source text for static protocol-lint inspection."""
        return self.template


class FileRoleBody(FrozenBase):
    """Confined file-backed prompt body loaded strictly through ReadRoot."""

    kind: Literal["file"]
    path: SafeRelPath
    template: StrictBool = False
    template_vars: PersistentMap[StrictStr, SafeText] = Field(default_factory=_empty_template_vars)

    def static_source_text(self) -> str:
        """Return empty static placeholder until materialized via ReadRoot."""
        return ""


type RoleBody = Annotated[
    MarkdownRoleBody | StructuredRoleBody | TemplateRoleBody | FileRoleBody,
    Field(discriminator="kind"),
]


def role_body_static_source_text(body: RoleBody) -> str:
    """Exhaustively extract static source text from any RoleBody variant."""
    match body:
        case MarkdownRoleBody():
            return body.static_source_text()
        case StructuredRoleBody():
            return body.static_source_text()
        case TemplateRoleBody():
            return body.static_source_text()
        case FileRoleBody():
            return body.static_source_text()
    assert_never(body)


__all__ = [
    "FileRoleBody",
    "MarkdownRoleBody",
    "RoleBody",
    "RoleSection",
    "StructuredRoleBody",
    "TemplateRoleBody",
    "role_body_static_source_text",
]
