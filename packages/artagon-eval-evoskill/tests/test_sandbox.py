from __future__ import annotations

import platform
from dataclasses import replace
from pathlib import Path

import pytest
from expression import Error, Ok

from artagon_eval_core.shell.trial_subprocess import PosixSubprocessPort
from artagon_eval_evoskill.sandbox import admit_sandbox


@pytest.mark.parametrize(("system", "exe"), [("Darwin", "sandbox-exec"), ("Linux", "bwrap")])
def test_wrap_and_probe_share_policy(system, exe, deps, runner, monkeypatch, tmp_path) -> None:
    ws = tmp_path / "workspace (with spaces)"
    ws.mkdir(mode=0o700)
    monkeypatch.setattr(platform, "system", lambda: system)
    cli = Path("/usr/bin/claude")
    policy = admit_sandbox(deps, ws, cli)
    assert isinstance(policy, Ok)
    prefix = policy.ok.prefix
    assert Path(prefix[0]).name == exe
    assert runner.requests[0].argv[: len(prefix)] == prefix
    assert policy.ok.wrap((str(cli), "literal ; arg"))[-2:] == (str(cli), "literal ; arg")
    if system == "Linux":
        assert "--unshare-all" in prefix
        assert ("--bind", str(ws), str(ws)) == prefix[
            prefix.index("--bind") : prefix.index("--bind") + 3
        ]
        assert "--remount-ro" in prefix
    else:
        assert "(deny default)" in prefix[2]
        assert "(deny network*)" in prefix[2]


@pytest.mark.parametrize("cause", ["backend", "escape", "public_workspace"])
def test_probe_failure_refuses_policy(cause, deps, runner, monkeypatch, tmp_path) -> None:
    ws = tmp_path / "trial"
    ws.mkdir(mode=0o700)
    monkeypatch.setattr(platform, "system", lambda: "Linux")
    if cause == "backend":
        del runner.executables["bwrap"]
    elif cause == "public_workspace":
        ws.chmod(0o755)
    else:
        runner.probe_escape = True
    result = admit_sandbox(deps, ws, Path("/bin/sh"))
    assert isinstance(result, Error)
    assert result.error.exit_code == 5
    assert len(runner.requests) == int(cause == "escape")


def test_native_kernel_admission(tmp_path, deps) -> None:
    ws = tmp_path / "trial"
    ws.mkdir(mode=0o700)
    native = replace(deps, subprocess=PosixSubprocessPort())
    result = admit_sandbox(native, ws, Path("/bin/sh"))
    if platform.system() == "Darwin":
        assert isinstance(result, Ok), result
    elif isinstance(result, Error):
        # Linux installations can lack bwrap or disallow namespace creation.
        assert result.error.exit_code == 5
        assert result.error.reason_code in {
            "sandbox_backend_missing",
            "sandbox_probe_failed",
            "sandbox_probe_unavailable",
        }
    else:
        assert "--unshare-all" in result.ok.prefix
