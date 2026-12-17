"""SkillResourceFile, SkillTemplate, SkillBundle, and executable trust enforcement."""

from __future__ import annotations

import base64
import binascii
import unicodedata
from collections.abc import Sequence
from typing import Literal, cast

from pydantic import Field, StrictBool, StrictStr, field_validator, model_validator

from artagon_agent_gen.domain.agents.body import RoleBody
from artagon_agent_gen.domain.base import FrozenBase
from artagon_agent_gen.domain.config.scope import ConfigScope
from artagon_agent_gen.domain.harnesses.ids import HarnessId, parse_harness_id
from artagon_agent_gen.domain.harnesses.registry import HARNESS_REGISTRY
from artagon_agent_gen.domain.hooks.models import OperatorTrustContext
from artagon_agent_gen.domain.hooks.projector import ProjectedHooks, project_hooks
from artagon_agent_gen.domain.primitives import (
    KebabSlug,
    SafeRelPath,
    Sha256Hex,
    SingleLineDescription,
)
from artagon_agent_gen.domain.skills.frontmatter import (
    ClaudeSkillExtension,
    CopilotSkillExtension,
    KimiSkillExtension,
    SkillFrontmatterSpec,
    project_claude_skill_hooks,
)
from artagon_agent_gen.domain.skills.sidecar import OpenAiSkillSidecar

type SkillResourceCategory = Literal["reference", "script", "asset"]


def _nfc_casefold(value: str) -> str:
    return unicodedata.normalize("NFC", value).casefold()


def _normalize_skill_targets(value: object) -> object:
    if isinstance(value, (list, tuple)):
        items = cast("Sequence[object]", value)
        return tuple(
            parse_harness_id(item) if isinstance(item, (str, HarnessId)) else item for item in items
        )
    return value


class SkillResourceFile(FrozenBase):
    """Bundled skill resource file (text content or base64 binary payload)."""

    rel_path: SafeRelPath
    category: SkillResourceCategory
    content: StrictStr | None = None
    bytes_b64: StrictStr | None = None
    executable: StrictBool = False

    @model_validator(mode="after")
    def _validate_payload_and_path(self) -> SkillResourceFile:
        if _nfc_casefold(str(self.rel_path)) == "skill.md":
            raise ValueError("SkillResourceFile rel_path must not overwrite root SKILL.md")
        if (self.content is None) == (self.bytes_b64 is None):
            raise ValueError("SkillResourceFile requires exactly one of content or bytes_b64")
        if self.bytes_b64 is not None:
            try:
                _ = base64.b64decode(self.bytes_b64.encode("ascii"), validate=True)
            except (UnicodeEncodeError, binascii.Error, ValueError) as exc:
                raise ValueError("SkillResourceFile bytes_b64 must be valid base64") from exc
        return self

    def byte_size(self) -> int:
        """Return exact UTF-8 or decoded binary payload length in bytes."""
        if self.content is not None:
            return len(self.content.encode("utf-8", errors="surrogatepass"))
        if self.bytes_b64 is not None:
            return len(base64.b64decode(self.bytes_b64.encode("ascii"), validate=True))
        return 0

    def text_content(self) -> str | None:
        """Return UTF-8 text content for text resources, or None for binary assets."""
        return self.content


class SkillTemplate(FrozenBase):
    """Canonical multi-harness Agent Skill template ADT."""

    frontmatter: SkillFrontmatterSpec
    body: RoleBody
    sidecar: OpenAiSkillSidecar | None = None
    claude_ext: ClaudeSkillExtension | None = None
    copilot_ext: CopilotSkillExtension | None = None
    kimi_ext: KimiSkillExtension | None = None
    resources: tuple[SkillResourceFile, ...] = ()
    targets: tuple[HarnessId, ...] = ()

    @field_validator("targets", mode="before")
    @classmethod
    def _normalize_targets(cls, value: object) -> object:
        return _normalize_skill_targets(value)

    @field_validator("targets")
    @classmethod
    def _validate_targets(cls, value: tuple[HarnessId, ...]) -> tuple[HarnessId, ...]:
        if len(set(value)) != len(value):
            raise ValueError("SkillTemplate targets must not contain duplicate harness IDs")
        for target in value:
            if not HARNESS_REGISTRY[target].supports_surface("skills"):
                raise ValueError("Target harness does not support Agent Skills")
        return value

    @model_validator(mode="after")
    def _validate_unique_resources(self) -> SkillTemplate:
        folded = [_nfc_casefold(str(res.rel_path)) for res in self.resources]
        if len(folded) != len(set(folded)):
            raise ValueError("SkillTemplate resources contain APFS/NFC-colliding paths")
        return self


class SkillBundle(FrozenBase):
    """Collection of canonical v1 SkillTemplate definitions (schema skill-gen/v1)."""

    schema_version: Literal["skill-gen/v1"] = "skill-gen/v1"
    name: KebabSlug
    description: SingleLineDescription | None = None
    skills: tuple[SkillTemplate, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def _validate_unique_skills(self) -> SkillBundle:
        folded = [_nfc_casefold(str(skill.frontmatter.name)) for skill in self.skills]
        if len(folded) != len(set(folded)):
            raise ValueError("SkillBundle contains duplicate or NFC-colliding skill names")
        return self


def enforce_skill_executable_trust(
    template: SkillTemplate,
    *,
    bundle_name: KebabSlug | None,
    bundle_sha256: Sha256Hex | None,
    scope: ConfigScope,
    trust: OperatorTrustContext,
    target: HarnessId = HarnessId.CLAUDE,
) -> ProjectedHooks | None:
    """Enforce unified hook trust and portable bundle bans on SkillTemplate.claude_ext."""
    if template.claude_ext is None or not template.claude_ext.hooks:
        return None
    if target is HarnessId.CLAUDE:
        return project_claude_skill_hooks(
            template.claude_ext,
            bundle_name=bundle_name,
            bundle_sha256=bundle_sha256,
            scope=scope,
            trust=trust,
        )
    return project_hooks(
        template.claude_ext.hooks,
        bundle_name=bundle_name,
        bundle_sha256=bundle_sha256,
        profile=HARNESS_REGISTRY[target],
        scope=scope,
        trust=trust,
    )


__all__ = [
    "SkillBundle",
    "SkillResourceCategory",
    "SkillResourceFile",
    "SkillTemplate",
    "enforce_skill_executable_trust",
]
