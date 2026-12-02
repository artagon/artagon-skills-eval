"""Blind-judge prompt assembly and judge score parsing.

Every subject text passes the secret scrubber, then `domain.judge_policy` blinding, then the
leak canary. The assembled prompt is checked by the canary once more before it may be sent.
Candidates are shown under opaque `CAND_<hex>` codes; real ids never reach a judge.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Final

from expression import Error, Ok
from rpds import HashTrieMap

from artagon_eval_core.domain.errors import EvalError, EvalResult, VerifierCassetteError
from artagon_eval_core.domain.judge_policy import (
    BlindSanitizationInput,
    build_blind_payload,
    sanitize_for_blind_judge,
    verify_blind_payload_canary,
)
from artagon_eval_core.domain.primitives import (
    RedactedStr,
    Sha256Hex,
    VendorFamily,
    static_redacted_literal,
)
from artagon_eval_core.domain.types import JsonValue
from artagon_eval_core.ports.effects import SecretScrubberPort
from artagon_eval_core.shell.cassette_io import parse_json_text

__all__ = [
    "BlindPrompt",
    "JudgeCandidate",
    "JudgeRequest",
    "blind_code",
    "build_blind_prompt",
    "judge_error",
    "parse_judge_scores",
]

JUDGE_INSTRUCTION: Final[str] = (
    "You are an impartial grader. Score every candidate from 0.0 to 1.0 against the rubric. "
    'Reply with JSON only, in the form {"scores": {"<candidate code>": <number>}}.'
)
_FENCE_RE: Final[re.Pattern[str]] = re.compile(r"```(?:json)?\s*(.*?)```", re.DOTALL)
_TEXT_FIELDS: Final[tuple[str, ...]] = ("result", "text", "content", "response", "message")
_MAX_NESTING: Final[int] = 3


@dataclass(frozen=True, slots=True)
class JudgeCandidate:
    """One subject output and every identifier a blind judge must not see."""

    candidate_id: str
    vendor_family: VendorFamily
    output_text: str
    model_names: tuple[str, ...] = ()
    workspace_paths: tuple[str, ...] = ()
    trial_root_paths: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class JudgeRequest:
    task_prompt: str
    rubric: str
    candidates: tuple[JudgeCandidate, ...]
    seed: str = "judge"


@dataclass(frozen=True, slots=True)
class BlindPrompt:
    """Canary-verified outbound prompt and the `code -> candidate_id` key kept by the runner."""

    text: RedactedStr
    codes: HashTrieMap[str, str]
    sha256: Sha256Hex


def judge_error(reason_code: str) -> EvalError:
    """Verifier failure (exit 6): the judge panel could not produce a usable verdict."""
    return VerifierCassetteError(
        reason_code=reason_code,
        message=static_redacted_literal("Judge panel could not produce a usable verdict"),
    )


def blind_code(seed: str, candidate_id: str, index: int) -> str:
    """Opaque, deterministic candidate label that carries no arm, model, or vendor name."""
    digest = hashlib.sha256(f"{seed}:{candidate_id}:{index}".encode()).hexdigest()
    return f"CAND_{digest[:8]}"


def _unique[T](items: tuple[T, ...]) -> tuple[T, ...]:
    return tuple(dict.fromkeys(items))


def _hidden(request: JudgeRequest) -> tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...]]:
    """Workspace paths, trial-root paths, and candidate ids across every candidate."""
    workspaces = _unique(tuple(p for c in request.candidates for p in c.workspace_paths))
    roots = _unique(tuple(p for c in request.candidates for p in c.trial_root_paths))
    ids = _unique(tuple(c.candidate_id for c in request.candidates))
    return workspaces, roots, ids


def _context_text(raw: str, request: JudgeRequest, scrubber: SecretScrubberPort) -> str:
    """Task prompt or rubric: scrub secrets, blind paths and ids, keep vendor words."""
    workspaces, roots, ids = _hidden(request)
    return sanitize_for_blind_judge(
        BlindSanitizationInput(
            text=scrubber.scrub(raw),
            workspace_paths=workspaces,
            trial_root_paths=roots,
            candidate_ids=ids,
            vendor_tokens=(),
        )
    )


def _candidate_text(
    candidate: JudgeCandidate,
    request: JudgeRequest,
    baseline: tuple[str, ...],
    scrubber: SecretScrubberPort,
    secret_canaries: tuple[str, ...],
) -> EvalResult[str]:
    workspaces, roots, ids = _hidden(request)
    models = _unique(tuple(m for c in request.candidates for m in c.model_names))
    blinding = BlindSanitizationInput(
        text=scrubber.scrub(candidate.output_text),
        workspace_paths=workspaces,
        trial_root_paths=roots,
        candidate_ids=ids,
        model_names=models,
        baseline_texts=baseline,
    )
    return build_blind_payload(blinding, secret_canaries=secret_canaries).map(lambda p: p.text)


def _verify_prompt(
    prompt: RedactedStr,
    request: JudgeRequest,
    baseline: tuple[str, ...],
    secret_canaries: tuple[str, ...],
) -> EvalResult[None]:
    workspaces, roots, ids = _hidden(request)
    models = _unique(tuple(m for c in request.candidates for m in c.model_names))
    whole = BlindSanitizationInput(
        text=prompt,
        workspace_paths=workspaces,
        trial_root_paths=roots,
        candidate_ids=ids,
        model_names=models,
        baseline_texts=(*baseline, JUDGE_INSTRUCTION),
    )
    return verify_blind_payload_canary(str(prompt), whole, secret_canaries=secret_canaries)


def build_blind_prompt(
    request: JudgeRequest,
    scrubber: SecretScrubberPort,
    *,
    secret_canaries: tuple[str, ...] = (),
) -> EvalResult[BlindPrompt]:
    """Assemble the outbound prompt; any leak fails closed with `IsolationTamperError`."""
    if not request.candidates:
        return Error(judge_error("judge_no_candidates"))
    baseline = (
        _context_text(request.task_prompt, request, scrubber),
        _context_text(request.rubric, request, scrubber),
    )
    codes: dict[str, str] = {}
    blinded: dict[str, str] = {}
    for index, candidate in enumerate(request.candidates):
        code = blind_code(request.seed, candidate.candidate_id, index)
        text = _candidate_text(candidate, request, baseline, scrubber, secret_canaries)
        if isinstance(text, Error):
            return Error(text.error)
        codes[code] = candidate.candidate_id
        blinded[code] = text.ok
    document = {
        "instruction": JUDGE_INSTRUCTION,
        "task_prompt": baseline[0],
        "rubric": baseline[1],
        "candidates": blinded,
    }
    prompt = scrubber.scrub(json.dumps(document, sort_keys=True, ensure_ascii=False))
    digest = hashlib.sha256(prompt.encode("utf-8")).hexdigest()
    return _verify_prompt(prompt, request, baseline, secret_canaries).map(
        lambda _: BlindPrompt(text=prompt, codes=HashTrieMap(codes), sha256=digest)
    )


def _documents(text: str) -> Iterator[JsonValue]:
    """JSON values found in judge output: the whole text, fenced blocks, then single lines."""
    fenced = tuple(match.group(1) for match in _FENCE_RE.finditer(text))
    lines = tuple(reversed(text.splitlines()))
    for chunk in (text, *fenced, *lines):
        parsed = parse_json_text(chunk.strip()) if chunk.strip() else None
        if isinstance(parsed, Ok):
            yield parsed.ok


def _score_maps(node: JsonValue, depth: int) -> Iterator[HashTrieMap[str, JsonValue]]:
    """Candidate score objects: `node.scores`, `node` itself, or JSON nested in a text field."""
    if isinstance(node, str) and depth < _MAX_NESTING:
        for inner in _documents(node):
            yield from _score_maps(inner, depth + 1)
    if not isinstance(node, HashTrieMap):
        return
    scores = node.get("scores")
    yield scores if isinstance(scores, HashTrieMap) else node
    for name in _TEXT_FIELDS:
        yield from _score_maps(node.get(name), depth + 1)


def _valid_score(value: JsonValue) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value) if math.isfinite(value) and 0.0 <= value <= 1.0 else None


def _read_scores(
    found: HashTrieMap[str, JsonValue], codes: tuple[str, ...]
) -> EvalResult[HashTrieMap[str, float]]:
    scores: dict[str, float] = {}
    for code in codes:
        score = _valid_score(found[code])
        if score is None:
            return Error(judge_error("judge_invalid_score"))
        scores[code] = score
    return Ok(HashTrieMap(scores))


def parse_judge_scores(stdout: str, codes: tuple[str, ...]) -> EvalResult[HashTrieMap[str, float]]:
    """Extract one finite score in `[0, 1]` per candidate code from raw judge output."""
    maps = tuple(found for doc in _documents(stdout) for found in _score_maps(doc, 0))
    if not maps:
        return Error(judge_error("judge_invalid_json_output"))
    complete = next((found for found in maps if all(code in found for code in codes)), None)
    if complete is None:
        return Error(judge_error("judge_missing_candidate_score"))
    return _read_scores(complete, codes)
