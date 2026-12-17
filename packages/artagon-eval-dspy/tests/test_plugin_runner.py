"""End-to-end adapter runs over offline fakes: modes, refusals, Pareto, patch, receipt, leaks."""

from __future__ import annotations

import hashlib
import json
import os
import stat
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest
from expression import NOTHING, Error, Ok, Some

from artagon_eval_core.domain.errors import EvalResult, NormativeExitCode
from artagon_eval_core.domain.pareto import KneePolicy
from artagon_eval_core.shell.custody_fs import PosixFilesystemPort
from artagon_eval_dspy.evaluation import LmTaskEvaluator, ReflectiveLmProposer
from artagon_eval_dspy.gepa_runner import PATCH_FILENAME, RunnerComponents
from artagon_eval_dspy.lm_engine import LmCompletion
from artagon_eval_dspy.plugin import DSPyOptimizerAdapter, OptimizerMode
from artagon_eval_dspy.receipts import RECEIPT_FILENAME

RUN = Path("/repo/scratch/skill-eval/camp-1")
FIXTURE_SHA256 = {
    "PROVENANCE.json": "9781b7f6788e614f59bbabd12483c02359cf408bab40d2f9389025d9a3c72417",
    "sample_tasks.skillopt.json": (
        "802d11d536186212b751f3ae73d2c4c99eaf218f750e8f1fbe1bd66f524323fb"
    ),
}


class _DspyStub(ModuleType):
    def configure_cache(self, *, enable_disk_cache: bool, enable_memory_cache: bool) -> None:
        assert not enable_disk_cache
        assert not enable_memory_cache


def _stub_import(name: str) -> ModuleType:
    return _DspyStub(name) if name == "dspy" else ModuleType(name)


def _stub_version(name: str) -> str:
    return {"dspy": "3.5.1", "gepa": "0.1.4"}[name]


def _missing(name: str) -> ModuleType:
    raise ModuleNotFoundError(name)


def _adapter(kit: SimpleNamespace, name: str = "pydsp") -> DSPyOptimizerAdapter:
    return DSPyOptimizerAdapter(
        name=name,
        ambient_env=kit.clean_env,
        sdk_importer=_stub_import,
        sdk_version_of=_stub_version,
    )


def test_fixture_sha256_parity_with_upstream_copy(kit: SimpleNamespace) -> None:
    for name, digest in FIXTURE_SHA256.items():
        assert hashlib.sha256((kit.FIXTURES / name).read_bytes()).hexdigest() == digest


@pytest.mark.parametrize("mode", ["dspy-gepa", "optimize-anything", "pydsp"])
def test_all_modes_stage_unapplied_candidate(kit: SimpleNamespace, mode: OptimizerMode) -> None:
    sub, fs = kit.ScriptedSubprocess(), kit.seeded_fs()
    result = _adapter(kit, mode).run_optimization(
        kit.make_request(adapter_name=mode), kit.make_deps(sub, fs)
    )
    assert isinstance(result, Ok)
    receipt = result.ok
    assert receipt.adapter_name == mode
    assert receipt.promotion_status == "unpromoted_candidate"
    assert receipt.test_executions == 0
    assert (receipt.train_count, receipt.val_count, receipt.test_quarantined_count) == (1, 1, 1)
    # seed (2 tasks) + 2 reflections + 2 candidates x 2 tasks
    assert receipt.launches_used == len(sub.requests) == 8
    assert receipt.candidate_patch_rel == Some(f"scratch/skill-eval/camp-1/{PATCH_FILENAME}")
    patch = fs.files[RUN / PATCH_FILENAME].decode()
    assert patch.startswith("diff --git a/skills/sample-skill/SKILL.md b/skills/sample-skill/")
    assert "+Always print status=ready and summary=clean." in patch
    assert fs.files[kit.REPO / kit.SKILL_REL / "SKILL.md"].decode() == kit.SEED_SKILL
    bundle = json.loads(fs.files[RUN / RECEIPT_FILENAME])
    assert bundle["test_executions"] == 0
    assert bundle["promotion_status"] == "unpromoted_candidate"
    assert bundle["pareto"]["policy_kind"] == "lexicographic"
    assert bundle["pareto"]["selected_index"] == 1


def test_holdout_never_reaches_any_prompt_patch_or_receipt(kit: SimpleNamespace) -> None:
    sub, fs = kit.ScriptedSubprocess(), kit.seeded_fs()
    result = _adapter(kit).run_optimization(kit.make_request(), kit.make_deps(sub, fs))
    assert isinstance(result, Ok)
    texts = [kit.prompt_of(r) for r in sub.requests] + [" ".join(r.argv) for r in sub.requests]
    texts += [data.decode() for data in fs.files.values()]
    texts.append(result.ok.model_dump_json())
    assert all(kit.HOLDOUT_PROMPT not in text for text in texts)
    assert all("sample-skill-03" not in text for text in texts)


