"""Immutable PlannedFile and ConfigPlan enforcing APFS/NFC physical path uniqueness."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

from artagon_agent_gen.domain.config.scope import WriteDestination
from artagon_agent_gen.domain.config.strategy import MergeStrategy
from artagon_agent_gen.domain.errors import DomainError, ExitCode, ReasonCode
from artagon_agent_gen.shims.paths import check_no_control_or_surrogate


@dataclass(frozen=True, slots=True, kw_only=True)
class PlannedFile:
    """Single physical file plan supporting ordered co-targeted merge operations."""

    destination: WriteDestination
    operations: tuple[MergeStrategy, ...]
    content: str
    preview_content: str
    is_secret_bearing: bool = False

    def __post_init__(self) -> None:
        if not self.operations:
            raise DomainError(
                "PlannedFile requires at least one merge operation",
                exit_code=ExitCode.VALIDATION,
                reason_code=ReasonCode.VALIDATION_FAILED,
            )
        try:
            check_no_control_or_surrogate(self.content, allow_lf_tab=True)
            check_no_control_or_surrogate(self.preview_content, allow_lf_tab=True)
        except ValueError as exc:
            raise DomainError(
                "PlannedFile content must be LF-only without control characters",
                exit_code=ExitCode.VALIDATION,
                reason_code=ReasonCode.VALIDATION_FAILED,
            ) from exc

    @property
    def physical_key(self) -> tuple[int, int, str]:
        """Return canonical APFS/NFC collision key for this file's pinned destination."""
        return self.destination.physical_key()


@dataclass(frozen=True, slots=True, kw_only=True)
class ConfigPlan:
    """Validated multi-file write plan forbidding physical path collisions across roots."""

    files: tuple[PlannedFile, ...] = ()
    warnings: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        seen: set[tuple[int, int, str]] = set()
        for planned in self.files:
            key = planned.physical_key
            if key in seen:
                raise DomainError(
                    "Physical path collision detected in ConfigPlan",
                    exit_code=ExitCode.PATH_SAFETY,
                    reason_code=ReasonCode.PATH_COLLISION,
                )
            seen.add(key)

    @property
    def has_secret_bearing_files(self) -> bool:
        """Return True when any planned file carries secret-bearing configuration."""
        return any(item.is_secret_bearing for item in self.files)

    @classmethod
    def from_files(
        cls,
        files: Iterable[PlannedFile],
        *,
        warnings: tuple[str, ...] = (),
    ) -> ConfigPlan:
        """Build a ConfigPlan with files ordered deterministically by physical key."""
        collected = tuple(files)
        # Validate collisions before sorting to fail deterministically on duplicates.
        _ = cls(files=collected, warnings=warnings)
        ordered = tuple(sorted(collected, key=lambda item: item.physical_key))
        return cls(files=ordered, warnings=warnings)


__all__ = [
    "ConfigPlan",
    "PlannedFile",
]
