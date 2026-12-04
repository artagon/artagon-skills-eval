from __future__ import annotations

import json
import stat
from hashlib import sha256
from pathlib import Path

import pytest
from expression import Error, Ok
from hypothesis import given, strategies as st

from artagon_eval_core.domain.billing import METERED_BILLING_ENV_VARS
from artagon_eval_core.plugins.contracts import OptimizerRequest, QuarantinedOptimizerCorpus
from artagon_eval_core.runtime.jcs import jcs_bytes
from artagon_eval_core.shell.cassette_io import parse_json_text
from artagon_eval_evoskill.evolver import check_text
from artagon_eval_evoskill.plugin import create_optimizer_adapter


def change(opt, **kwargs):
    return OptimizerRequest.model_validate(dict(opt) | kwargs)


def execute(opt, deps):
    return create_optimizer_adapter().run_optimization(opt, deps)


@pytest.mark.parametrize("name", METERED_BILLING_ENV_VARS)
def test_billing_before_any_spawn(name, opt, deps, runner, monkeypatch) -> None:
    monkeypatch.setenv(name, "billing-fixture")
    result = execute(opt, deps)
    assert isinstance(result, Error)
    assert result.error.exit_code == 4
    assert result.error.offending_vars == (name,)
    assert runner.requests == []


def test_unsandboxed_refusal_and_name_mismatch(opt, deps, runner) -> None:
    assert execute(change(opt, allow_unsandboxed_candidates=False), deps).error.exit_code == 5
    assert execute(change(opt, adapter_name="skillopt"), deps).error.exit_code == 2
    assert not runner.requests


@pytest.mark.parametrize("sandboxed", [True, False])
def test_winning_patch_and_receipt(opt, deps, runner, wheel, sandboxed) -> None:
    opt = change(opt, os_sandbox_active=sandboxed)
    run = opt.run_dir.path
    root = run.parents[2]
    skill = root / opt.skill_rel_dir / "SKILL.md"
    original = skill.read_bytes()
    result = execute(opt, deps)
    assert isinstance(result, Ok), result
    receipt = result.ok
    patch = root / receipt.candidate_patch_rel.value
    assert patch.parent == run
    assert "+winning guidance" in patch.read_text()
    assert receipt.seed_sha256 == sha256(original).hexdigest()
    assert receipt.candidate_sha256.value == sha256(runner.candidate.encode()).hexdigest()
    assert receipt.promotion_status == "unpromoted_candidate"
    assert receipt.os_sandbox_active is sandboxed
    assert (receipt.launches_used, receipt.train_count, receipt.val_count) == (4, 1, 1)
    assert (receipt.test_quarantined_count, receipt.test_executions) == (7, 0)
    output = run / "evoskill-receipt.json"
    assert stat.S_IMODE(patch.stat().st_mode) == stat.S_IMODE(output.stat().st_mode) == 0o600
    assert output.read_bytes() == jcs_bytes(parse_json_text(receipt.model_dump_json()).ok).ok
    assert json.loads(output.read_bytes())["test_executions"] == 0
    assert skill.read_bytes() == original
    for req in runner.requests:
        assert not req.cwd.exists()
        assert opt.corpus.test_digest_sha256 not in repr(req.argv)
        assert (Path(req.argv[0]).name in ("bwrap", "sandbox-exec")) is sandboxed


def test_invalid_seed_yaml_blocks_all_trials(opt, deps, runner, wheel) -> None:
    source = opt.run_dir.path.parents[2] / opt.skill_rel_dir / "SKILL.md"
    source.write_text("---\nname: [\n---\nbody\n")
    result = execute(opt, deps)
    assert result.error.reason_code == "invalid_seed_yaml"
    assert not runner.requests


def test_holdout_task_rejected_at_corpus_boundary(opt) -> None:
    from pydantic import ValidationError

    data = opt.corpus.model_dump()
    data["train_tasks"] = (data["train_tasks"][0] | {"split": "test"},)
    with pytest.raises(ValidationError, match="split"):
        QuarantinedOptimizerCorpus.model_validate(data)


def test_no_winner(opt, deps, runner, wheel) -> None:
    runner.candidate = runner.candidate.replace("winning guidance", "different but ineffective")
    result = execute(opt, deps)
    assert isinstance(result, Ok)
    assert result.ok.promotion_status == "no_viable_candidate"
    assert result.ok.candidate_patch_rel.is_none()
    assert not list(opt.run_dir.path.glob("*.patch"))


def test_split_mismatch_and_overlap(opt, deps, runner, wheel) -> None:
    data = opt.corpus.model_dump()
    data["val_tasks"] = data["train_tasks"]
    bad = QuarantinedOptimizerCorpus.model_validate(data)
    assert execute(change(opt, corpus=bad), deps).error.exit_code == 65
    assert not runner.requests


def test_budget_and_corrupt_candidate(opt, deps, runner, wheel) -> None:
    result = execute(change(opt, max_cli_launches=2), deps)
    assert result.error.reason_code == "launch_budget_exhausted"
    assert len(runner.requests) == 2
    runner.candidate = "---\nchanged: frontmatter\n---\nunsafe\n"
    assert execute(opt, deps).error.exit_code == 5
    assert not list(opt.run_dir.path.glob("*.patch"))


def test_candidate_symlink_refused(opt, deps, runner, wheel, tmp_path) -> None:
    outside = tmp_path / "outside"
    outside.write_text(runner.candidate)
    runner.swap_target = outside
    assert execute(change(opt, os_sandbox_active=True), deps).error.exit_code == 5
    assert not list(opt.run_dir.path.glob("*.patch"))
    assert outside.read_text() == runner.candidate


@pytest.mark.property
@given(st.text(alphabet=st.characters(blacklist_categories=("Cs",)), min_size=1, max_size=300))
def test_frontmatter_and_text_invariant(body: str) -> None:
    header = "---\nname: demo\n---\n"
    candidate = header + body
    result = check_text(header + "before", candidate)
    assert isinstance(result, Ok) == ("\0" not in body and bool(body.strip()))
    assert isinstance(check_text(header + "before", "x" + candidate), Error)


@pytest.mark.parametrize("body", ["x" * 1_048_577, "a\0b"])
def test_invalid_candidate_size_or_nul(body: str) -> None:
    seed = "---\nname: x\n---\nvalid"
    assert check_text(seed, seed + body).error.exit_code == 5
