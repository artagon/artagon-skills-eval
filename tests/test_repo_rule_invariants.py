"""Pinned repository workspace-rule invariants, negative matrix, and legacy retirement proofs."""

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
REPO_LOC_SCRIPT = REPO_ROOT / "scripts" / "check_repo_rules.py"
RETIRED_CODEX_SCRIPT = REPO_ROOT / "scripts" / "check_codex_rules.py"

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


def _make_fake_codex(tmp_path: Path, body: str) -> str:
    script = tmp_path / "fake-codex"
    _ = script.write_text(f"#!{sys.executable}\n{body}\n", encoding="utf-8")
    os.chmod(script, 0o700)
    return str(script)


def test_pinned_repo_policy_invariants_zero_drift_and_scoped_retirement() -> None:
    policy = load_workspace_rule_policy(POLICY_PATH)
    assert policy.generic_prefixes == ("py_rule_", "sh_rule_")
    assert policy.project_prefixes == ("ase_rule_",)
    assert policy.codex_prefixes == ("py_rule_", "ase_rule_")
    assert policy.require_paired_claude_and_antigravity is True
    assert policy.required_rule_slugs == EXPECTED_RULE_SLUGS
    assert policy.required_codex_policy_slugs == EXPECTED_CODEX_SLUGS
    assert policy.required_project_tokens == EXPECTED_PROJECT_TOKENS
    assert policy.required_always_on_slugs == ("ase_rule_security_and_subscription",)
    assert policy.allow_codex_allow_rules is False
    assert policy.min_codex_forbidden_rules >= 5
    assert policy.min_codex_prompt_rules >= 1
    assert len(policy.required_codex_vectors) >= 12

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

    # Task 2.7 scoped retirement: check_codex_rules.py deleted, --check rules retired, --check loc retained.
    assert not RETIRED_CODEX_SCRIPT.exists()
    loc_proc = subprocess.run(
        [sys.executable, str(REPO_LOC_SCRIPT), "--check", "loc"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert loc_proc.returncode == 0, loc_proc.stderr
    retired_proc = subprocess.run(
        [sys.executable, str(REPO_LOC_SCRIPT), "--check", "rules"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert retired_proc.returncode == 2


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
def test_negative_matrix_disk_drift_and_confinement(tmp_path: Path, mutation: str) -> None:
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

    new_out = check_workspace_rules(
        ws / "authoring" / "rules" / "bundle.yaml",
        ws,
        policy_path=ws / "authoring" / "rules" / "policy.yaml",
    )
    assert new_out.exit_code is ExitCode.DRIFT


def test_negative_matrix_bad_prefix_scope_and_generic_token_leak(tmp_path: Path) -> None:
    ws = _copy_repo_rules_workspace(tmp_path / "leak")
    body = ws / "authoring" / "rules" / "bodies" / "sh_rule_conventions.md"
    _ = body.write_text(body.read_text("utf-8") + "\nMentions HarnessProfile.\n", encoding="utf-8")
    with pytest.raises(DomainError) as leak_exc:
        _ = check_workspace_rules(
            ws / "authoring" / "rules" / "bundle.yaml",
            ws,
            policy_path=ws / "authoring" / "rules" / "policy.yaml",
        )
    assert leak_exc.value.exit_code is ExitCode.POLICY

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


def test_anti_self_weakening_bundle_with_regenerated_outputs_still_fails_policy(
    tmp_path: Path,
) -> None:
    ws = _copy_repo_rules_workspace(tmp_path)
    bundle_file = ws / "authoring" / "rules" / "bundle.yaml"
    policy_file = ws / "authoring" / "rules" / "policy.yaml"
    agents_before = (ws / "AGENTS.md").read_bytes()

    weakened_text = bundle_file.read_text("utf-8").replace('  - "HarnessProfile"\n', "")
    _ = bundle_file.write_text(weakened_text, encoding="utf-8")
    _ = compile_workspace_rules(bundle_file, ws, policy_path=None)
    with pytest.raises(DomainError) as tok_exc:
        _ = check_workspace_rules(bundle_file, ws, policy_path=policy_file)
    assert tok_exc.value.exit_code is ExitCode.POLICY
    assert tok_exc.value.reason_code is ReasonCode.POLICY_VIOLATION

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


def test_negative_matrix_codex_engine_short_circuit_absence_timeout_and_mismatch(
    tmp_path: Path,
) -> None:
    ws = _copy_repo_rules_workspace(tmp_path / "ws")
    bundle_file = ws / "authoring" / "rules" / "bundle.yaml"
    policy_file = ws / "authoring" / "rules" / "policy.yaml"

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

    ws_clean = _copy_repo_rules_workspace(tmp_path / "clean")
    empty_env = {"PATH": ""}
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


def test_r1_council_repo_invariants_substitution_frontmatter_and_precommit_parity(
    tmp_path: Path,
) -> None:
    """Cover A-2 (same-count substitution), A-3 (body frontmatter), and A-10 (pre-commit hook)."""
    import yaml

    # A-2: Same-count substitution removing `git reset --hard` fails policy.yaml exit 3.
    ws_sub = _copy_repo_rules_workspace(tmp_path / "sub")
    b_sub = ws_sub / "authoring" / "rules" / "bundle.yaml"
    p_sub = ws_sub / "authoring" / "rules" / "policy.yaml"
    raw_b = yaml.safe_load(b_sub.read_text(encoding="utf-8"))
    raw_b["exec_policies"][0]["rules"][1] = {
        "pattern": ["noop_cmd", "--dummy"],
        "decision": "forbidden",
        "justification": "Dummy replacement keeping identical count.",
        "match": [["noop_cmd", "--dummy"]],
        "not_match": [["noop_cmd", "--ok"]],
    }
    _ = b_sub.write_text(yaml.safe_dump(raw_b, sort_keys=False), encoding="utf-8")
    with pytest.raises(DomainError) as sub_exc:
        _ = compile_workspace_rules(b_sub, ws_sub, policy_path=p_sub)
    assert sub_exc.value.exit_code is ExitCode.POLICY

    # R2-02: Narrowing `rm -rf` by appending operand `["packages/", ".agents/skills"]` fails exit 3.
    ws_narrow = _copy_repo_rules_workspace(tmp_path / "narrow")
    b_narrow = ws_narrow / "authoring" / "rules" / "bundle.yaml"
    p_narrow = ws_narrow / "authoring" / "rules" / "policy.yaml"
    raw_narrow = yaml.safe_load(b_narrow.read_text(encoding="utf-8"))
    raw_narrow["exec_policies"][0]["rules"][0]["pattern"].append(["packages/", ".agents/skills"])
    _ = b_narrow.write_text(yaml.safe_dump(raw_narrow, sort_keys=False), encoding="utf-8")
    with pytest.raises(DomainError) as narrow_exc:
        _ = compile_workspace_rules(b_narrow, ws_narrow, policy_path=p_narrow)
    assert narrow_exc.value.exit_code is ExitCode.POLICY

    # A-3 / R2-08: Leading YAML frontmatter (plain, whitespace-prefixed, or BOM) fails closed.
    ws_fm = _copy_repo_rules_workspace(tmp_path / "fm")
    sec_body = ws_fm / "authoring/rules/bodies/ase_rule_security_and_subscription.md"
    claude_sec = ws_fm / ".claude/rules/ase_rule_security_and_subscription.md"
    before_bytes = claude_sec.read_bytes()
    orig_body = sec_body.read_text("utf-8")
    for prefix in (
        '---\npaths:\n  - "never/matches.zzz"\n---\n\n',
        '   \n---\npaths:\n  - "x"\n---\n\n',
        "\ufeff---\npaths:\n  - 'x'\n---\n\n",
    ):
        _ = sec_body.write_text(prefix + orig_body, encoding="utf-8")
        with pytest.raises(DomainError) as fm_exc:
            _ = compile_workspace_rules(
                ws_fm / "authoring/rules/bundle.yaml",
                ws_fm,
                policy_path=ws_fm / "authoring/rules/policy.yaml",
            )
        assert fm_exc.value.exit_code is ExitCode.POLICY
        assert claude_sec.read_bytes() == before_bytes

    # A-10: .pre-commit-config.yaml agent-rules-check hook uses optional codex-engine parity.
    precommit = yaml.safe_load((REPO_ROOT / ".pre-commit-config.yaml").read_text("utf-8"))
    hooks = precommit["repos"][0]["hooks"]
    rules_hook = next(h for h in hooks if h["id"] == "agent-rules-check")
    entry = str(rules_hook["entry"])
    assert "agent-gen rules check authoring/rules/bundle.yaml" in entry
    assert "--codex-engine" in entry
    assert "--require-codex" not in entry
    no_codex = check_workspace_rules(
        BUNDLE_PATH,
        REPO_ROOT,
        policy_path=POLICY_PATH,
        codex_engine=True,
        require_codex=False,
        base_env={"PATH": ""},
    )
    assert no_codex.exit_code is ExitCode.OK
    assert no_codex.codex_engine.status == "skipped_absent"
