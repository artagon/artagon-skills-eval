"""Verified isolated entry point for the pinned SkillOpt sleep CLI."""

from __future__ import annotations

import importlib
import os
import sys
import tempfile
from collections.abc import Mapping
from contextlib import chdir, redirect_stderr, redirect_stdout
from importlib.abc import SourceLoader
from importlib.machinery import SOURCE_SUFFIXES, FileFinder
from importlib.util import module_from_spec, spec_from_loader
from pathlib import Path
from typing import Protocol, runtime_checkable

from expression import Error, Ok

from artagon_eval_core.domain.errors import EvalResult
from artagon_eval_core.domain.types import PersistentMap
from artagon_eval_core.shell.custody_fs import PosixFilesystemPort
from artagon_eval_skillopt.pin import SkillOptPin, load_packaged_pin
from artagon_eval_skillopt.pin_tree import SleepTreeReceipt, verify_installed_sleep_tree
from artagon_eval_skillopt.sleep_policy import (
    authorize_sleep_tokens,
    build_isolated_env,
    python_env_leaks,
)


@runtime_checkable
class SleepMain(Protocol):
    def __call__(self, argv: list[str] | None = None) -> int: ...


def _invoke(tokens: tuple[str, ...], receipt: SleepTreeReceipt) -> int:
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
            return _run_upstream(args, receipt)


def _run_upstream(args: list[str], receipt: SleepTreeReceipt) -> int:
    sys.dont_write_bytecode = True
    try:
        loader, finder = _verified_finder(receipt)
        sys.path_importer_cache[str(receipt.root)] = finder
        spec = spec_from_loader("skillopt_sleep", loader, is_package=True)
        if spec is None:
            return 69
        package = module_from_spec(spec)
        sys.modules["skillopt_sleep"] = package
        loader.exec_module(package)
    except (OSError, ImportError, ValueError):
        return 5
    module = importlib.import_module("skillopt_sleep.__main__")
    entry: object = getattr(module, "main", None)
    if not isinstance(entry, SleepMain):
        return 69
    result = entry(args)
    return result if type(result) is int else 6


def _verified_finder(
    receipt: SleepTreeReceipt,
) -> tuple[SourceLoader, FileFinder]:
    sources = dict(receipt.sources)

    class _VerifiedSourceLoader(SourceLoader):
        def __init__(self, fullname: str, path: str) -> None:
            self.fullname = fullname
            self.path = path

        def get_filename(self, fullname: str) -> str:
            if fullname != self.fullname:
                raise ImportError
            return self.path

        def get_data(self, path: str) -> bytes:
            try:
                relative = Path(path).relative_to(receipt.root).as_posix()
                return sources[relative]
            except (KeyError, ValueError) as exc:
                raise OSError from exc

        def path_stats(self, path: str) -> dict[str, float | int]:
            data = self.get_data(path)
            return {"mtime": 0, "size": len(data)}

    loader = _VerifiedSourceLoader("skillopt_sleep", str(receipt.root / "__init__.py"))
    finder = FileFinder(str(receipt.root), (_VerifiedSourceLoader, SOURCE_SUFFIXES))
    return loader, finder


def _checked_tokens(
    pin: SkillOptPin, tokens: tuple[str, ...]
) -> EvalResult[tuple[tuple[str, ...], SleepTreeReceipt]]:
    return authorize_sleep_tokens(pin, tokens).bind(
        lambda argv: verify_installed_sleep_tree(PosixFilesystemPort(), pin).map(
            lambda receipt: (argv, receipt)
        )
    )


def _execute(
    tokens: tuple[str, ...], env: PersistentMap[str, str], receipt: SleepTreeReceipt
) -> int:
    os.environ.clear()
    os.environ.update(env.items())
    return _invoke(tokens, receipt)


def _has_unsafe_python_env(env: Mapping[str, str]) -> bool:
    # Nix `python.withPackages` binary wrappers inject `PYTHONNOUSERSITE=true` on exec.
    return any(
        not (key == "PYTHONNOUSERSITE" and env.get(key) in {"1", "true"})
        for key in python_env_leaks(env)
    )


def _checked_main(argv: tuple[str, ...] | None) -> int:
    if not sys.flags.isolated or _has_unsafe_python_env(os.environ):
        return 5
    env = build_isolated_env(os.environ)
    if isinstance(env, Error):
        return int(env.error.exit_code)
    tokens = tuple(sys.argv[1:]) if argv is None else argv
    checked = load_packaged_pin().bind(lambda pin: _checked_tokens(pin, tokens))
    match checked:
        case Ok((verified, receipt)):
            return _execute(verified, env.ok, receipt)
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
