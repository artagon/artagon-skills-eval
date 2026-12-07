"""Offline Pluggy-path proof from a quarantined corpus to an unapplied patch."""

from __future__ import annotations

import json
import stat
from pathlib import Path

import pytest
from expression import Ok

from artagon_eval_core.domain.primitives import parse_campaign_id
from artagon_eval_core.plugins.contracts import (
    AdapterRuntimeDeps,
    OptimizerRequest,
    QuarantinedOptimizerCorpus,
    QuarantinedTaskItem,
)
from artagon_eval_core.ports.effects import SubprocessResult
from artagon_eval_core.ports.fakes import make_fake_runtime_deps
from artagon_eval_core.runtime.redact import SecretVault
from artagon_eval_core.shell.custody_fs import PosixFilesystemPort
from artagon_eval_skillopt import optimizer
from artagon_eval_skillopt.gateway import CLAUDE_REFLECT_ARGS
from artagon_eval_skillopt.pin_tree import SleepTreeReceipt
from artagon_eval_skillopt.plugin import create_optimizer_adapter


def test_adapter_stages_a_candidate_after_private_workspace_cleanup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path.resolve()
    base = root / "isolated"
    base.mkdir(mode=0o700)
    skill_dir = root / "skills" / "demo"
    skill_dir.mkdir(parents=True)
    skill = skill_dir / "SKILL.md"
    seed = b"---\nname: demo\n---\n# Demo\nOriginal body.\n"
    _ = skill.write_bytes(seed)
    ports = make_fake_runtime_deps()
    fs = PosixFilesystemPort()
    deps = AdapterRuntimeDeps(
        ports.subprocess,
        fs,
        ports.keyring,
        ports.custody,
        ports.clock,
        SecretVault(enable_detect_secrets=False),
    )
    run_dir = fs.confine_scratch_dir(root, root / "scratch" / "skill-eval" / "test-run")
    assert isinstance(run_dir, Ok)
    campaign_id = parse_campaign_id("test-run")
    key = deps.custody.mint_campaign_key(campaign_id)
    assert isinstance(key, Ok)
    train = QuarantinedTaskItem(
        task_id="train-example",
        split="train",
        prompt="train prompt",
        expected_output="output",
        expectations=("expected",),
        content_sha256="a" * 64,
    )
    val = QuarantinedTaskItem(
        task_id="val-example",
        split="val",
        prompt="val prompt",
        expected_output="output",
        expectations=("expected",),
        content_sha256="b" * 64,
    )
    request = OptimizerRequest(
        adapter_name="skillopt",
        campaign_id=campaign_id,
        skill_rel_dir="skills/demo",
        run_dir=run_dir.ok,
        corpus=QuarantinedOptimizerCorpus(
            skill_id="demo",
            train_tasks=(train,),
            val_tasks=(val,),
            test_quarantined_count=1,
            test_digest_sha256="c" * 64,
        ),
        harness="claude",
        os_sandbox_active=False,
        allow_unsandboxed_candidates=True,
        hmac_key_id=key.ok,
    )
    monkeypatch.setenv("HOME", str(root))
    monkeypatch.setenv("PATH", "/fixture")
    monkeypatch.setenv("CLAUDE_EVAL_OAUTH_TOKEN", "offline-fixture")
    monkeypatch.setattr(optimizer, "resolve_eval_base_dir", lambda _: Ok(base))
    monkeypatch.setattr(
        optimizer,
        "verify_installed_sleep_tree",
        lambda _fs, pin: Ok(
            SleepTreeReceipt(
                version=pin.version,
                sha256=pin.reviewed_component.sha256,
                files=32,
                root=Path("/fixture/skillopt_sleep"),
                sources=(),
            )
        ),
    )
    ports.keyring.separation["claude"] = "separated"
    ports.subprocess.executables["claude"] = Path("/fixture/claude")
    candidate = json.dumps({"edits": [{"section": 1, "body": "Refined body.\n"}]})
    ports.subprocess.results[("/fixture/claude", *CLAUDE_REFLECT_ARGS)] = SubprocessResult(
        returncode=0,
        stdout=json.dumps({"type": "result", "result": candidate}) + "\n",
        stderr="",
        timed_out=False,
        duration_ms=0.0,
    )
    result = create_optimizer_adapter().run_optimization(request, deps)
    assert isinstance(result, Ok), result
    receipt = result.ok
    assert receipt.test_executions == 0
    assert receipt.launches_used == 1
    assert (receipt.train_count, receipt.val_count, receipt.test_quarantined_count) == (1, 1, 1)
    assert receipt.promotion_status == "unpromoted_candidate"
    assert receipt.candidate_patch_rel.is_some()
    patch = root / receipt.candidate_patch_rel.value
    assert patch.parent == run_dir.ok.path
    assert stat.S_IMODE(patch.stat().st_mode) == 0o600
    assert "+Refined body.\n" in patch.read_text(encoding="utf-8")
    assert skill.read_bytes() == seed
    assert list(base.iterdir()) == []
    assert len(ports.subprocess.requests) == 1
    prompt = ports.subprocess.requests[0].stdin_text.default_value("")
    assert "split=train" in prompt
    assert "split=val" in prompt
    assert "split=test" not in prompt
