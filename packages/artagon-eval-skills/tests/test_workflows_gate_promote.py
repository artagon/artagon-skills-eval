"""Exercise durable holdout admission and authenticated promotion."""

from __future__ import annotations

import json
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest
from expression import Error, Ok, Some
from hypothesis import given, strategies as st

from artagon_eval_core.domain.auth import ApiKeyAuth, CampaignBudget, FiniteBudget, SubscriptionAuth
from artagon_eval_core.domain.outcome import GateBlocked, GateRejected, PromotionEvidence
from artagon_eval_core.domain.primitives import ArmId, CampaignId, TaskId
from artagon_eval_core.domain.protocol import ArmSpec, DraftProtocol
from artagon_eval_core.domain.splits import ProtocolTaskSpec
from artagon_eval_core.shell.custody_fs import PosixFilesystemPort
from artagon_eval_core.shell.custody_hmac import PosixHmacCustodyPort
from artagon_eval_skills.workflows.gate import GateTarget, HoldoutTrial, PairedScores, gate
from artagon_eval_skills.workflows.lanes_build import lanes_build
from artagon_eval_skills.workflows.promote import promote, promote_verdict


def _target() -> GateTarget:
    return GateTarget(skill_id="demo-skill", skill_path="skills/demo-skill/SKILL.md")


def _setup(root: Path) -> tuple[Path, GateTarget]:
    target = _target()
    skill = root / target.skill_path
    skill.parent.mkdir(parents=True)
    _ = skill.write_text("# Before\n")
    run = root / "scratch/skill-eval/run"
    run.mkdir(parents=True, mode=0o700)
    _ = (run / target.candidate_path).write_text("# After\n")
    return run, target


def _draft(seed: int, cases: int = 8, *, api_key: bool = False) -> DraftProtocol:
    auth = (
        ApiKeyAuth(api_key_ref="synthetic", budget=FiniteBudget(max_tokens=Some(1)))
        if api_key
        else SubscriptionAuth()
    )
    return DraftProtocol(
        campaign_id=CampaignId("run"),
        seed=seed,
        budget=CampaignBudget(max_wall_seconds=60),
        arms=tuple(
            ArmSpec(arm_id=ArmId(arm), auth=auth, harness="codex", model=Some("model"))
            for arm in ("base", "candidate")
        ),
        tasks=(
            ProtocolTaskSpec(task_id=TaskId("train"), prompt="training", split=Some("train")),
            *(
                ProtocolTaskSpec(
                    task_id=TaskId(f"case-{i}"),
                    prompt=f"holdout {i}",
                    split=Some("test"),
                )
                for i in range(cases)
            ),
        ),
    )


@pytest.mark.property
@given(st.integers(min_value=0, max_value=1024))
def test_fourth_holdout_call_fails_before_evaluation(seed: int) -> None:
    with TemporaryDirectory() as work:
        root = Path(work).resolve()
        fs = PosixFilesystemPort()
        custody = PosixHmacCustodyPort(fs, state_dir=root / "custody")
        run, target = _setup(root)
        seen: list[HoldoutTrial] = []

        def evaluate(trial: HoldoutTrial) -> Ok[PairedScores]:
            seen.append(trial)
            return Ok(PairedScores(baseline=0.0, candidate=1.0))

        for repetition in range(3):
            actual = gate(
                fs, custody, root, run, target, _draft(seed, 1), env={}, evaluate=evaluate
            )
            assert isinstance(actual, Ok)
            assert actual.ok.holdout_count == repetition + 1
        denied = gate(fs, custody, root, run, target, _draft(seed, 1), env={}, evaluate=evaluate)
        assert isinstance(denied, Error)
        assert denied.error.exit_code == 5
        assert len(seen) == 3
        assert all(trial.case.split == "test" for trial in seen)


@pytest.mark.property
@given(st.booleans(), st.floats(min_value=-1.0, max_value=1.0, allow_nan=False))
def test_rejected_or_blocked_never_creates_patch(blocked: bool, lift: float) -> None:
    with TemporaryDirectory() as work:
        root = Path(work).resolve()
        run, target = _setup(root)
        evidence = PromotionEvidence(
            skill_id="demo-skill",
            baseline_sha256="0" * 64,
            candidate_sha256="1" * 64,
            lift=lift,
            p_value=0.5,
            paired_units=8,
        )
        verdict = (
            GateBlocked(reason_code="confounded_billing_path", evidence=evidence)
            if blocked
            else GateRejected(reason_code="not_significant", evidence=evidence)
        )
        actual = promote_verdict(PosixFilesystemPort(), root, run, target, verdict)
        assert isinstance(actual, Error)
        assert actual.error.exit_code == 1
        assert not (run / "promotion.patch").exists()


