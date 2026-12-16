"""Lazy DSPy/GEPA SDK boundary and the typed SKILL.md prompt-program adapter."""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from importlib import import_module, metadata
from types import MappingProxyType, ModuleType
from typing import Final, Literal, Protocol, Self, runtime_checkable

from expression import Error, Ok
from packaging.specifiers import SpecifierSet
from packaging.version import InvalidVersion, Version
from pydantic import Field, model_validator

from artagon_eval_core.domain.errors import (
    AdapterUnavailableError,
    EvalError,
    EvalResult,
    IsolationTamperError,
    SchemaUsageError,
)
from artagon_eval_core.domain.primitives import (
    NonEmptyStr,
    RelativeRepoPath,
    UnitFloat,
    static_redacted_literal,
)
from artagon_eval_core.domain.types import FrozenModel, PersistentMap
from artagon_eval_core.plugins.contracts import QuarantinedTaskItem
from artagon_eval_dspy.frontmatter import parse_frontmatter_mapping
from artagon_eval_dspy.quarantine import QuarantinedDatasetView

__all__ = [
    "INSTALL_EXTRA",
    "MAX_CANDIDATE_BYTES",
    "SDK_SPECIFIERS",
    "CandidateEvaluator",
    "CandidateProposer",
    "CandidateScores",
    "PromptProgram",
    "SdkHandles",
    "SdkName",
    "SkillDocument",
    "parse_skill_md",
    "require_sdks",
    "validate_candidate",
]

type SdkName = Literal["dspy", "gepa"]

INSTALL_EXTRA: Final[str] = "dspy"
MAX_CANDIDATE_BYTES: Final[int] = 64 * 1024
SDK_SPECIFIERS: Final[Mapping[SdkName, str]] = MappingProxyType(
    {"dspy": ">=3.5.0,<3.6", "gepa": ">=0.1.4,<0.2"}
)
_SDK_BOUNDS: Final[Mapping[SdkName, SpecifierSet]] = MappingProxyType(
    {name: SpecifierSet(spec) for name, spec in SDK_SPECIFIERS.items()}
)
_FRONTMATTER_RE: Final[re.Pattern[str]] = re.compile(
    r"\A---\n(?P<front>.*?)\n---\n(?P<body>.*)\Z", re.DOTALL
)


@runtime_checkable
class _CacheConfigurable(Protocol):
    def configure_cache(self, *, enable_disk_cache: bool, enable_memory_cache: bool) -> None: ...


def _unavailable(adapter_name: str, reason_code: str) -> EvalError:
    return AdapterUnavailableError(
        reason_code=reason_code,
        message=static_redacted_literal(
            "Optional DSPy/GEPA SDK is unavailable; install the 'dspy' extra"
        ),
        adapter_name=adapter_name,
        install_extra=INSTALL_EXTRA,
    )


def _in_range(raw: str, bounds: SpecifierSet) -> bool:
    try:
        version = Version(raw)
    except InvalidVersion:
        return False
    return bounds.contains(version, prereleases=False)


@dataclass(frozen=True, slots=True)
class SdkHandles:
    """Proof that the requested optional SDK modules imported at supported versions."""

    names: tuple[SdkName, ...]
    modules: tuple[ModuleType, ...]


def require_sdks(
    names: tuple[SdkName, ...],
    *,
    adapter_name: str,
    importer: Callable[[str], ModuleType] = import_module,
    version_of: Callable[[str], str] = metadata.version,
) -> EvalResult[SdkHandles]:
    """Import SDKs only on an explicit live call; missing or unsupported -> exit 69."""
    modules: tuple[ModuleType, ...] = ()
    for name in names:
        try:
            module = importer(name)
            sdk_module: ModuleType = module
            version = version_of(name)
        except (ImportError, metadata.PackageNotFoundError):
            return Error(_unavailable(adapter_name, "optional_sdk_missing"))
        except (RuntimeError, OSError):
            return Error(_unavailable(adapter_name, "optional_sdk_initialization_failed"))
        if name == "dspy":
            if not isinstance(module, _CacheConfigurable):
                return Error(_unavailable(adapter_name, "optional_sdk_cache_api_unsupported"))
            try:
                module.configure_cache(enable_disk_cache=False, enable_memory_cache=False)
            except (RuntimeError, OSError):
                return Error(_unavailable(adapter_name, "optional_sdk_initialization_failed"))
        if not _in_range(version, _SDK_BOUNDS[name]):
            return Error(_unavailable(adapter_name, "optional_sdk_version_unsupported"))
        modules = (*modules, sdk_module)
    return Ok(SdkHandles(names=names, modules=modules))


