"""Hypothesis profile registration and selection for artagon-agent-gen tests."""

from __future__ import annotations

import os
from collections.abc import Mapping
from typing import Final

from hypothesis import settings

PROFILE_DEV: Final[str] = "dev"
PROFILE_CI: Final[str] = "ci"
PROFILE_NIGHTLY: Final[str] = "nightly"

REGISTERED_PROFILES: Final[frozenset[str]] = frozenset(
    {
        PROFILE_DEV,
        PROFILE_CI,
        PROFILE_NIGHTLY,
    }
)
_CI_TRUTHY: Final[frozenset[str]] = frozenset({"1", "true", "yes"})


def register_hypothesis_profiles() -> None:
    """Register dev, ci, and nightly Hypothesis profiles with deadline=None."""
    settings.register_profile(
        PROFILE_DEV,
        max_examples=50,
        deadline=None,
    )
    settings.register_profile(
        PROFILE_CI,
        derandomize=True,
        max_examples=100,
        stateful_step_count=15,
        deadline=None,
    )
    settings.register_profile(
        PROFILE_NIGHTLY,
        max_examples=200,
        stateful_step_count=50,
        deadline=None,
    )


def resolve_hypothesis_profile(environ: Mapping[str, str] | None = None) -> str:
    """Resolve active profile from HYPOTHESIS_PROFILE, falling back to ci when CI is truthy else dev."""
    env = os.environ if environ is None else environ
    configured = env.get("HYPOTHESIS_PROFILE", "").strip()
    if configured:
        return configured
    if env.get("CI", "").strip().lower() in _CI_TRUTHY:
        return PROFILE_CI
    return PROFILE_DEV


def load_hypothesis_profile(
    profile: str | None = None,
    *,
    environ: Mapping[str, str] | None = None,
) -> str:
    """Register profiles and load either the explicit profile or the env-resolved default."""
    register_hypothesis_profiles()
    chosen = (
        profile.strip()
        if profile is not None and profile.strip()
        else resolve_hypothesis_profile(environ)
    )
    settings.load_profile(chosen)
    return chosen


register_hypothesis_profiles()
