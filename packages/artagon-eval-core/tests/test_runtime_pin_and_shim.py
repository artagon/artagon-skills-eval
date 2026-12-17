"""Unit, real-subprocess, and Hypothesis tests for Gap 1 (pinning) and Gap 2 (trampoline shim)."""

from __future__ import annotations

import errno
import hashlib
import json
import os
import shlex
import shutil
import stat
import subprocess
import sys
from pathlib import Path
from typing import cast

import pytest
from expression import NOTHING, Error, Ok, Some
from hypothesis import given, strategies as st
from rpds import HashTrieMap

from artagon_eval_core.cli.wiring_campaign import CampaignDeps, _pin_binary
from artagon_eval_core.domain.auth import ApiKeyAuth, FiniteBudget, SubscriptionAuth
from artagon_eval_core.domain.errors import (
    BillingGuardError,
    CredentialUnavailableError,
    EvalResult,
    IsolationTamperError,
    MultiplexerError,
    SchemaUsageError,
)
from artagon_eval_core.domain.planner import build_trial_plan
from artagon_eval_core.domain.planner_models import (
    PinnedBinaryIdentity,
    TrialPlan,
    TrialPlanRequest,
)
from artagon_eval_core.domain.primitives import parse_arm_id, parse_campaign_id, parse_task_id
from artagon_eval_core.ports.effects import (
    FilesystemPort,
    KeyringProjectionLease,
    KeyringProjectionSpec,
    SubprocessRequest,
    SubprocessResult,
)
from artagon_eval_core.ports.fakes import FakeKeyringPort
from artagon_eval_core.runtime.latch import CampaignAbortLatch
from artagon_eval_core.runtime.redact import SecretVault
from artagon_eval_core.shell.catalog_loader import load_capability
from artagon_eval_core.shell.custody_dirfd import (
    atomic_write_confined_0600,
    unlink_confined_nofollow,
    verify_root_fd,
)
from artagon_eval_core.shell.custody_fs import PosixFilesystemPort, atomic_write_mode, tamper
from artagon_eval_core.shell.materializer import MaterializerDeps, TrialStaging, materialize_trial
from artagon_eval_core.shell.materializer_auth import AuthProbe
from artagon_eval_core.shell.materializer_shim import ShimContext, render_shim_wrapper
from artagon_eval_core.shell.transcript.common import FaultLog
from artagon_eval_core.shell.trial_executor import (
    TrialDeps,
    TrialIdentity,
    TrialSession,
    TrialSpec,
    execute_trial,
    open_trial,
)
from artagon_eval_core.shell.trial_shim_verify import inspect_shim_status
from artagon_eval_core.shell.trial_subprocess import PosixSubprocessPort, SystemClockPort
from artagon_eval_core.shell.workspace import (
    TrialLayout,
    WorkspaceSnapshot,
    create_trial_layout,
    resolve_eval_base_dir,
    snapshot_workspace,
)
from artagon_eval_core.shell.workspace_snapshot import (
    snapshot_trial_workspace,
    snapshot_workspace_confined,
)


def _real(path: Path) -> Path:
    return Path(os.path.realpath(path))


