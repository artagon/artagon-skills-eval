"""Runtime contracts, deterministic effect fakes, and concurrency regressions."""

from __future__ import annotations

import hashlib
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from shutil import which

import pytest
from expression import Error, Ok, Some
from hypothesis import given, strategies as st
from pydantic import ValidationError
from rpds import HashTrieMap

from artagon_eval_core.domain.auth import ApiKeyAuth, FiniteBudget
from artagon_eval_core.domain.errors import (
    BillingGuardError,
    IsolationTamperError,
    SchemaUsageError,
)
from artagon_eval_core.domain.primitives import (
    parse_arm_id,
    parse_campaign_id,
    parse_task_id,
    parse_trial_id,
    static_redacted_literal,
)
from artagon_eval_core.domain.splits import QuarantinedSuiteSplit, TrainEvalCase
from artagon_eval_core.ports.effects import (
    KeyringProjectionLease,
    KeyringProjectionSpec,
    SqlQueryResult,
    SubprocessRequest,
    SubprocessResult,
    TrialTraceSummary,
)
from artagon_eval_core.ports.fakes import make_fake_runtime_deps
from artagon_eval_core.runtime.child_env import ChildEnvBuilder, ChildEnvSpec
from artagon_eval_core.runtime.curation import (
    CuratedRecord,
    curate_verified_records,
    sign_curation_record,
)
from artagon_eval_core.runtime.jcs import format_jcs_number, jcs_bytes, jcs_dumps, jcs_sha256
from artagon_eval_core.runtime.latch import CampaignAbortLatch, LaunchBudget
from artagon_eval_core.runtime.patch import (
    PromotionPatch,
    render_unified_skill_patch,
    stage_promotion_patch,
    verify_patch_confinement,
)
from artagon_eval_core.runtime.pins import validate_pin_manifest, verify_pin_sha256
from artagon_eval_core.runtime.proposer import verify_proposer_rows
from artagon_eval_core.runtime.redact import SecretVault


@pytest.mark.property
@given(st.dictionaries(st.text(), st.integers(min_value=0, max_value=2**64 - 1), max_size=12))
def test_jcs_order_and_digest(values: dict[str, int]) -> None:
    first = HashTrieMap(values)
    second = HashTrieMap(reversed(tuple(values.items())))
    canonical = jcs_bytes(first)
    assert isinstance(canonical, Ok)
    assert jcs_bytes(second) == canonical
    assert jcs_sha256(first) == Ok(hashlib.sha256(canonical.ok).hexdigest())


@pytest.mark.parametrize("value", [float("nan"), float("inf"), float("-inf"), 2**64, -(2**53)])
def test_jcs_rejects_out_of_domain_numbers(value: int | float) -> None:
    result = jcs_bytes((HashTrieMap({"nested": value}),))
    assert isinstance(result, Error)
    assert isinstance(result.error, SchemaUsageError)


def test_jcs_utf16_order_invalid_unicode_and_numbers() -> None:
    value = HashTrieMap({"\ue000": 1, "\U00010000": 2**64 - 1})
    assert jcs_dumps(value) == Ok('{"\U00010000":18446744073709551615,"\ue000":1}')
    assert jcs_bytes("\ud800").is_error()
    assert format_jcs_number(True).is_error()
    assert format_jcs_number(-0.0) == Ok("0")
    assert format_jcs_number(1e-7) == Ok("1e-7")


@pytest.mark.property
@given(st.integers(0, 15), st.lists(st.integers(-2, 8), max_size=20))
def test_budget_is_monotone(initial: int, charges: list[int]) -> None:
    budget = LaunchBudget(initial)
    remaining = initial
    for charge in charges:
        result = budget.consume(charge)
        if 1 <= charge <= remaining:
            remaining -= charge
            assert result == Ok(remaining)
        else:
            assert result.is_error()
        assert budget.remaining == remaining