def test_gate_acceptance_binds_signed_record_and_candidate(tmp_path: Path) -> None:
    fs = PosixFilesystemPort()
    custody = PosixHmacCustodyPort(fs, state_dir=tmp_path / "custody")
    run, target = _setup(tmp_path)

    def evaluate(trial: HoldoutTrial) -> Ok[PairedScores]:
        assert trial.case.split == "test"
        assert trial.baseline == "# Before\n"
        assert trial.candidate == "# After\n"
        return Ok(PairedScores(baseline=0.0, candidate=1.0))

    actual = gate(fs, custody, tmp_path, run, target, _draft(3), env={}, evaluate=evaluate)
    assert isinstance(actual, Ok)
    assert actual.ok.verdict.kind == "accepted"
    candidate = run / target.candidate_path
    _ = candidate.write_text("# changed\n")
    denied = promote(fs, custody, tmp_path, run)
    assert isinstance(denied, Error)
    assert denied.error.exit_code == 5
    assert not (run / "promotion.patch").exists()
    _ = candidate.write_text("# After\n")
    record = run / "gate.json"
    signed = record.read_text()
    modified = json.loads(signed)
    modified["gate"]["verdict"]["lift"] = 0.1
    _ = record.write_text(json.dumps(modified))
    forged = promote(fs, custody, tmp_path, run)
    assert isinstance(forged, Error)
    assert forged.error.exit_code == 5
    assert not (run / "promotion.patch").exists()
    _ = record.write_text(signed)
    assert isinstance(promote(fs, custody, tmp_path, run), Ok)
    assert " 100644\n" in (run / "promotion.patch").read_text()
    assert (tmp_path / target.skill_path).read_text() == "# Before\n"


def test_gate_refuses_plan_split_drift_and_api_key_before_launch(tmp_path: Path) -> None:
    fs = PosixFilesystemPort()
    custody = PosixHmacCustodyPort(fs, state_dir=tmp_path / "custody")
    run, target = _setup(tmp_path)
    assert isinstance(lanes_build(fs, tmp_path, run, _draft(3, 1), env={}), Ok)

    def unexpected(trial: HoldoutTrial) -> Ok[PairedScores]:
        pytest.fail(f"unexpected holdout launch for {trial.case.task_id}")

    changed = gate(fs, custody, tmp_path, run, target, _draft(3, 2), env={}, evaluate=unexpected)
    assert isinstance(changed, Error)
    assert changed.error.reason_code == "holdout_split_digest_mismatch"
    billed = gate(
        fs,
        custody,
        tmp_path,
        run,
        target,
        _draft(3, 1, api_key=True),
        env={},
        evaluate=unexpected,
    )
    assert isinstance(billed, Error)
    assert billed.error.exit_code == 4
    assert not (run / "gate.json").exists()
    assert not (tmp_path / "custody").exists()


def test_accepted_external_plugin_promotion_stages_patch_without_mutating_plugins(
    tmp_path: Path,
) -> None:
    import subprocess
    from shutil import which

    fs = PosixFilesystemPort()
    custody = PosixHmacCustodyPort(fs, state_dir=tmp_path / "custody")
    target = GateTarget(
        skill_id="demo-skill",
        skill_path="plugins/alpha/skills/demo-skill/SKILL.md",
    )
    skill = tmp_path / target.skill_path
    skill.parent.mkdir(parents=True)
    _ = skill.write_text("# Before plugin skill\n", encoding="utf-8")
    run = tmp_path / "scratch/skill-eval/plugin-run"
    run.mkdir(parents=True, mode=0o700)
    _ = (run / target.candidate_path).write_text("# After plugin skill\n", encoding="utf-8")

    def evaluate(trial: HoldoutTrial) -> Ok[PairedScores]:
        assert trial.case.split == "test"
        return Ok(PairedScores(baseline=0.0, candidate=1.0))

    gated = gate(fs, custody, tmp_path, run, target, _draft(7), env={}, evaluate=evaluate)
    assert isinstance(gated, Ok)
    assert gated.ok.verdict.kind == "accepted"

    promoted = promote(fs, custody, tmp_path, run)
    assert isinstance(promoted, Ok)
    patch_file = run / "promotion.patch"
    assert patch_file.is_file()
    patch_text = patch_file.read_text(encoding="utf-8")
    assert (
        "diff --git a/plugins/alpha/skills/demo-skill/SKILL.md b/plugins/alpha/skills/demo-skill/SKILL.md"
        in patch_text
    )
    assert " 100644\n" in patch_text
    assert skill.read_text(encoding="utf-8") == "# Before plugin skill\n"

    git = which("git")
    assert git is not None
    applied = subprocess.run(
        [git, "apply", "--no-index", "--check", "-"],
        input=patch_text.encode("utf-8"),
        cwd=tmp_path,
        capture_output=True,
        check=False,
    )
    assert applied.returncode == 0, applied.stderr
