"""CLI hook contracts and registration for generator and result-validation commands."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Protocol

import typer
from expression import Error, Ok

from artagon_eval_core.domain.errors import (
    AdapterUnavailableError,
    EvalResult,
    MutationScope,
    SchemaUsageError,
)
from artagon_eval_core.domain.primitives import SafeId, static_redacted_literal
from artagon_eval_core.domain.types import FrozenModel
from artagon_eval_core.runtime.redact import SecretVault
from artagon_eval_skills.generator.models import GenerationReceipt


class GenerateRunner(Protocol):
    def __call__(self, repo_root: Path, *, check: bool) -> EvalResult[GenerationReceipt]: ...


class ValidateResultsRunner(Protocol):
    def __call__(
        self, repo_root: Path, *, all_results: bool, result_path: Path | None
    ) -> EvalResult[FrozenModel]: ...


@dataclass(frozen=True, slots=True)
class WorkflowHooks:
    generate: GenerateRunner | None = None
    validate_results: ValidateResultsRunner | None = None


class _Finish(Protocol):
    def __call__[T: FrozenModel](
        self,
        command: SafeId,
        result: EvalResult[T],
        vault: SecretVault,
        *,
        mutations: MutationScope = "none",
    ) -> None: ...


def _unconfigured(name: str) -> EvalResult[GenerationReceipt]:
    return Error(
        AdapterUnavailableError(
            adapter_name=name,
            install_extra="artagon-eval-skills",
            reason_code="skill_eval_service_unconfigured",
            message=static_redacted_literal("Skill evaluation service is not configured"),
        )
    )


def _generation_result(result: EvalResult[GenerationReceipt]) -> EvalResult[GenerationReceipt]:
    if isinstance(result, Ok) and not result.ok.ok:
        return Error(
            SchemaUsageError(
                reason_code="generated_eval_drift",
                message=static_redacted_literal("Unexpected files remain in generated eval output"),
            )
        )
    return result


def register_workflow_hooks(app: typer.Typer, hooks: WorkflowHooks, finish: _Finish) -> None:
    @app.command("generate")
    def generate(
        check: Annotated[bool, typer.Option("--check")] = False,
        repo_root: Annotated[Path, typer.Option("--repo-root")] = Path("."),
    ) -> None:
        """Generate skill eval suites or check them for drift."""
        result = (
            _unconfigured("generator")
            if hooks.generate is None
            else _generation_result(hooks.generate(repo_root, check=check))
        )
        finish(
            "generate", result, SecretVault(), mutations="none" if check else "campaign_artifacts"
        )

    @app.command("validate-results")
    def validate(
        all_results: Annotated[bool, typer.Option("--all")] = False,
        result_path: Annotated[Path | None, typer.Option("--result")] = None,
        repo_root: Annotated[Path, typer.Option("--repo-root")] = Path("."),
    ) -> None:
        """Validate a result document or all results in the target repository."""
        validator = hooks.validate_results
        if all_results == (result_path is not None):
            result: EvalResult[FrozenModel] = Error(
                SchemaUsageError(
                    reason_code="invalid_results_target",
                    message=static_redacted_literal("Use exactly one of --all or --result"),
                )
            )
        elif validator is None:
            result = Error(
                AdapterUnavailableError(
                    adapter_name="validate-results",
                    install_extra="artagon-eval-skills",
                    reason_code="skill_eval_service_unconfigured",
                    message=static_redacted_literal("Skill evaluation service is not configured"),
                )
            )
        else:
            result = validator(repo_root, all_results=all_results, result_path=result_path)
        finish("validate-results", result, SecretVault())