def test_no_viable_candidate_when_proposals_break_frontmatter(kit: SimpleNamespace) -> None:
    broken = kit.IMPROVED_SKILL.replace("name: sample-skill", "name: other-skill")

    def reply(prompt: str) -> str:
        return (
            kit.claude_stream(broken) if "<train_feedback>" in prompt else kit.smart_reply(prompt)
        )

    sub, fs = kit.ScriptedSubprocess(responder=reply), kit.seeded_fs()
    result = _adapter(kit).run_optimization(kit.make_request(), kit.make_deps(sub, fs))
    assert isinstance(result, Ok)
    assert result.ok.promotion_status == "no_viable_candidate"
    assert result.ok.candidate_patch_rel == NOTHING
    assert result.ok.candidate_sha256 == NOTHING
    assert RUN / PATCH_FILENAME not in fs.files
    assert json.loads(fs.files[RUN / RECEIPT_FILENAME])["pareto"]["tier0_filtered"] is True
    assert len(sub.requests) == 4


def test_surrogate_proposal_is_cleanly_rejected_without_raising(kit: SimpleNamespace) -> None:
    surrogate_reply = "---\nname: sample-skill\ndescription: d\n---\nBody \ud800 text.\n"

    def reply(prompt: str) -> str:
        if "<train_feedback>" in prompt:
            return kit.claude_stream(surrogate_reply)
        return kit.smart_reply(prompt)

    sub, fs = kit.ScriptedSubprocess(responder=reply), kit.seeded_fs()
    result = _adapter(kit).run_optimization(kit.make_request(), kit.make_deps(sub, fs))
    assert isinstance(result, Ok)
    assert result.ok.promotion_status == "no_viable_candidate"
    assert result.ok.candidate_patch_rel == NOTHING
    assert json.loads(fs.files[RUN / RECEIPT_FILENAME])["pareto"]["tier0_filtered"] is True
    assert len(sub.requests) == 4


def test_malformed_tagged_yaml_proposal_is_cleanly_rejected(kit: SimpleNamespace) -> None:
    malformed = '---\nname: sample-skill\ndescription: d\nbad: !!timestamp "nope"\n---\nBody.\n'

    def reply(prompt: str) -> str:
        if "<train_feedback>" in prompt:
            return kit.claude_stream(malformed)
        return kit.smart_reply(prompt)

    sub, fs = kit.ScriptedSubprocess(responder=reply), kit.seeded_fs()
    result = _adapter(kit).run_optimization(kit.make_request(), kit.make_deps(sub, fs))
    assert isinstance(result, Ok)
    assert result.ok.promotion_status == "no_viable_candidate"
    assert json.loads(fs.files[RUN / RECEIPT_FILENAME])["pareto"]["tier0_filtered"] is True
    assert len(sub.requests) == 4


def test_metered_env_refused_before_any_launch(kit: SimpleNamespace) -> None:
    sub = kit.ScriptedSubprocess()
    adapter = DSPyOptimizerAdapter(
        name="pydsp", ambient_env=lambda: {**kit.clean_env(), "ANTHROPIC_API_KEY": "x"}
    )
    result = adapter.run_optimization(kit.make_request(), kit.make_deps(sub, kit.seeded_fs()))
    assert isinstance(result, Error)
    assert result.error.exit_code == NormativeExitCode.BILLING_GUARD
    assert sub.requests == []


def test_unsandboxed_run_refused_without_opt_in(kit: SimpleNamespace) -> None:
    sub = kit.ScriptedSubprocess()
    result = _adapter(kit).run_optimization(
        kit.make_request(sandbox=False), kit.make_deps(sub, kit.seeded_fs())
    )
    assert isinstance(result, Error)
    assert result.error.exit_code == NormativeExitCode.ISOLATION_TAMPER
    assert result.error.reason_code == "unsandboxed_candidates_disallowed"
    assert sub.requests == []


def test_unsandboxed_run_allowed_with_explicit_opt_in(kit: SimpleNamespace) -> None:
    request = kit.make_request(sandbox=False, allow_unsandboxed=True)
    result = _adapter(kit).run_optimization(
        request, kit.make_deps(kit.ScriptedSubprocess(), kit.seeded_fs())
    )
    assert isinstance(result, Ok)
    assert result.ok.os_sandbox_active is False


def test_adapter_name_mismatch_is_schema_usage(kit: SimpleNamespace) -> None:
    sub = kit.ScriptedSubprocess()
    result = _adapter(kit, "pydsp").run_optimization(
        kit.make_request(adapter_name="dspy-gepa"), kit.make_deps(sub, kit.seeded_fs())
    )
    assert isinstance(result, Error)
    assert result.error.exit_code == NormativeExitCode.SCHEMA_USAGE
    assert result.error.reason_code == "adapter_name_mismatch"
    assert sub.requests == []


