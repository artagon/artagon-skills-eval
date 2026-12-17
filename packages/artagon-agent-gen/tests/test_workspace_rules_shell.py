"""Shell, bounded YAML, dirfd inventory, WAL crash-recovery, and Codex engine tests."""

from __future__ import annotations

import fcntl
import json
import os
import shutil
import sys
import textwrap
from pathlib import Path

import pytest

from artagon_agent_gen.domain.config.drift import DriftKind
from artagon_agent_gen.domain.errors import DomainError, ExitCode, ReasonCode
from artagon_agent_gen.domain.templates.codex_execpolicy import (
    CodexExecPolicyBundle,
    CodexPrefixRule,
    render_codex_execpolicy,
)
from artagon_agent_gen.shell._fs_ops import open_root_dirfd
from artagon_agent_gen.shell.loaders.rules import (
    load_workspace_rule_bundle,
    load_workspace_rule_policy,
    parse_strict_yaml_mapping,
)
from artagon_agent_gen.shell.templates._codex_engine import verify_codex_execpolicies
from artagon_agent_gen.shell.templates._workspace_rules_fs import (
    open_allowlisted_dir_readonly,
)
from artagon_agent_gen.shell.templates._workspace_rules_wal import (
    WalFaultHooks,
    apply_workspace_rules_transaction,
)
from artagon_agent_gen.shell.templates._workspace_rules_wal_io import (
    JOURNAL_FILE_NAME,
    LOCK_FILE_NAME,
    STATE_DIR_NAME,
    open_allowlisted_dir_writable,
)
from artagon_agent_gen.shell.templates.workspace_rules import (
    check_workspace_rules,
    compile_workspace_rules,
    validate_workspace_rules,
)


class _SimulatedCrash(RuntimeError):
    """Sentinel exception simulating process power-loss/crash inside WAL hooks."""


def _write_authoring_fixture(
    root: Path,
    *,
    body_text: str = "# Python Rule\n\nKeep code clean.\n",
    include_codex: bool = True,
) -> tuple[Path, Path]:
    authoring = root / "authoring" / "rules"
    bodies = authoring / "bodies"
    bodies.mkdir(parents=True, exist_ok=True)
    _ = (bodies / "py_rule_clean.md").write_text(body_text, encoding="utf-8")
    _ = (bodies / "ase_rule_sec.md").write_text(
        "# Security\n\nNever commit local `file://` URIs in `artagon-skills-eval`.\n",
        encoding="utf-8",
    )
    codex_yaml = ""
    if include_codex:
        codex_yaml = textwrap.dedent(
            """\
            exec_policies:
              - slug: ase_rule_exec
                header: "Project exec policy"
                rules:
                  - pattern: ["git", "push", ["--force", "-f"]]
                    decision: forbidden
                    justification: "No force push."
                    match:
                      - ["git", "push", "--force", "origin", "main"]
                    not_match:
                      - ["git", "status"]
                  - pattern: ["git", ["commit", "push"]]
                    decision: prompt
                    justification: "Ask before push."
                    match:
                      - ["git", "push", "origin", "main"]
                    not_match:
                      - ["git", "diff"]
            """
        )
    bundle_yaml = (
        textwrap.dedent(
            """\
            schema_version: "rule-gen/v2"
            project_tokens:
              - "artagon-skills-eval"
              - "artagon_eval_*"
            rules:
              - slug: py_rule_clean
                scope: generic
                description: "Generic Python cleanliness rule."
                body:
                  kind: file
                  path: "bodies/py_rule_clean.md"
                claude:
                  kind: paths
                  paths:
                    - "**/*.py"
                antigravity:
                  kind: glob
                  globs:
                    - "**/*.py"
                    - "*.py"
              - slug: ase_rule_sec
                scope: project
                description: "Project security rule."
                body:
                  kind: file
                  path: "bodies/ase_rule_sec.md"
                claude:
                  kind: always
                antigravity:
                  kind: always_on
            """
        )
        + codex_yaml
    )
    bundle_path = authoring / "bundle.yaml"
    _ = bundle_path.write_text(bundle_yaml, encoding="utf-8")
    policy_path = authoring / "policy.yaml"
    _ = policy_path.write_text(
        textwrap.dedent(
            """\
            schema_version: "rule-policy/v1"
            generic_prefixes: ["py_rule_", "sh_rule_"]
            project_prefixes: ["ase_rule_"]
            codex_prefixes: ["py_rule_", "ase_rule_"]
            required_project_tokens: ["artagon-skills-eval", "artagon_eval_*"]
            require_paired_claude_and_antigravity: true
            required_rule_slugs: ["py_rule_clean", "ase_rule_sec"]
            required_codex_policy_slugs: ["ase_rule_exec"]
            require_non_empty_exec_policies: true
            min_codex_forbidden_rules: 1
            min_codex_prompt_rules: 1
            """
        ),
        encoding="utf-8",
    )
    return bundle_path, policy_path


