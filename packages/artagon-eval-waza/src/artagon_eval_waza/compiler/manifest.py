"""Waza `eval.yaml` suite compiler with no-follow confined task resolution."""

from __future__ import annotations

from pathlib import Path, PurePosixPath
from typing import Final, Self

from expression import NOTHING, Error, Ok, Option
from pydantic import Field, TypeAdapter, ValidationError, model_validator

from artagon_eval_core.domain.errors import EvalResult, parse_model
from artagon_eval_core.domain.fp import NullableOption
from artagon_eval_core.domain.model_spec import parse_optional_model_id
from artagon_eval_core.domain.primitives import (
    ModelId,
    NonEmptyStr,
    PositiveInt,
    RelativeRepoPath,
    Sha256Hex,
)
from artagon_eval_core.domain.splits import has_duplicate_ids
from artagon_eval_core.domain.types import FrozenModel
from artagon_eval_core.ports.effects import FilesystemPort
from artagon_eval_waza._errors import schema_error, tamper_error
from artagon_eval_waza._fp import collect
from artagon_eval_waza._jsonio import (
    JsonObject,
    LoadedDoc,
    opt_list,
    opt_object,
    opt_positive_int,
    opt_str,
    read_confined_yaml,
    str_items,
    text_or,
)
from artagon_eval_waza.compiler.graders import WazaGrader, compile_graders
from artagon_eval_waza.compiler.tasks import WazaTask, compile_task

__all__ = ["CompiledWazaSuite", "WazaSuiteConfig", "compile_waza_suite", "resolve_task_refs"]

_GLOB_CHARS: Final[frozenset[str]] = frozenset("*?[")
_REL_PATH: Final[TypeAdapter[str]] = TypeAdapter(RelativeRepoPath)
DEFAULT_TIMEOUT_SECONDS: Final[int] = 300


class WazaSuiteConfig(FrozenModel):
    """Suite `config:` block; sentinel models (`""`/`default`/`auto`) compile to NOTHING."""

    trials_per_task: PositiveInt = 1
    timeout_seconds: PositiveInt = DEFAULT_TIMEOUT_SECONDS
    model: NullableOption[ModelId] = NOTHING
    executor: NullableOption[NonEmptyStr] = NOTHING


