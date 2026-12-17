"""Canonical HarnessId enum, capability-projected Literal subsets, and alias normalization."""

from __future__ import annotations

from collections.abc import Mapping
from enum import StrEnum
from types import MappingProxyType
from typing import Final, Literal


class HarnessId(StrEnum):
    """Canonical harness identity across artagon-agent-gen."""

    CLAUDE = "claude"
    CODEX = "codex"
    COPILOT = "copilot"
    ANTIGRAVITY = "antigravity"
    ANTIGRAVITY_IDE = "antigravity_ide"
    KIMI = "kimi"
    GEMINI = "gemini"
    OPENCODE = "opencode"
    GROK = "grok"
    NTM = "ntm"
    CAO = "cao"
    CURSOR = "cursor"
    WINDSURF = "windsurf"
    QWEN = "qwen"
    AGENT_SKILLS = "agent_skills"


type AgentTargetId = Literal[
    HarnessId.CLAUDE,
    HarnessId.CODEX,
    HarnessId.COPILOT,
    HarnessId.ANTIGRAVITY,
    HarnessId.KIMI,
    HarnessId.OPENCODE,
    HarnessId.GEMINI,
    HarnessId.NTM,
    HarnessId.CAO,
    HarnessId.CURSOR,
    HarnessId.ANTIGRAVITY_IDE,
]

type DefaultMcpTargetId = Literal[
    HarnessId.CLAUDE,
    HarnessId.CODEX,
    HarnessId.COPILOT,
    HarnessId.ANTIGRAVITY,
    HarnessId.KIMI,
    HarnessId.GROK,
]

type McpTargetId = Literal[
    HarnessId.CLAUDE,
    HarnessId.CODEX,
    HarnessId.COPILOT,
    HarnessId.ANTIGRAVITY,
    HarnessId.KIMI,
    HarnessId.GROK,
    HarnessId.GEMINI,
    HarnessId.ANTIGRAVITY_IDE,
    HarnessId.CURSOR,
    HarnessId.WINDSURF,
    HarnessId.QWEN,
    HarnessId.OPENCODE,
]

type ExtendedMcpTargetId = Literal[
    HarnessId.CLAUDE,
    HarnessId.CODEX,
    HarnessId.COPILOT,
    HarnessId.ANTIGRAVITY,
    HarnessId.ANTIGRAVITY_IDE,
    HarnessId.KIMI,
    HarnessId.GROK,
    HarnessId.GEMINI,
    HarnessId.OPENCODE,
    HarnessId.CURSOR,
    HarnessId.WINDSURF,
    HarnessId.QWEN,
    HarnessId.CAO,
]

type HookTargetId = Literal[
    HarnessId.CLAUDE,
    HarnessId.CODEX,
    HarnessId.COPILOT,
    HarnessId.ANTIGRAVITY,
    HarnessId.KIMI,
    HarnessId.GROK,
]

ALL_HARNESS_IDS: Final[tuple[HarnessId, ...]] = tuple(HarnessId)

ACTIVE_AGENT_TARGETS: Final[tuple[AgentTargetId, ...]] = (
    HarnessId.CLAUDE,
    HarnessId.CODEX,
    HarnessId.COPILOT,
    HarnessId.ANTIGRAVITY,
    HarnessId.KIMI,
    HarnessId.OPENCODE,
    HarnessId.GEMINI,
    HarnessId.NTM,
    HarnessId.CAO,
    HarnessId.CURSOR,
    HarnessId.ANTIGRAVITY_IDE,
)

#: Default MCP providers used when no explicit `--agents` / `agents` list is given.
ACTIVE_MCP_TARGETS: Final[tuple[DefaultMcpTargetId, ...]] = (
    HarnessId.CLAUDE,
    HarnessId.CODEX,
    HarnessId.COPILOT,
    HarnessId.ANTIGRAVITY,
    HarnessId.KIMI,
    HarnessId.GROK,
)

#: All 12 standalone MCP providers (`cao` stays inline-only and is not a standalone target).
ALL_MCP_TARGETS: Final[tuple[McpTargetId, ...]] = (
    *ACTIVE_MCP_TARGETS,
    HarnessId.GEMINI,
    HarnessId.ANTIGRAVITY_IDE,
    HarnessId.CURSOR,
    HarnessId.WINDSURF,
    HarnessId.QWEN,
    HarnessId.OPENCODE,
)

EXTENDED_MCP_TARGETS: Final[tuple[ExtendedMcpTargetId, ...]] = (
    HarnessId.CLAUDE,
    HarnessId.CODEX,
    HarnessId.COPILOT,
    HarnessId.ANTIGRAVITY,
    HarnessId.ANTIGRAVITY_IDE,
    HarnessId.KIMI,
    HarnessId.GROK,
    HarnessId.GEMINI,
    HarnessId.OPENCODE,
    HarnessId.CURSOR,
    HarnessId.WINDSURF,
    HarnessId.QWEN,
    HarnessId.CAO,
)

ACTIVE_HOOK_TARGETS: Final[tuple[HookTargetId, ...]] = (
    HarnessId.CLAUDE,
    HarnessId.CODEX,
    HarnessId.COPILOT,
    HarnessId.ANTIGRAVITY,
    HarnessId.KIMI,
    HarnessId.GROK,
)

HARNESS_ALIASES: Final[Mapping[str, HarnessId]] = MappingProxyType(
    {
        "agy": HarnessId.ANTIGRAVITY,
        "agy-ide": HarnessId.ANTIGRAVITY_IDE,
        "antigravity-ide": HarnessId.ANTIGRAVITY_IDE,
        "grok-build": HarnessId.GROK,
        "agent-skills": HarnessId.AGENT_SKILLS,
    }
)

_MCP_TARGET_LOOKUP: Final[Mapping[HarnessId, McpTargetId]] = MappingProxyType(
    {target: target for target in ALL_MCP_TARGETS}
)


def parse_harness_id(raw: str | HarnessId) -> HarnessId:
    """Normalize canonical harness IDs and CLI aliases (agy, agy-ide, grok-build)."""
    if isinstance(raw, HarnessId):
        return raw
    cleaned = raw.strip().lower()
    if cleaned in HARNESS_ALIASES:
        return HARNESS_ALIASES[cleaned]
    try:
        return HarnessId(cleaned)
    except ValueError as exc:
        raise ValueError("Unknown harness identifier") from exc


def parse_mcp_target_id(raw: str | HarnessId) -> McpTargetId:
    """Normalize a provider token into one of the 12 standalone McpTargetId providers."""
    harness_id = parse_harness_id(raw)
    target = _MCP_TARGET_LOOKUP.get(harness_id)
    if target is None:
        raise ValueError("Harness is not an active MCP target")
    return target


__all__ = [
    "ACTIVE_AGENT_TARGETS",
    "ACTIVE_HOOK_TARGETS",
    "ACTIVE_MCP_TARGETS",
    "ALL_HARNESS_IDS",
    "ALL_MCP_TARGETS",
    "EXTENDED_MCP_TARGETS",
    "HARNESS_ALIASES",
    "AgentTargetId",
    "DefaultMcpTargetId",
    "ExtendedMcpTargetId",
    "HarnessId",
    "HookTargetId",
    "McpTargetId",
    "parse_harness_id",
    "parse_mcp_target_id",
]