def _make_fake_codex(tmp_path: Path, script_body: str) -> str:
    script = tmp_path / "fake-codex"
    _ = script.write_text(f"#!{sys.executable}\n{script_body}\n", encoding="utf-8")
    os.chmod(script, 0o700)
    return str(script)


# ---------------------------------------------------------------------------
# 1. Bounded YAML loader & dirfd confinement
# ---------------------------------------------------------------------------


def test_strict_yaml_rejects_depth_alias_bomb_duplicates_multidoc_and_nonscalar_keys() -> None:
    deep = "".join(f"{'  ' * i}k{i}:\n" for i in range(36)) + ("  " * 36) + "v: 1\n"
    with pytest.raises(DomainError) as depth_exc:
        _ = parse_strict_yaml_mapping(deep, source_label="deep.yaml")
    assert depth_exc.value.exit_code is ExitCode.VALIDATION

    bomb = (
        "a: &a [x, x, x, x, x, x, x, x, x, x]\n"
        "b: &b [*a, *a, *a, *a, *a, *a, *a, *a, *a, *a]\n"
        "c: &c [*b, *b, *b, *b, *b, *b, *b, *b, *b, *b]\n"
        "d: &d [*c, *c, *c, *c, *c, *c, *c, *c, *c, *c]\n"
    )
    with pytest.raises(DomainError) as bomb_exc:
        _ = parse_strict_yaml_mapping(bomb, source_label="bomb.yaml")
    assert bomb_exc.value.exit_code is ExitCode.VALIDATION

    with pytest.raises(DomainError):
        _ = parse_strict_yaml_mapping("a: 1\n---\nb: 2\n", source_label="multi.yaml")
    with pytest.raises(DomainError):
        _ = parse_strict_yaml_mapping('a: 1\n"a": 2\n', source_label="dup.yaml")
    with pytest.raises(DomainError):
        _ = parse_strict_yaml_mapping("[1, 2]: bad\n", source_label="nonscalar.yaml")
    with pytest.raises(DomainError):
        _ = parse_strict_yaml_mapping("true: 1\n", source_label="boolkey.yaml")


def test_loader_rejects_symlinks_hardlinks_and_out_of_allowlist_dirs(tmp_path: Path) -> None:
    bundle_path, policy_path = _write_authoring_fixture(tmp_path)
    bundle, bodies = load_workspace_rule_bundle(bundle_path)
    assert len(bundle.rules) == 2
    assert "bodies/py_rule_clean.md" in bodies
    policy = load_workspace_rule_policy(policy_path)
    assert policy.require_paired_claude_and_antigravity is True

    # Hardlinked body fails closed.
    hard_dst = tmp_path / "hardlink-copy.md"
    os.link(tmp_path / "authoring" / "rules" / "bodies" / "py_rule_clean.md", hard_dst)
    with pytest.raises(DomainError) as hl_exc:
        _ = load_workspace_rule_bundle(bundle_path)
    assert hl_exc.value.exit_code is ExitCode.PATH_SAFETY
    hard_dst.unlink()

    # Symlinked bundle fails closed.
    sym_bundle = tmp_path / "authoring" / "rules" / "sym.yaml"
    os.symlink(bundle_path, sym_bundle)
    with pytest.raises(DomainError) as sym_exc:
        _ = load_workspace_rule_bundle(sym_bundle)
    assert sym_exc.value.exit_code is ExitCode.PATH_SAFETY

    # Allowlist enforcement rejects AGENTS.md or unknown dirs.
    root_fd, _ = open_root_dirfd(tmp_path)
    try:
        root_dev = os.fstat(root_fd).st_dev
        with pytest.raises(DomainError) as ro_exc:
            _ = open_allowlisted_dir_readonly(root_fd, root_dev, "AGENTS.md")
        assert ro_exc.value.exit_code is ExitCode.PATH_SAFETY
        with pytest.raises(DomainError) as wr_exc:
            _ = open_allowlisted_dir_writable(root_fd, root_dev, ".cursor/rules", WalFaultHooks())
        assert wr_exc.value.exit_code is ExitCode.PATH_SAFETY
    finally:
        os.close(root_fd)


