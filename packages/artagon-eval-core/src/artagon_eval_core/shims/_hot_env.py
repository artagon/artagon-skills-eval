"""Prepare one child environment without importing the control plane."""

from __future__ import annotations

import os

from artagon_eval_core.shims._hot_io import consume, is_object, parse
from artagon_eval_core.shims.wire import HotPathShimDescriptor

# Keep these constants aligned with domain.billing without importing Pydantic.
_METERED = frozenset(
    [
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
        "GITHUB_COPILOT_API_TOKEN",
        "KIMI_API_KEY",
        "MOONSHOT_API_KEY",
        "MOONSHOT_BASE_URL",
        "DAYTONA_API_KEY",
        "OPENROUTER_API_KEY",
        "EVOSKILL_CC_TOKEN_FILE",
    ]
)
_PREFIXES = ("ANTHROPIC_BEDROCK_", "ANTHROPIC_VERTEX_", "COPILOT_PROVIDER_")
_OAUTH = (
    "CLAUDE_CODE_OAUTH_TOKEN",
    "CLAUDE_EVAL_OAUTH_TOKEN",
    "GH_TOKEN",
    "GITHUB_TOKEN",
    "COPILOT_GITHUB_TOKEN",
    "COPILOT_EVAL_GITHUB_TOKEN",
)


class BillingFailure(ValueError):
    """Credential isolation failed before child execution."""


def _load_env(path: str) -> dict[str, str]:
    obj = parse(consume(path))
    if not is_object(obj):
        raise BillingFailure
    values: dict[str, str] = {}
    for key, value in obj.items():
        if not key or "=" in key or not isinstance(value, str):
            raise BillingFailure
        values[key] = value
    return values


def _credential(path: str | None) -> str:
    if path is None:
        raise BillingFailure
    value = consume(path).rstrip("\r\n")
    if not value:
        raise BillingFailure
    return value


def _api_env(
    desc: HotPathShimDescriptor, env: dict[str, str], *, primary: bool, nested: bool
) -> tuple[str, ...]:
    name = desc.api_key_env_name
    if not name:
        raise BillingFailure
    env.update(KEYCHAIN_DISABLE="1", DBUS_SESSION_BUS_ADDRESS="")
    for key in _OAUTH:
        if key not in desc.injected_env:
            _ = env.pop(key, None)
    if primary:
        env[name] = _credential(desc.secret_api_key_path)
        return (env[name],)
    if nested and not env.get(name):
        raise BillingFailure
    return ()


def _base_env(keys: tuple[str, ...]) -> dict[str, str]:
    scrub = frozenset((*keys, "PYTHONPATH", "PYTHONSAFEPATH"))
    prefixes = tuple(k for k in scrub if k.endswith("_"))
    return {k: v for k, v in os.environ.items() if k not in scrub and not k.startswith(prefixes)}


def _metered(env: dict[str, str]) -> bool:
    return any(v and (k in _METERED or k.startswith(_PREFIXES)) for k, v in env.items())


def prepare_env(
    desc: HotPathShimDescriptor, *, primary: bool, nested: bool
) -> tuple[dict[str, str], tuple[str, ...]]:
    env = _base_env(desc.scrubbed_env_keys)
    env.update(desc.injected_env)
    injected = _load_env(desc.secret_env_path) if primary and desc.secret_env_path else {}
    env.update(injected)
    secrets = tuple(injected.values())
    if desc.auth_mode == "api_key":
        secrets += _api_env(desc, env, primary=primary, nested=nested)
    elif _metered(env):
        raise BillingFailure
    return env, secrets
