"""Evaluate private candidate trials against a common validation baseline."""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from types import ModuleType
from typing import Protocol, runtime_checkable

import yaml
from expression import Error, Ok

from artagon_eval_core.domain.errors import EvalResult, SplitDataError
from artagon_eval_core.domain.primitives import static_redacted_literal
from artagon_eval_core.plugins.contracts import (
    AdapterRuntimeDeps,
    OptimizerRequest,
    QuarantinedTaskItem,
)
from artagon_eval_core.shell.transcript.common import is_object
from artagon_eval_evoskill._common import tamper
from artagon_eval_evoskill.solver import TrialSolver

_LIMIT = 1_048_576
_HEADER = re.compile(r"\A---\r?\n.+?^---(?:\r?\n|\Z)", re.DOTALL | re.MULTILINE)


class _Task(Protocol):
    @property
    def instruction(self) -> str: ...


@runtime_checkable
class _PluginAPI(Protocol):
    @property
    def API_VERSION(self) -> int: ...

    def Task(
        self,
        *,
        id: str,
        category: str,
        instruction: str,
        inputs: tuple[Path, ...],
        answer_files: tuple[Path, ...],
        grading: Mapping[str, str],
        split: str,
    ) -> _Task: ...


@dataclass(frozen=True, slots=True)
class Task:
    prompt: str
    expected: str
    expectations: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class Cases:
    train: tuple[Task, ...]
    val: tuple[Task, ...]


def _case(api: _PluginAPI, item: QuarantinedTaskItem) -> Task:
    task = api.Task(
        id=item.task_id,
        category="skill",
        instruction=item.prompt,
        inputs=(),
        answer_files=(),
        grading={},
        split="validation" if item.split == "val" else "train",
    )
    return Task(task.instruction, item.expected_output, item.expectations)


def _convert(api: _PluginAPI, items: tuple[QuarantinedTaskItem, ...]) -> tuple[Task, ...]:
    return tuple(_case(api, t) for t in items)


def _keys(items: tuple[QuarantinedTaskItem, ...]) -> frozenset[tuple[str, str]]:
    return frozenset(("id", t.task_id) for t in items) | frozenset(
        ("digest", t.content_sha256) for t in items
    )


def _labels(items: tuple[QuarantinedTaskItem, ...], label: str) -> bool:
    return all(t.split == label for t in items)


def prepare_cases(api: ModuleType, request: OptimizerRequest) -> EvalResult[Cases]:
    if not isinstance(api, _PluginAPI) or api.API_VERSION != 3:
        return Error(tamper("evoskill_api_incompatible"))
    train, val = request.corpus.train_tasks, request.corpus.val_tasks
    if not (
        _labels(train, "train") and _labels(val, "val") and _keys(train).isdisjoint(_keys(val))
    ):
        return Error(
            SplitDataError(
                reason_code="invalid_evoskill_split",
                message=static_redacted_literal(
                    "Optimizer partitions overlap or have invalid labels"
                ),
            )
        )
    try:
        return Ok(Cases(_convert(api, train), _convert(api, val)))
    except (AttributeError, TypeError, ValueError):
        return Error(tamper("evoskill_task_incompatible"))


def _parse_header(text: str, decode: Callable[[str], object] = yaml.safe_load) -> object:
    return decode(text)


def validate_seed(seed: str, skill_id: str) -> EvalResult[str]:
    header = _HEADER.match(seed)
    if header is None:
        return Error(tamper("invalid_seed_header"))
    try:
        node = _parse_header("\n".join(header.group().splitlines()[1:-1]))
    except (yaml.YAMLError, RecursionError):
        return Error(tamper("invalid_seed_yaml"))
    if not is_object(node) or node.get("name") != skill_id:
        return Error(tamper("invalid_seed_identity"))
    return check_text(seed, seed)


