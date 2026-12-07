"""Lane workflows preserve holdout isolation, billing limits, and existing scores."""

from __future__ import annotations

import stat
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest
from expression import Error, Ok, Some
from hypothesis import given, strategies as st

from artagon_eval_core.domain.auth import ApiKeyAuth, CampaignBudget, FiniteBudget, SubscriptionAuth
from artagon_eval_core.domain.errors import EvalResult
from artagon_eval_core.domain.primitives import ArmId, CampaignId, TaskId
from artagon_eval_core.domain.protocol import ArmSpec, DraftProtocol
from artagon_eval_core.domain.splits import ProtocolTaskSpec
from artagon_eval_core.ports.effects import SubprocessRequest, SubprocessResult
from artagon_eval_core.ports.fakes import FakeSubprocessPort
from artagon_eval_core.runtime.latch import CampaignAbortLatch, LaunchBudget
from artagon_eval_core.runtime.redact import SecretVault
from artagon_eval_core.shell.custody_fs import PosixFilesystemPort
from artagon_eval_core.shell.trial_subprocess import PosixSubprocessPort
from artagon_eval_skills.workflows.lanes_build import build_lane_plan, lanes_build
from artagon_eval_skills.workflows.lanes_run import lanes_run
from artagon_eval_skills.workflows.lanes_score import (
    LaneScore,
    LaneScores,
    lanes_score,
    merge_lane_scores,
)
from artagon_eval_skills.workflows.purge import purge
from artagon_eval_skills.workflows.report import report


def _draft(*, api_key: bool = False) -> DraftProtocol:
    auth = (
        ApiKeyAuth(api_key_ref="synthetic-ref", budget=FiniteBudget(max_tokens=Some(10)))
        if api_key
        else SubscriptionAuth()
    )
    return DraftProtocol(
        campaign_id=CampaignId("run"),
        seed=5,
        repetitions=2,
        budget=CampaignBudget(max_wall_seconds=60),
        tasks=(
            ProtocolTaskSpec(task_id=TaskId("train"), prompt="train prompt", split=Some("train")),
            ProtocolTaskSpec(task_id=TaskId("val"), prompt="validation prompt", split=Some("val")),
            ProtocolTaskSpec(task_id=TaskId("test"), prompt="holdout canary", split=Some("test")),
        ),
        arms=tuple(
            ArmSpec(arm_id=ArmId(name), auth=auth, harness="codex", model=Some("model"))
            for name in ("base", "candidate")
        ),
    )


class _Runner(FakeSubprocessPort):
    def run(self, request: SubprocessRequest) -> EvalResult[SubprocessResult]:
        self.requests.append(request)
        return Ok(
            SubprocessResult(
                stdout='{"score":0.75}',
                stderr="synthetic-secret-value",
                returncode=0,
                timed_out=False,
                duration_ms=1.0,
            )
        )


def test_build_run_score_without_holdout_or_secret(tmp_path: Path) -> None:
    fs, runner, vault = PosixFilesystemPort(), _Runner(), SecretVault()
    vault.register_exact_secrets(("synthetic-secret-value",))
    run = Path("scratch/skill-eval/run")
    draft = _draft()
    built = lanes_build(fs, tmp_path, run, draft, env={})
    assert isinstance(built, Ok)
    assert built.ok.test_quarantined_count == 1
    assert built.ok.trials == 8
    assert stat.S_IMODE((tmp_path / run).stat().st_mode) == 0o700
    assert "holdout canary" not in (tmp_path / run / "lane-plan.json").read_text()
    refused = lanes_run(
        fs,
        tmp_path,
        run,
        ("runner",),
        env={},
        runner=runner,
        scrubber=vault,
        latch=CampaignAbortLatch(),
        budget=LaunchBudget(7),
    )
    assert isinstance(refused, Error)
    assert refused.error.exit_code == 4
    assert not runner.requests
    done = lanes_run(
        fs,
        tmp_path,
        run,
        ("runner", "space stays"),
        env={},
        runner=runner,
        scrubber=vault,
        latch=CampaignAbortLatch(),
        budget=LaunchBudget(8),
    )
    assert isinstance(done, Ok)
    assert len(runner.requests) == 8
    assert all(req.argv[1] == "space stays" for req in runner.requests)
    assert {req.stdin_text.default_value("") for req in runner.requests} == {
        "train prompt",
        "validation prompt",
    }
    assert "synthetic-secret-value" not in (tmp_path / run / "lane-results.json").read_text()
    scored = lanes_score(fs, tmp_path, run)
    assert isinstance(scored, Ok)
    assert len(scored.ok.scores) == 4
    assert all(row.score == 0.75 for row in scored.ok.scores)


