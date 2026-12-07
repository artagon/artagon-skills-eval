"""Offline fakes for the DSPy adapter: scripted subscription CLI, scrubber, ports, requests."""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import Final

import pytest
from expression import Error, Ok, Some

from artagon_eval_core.domain.errors import EvalResult, IsolationTamperError
from artagon_eval_core.domain.primitives import (
    ConfinedScratchPath,
    parse_campaign_id,
    static_redacted_literal,
)
from artagon_eval_core.plugins.contracts import (
    AdapterRuntimeDeps,
    OptimizerRequest,
    QuarantinedOptimizerCorpus,
)
from artagon_eval_core.ports.effects import FilesystemPort, SubprocessRequest, SubprocessResult
from artagon_eval_core.ports.fakes import (
    FakeClockPort,
    FakeFilesystemPort,
    FakeHmacCustodyPort,
    FakeKeyringPort,
)
from artagon_eval_core.runtime.redact import SecretVault
from artagon_eval_dspy.quarantine import quarantine_skillopt_tasks

FIXTURES: Final[Path] = Path(__file__).parent / "fixtures" / "gepa"
LEAK_CANARY: Final[str] = "sk-live-CANARY-0123456789abcdef"
HOLDOUT_PROMPT: Final[str] = "Verify holdout check C without mutations."
REPO: Final[Path] = Path("/repo")
SKILL_REL: Final[str] = "skills/sample-skill"
SEED_SKILL: Final[str] = (
    "---\nname: sample-skill\ndescription: Report readiness checks.\n---\n"
    "# Sample Skill\n\nAnswer briefly.\n"
)
IMPROVED_SKILL: Final[str] = (
    "---\nname: sample-skill\ndescription: Report readiness checks.\n---\n"
    "# Sample Skill\n\nAlways print status=ready and summary=clean.\n"
)

type Responder = Callable[[str], str | SubprocessResult]


def claude_stream(text: str) -> str:
    """One Claude `stream-json` result event."""
    return json.dumps({"type": "result", "result": text}) + "\n"


def claude_tool_use() -> str:
    message = {"content": [{"type": "tool_use", "id": "t1", "name": "Bash", "input": {}}]}
    return json.dumps({"type": "assistant", "message": message}) + "\n"


def prompt_of(request: SubprocessRequest) -> str:
    match request.stdin_text:
        case Some(text):
            return text
        case _:
            return request.argv[-1]


def smart_reply(prompt: str) -> str:
    """Reflection returns the improved skill; task answers follow the skill text."""
    if "<train_feedback>" in prompt:
        return claude_stream(f"```markdown\n{IMPROVED_SKILL}```")
    if "status=ready and summary=clean" in prompt:
        return claude_stream("status=ready summary=clean")
    return claude_stream("I am not sure.")


@dataclass
class ScriptedSubprocess:
    """In-memory SubprocessPort; every request is recorded for leak and budget assertions."""

    responder: Responder = smart_reply
    requests: list[SubprocessRequest] = field(default_factory=list)

    def run(self, request: SubprocessRequest) -> EvalResult[SubprocessResult]:
        self.requests.append(request)
        reply = self.responder(prompt_of(request))
        if isinstance(reply, SubprocessResult):
            return Ok(reply)
        return Ok(
            SubprocessResult(
                returncode=0, stdout=reply, stderr="", timed_out=False, duration_ms=1.0
            )
        )

    def which(self, executable: str, *, path_env: str | None = None) -> EvalResult[Path]:
        return Error(
            IsolationTamperError(
                reason_code="unexpected_which",
                message=static_redacted_literal("which is not scripted"),
            )
        )

    def terminate_active_groups(self) -> int:
        return 0


def make_deps(
    subprocess: ScriptedSubprocess, fs: FilesystemPort | None = None
) -> AdapterRuntimeDeps:
    return AdapterRuntimeDeps(
        subprocess=subprocess,
        fs=fs if fs is not None else FakeFilesystemPort(),
        keyring=FakeKeyringPort(),
        custody=FakeHmacCustodyPort(),
        clock=FakeClockPort(),
        scrubber=SecretVault((LEAK_CANARY,)),
    )


def scratch_for(repo: Path, run_id: str = "camp-1") -> ConfinedScratchPath:
    return ConfinedScratchPath.from_validated(
        repo, repo / "scratch" / "skill-eval" / run_id, parse_campaign_id(run_id)
    )


def load_corpus() -> QuarantinedOptimizerCorpus:
    loaded = quarantine_skillopt_tasks((FIXTURES / "sample_tasks.skillopt.json").read_bytes())
    assert isinstance(loaded, Ok)
    return loaded.ok


def make_request(
    *,
    adapter_name: str = "pydsp",
    repo: Path = REPO,
    sandbox: bool = True,
    allow_unsandboxed: bool = False,
    max_cli_launches: int = 20,
    skill_rel_dir: str = SKILL_REL,
) -> OptimizerRequest:
    return OptimizerRequest.model_validate(
        {
            "adapter_name": adapter_name,
            "campaign_id": "camp-1",
            "skill_rel_dir": skill_rel_dir,
            "run_dir": scratch_for(repo),
            "corpus": load_corpus(),
            "harness": "claude",
            "os_sandbox_active": sandbox,
            "allow_unsandboxed_candidates": allow_unsandboxed,
            "max_cli_launches": max_cli_launches,
            "hmac_key_id": "key-1",
        }
    )


def seeded_fs(skill_rel_dir: str = SKILL_REL, text: str = SEED_SKILL) -> FakeFilesystemPort:
    fs = FakeFilesystemPort()
    fs.files[REPO / skill_rel_dir / "SKILL.md"] = text.encode("utf-8")
    return fs


def clean_env() -> Mapping[str, str]:
    return {"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"}


@pytest.fixture
def kit() -> SimpleNamespace:
    """Helpers exposed as a fixture (importlib import mode forbids importing conftest)."""
    return SimpleNamespace(
        FIXTURES=FIXTURES,
        SECRET=LEAK_CANARY,
        HOLDOUT_PROMPT=HOLDOUT_PROMPT,
        REPO=REPO,
        SKILL_REL=SKILL_REL,
        SEED_SKILL=SEED_SKILL,
        IMPROVED_SKILL=IMPROVED_SKILL,
        ScriptedSubprocess=ScriptedSubprocess,
        claude_stream=claude_stream,
        claude_tool_use=claude_tool_use,
        smart_reply=smart_reply,
        prompt_of=prompt_of,
        make_deps=make_deps,
        make_request=make_request,
        scratch_for=scratch_for,
        load_corpus=load_corpus,
        seeded_fs=seeded_fs,
        clean_env=clean_env,
    )
