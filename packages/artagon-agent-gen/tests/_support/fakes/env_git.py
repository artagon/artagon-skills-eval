"""In-memory fakes for EnvPort, GitPort, TemplatePort, and emitter Protocols."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

from artagon_agent_gen.domain.errors import DomainError, ExitCode, ReasonCode
from artagon_agent_gen.domain.primitives import EnvVarName, OsPlatform, SafeRelPath
from artagon_agent_gen.ports.emitter import (
    EmissionResult,
    GeneratedArtifact,
    PermissionView,
    PlannedMergeOp,
)
from artagon_agent_gen.ports.filesystem import ExistingFileSnapshot
from artagon_agent_gen.ports.templates import TemplatePort

_PLACEHOLDER_RE = re.compile(r"\{\{\s*([A-Za-z_][A-Za-z0-9_]*)\s*\}\}")


@dataclass(frozen=True, slots=True, kw_only=True)
class FrozenEnvFake:
    """Deterministic in-memory EnvPort fake."""

    values: Mapping[str, str] = field(default_factory=dict)
    home: Path = Path("/virtual/home")
    os_platform: OsPlatform = "linux"

    def get(self, name: EnvVarName) -> str | None:
        return self.values.get(str(name))

    def home_dir(self) -> Path:
        return self.home

    def platform(self) -> OsPlatform:
        return self.os_platform


@dataclass(frozen=True, slots=True, kw_only=True)
class StaticGitFake:
    """Deterministic in-memory GitPort fake."""

    worktree_roots: frozenset[Path] = field(default_factory=frozenset)
    tracked_by_root: Mapping[Path, tuple[SafeRelPath, ...]] = field(default_factory=dict)

    def is_git_worktree(self, root: Path) -> bool:
        return root in self.worktree_roots

    def list_tracked_files(self, root: Path) -> tuple[SafeRelPath, ...]:
        return self.tracked_by_root.get(root, ())


@dataclass(frozen=True, slots=True, kw_only=True)
class StubTemplateAdapter:
    """Strict minimal TemplatePort stub substituting ``{{ var }}`` placeholders."""

    def render(self, template: str, variables: Mapping[str, str]) -> str:
        def _replace(match: re.Match[str]) -> str:
            key = match.group(1)
            if key not in variables:
                raise DomainError(
                    "Undefined template variable",
                    exit_code=ExitCode.VALIDATION,
                    reason_code=ReasonCode.TEMPLATE_RENDER_ERROR,
                )
            return variables[key]

        return _PLACEHOLDER_RE.sub(_replace, template)


@dataclass
class RecordingArtifactEmitterFake[SpecT, MetaT]:
    """Recording ArtifactEmitter fake for unit tests."""

    _harness: str
    _surface: str
    default_meta: MetaT
    artifacts: tuple[GeneratedArtifact, ...] = ()
    calls: list[tuple[SpecT, MetaT]] = field(default_factory=list)

    @property
    def harness(self) -> str:
        return self._harness

    @property
    def surface(self) -> str:
        return self._surface

    def extract_meta(self, spec: SpecT) -> MetaT:
        _ = spec
        return self.default_meta

    def emit(
        self,
        spec: SpecT,
        meta: MetaT,
        *,
        templates: TemplatePort,
    ) -> EmissionResult:
        _ = templates
        self.calls.append((spec, meta))
        return EmissionResult(artifacts=self.artifacts)


@dataclass
class RecordingMergeEmitterFake[SpecT]:
    """Recording ConfigMergeEmitter fake for unit tests."""

    _harness: str
    _surface: str
    ops: tuple[PlannedMergeOp, ...] = ()
    calls: list[tuple[SpecT, tuple[SafeRelPath, ...], PermissionView]] = field(default_factory=list)

    @property
    def harness(self) -> str:
        return self._harness

    @property
    def surface(self) -> str:
        return self._surface

    def plan(
        self,
        spec: SpecT,
        snapshots: Mapping[SafeRelPath, ExistingFileSnapshot],
        permissions: PermissionView,
    ) -> tuple[PlannedMergeOp, ...]:
        self.calls.append((spec, tuple(sorted(snapshots.keys())), permissions))
        return self.ops


__all__ = [
    "FrozenEnvFake",
    "RecordingArtifactEmitterFake",
    "RecordingMergeEmitterFake",
    "StaticGitFake",
    "StubTemplateAdapter",
]
