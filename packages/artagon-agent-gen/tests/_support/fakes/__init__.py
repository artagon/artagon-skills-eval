"""Reusable in-memory fakes for artagon_agent_gen Protocol ports."""

from __future__ import annotations

from .env_git import (
    FrozenEnvFake,
    RecordingArtifactEmitterFake,
    RecordingMergeEmitterFake,
    StaticGitFake,
    StubTemplateAdapter,
)
from .filesystem import InMemoryConfinedRoot, InMemoryFilesystemFake

__all__ = [
    "FrozenEnvFake",
    "InMemoryConfinedRoot",
    "InMemoryFilesystemFake",
    "RecordingArtifactEmitterFake",
    "RecordingMergeEmitterFake",
    "StaticGitFake",
    "StubTemplateAdapter",
]
