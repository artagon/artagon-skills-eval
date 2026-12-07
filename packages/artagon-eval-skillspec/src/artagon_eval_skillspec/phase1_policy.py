"""Fail-closed Phase-1 guards and winner selection: sandbox, billing, quarantine, and seed."""

from __future__ import annotations

from pathlib import Path

from expression import NOTHING, Error, Ok, Option, Some

from artagon_eval_core.domain.billing import enforce_subscription_no_metered_env
from artagon_eval_core.domain.errors import EvalResult
from artagon_eval_core.domain.primitives import RelativeRepoPath, static_redacted_literal
from artagon_eval_core.plugins.contracts import (
    AdapterRuntimeDeps,
    OptimizerRequest,
    QuarantinedOptimizerCorpus,
)
from artagon_eval_core.runtime.latch import CampaignAbortLatch
from artagon_eval_skillspec._common import EnvProvider, split_error, tamper, usage
from artagon_eval_skillspec.phase1_models import IntentScore, RepeatScore
from artagon_eval_skillspec.phase1_staging import SKILL_FILE


def check_sandbox_policy(request: OptimizerRequest) -> EvalResult[None]:
    """Refuse candidate search without an OS sandbox unless the request opts in explicitly."""
    if not request.os_sandbox_active and not request.allow_unsandboxed_candidates:
        return Error(
            tamper(
                "unsandboxed_candidates_disallowed",
                static_redacted_literal(
                    "Unsandboxed SkillSpec candidate search requires an explicit opt-in"
                ),
            )
        )
    return Ok(None)


def _labels_match(corpus: QuarantinedOptimizerCorpus) -> bool:
    train_ok = all(task.split == "train" for task in corpus.train_tasks)
    return train_ok and all(task.split == "val" for task in corpus.val_tasks)


def _partitions_collide(corpus: QuarantinedOptimizerCorpus) -> bool:
    train_ids = frozenset(task.task_id for task in corpus.train_tasks)
    train_digests = frozenset(task.content_sha256 for task in corpus.train_tasks)
    return any(
        task.task_id in train_ids or task.content_sha256 in train_digests
        for task in corpus.val_tasks
    )


def check_corpus_quarantine(corpus: QuarantinedOptimizerCorpus) -> EvalResult[None]:
    """Reject mislabeled rows and any task that appears in both train and val."""
    if not _labels_match(corpus):
        return Error(
            split_error(
                "split_label_mismatch",
                static_redacted_literal("Corpus row split label disagrees with its partition"),
            )
        )
    if _partitions_collide(corpus):
        return Error(
            split_error(
                "cross_split_collision",
                static_redacted_literal("A task appears in both the train and val partitions"),
            )
        )
    return Ok(None)


def preflight(
    request: OptimizerRequest, latch: CampaignAbortLatch, ambient_env: EnvProvider
) -> EvalResult[None]:
    """Run every guard before the seed is read and before any launch is admitted."""
    return (
        check_sandbox_policy(request)
        .bind(lambda _: latch.check())
        .bind(lambda _: enforce_subscription_no_metered_env(ambient_env()))
        .bind(lambda _: check_corpus_quarantine(request.corpus))
    )


def load_seed(
    request: OptimizerRequest, deps: AdapterRuntimeDeps, repo_root: Path, max_bytes: int
) -> EvalResult[str]:
    """Read the seed `SKILL.md` through the confined no-follow filesystem port."""

    def require_text(text: str) -> EvalResult[str]:
        if not text.strip() or "\0" in text:
            return Error(
                usage("invalid_skill_md", static_redacted_literal("Seed SKILL.md has no text"))
            )
        return Ok(text)

    rel: RelativeRepoPath = f"{request.skill_rel_dir}/{SKILL_FILE}"
    return (
        deps.fs.resolve_contained(repo_root, rel)
        .bind(lambda path: deps.fs.read_regular_utf8(path, max_bytes=max_bytes))
        .bind(require_text)
    )


def bounded_gain(corpus: QuarantinedOptimizerCorpus, score: RepeatScore) -> EvalResult[int]:
    """Reject a repeat gain that no train plus val evaluation could produce."""
    if abs(score.net_gain) > len(corpus.train_tasks) + len(corpus.val_tasks):
        return Error(
            usage(
                "repeat_gain_out_of_range",
                static_redacted_literal("Repeat net gain exceeds the train plus val task count"),
            )
        )
    return Ok(score.net_gain)


def select_winner(
    scores: tuple[IntentScore, ...], *, repeats: int, min_pooled_gain: int
) -> Option[IntentScore]:
    """Pick the highest pooled gain with zero negative repeats. Ties keep the earlier operator."""
    best: Option[IntentScore] = NOTHING
    best_pooled = -1
    for score in scores:
        gains = score.repeat_gains
        complete = score.status == "scored" and len(gains) == repeats
        if not complete or any(gain < 0 for gain in gains):
            continue
        pooled = sum(gains)
        if pooled >= min_pooled_gain and pooled > best_pooled:
            best, best_pooled = Some(score), pooled
    return best