def test_ancestor_symlink_substitution_fails_closed(tmp_path: Path) -> None:
    real_ws = tmp_path / "real-ws"
    real_ws.mkdir()
    bundle_path, policy_path = _write_authoring_fixture(real_ws)
    sym_ws = tmp_path / "sym-ws"
    os.symlink(real_ws, sym_ws)
    with pytest.raises(DomainError) as exc_info:
        _ = compile_workspace_rules(bundle_path, sym_ws, policy_path=policy_path)
    assert exc_info.value.exit_code is ExitCode.PATH_SAFETY
    assert exc_info.value.reason_code is ReasonCode.SYMLINK_REJECTED


# ---------------------------------------------------------------------------
# 2. Shallow fstatat inventory, confidential drift redaction & AGENTS.md invariance
# ---------------------------------------------------------------------------


def test_inventory_detects_all_drift_kinds_and_redacts_confidential_bytes(tmp_path: Path) -> None:
    agents_md = tmp_path / "AGENTS.md"
    agents_original = b"# Root AGENTS\nDo not touch.\n"
    _ = agents_md.write_bytes(agents_original)
    bundle_path, policy_path = _write_authoring_fixture(tmp_path)

    first = compile_workspace_rules(bundle_path, tmp_path, policy_path=policy_path)
    assert len(first.written) == 5
    assert agents_md.read_bytes() == agents_original

    # Clean check passes.
    clean = check_workspace_rules(bundle_path, tmp_path, policy_path=policy_path)
    assert clean.exit_code is ExitCode.OK
    assert not clean.drift.has_drift

    # Inject every drift hazard simultaneously: confidential content edit, mode change,
    # empty subdir, FIFO, symlink, hardlinked extra, and orphan regular file.
    canary = "CONFIDENTIAL-RULE-CANARY-94827-DO-NOT-ECHO"
    _ = (tmp_path / ".claude" / "rules" / "py_rule_clean.md").write_text(
        f"# Edited\n{canary}\n", encoding="utf-8"
    )
    os.chmod(tmp_path / ".agents" / "rules" / "py_rule_clean.md", 0o600)
    (tmp_path / ".claude" / "rules" / "empty-subdir").mkdir()
    os.mkfifo(tmp_path / ".agents" / "rules" / "trap.fifo")
    os.symlink(tmp_path / "AGENTS.md", tmp_path / ".codex" / "rules" / "escape.rules")
    extra_src = tmp_path / "extra-src.md"
    _ = extra_src.write_text("hardlink payload\n", encoding="utf-8")
    os.link(extra_src, tmp_path / ".claude" / "rules" / "hardlinked.md")
    _ = (tmp_path / ".agents" / "rules" / "orphan.md").write_text("orphan\n", encoding="utf-8")

    # Static drift short-circuits Codex engine (fake codex must NOT be invoked).
    invoked_marker = tmp_path / "codex-invoked"
    fake_codex = _make_fake_codex(
        tmp_path,
        f"from pathlib import Path; Path({str(invoked_marker)!r}).write_text('ran')",
    )
    drifted = check_workspace_rules(
        bundle_path,
        tmp_path,
        policy_path=policy_path,
        codex_engine=True,
        require_codex=True,
        codex_bin=fake_codex,
    )
    assert drifted.exit_code is ExitCode.DRIFT
    assert drifted.codex_engine.status == "skipped_static_failed"
    assert not invoked_marker.exists()

    serialized = json.dumps(drifted.to_dict())
    assert canary not in serialized
    kinds = {(str(e.rel_path), e.kind) for e in drifted.drift.entries}
    assert (".claude/rules/py_rule_clean.md", DriftKind.MODIFIED) in kinds
    assert (".agents/rules/py_rule_clean.md", DriftKind.MODE_CHANGED) in kinds
    assert (".claude/rules/empty-subdir", DriftKind.MALFORMED_EXISTING) in kinds
    assert (".agents/rules/trap.fifo", DriftKind.MALFORMED_EXISTING) in kinds
    assert (".codex/rules/escape.rules", DriftKind.SYMLINK_REJECTED) in kinds
    assert (".claude/rules/hardlinked.md", DriftKind.MALFORMED_EXISTING) in kinds
    assert (".agents/rules/orphan.md", DriftKind.ORPHAN) in kinds
    assert agents_md.read_bytes() == agents_original


