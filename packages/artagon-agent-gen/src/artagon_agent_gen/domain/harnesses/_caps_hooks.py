"""Discriminated HookCapabilities union variants (zero defaults on kind tags)."""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BeforeValidator, Field, StrictBool, StrictInt, StrictStr, model_validator

from artagon_agent_gen.domain.base import FrozenModel, _reject_bool
from artagon_agent_gen.domain.collections import SortedUniqueStrTuple

type HookFailPolicy = Literal[
    "fail_closed",
    "fail_open_unless_exit_2",
    "fail_open",
    "unverified_fail_open_risk",
]
type HookHandlerKind = Literal["command", "http", "mcp_tool", "prompt", "agent"]
type CopilotHookHandlerKind = Literal["command", "http", "prompt"]


class JsonGroupedHookCaps(FrozenModel):
    """Grouped JSON hook config (Claude 30 events, Codex 10 events, Grok, Cursor, etc.)."""

    kind: Literal["json_grouped"]
    events: SortedUniqueStrTuple = Field(min_length=1)
    matcher_required_events: SortedUniqueStrTuple = ()
    matcher_forbidden_events: SortedUniqueStrTuple = ()
    handler_types: tuple[HookHandlerKind, ...] = Field(min_length=1)
    stable_handler_types: tuple[HookHandlerKind, ...] = Field(min_length=1)
    fail_policy: HookFailPolicy
    supports_ask_verdict: StrictBool = True
    forbids_user_config_in_shell: StrictBool = False
    requires_feature_flag: StrictStr | None = None

    @model_validator(mode="after")
    def _validate_event_and_handler_subsets(self) -> JsonGroupedHookCaps:
        event_set = set(self.events)
        req_set = set(self.matcher_required_events)
        forb_set = set(self.matcher_forbidden_events)
        if not req_set.issubset(event_set) or not forb_set.issubset(event_set):
            raise ValueError("Matcher event constraints must be subsets of declared events")
        if req_set & forb_set:
            raise ValueError("Matcher required and forbidden events must be disjoint")
        if not set(self.stable_handler_types).issubset(set(self.handler_types)):
            raise ValueError("Stable hook handler types must be a subset of handler types")
        return self


class JsonVersionedHookCaps(FrozenModel):
    """Versioned JSON hook config (Copilot `version: 1` with camelCase & PascalCase)."""

    kind: Literal["json_v1"]
    schema_version: Annotated[Literal[1], BeforeValidator(_reject_bool)] = 1
    events: SortedUniqueStrTuple = Field(min_length=1)
    compat_pascal_events: SortedUniqueStrTuple = ()
    handler_types: tuple[CopilotHookHandlerKind, ...] = Field(min_length=1)
    fail_policy: HookFailPolicy
    supports_ask_verdict: StrictBool = True


class JsonNamedGroupsHookCaps(FrozenModel):
    """Named-group JSON hook config (Antigravity root `hooks.json`)."""

    kind: Literal["json_named_groups"]
    events: SortedUniqueStrTuple = Field(min_length=1)
    flat_array_events: SortedUniqueStrTuple
    grouped_matcher_events: SortedUniqueStrTuple
    wire_casing: Literal["camelCase"] = "camelCase"
    plugin_must_use_root_file: Literal[True] = True
    fail_policy: HookFailPolicy
    supports_ask_verdict: StrictBool = True

    @model_validator(mode="after")
    def _validate_event_partition(self) -> JsonNamedGroupsHookCaps:
        flat_set = set(self.flat_array_events)
        grouped_set = set(self.grouped_matcher_events)
        if flat_set & grouped_set:
            raise ValueError("Flat and grouped hook events must be disjoint")
        if (flat_set | grouped_set) != set(self.events):
            raise ValueError("Flat and grouped hook events must partition declared events")
        return self


class TomlArrayHookCaps(FrozenModel):
    """TOML `[[hooks]]` array hook config (Kimi `config.toml`, fail-open)."""

    kind: Literal["toml_array"]
    events: SortedUniqueStrTuple = Field(min_length=1)
    blockable_events: SortedUniqueStrTuple
    fail_policy: Literal["fail_open"] = "fail_open"
    supports_ask_verdict: StrictBool = False
    max_timeout_sec: Annotated[StrictInt, BeforeValidator(_reject_bool), Field(ge=1, le=600)] = 600

    @model_validator(mode="after")
    def _validate_blockable_subset(self) -> TomlArrayHookCaps:
        if not set(self.blockable_events).issubset(set(self.events)):
            raise ValueError("Blockable hook events must be a subset of declared events")
        return self


class PluginSdkHookCaps(FrozenModel):
    """In-process plugin SDK hook callbacks (OpenCode TS/JS plugins)."""

    kind: Literal["plugin_sdk"]
    runtime: Literal["typescript_js"] = "typescript_js"
    events: SortedUniqueStrTuple = Field(min_length=1)
    fail_policy: HookFailPolicy = "unverified_fail_open_risk"


class UnsupportedHookCaps(FrozenModel):
    """Marker variant for harnesses without standalone hook files or forbidding hooks."""

    kind: Literal["unsupported"]
    forbids_in_portable_bundle: StrictBool = False


type HookCapabilities = Annotated[
    JsonGroupedHookCaps
    | JsonVersionedHookCaps
    | JsonNamedGroupsHookCaps
    | TomlArrayHookCaps
    | PluginSdkHookCaps
    | UnsupportedHookCaps,
    Field(discriminator="kind"),
]

__all__ = [
    "CopilotHookHandlerKind",
    "HookCapabilities",
    "HookFailPolicy",
    "HookHandlerKind",
    "JsonGroupedHookCaps",
    "JsonNamedGroupsHookCaps",
    "JsonVersionedHookCaps",
    "PluginSdkHookCaps",
    "TomlArrayHookCaps",
    "UnsupportedHookCaps",
]
