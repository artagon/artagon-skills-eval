"""Single-source-of-truth immutable HarnessProfile registry across all 15 harnesses."""

from __future__ import annotations

from artagon_agent_gen.domain.collections import PersistentMap, pmap_from
from artagon_agent_gen.domain.errors import DomainError, ExitCode, ReasonCode
from artagon_agent_gen.domain.harnesses._profiles_extended import EXTENDED_PROFILES
from artagon_agent_gen.domain.harnesses._profiles_kimi_orch import KIMI_ORCH_PROFILES
from artagon_agent_gen.domain.harnesses._profiles_portable import PORTABLE_IDE_PROFILES
from artagon_agent_gen.domain.harnesses._profiles_primary import PRIMARY_PROFILES
from artagon_agent_gen.domain.harnesses._profiles_secondary import SECONDARY_PROFILES
from artagon_agent_gen.domain.harnesses.capabilities import ArtifactSurface
from artagon_agent_gen.domain.harnesses.descriptors import (
    HarnessDescriptor,
    describe_harness,
    find_descriptor_inconsistencies,
)
from artagon_agent_gen.domain.harnesses.ids import HarnessId, parse_harness_id
from artagon_agent_gen.domain.harnesses.profile import HarnessProfile


def _build_registry() -> PersistentMap[HarnessId, HarnessProfile]:
    all_profiles = (
        *PRIMARY_PROFILES,
        *SECONDARY_PROFILES,
        *KIMI_ORCH_PROFILES,
        *EXTENDED_PROFILES,
        *PORTABLE_IDE_PROFILES,
    )
    by_id: dict[HarnessId, HarnessProfile] = {}
    for profile in all_profiles:
        if profile.harness_id in by_id:
            raise RuntimeError(f"Duplicate HarnessProfile registration: {profile.harness_id}")
        by_id[profile.harness_id] = profile
    missing = set(HarnessId) - set(by_id)
    if missing:
        raise RuntimeError(f"Incomplete HARNESS_REGISTRY missing: {sorted(missing)}")
    ordered = sorted(by_id.items(), key=lambda kv: kv[0].value)
    return pmap_from(ordered)


HARNESS_REGISTRY: PersistentMap[HarnessId, HarnessProfile] = _build_registry()


def get_harness_profile(harness_id: HarnessId | str) -> HarnessProfile:
    """Return the immutable HarnessProfile for a canonical HarnessId or CLI alias."""
    try:
        resolved = parse_harness_id(harness_id)
    except ValueError as exc:
        raise DomainError(
            "Unknown harness target",
            exit_code=ExitCode.VALIDATION,
            reason_code=ReasonCode.UNKNOWN_TARGET,
        ) from exc
    return HARNESS_REGISTRY[resolved]


def list_all_harnesses() -> tuple[HarnessProfile, ...]:
    """Return all 15 HarnessProfile entries sorted canonically by harness_id."""
    return tuple(
        HARNESS_REGISTRY[hid] for hid in sorted(HARNESS_REGISTRY, key=lambda item: item.value)
    )


def list_harnesses_by_surface(surface: ArtifactSurface) -> tuple[HarnessProfile, ...]:
    """Return all HarnessProfile entries natively supporting the given artifact surface."""
    return tuple(profile for profile in list_all_harnesses() if profile.supports_surface(surface))


def list_harness_descriptors() -> tuple[HarnessDescriptor, ...]:
    """Return the derived descriptor for every registered harness in canonical order."""
    return tuple(describe_harness(profile) for profile in list_all_harnesses())


def assert_all_descriptors_consistent() -> None:
    """Fail closed when id tables and HarnessProfile descriptors disagree."""
    problems = find_descriptor_inconsistencies(list_all_harnesses())
    if problems:
        raise DomainError(
            "Harness descriptors are inconsistent",
            exit_code=ExitCode.VALIDATION,
            reason_code=ReasonCode.VALIDATION_FAILED,
            details={"problems": problems},
        )


__all__ = [
    "HARNESS_REGISTRY",
    "assert_all_descriptors_consistent",
    "get_harness_profile",
    "list_all_harnesses",
    "list_harness_descriptors",
    "list_harnesses_by_surface",
]