# ---------------------------------------------------------------------------
# 3. Durable WAL recovery journal: fsync order, creator takeover & crash injection
# ---------------------------------------------------------------------------


def test_wal_first_run_fsync_order_and_creator_takeover(tmp_path: Path) -> None:
    bundle_path, policy_path = _write_authoring_fixture(tmp_path)
    trace: list[str] = []

    # Creator A crashes right after mkdir(STATE_DIR_NAME), BEFORE parent fsync!
    def _crash_after_mkdir() -> None:
        raise _SimulatedCrash("creator A stopped between mkdir and parent fsync")

    with pytest.raises(_SimulatedCrash):
        _ = compile_workspace_rules(
            bundle_path,
            tmp_path,
            policy_path=policy_path,
            fault_hooks=WalFaultHooks(
                on_fsync=trace.append,
                after_state_dir_mkdir=_crash_after_mkdir,
            ),
        )
    assert (tmp_path / STATE_DIR_NAME).is_dir()
    assert trace == []

    # Creator B takes over and MUST still unconditionally fsync state_dir_parent_fd!
    res = compile_workspace_rules(
        bundle_path,
        tmp_path,
        policy_path=policy_path,
        fault_hooks=WalFaultHooks(on_fsync=trace.append),
    )
    assert len(res.written) == 5
    assert res.recovered_journal is False
    assert trace[0] == "state_dir_parent_fd"
    assert trace.index("state_dir_parent_fd") < trace.index("journal_fd")
    assert trace.index("journal_fd") < trace.index("state_dir_fd:publish")
    assert trace.index("state_dir_fd:publish") < trace.index("state_dir_fd:unlink")
    assert not (tmp_path / STATE_DIR_NAME / JOURNAL_FILE_NAME).exists()

    # Second compile is an idempotent no-op.
    second = compile_workspace_rules(bundle_path, tmp_path, policy_path=policy_path)
    assert second.written == ()
    assert len(second.unchanged) == 5


