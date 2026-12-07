"""The four canonical SkillSpec Phase-1 operators and candidate validation (pure, zero I/O)."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Final

from expression import NOTHING, Ok, Option, Some

from artagon_eval_core.domain.errors import EvalResult
from artagon_eval_core.domain.model_spec import is_model_sentinel
from artagon_eval_core.domain.primitives import ModelId, NonNegInt
from artagon_eval_core.runtime.curation import CurationBatch
from artagon_eval_core.runtime.proposer import ProposalRequest, ProposerPort
from artagon_eval_skillspec.phase1_models import IntentStatus, MutationRequest, Phase1Intent

_GUIDANCE: Final[Mapping[Phase1Intent, tuple[str, str]]] = MappingProxyType(
    {
        "clarify_triggers": (
            "State the exact user requests and file types that activate this skill.",
            "State the adjacent requests that must not activate this skill.",
        ),
        "tighten_boundaries": (
            "List the files, tools, and network hosts that this skill may touch.",
            "Refuse every action outside that list and report the refusal.",
        ),
        "ground_procedures": (
            "Give each step one concrete command or one observable check.",
            "Record the evidence that proves each step completed.",
        ),
        "harden_edge_cases": (
            "Name the empty, malformed, and oversized inputs and the response to each.",
            "Stop and report when a precondition fails. Do not guess.",
        ),
    }
)


def intent_words(intent: Phase1Intent) -> str:
    return intent.replace("_", " ")


def intent_heading(intent: Phase1Intent) -> str:
    return f"## {intent_words(intent).title()}"


def append_intent_section(seed_skill_md: str, intent: Phase1Intent, body: str) -> str:
    """Append one operator section. The seed text before it stays byte-identical."""
    return f"{seed_skill_md.rstrip()}\n\n{intent_heading(intent)}\n\n{body.strip()}\n"


def apply_default_operator(seed_skill_md: str, intent: Phase1Intent) -> str:
    """Apply one deterministic operator. A seed that already has the section is unchanged."""
    if intent_heading(intent) in seed_skill_md.splitlines():
        return seed_skill_md
    bullets = "\n".join(f"- {line}" for line in _GUIDANCE[intent])
    body = f"Enforce {intent_words(intent)} constraints.\n\n{bullets}"
    return append_intent_section(seed_skill_md, intent, body)


def merge_proposal(seed_skill_md: str, intent: Phase1Intent, proposal: str) -> str:
    """Merge proposer text: a frontmatter-led answer replaces the body, else it is appended."""
    if proposal.startswith("---\n"):
        return proposal
    if not proposal.strip():
        return seed_skill_md
    return append_intent_section(seed_skill_md, intent, proposal)


def frontmatter_block(text: str) -> str:
    """Return the leading YAML frontmatter with a normalized closing fence, or an empty string.

    The closing fence may end the text or carry trailing whitespace. Normalizing it keeps the
    block stable when an operator appends a section to a seed that ends at its closing fence.
    """
    lines = text.split("\n")
    if lines[0].rstrip() != "---":
        return ""
    for index in range(1, len(lines)):
        if lines[index].rstrip() == "---":
            return "\n".join(lines[:index]) + "\n---\n"
    return ""


def _fits(candidate: str, max_bytes: int) -> bool:
    try:
        return len(candidate.encode("utf-8")) <= max_bytes
    except UnicodeEncodeError:
        return False


def validate_candidate(seed_skill_md: str, candidate: str, max_bytes: int) -> IntentStatus:
    """Classify a candidate before any launch is spent on it."""
    if candidate == seed_skill_md:
        return "rejected_unchanged"
    if not candidate.strip() or "\0" in candidate or not _fits(candidate, max_bytes):
        return "rejected_invalid"
    if frontmatter_block(candidate) != frontmatter_block(seed_skill_md):
        return "rejected_invalid"
    return "scored"


def normalize_model(model: Option[str]) -> Option[ModelId]:
    """Map `MODEL_SENTINELS` (`''`, `default`, `auto`) to `NOTHING`."""
    match model:
        case Some(value) if not is_model_sentinel(value):
            return Some(value.strip())
        case _:
            return NOTHING


@dataclass(frozen=True, slots=True)
class DeterministicIntentMutator:
    """Offline default mutator. It never launches a CLI and never reads task content."""

    launch_cost: NonNegInt = 0

    def mutate(self, request: MutationRequest) -> EvalResult[str]:
        return Ok(apply_default_operator(request.seed_skill_md, request.intent))


@dataclass(frozen=True, slots=True)
class ProposerIntentMutator:
    """Mutator backed by the core `ProposerPort` and a pre-verified train/val reflection batch."""

    proposer: ProposerPort
    reflection: CurationBatch
    launch_cost: NonNegInt = 1

    def mutate(self, request: MutationRequest) -> EvalResult[str]:
        guidance = " ".join(_GUIDANCE[request.intent])
        instruction = (
            f"Revise the skill to {intent_words(request.intent)}. {guidance}\n"
            "Return only the Markdown body of the new section.\n\n"
            f"Current SKILL.md:\n\n{request.seed_skill_md}"
        )
        return self.proposer.propose(
            ProposalRequest(instruction=instruction, reflection=self.reflection)
        ).map(
            lambda result: merge_proposal(request.seed_skill_md, request.intent, result.candidate)
        )
