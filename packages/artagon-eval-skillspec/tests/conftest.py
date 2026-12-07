"""Shared offline fixtures for artagon-eval-skillspec tests (in-memory fake ports only)."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Final

import pytest
from expression import Error, Ok, Some
from rpds import HashTrieMap

from artagon_eval_core.domain.errors import EvalResult, QuotaCensoredError
from artagon_eval_core.domain.primitives import (
    ConfinedScratchPath,
    parse_campaign_id,
    parse_hmac_key_id,
    static_redacted_literal,
)
from artagon_eval_core.plugins.contracts import (
    AdapterRuntimeDeps,
    BenchmarkRequest,
    OptimizerRequest,
    QuarantinedOptimizerCorpus,
    QuarantinedTaskItem,
    SkillSpecBenchmarkParams,
)
from artagon_eval_core.ports.effects import SubprocessRequest, SubprocessResult
from artagon_eval_core.ports.fakes import (
    FakePortsBundle,
    FakeSubprocessPort,
    make_fake_runtime_deps,
)
from artagon_eval_skillspec.phase1_models import RepeatScore, RepeatScoreRequest

REPO_ROOT: Final = Path("/repo")
RUN_ID: Final = "run-1"
BINARY_PATH: Final = Path("/opt/tools/bin/skillspec")
BINARY_BYTES: Final = b"fake-skillspec-binary-0.2.2"
PLATFORM: Final = "linux-x86_64"
PIN_REL: Final = "configs/skillspec_pin.json"
SKILL_REL: Final = "skills/demo"
TEST_DIGEST: Final = "f" * 64
SEED_SKILL_MD: Final = (
    "---\nname: demo\ndescription: Demo skill for tests.\n---\n\n# Demo\n\nDo the thing.\n"
)
CANONICAL_PIN: Final[Mapping[str, object]] = {
    "schema": "artagon/tool-pin/v1",
    "tool": "skillspec",
    "crate": "skillspec",
    "version": "0.2.2",
    "license": "MIT OR Apache-2.0",
    "install_method": "cargo_install_locked_verified_artifact_map",
    "forbid_piped_install_scripts": True,
    "version_flag": "--version",
    "version_regex": "^skillspec\\s+0\\.2\\.2(?:\\s|$)",
    "allowed_subcommands": ["doctor", "boundary assess", "boundary check", "index", "route"],
    "refused_subcommands": [
        "install",
        "pull",
        "update",
        "hook",
        "router",
        "boundary guard",
        "visibility",
    ],
    "artifacts": {
        "darwin-arm64": "a71057952c335e690ae01ff934a63566cbd6768a66aa29c8ea3648c9bb01582a"
    },
}


class _StagedBinarySubprocessPort(FakeSubprocessPort):
    """Map staged executable paths to scripted fake results while recording real argv."""

    def run(self, request: SubprocessRequest) -> EvalResult[SubprocessResult]:
        if request.argv and Path(request.argv[0]).name in self.executables:
            original = self.executables[Path(request.argv[0]).name]
            return super().run(
                SubprocessRequest(
                    argv=(str(original), *request.argv[1:]),
                    cwd=request.cwd,
                    env=request.env,
                    timeout_seconds=request.timeout_seconds,
                )
            )
        return super().run(request)


@dataclass(slots=True)
class ScriptedScorer:
    """Deterministic offline scorer: per-intent repeat gains, with every request recorded."""

    gains: Mapping[str, tuple[int, ...]] = field(default_factory=dict)
    default_gain: int = 0
    fail_at_call: int | None = None
    requests: list[RepeatScoreRequest] = field(default_factory=list)

    def score_repeat(
        self, request: RepeatScoreRequest, deps: AdapterRuntimeDeps
    ) -> EvalResult[RepeatScore]:
        self.requests.append(request)
        if self.fail_at_call is not None and len(self.requests) == self.fail_at_call:
            return Error(
                QuotaCensoredError(
                    reason_code="scripted_scorer_failure",
                    message=static_redacted_literal("Scripted scorer failure"),
                )
            )
        scripted = self.gains.get(request.intent, ())
        gain = (
            scripted[request.repeat_index]
            if request.repeat_index < len(scripted)
            else self.default_gain
        )
        return Ok(RepeatScore(net_gain=gain))


@dataclass(frozen=True, slots=True)
class Support:
    """Stateless builders. Every call returns fresh objects, so Hypothesis may reuse it."""

    repo_root: Path = REPO_ROOT
    binary_path: Path = BINARY_PATH
    binary_bytes: bytes = BINARY_BYTES
    platform: str = PLATFORM
    pin_rel: str = PIN_REL
    skill_rel: str = SKILL_REL
    seed_skill_md: str = SEED_SKILL_MD
    test_digest: str = TEST_DIGEST

    def ports(self) -> tuple[FakePortsBundle, AdapterRuntimeDeps]:
        bundle = replace(make_fake_runtime_deps(), subprocess=_StagedBinarySubprocessPort())
        deps = AdapterRuntimeDeps(
            subprocess=bundle.subprocess,
            fs=bundle.fs,
            keyring=bundle.keyring,
            custody=bundle.custody,
            clock=bundle.clock,
            scrubber=bundle.scrubber,
        )
        return bundle, deps

    def clean_env(self) -> dict[str, str]:
        return {"PATH": f"{self.binary_path.parent}:/usr/bin", "HOME": "/home/tester"}

    def canonical_pin(self) -> dict[str, object]:
        """Fresh copy of the canonical `artagon/tool-pin/v1` document (darwin-arm64 only)."""
        doc: dict[str, object] = json.loads(json.dumps(CANONICAL_PIN))
        return doc

    def pin_document(self, **overrides: object) -> dict[str, object]:
        """Canonical pin plus a digest for the fake binary on the test platform."""
        doc: dict[str, object] = json.loads(json.dumps(CANONICAL_PIN))
        doc["artifacts"] = {
            **CANONICAL_PIN["artifacts"],  # type: ignore[dict-item]
            self.platform: hashlib.sha256(self.binary_bytes).hexdigest(),
        }
        doc.update(overrides)
        return doc

    def pin_text(self, **overrides: object) -> str:
        return json.dumps(self.pin_document(**overrides))

    def result(
        self, returncode: int = 0, stdout: str = "ok\n", stderr: str = "", timed_out: bool = False
    ) -> SubprocessResult:
        return SubprocessResult(
            returncode=returncode,
            stdout=stdout,
            stderr=stderr,
            timed_out=timed_out,
            duration_ms=1.0,
        )

    def install_binary(
        self,
        bundle: FakePortsBundle,
        *,
        data: bytes | None = None,
        version_stdout: str = "skillspec 0.2.2\n",
        version_returncode: int = 0,
    ) -> None:
        bundle.subprocess.executables["skillspec"] = self.binary_path
        bundle.fs.files[self.binary_path] = self.binary_bytes if data is None else data
        bundle.subprocess.results[(str(self.binary_path), "--version")] = self.result(
            returncode=version_returncode, stdout=version_stdout
        )

    def script(
        self, bundle: FakePortsBundle, tokens: tuple[str, ...], **result_kwargs: object
    ) -> None:
        """Script the result of `skillspec <tokens>` on the fake subprocess port."""
        argv = (str(self.binary_path), *tokens)
        bundle.subprocess.results[argv] = self.result(**result_kwargs)  # type: ignore[arg-type]

    def install_pin(self, bundle: FakePortsBundle, text: str | None = None) -> None:
        payload = self.pin_text() if text is None else text
        bundle.fs.files[self.repo_root / self.pin_rel] = payload.encode("utf-8")

    def install_skill(self, bundle: FakePortsBundle, text: str | None = None) -> Path:
        path = self.repo_root / self.skill_rel / "SKILL.md"
        bundle.fs.files[path] = (self.seed_skill_md if text is None else text).encode("utf-8")
        return path

    def run_dir(self, run_id: str = RUN_ID) -> ConfinedScratchPath:
        path = self.repo_root / "scratch" / "skill-eval" / run_id
        return ConfinedScratchPath.from_validated(self.repo_root, path, parse_campaign_id(run_id))

    def benchmark_request(
        self, subcommand: str = "validate", *, skill_rel_dir: str | None = None
    ) -> BenchmarkRequest:
        params = SkillSpecBenchmarkParams.model_validate(
            {
                "skill_rel_dir": self.skill_rel if skill_rel_dir is None else skill_rel_dir,
                "subcommand": subcommand,
                "pin_config_rel": self.pin_rel,
            }
        )
        return BenchmarkRequest(
            campaign_id=parse_campaign_id(RUN_ID), run_dir=self.run_dir(), params=params
        )

    def task(self, task_id: str, split: str) -> QuarantinedTaskItem:
        return QuarantinedTaskItem.model_validate(
            {
                "task_id": task_id,
                "split": split,
                "prompt": f"prompt for {task_id}",
                "expected_output": f"expected for {task_id}",
                "expectations": (f"expectation for {task_id}",),
                "content_sha256": hashlib.sha256(task_id.encode("utf-8")).hexdigest(),
            }
        )

    def corpus(self, n_train: int = 2, n_val: int = 2) -> QuarantinedOptimizerCorpus:
        return QuarantinedOptimizerCorpus(
            skill_id="demo",
            train_tasks=tuple(self.task(f"train-{i}", "train") for i in range(n_train)),
            val_tasks=tuple(self.task(f"val-{i}", "val") for i in range(n_val)),
            test_quarantined_count=3,
            test_digest_sha256=self.test_digest,
        )

    def optimizer_request(self, **overrides: object) -> OptimizerRequest:
        fields: dict[str, object] = {
            "adapter_name": "skillspec",
            "campaign_id": parse_campaign_id(RUN_ID),
            "skill_rel_dir": self.skill_rel,
            "run_dir": self.run_dir(),
            "corpus": self.corpus(),
            "harness": "claude",
            "model": Some("claude-test-model"),
            "os_sandbox_active": True,
            "hmac_key_id": parse_hmac_key_id("key-1"),
        }
        fields.update(overrides)
        return OptimizerRequest.model_validate(fields)

    def scorer(
        self, gains: Mapping[str, tuple[int, ...]] | None = None, **kwargs: object
    ) -> ScriptedScorer:
        return ScriptedScorer(gains=HashTrieMap(gains or {}), **kwargs)  # type: ignore[arg-type]


@pytest.fixture(scope="session")
def support() -> Support:
    return Support()