@pytest.mark.parametrize(
    "hook_field",
    [
        "before_journal_publish_fsync",
        "after_journal_publish_fsync",
        "after_first_rename",
        "before_journal_unlink_fsync",
        "after_journal_unlink_fsync",
    ],
)
def test_wal_crash_injection_barriers_and_idempotent_recovery(
    tmp_path: Path,
    hook_field: str,
) -> None:
    bundle_path, policy_path = _write_authoring_fixture(tmp_path, body_text="# V1\n\nBody v1.\n")
    _ = compile_workspace_rules(bundle_path, tmp_path, policy_path=policy_path)
    v1_claude = (tmp_path / ".claude" / "rules" / "py_rule_clean.md").read_text("utf-8")

    # Mutate authoring to V2 and crash at the specified barrier.
    _ = (tmp_path / "authoring" / "rules" / "bodies" / "py_rule_clean.md").write_text(
        "# V2\n\nBody v2.\n", encoding="utf-8"
    )
    seen_renames: list[str] = []

    def _boom() -> None:
        raise _SimulatedCrash(hook_field)

    def _boom_after_first(rel: str) -> None:
        seen_renames.append(rel)
        if len(seen_renames) == 1:
            raise _SimulatedCrash("mid-rename")

    hooks = WalFaultHooks(
        before_journal_publish_fsync=_boom
        if hook_field == "before_journal_publish_fsync"
        else None,
        after_journal_publish_fsync=_boom if hook_field == "after_journal_publish_fsync" else None,
        after_destination_rename=_boom_after_first if hook_field == "after_first_rename" else None,
        before_journal_unlink_fsync=_boom if hook_field == "before_journal_unlink_fsync" else None,
        after_journal_unlink_fsync=_boom if hook_field == "after_journal_unlink_fsync" else None,
    )
    with pytest.raises(_SimulatedCrash):
        _ = compile_workspace_rules(
            bundle_path, tmp_path, policy_path=policy_path, fault_hooks=hooks
        )

    # Also test a crash during recovery itself on the mid-rename case, followed by clean replay.
    if hook_field == "after_first_rename":
        assert (tmp_path / STATE_DIR_NAME / JOURNAL_FILE_NAME).exists()
        with pytest.raises(_SimulatedCrash):
            _ = compile_workspace_rules(
                bundle_path,
                tmp_path,
                policy_path=policy_path,
                fault_hooks=WalFaultHooks(during_recovery=lambda _rel: _boom()),
            )

    recovered = compile_workspace_rules(bundle_path, tmp_path, policy_path=policy_path)
    expect_journal = hook_field in (
        "before_journal_publish_fsync",
        "after_journal_publish_fsync",
        "after_first_rename",
    )
    assert recovered.recovered_journal is expect_journal
    assert (tmp_path / ".claude" / "rules" / "py_rule_clean.md").read_text("utf-8") != v1_claude
    chk = check_workspace_rules(bundle_path, tmp_path, policy_path=policy_path)
    assert chk.exit_code is ExitCode.OK


def test_wal_refuses_intervening_edit_mode_change_and_concurrent_lock(tmp_path: Path) -> None:
    bundle_path, policy_path = _write_authoring_fixture(tmp_path, body_text="# V1\n\nBody v1.\n")
    _ = compile_workspace_rules(bundle_path, tmp_path, policy_path=policy_path)
    _ = (tmp_path / "authoring" / "rules" / "bodies" / "py_rule_clean.md").write_text(
        "# V2\n\nBody v2.\n", encoding="utf-8"
    )

    # Intervening mode change before rename -> refuses with CAS_CONFLICT and rolls back!
    def _chmod_during_tx(rel: str) -> None:
        if rel == ".claude/rules/py_rule_clean.md":
            os.chmod(tmp_path / rel, 0o600)

    with pytest.raises(DomainError) as mode_exc:
        _ = compile_workspace_rules(
            bundle_path,
            tmp_path,
            policy_path=policy_path,
            fault_hooks=WalFaultHooks(before_destination_rename=_chmod_during_tx),
        )
    assert mode_exc.value.exit_code is ExitCode.IO_CONFIG
    assert mode_exc.value.reason_code is ReasonCode.CAS_CONFLICT
    # Earlier rename (.agents/rules/py_rule_clean.md) was rolled back to V1!
    assert "Body v1." in (tmp_path / ".agents" / "rules" / "py_rule_clean.md").read_text("utf-8")
    os.chmod(tmp_path / ".claude" / "rules" / "py_rule_clean.md", 0o644)

    # Intervening external edit after crash -> recovery refuses to clobber!
    with pytest.raises(_SimulatedCrash):
        _ = compile_workspace_rules(
            bundle_path,
            tmp_path,
            policy_path=policy_path,
            fault_hooks=WalFaultHooks(
                after_destination_rename=lambda _rel: (_ for _ in ()).throw(_SimulatedCrash("stop"))
            ),
        )
    _ = (tmp_path / ".agents" / "rules" / "py_rule_clean.md").write_text(
        "# External human edit\n", encoding="utf-8"
    )
    with pytest.raises(DomainError) as rec_exc:
        _ = compile_workspace_rules(bundle_path, tmp_path, policy_path=policy_path)
    assert rec_exc.value.reason_code is ReasonCode.CAS_CONFLICT
    assert "External human edit" in (tmp_path / ".agents" / "rules" / "py_rule_clean.md").read_text(
        "utf-8"
    )

    # Clean up unresolved journal and verify flock contention fails closed.
    (tmp_path / STATE_DIR_NAME / JOURNAL_FILE_NAME).unlink()
    lock_fd = os.open(tmp_path / STATE_DIR_NAME / LOCK_FILE_NAME, os.O_RDWR)
    try:
        fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        root_fd, _ = open_root_dirfd(tmp_path)
        try:
            with pytest.raises(DomainError) as lock_exc:
                _ = apply_workspace_rules_transaction(root_fd, os.fstat(root_fd).st_dev, ())
            assert lock_exc.value.reason_code is ReasonCode.CAS_CONFLICT
        finally:
            os.close(root_fd)
    finally:
        fcntl.flock(lock_fd, fcntl.LOCK_UN)
        os.close(lock_fd)


