"""Sleep-token authorization and the `python3 -I` isolated child launch contract.

Every check here runs before a spawn. A refused token, a `PYTHON*` variable, or a
metered billing variable fails closed and no child process starts.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Final

from expression import Error, Ok
from rpds import HashTrieMap

from artagon_eval_core.domain.errors import EvalResult
from artagon_eval_core.domain.primitives import static_redacted_literal
from artagon_eval_core.domain.types import PersistentMap
from artagon_eval_core.runtime.child_env import ChildEnvBuilder, ChildEnvSpec
from artagon_eval_skillopt._common import tamper
from artagon_eval_skillopt.pin import (
    HARD_REFUSED_SLEEP_TOKENS,
    ISOLATED_ENTRYPOINT,
    SkillOptPin,
)

ISOLATED_FLAG: Final = "-I"
PYTHON_ENV_PREFIX: Final = "PYTHON"
PYTHON_STARTUP_OVERRIDES: Final = frozenset(
    ("PYTHONHOME", "PYTHONPATH", "PYTHONSTARTUP", "PYTHONINSPECT", "PYTHONUSERBASE")
)
MAX_SLEEP_TOKENS: Final = 64
MAX_SLEEP_TOKEN_CHARS: Final = 4096


def _token_keys(token: str) -> frozenset[str]:
    """Return every spelling of a token that the refusal list must be checked against."""
    folded = token.strip().casefold()
    name = folded.split("=", 1)[0]
    return frozenset((folded, name, name.replace("_", "-")))


def _is_refused(pin: SkillOptPin, token: str) -> bool:
    refused = HARD_REFUSED_SLEEP_TOKENS | frozenset(
        entry.casefold() for entry in pin.refused_sleep_tokens
    )
    return not _token_keys(token).isdisjoint(refused)


def _is_well_formed(tokens: tuple[str, ...]) -> bool:
    return 0 < len(tokens) <= MAX_SLEEP_TOKENS and all(
        token and "\0" not in token and len(token) <= MAX_SLEEP_TOKEN_CHARS for token in tokens
    )


def authorize_sleep_tokens(
    pin: SkillOptPin, tokens: tuple[str, ...]
) -> EvalResult[tuple[str, ...]]:
    """Fail closed unless the subcommand is allowlisted and no token is refused."""
    if not _is_well_formed(tokens):
        return Error(
            tamper(
                "skillopt_sleep_argv_invalid",
                static_redacted_literal("SkillOpt sleep argv is empty or holds an invalid token"),
            )
        )
    if any(_is_refused(pin, token) for token in tokens):
        return Error(
            tamper(
                "skillopt_sleep_token_refused",
                static_redacted_literal("Refused mutating SkillOpt sleep token"),
            )
        )
    if tokens[0] not in pin.allowed_sleep_subcommands:
        return Error(
            tamper(
                "skillopt_sleep_subcommand_unknown",
                static_redacted_literal("SkillOpt sleep subcommand is not in the pin allowlist"),
            )
        )
    if tokens not in (("dry-run",), ("dry-run", "--json")):
        return Error(
            tamper(
                "skillopt_sleep_options_refused",
                static_redacted_literal("SkillOpt sleep options are not in the safe allowlist"),
            )
        )
    return Ok(tokens)


def isolated_child_argv(python: Path, tokens: tuple[str, ...]) -> tuple[str, ...]:
    """Build `<python> -I -m artagon_eval_skillopt.isolated_main <tokens...>`."""
    return (str(python), ISOLATED_FLAG, "-m", ISOLATED_ENTRYPOINT, *tokens)


def python_env_leaks(env: Mapping[str, str]) -> tuple[str, ...]:
    """Return sorted `PYTHON*` variable names (PYTHONPATH, PYTHONSTARTUP, PYTHONINSPECT, ...)."""
    return tuple(sorted(name for name in env if name.upper().startswith(PYTHON_ENV_PREFIX)))


def assert_isolated_env(env: PersistentMap[str, str]) -> EvalResult[PersistentMap[str, str]]:
    """Refuse a child environment that carries any interpreter-steering variable."""
    if python_env_leaks(env):
        return Error(
            tamper(
                "python_env_leak",
                static_redacted_literal("Isolated child environment carries a PYTHON variable"),
            )
        )
    return Ok(env)


def build_isolated_env(
    ambient: Mapping[str, str], projected: Mapping[str, str] | None = None
) -> EvalResult[PersistentMap[str, str]]:
    """Build the subscription child env: exit 4 on billing variables, exit 5 on PYTHON leaks.

    Refuse startup-path overrides before spawning. The allowlist strips other ambient
    Python variables and refuses any explicitly projected Python variable.
    """
    if PYTHON_STARTUP_OVERRIDES.intersection(name.upper() for name in ambient):
        return Error(
            tamper(
                "python_env_leak",
                static_redacted_literal("Ambient Python startup settings are refused"),
            )
        )
    projection = HashTrieMap(dict(projected or {}))
    spec = ChildEnvSpec(ambient=HashTrieMap(dict(ambient)), projected=projection)
    return (
        assert_isolated_env(projection)
        .bind(lambda _: ChildEnvBuilder().build_subscription_env(spec))
        .bind(assert_isolated_env)
    )