def test_budget_and_abort_latch_under_contention() -> None:
    budget = LaunchBudget(12)
    latch = CampaignAbortLatch()
    fake = make_fake_runtime_deps().subprocess
    fake.active_groups = 3
    calls: list[int] = []

    def terminate() -> int:
        assert latch.is_tripped
        calls.append(fake.terminate_active_groups())
        return calls[-1]

    latch.register_termination_hook(terminate)
    reason = BillingGuardError(
        reason_code="billing_guard", message=static_redacted_literal("Billing violation")
    )
    assert latch.check() == Ok(None)
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = tuple(pool.map(lambda _: budget.consume(), range(75)))
        list(pool.map(lambda _: latch.trip(reason), range(75)))
    assert sum(result.is_ok() for result in results) == 12
    assert calls == [3]
    assert budget.remaining == 0
    assert latch.check() == Error(reason)
    latch.register_termination_hook(terminate)
    assert calls == [3, 0]


def test_pins_and_patch_validate_confinement() -> None:
    deps = make_fake_runtime_deps()
    root = Path("/fixture")
    target = "skills/demo/SKILL.md"
    data = b"original"
    digest = hashlib.sha256(data).hexdigest()
    assert deps.fs.atomic_write_0600(root / target, data).is_ok()
    pin = validate_pin_manifest({"path": target, "sha256": digest})
    assert isinstance(pin, Ok)
    assert verify_pin_sha256(deps.fs, root, pin.ok).is_ok()
    assert validate_pin_manifest({"path": "../SKILL.md", "sha256": digest}).is_error()
    assert deps.fs.atomic_write_0600(root / target, b"changed").is_ok()
    assert verify_pin_sha256(deps.fs, root, pin.ok).is_error()

    patch = render_unified_skill_patch(deps.fs, root, target, "original", "new\n")
    assert isinstance(patch, Ok)
    assert "\\ No newline at end of file" in patch.ok.diff
    assert verify_patch_confinement(deps.fs, root, patch.ok) == Ok(None)
    for override in ({"mode": "100755"}, {"diff": patch.ok.diff + "rename to plugins/file\n"}):
        with pytest.raises(ValidationError):
            _ = PromotionPatch.model_validate({**patch.ok.model_dump(), **override})
    deps.fs.symlinks.add(root / "skills")
    assert verify_patch_confinement(deps.fs, root, patch.ok).is_error()
    assert verify_pin_sha256(deps.fs, root, pin.ok).is_error()


@pytest.mark.parametrize(
    "path",
    [
        "../file",
        "plugins/skill",
        "Plugins/skill",
        "Plugins/alpha/skills/demo/SKILL.md",
        "plugins/alpha/plugin.json",
        "plugins/alpha/scripts/run.sh",
        "plugins/.git/skills/demo/SKILL.md",
        "skills/demo/.git/config",
        "skills/demo/.github/workflows/ci.yml",
        ".github/workflows/ci.yml",
        "README.md",
        "a/../plugins/x",
        "/absolute",
        ".git/config",
        "dir//file",
        "file\nname",
    ],
)
def test_patch_rejects_unsafe_paths(path: str) -> None:
    result = render_unified_skill_patch(
        make_fake_runtime_deps().fs, Path("/fixture"), path, "old", "new"
    )
    assert isinstance(result, Error)
    assert isinstance(result.error, IsolationTamperError)


def test_stage_promotion_patch_confines_output_to_scratch_for_plugin_targets(
    tmp_path: Path,
) -> None:
    from artagon_eval_core.shell.custody_fs import PosixFilesystemPort

    fs = PosixFilesystemPort()
    rel = "plugins/alpha/skills/demo/SKILL.md"
    skill = tmp_path / rel
    skill.parent.mkdir(parents=True)
    _ = skill.write_text("# Before\n", encoding="utf-8")

    patch = render_unified_skill_patch(fs, tmp_path, rel, "# Before\n", "# After\n")
    assert isinstance(patch, Ok)
    run = fs.confine_scratch_dir(tmp_path, "scratch/skill-eval/run-1", create=True)
    assert isinstance(run, Ok)

    staged = stage_promotion_patch(fs, tmp_path, run.ok, patch.ok)
    assert isinstance(staged, Ok)
    assert staged.ok == run.ok.path / "promotion.patch"
    assert (staged.ok.stat().st_mode & 0o777) == 0o600
    assert (run.ok.path.stat().st_mode & 0o777) == 0o700
    assert f"a/{rel}" in staged.ok.read_text(encoding="utf-8")
    assert skill.read_text(encoding="utf-8") == "# Before\n"

    other_root = tmp_path / "other-repo"
    other_root.mkdir()
    other_run = fs.confine_scratch_dir(other_root, "scratch/skill-eval/run-1", create=True)
    assert isinstance(other_run, Ok)
    cross_repo = stage_promotion_patch(fs, tmp_path, other_run.ok, patch.ok)
    assert isinstance(cross_repo, Error)
    assert isinstance(cross_repo.error, IsolationTamperError)