@pytest.mark.parametrize("mode", ["dspy-gepa", "optimize-anything"])
def test_live_sdk_modes_fail_closed_without_sdk(kit: SimpleNamespace, mode: OptimizerMode) -> None:
    sub = kit.ScriptedSubprocess()
    adapter = DSPyOptimizerAdapter(name=mode, ambient_env=kit.clean_env, sdk_importer=_missing)
    result = adapter.run_optimization(
        kit.make_request(adapter_name=mode), kit.make_deps(sub, kit.seeded_fs())
    )
    assert isinstance(result, Error)
    assert result.error.exit_code == NormativeExitCode.ADAPTER_UNAVAILABLE
    assert result.error.kind == "adapter_unavailable"
    assert result.error.install_extra == "dspy"
    assert sub.requests == []


def test_optimize_anything_needs_only_gepa(kit: SimpleNamespace) -> None:
    def only_gepa(name: str) -> ModuleType:
        return _stub_import(name) if name == "gepa" else _missing(name)

    adapter = DSPyOptimizerAdapter(
        name="optimize-anything",
        ambient_env=kit.clean_env,
        sdk_importer=only_gepa,
        sdk_version_of=_stub_version,
    )
    request = kit.make_request(adapter_name="optimize-anything")
    result = adapter.run_optimization(
        request, kit.make_deps(kit.ScriptedSubprocess(), kit.seeded_fs())
    )
    assert isinstance(result, Ok)


def test_pydsp_mode_never_imports_sdk(kit: SimpleNamespace) -> None:
    adapter = DSPyOptimizerAdapter(name="pydsp", ambient_env=kit.clean_env, sdk_importer=_missing)
    result = adapter.run_optimization(
        kit.make_request(), kit.make_deps(kit.ScriptedSubprocess(), kit.seeded_fs())
    )
    assert isinstance(result, Ok)


def test_launch_budget_exhaustion_fails_closed(kit: SimpleNamespace) -> None:
    sub, fs = kit.ScriptedSubprocess(), kit.seeded_fs()
    result = _adapter(kit).run_optimization(
        kit.make_request(max_cli_launches=3), kit.make_deps(sub, fs)
    )
    assert isinstance(result, Error)
    assert result.error.reason_code == "launch_budget_exhausted"
    assert result.error.exit_code == NormativeExitCode.BILLING_GUARD
    assert len(sub.requests) == 3
    assert RUN / PATCH_FILENAME not in fs.files


def test_patch_outside_skills_tree_is_refused(kit: SimpleNamespace) -> None:
    fs = kit.seeded_fs(skill_rel_dir="docs/sample-skill")
    result = _adapter(kit).run_optimization(
        kit.make_request(skill_rel_dir="docs/sample-skill"),
        kit.make_deps(kit.ScriptedSubprocess(), fs),
    )
    assert isinstance(result, Error)
    assert result.error.exit_code == NormativeExitCode.SCHEMA_USAGE
    assert RUN / PATCH_FILENAME not in fs.files


def test_missing_seed_skill_fails_closed(kit: SimpleNamespace) -> None:
    sub = kit.ScriptedSubprocess()
    result = _adapter(kit).run_optimization(
        kit.make_request(), kit.make_deps(sub, kit.seeded_fs(skill_rel_dir="skills/other"))
    )
    assert isinstance(result, Error)
    assert sub.requests == []


def test_injected_knee_policy_uses_core_pareto(kit: SimpleNamespace) -> None:
    def factory(mode: OptimizerMode, lm: LmCompletion) -> EvalResult[RunnerComponents]:
        return Ok(
            RunnerComponents(
                proposer=ReflectiveLmProposer(lm, variants=1),
                evaluator=LmTaskEvaluator(lm),
                policy=KneePolicy(objectives=("val_accuracy", "train_accuracy")),
            )
        )

    fs = kit.seeded_fs()
    adapter = DSPyOptimizerAdapter(name="pydsp", ambient_env=kit.clean_env, components=factory)
    result = adapter.run_optimization(
        kit.make_request(), kit.make_deps(kit.ScriptedSubprocess(), fs)
    )
    assert isinstance(result, Ok)
    pareto = json.loads(fs.files[RUN / RECEIPT_FILENAME])["pareto"]
    assert pareto["policy_kind"] == "knee"
    assert pareto["non_dominated_indices"] == [1]
    assert pareto["dominated_indices"] == [0]


def test_real_filesystem_writes_0600_patch_and_receipt(
    kit: SimpleNamespace, tmp_path: Path
) -> None:
    repo = Path(os.path.realpath(tmp_path))
    skill = repo / kit.SKILL_REL
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text(kit.SEED_SKILL, encoding="utf-8")
    request = kit.make_request(repo=repo)
    deps = kit.make_deps(kit.ScriptedSubprocess(), PosixFilesystemPort())
    result = _adapter(kit).run_optimization(request, deps)
    assert isinstance(result, Ok), result
    run_dir = repo / "scratch" / "skill-eval" / "camp-1"
    for name in (PATCH_FILENAME, RECEIPT_FILENAME):
        assert stat.S_IMODE((run_dir / name).stat().st_mode) == 0o600
    assert (skill / "SKILL.md").read_text(encoding="utf-8") == kit.SEED_SKILL
    assert json.loads((run_dir / RECEIPT_FILENAME).read_bytes())["test_executions"] == 0
