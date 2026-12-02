"""Single canonical subscription-only billing guard policy (pure, zero I/O)."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Final

from expression import NOTHING, Error, Ok, Option, Some

from artagon_eval_core.domain.errors import BillingGuardError, EvalResult
from artagon_eval_core.domain.primitives import static_redacted_literal
from artagon_eval_core.domain.types import JsonValue

__all__ = [
    "AMBIENT_INSTRUCTION_MARKERS",
    "CORE_SUBSCRIPTION_SCRUB_VARS",
    "METERED_BILLING_ENV_PREFIXES",
    "METERED_BILLING_ENV_VARS",
    "detect_metered_billing_env",
    "enforce_subscription_no_metered_env",
    "find_forbidden_subscription_setting",
    "is_forbidden_subscription_arg",
    "is_metered_env_var",
]

CORE_SUBSCRIPTION_SCRUB_VARS: Final[tuple[str, ...]] = (
    "ANTHROPIC_API_KEY",
    "ANTHROPIC_AUTH_TOKEN",
    "ANTHROPIC_BASE_URL",
    "CLAUDE_CODE_USE_BEDROCK",
    "CLAUDE_CODE_USE_VERTEX",
    "CLAUDE_CODE_USE_FOUNDRY",
    "OPENAI_API_KEY",
    "CODEX_API_KEY",
    "OPENAI_BASE_URL",
    "OPENAI_ORG_ID",
    "AZURE_OPENAI_API_KEY",
    "GEMINI_API_KEY",
    "GOOGLE_API_KEY",
    "GOOGLE_GENAI_USE_VERTEXAI",
    "COPILOT_PROVIDER_API_KEY",
    "COPILOT_PROVIDER_BASE_URL",
    "COPILOT_PROVIDER_TYPE",
    "COPILOT_PROVIDER_WIRE_API",
    "GITHUB_COPILOT_API_TOKEN",
)

METERED_BILLING_ENV_VARS: Final[tuple[str, ...]] = (
    "ANTHROPIC_API_KEY",
    "ANTHROPIC_AUTH_TOKEN",
    "ANTHROPIC_BASE_URL",
    "CLAUDE_CODE_USE_BEDROCK",
    "CLAUDE_CODE_USE_VERTEX",
    "CLAUDE_CODE_USE_FOUNDRY",
    "OPENAI_API_KEY",
    "OPENAI_BASE_URL",
    "OPENAI_ORG_ID",
    "CODEX_API_KEY",
    "AZURE_OPENAI_API_KEY",
    "GEMINI_API_KEY",
    "GOOGLE_API_KEY",
    "GOOGLE_GENAI_USE_VERTEXAI",
    "COPILOT_BASE_URL",
    "COPILOT_PROVIDER",
    "COPILOT_WIRE_API",
    "COPILOT_API_KEY",
    "COPILOT_TOKEN",
    "COPILOT_BEARER_TOKEN",
    "COPILOT_PROVIDER_API_KEY",
    "COPILOT_PROVIDER_BASE_URL",
    "COPILOT_PROVIDER_TYPE",
    "COPILOT_PROVIDER_WIRE_API",
    "GITHUB_COPILOT_API_TOKEN",
    "KIMI_API_KEY",
    "MOONSHOT_API_KEY",
    "MOONSHOT_BASE_URL",
    "DAYTONA_API_KEY",
    "OPENROUTER_API_KEY",
    "EVOSKILL_CC_TOKEN_FILE",
)

METERED_BILLING_ENV_PREFIXES: Final[tuple[str, ...]] = (
    "ANTHROPIC_BEDROCK_",
    "ANTHROPIC_VERTEX_",
    "COPILOT_PROVIDER_",
)

AMBIENT_INSTRUCTION_MARKERS: Final[tuple[str, ...]] = (
    ".agents",
    ".agent",
    "_agents",
    "_agent",
    ".claude",
    ".codex",
    ".gemini",
    ".copilot",
    ".cursor",
    "AGENTS.md",
    "AGENTS.override.md",
    "CLAUDE.md",
    "CLAUDE.local.md",
    "GEMINI.md",
    ".mcp.json",
    ".cursorrules",
    "copilot-instructions.md",
)

_METERED_VAR_SET: Final[frozenset[str]] = frozenset(METERED_BILLING_ENV_VARS)


def is_metered_env_var(name: str) -> bool:
    """Return True when `name` is a metered billing / BYOK variable or carries a metered prefix."""
    return name in _METERED_VAR_SET or name.startswith(METERED_BILLING_ENV_PREFIXES)


def detect_metered_billing_env(env: Mapping[str, str]) -> tuple[str, ...]:
    """Return sorted unique metered variable names present with non-empty values (names only)."""
    hits = frozenset(name for name, value in env.items() if value and is_metered_env_var(name))
    return tuple(sorted(hits))


_FORBIDDEN_ARG_FLAGS: Final[tuple[str, ...]] = ("--settings", "--api-key", "--bare")
_API_KEY_HELPER_KEYS: Final[frozenset[str]] = frozenset({"apikeyhelper", "api_key_helper"})
_METERED_AUTH_TYPES: Final[frozenset[str]] = frozenset({"gemini-api-key", "vertex-ai"})
_LOWER_METERED_TOKENS: Final[tuple[str, ...]] = tuple(
    token.lower() for token in METERED_BILLING_ENV_VARS + METERED_BILLING_ENV_PREFIXES
)


def is_forbidden_subscription_arg(arg: str) -> bool:
    """Return True when one extra argv token would bypass subscription billing."""
    low = arg.lower().strip()
    if low in _FORBIDDEN_ARG_FLAGS or low.startswith(tuple(f"{f}=" for f in _FORBIDDEN_ARG_FLAGS)):
        return True
    if any(key in low for key in _API_KEY_HELPER_KEYS):
        return True
    if "forced_login_method" in low and "api" in low:
        return True
    return any(token in low for token in _LOWER_METERED_TOKENS)


def _is_forbidden_setting(key: str, value: JsonValue) -> bool:
    if key.lower() in _API_KEY_HELPER_KEYS:
        return True
    if key == "selectedAuthType" and isinstance(value, str) and value in _METERED_AUTH_TYPES:
        return True
    return is_metered_env_var(key) and value not in ("", None, False, 0)


def _first_forbidden_in_items(items: tuple[tuple[str, JsonValue], ...]) -> Option[str]:
    for key, value in items:
        if _is_forbidden_setting(key, value):
            return Some(key)
        nested = find_forbidden_subscription_setting(value)
        if nested.is_some():
            return nested
    return NOTHING


def find_forbidden_subscription_setting(node: JsonValue) -> Option[str]:
    """Return the first metered/API-key setting key (never its value) inside a settings tree."""
    if isinstance(node, tuple):
        # Positional "[i]" keys never match a forbidden setting name; they only drive recursion.
        return _first_forbidden_in_items(tuple((f"[{i}]", item) for i, item in enumerate(node)))
    if isinstance(node, Mapping):
        return _first_forbidden_in_items(tuple(sorted(node.items(), key=lambda kv: kv[0])))
    return NOTHING


def enforce_subscription_no_metered_env(env: Mapping[str, str]) -> EvalResult[None]:
    """Fail closed with BillingGuardError (exit 4) when any metered billing variable is set."""
    offending = detect_metered_billing_env(env)
    if offending:
        return Error(
            BillingGuardError(
                reason_code="subscription_forbids_metered_env",
                message=static_redacted_literal(
                    "Subscription execution forbids ambient metered billing env vars"
                ),
                offending_vars=offending,
            )
        )
    return Ok(None)