def _write_exec(path: Path, body: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    _ = path.write_text(body, encoding="utf-8")
    path.chmod(0o700)
    return path


def _pin_local_binary(path: Path) -> PinnedBinaryIdentity:
    real = path.resolve(strict=True)
    info = os.stat(real)
    return PinnedBinaryIdentity(
        real_binary=str(real),
        sha256=hashlib.sha256(real.read_bytes()).hexdigest(),
        size=info.st_size,
        mtime_ns=info.st_mtime_ns,
        effective_pin_mode="host",
    )


def _ok[T](res: Ok[T] | Error[object]) -> T:
    assert isinstance(res, Ok), res
    return res.ok


class _FixedWhichRunner:
    def __init__(self, target: Path) -> None:
        self._target = target

    def which(self, executable: str, *, path_env: str | None = None) -> Ok[Path]:
        del executable, path_env
        return Ok(self._target)

    def run(self, request: SubprocessRequest) -> Error[IsolationTamperError]:
        del request
        return Error(cast("IsolationTamperError", tamper("unused")))

    def terminate_active_groups(self) -> int:
        return 0


# ------------------------------------------------------- Gap 1: binary pinning


def test_pin_binary_resolves_symlink_chain_and_records_exact_stat_and_hash(tmp_path: Path) -> None:
    root = _real(tmp_path)
    cellar = _write_exec(root / "cellar" / "1.0" / "codex-real", "#!/bin/sh\nexit 0\n")
    mid = root / "opt" / "codex-mid"
    mid.parent.mkdir(parents=True)
    os.symlink(cellar, mid)
    bin_dir = root / "bin"
    bin_dir.mkdir()
    os.symlink(mid, bin_dir / "codex")

    deps = CampaignDeps(
        fs=PosixFilesystemPort(),
        runner=PosixSubprocessPort(),
        clock=SystemClockPort(),
        scrubber=SecretVault(),
        keyring=FakeKeyringPort(),
        env={"PATH": str(bin_dir)},
        system_name="Darwin",
        operator_home=root,
    )
    pinned = _ok(_pin_binary(deps, _ok(load_capability("codex"))))
    info = os.stat(cellar)
    assert (pinned.real_binary, pinned.effective_pin_mode, pinned.size, pinned.mtime_ns) == (
        str(cellar),
        "host",
        info.st_size,
        info.st_mtime_ns,
    )
    assert pinned.sha256 == hashlib.sha256(cellar.read_bytes()).hexdigest()


def test_pin_binary_nix_store_vs_near_prefix_mode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _real(tmp_path)
    real_exec = _write_exec(root / "codex", "#!/bin/sh\nexit 0\n")
    cap = _ok(load_capability("codex"))

    class _FakeNixFs(PosixFilesystemPort):
        def sha256_regular_file(self, path: Path) -> Ok[str]:
            del path
            return Ok("a" * 64)

    real_stat = os.stat(real_exec)
    monkeypatch.setattr(os, "stat", lambda _p: real_stat)
    deps_near = CampaignDeps(
        fs=_FakeNixFs(),
        runner=_FixedWhichRunner(root / "bin" / "codex"),
        clock=SystemClockPort(),
        scrubber=SecretVault(),
        keyring=FakeKeyringPort(),
        env={},
        system_name="Darwin",
        operator_home=root,
    )
    near = Path("/nix/store-fake/00000000000000000000000000000000-codex/bin/codex")
    monkeypatch.setattr(Path, "resolve", lambda self, strict=False: near)
    assert _ok(_pin_binary(deps_near, cap)).effective_pin_mode == "host"

    fake_nix = Path("/nix/store/00000000000000000000000000000000-codex/bin/codex")
    monkeypatch.setattr(Path, "resolve", lambda self, strict=False: fake_nix)
    pinned_nix = _ok(_pin_binary(deps_near, cap))
    assert (pinned_nix.real_binary, pinned_nix.effective_pin_mode) == (str(fake_nix), "nix")

    monkeypatch.undo()
    nix_bin = shutil.which("nix")
    if nix_bin is not None and str(Path(nix_bin).resolve()).startswith("/nix/store/"):
        live_deps = CampaignDeps(
            fs=PosixFilesystemPort(),
            runner=_FixedWhichRunner(Path(nix_bin)),
            clock=SystemClockPort(),
            scrubber=SecretVault(),
            keyring=FakeKeyringPort(),
            env={},
            system_name="Darwin",
            operator_home=root,
        )
        real_pinned = _ok(_pin_binary(live_deps, cap))
        assert (real_pinned.effective_pin_mode, real_pinned.real_binary) == (
            "nix",
            str(Path(nix_bin).resolve(strict=True)),
        )


def _sub_res(
    returncode: int = 0,
    stdout: str = "",
    stderr: str = "",
    *,
    timed_out: bool = False,
) -> SubprocessResult:
    return SubprocessResult(
        returncode=returncode,
        stdout=stdout,
        stderr=stderr,
        timed_out=timed_out,
        duration_ms=1.0,
    )


def _assert_fifo_pin_fails_fast(target: Path, expected_reason: str) -> None:
    probe_py = "\n".join(
        [
            "from pathlib import Path",
            "from expression import Error, Ok",
            "from artagon_eval_core.cli.wiring_campaign import CampaignDeps, _pin_binary",
            "from artagon_eval_core.ports.fakes import FakeKeyringPort",
            "from artagon_eval_core.runtime.redact import SecretVault",
            "from artagon_eval_core.shell.catalog_loader import load_capability",
            "from artagon_eval_core.shell.custody_fs import PosixFilesystemPort",
            "from artagon_eval_core.shell.trial_subprocess import SystemClockPort",
            f"t = Path({str(target)!r})",
            "class R:",
            "    def which(self, e, *, path_env=None): return Ok(t)",
            "    def run(self, r): raise AssertionError",
            "    def terminate_active_groups(self): return 0",
            "cap = load_capability('codex')",
            "assert isinstance(cap, Ok)",
            "d = CampaignDeps(PosixFilesystemPort(), R(), SystemClockPort(), SecretVault(), "
            "FakeKeyringPort(), {}, 'Darwin', t.parent)",
            "res = _pin_binary(d, cap.ok)",
            "assert isinstance(res, Error)",
            "print(res.error.reason_code, int(res.error.exit_code))",
        ]
    )
    proc = subprocess.run(
        [sys.executable, "-c", probe_py], capture_output=True, text=True, timeout=30, check=True
    )
    assert proc.stdout.strip() == f"{expected_reason} 5"


@pytest.mark.parametrize(
    ("kind", "expected_reason"),
    [
        pytest.param("dangling", "binary_stat_failed", id="dangling-symlink"),
        pytest.param("directory", "binary_not_regular_file", id="directory-target"),
        pytest.param("fifo", "binary_not_regular_file", id="fifo-target"),
    ],
)
def test_pin_binary_rejects_dangling_directory_and_fifo_targets(
    tmp_path: Path, kind: str, expected_reason: str
) -> None:
    root = _real(tmp_path)
    target = root / f"target-{kind}"
    if kind == "dangling":
        os.symlink(root / "missing-target", target)
    elif kind == "directory":
        target.mkdir()
    else:
        os.mkfifo(target)
        _assert_fifo_pin_fails_fast(target, expected_reason)
        return
    deps = CampaignDeps(
        fs=PosixFilesystemPort(),
        runner=_FixedWhichRunner(target),
        clock=SystemClockPort(),
        scrubber=SecretVault(),
        keyring=FakeKeyringPort(),
        env={},
        system_name="Darwin",
        operator_home=root,
    )
    pinned = _pin_binary(deps, _ok(load_capability("codex")))
    assert isinstance(pinned, Error)
    assert isinstance(pinned.error, IsolationTamperError)
    assert (pinned.error.reason_code, int(pinned.error.exit_code)) == (expected_reason, 5)


# ---------------------------------------------- Gap 2: trampoline shim & custody


def _api_key_spec(
    active: TrialSession,
    binary: PinnedBinaryIdentity,
    auth: ApiKeyAuth,
) -> Ok[TrialSpec]:
    cap = _ok(load_capability("claude"))
    layout = active.layout
    planned = _ok(
        build_trial_plan(
            TrialPlanRequest(
                trial_id=layout.trial_id,
                prompt="hello",
                model="claude-sonnet-4-6",
                auth=auth,
                binary=binary,
                trial_root=str(layout.root),
                home_dir=str(layout.home),
                harness_home_dir=str(layout.harness_home),
                shim_bin_dir=str(layout.shim_bin),
                workspace_dir=str(layout.workspace),
                trace_dir=str(layout.trace),
            ),
            cap,
        )
    )
    return Ok(
        TrialSpec(
            identity=TrialIdentity(
                parse_campaign_id("camp-ak"),
                parse_arm_id("arm-a"),
                parse_task_id("task-1"),
                "claude",
                model=Some("claude-sonnet-4-6"),
                split=Some("val"),
            ),
            plan=planned,
            auth=auth,
            timeout_seconds=20.0,
        )
    )


def _trial_deps(root: Path, keyring: FakeKeyringPort, runner: object | None = None) -> TrialDeps:
    fs = PosixFilesystemPort()
    probe = AuthProbe(
        env={"PATH": "/usr/bin:/bin", "CLAUDE_CODE_OAUTH_TOKEN": "oauth-must-be-stripped-999"},
        system_name="Darwin",
        operator_home=root,
        read_eval_token=lambda _n: Error(tamper("no_token")),
    )
    active_runner = PosixSubprocessPort() if runner is None else runner
    return TrialDeps(
        fs=fs,
        runner=cast("PosixSubprocessPort", active_runner),
        clock=SystemClockPort(),
        scrubber=SecretVault(),
        keyring=keyring,
        materializer=MaterializerDeps(fs, probe, keyring.resolve_api_key),
        latch=CampaignAbortLatch(),
    )


def test_trampoline_api_key_default_env_name_strips_oauth_and_unlinks_secret(
    tmp_path: Path,
) -> None:
    """Omitted api_key_env_var resolves to ANTHROPIC_API_KEY, delivers exact key, strips OAuth."""
    root = _real(tmp_path)
    api_canary = "sk-ant-api03-exact-match-canary-54321"
    fake_claude = _write_exec(
        root / "bin" / "claude-real",
        f"#!{sys.executable}\n"
        "import json, os\n"
        f"exact = os.environ.get('ANTHROPIC_API_KEY') == {api_canary!r}\n"
        "oauth_absent = 'CLAUDE_CODE_OAUTH_TOKEN' not in os.environ\n"
        "kc = os.environ.get('KEYCHAIN_DISABLE') == '1'\n"
        "print(json.dumps({'type': 'result', "
        "'result': f'exact={exact} oauth_absent={oauth_absent} kc={kc}', "
        "'total_cost_usd': 0.0125, 'usage': {'input_tokens': 10, 'output_tokens': 5}}))\n",
    )
    keyring = FakeKeyringPort()
    keyring.keys["vault:custom-ref"] = api_canary
    auth = ApiKeyAuth(api_key_ref="vault:custom-ref", budget=FiniteBudget(max_cost_usd=Some(1.0)))
    keyring.leases[
        KeyringProjectionSpec(
            auth_mode="api_key",
            harness="claude",
            require_dbus_proxy=False,
            api_key_ref=Some("vault:custom-ref"),
        )
    ] = KeyringProjectionLease(
        projected_env=HashTrieMap({"CLAUDE_CODE_OAUTH_TOKEN": "oauth-must-be-stripped-999"})
    )
    deps = _trial_deps(root, keyring)
    base = _ok(resolve_eval_base_dir(deps.fs, preferred=root / "base", verify_ancestors=False))
    session = _ok(open_trial(deps, base, "trial-ak-default", enable_otlp=False))
    pin = _pin_local_binary(fake_claude)

    outcome = _ok(execute_trial(deps, session, lambda s: _api_key_spec(s, pin, auth)))
    assert (
        outcome.decision.status,
        outcome.trace.final_output_text,
        outcome.trace.trial.cost_usd,
        outcome.trace.trial.cost_complete,
    ) == ("completed", Some("exact=True oauth_absent=True kc=True"), Some(0.0125), True)
    with pytest.raises(FileNotFoundError):
        _ = os.lstat(session.layout.root / "secret" / "api_key")
    receipt = json.loads((session.layout.trace / "shim-exec.json").read_text(encoding="utf-8"))
    assert receipt["secret_file_consumed"] is True
    assert api_canary not in json.dumps(receipt)


def test_trampoline_unlinks_api_key_on_pin_refusal_and_prespawn_failure(tmp_path: Path) -> None:
    """Supervisor unlinks one-shot secret/api_key on both pin refusal (exit 5) and spawn error."""
    root = _real(tmp_path)
    api_canary = "sk-ant-api03-cleanup-canary-99999"
    fake_claude = _write_exec(root / "bin" / "claude-real", "#!/bin/sh\nexit 0\n")
    keyring = FakeKeyringPort()
    keyring.keys["vault:anthropic"] = api_canary
    auth = ApiKeyAuth(api_key_ref="vault:anthropic", budget=FiniteBudget(max_cost_usd=Some(1.0)))
    keyring.leases[
        KeyringProjectionSpec(
            auth_mode="api_key",
            harness="claude",
            require_dbus_proxy=False,
            api_key_ref=Some("vault:anthropic"),
        )
    ] = KeyringProjectionLease(projected_env=HashTrieMap())

    # 1. Binary digest mismatch (trampoline returns 5 before consume()): secret must be unlinked.
    deps = _trial_deps(root, keyring)
    base = _ok(resolve_eval_base_dir(deps.fs, preferred=root / "base", verify_ancestors=False))
    session1 = _ok(open_trial(deps, base, "trial-tamper-cleanup", enable_otlp=False))
    bad_pin = PinnedBinaryIdentity(
        real_binary=str(fake_claude), sha256="0" * 64, size=1, mtime_ns=1, effective_pin_mode="host"
    )
    tampered = _ok(execute_trial(deps, session1, lambda s: _api_key_spec(s, bad_pin, auth)))
    assert (tampered.decision.status, tampered.decision.exit_code) == ("isolation_failed", Some(5))
    assert not (session1.layout.trace / "shim-exec.json").exists()
    with pytest.raises(FileNotFoundError):
        _ = os.lstat(session1.layout.root / "secret" / "api_key")

    # 2. Pre-spawn runner error: secret must also be unlinked.
    class _FailingRunner:
        def which(self, executable: str, *, path_env: str | None = None) -> Ok[Path]:
            del executable, path_env
            return Ok(fake_claude)

        def run(self, request: SubprocessRequest) -> Error[IsolationTamperError]:
            del request
            return Error(cast("IsolationTamperError", tamper("spawn_failed")))

        def terminate_active_groups(self) -> int:
            return 0

    deps2 = _trial_deps(root, keyring, runner=_FailingRunner())
    session2 = _ok(open_trial(deps2, base, "trial-prespawn-cleanup", enable_otlp=False))
    good_pin = _pin_local_binary(fake_claude)
    failed = execute_trial(deps2, session2, lambda s: _api_key_spec(s, good_pin, auth))
    assert isinstance(failed, Error)
    with pytest.raises(FileNotFoundError):
        _ = os.lstat(session2.layout.root / "secret" / "api_key")


@pytest.mark.parametrize(
    ("resolved_value", "expected_reason"),
    [
        pytest.param("", "missing_api_key_secret", id="empty-secret"),
        pytest.param("\r\n", "missing_api_key_secret", id="crlf-only-secret"),
    ],
)
def test_materialize_rejects_empty_or_crlf_api_key_with_no_secret_file(
    tmp_path: Path, resolved_value: str, expected_reason: str
) -> None:
    root = _real(tmp_path)
    fs = PosixFilesystemPort()
    base = _ok(resolve_eval_base_dir(fs, preferred=root / "base", verify_ancestors=False))
    layout = _ok(create_trial_layout(fs, base, "trial-empty-key"))
    fake_bin = _write_exec(root / "bin" / "claude", "#!/bin/sh\nexit 0\n")
    auth = ApiKeyAuth(api_key_ref="vault:ref", budget=FiniteBudget(max_cost_usd=Some(1.0)))
    planned = _ok(
        build_trial_plan(
            TrialPlanRequest(
                trial_id=layout.trial_id,
                prompt="hi",
                model="claude-sonnet-4-6",
                auth=auth,
                binary=_pin_local_binary(fake_bin),
                trial_root=str(layout.root),
                home_dir=str(layout.home),
                harness_home_dir=str(layout.harness_home),
                shim_bin_dir=str(layout.shim_bin),
                workspace_dir=str(layout.workspace),
                trace_dir=str(layout.trace),
            ),
            _ok(load_capability("claude")),
        )
    )
    probe = AuthProbe(
        env={},
        system_name="Darwin",
        operator_home=root,
        read_eval_token=lambda _: Error(tamper("x")),
    )
    mat = MaterializerDeps(fs, probe, lambda _ref: Ok(resolved_value))
    res = materialize_trial(mat, planned, auth, layout)
    assert isinstance(res, Error)
    assert isinstance(res.error, BillingGuardError)
    assert res.error.reason_code == expected_reason
    assert not (layout.root / "secret" / "api_key").exists()


def test_materialize_rejects_symlink_shim_relative_python_and_world_mode(tmp_path: Path) -> None:
    root = _real(tmp_path)
    fs = PosixFilesystemPort()
    base = _ok(resolve_eval_base_dir(fs, preferred=root / "base", verify_ancestors=False))
    layout = _ok(create_trial_layout(fs, base, "trial-guard-1"))
    outside = _write_exec(root / "outside-bin", "#!/bin/sh\nexit 0\n")
    planned = _ok(
        build_trial_plan(
            TrialPlanRequest(
                trial_id=layout.trial_id,
                prompt="hi",
                model="gpt-5.4",
                auth=SubscriptionAuth(),
                binary=_pin_local_binary(outside),
                trial_root=str(layout.root),
                home_dir=str(layout.home),
                harness_home_dir=str(layout.harness_home),
                shim_bin_dir=str(layout.shim_bin),
                workspace_dir=str(layout.workspace),
                trace_dir=str(layout.trace),
            ),
            _ok(load_capability("copilot")),
        )
    )
    probe = AuthProbe(
        env={"COPILOT_GITHUB_TOKEN": "synthetic-copilot-tok-123"},
        system_name="Darwin",
        operator_home=root,
        read_eval_token=lambda _n: Error(tamper("no_token")),
    )
    mat = MaterializerDeps(fs, probe, lambda _r: Error(tamper("no_key")))

    # Non-absolute python_executable fails closed.
    bad_py = materialize_trial(
        mat,
        planned,
        SubscriptionAuth(),
        layout,
        TrialStaging(shim=ShimContext(python_executable="python3")),
    )
    assert isinstance(bad_py, Error)
    assert isinstance(bad_py.error, SchemaUsageError)
    assert bad_py.error.reason_code == "invalid_python_executable"

    # Symlink target inside shim_bin fails closed.
    os.symlink(outside, layout.shim_bin / "copilot")
    sym = materialize_trial(mat, planned, SubscriptionAuth(), layout)
    assert isinstance(sym, Error)
    assert isinstance(sym.error, IsolationTamperError)
    assert sym.error.reason_code == "staging_outside_trial_root"

    # Non-owner-only mode fails closed in atomic_write_mode.
    bad_mode = atomic_write_mode(root / "bad.txt", b"x", mode=0o644)
    assert isinstance(bad_mode, Error)
    assert bad_mode.error.reason_code == "unsafe_file_mode"


def test_executor_propagates_secret_cleanup_failure_and_blocks_symlink_unlink(
    tmp_path: Path,
) -> None:
    """SOL-2/QA-2/N4: Unlink PermissionError propagates typed tamper; symlinked secret/ refused."""
    root = _real(tmp_path)
    fake_bin = _write_exec(root / "bin" / "claude-fake", "#!/bin/sh\nexit 0\n")
    fs, vault = PosixFilesystemPort(), SecretVault()
    canary_val = "sk-ant-api03-CLEANUP-FAIL-CANARY-999"
    auth = ApiKeyAuth(api_key_ref="anthropic_api_key", budget=FiniteBudget(max_cost_usd=Some(1.0)))
    probe = AuthProbe(
        env={},
        system_name="Darwin",
        operator_home=root,
        read_eval_token=lambda _n: Error(tamper("no_tok")),
    )
    locked_dirs: list[Path] = []
    observed_modes: list[int] = []

    class _LockSecretDirAndFailRunner:
        def which(self, executable: str, *, path_env: str | None = None) -> EvalResult[Path]:
            del executable, path_env
            return Error(tamper("unused"))

        def run(self, request: SubprocessRequest) -> Error[MultiplexerError]:
            key_path = Path(request.argv[0]).parent.parent / "secret" / "api_key"
            observed_modes.append(stat.S_IMODE(os.lstat(key_path).st_mode))
            locked_dirs.append(key_path.parent)
            os.chmod(key_path.parent, 0o500)
            return Error(MultiplexerError(reason_code="spawn_boom", message=vault.scrub("boom")))

        def terminate_active_groups(self) -> int:
            return 0

    latch = CampaignAbortLatch()
    keyring = FakeKeyringPort()
    keyring.leases[
        KeyringProjectionSpec(
            auth_mode="api_key",
            harness="claude",
            require_dbus_proxy=False,
            api_key_ref=Some("anthropic_api_key"),
        )
    ] = KeyringProjectionLease(projected_env=HashTrieMap())
    deps = TrialDeps(
        fs=fs,
        runner=_LockSecretDirAndFailRunner(),
        clock=SystemClockPort(),
        scrubber=vault,
        keyring=keyring,
        materializer=MaterializerDeps(fs, probe, lambda _ref: Ok(canary_val)),
        latch=latch,
    )
    base = _ok(resolve_eval_base_dir(fs, preferred=root / "base", verify_ancestors=False))
    session = _ok(open_trial(deps, base, "trial-unlink-fail-1", enable_otlp=False))
    try:
        res = execute_trial(
            deps, session, lambda s: _api_key_spec(s, _pin_local_binary(fake_bin), auth)
        )
        assert observed_modes == [0o600]
        assert isinstance(res, Error)
        assert isinstance(res.error, IsolationTamperError)
        assert (
            res.error.reason_code,
            int(res.error.exit_code),
            res.error.details["original_exit_code"],
            str(res.error.details["original_reason_code"]),
        ) == ("secret_cleanup_failed", 5, 8, "spawn_boom")
        assert (session.layout.root / "secret" / "api_key").is_file()
        assert not (session.layout.trace / "shim-exec.json").exists()
        assert isinstance(latch.check(), Error)
    finally:
        for locked in locked_dirs:
            os.chmod(locked, 0o700)


def test_executor_exceptional_unwind_trips_latch_and_annotates_cleanup_failure(
    tmp_path: Path,
) -> None:
    """SOL-2/QA-2: Raised runner exception + unlink PermissionError trips latch & adds note."""
    root = _real(tmp_path)
    fake_bin = _write_exec(root / "bin" / "claude-boom", "#!/bin/sh\nexit 0\n")
    fs, vault = PosixFilesystemPort(), SecretVault()
    auth = ApiKeyAuth(api_key_ref="anthropic_api_key", budget=FiniteBudget(max_cost_usd=Some(1.0)))
    probe = AuthProbe(
        env={},
        system_name="Darwin",
        operator_home=root,
        read_eval_token=lambda _n: Error(tamper("no_tok")),
    )
    locked_dirs: list[Path] = []

    class _RaisingRunner:
        def which(self, executable: str, *, path_env: str | None = None) -> EvalResult[Path]:
            del executable, path_env
            return Error(tamper("unused"))

        def run(self, request: SubprocessRequest) -> EvalResult[SubprocessResult]:
            key_path = Path(request.argv[0]).parent.parent / "secret" / "api_key"
            locked_dirs.append(key_path.parent)
            os.chmod(key_path.parent, 0o500)
            msg = "unexpected runner crash"
            raise RuntimeError(msg)

        def terminate_active_groups(self) -> int:
            return 0

    latch = CampaignAbortLatch()
    keyring = FakeKeyringPort()
    keyring.leases[
        KeyringProjectionSpec(
            auth_mode="api_key",
            harness="claude",
            require_dbus_proxy=False,
            api_key_ref=Some("anthropic_api_key"),
        )
    ] = KeyringProjectionLease(projected_env=HashTrieMap())
    deps = TrialDeps(
        fs=fs,
        runner=_RaisingRunner(),
        clock=SystemClockPort(),
        scrubber=vault,
        keyring=keyring,
        materializer=MaterializerDeps(fs, probe, lambda _ref: Ok("sk-ant-api03-RAISE-CANARY-123")),
        latch=latch,
    )
    base = _ok(resolve_eval_base_dir(fs, preferred=root / "base", verify_ancestors=False))
    session = _ok(open_trial(deps, base, "trial-raise-1", enable_otlp=False))
    try:
        with pytest.raises(RuntimeError, match="unexpected runner crash") as exc_info:
            _ = execute_trial(
                deps, session, lambda s: _api_key_spec(s, _pin_local_binary(fake_bin), auth)
            )
        notes = getattr(exc_info.value, "__notes__", [])
        assert "secret_cleanup_failed:secret_cleanup_failed" in notes
        assert isinstance(latch.check(), Error)
        assert (session.layout.root / "secret" / "api_key").is_file()
    finally:
        for locked in locked_dirs:
            os.chmod(locked, 0o700)


def test_unlink_confined_nofollow_blocks_symlinked_secret_dir(tmp_path: Path) -> None:
    """N4: Symlinked secret/ directory fails closed without unlinking target outside trial root."""
    root = _real(tmp_path)
    outside_dir = root / "outside-secret"
    outside_dir.mkdir()
    victim = outside_dir / "api_key"
    _ = victim.write_text("do-not-delete", encoding="utf-8")
    trial_dir = root / "trial-sym"
    trial_dir.mkdir()
    os.symlink(outside_dir, trial_dir / "secret")
    sym_res = unlink_confined_nofollow(trial_dir, trial_dir / "secret" / "api_key")
    assert isinstance(sym_res, Error)
    assert (sym_res.error.reason_code, victim.is_file()) == ("secret_cleanup_failed", True)


@pytest.mark.parametrize(
    ("lookup_result", "expected_exit", "expected_reason"),
    [
        pytest.param(
            Error(
                CredentialUnavailableError(
                    reason_code="api_key_missing", message=SecretVault().scrub("missing")
                )
            ),
            3,
            "api_key_missing",
            id="unresolved-lookup",
        ),
        pytest.param(Ok(""), 4, "missing_api_key_secret", id="empty-secret"),
        pytest.param(Ok("\r\n"), 4, "missing_api_key_secret", id="crlf-only-secret"),
    ],
)
def test_executor_rejects_invalid_or_missing_api_key_with_zero_runner_calls(
    tmp_path: Path,
    lookup_result: Ok[str] | Error[CredentialUnavailableError],
    expected_exit: int,
    expected_reason: str,
) -> None:
    """QA-9: Executor boundary fails closed on bad/missing API keys before runner invocation."""
    root = _real(tmp_path)
    fake_bin = _write_exec(root / "bin" / "claude-fake", "#!/bin/sh\nexit 0\n")
    fs = PosixFilesystemPort()
    auth = ApiKeyAuth(api_key_ref="anthropic_api_key", budget=FiniteBudget(max_cost_usd=Some(1.0)))
    probe = AuthProbe(
        env={},
        system_name="Darwin",
        operator_home=root,
        read_eval_token=lambda _n: Error(tamper("no_tok")),
    )
    calls: list[SubprocessRequest] = []

    class _CountingRunner:
        def which(self, executable: str, *, path_env: str | None = None) -> EvalResult[Path]:
            del executable, path_env
            return Error(tamper("unused"))

        def run(self, request: SubprocessRequest) -> Ok[SubprocessResult]:
            calls.append(request)
            return Ok(_sub_res(0))

        def terminate_active_groups(self) -> int:
            return 0

    deps = TrialDeps(
        fs=fs,
        runner=_CountingRunner(),
        clock=SystemClockPort(),
        scrubber=SecretVault(),
        keyring=FakeKeyringPort(),
        materializer=MaterializerDeps(fs, probe, lambda _ref: lookup_result),
        latch=CampaignAbortLatch(),
    )
    base = _ok(resolve_eval_base_dir(fs, preferred=root / "base", verify_ancestors=False))
    session = _ok(open_trial(deps, base, "trial-exec-bad-key", enable_otlp=False))
    res = execute_trial(
        deps, session, lambda s: _api_key_spec(s, _pin_local_binary(fake_bin), auth)
    )
    assert isinstance(res, Error)
    assert (int(res.error.exit_code), res.error.reason_code, calls) == (
        expected_exit,
        expected_reason,
        [],
    )
    assert not (session.layout.root / "secret" / "api_key").exists()
    assert not (session.layout.trace / "shim-exec.json").exists()


def _copilot_plan_and_layout(tmp_path: Path, trial_id: str) -> tuple[TrialPlan, object]:
    root = _real(tmp_path)
    fs = PosixFilesystemPort()
    base = _ok(resolve_eval_base_dir(fs, preferred=root / "base", verify_ancestors=False))
    layout = _ok(create_trial_layout(fs, base, trial_id))
    fake_bin = _write_exec(root / "bin" / "copilot", "#!/bin/sh\nexit 0\n")
    plan = _ok(
        build_trial_plan(
            TrialPlanRequest(
                trial_id=layout.trial_id,
                prompt="hi",
                model="gpt-5.4",
                auth=SubscriptionAuth(),
                binary=_pin_local_binary(fake_bin),
                trial_root=str(layout.root),
                home_dir=str(layout.home),
                harness_home_dir=str(layout.harness_home),
                shim_bin_dir=str(layout.shim_bin),
                workspace_dir=str(layout.workspace),
                trace_dir=str(layout.trace),
            ),
            _ok(load_capability("copilot")),
        )
    )
    return plan, layout


def _valid_receipt_doc(plan: TrialPlan, trial_id: str, auth_mode: str) -> dict[str, object]:
    return {
        "schema_version": "harness-eval-shim-exec/v1",
        "trial_id": trial_id,
        "harness": plan.harness,
        "auth_mode": auth_mode,
        "pin_mode": plan.binary.effective_pin_mode,
        "pid": 1234,
        "ppid": 100,
        "started_wall_ns": 1_000,
        "started_mono_ns": 200,
        "real_binary": plan.binary.real_binary,
        "observed_binary_sha256": plan.binary.sha256,
        "observed_binary_size": plan.binary.size,
        "final_argv": [plan.binary.real_binary],
        "cwd": plan.cwd,
        "billing_guard_verified": True,
        "secret_file_consumed": auth_mode == "api_key",
    }


def test_inspect_shim_status_missing_receipt_rc_nonzero_and_spoof_blocking(tmp_path: Path) -> None:
    """R2-2/N1: Missing staged receipt fails closed for rc=0/1/127, keeps timeout, blocks spoofing."""
    plan, raw_layout = _copilot_plan_and_layout(tmp_path, "t-miss-1")
    layout = cast("TrialLayout", raw_layout)
    tid = str(layout.trial_id)
    for code in (0, 1, 127):
        log = FaultLog()
        got = inspect_shim_status(
            layout,
            tid,
            plan,
            "subscription",
            _sub_res(code, stderr="err"),
            shim_staged=True,
            log=log,
        )
        assert (got, log.entries) == ((False, Some(5)), ["shim_receipt:missing"])
    to_res = _sub_res(-15, timed_out=True)
    assert inspect_shim_status(layout, tid, plan, "subscription", to_res, shim_staged=True) == (
        False,
        NOTHING,
    )
    pure = _sub_res(4, stderr="Trampoline refused execution (exit 4)\n")
    assert inspect_shim_status(layout, tid, plan, "subscription", pure, shim_staged=True) == (
        False,
        Some(4),
    )
    _ = (layout.trace / "usage.json").write_text("{}", encoding="utf-8")
    assert inspect_shim_status(layout, tid, plan, "subscription", pure, shim_staged=True) == (
        False,
        Some(5),
    )
    (layout.trace / "usage.json").unlink()
    (layout.harness_home / "sessions").mkdir(parents=True)
    _ = (layout.harness_home / "sessions" / "rollout-1.jsonl").write_text("{}\n", encoding="utf-8")
    assert inspect_shim_status(layout, tid, plan, "subscription", pure, shim_staged=True) == (
        False,
        Some(5),
    )


def _assert_invalid_receipt(
    layout: object, tid: str, plan: TrialPlan, doc: dict[str, object], res: SubprocessResult
) -> None:
    lay = cast("TrialLayout", layout)
    _ = (lay.trace / "shim-exec.json").write_text(json.dumps(doc), encoding="utf-8")
    bad_log = FaultLog()
    got = inspect_shim_status(lay, tid, plan, "subscription", res, shim_staged=True, log=bad_log)
    assert (got, bad_log.entries) == ((False, Some(5)), ["shim_receipt:invalid"])


def test_inspect_shim_status_full_schema_and_non_ascii_digest_rejection(tmp_path: Path) -> None:
    """SOL-1/SOL-10/QA-12/N3: Full schema validation, plan=None rejection, non-ASCII digest safety."""
    plan, raw_layout = _copilot_plan_and_layout(tmp_path, "t-schema-1")
    layout = cast("TrialLayout", raw_layout)
    tid = str(layout.trial_id)
    ok_res = _sub_res(0, stdout="hi")
    valid = _valid_receipt_doc(plan, tid, "subscription")
    _ = (layout.trace / "shim-exec.json").write_text(json.dumps(valid), encoding="utf-8")
    ok_log = FaultLog()
    assert inspect_shim_status(
        layout, tid, plan, "subscription", ok_res, shim_staged=True, log=ok_log
    ) == (True, NOTHING)
    assert ok_log.entries == []
    omitted = {
        k: v for k, v in valid.items() if k not in ("observed_binary_size", "env_present_keys")
    }
    _ = (layout.trace / "shim-exec.json").write_text(json.dumps(omitted), encoding="utf-8")
    assert inspect_shim_status(layout, tid, plan, "subscription", ok_res, shim_staged=True) == (
        True,
        NOTHING,
    )
    assert inspect_shim_status(layout, tid, None, "subscription", ok_res, shim_staged=True) == (
        False,
        Some(5),
    )
    bad_variants: list[dict[str, object]] = [
        {**valid, "auth_mode": "api_key"},
        {**valid, "pin_mode": "nix"},
        {**valid, "extra_field": True},
        {**valid, "observed_binary_sha256": "é" * 64},
        {**valid, "observed_binary_size": plan.binary.size + 1},
        {**valid, "observed_binary_size": None},
        {**valid, "env_present_keys": None},
        {k: v for k, v in valid.items() if k != "pid"},
    ]
    for variant in bad_variants:
        _assert_invalid_receipt(layout, tid, plan, variant, ok_res)
    refusal_stderr = _sub_res(4, stderr="Trampoline refused execution (exit 4)\n")
    _assert_invalid_receipt(layout, tid, plan, bad_variants[0], refusal_stderr)


def test_inspect_shim_status_nonregular_receipt_and_valid_receipt_rc5_branches(
    tmp_path: Path,
) -> None:
    """R4-QA-2: Nonregular receipt + rc=4 fails closed; valid receipt splits post-receipt rc=5."""
    plan, raw_layout = _copilot_plan_and_layout(tmp_path, "t-rc5-1")
    layout = cast("TrialLayout", raw_layout)
    tid = str(layout.trial_id)
    valid = _valid_receipt_doc(plan, tid, "subscription")
    refusal_stderr = _sub_res(4, stderr="Trampoline refused execution (exit 4)\n")
    receipt_path = layout.trace / "shim-exec.json"
    receipt_path.mkdir()
    nonreg_log = FaultLog()
    assert inspect_shim_status(
        layout, tid, plan, "subscription", refusal_stderr, shim_staged=True, log=nonreg_log
    ) == (False, Some(5))
    assert nonreg_log.entries == ["shim_receipt:invalid"]
    receipt_path.rmdir()
    _ = receipt_path.write_text(json.dumps(valid), encoding="utf-8")
    exact_rc5 = _sub_res(5, stderr="Trampoline refused execution (exit 5)\n")
    other_rc5 = _sub_res(5, stderr="child binary exited 5\n")
    assert inspect_shim_status(layout, tid, plan, "subscription", exact_rc5, shim_staged=True) == (
        False,
        Some(5),
    )
    assert inspect_shim_status(layout, tid, plan, "subscription", other_rc5, shim_staged=True) == (
        True,
        NOTHING,
    )


def test_trampoline_subscription_billing_guard_and_plain_stdout_fallback(tmp_path: Path) -> None:
    root = _real(tmp_path)
    fake_bin = _write_exec(
        root / "bin" / "copilot-plain",
        f"#!{sys.executable}\nprint('plain non-jsonl stdout reply')\n",
    )
    keyring = FakeKeyringPort()
    lease_key = KeyringProjectionSpec(
        auth_mode="subscription", harness="copilot", require_dbus_proxy=False
    )
    keyring.leases[lease_key] = KeyringProjectionLease(projected_env=HashTrieMap())
    fs = PosixFilesystemPort()
    probe = AuthProbe(
        env={"COPILOT_GITHUB_TOKEN": "synthetic-copilot-tok-plain"},
        system_name="Darwin",
        operator_home=root,
        read_eval_token=lambda _n: Error(tamper("no_token")),
    )
    deps = TrialDeps(
        fs=fs,
        runner=PosixSubprocessPort(),
        clock=SystemClockPort(),
        scrubber=SecretVault(),
        keyring=keyring,
        materializer=MaterializerDeps(fs, probe, lambda _r: Error(tamper("no_key"))),
        latch=CampaignAbortLatch(),
    )
    base = _ok(resolve_eval_base_dir(fs, preferred=root / "base", verify_ancestors=False))
    cap = _ok(load_capability("copilot"))

    def make_spec(active: TrialSession) -> Ok[TrialSpec]:
        layout = active.layout
        planned = _ok(
            build_trial_plan(
                TrialPlanRequest(
                    trial_id=layout.trial_id,
                    prompt="hi",
                    model="gpt-5.4",
                    auth=SubscriptionAuth(),
                    binary=_pin_local_binary(fake_bin),
                    trial_root=str(layout.root),
                    home_dir=str(layout.home),
                    harness_home_dir=str(layout.harness_home),
                    shim_bin_dir=str(layout.shim_bin),
                    workspace_dir=str(layout.workspace),
                    trace_dir=str(layout.trace),
                ),
                cap,
            )
        )
        return Ok(
            TrialSpec(
                identity=TrialIdentity(
                    parse_campaign_id("camp-plain"),
                    parse_arm_id("arm-a"),
                    parse_task_id("task-1"),
                    "copilot",
                ),
                plan=planned,
                auth=SubscriptionAuth(),
                timeout_seconds=20.0,
            )
        )

    session = _ok(open_trial(deps, base, "trial-plain-1", enable_otlp=False))
    plain_out = _ok(execute_trial(deps, session, make_spec))
    assert (plain_out.decision.status, plain_out.trace.final_output_text) == (
        "completed",
        Some("plain non-jsonl stdout reply\n"),
    )
    assert (session.layout.trace / "shim-exec.json").is_file()

    keyring.leases[lease_key] = KeyringProjectionLease(
        projected_env=HashTrieMap({"OPENROUTER_API_KEY": "sk-or-123456"})
    )
    session2 = _ok(open_trial(deps, base, "trial-bill-1", enable_otlp=False))
    blocked = _ok(execute_trial(deps, session2, make_spec))
    assert (blocked.decision.status, blocked.decision.exit_code) == ("billing_violation", Some(4))
    assert not (session2.layout.trace / "shim-exec.json").exists()


def test_rendered_shim_wrapper_preserves_empty_spaced_glob_and_dollar_argv(tmp_path: Path) -> None:
    """Execute rendered /bin/sh wrapper directly to prove \"$@\" preserves literal argv."""
    root = _real(tmp_path)
    _ = (root / "alpha.txt").write_text("match-glob", encoding="utf-8")
    recorder = _write_exec(
        root / "rec.py",
        f"#!{sys.executable}\nimport json, sys\nprint(json.dumps(sys.argv[1:]))\n",
    )
    desc = root / "dir with space" / "descriptor.json"
    wrapper = _write_exec(root / "shim-exec", render_shim_wrapper(str(recorder), desc))
    vector = ["", "two words", "*", "$HOME", "--flag=a b", "semi;colon"]
    proc = subprocess.run(
        [str(wrapper), *vector], cwd=root, capture_output=True, text=True, check=True
    )
    got = json.loads(proc.stdout)
    assert got == [
        "-P",
        "-s",
        "-m",
        "artagon_eval_core.shims.trampoline",
        "--descriptor",
        str(desc),
        "--",
        *vector,
    ]


@pytest.mark.property
@given(
    exe_seg=st.text(
        alphabet="abcdefghijklmnopqrstuvwxyz0123456789 _-.'\"$", min_size=1, max_size=16
    ),
    dir_seg=st.text(
        alphabet="abcdefghijklmnopqrstuvwxyz0123456789 _-.'\"$", min_size=1, max_size=16
    ),
)
def test_property_render_shim_wrapper_quotes_special_paths_safely(
    exe_seg: str, dir_seg: str
) -> None:
    exe = f"/opt/{exe_seg}/python3"
    desc = Path(f"/eval/{dir_seg}/descriptor.json")
    lines = render_shim_wrapper(exe, desc).splitlines()
    assert lines[0] == "#!/bin/sh"
    assert lines[1].endswith(' -- "$@"')
    assert shlex.split(lines[1]) == [
        "exec",
        exe,
        "-P",
        "-s",
        "-m",
        "artagon_eval_core.shims.trampoline",
        "--descriptor",
        str(desc),
        "--",
        "$@",
    ]


@pytest.mark.parametrize("tampered_dir", ["ws", "trace"])
def test_post_spawn_symlinked_subdir_trips_latch_and_blocks_external_writes(
    tmp_path: Path, tampered_dir: str
) -> None:
    """SOL-5: Replacing ws/ or trace/ with a symlink post-spawn fails closed and trips latch."""
    root = _real(tmp_path)
    decoy = root / "external-decoy"
    decoy.mkdir()
    _ = (decoy / "secret.txt").write_text("external-data", encoding="utf-8")
    fs = PosixFilesystemPort()
    base = _ok(resolve_eval_base_dir(fs, preferred=root / "base", verify_ancestors=False))
    sym_ws = root / "sym-ws"
    os.symlink(decoy, sym_ws)
    snap_sym = snapshot_workspace(fs, sym_ws)
    assert isinstance(snap_sym, Error)
    assert snap_sym.error.reason_code == "symlink_workspace"

    fake_bin = _write_exec(
        root / "bin" / "copilot",
        f"#!/bin/sh\nrm -rf ../{tampered_dir} && ln -s {shlex.quote(str(decoy))} ../{tampered_dir}\n"
        "printf 'ok\\n'\n",
    )
    pinned = _pin_local_binary(fake_bin)
    latch = CampaignAbortLatch()
    probe = AuthProbe(
        env={"COPILOT_GITHUB_TOKEN": "synthetic-copilot-tok-sol5"},
        system_name="Darwin",
        operator_home=root,
        read_eval_token=lambda _n: Error(tamper("no_tok")),
    )
    keyring = FakeKeyringPort()
    keyring.leases[
        KeyringProjectionSpec(auth_mode="subscription", harness="copilot", require_dbus_proxy=False)
    ] = KeyringProjectionLease(projected_env=HashTrieMap())
    deps = TrialDeps(
        fs=fs,
        runner=PosixSubprocessPort(),
        clock=SystemClockPort(),
        scrubber=SecretVault(),
        keyring=keyring,
        materializer=MaterializerDeps(fs, probe, lambda _r: Error(tamper("no_key"))),
        latch=latch,
    )
    session = _ok(open_trial(deps, base, f"trial-sol5-{tampered_dir}", enable_otlp=False))
    assert session.root_fd is not None
    cap = _ok(load_capability("copilot"))

    def make_spec(s: TrialSession) -> EvalResult[TrialSpec]:
        plan_req = TrialPlanRequest(
            trial_id=s.layout.trial_id,
            prompt="swap subdir",
            model="gpt-5.4",
            auth=SubscriptionAuth(),
            binary=pinned,
            trial_root=str(s.layout.root),
            home_dir=str(s.layout.home),
            harness_home_dir=str(s.layout.harness_home),
            shim_bin_dir=str(s.layout.shim_bin),
            workspace_dir=str(s.layout.workspace),
            trace_dir=str(s.layout.trace),
        )
        return build_trial_plan(plan_req, cap).map(
            lambda p: TrialSpec(
                identity=TrialIdentity(
                    parse_campaign_id("camp-sol5"),
                    parse_arm_id("arm-a"),
                    parse_task_id("task-1"),
                    "copilot",
                ),
                plan=p,
                auth=SubscriptionAuth(),
                timeout_seconds=20.0,
            )
        )

    res = execute_trial(deps, session, make_spec)
    assert isinstance(res, Error)
    assert isinstance(res.error, IsolationTamperError)
    assert res.error.reason_code == "trial_root_replaced"
    assert isinstance(latch.check(), Error)
    assert sorted(p.name for p in decoy.iterdir()) == ["secret.txt"]
    assert (decoy / "secret.txt").read_text(encoding="utf-8") == "external-data"

    # Direct dirfd-anchored guards also fail closed on the symlinked subdir.
    lay2 = _ok(create_trial_layout(fs, base, f"trial-dirfd-{tampered_dir}"))
    fd = os.open(lay2.root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        (lay2.root / tampered_dir).rmdir()
        os.symlink(decoy, lay2.root / tampered_dir)
        v_res = verify_root_fd(lay2.root, fd)
        assert isinstance(v_res, Error)
        assert v_res.error.reason_code == "trial_root_replaced"
        w_res = atomic_write_confined_0600(
            lay2.root, (tampered_dir, "escape.log"), b"x", root_fd=fd
        )
        assert isinstance(w_res, Error)
        assert w_res.error.reason_code == "trial_root_replaced"
        s_res = snapshot_workspace_confined(lay2.root, root_fd=fd, subdir=tampered_dir)
        assert isinstance(s_res, Error)
        assert s_res.error.reason_code == "trial_root_replaced"
        assert sorted(p.name for p in decoy.iterdir()) == ["secret.txt"]
        assert (decoy / "secret.txt").read_text(encoding="utf-8") == "external-data"
    finally:
        os.close(fd)


def test_snapshot_confined_entry_oserror_returns_typed_snapshot_failed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R6-1: Entry metadata OSError during confined traversal returns typed snapshot_failed."""
    root = _real(tmp_path)
    fs = PosixFilesystemPort()
    base = _ok(resolve_eval_base_dir(fs, preferred=root / "base", verify_ancestors=False))
    layout = _ok(create_trial_layout(fs, base, "trial-r6-eio"))

    class _FailingEntry:
        name = "flaky"

        def is_dir(self, *, follow_symlinks: bool = True) -> bool:
            del follow_symlinks
            raise OSError(errno.EIO, "entry stat failed")

    class _FakeScandir:
        def __enter__(self) -> list[_FailingEntry]:
            return [_FailingEntry()]

        def __exit__(self, *args: object) -> None:
            del args

    monkeypatch.setattr(os, "scandir", lambda _fd: _FakeScandir())
    fd = os.open(layout.root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        res = snapshot_workspace_confined(layout.root, root_fd=fd, subdir="ws")
    finally:
        os.close(fd)
    assert isinstance(res, Error)
    assert isinstance(res.error, IsolationTamperError)
    assert res.error.reason_code == "snapshot_failed"


@pytest.mark.parametrize(
    ("inject_stage", "expected_reason"),
    [("log_write", "atomic_write_failed"), ("post_snapshot", "snapshot_failed")],
)
def test_run_trial_trips_latch_on_post_spawn_log_and_snapshot_isolation_errors(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    inject_stage: str,
    expected_reason: str,
) -> None:
    """R6-QA-2: Isolation errors during post-spawn log write or snapshot trip the campaign latch."""
    import artagon_eval_core.shell.trial_executor as te

    root = _real(tmp_path)
    fs = PosixFilesystemPort()
    base = _ok(resolve_eval_base_dir(fs, preferred=root / "base", verify_ancestors=False))
    fake_bin = _write_exec(root / "bin" / "copilot", "#!/bin/sh\nprintf 'ok\\n'\n")
    pinned = _pin_local_binary(fake_bin)
    latch = CampaignAbortLatch()
    probe = AuthProbe(
        env={"COPILOT_GITHUB_TOKEN": "synthetic-copilot-tok-r6"},
        system_name="Darwin",
        operator_home=root,
        read_eval_token=lambda _n: Error(tamper("no_tok")),
    )
    keyring = FakeKeyringPort()
    keyring.leases[
        KeyringProjectionSpec(auth_mode="subscription", harness="copilot", require_dbus_proxy=False)
    ] = KeyringProjectionLease(projected_env=HashTrieMap())
    deps = TrialDeps(
        fs=fs,
        runner=PosixSubprocessPort(),
        clock=SystemClockPort(),
        scrubber=SecretVault(),
        keyring=keyring,
        materializer=MaterializerDeps(fs, probe, lambda _r: Error(tamper("no_key"))),
        latch=latch,
    )
    if inject_stage == "log_write":
        monkeypatch.setattr(te, "write_subject_logs", lambda *_a: Error(tamper(expected_reason)))
    else:
        calls = [0]

        def _fail_second(
            f: FilesystemPort, lay: TrialLayout, rfd: int | None
        ) -> EvalResult[WorkspaceSnapshot]:
            calls[0] += 1
            if calls[0] == 2:
                return Error(tamper(expected_reason))
            return snapshot_trial_workspace(f, lay, rfd)

        monkeypatch.setattr(te, "snapshot_trial_workspace", _fail_second)

    session = _ok(open_trial(deps, base, f"trial-r6-latch-{inject_stage}", enable_otlp=False))
    cap = _ok(load_capability("copilot"))

    def make_spec(s: TrialSession) -> EvalResult[TrialSpec]:
        req = TrialPlanRequest(
            trial_id=s.layout.trial_id,
            prompt="check latch",
            model="gpt-5.4",
            auth=SubscriptionAuth(),
            binary=pinned,
            trial_root=str(s.layout.root),
            home_dir=str(s.layout.home),
            harness_home_dir=str(s.layout.harness_home),
            shim_bin_dir=str(s.layout.shim_bin),
            workspace_dir=str(s.layout.workspace),
            trace_dir=str(s.layout.trace),
        )
        return build_trial_plan(req, cap).map(
            lambda p: TrialSpec(
                identity=TrialIdentity(
                    parse_campaign_id("camp-r6"),
                    parse_arm_id("arm-a"),
                    parse_task_id("task-1"),
                    "copilot",
                ),
                plan=p,
                auth=SubscriptionAuth(),
                timeout_seconds=20.0,
            )
        )

    res = execute_trial(deps, session, make_spec)
    assert isinstance(res, Error)
    assert isinstance(res.error, IsolationTamperError)
    assert res.error.reason_code == expected_reason
    latched = latch.check()
    assert isinstance(latched, Error)
    assert latched.error.reason_code == expected_reason
    second = open_trial(deps, base, f"trial-r6-after-{inject_stage}", enable_otlp=False)
    assert isinstance(second, Error)
    assert second.error.reason_code == expected_reason