@pytest.mark.property
@given(st.integers(min_value=0, max_value=100), st.integers(min_value=0, max_value=100))
def test_lane_scores_commute_and_preserve_even_for_same_task(left: int, right: int) -> None:
    first = LaneScore(lane_id="a", task_id="task", score=left / 100)
    second = LaneScore(lane_id="b", task_id="task", score=right / 100)
    a, b = LaneScores(scores=(first,)), LaneScores(scores=(second,))
    assert (
        merge_lane_scores(a, b) == merge_lane_scores(b, a) == Ok(LaneScores(scores=(first, second)))
    )
    assert merge_lane_scores(a, a) == Ok(a)


@pytest.mark.property
@given(st.booleans(), st.text(alphabet="abcdefgh123456", min_size=1, max_size=24))
def test_build_refuses_api_key_arms_and_metered_env(api_key: bool, value: str) -> None:
    env = {} if api_key else {"CODEX_API_KEY": value}
    result = build_lane_plan(_draft(api_key=api_key), env=env)
    assert isinstance(result, Error)
    assert result.error.exit_code == 4


@pytest.mark.property
@given(st.from_regex(r"[a-z][a-z0-9-]{1,12}", fullmatch=True))
def test_purge_refuses_plugin_and_lexical_escape(name: str) -> None:
    with TemporaryDirectory() as work:
        root = Path(work).resolve()
        target = root / "plugins" / name
        target.mkdir(parents=True)
        for path in (target, Path(f"scratch/skill-eval/../skill-eval/{name}")):
            actual = purge(PosixFilesystemPort(), root, path)
            assert isinstance(actual, Error)
            assert actual.error.exit_code == 5
            assert target.is_dir()


def test_symlinked_scratch_boundary_is_refused(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (repo / "scratch").symlink_to(outside, target_is_directory=True)
    actual = lanes_build(
        PosixFilesystemPort(), repo, Path("scratch/skill-eval/run"), _draft(), env={}
    )
    assert isinstance(actual, Error)
    assert actual.error.exit_code == 5
    assert list(outside.iterdir()) == []


def test_real_runner_and_concurrent_score_writes(tmp_path: Path) -> None:
    fs = PosixFilesystemPort()
    run_dir = Path("scratch/skill-eval/run")
    assert isinstance(lanes_build(fs, tmp_path, run_dir, _draft(), env={}), Ok)
    result = lanes_run(
        fs,
        tmp_path,
        run_dir,
        (sys.executable, "-c", "print('{\"score\":0.5}')"),
        env={},
        runner=PosixSubprocessPort(),
        scrubber=SecretVault(),
        latch=CampaignAbortLatch(),
        budget=LaunchBudget(8),
    )
    assert isinstance(result, Ok)
    assert result.ok.trials_completed == 8
    rows = tuple(
        LaneScores(scores=(LaneScore(lane_id=lane, task_id="task", score=0.5),))
        for lane in ("one", "two", "three")
    )
    with ThreadPoolExecutor(max_workers=3) as pool:
        merged = tuple(pool.map(lambda scores: lanes_score(fs, tmp_path, run_dir, scores), rows))
    assert all(isinstance(row, Ok) for row in merged)
    output = lanes_score(fs, tmp_path, run_dir)
    assert isinstance(output, Ok)
    assert {row.lane_id for row in output.ok.scores} == {"base", "candidate", "one", "two", "three"}


def test_report_sorts_and_scrubs_both_formats() -> None:
    vault = SecretVault()
    vault.register_exact_secrets(("synthetic-identifier",))
    left = LaneScore(lane_id="synthetic-identifier", task_id="task", score=0.25)
    right = LaneScore(lane_id="visible", task_id="task", score=0.75)
    output = report(LaneScores(scores=(right, left)), None, vault)
    assert output == report(LaneScores(scores=(left, right)), None, vault)
    assert isinstance(output, Ok)
    assert "synthetic-identifier" not in output.ok.model_dump_json()
    assert "| visible | task | 0.750000 |" in output.ok.markdown
