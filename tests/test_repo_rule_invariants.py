"""Pinned repository workspace-rule invariants and old-vs-new negative parity matrix."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from artagon_agent_gen.domain.errors import DomainError, ExitCode, ReasonCode
from artagon_agent_gen.domain.templates.codex_execpolicy import render_codex_execpolicy
from artagon_agent_gen.shell.loaders.rules import (
    load_workspace_rule_bundle,
    load_workspace_rule_policy,
)
from artagon_agent_gen.shell.templates._codex_engine import verify_codex_execpolicies
from artagon_agent_gen.shell.templates.workspace_rules import (
    check_workspace_rules,
    compile_workspace_rules,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
BUNDLE_PATH = REPO_ROOT / "authoring" / "rules" / "bundle.yaml"
POLICY_PATH = REPO_ROOT / "authoring" / "rules" / "policy.yaml"
OLD_REPO_RULES_SCRIPT = REPO_ROOT / "scripts" / "check_repo_rules.py"
OLD_CODEX_RULES_SCRIPT = REPO_ROOT / "scripts" / "check_codex_rules.py"

EXPECTED_RULE_SLUGS = (
    "ase_rule_domain_contracts_and_shims",
    "ase_rule_security_and_subscription",
    "ase_rule_workspace_openspec_and_docs",
    "py_rule_config_and_no_magic_strings",
    "py_rule_fcis_errors_and_cli",
    "py_rule_frozen_adts_and_types",
    "py_rule_testing_and_quality_gates",
    "sh_rule_conventions",
)
EXPECTED_CODEX_SLUGS = ("ase_rule_exec_policy", "py_rule_uv_packaging")
EXPECTED_PROJECT_TOKENS = (
    "artagon-skills-eval",
    "artagon_eval_*",
    "HarnessProfile",
    "TrialLayoutConfig",
    "EvalError",
    "NormativeExitCode",
    "codex",
    "copilot",
    "grok",
)


def _copy_repo_rules_workspace(tmp_path: Path) -> Path:
    ws = tmp_path / "ws"
    ws.mkdir(parents=True, exist_ok=True)
    _ = (ws / "AGENTS.md").write_bytes((REPO_ROOT / "AGENTS.md").read_bytes())
    shutil.copytree(REPO_ROOT / "authoring" / "rules", ws / "authoring" / "rules")
    for rel_dir in (".claude/rules", ".agents/rules", ".codex/rules"):
        shutil.copytree(REPO_ROOT / rel_dir, ws / rel_dir)
    return ws


def _run_old_repo_rules(ws: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(OLD_REPO_RULES_SCRIPT), "--root", str(ws), "--check", "rules"],
        capture_output=True,
        text=True,
        check=False,
    )


def _run_old_codex_rules(
    ws: Path,
    *,
    extra_args: tuple[str, ...] = (),
    env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(OLD_CODEX_RULES_SCRIPT), "--root", str(ws), *extra_args],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )


def _make_fake_codex(tmp_path: Path, body: str) -> str:
    script = tmp_path / "fake-codex"
    _ = script.write_text(f"#!{sys.executable}\n{body}\n", encoding="utf-8")
    os.chmod(script, 0o700)
    return str(script)


def test_pinned_repo_policy_invariants_and_zero_drift() -> None:
    policy = load_workspace_rule_policy(POLICY_PATH)
    assert policy.generic_prefixes == ("py_rule_", "sh_rule_")
    assert policy.project_prefixes == ("ase_rule_",)
    assert policy.codex_prefixes == ("py_rule_", "ase_rule_")
    assert policy.require_paired_claude_and_antigravity is True
    assert policy.required_rule_slugs == EXPECTED_RULE_SLUGS
    assert policy.required_codex_policy_slugs == EXPECTED_CODEX_SLUGS
    assert policy.required_project_tokens == EXPECTED_PROJECT_TOKENS
    assert policy.min_codex_forbidden_rules >= 5
    assert policy.min_codex_prompt_rules >= 1

    agents_before = (REPO_ROOT / "AGENTS.md").read_bytes()
    outcome = check_workspace_rules(
        BUNDLE_PATH,
        REPO_ROOT,
        policy_path=POLICY_PATH,
        codex_engine=False,
    )
    assert outcome.exit_code is ExitCode.OK
    assert not outcome.drift.has_drift
    assert len(outcome.rendered) == 18
    assert (REPO_ROOT / "AGENTS.md").read_bytes() == agents_before


@pytest.mark.parametrize(
    "mutation",
    [
        "missing_file",
        "orphan_file",
        "empty_subdir",
        "fifo_special",
        "symlink_md",
        "symlink_codex",
        "malformed_frontmatter",
    ],
)
def test_negative_parity_matrix_disk_drift_old_vs_new(tmp_path: Path, mutation: str) -> None:
    ws = _copy_repo_rules_workspace(tmp_path)
    if mutation == "missing_file":
        (ws / ".claude" / "rules" / "sh_rule_conventions.md").unlink()
    elif mutation == "orphan_file":
        _ = (ws / ".claude" / "rules" / "py_rule_extra.md").write_text("# Extra\n", "utf-8")
    elif mutation == "empty_subdir":
        (ws / ".claude" / "rules" / "nested").mkdir()
    elif mutation == "fifo_special":
        os.mkfifo(ws / ".agents" / "rules" / "py_rule_fifo.md")
    elif mutation == "symlink_md":
        target = ws / ".claude" / "rules" / "sh_rule_conventions.md"
        target.unlink()
        os.symlink(ws / "AGENTS.md", target)
    elif mutation == "symlink_codex":
        target = ws / ".codex" / "rules" / "py_rule_uv_packaging.rules"
        target.unlink()
        os.symlink(ws / "AGENTS.md", target)
    elif mutation == "malformed_frontmatter":
        _ = (ws / ".agents" / "rules" / "sh_rule_conventions.md").write_text(
            "---\ntrigger: [broken\n", encoding="utf-8"
        )

    old_proc = _run_old_codex_rules(ws) if mutation == "symlink_codex" else _run_old_repo_rules(ws)
    assert old_proc.returncode != 0, f"legacy check unexpectedly passed for {mutation}"

    new_out = check_workspace_rules(
        ws / "authoring" / "rules" / "bundle.yaml",
        ws,
        policy_path=ws / "authoring" / "rules" / "policy.yaml",
    )
    assert new_out.exit_code is ExitCode.DRIFT


def test_negative_parity_bad_prefix_scope_and_generic_token_leak(tmp_path: Path) -> None:
    # 1. Generic rule leaking project token -> rejected by BOTH old and new!
    ws = _copy_repo_rules_workspace(tmp_path / "leak")
    body = ws / "authoring" / "rules" / "bodies" / "sh_rule_conventions.md"
    _ = body.write_text(body.read_text("utf-8") + "\nMentions HarnessProfile.\n", encoding="utf-8")
    for target in (
        ws / ".claude" / "rules" / "sh_rule_conventions.md",
        ws / ".agents" / "rules" / "sh_rule_conventions.md",
    ):
        _ = target.write_text(target.read_text("utf-8") + "\nMentions HarnessProfile.\n", "utf-8")

    assert _run_old_repo_rules(ws).returncode != 0
    with pytest.raises(DomainError) as leak_exc:
        _ = check_workspace_rules(
            ws / "authoring" / "rules" / "bundle.yaml",
            ws,
            policy_path=ws / "authoring" / "rules" / "policy.yaml",
        )
    assert leak_exc.value.exit_code is ExitCode.POLICY

    # 2. Bad prefix / scope mismatch -> rejected by BOTH old and new!
    ws2 = _copy_repo_rules_workspace(tmp_path / "prefix")
    bundle_file = ws2 / "authoring" / "rules" / "bundle.yaml"
    _ = bundle_file.write_text(
        bundle_file.read_text("utf-8").replace(
            "  - slug: sh_rule_conventions\n    scope: generic",
            "  - slug: sh_rule_conventions\n    scope: project",
        ),
        encoding="utf-8",
    )
    with pytest.raises(DomainError) as scope_exc:
        _ = check_workspace_rules(
            bundle_file,
            ws2,
            policy_path=ws2 / "authoring" / "rules" / "policy.yaml",
        )
    assert scope_exc.value.exit_code is ExitCode.POLICY

    # Unprefixed native file on disk -> rejected by BOTH old and new!
    for d in (".claude/rules", ".agents/rules"):
        _ = (ws2 / d / "bad_unprefixed.md").write_text(
            "---\ntrigger: manual\ndescription: x\n---\n\n# Body\n", encoding="utf-8"
        )
    assert _run_old_repo_rules(ws2).returncode != 0


def test_anti_self_weakening_bundle_with_regenerated_outputs_still_fails_policy(
    tmp_path: Path,
) -> None:
    ws = _copy_repo_rules_workspace(tmp_path)
    bundle_file = ws / "authoring" / "rules" / "bundle.yaml"
    policy_file = ws / "authoring" / "rules" / "policy.yaml"
    agents_before = (ws / "AGENTS.md").read_bytes()

    # Weakening 1: strip project_tokens from bundle.yaml, regenerate without policy, then check WITH policy.
    weakened_text = bundle_file.read_text("utf-8").replace('  - "HarnessProfile"\n', "")
    _ = bundle_file.write_text(weakened_text, encoding="utf-8")
    _ = compile_workspace_rules(bundle_file, ws, policy_path=None)
    with pytest.raises(DomainError) as tok_exc:
        _ = check_workspace_rules(bundle_file, ws, policy_path=policy_file)
    assert tok_exc.value.exit_code is ExitCode.POLICY
    assert tok_exc.value.reason_code is ReasonCode.POLICY_VIOLATION

    # Weakening 2: drop a Codex forbidden rule and regenerate matching outputs -> MUST fail policy (exit 3).
    ws2 = _copy_repo_rules_workspace(tmp_path / "codex-weak")
    b2 = ws2 / "authoring" / "rules" / "bundle.yaml"
    p2 = ws2 / "authoring" / "rules" / "policy.yaml"
    _ = b2.write_text(
        b2.read_text("utf-8").replace("decision: forbidden", "decision: prompt", 1),
        encoding="utf-8",
    )
    _ = compile_workspace_rules(b2, ws2, policy_path=None)
    with pytest.raises(DomainError) as codex_exc:
        _ = check_workspace_rules(b2, ws2, policy_path=p2)
    assert codex_exc.value.exit_code is ExitCode.POLICY
    assert (ws / "AGENTS.md").read_bytes() == agents_before


def test_negative_parity_codex_engine_short_circuit_absence_timeout_and_mismatch(
    tmp_path: Path,
) -> None:
    ws = _copy_repo_rules_workspace(tmp_path / "ws")
    bundle_file = ws / "authoring" / "rules" / "bundle.yaml"
    policy_file = ws / "authoring" / "rules" / "policy.yaml"

    # 1. Static failure short-circuits engine in BOTH old and new.
    _ = (ws / ".codex" / "rules" / "py_rule_uv_packaging.rules").write_text(
        "not_a_prefix_rule(1)\n", encoding="utf-8"
    )
    marker = tmp_path / "engine-ran"
    fake_dir = tmp_path / "bin"
    fake_dir.mkdir()
    fake_codex = fake_dir / "codex"
    _ = fake_codex.write_text(
        f"#!{sys.executable}\nfrom pathlib import Path; Path({str(marker)!r}).write_text('yes')\n",
        encoding="utf-8",
    )
    os.chmod(fake_codex, 0o700)
    old_short = _run_old_codex_rules(
        ws,
        extra_args=("--codex-engine", "--require-codex"),
        env={"PATH": str(fake_dir)},
    )
    assert old_short.returncode != 0
    assert not marker.exists()

    new_short = check_workspace_rules(
        bundle_file,
        ws,
        policy_path=policy_file,
        codex_engine=True,
        require_codex=True,
        codex_bin=str(fake_codex),
    )
    assert new_short.exit_code is ExitCode.DRIFT
    assert new_short.codex_engine.status == "skipped_static_failed"
    assert not marker.exists()

    # 2. Optional vs required missing engine parity on clean workspace.
    ws_clean = _copy_repo_rules_workspace(tmp_path / "clean")
    empty_env = {"PATH": ""}
    assert (
        _run_old_codex_rules(ws_clean, extra_args=("--codex-engine",), env=empty_env).returncode
        == 0
    )
    assert (
        _run_old_codex_rules(
            ws_clean, extra_args=("--codex-engine", "--require-codex"), env=empty_env
        ).returncode
        != 0
    )
    opt_new = check_workspace_rules(
        ws_clean / "authoring" / "rules" / "bundle.yaml",
        ws_clean,
        policy_path=ws_clean / "authoring" / "rules" / "policy.yaml",
        codex_engine=True,
        require_codex=False,
        base_env=empty_env,
    )
    assert opt_new.exit_code is ExitCode.OK
    assert opt_new.codex_engine.status == "skipped_absent"
    with pytest.raises(DomainError) as req_exc:
        _ = check_workspace_rules(
            ws_clean / "authoring" / "rules" / "bundle.yaml",
            ws_clean,
            policy_path=ws_clean / "authoring" / "rules" / "policy.yaml",
            codex_engine=True,
            require_codex=True,
            base_env=empty_env,
        )
    assert req_exc.value.exit_code is ExitCode.IO_CONFIG

    # 3. Engine timeout + positive/negative overlapping-prefix decision mismatches on real repo bundles.
    bundle, _ = load_workspace_rule_bundle(BUNDLE_PATH)
    snapshots = tuple(
        (f"{p.slug}.rules", render_codex_execpolicy(p).encode("utf-8"))
        for p in bundle.exec_policies
    )
    slow_dir = tmp_path / "slow"
    slow_dir.mkdir()
    slow_bin = _make_fake_codex(slow_dir, "import time; time.sleep(5)")
    with pytest.raises(DomainError) as to_exc:
        _ = verify_codex_execpolicies(
            bundle.exec_policies,
            snapshots,
            require_codex=True,
            base_env={},
            codex_bin=slow_bin,
            timeout_s=1,
        )
    assert to_exc.value.exit_code is ExitCode.IO_CONFIG

    # Overlapping-prefix decision mismatch (returns prompt instead of forbidden on git push --force).
    wrong_dir = tmp_path / "wrong"
    wrong_dir.mkdir()
    wrong_bin = _make_fake_codex(
        wrong_dir,
        textwrap.dedent(
            """\
            import json
            print(json.dumps({
                "matchedRules": [{
                    "prefixRuleMatch": {
                        "matchedPrefix": ["git", "push"],
                        "decision": "prompt",
                        "justification": "Require explicit user approval before committing or pushing repository changes."
                    }
                }],
                "decision": "prompt"
            }))
            """
        ),
    )
    with pytest.raises(DomainError) as mis_exc:
        _ = verify_codex_execpolicies(
            bundle.exec_policies,
            snapshots,
            require_codex=True,
            base_env={},
            codex_bin=wrong_bin,
        )
    assert mis_exc.value.exit_code is ExitCode.POLICY
