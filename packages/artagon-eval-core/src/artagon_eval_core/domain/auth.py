"""Subscription vs API-key auth typestates, finite budgets, and MCP server specs (pure)."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Annotated, Literal, Self

from expression import NOTHING
from pydantic import Field, model_validator
from rpds import HashTrieMap

from artagon_eval_core.domain.billing import (
    detect_metered_billing_env,
    find_forbidden_subscription_setting,
    is_forbidden_subscription_arg,
)
from artagon_eval_core.domain.fp import NullableOption
from artagon_eval_core.domain.primitives import (
    BillingGuardMode,
    NonEmptyStr,
    PositiveFloat,
    PositiveInt,
    RelativeRepoPath,
    SafeId,
    WallSeconds,
)
from artagon_eval_core.domain.types import FrozenModel, JsonValue, PersistentMap

__all__ = [
    "ApiKeyAuth",
    "AuthConfig",
    "CampaignBudget",
    "CassetteRecordMcpServer",
    "CassetteReplayMcpServer",
    "FiniteBudget",
    "HttpMcpServer",
    "McpServerSpec",
    "StdioMcpServer",
    "SubscriptionAuth",
    "mcp_server_metered_env",
    "subscription_config_clean",
]


def _empty_str_map() -> HashTrieMap[str, str]:
    return HashTrieMap()


# Upper bounds mirror `data/schemas/protocol.schema.json` (`budget` / `finite_budget`).
BudgetCostUsd = Annotated[PositiveFloat, Field(le=100_000.0)]
BudgetTokens = Annotated[PositiveInt, Field(le=100_000_000)]
BudgetCalls = Annotated[PositiveInt, Field(le=100_000)]
MeteredCalls = Annotated[PositiveInt, Field(le=10_000_000)]
BudgetCredits = Annotated[PositiveInt, Field(le=1_000_000)]
BudgetOutputBytes = Annotated[int, Field(ge=1024, le=1_073_741_824)]


class FiniteBudget(FrozenModel):
    """Metered spend ceiling; at least one finite positive bound is mandatory."""

    max_cost_usd: NullableOption[BudgetCostUsd] = NOTHING
    max_tokens: NullableOption[BudgetTokens] = NOTHING
    max_calls: NullableOption[MeteredCalls] = NOTHING
    max_credits: NullableOption[BudgetCredits] = NOTHING

    @model_validator(mode="after")
    def _require_finite_bound(self) -> Self:
        bounds = (self.max_cost_usd, self.max_tokens, self.max_calls, self.max_credits)
        if not any(bound.is_some() for bound in bounds):
            msg = "FiniteBudget requires at least one of max_cost_usd/max_tokens/max_calls/max_credits"
            raise ValueError(msg)
        return self


class SubscriptionAuth(FrozenModel):
    """Subscription-billed arm; extra='forbid' rejects api_key_ref and provider_override."""

    auth_mode: Literal["subscription"] = "subscription"
    billing_guard: BillingGuardMode = "separated"


class ApiKeyAuth(FrozenModel):
    """Explicit metered arm that always carries a finite budget."""

    auth_mode: Literal["api_key"] = "api_key"
    api_key_ref: NonEmptyStr
    budget: FiniteBudget
    api_key_env_var: NullableOption[NonEmptyStr] = NOTHING
    provider_override: NullableOption[NonEmptyStr] = NOTHING


AuthConfig = Annotated[SubscriptionAuth | ApiKeyAuth, Field(discriminator="auth_mode")]


class StdioMcpServer(FrozenModel):
    """Locally spawned stdio MCP server (live or mock)."""

    transport: Literal["stdio"] = "stdio"
    name: SafeId
    mode: Literal["live", "mock"] = "live"
    command: NullableOption[NonEmptyStr] = NOTHING
    args: tuple[str, ...] = ()
    env: PersistentMap[str, str] = Field(default_factory=_empty_str_map)

    @model_validator(mode="after")
    def _live_requires_command(self) -> Self:
        if self.mode == "live" and self.command.is_none():
            msg = "live stdio MCP server requires command"
            raise ValueError(msg)
        return self


class HttpMcpServer(FrozenModel):
    """Remote streamable-HTTP MCP server."""

    transport: Literal["http"] = "http"
    name: SafeId
    url: NonEmptyStr
    env: PersistentMap[str, str] = Field(default_factory=_empty_str_map)


class CassetteReplayMcpServer(FrozenModel):
    """Deterministic MCP replay from a recorded cassette."""

    transport: Literal["cassette_replay"] = "cassette_replay"
    name: SafeId
    cassette_path: RelativeRepoPath


class CassetteRecordMcpServer(FrozenModel):
    """Live stdio MCP server whose traffic is recorded into a cassette."""

    transport: Literal["cassette_record"] = "cassette_record"
    name: SafeId
    cassette_path: RelativeRepoPath
    command: NonEmptyStr
    args: tuple[str, ...] = ()
    env: PersistentMap[str, str] = Field(default_factory=_empty_str_map)


McpServerSpec = Annotated[
    StdioMcpServer | HttpMcpServer | CassetteReplayMcpServer | CassetteRecordMcpServer,
    Field(discriminator="transport"),
]


def mcp_server_metered_env(server: McpServerSpec) -> tuple[str, ...]:
    """Return metered billing variable names injected through one MCP server env."""
    match server:
        case StdioMcpServer() | HttpMcpServer() | CassetteRecordMcpServer():
            return detect_metered_billing_env(server.env)
        case CassetteReplayMcpServer():
            return ()


def subscription_config_clean(
    mcp_servers: Mapping[str, McpServerSpec], extra_argv: tuple[str, ...], settings: JsonValue
) -> bool:
    """True when no MCP env, argv token, or settings key re-enables metered billing."""
    return (
        not any(mcp_server_metered_env(server) for server in mcp_servers.values())
        and not any(is_forbidden_subscription_arg(arg) for arg in extra_argv)
        and find_forbidden_subscription_setting(settings).is_none()
    )


class CampaignBudget(FrozenModel):
    """Campaign-wide wall-clock ceiling plus optional call/token/cost/credit/output caps."""

    max_wall_seconds: WallSeconds
    max_calls: NullableOption[BudgetCalls] = NOTHING
    max_tokens: NullableOption[BudgetTokens] = NOTHING
    max_cost_usd: NullableOption[BudgetCostUsd] = NOTHING
    max_ai_credits: NullableOption[BudgetCredits] = NOTHING
    max_output_bytes: NullableOption[BudgetOutputBytes] = NOTHING