@pytest.mark.parametrize(
    "name", ["OPENAI_API_KEY", "ANTHROPIC_VERTEX_REGION", "COPILOT_PROVIDER_OVERRIDE"]
)
def test_subscription_env_checks_ambient_before_overlay(name: str) -> None:
    builder = ChildEnvBuilder()
    spec = ChildEnvSpec(
        ambient=HashTrieMap({"PATH": "/bin", name: "fixture"}), projected=HashTrieMap({name: ""})
    )
    result = builder.build_subscription_env(spec)
    assert isinstance(result, Error)
    assert isinstance(result.error, BillingGuardError)
    assert result.error.offending_vars == (name,)
    result = builder.build_subscription_env(
        ChildEnvSpec(ambient=HashTrieMap({name: "", "HOME": "/host", "PATH": "/bin"}))
    )
    assert result == Ok(HashTrieMap({"PATH": "/bin"}))


def test_api_key_env_requires_explicit_projection() -> None:
    keyring = make_fake_runtime_deps().keyring
    builder = ChildEnvBuilder()
    auth = ApiKeyAuth(
        api_key_ref="fixture",
        budget=FiniteBudget(max_tokens=Some(10)),
        api_key_env_var=Some("OPENAI_API_KEY"),
    )
    spec = ChildEnvSpec(ambient=HashTrieMap({"OTHER": "hidden", "OPENAI_API_KEY": "ambient"}))
    assert builder.build_api_key_env(spec, auth, keyring).is_error()
    keyring.keys["fixture"] = "synthetic"
    assert builder.build_api_key_env(spec, auth, keyring) == Ok(
        HashTrieMap({"OPENAI_API_KEY": "synthetic"})
    )


def test_proposer_verifies_body_and_suite_before_returning_rows() -> None:
    custody = make_fake_runtime_deps().custody
    vault = SecretVault(enable_detect_secrets=False)
    kid = custody.mint_campaign_key(parse_campaign_id("campaign"))
    assert isinstance(kid, Ok)
    task_id = parse_task_id("task")
    payload = HashTrieMap({"email": "opaque"})

    def sign(split: str):
        return sign_curation_record(custody, kid.ok, task_id=task_id, split=split, payload=payload)

    assert sign("holdout").is_error()
    assert sign("test").is_error()
    signed = sign("development")
    assert isinstance(signed, Ok)
    case = TrainEvalCase(task_id=task_id, prompt="prompt", content_sha256="a" * 64)
    suite = QuarantinedSuiteSplit(
        train_cases=(case,), test_quarantined_count=1, test_digest_sha256="b" * 64
    )
    result = verify_proposer_rows(custody, kid.ok, (signed.ok,), suite, vault)
    assert isinstance(result, Ok)
    assert result.ok.test_executions == 0
    row = result.ok.rows[0]
    assert isinstance(row, HashTrieMap)
    assert row["email"] == "[REDACTED_PII]"
    assert "provenance_header" not in row
    forged = CuratedRecord(
        task_id=task_id,
        split="train",
        payload=HashTrieMap({"email": "changed"}),
        provenance_header=signed.ok.provenance_header,
    )
    assert curate_verified_records(custody, kid.ok, (signed.ok, forged), vault).is_error()
    assert verify_proposer_rows(
        custody,
        kid.ok,
        (signed.ok,),
        QuarantinedSuiteSplit(test_quarantined_count=1, test_digest_sha256="a" * 64),
        vault,
    ).is_error()


