"""One campaign-wide solver using catalog argv, a launch budget and an abort latch."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from expression import Error, Ok, Some
from rpds import HashTrieMap

from artagon_eval_core.domain.billing import enforce_subscription_no_metered_env
from artagon_eval_core.domain.capability import HarnessCapability
from artagon_eval_core.domain.errors import (
    BillingGuardError,
    EvalResult,
    MultiplexerError,
    QuotaCensoredError,
)
from artagon_eval_core.domain.model_spec import parse_optional_model_id
from artagon_eval_core.domain.primitives import RedactedStr, static_redacted_literal
from artagon_eval_core.domain.schedule import detect_quota_censoring
from artagon_eval_core.domain.types import PersistentMap
from artagon_eval_core.plugins.contracts import AdapterRuntimeDeps, OptimizerRequest
from artagon_eval_core.ports.effects import SubprocessRequest, SubprocessResult
from artagon_eval_core.runtime.child_env import ChildEnvBuilder, ChildEnvSpec
from artagon_eval_core.runtime.latch import CampaignAbortLatch, LaunchBudget
from artagon_eval_core.shell.transcript import DecodedTranscript, decode_transcript
from artagon_eval_evoskill._common import tamper
from artagon_eval_evoskill.sandbox import KernelSandbox, admit_sandbox
from artagon_eval_evoskill.subscription import with_subscription

_TRUSTED_PATH = "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"
_AGENT = (
    b"---\nname: evo-text\ndescription: Text-only evaluator\nmainAgent: true\nsubagent: false\n"
    b"inheritMcp: false\ntools: []\n---\nRespond directly.\n"
)


class TrialSolver(Protocol):
    def solve(self, prompt: str, workspace: Path, *, edit: bool) -> EvalResult[RedactedStr]: ...


def _tool_flags(cap: HarnessCapability, tools: bool) -> EvalResult[tuple[str, ...]]:
    if tools:
        return Ok(cap.headless.base_flags)
    if not cap.reflect_no_tools.supported or cap.reflect_no_tools.read_only_requires_sandbox:
        return Error(tamper("tool_free_profile_missing"))
    extra = ("--agent", "evo-text") if cap.harness == "agy" else ()
    return Ok(cap.reflect_no_tools.base_flags + extra)


def model_arguments(raw: str, flag: str) -> EvalResult[tuple[str, ...]]:
    model = parse_optional_model_id(raw)
    if isinstance(model, Error):
        return Error(model.error)
    if isinstance(model.ok, Some) and model.ok.value.startswith("-"):
        return Error(tamper("invalid_solver_model_flag"))
    return Ok(model.ok.map(lambda v: (flag, v)).default_value(()))


def _decoded(value: DecodedTranscript, tools: bool) -> EvalResult[RedactedStr]:
    if value.skipped_lines or (value.tool_calls and not tools):
        return Error(tamper("unexpected_solver_transcript"))
    if tools and value.tool_calls and value.final_output_text.is_none():
        return Ok(static_redacted_literal(""))
    return value.final_output_text.to_result(tamper("missing_solver_output"))


@dataclass(frozen=True, slots=True)
class CliSolver:
    request: OptimizerRequest
    deps: AdapterRuntimeDeps
    capability: HarnessCapability
    ambient: PersistentMap[str, str]
    budget: LaunchBudget
    latch: CampaignAbortLatch

    def _argv(self, cli: Path, prompt: str, tools: bool) -> EvalResult[tuple[str, ...]]:
        flags = _tool_flags(self.capability, tools)
        if isinstance(flags, Error):
            return Error(flags.error)
        head = self.capability.headless
        model_args = model_arguments(self.request.model.default_value(""), head.model_flag)
        if isinstance(model_args, Error):
            return Error(model_args.error)
        effort = self.request.effort.bind(
            lambda v: head.effort_flag.map(lambda flag: (flag, v))
        ).default_value(())
        tail = head.prompt_flag.map(lambda flag: (flag, prompt)).default_value(("--", prompt))
        return Ok((str(cli), *head.subcommand, *flags.ok, *model_args.ok, *effort, *tail))

    def _env(self, ws: Path, tools: bool) -> EvalResult[PersistentMap[str, str]]:
        home = ws / "home"
        fs = self.deps.fs
        made = fs.create_private_dir_0700(home)
        if isinstance(made, Error):
            return Error(made.error)
        if self.request.harness == "agy" and not tools:
            directory = home / ".gemini" / "config" / "agents" / "evo-text"
            made_agent = fs.create_private_dir_0700(directory).bind(
                lambda p: fs.atomic_write_0600(p / "agent.md", _AGENT)
            )
            if isinstance(made_agent, Error):
                return Error(made_agent.error)
        projection = HashTrieMap({"HOME": str(home), "TMPDIR": str(home), "PATH": _TRUSTED_PATH})
        # No host configuration, plugins, helpers or credential-bearing files in a trial.
        return ChildEnvBuilder(fs=fs, trial_root=ws).build_subscription_env(
            ChildEnvSpec(projected=projection)
        )

    def _output(self, result: SubprocessResult, tools: bool) -> EvalResult[RedactedStr]:
        scrubber = self.deps.scrubber
        _ = scrubber.scrub(result.stdout)
        diagnostic = scrubber.scrub(result.stderr)
        quota = detect_quota_censoring(
            result.returncode, result.stdout, result.stderr, allow_zero_exit_explicit_error=True
        )
        if quota.censored or result.returncode == 7:
            return Error(QuotaCensoredError(reason_code="solver_quota", message=diagnostic))
        if result.returncode == 4:
            return Error(BillingGuardError(reason_code="solver_billing", message=diagnostic))
        if result.returncode == 5:
            return Error(tamper("solver_isolation_failed"))
        if result.timed_out or result.returncode:
            return Error(MultiplexerError(reason_code="solver_process_failed", message=diagnostic))
        return decode_transcript(self.request.harness, result.stdout, scrubber).bind(
            lambda decoded: _decoded(decoded, tools)
        )

    def _run(
        self, cli: Path, prompt: str, ws: Path, tools: bool, sandbox: KernelSandbox | None
    ) -> EvalResult[RedactedStr]:
        args = self._argv(cli, prompt, tools)
        if isinstance(args, Error):
            return Error(args.error)
        command = sandbox.wrap(args.ok) if sandbox else args.ok

        def launch(env: PersistentMap[str, str]) -> EvalResult[RedactedStr]:
            job = SubprocessRequest(argv=command, cwd=ws, env=env, timeout_seconds=180.0)
            return (
                self.budget.consume()
                .bind(lambda _: self.latch.check())
                .bind(lambda _: self.deps.subprocess.run(job))
                .bind(lambda raw: self._output(raw, tools))
            )

        env = self._env(ws, tools)
        if sandbox is not None:
            return env.bind(launch)
        return env.bind(
            lambda isolated: with_subscription(
                self.request.harness, self.deps, self.ambient, isolated, launch
            )
        )

    def _trial(self, cli: Path, prompt: str, ws: Path, edit: bool) -> EvalResult[RedactedStr]:
        if self.request.os_sandbox_active:
            return admit_sandbox(self.deps, ws, cli).bind(
                lambda sandbox: self._run(cli, prompt, ws, edit, sandbox)
            )
        if not self.request.allow_unsandboxed_candidates:
            return Error(tamper("sandbox_required"))
        # The catalog disables the Codex shell, but cannot disable all workspace tools.
        if self.request.harness == "codex":
            return Error(tamper("unverified_tool_free_profile"))
        return self._run(cli, prompt, ws, False, None)

    def solve(self, prompt: str, workspace: Path, *, edit: bool) -> EvalResult[RedactedStr]:
        result = (
            self.latch.check()
            .bind(lambda _: enforce_subscription_no_metered_env(self.ambient))
            .bind(
                lambda _: self.deps.subprocess.which(self.request.harness, path_env=_TRUSTED_PATH)
            )
            .bind(lambda cli: self._trial(cli.resolve(), prompt, workspace, edit))
        )
        if isinstance(result, Error):
            self.latch.trip(result.error)
            return Error(result.error)
        return self.latch.check().map(lambda _: result.ok)
