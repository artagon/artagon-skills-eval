"""Verified isolated entry point for the pinned SkillOpt sleep CLI."""

from __future__ import annotations

import importlib
import os
import sys
import tempfile
from contextlib import chdir, redirect_stderr, redirect_stdout
from pathlib import Path
from typing import Protocol, runtime_checkable

from expression import Error, Ok

from artagon_eval_core.domain.errors import EvalResult
from artagon_eval_core.domain.types import PersistentMap
from artagon_eval_core.shell.custody_fs import PosixFilesystemPort
from artagon_eval_skillopt.pin import SkillOptPin, load_packaged_pin
from artagon_eval_skillopt.pin_tree import verify_installed_sleep_tree
from artagon_eval_skillopt.sleep_policy import (
    authorize_sleep_tokens,
    build_isolated_env,
    python_env_leaks,
)


@runtime_checkable
class SleepMain(Protocol):
    def __call__(self, argv: list[str] | None = None) -> int: ...


def _invoke(tokens: tuple[str, ...]) -> int:
    with tempfile.TemporaryDirectory(prefix="artagon-sleep-child-") as directory:
        root = Path(directory).resolve()
        os.environ["HOME"] = str(root)
        os.environ["TMPDIR"] = str(root)
        os.environ["XDG_CONFIG_HOME"] = str(root)
        os.environ["XDG_DATA_HOME"] = str(root)
        os.environ["XDG_CACHE_HOME"] = str(root)
        os.environ["XDG_STATE_HOME"] = str(root)
        tasks = root / "tasks.json"
        _ = tasks.write_text('{"reviewed":true,"tasks":[]}', encoding="utf-8")
        args = [
            "dry-run",
            "--backend",
            "mock",
            "--project",
            str(root),
            "--tasks-file",
            str(tasks),
            *tokens[1:],
        ]
        with (
            chdir(root),
            open(os.devnull, "w", encoding="utf-8") as sink,
            redirect_stdout(sink),
            redirect_stderr(sink),
        ):
            return _run_upstream(args)


def _run_upstream(args: list[str]) -> int:
    module = importlib.import_module("skillopt_sleep.__main__")
    entry: object = getattr(module, "main", None)
    if not isinstance(entry, SleepMain):
        return 69
    result = entry(args)
    return result if type(result) is int else 6


def _checked_tokens(pin: SkillOptPin, tokens: tuple[str, ...]) -> EvalResult[tuple[str, ...]]:
    return authorize_sleep_tokens(pin, tokens).bind(
        lambda argv: verify_installed_sleep_tree(PosixFilesystemPort(), pin).map(lambda _: argv)
    )


def _execute(tokens: tuple[str, ...], env: PersistentMap[str, str]) -> int:
    os.environ.clear()
    os.environ.update(env.items())
    return _invoke(tokens)


def _checked_main(argv: tuple[str, ...] | None) -> int:
    if not sys.flags.isolated or python_env_leaks(os.environ):
        return 5
    env = build_isolated_env(os.environ)
    if isinstance(env, Error):
        return int(env.error.exit_code)
    tokens = tuple(sys.argv[1:]) if argv is None else argv
    checked = load_packaged_pin().bind(lambda pin: _checked_tokens(pin, tokens))
    match checked:
        case Ok(verified):
            return _execute(verified, env.ok)
        case Error(error):
            return int(error.exit_code)


def main(argv: tuple[str, ...] | None = None) -> int:
    """Validate isolation and the installed pin before loading upstream code."""
    try:
        return _checked_main(argv)
    except ImportError:
        return 69
    except (OSError, ValueError, RuntimeError):
        return 6


if __name__ == "__main__":
    raise SystemExit(main())