class CompiledWazaSuite(FrozenModel):
    name: NonEmptyStr
    skill: NullableOption[NonEmptyStr] = NOTHING
    eval_yaml_rel: RelativeRepoPath
    eval_sha256: Sha256Hex
    config: WazaSuiteConfig
    suite_graders: tuple[WazaGrader, ...] = ()
    tasks: tuple[WazaTask, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def _unique_task_ids(self) -> Self:
        if has_duplicate_ids(tuple(task.task_id for task in self.tasks)):
            msg = "duplicate Waza task id"
            raise ValueError(msg)
        return self

    @property
    def grader_count(self) -> int:
        return len(self.suite_graders) + sum(len(task.graders) for task in self.tasks)

    @property
    def executes_suite_code(self) -> bool:
        graders = self.suite_graders + tuple(g for task in self.tasks for g in task.graders)
        return any(grader.executes_suite_code for grader in graders)


def _join_rel(eval_yaml_rel: str, ref: str) -> EvalResult[RelativeRepoPath]:
    if _GLOB_CHARS.intersection(ref):
        return Error(schema_error("unsupported_waza_task_glob"))
    parent = PurePosixPath(eval_yaml_rel).parent
    joined = ref if parent == PurePosixPath(".") else f"{parent.as_posix()}/{ref}"
    try:
        return Ok(_REL_PATH.validate_python(joined, strict=True))
    except ValidationError:
        return Error(tamper_error("repo_path_escaped"))


def resolve_task_refs(
    eval_yaml_rel: RelativeRepoPath, refs: tuple[str, ...]
) -> EvalResult[tuple[RelativeRepoPath, ...]]:
    """Resolve task refs relative to the eval file; reject globs, escapes, and empty lists."""
    if not refs:
        return Error(schema_error("empty_waza_tasks"))

    def dedupe(paths: tuple[str, ...]) -> tuple[str, ...]:
        ordered: dict[str, None] = dict.fromkeys(paths)
        return tuple(ordered)

    return collect(refs, lambda ref: _join_rel(eval_yaml_rel, ref)).map(dedupe)


def _suite_config(body: JsonObject) -> EvalResult[WazaSuiteConfig]:
    def build(
        cfg: JsonObject, model: Option[str], executor: Option[str]
    ) -> EvalResult[WazaSuiteConfig]:
        return opt_positive_int(cfg, "trials_per_task", 1).bind(
            lambda trials: opt_positive_int(cfg, "timeout_seconds", DEFAULT_TIMEOUT_SECONDS).bind(
                lambda timeout: parse_optional_model_id(model.default_value(None)).bind(
                    lambda model_id: parse_model(
                        WazaSuiteConfig,
                        {
                            "trials_per_task": trials,
                            "timeout_seconds": timeout,
                            "model": model_id,
                            "executor": executor,
                        },
                    )
                )
            )
        )

    return opt_object(body, "config").bind(
        lambda cfg: opt_str(cfg, "model").bind(
            lambda model: opt_str(cfg, "executor").bind(lambda ex: build(cfg, model, ex))
        )
    )


def _compile_tasks(
    fs: FilesystemPort,
    repo_root: Path,
    refs: tuple[RelativeRepoPath, ...],
    *,
    trust_suite_code: bool,
) -> EvalResult[tuple[WazaTask, ...]]:
    def one(rel: RelativeRepoPath) -> EvalResult[WazaTask]:
        return read_confined_yaml(fs, repo_root, rel, "invalid_waza_task").bind(
            lambda doc: compile_task(doc, rel, trust_suite_code=trust_suite_code)
        )

    def unique(tasks: tuple[WazaTask, ...]) -> EvalResult[tuple[WazaTask, ...]]:
        if has_duplicate_ids(tuple(task.task_id for task in tasks)):
            return Error(schema_error("duplicate_waza_task_id"))
        return Ok(tasks)

    return collect(refs, one).bind(unique)


def _assemble(
    doc: LoadedDoc,
    eval_yaml_rel: RelativeRepoPath,
    graders: tuple[WazaGrader, ...],
    tasks: tuple[WazaTask, ...],
) -> EvalResult[CompiledWazaSuite]:
    default_name = PurePosixPath(eval_yaml_rel).parent.name or PurePosixPath(eval_yaml_rel).stem
    return opt_str(doc.body, "name").bind(
        lambda name: opt_str(doc.body, "skill").bind(
            lambda skill: _suite_config(doc.body).bind(
                lambda config: parse_model(
                    CompiledWazaSuite,
                    {
                        "name": text_or(name, default_name),
                        "skill": text_or(skill, "") or None,
                        "eval_yaml_rel": eval_yaml_rel,
                        "eval_sha256": doc.sha256,
                        "config": config,
                        "suite_graders": graders,
                        "tasks": tasks,
                    },
                ).map_error(lambda _err: schema_error("invalid_waza_eval"))
            )
        )
    )


def compile_waza_suite(
    fs: FilesystemPort,
    repo_root: Path,
    eval_yaml_rel: RelativeRepoPath,
    *,
    trust_suite_code: bool,
) -> EvalResult[CompiledWazaSuite]:
    """Read `eval.yaml` and its task files through the no-follow port and compile them."""

    def with_doc(doc: LoadedDoc) -> EvalResult[CompiledWazaSuite]:
        graders = opt_list(doc.body, "graders").bind(
            lambda raws: compile_graders(raws, trust_suite_code=trust_suite_code)
        )
        refs = (
            opt_list(doc.body, "tasks")
            .bind(lambda raw: str_items(raw, "invalid_waza_eval"))
            .bind(lambda items: resolve_task_refs(eval_yaml_rel, items))
        )
        return graders.bind(
            lambda suite_graders: refs.bind(
                lambda paths: _compile_tasks(
                    fs, repo_root, paths, trust_suite_code=trust_suite_code
                ).bind(lambda tasks: _assemble(doc, eval_yaml_rel, suite_graders, tasks))
            )
        )

    return read_confined_yaml(fs, repo_root, eval_yaml_rel, "invalid_waza_eval").bind(with_doc)