# ---------------------------------------------------------------------------
# 4. Staged Codex execpolicy engine verification
# ---------------------------------------------------------------------------


def test_codex_engine_missing_sanitized_env_modes_timeout_and_mismatch(tmp_path: Path) -> None:
    bundle = CodexExecPolicyBundle(
        slug="ase_rule_exec",
        header="Test policy",
        rules=(
            CodexPrefixRule(
                pattern=("git", "push", ("--force", "-f")),
                decision="forbidden",
                justification="No force push.",
                match=(("git", "push", "--force", "origin", "main"),),
                not_match=(("git", "status"),),
            ),
            CodexPrefixRule(
                pattern=("git", ("commit", "push")),
                decision="prompt",
                justification="Ask before push.",
                match=(("git", "push", "origin", "main"),),
                not_match=(("git", "diff"),),
            ),
        ),
    )
    snapshots = (("ase_rule_exec.rules", render_codex_execpolicy(bundle).encode("utf-8")),)

    # Missing binary: optional skips, required fails closed.
    skipped = verify_codex_execpolicies(
        (bundle,), snapshots, require_codex=False, base_env={"PATH": ""}
    )
    assert skipped.status == "skipped_absent"
    with pytest.raises(DomainError) as req_exc:
        _ = verify_codex_execpolicies(
            (bundle,), snapshots, require_codex=True, base_env={"PATH": ""}
        )
    assert req_exc.value.exit_code is ExitCode.IO_CONFIG

    # Fake codex checking 0600 staged copy, 0700 tmp dir, -- delimiter, and scrubbed metered env.
    good_codex = _make_fake_codex(
        tmp_path,
        textwrap.dedent(
            """\
            import json, os, stat, sys
            assert "OPENAI_API_KEY" not in os.environ
            assert "ANTHROPIC_API_KEY" not in os.environ
            assert stat.S_IMODE(os.stat(os.getcwd()).st_mode) == 0o700
            args = sys.argv[1:]
            sep = args.index("--")
            rule_path = args[args.index("--rules") + 1]
            assert stat.S_IMODE(os.stat(rule_path).st_mode) == 0o600
            cmd = args[sep + 1:]
            if cmd[:3] == ["git", "push", "--force"]:
                out = {
                    "matchedRules": [
                        {"prefixRuleMatch": {"matchedPrefix": ["git", "push", "--force"], "decision": "forbidden", "justification": "No force push."}},
                        {"prefixRuleMatch": {"matchedPrefix": ["git", "push"], "decision": "prompt", "justification": "Ask before push."}},
                    ],
                    "decision": "forbidden",
                }
            elif cmd[:2] == ["git", "push"]:
                out = {
                    "matchedRules": [
                        {"prefixRuleMatch": {"matchedPrefix": ["git", "push"], "decision": "prompt", "justification": "Ask before push."}},
                    ],
                    "decision": "prompt",
                }
            else:
                out = {"matchedRules": []}
            print(json.dumps(out))
            """
        ),
    )
    ok = verify_codex_execpolicies(
        (bundle,),
        snapshots,
        require_codex=True,
        base_env={
            "PATH": os.environ.get("PATH", ""),
            "OPENAI_API_KEY": "sk-test-must-be-stripped",
            "ANTHROPIC_API_KEY": "sk-ant-must-be-stripped",
        },
        codex_bin=good_codex,
    )
    assert ok.status == "passed"
    assert ok.checked_vectors == 4

    # Decision mismatch fails closed.
    bad_decision = (
        _make_fake_codex(
            tmp_path / "m",
            'import json; print(json.dumps({"matchedRules": [], "decision": "allow"}))',
        )
        if (tmp_path / "m").mkdir() is None
        else ""
    )
    with pytest.raises(DomainError) as mis_exc:
        _ = verify_codex_execpolicies(
            (bundle,), snapshots, require_codex=True, base_env={}, codex_bin=bad_decision
        )
    assert mis_exc.value.exit_code is ExitCode.POLICY

    # Non-zero exit redacts untrusted stderr completely.
    (tmp_path / "e").mkdir()
    err_codex = _make_fake_codex(
        tmp_path / "e",
        'import sys; sys.stderr.write("SECRET-STDERR-CANARY\\n"); sys.exit(2)',
    )
    with pytest.raises(DomainError) as err_exc:
        _ = verify_codex_execpolicies(
            (bundle,), snapshots, require_codex=True, base_env={}, codex_bin=err_codex
        )
    assert "SECRET-STDERR-CANARY" not in str(err_exc.value)
    assert err_exc.value.exit_code is ExitCode.POLICY

    # Malformed JSON fails closed.
    (tmp_path / "j").mkdir()
    bad_json = _make_fake_codex(tmp_path / "j", 'print("{not json")')
    with pytest.raises(DomainError) as json_exc:
        _ = verify_codex_execpolicies(
            (bundle,), snapshots, require_codex=True, base_env={}, codex_bin=bad_json
        )
    assert json_exc.value.exit_code is ExitCode.IO_CONFIG

    # Timeout fails closed.
    (tmp_path / "t").mkdir()
    slow_codex = _make_fake_codex(tmp_path / "t", "import time; time.sleep(5)")
    with pytest.raises(DomainError) as to_exc:
        _ = verify_codex_execpolicies(
            (bundle,),
            snapshots,
            require_codex=True,
            base_env={},
            codex_bin=slow_codex,
            timeout_s=1,
        )
    assert to_exc.value.exit_code is ExitCode.IO_CONFIG


