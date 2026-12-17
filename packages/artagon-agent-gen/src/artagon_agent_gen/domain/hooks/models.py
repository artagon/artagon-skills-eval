"""HookHandler discriminated union, HookRule, HookBundle, and operator trust context."""

from __future__ import annotations

import re
from typing import Annotated, Final, Literal

from pydantic import Field, StrictBool, model_validator

from artagon_agent_gen.domain.base import FrozenBase
from artagon_agent_gen.domain.collections import PersistentMap, pmap_empty
from artagon_agent_gen.domain.hooks.events import HookEventRef
from artagon_agent_gen.domain.hooks.policy import PolicyHook
from artagon_agent_gen.domain.hooks.trust import (
    HookTrustDecision,
    OperatorTrustContext,
    TrustGrant,
    mint_operator_trust_context,
)
from artagon_agent_gen.domain.primitives import (
    AgentSlug,
    EnvVarName,
    KebabSlug,
    LoopbackOrHttpsUrl,
    McpArgStr,
    McpCommandStr,
    McpHeaderName,
    NonEmptyPrompt,
    PositiveInt,
    RawKebabSlug,
    SafeRelPath,
    SingleLineDescription,
)
from artagon_agent_gen.domain.security.secrets import McpSecretOrRef
from artagon_agent_gen.shims.constants import KEBAB_SLUG_SCHEMA_PATTERN

_KEBAB_RE: Final = re.compile(KEBAB_SLUG_SCHEMA_PATTERN)
_MAX_RULE_ID_LEN: Final = 64


def _empty_env_map() -> PersistentMap[EnvVarName, McpSecretOrRef]:
    return pmap_empty()


def _empty_header_map() -> PersistentMap[McpHeaderName, McpSecretOrRef]:
    return pmap_empty()


class CommandHook(FrozenBase):
    """Executable shell/command hook handler (zero default on kind tag)."""

    kind: Literal["command"]
    command: McpCommandStr
    args: tuple[McpArgStr, ...] = ()
    cwd: SafeRelPath | None = None
    env: PersistentMap[EnvVarName, McpSecretOrRef] = Field(default_factory=_empty_env_map)
    status_message: SingleLineDescription | None = Field(default=None, alias="statusMessage")
    once: StrictBool = False
    async_exec: StrictBool = Field(default=False, alias="async")


class PromptHook(FrozenBase):
    """LLM prompt evaluation hook handler (zero default on kind tag)."""

    kind: Literal["prompt"]
    prompt: NonEmptyPrompt
    status_message: SingleLineDescription | None = Field(default=None, alias="statusMessage")


class AgentHook(FrozenBase):
    """Subagent delegation hook handler (zero default on kind tag)."""

    kind: Literal["agent"]
    prompt: NonEmptyPrompt
    agent: AgentSlug | None = None
    status_message: SingleLineDescription | None = Field(default=None, alias="statusMessage")


class HttpHook(FrozenBase):
    """HTTP webhook hook handler (zero default on kind tag)."""

    kind: Literal["http"]
    url: LoopbackOrHttpsUrl
    headers: PersistentMap[McpHeaderName, McpSecretOrRef] = Field(default_factory=_empty_header_map)
    allowed_env_vars: tuple[EnvVarName, ...] = Field(default=(), alias="allowedEnvVars")
    status_message: SingleLineDescription | None = Field(default=None, alias="statusMessage")

    @model_validator(mode="after")
    def _reject_case_duplicate_headers(self) -> HttpHook:
        folded = [str(key).casefold() for key in self.headers]
        if len(folded) != len(set(folded)):
            raise ValueError("Duplicate HTTP header names differing only by case")
        return self


type HookHandler = Annotated[
    CommandHook | PromptHook | AgentHook | HttpHook | PolicyHook,
    Field(discriminator="kind"),
]


class HookRule(FrozenBase):
    """Single declarative hook rule routed exclusively through project_hooks."""

    id: KebabSlug | None = None
    event: HookEventRef
    matcher: SingleLineDescription | None = None
    handler: HookHandler
    fail_closed: StrictBool = False
    timeout_sec: PositiveInt | None = None


def derive_rule_id(bundle_name: str, index: int, rule: HookRule) -> KebabSlug:
    """Return the explicit rule id or the deterministic `<bundle_name>-r<index>` fallback."""
    if rule.id is not None:
        return rule.id
    return RawKebabSlug(f"{bundle_name}-r{index}")


class HookBundle(FrozenBase):
    """Untrusted declarative hook bundle (zero self-attested trust fields; extra='forbid')."""

    name: KebabSlug
    description: SingleLineDescription | None = None
    rules: tuple[HookRule, ...]

    def effective_rule_ids(self) -> tuple[KebabSlug, ...]:
        """Return stable per-rule ids (explicit `id` or `<bundle_name>-r<index>`)."""
        return tuple(derive_rule_id(self.name, idx, rule) for idx, rule in enumerate(self.rules))

    @model_validator(mode="after")
    def _check_rule_ids(self) -> HookBundle:
        ids = self.effective_rule_ids()
        if len(set(ids)) != len(ids):
            raise ValueError("Duplicate hook rule id within bundle")
        for rule_id, rule in zip(ids, self.rules, strict=True):
            if isinstance(rule.handler, PolicyHook) and not _is_valid_rule_id(rule_id):
                raise ValueError("Derived policy rule id is not a valid kebab slug of <= 64 chars")
        return self


def _is_valid_rule_id(rule_id: str) -> bool:
    return len(rule_id) <= _MAX_RULE_ID_LEN and _KEBAB_RE.fullmatch(rule_id) is not None


__all__ = [
    "AgentHook",
    "CommandHook",
    "HookBundle",
    "HookHandler",
    "HookRule",
    "HookTrustDecision",
    "HttpHook",
    "OperatorTrustContext",
    "PolicyHook",
    "PromptHook",
    "TrustGrant",
    "derive_rule_id",
    "mint_operator_trust_context",
]
