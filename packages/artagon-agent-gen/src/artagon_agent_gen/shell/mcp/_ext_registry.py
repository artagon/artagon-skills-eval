"""Extended MCP provider types, alias normalization, and exhaustive emitter dispatch."""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType
from typing import Final, Literal, assert_never

from artagon_agent_gen.domain.harnesses.ids import (
    ACTIVE_MCP_TARGETS,
    EXTENDED_MCP_TARGETS,
    DefaultMcpTargetId,
    ExtendedMcpTargetId,
    HarnessId,
    McpTargetId,
    parse_harness_id,
)
from artagon_agent_gen.shell.mcp._shared import McpProviderEmitter
from artagon_agent_gen.shell.mcp.antigravity_ide import AntigravityIdeMcpEmitter
from artagon_agent_gen.shell.mcp.cursor import CursorMcpEmitter
from artagon_agent_gen.shell.mcp.gemini import GeminiMcpEmitter
from artagon_agent_gen.shell.mcp.opencode import OpenCodeMcpEmitter
from artagon_agent_gen.shell.mcp.qwen import QwenMcpEmitter
from artagon_agent_gen.shell.mcp.windsurf import WindsurfMcpEmitter

type ExtendedOnlyMcpProviderId = Literal[
    HarnessId.GEMINI,
    HarnessId.ANTIGRAVITY_IDE,
    HarnessId.CURSOR,
    HarnessId.WINDSURF,
    HarnessId.QWEN,
    HarnessId.OPENCODE,
]

type AnyMcpProviderId = McpTargetId

EXTENDED_ONLY_MCP_PROVIDERS: Final[tuple[ExtendedOnlyMcpProviderId, ...]] = (
    HarnessId.GEMINI,
    HarnessId.ANTIGRAVITY_IDE,
    HarnessId.CURSOR,
    HarnessId.WINDSURF,
    HarnessId.QWEN,
    HarnessId.OPENCODE,
)

ALL_MCP_PROVIDERS: Final[tuple[AnyMcpProviderId, ...]] = (
    *ACTIVE_MCP_TARGETS,
    *EXTENDED_ONLY_MCP_PROVIDERS,
)

_EXTENDED_MCP_SET: Final[frozenset[ExtendedMcpTargetId]] = frozenset(EXTENDED_MCP_TARGETS)

_STANDALONE_MCP_LOOKUP: Final[Mapping[HarnessId, AnyMcpProviderId]] = MappingProxyType(
    {
        HarnessId.CLAUDE: HarnessId.CLAUDE,
        HarnessId.CODEX: HarnessId.CODEX,
        HarnessId.COPILOT: HarnessId.COPILOT,
        HarnessId.ANTIGRAVITY: HarnessId.ANTIGRAVITY,
        HarnessId.KIMI: HarnessId.KIMI,
        HarnessId.GROK: HarnessId.GROK,
        HarnessId.GEMINI: HarnessId.GEMINI,
        HarnessId.ANTIGRAVITY_IDE: HarnessId.ANTIGRAVITY_IDE,
        HarnessId.CURSOR: HarnessId.CURSOR,
        HarnessId.WINDSURF: HarnessId.WINDSURF,
        HarnessId.QWEN: HarnessId.QWEN,
        HarnessId.OPENCODE: HarnessId.OPENCODE,
    }
)

_GEMINI_EMITTER: Final[GeminiMcpEmitter] = GeminiMcpEmitter()
_ANTIGRAVITY_IDE_EMITTER: Final[AntigravityIdeMcpEmitter] = AntigravityIdeMcpEmitter()
_CURSOR_EMITTER: Final[CursorMcpEmitter] = CursorMcpEmitter()
_WINDSURF_EMITTER: Final[WindsurfMcpEmitter] = WindsurfMcpEmitter()
_QWEN_EMITTER: Final[QwenMcpEmitter] = QwenMcpEmitter()
_OPENCODE_EMITTER: Final[OpenCodeMcpEmitter] = OpenCodeMcpEmitter()


def get_extended_mcp_emitter(provider: ExtendedOnlyMcpProviderId) -> McpProviderEmitter:
    """Exhaustive dispatch for the 6 extended standalone MCP ConfigMergeEmitters."""
    match provider:
        case HarnessId.GEMINI:
            return _GEMINI_EMITTER
        case HarnessId.ANTIGRAVITY_IDE:
            return _ANTIGRAVITY_IDE_EMITTER
        case HarnessId.CURSOR:
            return _CURSOR_EMITTER
        case HarnessId.WINDSURF:
            return _WINDSURF_EMITTER
        case HarnessId.QWEN:
            return _QWEN_EMITTER
        case HarnessId.OPENCODE:
            return _OPENCODE_EMITTER
    assert_never(provider)


def as_active_mcp_target(provider: AnyMcpProviderId) -> DefaultMcpTargetId | None:
    """Narrow a standalone MCP provider to the 6 default sync targets, else None."""
    match provider:
        case (
            HarnessId.CLAUDE
            | HarnessId.CODEX
            | HarnessId.COPILOT
            | HarnessId.ANTIGRAVITY
            | HarnessId.KIMI
            | HarnessId.GROK
        ):
            return provider
        case (
            HarnessId.GEMINI
            | HarnessId.ANTIGRAVITY_IDE
            | HarnessId.CURSOR
            | HarnessId.WINDSURF
            | HarnessId.QWEN
            | HarnessId.OPENCODE
        ):
            return None
    assert_never(provider)


def parse_extended_mcp_provider(raw: str | HarnessId) -> AnyMcpProviderId:
    """Resolve a canonical harness ID or CLI alias into any of the 12 standalone MCP providers."""
    harness_id = parse_harness_id(raw)
    if harness_id not in _EXTENDED_MCP_SET:
        raise ValueError("Harness is not an extended MCP target")
    provider = _STANDALONE_MCP_LOOKUP.get(harness_id)
    if provider is None:
        raise ValueError("Harness does not use a standalone MCP config emitter")
    return provider


__all__ = [
    "ALL_MCP_PROVIDERS",
    "EXTENDED_ONLY_MCP_PROVIDERS",
    "AnyMcpProviderId",
    "ExtendedOnlyMcpProviderId",
    "as_active_mcp_target",
    "get_extended_mcp_emitter",
    "parse_extended_mcp_provider",
]
