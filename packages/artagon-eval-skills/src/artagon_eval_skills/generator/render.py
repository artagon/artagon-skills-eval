"""Pure serialization of normalized cases to Waza YAML and SkillOpt JSON."""

from __future__ import annotations

import json
from typing import Final, Protocol

import yaml

from .models import V2, Case, Rubric, Sources, Trigger
from .rubrics import execution_rubric, plan_rubric

_VERDICT: Final = (
    "Call set_waza_grade_pass when the response meets the expectation. Otherwise call "
    "set_waza_grade_fail and give the reason: what the response omits, contradicts, or "
    "does the opposite of."
)


class _YamlWriter(Protocol):
    def safe_dump(
        self, data: object, *, sort_keys: bool, allow_unicode: bool, width: int
    ) -> str: ...


def _yaml(document: dict[str, object], writer: _YamlWriter = yaml) -> str:
    return writer.safe_dump(document, sort_keys=False, allow_unicode=False, width=100)


def _rubric(case: Case) -> Rubric:
    return plan_rubric() if case.tier == "plan" else execution_rubric()


def _rubric_text(rubric: Rubric) -> str:
    header = f"Evaluation tier: {rubric.tier}; rubric: {rubric.version}; contract: {V2}"
    return "\n".join((header, *rubric.rules))


def _tags(skill: str, case: Case) -> list[str]:
    return [
        skill,
        "behavior",
        f"tier:{case.tier}",
        f"rubric:{_rubric(case).version}",
        f"split:{case.split}",
        f"family:{case.task_family}",
    ]


def _graders(skill: str, case: Case) -> list[dict[str, object]]:
    graders: list[dict[str, object]] = [
        {
            "name": "skill_invoked",
            "type": "skill_invocation",
            "config": {"required_skills": [skill], "mode": "any_order", "allow_extra": True},
        }
    ]
    rubric = _rubric_text(_rubric(case))
    for number, expectation in enumerate(case.expectations, start=1):
        graders.append(
            {
                "name": f"expectation_{number:02d}",
                "type": "prompt",
                "config": {"prompt": f"{rubric}\nExpectation: {expectation}\n\n{_VERDICT}"},
            }
        )
    return graders


def _task(skill: str, case: Case) -> dict[str, object]:
    inputs: dict[str, object] = {"prompt": case.prompt + "\n\n" + _rubric(case).note}
    if case.files:
        inputs["files"] = [
            {"path": item.path}
            if item.content is None
            else {"path": item.path, "content": item.content}
            for item in case.files
        ]
    if case.verifier_cmd is not None:
        inputs["verifier_cmd"] = case.verifier_cmd
    if case.trace_assertions:
        inputs["trace_assertions"] = [
            assertion.model_dump(mode="json", by_alias=True, exclude_none=True)
            for assertion in case.trace_assertions
        ]
    tags = _tags(skill, case)
    if case.critical:
        tags.append("critical:true")
    return {
        "id": case.task_id,
        "name": f"{skill} {case.tier} case {case.id}",
        "description": case.expected_output,
        "tags": tags,
        "inputs": inputs,
        "expected": {"should_trigger": True},
        "graders": _graders(skill, case),
    }


def _suite(skill: str, cases: tuple[Case, ...], *, holdout: bool) -> str:
    suffix = "-holdout" if holdout else ""
    split_label = "Held-out test" if holdout else "Development and selection"
    return _yaml(
        {
            "name": f"{skill}-eval{suffix}",
            "description": f"{split_label} cases for {skill} ({V2}).",
            "skill": skill,
            "schemaVersion": "1.0",
            "version": "1.0",
            "config": {
                "trials_per_task": 3,
                "timeout_seconds": 420,
                "parallel": False,
                "executor": "copilot-sdk",
                "model": "default",
                "inject_skill_body": False,
            },
            "metrics": [
                {
                    "name": "task_completion",
                    "weight": 1.0,
                    "threshold": 0.75,
                    "description": "Share of the graders of a case that pass",
                }
            ],
            "tasks": [f"tasks/{case.task_id}.yaml" for case in cases],
        }
    )


def _skillopt_task(skill: str, plugin: str, case: Case) -> dict[str, object]:
    rubric = _rubric(case)
    return {
        "id": case.task_id,
        "project": plugin,
        "intent": case.prompt,
        "context_excerpt": "",
        "system": rubric.note,
        "attempted_solution": "",
        "outcome": "unknown",
        "reference_kind": "rubric",
        "reference": _rubric_text(rubric) + "\n\n" + "\n".join(f"- {s}" for s in case.expectations),
        "judge": {},
        "tags": _tags(skill, case),
        "source_sessions": [],
        "split": case.split,
        "origin": "real",
        "derived_from": "",
        "skill_hint": skill,
        "task_family": case.task_family,
        "critical": case.critical,
    }


def _skillopt(skill: str, plugin: str, cases: tuple[Case, ...]) -> str:
    document: dict[str, object] = {
        "format": "skillopt_sleep.tasks.v1",
        "generated_by": "artagon_eval_skills.generator",
        "project": plugin,
        "transcript_source": "",
        "n_sessions": 0,
        "target_skill_path": "../SKILL.md",
        "reviewed": True,
        "contract_version": V2,
        "tasks": [
            _skillopt_task(skill, plugin, case) for case in cases if case.split in ("train", "val")
        ],
    }
    return json.dumps(document, indent=2, ensure_ascii=False) + "\n"


def _trigger_suite(skill: str, triggers: tuple[Trigger, ...]) -> str:
    return _yaml(
        {
            "skill": skill,
            "should_trigger_prompts": [
                {"prompt": row.query} for row in triggers if row.should_trigger
            ],
            "should_not_trigger_prompts": [
                {"prompt": row.query} for row in triggers if not row.should_trigger
            ],
        }
    )


def render_suite(skill: str, inputs: Sources) -> dict[str, str]:
    """Return artifact text keyed by skill-relative paths, in canonical source order."""
    files = {f"evals/tasks/{case.task_id}.yaml": _yaml(_task(skill, case)) for case in inputs.cases}
    if inputs.cases:
        files["evals/tasks.skillopt.json"] = _skillopt(skill, inputs.plugin_name, inputs.cases)
        files.update(_case_suites(skill, inputs.cases))
    if inputs.triggers:
        files.update(_trigger_suites(skill, inputs.triggers))
    return files


def _case_suites(skill: str, cases: tuple[Case, ...]) -> dict[str, str]:
    dev = tuple(case for case in cases if case.split != "test")
    holdout = tuple(case for case in cases if case.split == "test")
    files = {} if not dev else {"evals/eval.yaml": _suite(skill, dev, holdout=False)}
    if holdout:
        files["evals/eval.holdout.yaml"] = _suite(skill, holdout, holdout=True)
    return files


def _trigger_suites(skill: str, rows: tuple[Trigger, ...]) -> dict[str, str]:
    dev = tuple(row for row in rows if row.split != "test")
    files = {} if not dev else {"evals/trigger_tests.yaml": _trigger_suite(skill, dev)}
    holdout = tuple(row for row in rows if row.split == "test")
    if holdout:
        files["evals/trigger_tests.holdout.yaml"] = _trigger_suite(skill, holdout)
    return files
