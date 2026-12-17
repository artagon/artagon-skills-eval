"""Nominal NewTypes and constrained domain scalar types with static error messages."""

from __future__ import annotations

import unicodedata
from typing import Annotated, Literal, NewType

from pydantic import (
    AfterValidator,
    BeforeValidator,
    Field,
    Strict,
    StrictInt,
    StrictStr,
)

from artagon_agent_gen.domain.base import FiniteFloat, _reject_bool
from artagon_agent_gen.shims.constants import (
    ENV_VAR_NAME_SCHEMA_PATTERN,
    HOP_BY_HOP_HEADERS,
    KEBAB_SLUG_SCHEMA_PATTERN,
    MCP_HEADER_NAME_SCHEMA_PATTERN,
    MCP_SERVER_KEY_SCHEMA_PATTERN,
    MCP_TOOL_PATTERN_SCHEMA_PATTERN,
    SHA256_HEX_SCHEMA_PATTERN,
)
from artagon_agent_gen.shims.paths import (
    check_no_control_or_surrogate,
    check_no_machine_local_paths,
    validate_loopback_or_https_url,
    validate_path_template,
    validate_safe_rel_path,
)

type OsPlatform = Literal["darwin", "linux", "windows"]

# Nominal NewTypes preventing accidental argument swaps across string identifiers.
RawAgentSlug = NewType("RawAgentSlug", str)
RawMcpServerKey = NewType("RawMcpServerKey", str)
RawKebabSlug = NewType("RawKebabSlug", str)
RawEnvVarName = NewType("RawEnvVarName", str)
RawSafeRelPath = NewType("RawSafeRelPath", str)
RawSha256Hex = NewType("RawSha256Hex", str)
RawMcpCommandStr = NewType("RawMcpCommandStr", str)
RawMcpArgStr = NewType("RawMcpArgStr", str)
RawMcpHeaderName = NewType("RawMcpHeaderName", str)
RawPathTemplate = NewType("RawPathTemplate", str)
RawMcpToolPattern = NewType("RawMcpToolPattern", str)
RawSpecSkillName = NewType("RawSpecSkillName", str)
RawPortableSkillName = NewType("RawPortableSkillName", str)
RawUploadSkillName = NewType("RawUploadSkillName", str)
RawGitHubIdent = NewType("RawGitHubIdent", str)

#: GitHub owner/repo identifier charset (case-preserving; `.`/`..` rejected separately).
GITHUB_IDENT_SCHEMA_PATTERN = r"^[A-Za-z0-9._-]+$"


def _validate_safe_text(value: str) -> str:
    check_no_control_or_surrogate(value, allow_lf_tab=True)
    check_no_machine_local_paths(value)
    return value


def _validate_non_empty_prompt(value: str) -> str:
    _ = _validate_safe_text(value)
    if not value.strip():
        raise ValueError("Prompt text must not be empty or whitespace-only")
    return value


def _validate_single_line_description(value: str) -> str:
    check_no_control_or_surrogate(value, allow_lf_tab=False)
    check_no_machine_local_paths(value)
    if not value.strip():
        raise ValueError("Description must not be empty or whitespace-only")
    return value


def _validate_safe_rel_path_typed(value: RawSafeRelPath) -> RawSafeRelPath:
    return RawSafeRelPath(validate_safe_rel_path(value))


def _validate_path_template_typed(value: RawPathTemplate) -> RawPathTemplate:
    return RawPathTemplate(validate_path_template(value))


def _validate_mcp_command(value: RawMcpCommandStr) -> RawMcpCommandStr:
    check_no_control_or_surrogate(value, allow_lf_tab=False)
    check_no_machine_local_paths(value)
    if not value.strip():
        raise ValueError("MCP command must not be empty or whitespace-only")
    return value


def _validate_mcp_arg(value: RawMcpArgStr) -> RawMcpArgStr:
    check_no_control_or_surrogate(value, allow_lf_tab=False)
    check_no_machine_local_paths(value)
    return value


def _validate_mcp_header_name(value: RawMcpHeaderName) -> RawMcpHeaderName:
    if value.lower() in HOP_BY_HOP_HEADERS:
        raise ValueError("Hop-by-hop HTTP header is forbidden")
    return value


def _is_spec_skill_char(ch: str) -> bool:
    if ch == "-":
        return True
    cat = unicodedata.category(ch)
    return cat in ("Ll", "Nd")


def _validate_spec_skill_name(value: RawSpecSkillName) -> RawSpecSkillName:
    normalized = unicodedata.normalize("NFKC", value)
    if normalized != value or value.startswith("-") or value.endswith("-") or "--" in value:
        raise ValueError("Invalid agentskills.io skill name format")
    if not all(_is_spec_skill_char(ch) for ch in value):
        raise ValueError("Skill name contains disallowed characters")
    return value


def _validate_github_ident(value: RawGitHubIdent) -> RawGitHubIdent:
    if value in {".", ".."}:
        raise ValueError("GitHub identifier must not be '.' or '..'")
    check_no_control_or_surrogate(value, allow_lf_tab=False)
    return value


