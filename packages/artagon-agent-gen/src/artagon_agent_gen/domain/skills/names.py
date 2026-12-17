"""Three-tier agentskills.io skill name validators, conversions, and SkillLicense ADT."""

from __future__ import annotations

import re
import unicodedata
from typing import Annotated, Final, Literal, assert_never

from pydantic import AfterValidator, BeforeValidator, Field, Strict, StrictStr

from artagon_agent_gen.domain.base import FrozenBase
from artagon_agent_gen.domain.primitives import (
    RawPortableSkillName,
    RawSpecSkillName,
    RawUploadSkillName,
    SingleLineDescription,
)
from artagon_agent_gen.shims.paths import check_no_control_or_surrogate

SKILL_NAME_MAX_LENGTH: Final[int] = 64
SPDX_ID_MAX_LENGTH: Final[int] = 128

PORTABLE_SKILL_NAME_SCHEMA_PATTERN: Final[str] = r"^[a-z0-9]+(?:-[a-z0-9]+)*$"
PORTABLE_SKILL_NAME_RE: Final[re.Pattern[str]] = re.compile(r"\A[a-z0-9]+(?:-[a-z0-9]+)*\Z")
UPLOAD_RESERVED_SUBSTRINGS: Final[tuple[str, ...]] = ("anthropic", "claude")
XML_TAG_RE: Final[re.Pattern[str]] = re.compile(r"</?[A-Za-z][\w:-]*(?:\s[^<>]*)?>")

_SPDX_TOKEN_RE: Final[re.Pattern[str]] = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9.+-]*\Z")
_SPDX_OPERATORS: Final[frozenset[str]] = frozenset({"AND", "OR", "WITH"})
_SPDX_SPLIT_RE: Final[re.Pattern[str]] = re.compile(r"\(|\)|[^\s()]+")


def _normalize_nfkc_before(value: object) -> object:
    """Normalize string inputs to NFKC before strict length and character validation."""
    if isinstance(value, str):
        return unicodedata.normalize("NFKC", value)
    return value


def _has_invalid_hyphens(value: str) -> bool:
    return value.startswith("-") or value.endswith("-") or "--" in value


def _is_lowercase_unicode_name(value: str) -> bool:
    return value == value.lower() and not any(ch.isupper() for ch in value)


def _has_only_spec_chars(value: str) -> bool:
    return all(ch == "-" or ch.isalnum() for ch in value)


def validate_spec_skill_name(value: str) -> RawSpecSkillName:
    """Validate Tier-1 agentskills.io / skills-ref v0.1.0 NFKC Unicode skill name."""
    check_no_control_or_surrogate(value, allow_lf_tab=False)
    normalized = unicodedata.normalize("NFKC", value)
    if not normalized or len(normalized) > SKILL_NAME_MAX_LENGTH:
        raise ValueError("Skill name must be between 1 and 64 NFKC characters")
    if not _is_lowercase_unicode_name(normalized):
        raise ValueError("Skill name must be lowercase")
    if _has_invalid_hyphens(normalized):
        raise ValueError("Skill name must not start, end, or repeat hyphens")
    if not _has_only_spec_chars(normalized):
        raise ValueError("Skill name must contain only Unicode alphanumerics and single hyphens")
    return RawSpecSkillName(normalized)


def validate_portable_skill_name(value: str) -> RawPortableSkillName:
    """Validate Tier-2 strict ASCII portable skill name (1..=64 chars)."""
    check_no_control_or_surrogate(value, allow_lf_tab=False)
    if not value or len(value) > SKILL_NAME_MAX_LENGTH:
        raise ValueError("Portable skill name must be between 1 and 64 ASCII characters")
    if PORTABLE_SKILL_NAME_RE.fullmatch(value) is None:
        raise ValueError("Portable skill name must match lowercase ASCII kebab-case")
    return RawPortableSkillName(value)


def _check_upload_restrictions(value: str) -> None:
    if XML_TAG_RE.search(value) is not None:
        raise ValueError("Upload skill name must not contain XML tags")
    lowered = value.lower()
    if any(sub in lowered for sub in UPLOAD_RESERVED_SUBSTRINGS):
        raise ValueError("Upload skill name must not contain reserved vendor substrings")


def _reject_upload_before(value: object) -> object:
    if isinstance(value, str):
        _check_upload_restrictions(value)
    return value


def validate_upload_skill_name(value: str) -> RawUploadSkillName:
    """Validate Tier-3 hosted upload skill name (portable ASCII, no vendor names or XML)."""
    _check_upload_restrictions(value)
    portable = validate_portable_skill_name(value)
    return RawUploadSkillName(str(portable))


def to_portable_skill_name(name: SpecSkillName | str) -> RawPortableSkillName:
    """Narrow a Tier-1 SpecSkillName (or raw string) to a Tier-2 ASCII PortableSkillName."""
    spec_name = validate_spec_skill_name(str(name))
    return validate_portable_skill_name(str(spec_name))


