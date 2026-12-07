"""Run the pinned read-only `skillspec` Rust CLI and emit a scrubbed plumbing receipt."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Final, assert_never

from expression import Error, Ok
from rpds import HashTrieMap

from artagon_eval_core.domain.errors import EvalResult
from artagon_eval_core.domain.primitives import RedactedJsonValue, static_redacted_literal
from artagon_eval_core.domain.types import PersistentMap
from artagon_eval_core.plugins.contracts import (
    AdapterRuntimeDeps,
    BenchmarkReceipt,
    BenchmarkRequest,
    SkillSpecBenchmarkParams,
)
from artagon_eval_core.ports.effects import SecretScrubberPort, SubprocessResult
from artagon_eval_core.runtime.child_env import ChildEnvBuilder, ChildEnvSpec
from artagon_eval_core.runtime.latch import CampaignAbortLatch, LaunchBudget
from artagon_eval_skillspec._common import (
    EnvProvider,
    PlatformProvider,
    host_environment,
    host_platform_key,
    repo_root_of,
    tamper,
    trip_if_fatal,
    usage,
)
from artagon_eval_skillspec.pin_manifest import ToolPinManifest, resolve_pin
from artagon_eval_skillspec.pin_verify import (
    LaunchContext,
    PinnedBinary,
    authorize_command,
    discard_staging,
    run_skillspec_command,
    subcommand_key,
    verify_pinned_binary,
)

STEP_TIMEOUT_SECONDS: Final = 120.0
# One version probe plus at most two read-only subcommands, with one spare launch.
MAX_BENCHMARK_LAUNCHES: Final = 4

type CommandPlan = tuple[tuple[str, ...], ...]
type StepMetrics = PersistentMap[str, RedactedJsonValue]


@dataclass(frozen=True, slots=True)
class SkillSpecRuntime:
    """Injectable host probes and a per-run abort latch for one benchmark call."""

    ambient_env: EnvProvider = host_environment
    platform_key: PlatformProvider = host_platform_key
    latch: CampaignAbortLatch = field(default_factory=CampaignAbortLatch)


def plan_commands(params: SkillSpecBenchmarkParams, skill_dir: Path) -> EvalResult[CommandPlan]:
    """Map the request subcommand onto read-only `skillspec` argv tails."""
    if params.skill_rel_dir.startswith("-") or skill_dir.name.startswith("-"):
        return Error(
            usage(
                "skill_rel_dir_option_like",
                static_redacted_literal("Skill directory must not look like a CLI option"),
            )
        )
    match params.subcommand:
        case "validate":
            return Ok((("doctor", str(skill_dir)),))
        case "boundary":
            return Ok(
                (
                    ("boundary", "assess", str(skill_dir)),
                    ("boundary", "check", "--against", "HEAD", params.skill_rel_dir),
                )
            )
        case "route":
            return Ok((("route", skill_dir.name),))
    assert_never(params.subcommand)


def _authorize_plan(manifest: ToolPinManifest, plan: CommandPlan) -> EvalResult[CommandPlan]:
    for tokens in plan:
        checked = authorize_command(manifest, tokens)
        if isinstance(checked, Error):
            return Error(checked.error)
    return Ok(plan)


def _step_metrics(
    scrubber: SecretScrubberPort, tokens: tuple[str, ...], result: SubprocessResult
) -> StepMetrics:
    entries: dict[str, RedactedJsonValue] = {
        "command": scrubber.scrub(subcommand_key(tokens)),
        "exit_code": result.returncode,
        "timed_out": result.timed_out,
        "duration_ms": result.duration_ms,
        "output_excerpt": scrubber.scrub_excerpt(
            stdout_text=result.stdout, stderr_text=result.stderr
        ),
    }
    return HashTrieMap(entries)


def _run_plan(
    ctx: LaunchContext, binary: PinnedBinary, plan: CommandPlan
) -> EvalResult[tuple[tuple[StepMetrics, bool], ...]]:
    steps: list[tuple[StepMetrics, bool]] = []
    for tokens in plan:
        result = run_skillspec_command(ctx, binary, tokens, STEP_TIMEOUT_SECONDS)
        if isinstance(result, Error):
            return Error(result.error)
        passed = result.ok.returncode == 0 and not result.ok.timed_out
        steps.append((_step_metrics(ctx.deps.scrubber, tokens, result.ok), passed))
    return Ok(tuple(steps))


def _receipt(
    ctx: LaunchContext,
    params: SkillSpecBenchmarkParams,
    binary: PinnedBinary,
    steps: tuple[tuple[StepMetrics, bool], ...],
) -> BenchmarkReceipt:
    scrub = ctx.deps.scrubber.scrub
    metrics: dict[str, RedactedJsonValue] = {
        "subcommand": scrub(params.subcommand),
        "tool_version": scrub(binary.manifest.version),
        "binary_sha256": scrub(binary.sha256),
        "platform": scrub(binary.platform),
        "passed": all(passed for _, passed in steps),
        "steps": tuple(step for step, _ in steps),
    }
    return BenchmarkReceipt(
        adapter_name="skillspec",
        plumbing_only=True,
        cli_launches_used=MAX_BENCHMARK_LAUNCHES - ctx.budget.remaining,
        splits_executed=(),
        summary_metrics=HashTrieMap(metrics),
    )


def _execute(
    ctx: LaunchContext,
    params: SkillSpecBenchmarkParams,
    manifest: ToolPinManifest,
    platform: str,
) -> EvalResult[BenchmarkReceipt]:
    def run_verified(plan: CommandPlan) -> EvalResult[BenchmarkReceipt]:
        def run(binary: PinnedBinary) -> EvalResult[BenchmarkReceipt]:
            steps = _run_plan(ctx, binary, plan)
            if not discard_staging(binary.staging_dir):
                return Error(
                    tamper(
                        "skillspec_binary_cleanup_failed",
                        static_redacted_literal("SkillSpec staged binary cleanup failed"),
                    )
                )
            return steps.map(lambda found: _receipt(ctx, params, binary, found))

        return verify_pinned_binary(ctx, manifest, platform).bind(run)

    # Authorize the whole plan before `which`, hashing, or any spawn.
    return (
        ctx.deps.fs.resolve_contained(ctx.cwd, params.skill_rel_dir)
        .bind(lambda skill_dir: plan_commands(params, skill_dir))
        .bind(lambda plan: _authorize_plan(manifest, plan))
        .bind(run_verified)
    )


def _run(
    request: BenchmarkRequest,
    params: SkillSpecBenchmarkParams,
    deps: AdapterRuntimeDeps,
    runtime: SkillSpecRuntime,
) -> EvalResult[BenchmarkReceipt]:
    repo_root = repo_root_of(request.run_dir)
    budget = LaunchBudget(MAX_BENCHMARK_LAUNCHES)

    def with_env(env: PersistentMap[str, str]) -> EvalResult[BenchmarkReceipt]:
        ctx = LaunchContext(deps=deps, env=env, cwd=repo_root, latch=runtime.latch, budget=budget)
        return resolve_pin(deps.fs, repo_root, params.pin_config_rel).bind(
            lambda manifest: _execute(ctx, params, manifest, runtime.platform_key())
        )

    spec = ChildEnvSpec(ambient=HashTrieMap(dict(runtime.ambient_env())))
    return (
        runtime.latch.check()
        .bind(lambda _: ChildEnvBuilder().build_subscription_env(spec))
        .bind(with_env)
    )


def run_pinned_benchmark(
    request: BenchmarkRequest,
    params: SkillSpecBenchmarkParams,
    deps: AdapterRuntimeDeps,
    runtime: SkillSpecRuntime,
) -> EvalResult[BenchmarkReceipt]:
    """Verify the pinned binary, run the mapped read-only subcommands, and scrub all output."""
    # A trip from any thread that shares this latch kills the active child process groups.
    runtime.latch.register_termination_hook(deps.subprocess.terminate_active_groups)
    result = _run(request, params, deps, runtime)
    if isinstance(result, Error):
        trip_if_fatal(runtime.latch, result.error)
    return result