type AgentSlug = Annotated[
    RawAgentSlug,
    Strict(),
    Field(min_length=1, max_length=64, pattern=KEBAB_SLUG_SCHEMA_PATTERN),
]
type McpServerKey = Annotated[
    RawMcpServerKey,
    Strict(),
    Field(min_length=1, max_length=64, pattern=MCP_SERVER_KEY_SCHEMA_PATTERN),
]
type KebabSlug = Annotated[
    RawKebabSlug,
    Strict(),
    Field(min_length=1, max_length=64, pattern=KEBAB_SLUG_SCHEMA_PATTERN),
]
type EnvVarName = Annotated[
    RawEnvVarName,
    Strict(),
    Field(min_length=1, max_length=128, pattern=ENV_VAR_NAME_SCHEMA_PATTERN),
]
type SafeRelPath = Annotated[
    RawSafeRelPath,
    Strict(),
    Field(min_length=1, max_length=512),
    AfterValidator(_validate_safe_rel_path_typed),
]
type Sha256Hex = Annotated[
    RawSha256Hex,
    Strict(),
    Field(min_length=64, max_length=64, pattern=SHA256_HEX_SCHEMA_PATTERN),
]
type PositiveInt = Annotated[StrictInt, BeforeValidator(_reject_bool), Field(ge=1)]
type NonNegativeInt = Annotated[StrictInt, BeforeValidator(_reject_bool), Field(ge=0)]
type FileMode = Annotated[StrictInt, BeforeValidator(_reject_bool), Field(ge=0, le=0o777)]
type SingleLineDescription = Annotated[
    StrictStr,
    Field(min_length=1, max_length=1024),
    AfterValidator(_validate_single_line_description),
]
type NonEmptyPrompt = Annotated[
    StrictStr,
    Field(min_length=1),
    AfterValidator(_validate_non_empty_prompt),
]
type SafeText = Annotated[StrictStr, AfterValidator(_validate_safe_text)]
type LoopbackOrHttpsUrl = Annotated[
    StrictStr,
    Field(min_length=8, max_length=2048),
    AfterValidator(validate_loopback_or_https_url),
]
type McpCommandStr = Annotated[
    RawMcpCommandStr,
    Strict(),
    Field(min_length=1, max_length=512),
    AfterValidator(_validate_mcp_command),
]
type McpArgStr = Annotated[
    RawMcpArgStr,
    Strict(),
    Field(max_length=2048),
    AfterValidator(_validate_mcp_arg),
]
type McpHeaderName = Annotated[
    RawMcpHeaderName,
    Strict(),
    Field(min_length=1, max_length=128, pattern=MCP_HEADER_NAME_SCHEMA_PATTERN),
    AfterValidator(_validate_mcp_header_name),
]
type McpToolPattern = Annotated[
    RawMcpToolPattern,
    Strict(),
    Field(min_length=1, max_length=128, pattern=MCP_TOOL_PATTERN_SCHEMA_PATTERN),
]
type PathTemplate = Annotated[
    RawPathTemplate,
    Strict(),
    Field(min_length=1, max_length=512),
    AfterValidator(_validate_path_template_typed),
]
type SpecSkillName = Annotated[
    RawSpecSkillName,
    Strict(),
    Field(min_length=1, max_length=64),
    AfterValidator(_validate_spec_skill_name),
]
type PortableSkillName = Annotated[
    RawPortableSkillName,
    Strict(),
    Field(min_length=1, max_length=64, pattern=KEBAB_SLUG_SCHEMA_PATTERN),
]
type UploadSkillName = Annotated[
    RawUploadSkillName,
    Strict(),
    Field(min_length=1, max_length=64, pattern=KEBAB_SLUG_SCHEMA_PATTERN),
]
type GitHubIdent = Annotated[
    RawGitHubIdent,
    Strict(),
    Field(min_length=1, max_length=100, pattern=GITHUB_IDENT_SCHEMA_PATTERN),
    AfterValidator(_validate_github_ident),
]

__all__ = [
    "GITHUB_IDENT_SCHEMA_PATTERN",
    "AgentSlug",
    "EnvVarName",
    "FileMode",
    "FiniteFloat",
    "GitHubIdent",
    "KebabSlug",
    "LoopbackOrHttpsUrl",
    "McpArgStr",
    "McpCommandStr",
    "McpHeaderName",
    "McpServerKey",
    "McpToolPattern",
    "NonEmptyPrompt",
    "NonNegativeInt",
    "OsPlatform",
    "PathTemplate",
    "PortableSkillName",
    "PositiveInt",
    "RawAgentSlug",
    "RawEnvVarName",
    "RawGitHubIdent",
    "RawKebabSlug",
    "RawMcpArgStr",
    "RawMcpCommandStr",
    "RawMcpHeaderName",
    "RawMcpServerKey",
    "RawMcpToolPattern",
    "RawPathTemplate",
    "RawPortableSkillName",
    "RawSafeRelPath",
    "RawSha256Hex",
    "RawSpecSkillName",
    "RawUploadSkillName",
    "SafeRelPath",
    "SafeText",
    "Sha256Hex",
    "SingleLineDescription",
    "SpecSkillName",
    "UploadSkillName",
]
