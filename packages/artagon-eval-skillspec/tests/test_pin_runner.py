"""Offline tests for the pinned SkillSpec runner, pin verifier, and benchmark adapter.

Every test uses in-memory fake ports from the shared `support` fixture. No test spawns a process.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from expression import Error, Ok
from hypothesis import assume, given, strategies as st
from rpds import HashTrieMap

from artagon_eval_core.domain.billing import METERED_BILLING_ENV_VARS
from artagon_eval_core.domain.errors import (
    BillingGuardError,
    EvalError,
    EvalResult,
    NormativeExitCode,
    SchemaUsageError,
)
from artagon_eval_core.domain.primitives import parse_campaign_id, static_redacted_literal
from artagon_eval_core.plugins.contracts import (
    AdapterRuntimeDeps,
    BenchmarkReceipt,
    BenchmarkRequest,
    SkillSpecBenchmarkParams,
    WazaBenchmarkParams,
)
from artagon_eval_core.ports.fakes import FakePortsBundle
from artagon_eval_core.runtime.latch import CampaignAbortLatch, LaunchBudget
from artagon_eval_skillspec.pin_manifest import ToolPinManifest, parse_pin_manifest
from artagon_eval_skillspec.pin_runner import SkillSpecRuntime, run_pinned_benchmark
from artagon_eval_skillspec.pin_verify import (
    LaunchContext,
    PinnedBinary,
    authorize_command,
    run_skillspec_command,
    spawn,
    subcommand_key,
    verify_pinned_binary,
)
from artagon_eval_skillspec.plugin import SkillSpecBenchmarkAdapter

if TYPE_CHECKING:
    from conftest import Support

MAX_LAUNCHES: int = 4
ALLOWED_KEYS: tuple[str, ...] = ("doctor", "boundary assess", "boundary check", "index", "route")
SUBCOMMANDS: tuple[str, ...] = ("validate", "boundary", "route")
EXPECTED_LAUNCHES: dict[str, int] = {"validate": 2, "boundary": 3, "route": 2}
REFUSED_TAILS: tuple[tuple[str, ...], ...] = (
    ("install",),
    ("pull", "https://example.invalid/x"),
    ("update",),
    ("hook",),
    ("router",),
    ("boundary", "guard"),
    ("boundary", "guard", "install"),
    ("visibility",),
)
UNKNOWN_TAILS: tuple[tuple[str, ...], ...] = (
    ("compile",),
    ("boundary",),
    ("boundary", "emit"),
    ("--help",),
    ("Install",),
    ("doctor ",),
)
INVALID_TAILS: tuple[tuple[str, ...], ...] = (
    (),
    ("",),
    ("doctor\0",),
    ("doctor", "a\0b"),
)


def _ok[T](result: EvalResult[T]) -> T:
    assert isinstance(result, Ok), f"expected Ok, got {result!r}"
    return result.ok


def _err[T](result: EvalResult[T]) -> EvalError:
    assert isinstance(result, Error), "expected Error, got Ok"
    return result.error


def _manifest(support: Support) -> ToolPinManifest:
    return _ok(parse_pin_manifest(support.pin_text()))


def _ctx(
    support: Support,
    deps: AdapterRuntimeDeps,
    *,
    budget: int = MAX_LAUNCHES,
    env: Mapping[str, str] | None = None,
    latch: CampaignAbortLatch | None = None,
) -> LaunchContext:
    return LaunchContext(
        deps=deps,
        env=HashTrieMap(dict(support.clean_env() if env is None else env)),
        cwd=support.repo_root,
        latch=CampaignAbortLatch() if latch is None else latch,
        budget=LaunchBudget(budget),
    )


def _adapter(
    support: Support, ambient: Callable[[], Mapping[str, str]] | None = None
) -> SkillSpecBenchmarkAdapter:
    provider = support.clean_env if ambient is None else ambient
    return SkillSpecBenchmarkAdapter(ambient_env=provider, platform_key=lambda: support.platform)


def _plan(support: Support, subcommand: str) -> tuple[tuple[str, ...], ...]:
    skill_dir = str(support.repo_root / support.skill_rel)
    if subcommand == "validate":
        return (("doctor", skill_dir),)
    if subcommand == "boundary":
        return (
            ("boundary", "assess", skill_dir),
            ("boundary", "check", "--against", "HEAD", support.skill_rel),
        )
    if subcommand == "route":
        return (("route", Path(support.skill_rel).name),)
    msg = f"unknown subcommand in test plan: {subcommand!r}"
    raise ValueError(msg)


def _arm_happy(
    support: Support, bundle: FakePortsBundle, subcommand: str
) -> tuple[tuple[str, ...], ...]:
    support.install_pin(bundle)
    support.install_binary(bundle)
    tails = _plan(support, subcommand)
    for tail in tails:
        support.script(bundle, tail)
    return tails


def _run_happy(support: Support, subcommand: str) -> BenchmarkReceipt:
    bundle, deps = support.ports()
    _ = _arm_happy(support, bundle, subcommand)
    return _ok(_adapter(support).run_benchmark(support.benchmark_request(subcommand), deps))


def _params(request: BenchmarkRequest) -> SkillSpecBenchmarkParams:
    if not isinstance(request.params, SkillSpecBenchmarkParams):
        msg = "expected SkillSpec benchmark params"
        raise TypeError(msg)
    return request.params


def _assert_billing_refusal(support: Support, name: str) -> None:
    bundle, deps = support.ports()
    ambient = {**support.clean_env(), name: "sk-live-VALUE-123"}
    result = _adapter(support, ambient=lambda: ambient).run_benchmark(
        support.benchmark_request("validate"), deps
    )
    error = _err(result)
    assert isinstance(error, BillingGuardError)
    assert error.kind == "billing_guard"
    assert error.exit_code == NormativeExitCode.BILLING_GUARD
    assert error.reason_code == "subscription_forbids_metered_env"
    assert name in error.offending_vars
    assert "sk-live-VALUE-123" not in error.model_dump_json()
    assert bundle.subprocess.requests == []


# A. Refused subcommands fail closed before any spawn.


@pytest.mark.parametrize("tokens", REFUSED_TAILS)
def test_refused_subcommand_fails_closed_before_spawn(
    support: Support, tokens: tuple[str, ...]
) -> None:
    bundle, deps = support.ports()
    support.install_binary(bundle)
    manifest = _manifest(support)
    ctx = _ctx(support, deps)
    binary = _ok(verify_pinned_binary(ctx, manifest, support.platform))
    bundle.subprocess.requests.clear()

    error = _err(run_skillspec_command(ctx, binary, tokens, 5.0))

    assert error.kind == "isolation_tamper"
    assert error.exit_code == NormativeExitCode.ISOLATION_TAMPER
    assert error.reason_code == "skillspec_subcommand_refused"
    assert bundle.subprocess.requests == []
    assert isinstance(authorize_command(manifest, tokens), Error)


# B. Unknown and invalid argv fail closed before any spawn.


@pytest.mark.parametrize("tokens", UNKNOWN_TAILS)
def test_unknown_subcommand_fails_closed_before_spawn(
    support: Support, tokens: tuple[str, ...]
) -> None:
    bundle, deps = support.ports()
    support.install_binary(bundle)
    manifest = _manifest(support)
    ctx = _ctx(support, deps)
    binary = _ok(verify_pinned_binary(ctx, manifest, support.platform))
    bundle.subprocess.requests.clear()

    error = _err(run_skillspec_command(ctx, binary, tokens, 5.0))

    assert error.reason_code == "skillspec_subcommand_unknown"
    assert bundle.subprocess.requests == []


@pytest.mark.parametrize("tokens", INVALID_TAILS)
def test_invalid_argv_fails_closed_before_spawn(support: Support, tokens: tuple[str, ...]) -> None:
    bundle, deps = support.ports()
    support.install_binary(bundle)
    manifest = _manifest(support)
    ctx = _ctx(support, deps)
    binary = _ok(verify_pinned_binary(ctx, manifest, support.platform))
    bundle.subprocess.requests.clear()

    error = _err(run_skillspec_command(ctx, binary, tokens, 5.0))

    assert error.reason_code == "skillspec_argv_invalid"
    assert bundle.subprocess.requests == []


# C. Allowlist properties.


@pytest.mark.property
@given(tokens=st.lists(st.text(max_size=16), min_size=1, max_size=4).map(tuple))
def test_property_non_allowlisted_argv_never_spawns(
    support: Support, tokens: tuple[str, ...]
) -> None:
    manifest = _manifest(support)
    assume(subcommand_key(tokens) not in manifest.allowed_subcommands)
    bundle, deps = support.ports()
    binary = PinnedBinary(
        path=support.binary_path,
        sha256=support.test_digest,
        platform=support.platform,
        manifest=manifest,
        staging_dir=support.repo_root,
    )

    assert isinstance(authorize_command(manifest, tokens), Error)
    assert isinstance(run_skillspec_command(_ctx(support, deps), binary, tokens, 5.0), Error)
    assert bundle.subprocess.requests == []


@pytest.mark.property
@given(
    key=st.sampled_from(ALLOWED_KEYS),
    extra=st.lists(
        st.text(min_size=1, alphabet=st.characters(blacklist_characters="\x00")),
        max_size=4,
    ),
)
def test_property_allowlisted_argv_is_authorized_unchanged(
    support: Support, key: str, extra: list[str]
) -> None:
    manifest = _manifest(support)
    tokens = (*key.split(" "), *extra)

    assert _ok(authorize_command(manifest, tuple(tokens))) == tuple(tokens)


def test_allowlist_constant_matches_pin(support: Support) -> None:
    assert frozenset(ALLOWED_KEYS) == frozenset(_manifest(support).allowed_subcommands)


# D. Subcommand keys.


@pytest.mark.parametrize(
    ("tokens", "expected"),
    [
        (("doctor", "x"), "doctor"),
        (("boundary", "assess", "x"), "boundary assess"),
        (("boundary",), "boundary"),
        ((), ""),
    ],
)
def test_subcommand_key(tokens: tuple[str, ...], expected: str) -> None:
    assert subcommand_key(tokens) == expected


# E. Binary digest and version verification.


def test_verify_accepts_matching_digest_and_version(support: Support) -> None:
    bundle, deps = support.ports()
    support.install_pin(bundle)
    support.install_binary(bundle)

    binary = _ok(verify_pinned_binary(_ctx(support, deps), _manifest(support), support.platform))

    assert binary.path != support.binary_path
    assert binary.path.name == support.binary_path.name
    assert binary.sha256 == hashlib.sha256(support.binary_bytes).hexdigest()
    assert [r.argv for r in bundle.subprocess.requests] == [(str(support.binary_path), "--version")]


def test_sha_mismatch_rejected_before_version_probe(support: Support) -> None:
    bundle, deps = support.ports()
    support.install_binary(bundle, data=b"tampered")

    error = _err(verify_pinned_binary(_ctx(support, deps), _manifest(support), support.platform))

    assert error.kind == "isolation_tamper"
    assert error.reason_code == "skillspec_binary_sha256_mismatch"
    assert bundle.subprocess.requests == []


@pytest.mark.property
@given(data=st.binary(max_size=128))
def test_property_any_other_bytes_fail_digest(support: Support, data: bytes) -> None:
    assume(data != support.binary_bytes)
    bundle, deps = support.ports()
    support.install_binary(bundle, data=data)

    error = _err(verify_pinned_binary(_ctx(support, deps), _manifest(support), support.platform))

    assert error.reason_code == "skillspec_binary_sha256_mismatch"
    assert bundle.subprocess.requests == []


def test_unpinned_platform_rejected_without_request(support: Support) -> None:
    bundle, deps = support.ports()
    support.install_binary(bundle)

    error = _err(verify_pinned_binary(_ctx(support, deps), _manifest(support), "freebsd-riscv64"))

    assert error.reason_code == "skillspec_platform_unpinned"
    assert bundle.subprocess.requests == []


@pytest.mark.parametrize(
    "version_stdout",
    ["skillspec 0.2.1\n", "skillspec 0.2.20\n", "xskillspec 0.2.2\n", ""],
)
def test_version_mismatch_rejected(support: Support, version_stdout: str) -> None:
    bundle, deps = support.ports()
    support.install_binary(bundle, version_stdout=version_stdout)

    error = _err(verify_pinned_binary(_ctx(support, deps), _manifest(support), support.platform))

    assert error.reason_code == "skillspec_version_mismatch"
    assert len(bundle.subprocess.requests) == 1


def test_nonzero_version_exit_rejected(support: Support) -> None:
    bundle, deps = support.ports()
    support.install_binary(bundle, version_returncode=1)

    error = _err(verify_pinned_binary(_ctx(support, deps), _manifest(support), support.platform))

    assert error.reason_code == "skillspec_version_mismatch"


def test_timed_out_version_probe_rejected(support: Support) -> None:
    bundle, deps = support.ports()
    support.install_binary(bundle)
    bundle.subprocess.results[(str(support.binary_path), "--version")] = support.result(
        stdout="skillspec 0.2.2\n", timed_out=True
    )

    error = _err(verify_pinned_binary(_ctx(support, deps), _manifest(support), support.platform))

    assert error.reason_code == "skillspec_version_mismatch"


@pytest.mark.property
@given(
    a=st.integers(min_value=0, max_value=99),
    b=st.integers(min_value=0, max_value=99),
    c=st.integers(min_value=0, max_value=99),
)
def test_property_other_version_triples_rejected(support: Support, a: int, b: int, c: int) -> None:
    assume((a, b, c) != (0, 2, 2))
    bundle, deps = support.ports()
    support.install_binary(bundle, version_stdout=f"skillspec {a}.{b}.{c}\n")

    error = _err(verify_pinned_binary(_ctx(support, deps), _manifest(support), support.platform))

    assert error.reason_code == "skillspec_version_mismatch"


def test_missing_binary_is_adapter_unavailable(support: Support) -> None:
    bundle, deps = support.ports()

    error = _err(verify_pinned_binary(_ctx(support, deps), _manifest(support), support.platform))

    assert error.kind == "adapter_unavailable"
    assert error.exit_code == NormativeExitCode.ADAPTER_UNAVAILABLE
    assert error.reason_code == "skillspec_binary_missing"
    assert bundle.subprocess.requests == []


def test_symlinked_binary_rejected_without_version_probe(support: Support) -> None:
    bundle, deps = support.ports()
    support.install_binary(bundle)
    bundle.fs.symlinks.add(support.binary_path)

    error = _err(verify_pinned_binary(_ctx(support, deps), _manifest(support), support.platform))

    assert error.kind == "isolation_tamper"
    assert bundle.subprocess.requests == []


def test_binary_not_on_child_path_is_missing(support: Support) -> None:
    bundle, deps = support.ports()
    support.install_binary(bundle)
    ctx = _ctx(support, deps, env={"PATH": "/usr/bin", "HOME": "/home/tester"})

    error = _err(verify_pinned_binary(ctx, _manifest(support), support.platform))

    assert error.reason_code == "skillspec_binary_missing"
    assert bundle.subprocess.requests == []


# F. Billing-env refusal through the adapter.


@pytest.mark.parametrize(
    "name",
    [
        "ANTHROPIC_API_KEY",
        "OPENAI_API_KEY",
        "GEMINI_API_KEY",
        "CODEX_API_KEY",
        "OPENROUTER_API_KEY",
        "COPILOT_PROVIDER_FOO",
    ],
)
def test_metered_env_refused_before_spawn(support: Support, name: str) -> None:
    _assert_billing_refusal(support, name)


@pytest.mark.property
@given(name=st.sampled_from(METERED_BILLING_ENV_VARS))
def test_property_any_metered_env_refused_before_spawn(support: Support, name: str) -> None:
    _assert_billing_refusal(support, name)


# G. Clean child environment.


def test_child_env_excludes_host_secrets_and_home(support: Support) -> None:
    bundle, deps = support.ports()
    _ = _arm_happy(support, bundle, "validate")
    ambient = {**support.clean_env(), "MY_PRIVATE_TOKEN": "s3cret"}

    _ = _ok(
        _adapter(support, ambient=lambda: ambient).run_benchmark(
            support.benchmark_request("validate"), deps
        )
    )

    assert len(bundle.subprocess.requests) == 2
    for request in bundle.subprocess.requests:
        assert "PATH" in request.env
        assert "HOME" not in request.env
        assert "MY_PRIVATE_TOKEN" not in request.env
        assert request.cwd == support.repo_root


# H. Happy paths through the adapter.


@pytest.mark.parametrize("subcommand", SUBCOMMANDS)
def test_happy_path_receipt_and_argv(support: Support, subcommand: str) -> None:
    bundle, deps = support.ports()
    tails = _arm_happy(support, bundle, subcommand)

    receipt = _ok(_adapter(support).run_benchmark(support.benchmark_request(subcommand), deps))

    binary = str(support.binary_path)
    expected_argv = [(binary, "--version"), *[(binary, *tail) for tail in tails]]
    assert receipt.adapter_name == "skillspec"
    assert receipt.plumbing_only is True
    assert receipt.splits_executed == ()
    assert receipt.cli_launches_used == EXPECTED_LAUNCHES[subcommand]
    assert [r.argv for r in bundle.subprocess.requests] == expected_argv
    assert receipt.summary_metrics["passed"] is True


# I. Failed steps still return Ok with passed False.


@pytest.mark.parametrize(
    "failure",
    [{"returncode": 1}, {"timed_out": True}],
    ids=["nonzero_exit", "timed_out"],
)
def test_failed_step_reports_passed_false(support: Support, failure: dict[str, object]) -> None:
    bundle, deps = support.ports()
    support.install_pin(bundle)
    support.install_binary(bundle)
    skill_dir = str(support.repo_root / support.skill_rel)
    support.script(bundle, ("doctor", skill_dir), **failure)

    receipt = _ok(_adapter(support).run_benchmark(support.benchmark_request("validate"), deps))

    assert receipt.summary_metrics["passed"] is False


# J. Output scrubbing.


def test_step_output_is_scrubbed(support: Support) -> None:
    bundle, deps = support.ports()
    support.install_pin(bundle)
    support.install_binary(bundle)
    skill_dir = str(support.repo_root / support.skill_rel)
    support.script(bundle, ("doctor", skill_dir), stdout="token sk-live-SECRET-999\n")

    receipt = _ok(_adapter(support).run_benchmark(support.benchmark_request("validate"), deps))

    assert "sk-live-SECRET-999" not in receipt.model_dump_json()
    assert bundle.scrubber.redacted_count > 0


# K. Unscripted subcommand.


def test_unscripted_subcommand_returns_error(support: Support) -> None:
    bundle, deps = support.ports()
    support.install_pin(bundle)
    support.install_binary(bundle)

    result = _adapter(support).run_benchmark(support.benchmark_request("validate"), deps)

    assert isinstance(result, Error)
    assert len(bundle.subprocess.requests) == 2


# L. Abort latch.


def test_tripped_latch_blocks_run_before_any_spawn(support: Support) -> None:
    bundle, deps = support.ports()
    support.install_pin(bundle)
    support.install_binary(bundle)
    latch = CampaignAbortLatch()
    latch.trip(
        SchemaUsageError(
            reason_code="prior_failure",
            message=static_redacted_literal("Earlier failure"),
        )
    )
    request = support.benchmark_request("validate")
    runtime = SkillSpecRuntime(
        ambient_env=support.clean_env,
        platform_key=lambda: support.platform,
        latch=latch,
    )

    error = _err(run_pinned_benchmark(request, _params(request), deps, runtime))

    assert error.reason_code == "prior_failure"
    assert bundle.subprocess.requests == []


def test_latch_tracks_failure_and_success(support: Support) -> None:
    request = support.benchmark_request("validate")

    failing_bundle, failing_deps = support.ports()
    support.install_pin(failing_bundle)
    support.install_binary(failing_bundle, data=b"tampered")
    failing_latch = CampaignAbortLatch()
    failing_runtime = SkillSpecRuntime(
        ambient_env=support.clean_env,
        platform_key=lambda: support.platform,
        latch=failing_latch,
    )
    _ = run_pinned_benchmark(request, _params(request), failing_deps, failing_runtime)

    ok_bundle, ok_deps = support.ports()
    _ = _arm_happy(support, ok_bundle, "validate")
    ok_latch = CampaignAbortLatch()
    ok_runtime = SkillSpecRuntime(
        ambient_env=support.clean_env,
        platform_key=lambda: support.platform,
        latch=ok_latch,
    )
    _ = _ok(run_pinned_benchmark(request, _params(request), ok_deps, ok_runtime))

    assert failing_latch.is_tripped is True
    assert ok_latch.is_tripped is False


# M. Launch budget.


def test_zero_launch_budget_blocks_spawn(support: Support) -> None:
    bundle, deps = support.ports()
    support.install_binary(bundle)
    ctx = _ctx(support, deps, budget=0)

    error = _err(spawn(ctx, (str(support.binary_path), "--version"), 5.0))

    assert error.kind == "billing_guard"
    assert error.reason_code == "launch_budget_exhausted"
    assert bundle.subprocess.requests == []


def test_one_launch_budget_allows_probe_then_blocks_second_launch(support: Support) -> None:
    bundle, deps = support.ports()
    support.install_pin(bundle)
    support.install_binary(bundle)
    ctx = _ctx(support, deps, budget=1)
    binary = _ok(verify_pinned_binary(ctx, _manifest(support), support.platform))

    error = _err(run_skillspec_command(ctx, binary, ("doctor", "x"), 5.0))

    assert error.reason_code == "launch_budget_exhausted"
    assert ctx.budget.remaining == 0
    assert [r.argv for r in bundle.subprocess.requests] == [(str(support.binary_path), "--version")]


# N. Option-like skill directories.


@pytest.mark.parametrize("skill_rel_dir", ["-rf/skill", "skills/-x"])
def test_option_like_skill_dir_rejected_without_spawn(support: Support, skill_rel_dir: str) -> None:
    bundle, deps = support.ports()
    support.install_pin(bundle)
    support.install_binary(bundle)
    request = support.benchmark_request("validate", skill_rel_dir=skill_rel_dir)

    error = _err(_adapter(support).run_benchmark(request, deps))

    assert error.kind == "schema_usage"
    assert error.reason_code == "skill_rel_dir_option_like"
    assert bundle.subprocess.requests == []


# O. Pin problems through the adapter.


def test_missing_pin_is_schema_usage(support: Support) -> None:
    bundle, deps = support.ports()
    support.install_binary(bundle)

    error = _err(_adapter(support).run_benchmark(support.benchmark_request("validate"), deps))

    assert error.kind == "schema_usage"
    assert bundle.subprocess.requests == []


def test_symlinked_pin_is_schema_usage(support: Support) -> None:
    bundle, deps = support.ports()
    support.install_pin(bundle)
    support.install_binary(bundle)
    bundle.fs.symlinks.add(support.repo_root / support.pin_rel)

    error = _err(_adapter(support).run_benchmark(support.benchmark_request("validate"), deps))

    assert error.kind == "schema_usage"
    assert bundle.subprocess.requests == []


def test_malformed_pin_json_is_schema_usage(support: Support) -> None:
    bundle, deps = support.ports()
    support.install_pin(bundle, text='{"schema": ')
    support.install_binary(bundle)

    error = _err(_adapter(support).run_benchmark(support.benchmark_request("validate"), deps))

    assert error.kind == "schema_usage"
    assert bundle.subprocess.requests == []


def test_pin_digest_drift_is_isolation_tamper(support: Support) -> None:
    bundle, deps = support.ports()
    doc: dict[str, object] = json.loads(support.pin_text())
    doc["artifacts"] = {
        "darwin-arm64": "b" * 64,
        support.platform: hashlib.sha256(support.binary_bytes).hexdigest(),
    }
    support.install_pin(bundle, text=json.dumps(doc))
    support.install_binary(bundle)

    error = _err(_adapter(support).run_benchmark(support.benchmark_request("validate"), deps))

    assert error.kind == "isolation_tamper"
    assert error.reason_code == "skillspec_pin_drift"
    assert bundle.subprocess.requests == []


# P. Waza params are not accepted by the SkillSpec adapter.


def test_waza_params_rejected_by_skillspec_adapter(support: Support) -> None:
    bundle, deps = support.ports()
    request = BenchmarkRequest(
        campaign_id=parse_campaign_id("run-1"),
        run_dir=support.run_dir(),
        params=WazaBenchmarkParams(eval_yaml_rel="evals/eval.yaml"),
    )

    error = _err(_adapter(support).run_benchmark(request, deps))

    assert error.kind == "schema_usage"
    assert error.reason_code == "unsupported_benchmark_params"
    assert bundle.subprocess.requests == []


# Q. Determinism.


@pytest.mark.property
@given(subcommand=st.sampled_from(SUBCOMMANDS))
def test_property_identical_runs_produce_equal_receipts(support: Support, subcommand: str) -> None:
    first = _run_happy(support, subcommand)
    second = _run_happy(support, subcommand)

    assert first == second
