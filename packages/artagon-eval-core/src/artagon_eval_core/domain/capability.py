"""Deeply frozen per-CLI harness capability manifests mirroring data/harnesses/*.yaml."""

from __future__ import annotations

from typing import Literal

from expression import NOTHING, Some
from pydantic import Field
from rpds import HashTrieMap

from artagon_eval_core.domain.fp import NullableOption
from artagon_eval_core.domain.primitives import (
    CatalogHarnessName,
    NonEmptyStr,
    PositiveInt,
    VendorFamily,
)
from artagon_eval_core.domain.types import FrozenModel, JsonValue, PersistentMap

__all__ = [
    "AuthCapability",
    "HarnessCapability",
    "HeadlessInvocationSpec",
    "HookDialectName",
    "HookTargetRouting",
    "OtelCapability",
    "ReflectNoToolsSpec",
    "SystemPromptCapability",
    "SystemPromptModeRule",
    "TranscriptCapability",
    "VersionOverlay",
]


def _empty_str_map() -> HashTrieMap[str, str]:
    return HashTrieMap()


def _empty_json_map() -> HashTrieMap[str, JsonValue]:
    return HashTrieMap()


HookDialectName = Literal[
    "nested_matcher_groups",
    "namespaced_lifecycle",
    "versioned_flat_map",
    "event_array",
]


class SystemPromptModeRule(FrozenModel):
    """Declarative CLI flags and artifact paths for one system_prompt mode."""

    flags: tuple[str, ...] = ()
    write_rel_path: NullableOption[NonEmptyStr] = NOTHING
    target_root: Literal["home", "harness_home", "workspace"] = "harness_home"
    config_toml_key: NullableOption[NonEmptyStr] = NOTHING
    custom_agent_template: NullableOption[NonEmptyStr] = NOTHING
    agent_flag: NullableOption[NonEmptyStr] = NOTHING


class SystemPromptCapability(FrozenModel):
    """System-prompt default, append, and replace rules for one CLI."""

    default: SystemPromptModeRule = Field(default_factory=SystemPromptModeRule)
    append: SystemPromptModeRule = Field(default_factory=SystemPromptModeRule)
    replace: SystemPromptModeRule = Field(default_factory=SystemPromptModeRule)


class HookTargetRouting(FrozenModel):
    """Separated hook file target routing and wire dialect configuration."""

    home_env_var: NullableOption[NonEmptyStr] = NOTHING
    default_home_rel: NonEmptyStr
    user_hook_rel: NonEmptyStr
    workspace_hook_rel: NullableOption[NonEmptyStr] = NOTHING
    format: Literal["json", "toml"] = "json"
    dialect: HookDialectName
    namespace_key: NullableOption[NonEmptyStr] = NOTHING
    events: tuple[NonEmptyStr, ...] = ()
    matcher_events: tuple[NonEmptyStr, ...] = ()
    empty_matcher_events: tuple[NonEmptyStr, ...] = ()
    special_matchers: PersistentMap[str, str] = Field(default_factory=_empty_str_map)
    stdout_ack_events: PersistentMap[str, str] = Field(default_factory=_empty_str_map)
    timeout_field: NonEmptyStr = "timeout"
    timeout_seconds: PositiveInt = 5


class AuthCapability(FrozenModel):
    """Dual-auth staging pointers, model bans, and billing scrub rules (no default model)."""

    vendor_family: VendorFamily
    default_model: NullableOption[NonEmptyStr] = NOTHING
    banned_model_regex: NullableOption[NonEmptyStr] = NOTHING
    min_subscription_credits: NullableOption[PositiveInt] = NOTHING
    harness_home_env: NullableOption[NonEmptyStr] = NOTHING
    subscription_files: tuple[NonEmptyStr, ...] = ()
    subscription_env_vars: tuple[NonEmptyStr, ...] = ()
    api_key_env_var: NonEmptyStr
    provider_base_url_env: NullableOption[NonEmptyStr] = NOTHING
    scrubbed_env_vars: tuple[NonEmptyStr, ...] = ()
    metered_env_prefixes: tuple[NonEmptyStr, ...] = ()


class OtelCapability(FrozenModel):
    """OTel export delivery mode and trial telemetry wiring."""

    delivery: Literal["env_http", "config_toml_http", "file_jsonl", "none"] = "none"
    protocol: Literal["http/json", "http/protobuf", "jsonl", "none"] = "none"
    env_vars: PersistentMap[str, str] = Field(default_factory=_empty_str_map)
    file_exporter_env: NullableOption[NonEmptyStr] = NOTHING
    usage_output_flag: NullableOption[NonEmptyStr] = NOTHING


class TranscriptCapability(FrozenModel):
    """Session transcript discovery paths and JMESPath extraction expressions."""

    session_rel_dir: NonEmptyStr
    format: Literal["jsonl", "stream_json", "brain_jsonl"] = "jsonl"
    jmespath_queries: PersistentMap[str, str] = Field(default_factory=_empty_str_map)


class HeadlessInvocationSpec(FrozenModel):
    """Headless non-interactive CLI invocation template."""

    subcommand: tuple[str, ...] = ()
    prompt_flag: NullableOption[NonEmptyStr] = Some("-p")
    prompt_position: Literal["flag", "trailing"] = "flag"
    cwd_flag: NullableOption[NonEmptyStr] = NOTHING
    add_dir_flag: NullableOption[NonEmptyStr] = NOTHING
    base_flags: tuple[str, ...] = ()
    tier2_common_flags: tuple[str, ...] = ()
    model_flag: NonEmptyStr = "--model"
    effort_flag: NullableOption[NonEmptyStr] = Some("--effort")
    skip_effort_when_model_matches: NullableOption[NonEmptyStr] = NOTHING
    max_calls_flag: NullableOption[NonEmptyStr] = NOTHING
    max_cost_flag: NullableOption[NonEmptyStr] = NOTHING
    max_credits_flag: NullableOption[NonEmptyStr] = NOTHING
    plugin_dir_flag: NullableOption[NonEmptyStr] = NOTHING
    mcp_config_flag: tuple[str, ...] = ()
    required_probe_flags: tuple[str, ...] = ()


class ReflectNoToolsSpec(FrozenModel):
    """Bypass-free headless profile disabling tools during candidate reflection."""

    supported: bool = False
    base_flags: tuple[str, ...] = ()
    required_probe_flags: tuple[str, ...] = ()
    read_only_requires_sandbox: bool = False


class VersionOverlay(FrozenModel):
    """SemVer range overlay modifying base HarnessCapability fields."""

    specifier: NonEmptyStr
    overrides: PersistentMap[str, JsonValue] = Field(default_factory=_empty_json_map)


class HarnessCapability(FrozenModel):
    """Complete deeply frozen capability manifest for one vendor CLI."""

    harness: CatalogHarnessName
    binary_name: NonEmptyStr
    campaign_v1_supported: bool = True
    skillopt_supported: bool = True
    auth: AuthCapability
    system_prompt: SystemPromptCapability = Field(default_factory=SystemPromptCapability)
    hooks: NullableOption[HookTargetRouting] = NOTHING
    otel: OtelCapability = Field(default_factory=OtelCapability)
    transcript: TranscriptCapability
    reflect_no_tools: ReflectNoToolsSpec = Field(default_factory=ReflectNoToolsSpec)
    headless: HeadlessInvocationSpec
    version_overlays: tuple[VersionOverlay, ...] = ()