def test_fakes_preserve_argv_boundaries_and_isolate_instances() -> None:
    deps = make_fake_runtime_deps()
    clock = deps.clock
    assert clock.wall_ns() == clock.mono_ns() == 0
    assert clock.utc_now().year == 1970
    command = SubprocessRequest(
        argv=("fixture", "one argument"),
        cwd=Path("/fixture"),
        env=HashTrieMap(),
        timeout_seconds=1.0,
    )
    assert deps.subprocess.run(command).is_error()
    result = SubprocessResult(
        returncode=0, stdout="ok", stderr="", timed_out=False, duration_ms=1.0
    )
    deps.subprocess.results[command.argv] = result
    assert deps.subprocess.run(command) == Ok(result)
    assert deps.subprocess.requests[-1].argv == ("fixture", "one argument")
    assert make_fake_runtime_deps().subprocess.run(command).is_error()
    deps.subprocess.executables["fixture"] = Path("/bin/fixture")
    assert deps.subprocess.which("fixture", path_env="/missing").is_error()
    assert deps.subprocess.which("fixture", path_env="/bin") == Ok(Path("/bin/fixture"))
    lease_spec = KeyringProjectionSpec(
        auth_mode="subscription", harness="claude", require_dbus_proxy=False
    )
    lease = KeyringProjectionLease(projected_env=HashTrieMap())
    deps.keyring.leases[lease_spec] = lease
    with deps.keyring.project_trial_keyring(lease_spec) as projected:
        assert projected == Ok(lease)
    trace = TrialTraceSummary(
        trial_id=parse_trial_id("trial"),
        campaign_id=parse_campaign_id("campaign"),
        arm_id=parse_arm_id("arm"),
        task_id=parse_task_id("task"),
        harness="claude",
        status="completed",
    )
    root = Path("/fixture")
    assert deps.telemetry.write_trial_trace(root, trace) == Ok(root / "trial.json")
    receipt = deps.telemetry.compact_campaign(root, (trace,))
    assert isinstance(receipt, Ok)
    assert receipt.ok.row_counts["traces"] == 1
    query = SqlQueryResult(backend="duckdb", columns=("count",), rows=((1,),))
    deps.telemetry.queries[(root, "select count")] = query
    assert deps.telemetry.query_readonly_sql(root, "select count") == Ok(query)
    assert deps.scrubber.scrub("fixture") == "[REDACTED_SECRET]"
    assert deps.scrubber.redacted_count == 1


def test_projected_child_paths_require_a_confined_root() -> None:
    root = Path("/trial")
    fs = make_fake_runtime_deps().fs
    spec = ChildEnvSpec(projected=HashTrieMap({"HOME": "/trial/home"}))
    assert ChildEnvBuilder().build_subscription_env(spec).is_error()
    builder = ChildEnvBuilder(fs=fs, trial_root=root)
    assert builder.build_subscription_env(spec) == Ok(HashTrieMap({"HOME": "/trial/home"}))
    fs.symlinks.add(root / "home")
    assert builder.build_subscription_env(spec).is_error()


@pytest.mark.parametrize(
    "path",
    [
        "skills/demo/SKILL.md",
        "skills/demo/skill with space.md",
        "skills/demo/文書.md",
        "plugins/alpha/skills/demo/SKILL.md",
    ],
)
def test_git_accepts_canonical_patch_with_missing_final_lf(tmp_path: Path, path: str) -> None:
    git = which("git")
    assert git is not None
    before, after = "first\r\nlast", "changed\r\nlast\n"
    target = tmp_path / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(before.encode())
    patch = render_unified_skill_patch(make_fake_runtime_deps().fs, tmp_path, path, before, after)
    assert isinstance(patch, Ok)
    assert " 100644\n" in patch.ok.diff
    result = subprocess.run(
        [git, "apply", "--no-index", "--check", "-"],
        input=patch.ok.diff.encode(),
        cwd=tmp_path,
        capture_output=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr


def test_latch_runs_remaining_cleanup_after_hook_error() -> None:
    latch = CampaignAbortLatch()
    calls: list[str] = []

    def fail() -> int:
        calls.append("first")
        raise OSError("synthetic")

    def finish() -> int:
        calls.append("second")
        return 0

    latch.register_termination_hook(fail)
    latch.register_termination_hook(finish)
    reason = BillingGuardError(
        reason_code="billing_guard", message=static_redacted_literal("Billing violation")
    )
    with pytest.raises(OSError, match="synthetic"):
        latch.trip(reason)
    assert calls == ["first", "second"]
    assert latch.check() == Error(reason)
