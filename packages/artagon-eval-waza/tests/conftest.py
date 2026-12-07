"""Shared in-memory fixtures for the Waza adapter tests (fake ports, no host I/O)."""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import ClassVar, Final

import pytest
from expression import NOTHING, Ok, Option
from rpds import HashTrieMap

from artagon_eval_core.domain.errors import EvalResult
from artagon_eval_core.domain.primitives import CampaignId, ConfinedScratchPath, ModelId
from artagon_eval_core.plugins.contracts import (
    AdapterRuntimeDeps,
    BenchmarkReceipt,
    BenchmarkRequest,
    WazaBenchmarkParams,
)
from artagon_eval_core.ports.effects import SubprocessRequest, SubprocessResult
from artagon_eval_core.ports.fakes import (
    FakePortsBundle,
    FakeSubprocessPort,
    make_fake_runtime_deps,
)
from artagon_eval_waza.pin import WazaPin, load_waza_pin
from artagon_eval_waza.runner import run_waza_benchmark
from artagon_eval_waza.runner.copilot_sdk import COPILOT_SDK_OUTCOME_NAME

FIXTURES: Final[Path] = Path(__file__).parent / "fixtures" / "waza"
REPO: Final[Path] = Path("/repo")
CAMPAIGN: Final[str] = "camp-01"
EVAL_REL: Final[str] = "evals/sample/eval.yaml"
BINARY: Final[Path] = Path("/opt/waza/bin/waza")
BINARY_BYTES: Final[bytes] = b"waza-binary-fixture"
PLATFORM: Final[str] = "test-plat"
SAFE_PATH: Final[str] = "/opt/waza/bin:/usr/bin:/bin"


class _StagedBinarySubprocessPort(FakeSubprocessPort):
    """Map staged executable paths to scripted fake results while recording real argv."""

    def run(self, request: SubprocessRequest):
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


def ok_result(
    stdout: str = "", returncode: int = 0, *, timed_out: bool = False
) -> SubprocessResult:
    return SubprocessResult(
        returncode=returncode, stdout=stdout, stderr="", timed_out=timed_out, duration_ms=1.0
    )


@dataclass(frozen=True, slots=True)
class WazaEnv:
    """Fake-port workspace rooted at `/repo`; constants are exposed for test modules."""

    FIXTURES: ClassVar[Path] = FIXTURES
    REPO: ClassVar[Path] = REPO
    CAMPAIGN: ClassVar[str] = CAMPAIGN
    EVAL_REL: ClassVar[str] = EVAL_REL
    BINARY: ClassVar[Path] = BINARY
    BINARY_BYTES: ClassVar[bytes] = BINARY_BYTES
    PLATFORM: ClassVar[str] = PLATFORM
    SAFE_PATH: ClassVar[str] = SAFE_PATH

    ports: FakePortsBundle
    deps: AdapterRuntimeDeps
    run_dir: ConfinedScratchPath

    @staticmethod
    def result(
        stdout: str = "", returncode: int = 0, *, timed_out: bool = False
    ) -> SubprocessResult:
        return ok_result(stdout, returncode, timed_out=timed_out)

    def put(self, rel: str, data: str | bytes) -> Path:
        path = REPO / rel
        self.ports.fs.files[path] = data.encode("utf-8") if isinstance(data, str) else data
        return path

    def put_eval(self, eval_yaml: str, tasks: dict[str, str]) -> None:
        _ = self.put(EVAL_REL, eval_yaml)
        for name, body in tasks.items():
            _ = self.put(f"evals/sample/{name}", body)

    def request(self, *, model: Option[ModelId] = NOTHING, **params: object) -> BenchmarkRequest:
        payload: dict[str, object] = {"eval_yaml_rel": EVAL_REL} | params
        return BenchmarkRequest(
            campaign_id=CampaignId(CAMPAIGN),
            run_dir=self.run_dir,
            params=WazaBenchmarkParams.model_validate(payload),
            model=model,
        )

    def pin(self, digest: str | None = None) -> WazaPin:
        base = load_waza_pin()
        assert isinstance(base, Ok)
        sha = digest or hashlib.sha256(BINARY_BYTES).hexdigest()
        return base.ok._evolve(artifacts=HashTrieMap({PLATFORM: sha}))

    def install_binary(self, version_stdout: str = "waza version 0.41.0\n") -> None:
        self.ports.fs.files[BINARY] = BINARY_BYTES
        self.ports.subprocess.executables["waza"] = BINARY
        self.ports.subprocess.results[(str(BINARY), "--version")] = ok_result(version_stdout)

    def outcome_path(self) -> Path:
        return self.run_dir.path / COPILOT_SDK_OUTCOME_NAME

    def run(
        self,
        request: BenchmarkRequest,
        *,
        ambient: dict[str, str] | None = None,
        pin: WazaPin | None = None,
    ) -> EvalResult[BenchmarkReceipt]:
        params = request.params
        assert isinstance(params, WazaBenchmarkParams)
        loaded = pin or self.pin()
        return run_waza_benchmark(
            request,
            params,
            self.deps,
            ambient_env=HashTrieMap(ambient if ambient is not None else {"PATH": SAFE_PATH}),
            platform_key=PLATFORM,
            pin_loader=lambda: Ok(loaded),
        )


def make_env() -> WazaEnv:
    ports = replace(make_fake_runtime_deps(), subprocess=_StagedBinarySubprocessPort())
    deps = AdapterRuntimeDeps(
        subprocess=ports.subprocess,
        fs=ports.fs,
        keyring=ports.keyring,
        custody=ports.custody,
        clock=ports.clock,
        scrubber=ports.scrubber,
    )
    confined = ports.fs.confine_scratch_dir(REPO, f"scratch/skill-eval/{CAMPAIGN}")
    assert isinstance(confined, Ok)
    return WazaEnv(ports=ports, deps=deps, run_dir=confined.ok)


@pytest.fixture
def waza_env() -> WazaEnv:
    env = make_env()
    _ = env.put(EVAL_REL, (FIXTURES / "sample_eval.yaml").read_bytes())
    _ = env.put(
        "evals/sample/tasks/task-01.yaml", (FIXTURES / "tasks" / "task-01.yaml").read_bytes()
    )
    return env


@pytest.fixture
def empty_env() -> WazaEnv:
    return make_env()


@pytest.fixture
def env_factory() -> Callable[[], WazaEnv]:
    return make_env
