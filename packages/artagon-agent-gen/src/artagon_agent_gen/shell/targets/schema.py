"""Deterministic Draft 2020-12 JSON Schema export for v2 AgentBundle, AgentTemplate, and Harnesses."""

from __future__ import annotations

import json
from enum import StrEnum
from typing import Final, assert_never

from pydantic import TypeAdapter

from artagon_agent_gen.domain.agents.spec import AgentBundle, AgentTemplate
from artagon_agent_gen.domain.harnesses.profile import HarnessProfile

DRAFT_2020_12_URI: Final[str] = "https://json-schema.org/draft/2020-12/schema"


class AgentSchemaScope(StrEnum):
    """Typed export scopes for Draft 2020-12 JSON Schema generation."""

    BUNDLE = "bundle"
    AGENT = "agent"
    HARNESSES = "harnesses"


def export_agent_schema(scope: AgentSchemaScope) -> dict[str, object]:
    """Export a Draft 2020-12 validation JSON Schema document for the requested typed scope."""
    match scope:
        case AgentSchemaScope.BUNDLE:
            schema = TypeAdapter(AgentBundle).json_schema(mode="validation", by_alias=True)
            title = "ArtagonAgentBundleV2"
        case AgentSchemaScope.AGENT:
            schema = TypeAdapter(AgentTemplate).json_schema(mode="validation", by_alias=True)
            title = "ArtagonAgentTemplateV2"
        case AgentSchemaScope.HARNESSES:
            schema = TypeAdapter(HarnessProfile).json_schema(mode="validation", by_alias=True)
            title = "ArtagonHarnessProfileV2"
        case _:
            assert_never(scope)
    return {
        "$schema": DRAFT_2020_12_URI,
        "title": title,
        **schema,
    }


def render_agent_schema(scope: AgentSchemaScope) -> str:
    """Serialize deterministic LF-only Draft 2020-12 JSON Schema text."""
    return json.dumps(export_agent_schema(scope), indent=2, sort_keys=True) + "\n"


__all__ = [
    "DRAFT_2020_12_URI",
    "AgentSchemaScope",
    "export_agent_schema",
    "render_agent_schema",
]
