"""Execute a provider fixture through the real OS sandbox and the public optimizer hook."""

from __future__ import annotations

import platform
from dataclasses import replace

from expression import Error, Ok

from artagon_eval_core.plugins.contracts import OptimizerRequest
from artagon_eval_core.shell.trial_subprocess import PosixSubprocessPort
from artagon_eval_evoskill.plugin import create_optimizer_adapter

_FIXTURE = """#!/bin/sh
set -eu
for prompt do :; done
case "$prompt" in
  "Edit only"*)
    printf '%s\\n' '---' 'name: demo' 'description: Teach a task.' '---' 'winning guidance' > SKILL.md
    result=updated ;;
  *"winning guidance"*) result=match ;;
  *) result=miss ;;
esac
printf '{"type":"result","result":"%s"}\\n' "$result"
"""


def test_kernel_wrapped_tool_trial(opt, deps, wheel, tmp_path) -> None:
    fixture = tmp_path / "fixture-cli"
    fixture.write_text(_FIXTURE)
    fixture.chmod(0o700)

    class FixtureProcess(PosixSubprocessPort):
        def which(self, executable: str, *, path_env: str | None = None):
            if executable == "claude":
                return Ok(fixture)
            return super().which(executable, path_env=path_env)

    native = replace(deps, subprocess=FixtureProcess())
    request = OptimizerRequest.model_validate(dict(opt) | {"os_sandbox_active": True})
    result = create_optimizer_adapter().run_optimization(request, native)
    if isinstance(result, Error) and platform.system() != "Darwin":
        assert result.error.reason_code in {
            "sandbox_backend_missing",
            "sandbox_probe_failed",
            "sandbox_probe_unavailable",
        }
        return
    assert isinstance(result, Ok), result
    assert result.ok.promotion_status == "unpromoted_candidate"
    assert result.ok.launches_used == 4
    assert result.ok.test_executions == 0
    patch = opt.run_dir.path.parents[2] / result.ok.candidate_patch_rel.value
    assert "+winning guidance" in patch.read_text()