class SkillDocument(FrozenModel):
    """A `SKILL.md` split into raw frontmatter text and body; `render()` is byte-faithful."""

    frontmatter: str
    body: str

    @model_validator(mode="after")
    def _require_utf8_encodable(self) -> Self:
        try:
            _ = self.frontmatter.encode("utf-8")
            _ = self.body.encode("utf-8")
        except UnicodeEncodeError as exc:
            msg = "SkillDocument fields must be valid UTF-8"
            raise ValueError(msg) from exc
        return self

    def render(self) -> str:
        return f"---\n{self.frontmatter}\n---\n{self.body}"

    def field_names(self) -> frozenset[str]:
        mapping = parse_frontmatter_mapping(self.frontmatter)
        return frozenset(mapping) if mapping is not None else frozenset()

    def name(self) -> str:
        mapping = parse_frontmatter_mapping(self.frontmatter)
        value = mapping.get("name") if mapping is not None else None
        return value if isinstance(value, str) else ""


def _schema_error(reason_code: str) -> EvalError:
    return SchemaUsageError(
        reason_code=reason_code,
        message=static_redacted_literal("Skill candidate failed integrity validation"),
    )


def parse_skill_md(text: str, *, max_bytes: int = MAX_CANDIDATE_BYTES) -> EvalResult[SkillDocument]:
    """Reject NUL bytes, invalid UTF-8 surrogates, oversize text, and missing frontmatter."""
    if "\0" in text:
        return Error(
            IsolationTamperError(
                reason_code="candidate_contains_nul",
                message=static_redacted_literal("Skill candidate contains a NUL byte"),
            )
        )
    try:
        encoded = text.encode("utf-8")
    except UnicodeEncodeError:
        return Error(_schema_error("candidate_invalid_utf8"))
    if len(encoded) > max_bytes:
        return Error(_schema_error("candidate_oversize"))
    match = _FRONTMATTER_RE.match(text)
    if match is None:
        return Error(_schema_error("skill_frontmatter_missing"))
    doc = SkillDocument(frontmatter=match.group("front"), body=match.group("body"))
    if not doc.field_names() or not doc.name() or not doc.body.strip():
        return Error(_schema_error("skill_frontmatter_incomplete"))
    return Ok(doc)


def validate_candidate(seed: SkillDocument, text: str) -> EvalResult[SkillDocument]:
    """A candidate keeps the seed's frontmatter `name` and field set; only content may change."""

    def same_identity(doc: SkillDocument) -> EvalResult[SkillDocument]:
        if doc.name() != seed.name() or doc.field_names() != seed.field_names():
            return Error(_schema_error("frontmatter_integrity_violation"))
        return Ok(doc)

    return parse_skill_md(text).bind(same_identity)


class CandidateScores(FrozenModel):
    """Maximize-oriented unit objective scores plus the train tasks that did not fully pass."""

    scores: PersistentMap[str, UnitFloat]
    failed_train_ids: tuple[str, ...] = ()


_TASK_PREAMBLE: Final[str] = (
    "Follow the skill below to answer the task. Reply with the final answer text only."
)
_REFLECT_PREAMBLE: Final[str] = (
    "You improve an Agent Skill. Return one complete revised SKILL.md and nothing else. "
    "Keep the YAML frontmatter field names and the `name` value unchanged. "
    "Do not add secrets, credentials, URLs to private systems, or tool instructions."
)


class PromptProgram(FrozenModel):
    """Prompt program over one seed `SKILL.md`; it never writes the source skill."""

    seed: SkillDocument
    skill_md_rel: RelativeRepoPath
    variant_hints: tuple[NonEmptyStr, ...] = Field(
        default=("clarify triggers and outputs", "tighten procedure steps"), min_length=1
    )

    def task_prompt(self, candidate: SkillDocument, task: QuarantinedTaskItem) -> str:
        return (
            f"{_TASK_PREAMBLE}\n\n<skill>\n{candidate.render()}\n</skill>\n\n"
            f"<task>\n{task.prompt}\n</task>\n"
        )

    def reflection_prompt(
        self, view: QuarantinedDatasetView, scores: CandidateScores, variant: int
    ) -> str:
        """Reflect on train failures only; validation tasks stay a selection-only signal."""
        failed = frozenset(scores.failed_train_ids)
        rows = "\n".join(
            f"- task: {t.prompt}\n  expected: {t.expected_output}\n"
            f"  expectations: {'; '.join(t.expectations)}"
            for t in view.train
            if t.task_id in failed or not failed
        )
        hint = self.variant_hints[variant % len(self.variant_hints)]
        return (
            f"{_REFLECT_PREAMBLE}\nFocus: {hint}.\n\n<skill>\n{self.seed.render()}\n</skill>\n\n"
            f"<train_feedback>\n{rows}\n</train_feedback>\n"
        )


class CandidateEvaluator(Protocol):
    """Scores one candidate on train/val tasks only; holdout tasks are not reachable."""

    def evaluate(
        self, program: PromptProgram, candidate: SkillDocument, view: QuarantinedDatasetView
    ) -> EvalResult[CandidateScores]: ...


class CandidateProposer(Protocol):
    """Proposes raw candidate `SKILL.md` texts; the runner validates every proposal."""

    def propose(
        self, program: PromptProgram, view: QuarantinedDatasetView, seed_scores: CandidateScores
    ) -> EvalResult[tuple[str, ...]]: ...