def check_text(seed: str, proposed: str) -> EvalResult[str]:
    if "\0" in proposed or len(proposed.encode("utf-8")) > _LIMIT:
        return Error(tamper("invalid_candidate_text"))
    header = _HEADER.match(seed)
    if header is None or not proposed.startswith(header.group()):
        return Error(tamper("candidate_frontmatter_changed"))
    if not proposed[header.end() :].strip():
        return Error(tamper("candidate_body_empty"))
    return Ok(proposed)


@dataclass(frozen=True, slots=True)
class Evolution:
    solver: TrialSolver
    deps: AdapterRuntimeDeps
    tool_mode: bool

    def _candidate(self, ws: Path, seed: str, reply: str) -> EvalResult[str]:
        fs = self.deps.fs
        path = fs.resolve_contained(ws, "SKILL.md")
        if isinstance(path, Error):
            return Error(path.error)
        if not self.tool_mode:
            checked = check_text(seed, reply).bind(
                lambda text: fs.atomic_write_0600(path.ok, text.encode("utf-8"))
            )
            if isinstance(checked, Error):
                return Error(checked.error)

        def validate(text: str) -> EvalResult[str]:
            if self.deps.scrubber.scrub(text) != text:
                return Error(tamper("candidate_contains_sensitive_data"))
            return check_text(seed, text)

        return fs.read_regular_utf8(path.ok, max_bytes=_LIMIT).bind(validate)

    def trial(self, seed: str, prompt: str, *, edit: bool) -> EvalResult[str]:
        try:
            with TemporaryDirectory(prefix="evoskill-") as private:
                ws = Path(private).resolve(strict=True)
                staged = self.deps.fs.atomic_write_0600(ws / "SKILL.md", seed.encode("utf-8"))
                if isinstance(staged, Error):
                    return Error(staged.error)
                result = self.solver.solve(prompt, ws, edit=edit)
                if isinstance(result, Error):
                    return Error(result.error)
                if edit:
                    return self._candidate(ws, seed, result.ok)
                return Ok(str(result.ok))
        except (OSError, UnicodeError):
            return Error(tamper("evoskill_workspace_failed"))

    def attempt(self, seed: str, task: Task) -> EvalResult[str]:
        return self.trial(seed, f"Apply this skill:\n{seed}\n\nTask:\n{task.prompt}", edit=False)

    def score(self, seed: str, cases: tuple[Task, ...]) -> EvalResult[int]:
        score = 0
        for task in cases:
            answer = self.attempt(seed, task)
            if isinstance(answer, Error):
                return Error(answer.error)
            score += int(answer.ok.strip() == task.expected.strip())
        return Ok(score)

    def propose(self, seed: str, task: Task) -> EvalResult[str]:
        action = (
            "Edit only SKILL.md in this directory."
            if self.tool_mode
            else "Return the complete revised SKILL.md as plain text."
        )

        def revise(rollout: str) -> EvalResult[str]:
            prompt = (
                f"{action} Preserve the frontmatter exactly.\nSkill:\n{seed}\n"
                f"Training task:\n{task.prompt}\nExpected:\n{task.expected}\n"
                f"Criteria:\n{chr(10).join(task.expectations)}\nObserved:\n{rollout}"
            )
            return self.trial(seed, prompt, edit=True)

        return self.attempt(seed, task).bind(revise)

    def search(self, seed: str, cases: Cases) -> EvalResult[str]:
        baseline = self.score(seed, cases.val)
        if isinstance(baseline, Error):
            return Error(baseline.error)
        best, best_score = seed, baseline.ok
        for task in cases.train:
            proposal = self.propose(seed, task)
            if isinstance(proposal, Error):
                return Error(proposal.error)
            if proposal.ok == seed:
                continue
            score = self.score(proposal.ok, cases.val)
            if isinstance(score, Error):
                return Error(score.error)
            if score.ok > best_score:
                best, best_score = proposal.ok, score.ok
        return Ok(best)