def to_upload_skill_name(
    name: SpecSkillName | PortableSkillName | str,
) -> RawUploadSkillName:
    """Narrow a skill name to a Tier-3 UploadSkillName enforcing vendor and XML bans."""
    raw = str(name)
    _check_upload_restrictions(raw)
    portable = to_portable_skill_name(raw)
    return validate_upload_skill_name(str(portable))


def _step_spdx_token(tok: str, depth: int, expect_operand: bool) -> tuple[int, bool] | None:
    if tok == "(":
        return (depth + 1, True) if expect_operand else None
    if tok == ")":
        return (depth - 1, False) if (not expect_operand and depth > 0) else None
    if tok in _SPDX_OPERATORS:
        return (depth, True) if not expect_operand else None
    if expect_operand and _SPDX_TOKEN_RE.fullmatch(tok) is not None:
        return (depth, False)
    return None


def _is_valid_spdx_expression(value: str) -> bool:
    if not value or len(value) > SPDX_ID_MAX_LENGTH or value != value.strip():
        return False
    tokens = [match.group(0) for match in _SPDX_SPLIT_RE.finditer(value)]
    if not tokens:
        return False
    depth = 0
    expect_operand = True
    for tok in tokens:
        step = _step_spdx_token(tok, depth, expect_operand)
        if step is None:
            return False
        depth, expect_operand = step
    return depth == 0 and not expect_operand


def _validate_spdx_id(value: str) -> str:
    check_no_control_or_surrogate(value, allow_lf_tab=False)
    if not _is_valid_spdx_expression(value):
        raise ValueError("Invalid SPDX license identifier or expression")
    return value


type SpecSkillName = Annotated[
    RawSpecSkillName,
    Strict(),
    Field(min_length=1, max_length=SKILL_NAME_MAX_LENGTH),
    BeforeValidator(_normalize_nfkc_before),
    AfterValidator(validate_spec_skill_name),
]

type PortableSkillName = Annotated[
    RawPortableSkillName,
    Strict(),
    Field(
        min_length=1,
        max_length=SKILL_NAME_MAX_LENGTH,
        pattern=PORTABLE_SKILL_NAME_SCHEMA_PATTERN,
    ),
    AfterValidator(validate_portable_skill_name),
]

type UploadSkillName = Annotated[
    RawUploadSkillName,
    Strict(),
    Field(
        min_length=1,
        max_length=SKILL_NAME_MAX_LENGTH,
        pattern=PORTABLE_SKILL_NAME_SCHEMA_PATTERN,
    ),
    BeforeValidator(_reject_upload_before),
    AfterValidator(validate_upload_skill_name),
]

type SpdxLicenseId = Annotated[
    StrictStr,
    Field(min_length=1, max_length=SPDX_ID_MAX_LENGTH),
    AfterValidator(_validate_spdx_id),
]


class SpdxSkillLicense(FrozenBase):
    """Structured SPDX license expression variant (zero default on kind tag)."""

    kind: Literal["spdx"]
    spdx_id: SpdxLicenseId


class FreeformSkillLicense(FrozenBase):
    """Freeform non-SPDX license reference text variant (zero default on kind tag)."""

    kind: Literal["freeform"]
    text: SingleLineDescription


type SkillLicense = Annotated[
    SpdxSkillLicense | FreeformSkillLicense,
    Field(discriminator="kind"),
]


def skill_license_text(license_spec: SkillLicense) -> str:
    """Exhaustively project a SkillLicense ADT to its canonical frontmatter string."""
    match license_spec:
        case SpdxSkillLicense():
            return license_spec.spdx_id
        case FreeformSkillLicense():
            return license_spec.text
    assert_never(license_spec)


def parse_skill_license(raw: str) -> SkillLicense:
    """Classify a raw license string into SpdxSkillLicense or FreeformSkillLicense."""
    check_no_control_or_surrogate(raw, allow_lf_tab=False)
    if _is_valid_spdx_expression(raw):
        return SpdxSkillLicense(kind="spdx", spdx_id=raw)
    return FreeformSkillLicense(kind="freeform", text=raw)


__all__ = [
    "PORTABLE_SKILL_NAME_RE",
    "PORTABLE_SKILL_NAME_SCHEMA_PATTERN",
    "SKILL_NAME_MAX_LENGTH",
    "SPDX_ID_MAX_LENGTH",
    "UPLOAD_RESERVED_SUBSTRINGS",
    "XML_TAG_RE",
    "FreeformSkillLicense",
    "PortableSkillName",
    "RawPortableSkillName",
    "RawSpecSkillName",
    "RawUploadSkillName",
    "SkillLicense",
    "SpdxLicenseId",
    "SpdxSkillLicense",
    "SpecSkillName",
    "UploadSkillName",
    "parse_skill_license",
    "skill_license_text",
    "to_portable_skill_name",
    "to_upload_skill_name",
    "validate_portable_skill_name",
    "validate_spec_skill_name",
    "validate_upload_skill_name",
]
