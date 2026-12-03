"""Launch the reviewed sleep command in an isolated child."""

from __future__ import annotations

import os
import sys
import tempfile
from collections.abc import Mapping
from pathlib import Path

from expression import Error, Ok

from artagon_eval_core.domain.errors import EvalResult
from artagon_eval_core.domain.primitives import static_redacted_literal
from artagon_eval_core.ports.effects import SubprocessPort, SubprocessRequest, SubprocessResult
from artagon_eval_core.shell.trial_subprocess import PosixSubprocessPort
from artagon_eval_skillopt._common import process_failed, tamper, unavailable
from artagon_eval_skillopt.pin import load_packaged_pin
from artagon_eval_skillopt.sleep_policy import (
    authorize_sleep_tokens,
    build_isolated_env,
    isolated_child_argv,
)


def _result(result: SubprocessResult) -> EvalResult[None]:
    if result.returncode == 0 and not result.timed_out:
        return Ok(None)
    if result.returncode == 69 and not result.timed_out:
        return Error(
            unavailable(
                "optional_dependency_missing",
                static_redacted_literal(
                    "Pinned SkillOpt distribution or dependency is unavailable"
                ),
            )
        )
    if result.returncode == 5 and not result.timed_out:
        return Error(
            tamper(
                "skillopt_child_isolation_failed",
                static_redacted_literal("SkillOpt child isolation or source verification failed"),
            )
        )
    return Error(
        process_failed(
            "skillopt_child_failed", static_redacted_literal("SkillOpt isolated child failed")
        )
    )


def run_sleep(
    tokens: tuple[str, ...],
    *,
    runner: SubprocessPort | None = None,
    ambient: Mapping[str, str] | None = None,
) -> EvalResult[None]:
    """Authorize before spawn; capture and discard untrusted child output."""
    pin = load_packaged_pin()
    if isinstance(pin, Error):
        return Error(pin.error)
    authorized = authorize_sleep_tokens(pin.ok, tokens)
    if isinstance(authorized, Error):
        return Error(authorized.error)
    env = build_isolated_env(os.environ if ambient is None else ambient)
    if isinstance(env, Error):
        return Error(env.error)
    try:
        with tempfile.TemporaryDirectory(prefix="artagon-sleep-") as directory:
            root = Path(directory).resolve()
            child_env = env.ok.insert("HOME", str(root)).insert("TMPDIR", str(root))
            request = SubprocessRequest(
                argv=isolated_child_argv(Path(sys.executable), authorized.ok),
                cwd=root,
                env=child_env,
                timeout_seconds=60.0,
            )
            return (runner or PosixSubprocessPort()).run(request).bind(_result)
    except OSError:
        return Error(
            process_failed(
                "skillopt_private_dir_failed",
                static_redacted_literal(
                    "Could not create or remove the private SkillOpt directory"
                ),
            )
        )
