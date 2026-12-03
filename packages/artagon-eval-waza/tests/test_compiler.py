"""Compiler: suite/task parsing, grader trust gating, split hygiene, and model sentinels."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from expression import NOTHING, Error, Ok, Some

from artagon_eval_core.domain.errors import (
    EvalError,
    IsolationTamperError,
    SchemaUsageError,
    SplitDataError,
)
from artagon_eval_waza.compiler import CompiledWazaSuite, compile_waza_suite, plan_benchmark

if TYPE_CHECKING:
    from conftest import WazaEnv

SUITE = "name: demo\nconfig:\n  trials_per_task: 2\n  model: {model}\ntasks:\n  - tasks/a.yaml\n"


def _task(task_id: str = "a", extra: str = "") -> str:
    return f'id: {task_id}\ninputs:\n  prompt: "do {task_id}"\n{extra}'


def _compile(env: WazaEnv, *, trust: bool = False) -> CompiledWazaSuite:
    result = compile_waza_suite(env.ports.fs, env.REPO, env.EVAL_REL, trust_suite_code=trust)
    assert isinstance(result, Ok), result
    return result.ok


def _compile_error(env: WazaEnv, *, trust: bool = False) -> EvalError:
    result = compile_waza_suite(env.ports.fs, env.REPO, env.EVAL_REL, trust_suite_code=trust)
    assert isinstance(result, Error), result
    return result.error


def test_compiles_golden_fixture(waza_env: WazaEnv) -> None:
    suite = _compile(waza_env)
    assert suite.name == "sample-skill-eval"
    assert suite.skill == Some("sample-skill")
    assert suite.config.model == Some("claude-sonnet-4")
    assert suite.config.timeout_seconds == 60
    (task,) = suite.tasks
    assert task.task_id == "task-01"
    assert task.display_name == "Verify deterministic output format"
    assert task.split == NOTHING
    assert tuple(g.kind for g in task.graders) == ("regex", "file")
    assert tuple(f.path for f in task.input_files) == ("notes.txt",)
    assert task.source_rel == "evals/sample/tasks/task-01.yaml"
    assert suite.executes_suite_code is False


def test_golden_fixture_requires_allow_unsplit_v1(waza_env: WazaEnv) -> None:
    suite = _compile(waza_env)
    strict = plan_benchmark(suite, allow_unsplit_v1=False, request_model=NOTHING)
    assert isinstance(strict, Error)
    assert isinstance(strict.error, SplitDataError)
    assert strict.error.reason_code == "invalid_task_split"
    assert int(strict.error.exit_code) == 65
    legacy = plan_benchmark(suite, allow_unsplit_v1=True, request_model=NOTHING)
    assert isinstance(legacy, Ok)
    assert legacy.ok.unsplit_task_count == 1
    assert legacy.ok.splits_executed == ()


@pytest.mark.parametrize(
    ("extra", "expected"),
    [
        ("split: validation\n", "val"),
        ("split: Holdout\n", "test"),
        ("split: development\n", "train"),
        ("tags: [smoke, 'split:selection']\n", "val"),
        ("split: train\ntags: ['split:train']\n", "train"),
    ],
)
def test_split_aliases_normalize(empty_env: WazaEnv, extra: str, expected: str) -> None:
    empty_env.put_eval(SUITE.format(model="auto"), {"tasks/a.yaml": _task(extra=extra)})
    assert _compile(empty_env).tasks[0].split == Some(expected)


@pytest.mark.parametrize(
    "extra",
    [
        "split: bogus\n",
        "split: 3\n",
        "split: train\ntags: ['split:val']\n",
        "tags: ['split:train', 'split:val']\n",
        "tags: [1]\n",
    ],
)
def test_invalid_split_labels_fail_closed(empty_env: WazaEnv, extra: str) -> None:
    empty_env.put_eval(SUITE.format(model="auto"), {"tasks/a.yaml": _task(extra=extra)})
    error = _compile_error(empty_env)
    assert isinstance(error, SplitDataError)
    assert error.reason_code == "invalid_task_split"


def test_holdout_task_is_quarantined_from_benchmarks(empty_env: WazaEnv) -> None:
    empty_env.put_eval(SUITE.format(model="auto"), {"tasks/a.yaml": _task(extra="split: test\n")})
    suite = _compile(empty_env)
    for allow in (False, True):
        result = plan_benchmark(suite, allow_unsplit_v1=allow, request_model=NOTHING)
        assert isinstance(result, Error)
        assert isinstance(result.error, IsolationTamperError)
        assert result.error.reason_code == "holdout_split_contaminated"


def test_splits_executed_reflects_admitted_tasks(empty_env: WazaEnv) -> None:
    suite_yaml = "tasks:\n  - tasks/a.yaml\n  - tasks/b.yaml\n  - tasks/c.yaml\n"
    empty_env.put_eval(
        suite_yaml,
        {
            "tasks/a.yaml": _task("a", "split: val\n"),
            "tasks/b.yaml": _task("b", "split: train\n"),
            "tasks/c.yaml": _task("c", "split: selection\n"),
        },
    )
    plan = plan_benchmark(_compile(empty_env), allow_unsplit_v1=False, request_model=NOTHING)
    assert isinstance(plan, Ok)
    assert plan.ok.splits_executed == ("train", "val")
    assert plan.ok.planned_sessions == 3


@pytest.mark.parametrize("sentinel", ['""', "default", "auto", "AUTO", "' Default '"])
def test_model_sentinels_compile_to_nothing(empty_env: WazaEnv, sentinel: str) -> None:
    empty_env.put_eval(
        SUITE.format(model=sentinel), {"tasks/a.yaml": _task(extra="split: train\n")}
    )
    suite = _compile(empty_env)
    assert suite.config.model == NOTHING
    plan = plan_benchmark(suite, allow_unsplit_v1=False, request_model=NOTHING)
    assert isinstance(plan, Ok)
    assert plan.ok.model == NOTHING


def test_request_model_overrides_suite_model(empty_env: WazaEnv) -> None:
    empty_env.put_eval(SUITE.format(model="gpt-x"), {"tasks/a.yaml": _task(extra="split: train\n")})
    suite = _compile(empty_env)
    assert suite.config.model == Some("gpt-x")
    plan = plan_benchmark(suite, allow_unsplit_v1=False, request_model=Some("claude-y"))
    assert isinstance(plan, Ok)
    assert plan.ok.model == Some("claude-y")


def test_untrusted_code_grader_is_rejected(empty_env: WazaEnv) -> None:
    grader = "graders:\n  - type: code\n    config:\n      assertions: ['len(output) > 0']\n"
    empty_env.put_eval(SUITE.format(model="auto"), {"tasks/a.yaml": _task(extra=grader)})
    error = _compile_error(empty_env)
    assert isinstance(error, IsolationTamperError)
    assert error.reason_code == "untrusted_waza_grader_code"
    trusted = _compile(empty_env, trust=True)
    assert trusted.executes_suite_code is True
    assert trusted.tasks[0].graders[0].code_expressions == ("len(output) > 0",)


@pytest.mark.parametrize(
    "expression",
    [
        "__import__('os').system('id')",
        "output.__class__",
        "open('/etc/passwd')",
        "(lambda: 1)()",
        "[x for x in output]",
        "output.f_globals",
    ],
)
def test_unsafe_code_expressions_rejected_even_when_trusted(
    empty_env: WazaEnv, expression: str
) -> None:
    grader = f'graders:\n  - type: code\n    config:\n      expression: "{expression}"\n'
    empty_env.put_eval(SUITE.format(model="auto"), {"tasks/a.yaml": _task(extra=grader)})
    error = _compile_error(empty_env, trust=True)
    assert isinstance(error, IsolationTamperError)
    assert error.reason_code == "unsafe_waza_code_expression"


@pytest.mark.parametrize(
    ("command", "reason"),
    [
        ("bash -c 'rm -rf /'", "unsafe_shell_python_grader"),
        ("['/usr/bin/python3.12', 'x.py']", "unsafe_shell_python_grader"),
        ("[]", "invalid_waza_task"),
    ],
)
def test_program_grader_guards(empty_env: WazaEnv, command: str, reason: str) -> None:
    grader = f"graders:\n  - type: program\n    config:\n      command: {command}\n"
    empty_env.put_eval(SUITE.format(model="auto"), {"tasks/a.yaml": _task(extra=grader)})
    assert _compile_error(empty_env).reason_code == "untrusted_waza_grader_code"
    assert _compile_error(empty_env, trust=True).reason_code == reason


def test_trusted_program_grader_keeps_argv(empty_env: WazaEnv) -> None:
    grader = "graders:\n  - type: program\n    config:\n      command: ['./check', '--strict']\n"
    empty_env.put_eval(SUITE.format(model="auto"), {"tasks/a.yaml": _task(extra=grader)})
    assert _compile(empty_env, trust=True).tasks[0].graders[0].program_argv == (
        "./check",
        "--strict",
    )


def test_suite_level_code_grader_is_trust_gated(empty_env: WazaEnv) -> None:
    suite = (
        SUITE.format(model="auto") + "graders:\n  - type: program\n    config:\n      command: x\n"
    )
    empty_env.put_eval(suite, {"tasks/a.yaml": _task()})
    assert _compile_error(empty_env).reason_code == "untrusted_waza_grader_code"


@pytest.mark.parametrize(
    ("tasks_yaml", "task_files", "reason", "kind"),
    [
        ("tasks: ['tasks/*.yaml']\n", {}, "unsupported_waza_task_glob", SchemaUsageError),
        ("tasks: ['../escape.yaml']\n", {}, "repo_path_escaped", IsolationTamperError),
        ("tasks: []\n", {}, "empty_waza_tasks", SchemaUsageError),
        ("name: x\n", {}, "empty_waza_tasks", SchemaUsageError),
        (
            "tasks: [tasks/a.yaml, tasks/b.yaml]\n",
            {"tasks/a.yaml": _task("same"), "tasks/b.yaml": _task("same")},
            "duplicate_waza_task_id",
            SchemaUsageError,
        ),
        (
            "tasks: [tasks/a.yaml]\n",
            {"tasks/a.yaml": "id: a\nprompt: go\ngraders:\n  - type: telepathy\n"},
            "unsupported_waza_grader",
            SchemaUsageError,
        ),
        (
            "tasks: [tasks/a.yaml]\n",
            {"tasks/a.yaml": "id: a\ninputs: {prompt: '  '}\n"},
            "invalid_waza_task",
            SchemaUsageError,
        ),
        (
            "tasks: [tasks/a.yaml]\n",
            {"tasks/a.yaml": _task(extra="inputs:\n  files: [x.txt, x.txt]\n")},
            "invalid_waza_task",
            SchemaUsageError,
        ),
        (
            "tasks: [tasks/a.yaml]\n",
            {"tasks/a.yaml": _task(extra="context_files: [x.txt]\n") + ""},
            None,
            None,
        ),
    ],
)
def test_suite_structure_errors(
    empty_env: WazaEnv,
    tasks_yaml: str,
    task_files: dict[str, str],
    reason: str | None,
    kind: type[EvalError] | None,
) -> None:
    empty_env.put_eval(tasks_yaml, task_files)
    result = compile_waza_suite(
        empty_env.ports.fs, empty_env.REPO, empty_env.EVAL_REL, trust_suite_code=False
    )
    if reason is None:
        assert isinstance(result, Ok)
        return
    assert isinstance(result, Error)
    assert result.error.reason_code == reason
    assert kind is not None
    assert isinstance(result.error, kind)


def test_duplicate_input_files_rejected(empty_env: WazaEnv) -> None:
    task = "id: a\ninputs:\n  prompt: go\n  files: [x.txt]\ncontext_files: [x.txt]\n"
    empty_env.put_eval("tasks: [tasks/a.yaml]\n", {"tasks/a.yaml": task})
    assert _compile_error(empty_env).reason_code == "duplicate_waza_input_file"


def test_symlinked_task_file_is_refused(waza_env: WazaEnv) -> None:
    waza_env.ports.fs.symlinks.add(waza_env.REPO / "evals/sample/tasks")
    error = _compile_error(waza_env)
    assert isinstance(error, IsolationTamperError)


@pytest.mark.parametrize(
    "payload", ["- just\n- a list\n", "key: [unclosed\n", "when: 2024-01-01\n"]
)
def test_non_mapping_or_non_json_yaml_fails_closed(empty_env: WazaEnv, payload: str) -> None:
    empty_env.put_eval(payload, {})
    error = _compile_error(empty_env)
    assert isinstance(error, SchemaUsageError)
    assert error.reason_code == "invalid_waza_eval"


def test_task_id_is_sanitized_and_defaults_to_stem(empty_env: WazaEnv) -> None:
    empty_env.put_eval(
        "tasks: [tasks/My Task.yaml, tasks/b.yaml]\n",
        {
            "tasks/My Task.yaml": "inputs: {prompt: go}\n",
            "tasks/b.yaml": "id: '../evil id'\nprompt: x\n",
        },
    )
    ids = tuple(task.task_id for task in _compile(empty_env).tasks)
    assert ids == ("My-Task", "id-..-evil-id")