def test_validate_workspace_rules_with_live_codex_when_present(tmp_path: Path) -> None:
    bundle_path, policy_path = _write_authoring_fixture(tmp_path)
    live_codex = shutil.which("codex")
    res = validate_workspace_rules(
        bundle_path,
        policy_path=policy_path,
        codex_engine=True,
        require_codex=False,
        base_env={"PATH": os.environ.get("PATH", "")},
        codex_bin=live_codex,
    )
    assert res.exit_code is ExitCode.OK
    assert res.codex_engine.status == ("passed" if live_codex is not None else "skipped_absent")


def test_wal_absent_entry_rollback_and_corrupt_journal_fail_closed(tmp_path: Path) -> None:
    bundle_path, policy_path = _write_authoring_fixture(tmp_path)
    # Crash after creating first brand-new file -> rollback must remove the newly created file.
    created: list[str] = []

    def _crash_after_first_create(rel: str) -> None:
        created.append(rel)
        if len(created) == 1:
            raise _SimulatedCrash("first-create-crash")

    with pytest.raises(_SimulatedCrash):
        _ = compile_workspace_rules(
            bundle_path,
            tmp_path,
            policy_path=policy_path,
            fault_hooks=WalFaultHooks(after_destination_rename=_crash_after_first_create),
        )
    assert (tmp_path / created[0]).exists()

    # Corrupt journal fails closed with IO_CONFIG before touching destinations.
    journal_path = tmp_path / STATE_DIR_NAME / JOURNAL_FILE_NAME
    saved_journal = journal_path.read_bytes()
    _ = journal_path.write_bytes(b"{corrupt json")
    with pytest.raises(DomainError) as corrupt_exc:
        _ = compile_workspace_rules(bundle_path, tmp_path, policy_path=policy_path)
    assert corrupt_exc.value.exit_code is ExitCode.IO_CONFIG

    # Restoring valid journal completes recovery + clean compile.
    _ = journal_path.write_bytes(saved_journal)
    recovered = compile_workspace_rules(bundle_path, tmp_path, policy_path=policy_path)
    assert recovered.recovered_journal is True
    assert len(recovered.written) == 5
    assert (
        check_workspace_rules(bundle_path, tmp_path, policy_path=policy_path).exit_code
        is ExitCode.OK
    )
