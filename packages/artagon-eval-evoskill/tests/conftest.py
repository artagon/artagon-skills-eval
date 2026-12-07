"""Private repository, pinned package metadata, and deterministic subscription runner."""

from __future__ import annotations

import json
from hashlib import sha256
from importlib import metadata
from pathlib import Path

import pytest
from expression import Ok

from artagon_eval_core.domain.billing import is_metered_env_var
from artagon_eval_core.domain.primitives import parse_campaign_id, parse_hmac_key_id
from artagon_eval_core.plugins.contracts import (
    AdapterRuntimeDeps,
    OptimizerRequest,
    QuarantinedOptimizerCorpus,
    QuarantinedTaskItem,
)
from artagon_eval_core.ports.effects import SubprocessRequest, SubprocessResult
from artagon_eval_core.ports.fakes import FakeSubprocessPort, make_fake_runtime_deps
from artagon_eval_core.runtime.redact import SecretVault
from artagon_eval_core.shell.custody_fs import PosixFilesystemPort
from artagon_eval_evoskill import loader as loader_module

SEED = "---\nname: demo\ndescription: Teach a task.\n---\nold guidance\n"
WINNER = SEED.replace("old guidance", "winning guidance")
API = """from __future__ import annotations
from dataclasses import dataclass
API_VERSION = 3
@dataclass
class Task:
    id: str
    category: str
    instruction: str
    inputs: tuple
    answer_files: tuple
    grading: dict
    split: str
"""


@pytest.fixture
def wheel(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(loader_module, "_API_SHA256", sha256(API.encode()).hexdigest())
    folder = tmp_path / "dist"
    info = folder / "evoskill-2.0.0.dist-info"
    info.mkdir(parents=True)
    (info / "METADATA").write_text("Name: evoskill\nVersion: 2.0.0\n")
    (info / "RECORD").write_text("src/orchestrator/plugin_api.py,,\n")
    api = folder / "src/orchestrator/plugin_api.py"
    api.parent.mkdir(parents=True)
    api.write_text(API)
    dist = metadata.PathDistribution(info)
    original = metadata.distribution
    monkeypatch.setattr(
        metadata, "distribution", lambda name: dist if name == "evoskill" else original(name)
    )
    return folder


class Runner(FakeSubprocessPort):
    def __init__(self) -> None:
        super().__init__()
        self.executables = {
            name: Path("/usr/bin") / name
            for name in ("claude", "codex", "agy", "copilot", "sandbox-exec", "bwrap")
        }
        self.candidate = WINNER
        self.probe_escape = False
        self.swap_target: Path | None = None
        self.exit_code = 0
        self.stderr = ""
        self.raw: str | None = None

    def run(self, request: SubprocessRequest) -> Ok[SubprocessResult]:
        self.requests.append(request)
        code = self.exit_code
        if "probe" in request.argv:
            ws, _, challenge = request.argv[-3:]
            (Path(ws) / "positive").write_text(challenge + "\n")
            out = challenge
            code = 31 if self.probe_escape else 0
        else:
            prompt = request.argv[-1]
            reply = "match" if "winning guidance" in prompt else "miss"
            if prompt.startswith("Edit only"):
                target = request.cwd / "SKILL.md"
                if self.swap_target is None:
                    target.write_text(self.candidate)
                else:
                    target.unlink()
                    target.symlink_to(self.swap_target)
            if prompt.startswith("Return the complete"):
                reply = self.candidate
            out = (
                self.raw
                if self.raw is not None
                else json.dumps({"type": "result", "result": reply})
            )
        return Ok(
            SubprocessResult(
                returncode=code, stdout=out, stderr=self.stderr, timed_out=False, duration_ms=1.0
            )
        )


@pytest.fixture
def runner() -> Runner:
    return Runner()


@pytest.fixture
def deps(runner: Runner) -> AdapterRuntimeDeps:
    ports = make_fake_runtime_deps()
    ports.keyring.separation = dict.fromkeys(("claude", "codex", "agy", "copilot"), "separated")
    return AdapterRuntimeDeps(
        runner,
        PosixFilesystemPort(),
        ports.keyring,
        ports.custody,
        ports.clock,
        SecretVault(enable_detect_secrets=False),
    )


@pytest.fixture
def opt(
    tmp_path: Path, deps: AdapterRuntimeDeps, monkeypatch: pytest.MonkeyPatch
) -> OptimizerRequest:
    import os

    for name in tuple(os.environ):
        if is_metered_env_var(name):
            monkeypatch.delenv(name)
    monkeypatch.setenv("CLAUDE_EVAL_OAUTH_TOKEN", "offline-fixture-value")
    monkeypatch.setenv("COPILOT_EVAL_GITHUB_TOKEN", "offline-fixture-value")
    source = tmp_path / "skills/demo/SKILL.md"
    source.parent.mkdir(parents=True)
    source.write_text(SEED)
    campaign = parse_campaign_id("evo-run")
    run_dir = deps.fs.confine_scratch_dir(tmp_path, "scratch/skill-eval/evo-run").ok

    def row(split):
        return QuarantinedTaskItem(
            task_id=split,
            split=split,
            prompt=f"Trial {split}",
            expected_output="match",
            expectations=("Be exact",),
            content_sha256=sha256(split.encode()).hexdigest(),
        )

    corpus = QuarantinedOptimizerCorpus(
        skill_id="demo",
        train_tasks=(row("train"),),
        val_tasks=(row("val"),),
        test_quarantined_count=7,
        test_digest_sha256="9" * 64,
    )
    return OptimizerRequest(
        adapter_name="evoskill",
        campaign_id=campaign,
        run_dir=run_dir,
        corpus=corpus,
        skill_rel_dir="skills/demo",
        harness="claude",
        os_sandbox_active=False,
        allow_unsandboxed_candidates=True,
        hmac_key_id=parse_hmac_key_id("evo-key"),
    )
