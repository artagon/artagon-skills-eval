"""Tier-0 (<50 ms, zero-dependency) stdlib CLI shim and HotPathShimDescriptor."""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import signal
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from enum import IntEnum, StrEnum
from pathlib import Path
from types import MappingProxyType
from typing import NoReturn, TextIO, cast, override


def _empty_str_map() -> Mapping[str, str]:
    return MappingProxyType({})


def _req_str(data: Mapping[str, object], name: str) -> str:
    val = data.get(name)
    if not isinstance(val, str) or not val:
        msg = f"Expected non-empty string field {name!r}"
        raise ValueError(msg)
    return val


def _opt_str(data: Mapping[str, object], name: str) -> str | None:
    val = data.get(name)
    if val is None or isinstance(val, str):
        return val
    msg = f"Expected string or None for field {name!r}"
    raise ValueError(msg)


def _str_tuple(data: Mapping[str, object], name: str) -> tuple[str, ...]:
    val = data.get(name)
    if val is None:
        return ()
    if isinstance(val, (list, tuple)):
        seq = cast(Sequence[object], val)
        items: list[str] = []
        for item in seq:
            if not isinstance(item, str):
                raise ValueError(f"Expected sequence of strings for field {name!r}")
            items.append(item)
        return tuple(items)
    msg = f"Expected sequence of strings for field {name!r}"
    raise ValueError(msg)


def _str_map(data: Mapping[str, object], name: str) -> Mapping[str, str]:
    val = data.get(name)
    if val is None:
        return MappingProxyType({})
    if not isinstance(val, Mapping):
        msg = f"Expected mapping for field {name!r}"
        raise ValueError(msg)
    copied: dict[str, str] = {}
    for k, v in cast(Mapping[object, object], val).items():
        if not isinstance(k, str) or not isinstance(v, str):
            msg = f"Expected string mapping entries for field {name!r}"
            raise ValueError(msg)
        copied[k] = v
    return MappingProxyType(copied)


class OutputFormat(StrEnum):
    TEXT = "text"
    JSON = "json"
    JSONL = "jsonl"


class ExitCode(IntEnum):
    OK = 0
    DRIFT = 1
    VALIDATION = 2
    UNAVAILABLE = 69
    SIGPIPE = 128 + int(getattr(signal, "SIGPIPE", 13))


@dataclass(frozen=True, slots=True, kw_only=True)
class HotPathShimDescriptor:
    """Stdlib-only frozen wire descriptor hiding sensitive fields from repr()."""

    schema_version: str
    trial_id: str
    workspace_dir: str
    real_binary: str
    expected_binary_sha256: str
    hmac_digest_hex: str = field(repr=False)
    credential_env_path: str | None = field(default=None, repr=False)
    extra_argv: tuple[str, ...] = ()
    injected_env: Mapping[str, str] = field(default_factory=_empty_str_map)

    @classmethod
    def from_json_bytes(cls, raw: bytes) -> HotPathShimDescriptor:
        parsed = cast(object, json.loads(raw.decode("utf-8")))
        if not isinstance(parsed, Mapping):
            raise ValueError("Descriptor JSON root must be an object")
        str_obj = {str(k): v for k, v in cast(Mapping[object, object], parsed).items()}
        return cls(
            schema_version=_req_str(str_obj, "schema_version"),
            trial_id=_req_str(str_obj, "trial_id"),
            workspace_dir=_req_str(str_obj, "workspace_dir"),
            real_binary=_req_str(str_obj, "real_binary"),
            expected_binary_sha256=_req_str(str_obj, "expected_binary_sha256"),
            hmac_digest_hex=_req_str(str_obj, "hmac_digest_hex"),
            credential_env_path=_opt_str(str_obj, "credential_env_path"),
            extra_argv=_str_tuple(str_obj, "extra_argv"),
            injected_env=_str_map(str_obj, "injected_env"),
        )


def write_pipe_safe_stdout(line: str) -> ExitCode:
    """Write machine output to stdout; return SIGPIPE (141) on broken pipe."""
    out: TextIO = sys.stdout
    try:
        _ = out.write(line)
        out.flush()
    except BrokenPipeError:
        devnull_fd = os.open(os.devnull, os.O_WRONLY)
        try:
            with contextlib.suppress(OSError):
                _ = os.dup2(devnull_fd, sys.stdout.fileno())
        finally:
            os.close(devnull_fd)
        return ExitCode.SIGPIPE
    return ExitCode.OK


def emit_machine_payload(payload: Mapping[str, object], fmt: OutputFormat) -> ExitCode:
    if fmt is OutputFormat.JSONL:
        serialized = (
            json.dumps(dict(payload), separators=(",", ":"), sort_keys=True) + "\n"
        )
    else:
        serialized = json.dumps(dict(payload), indent=2, sort_keys=True) + "\n"
    return write_pipe_safe_stdout(serialized)


class _CliExit(Exception):
    """Internal parser-exit signal converted to a CLI return code without catching SystemExit."""

    def __init__(self, code: int) -> None:
        super().__init__(str(code))
        self.code = code


class _NonExitingParser(argparse.ArgumentParser):
    """ArgumentParser subclass converting parser exits into _CliExit."""

    @override
    def exit(self, status: int = 0, message: str | None = None) -> NoReturn:
        if message:
            err_stream: TextIO = sys.stderr
            _ = err_stream.write(message)
        raise _CliExit(status)


def _build_parser() -> argparse.ArgumentParser:
    parser = _NonExitingParser(
        prog="wire-shim", description="Sub-50ms stdlib CLI shim."
    )
    _ = parser.add_argument(
        "descriptor", type=Path, help="Path to descriptor JSON file."
    )
    _ = parser.add_argument(
        "--format",
        choices=[fmt.value for fmt in OutputFormat],
        default=OutputFormat.JSON.value,
        help="Output format: text, json, or jsonl.",
    )
    return parser


def _parse_cli_args(argv: Sequence[str] | None) -> tuple[Path, OutputFormat] | int:
    parser = _build_parser()
    try:
        ns = parser.parse_args(list(argv) if argv is not None else None)
    except _CliExit as exc:
        return exc.code
    raw_desc = cast(object, getattr(ns, "descriptor", None))
    raw_fmt = cast(object, getattr(ns, "format", None))
    if not isinstance(raw_desc, Path) or not isinstance(raw_fmt, str):
        return int(ExitCode.VALIDATION)
    return raw_desc, OutputFormat(raw_fmt)


def _emit_shim_error(fmt: OutputFormat, reason_code: str, detail: str) -> int:
    if fmt in (OutputFormat.JSON, OutputFormat.JSONL):
        err_doc: dict[str, object] = {
            "command": "wire-shim",
            "error": detail,
            "exit_code": int(ExitCode.VALIDATION),
            "ok": False,
            "reason_code": reason_code,
        }
        pipe_rc = emit_machine_payload(err_doc, fmt)
        return int(pipe_rc) if pipe_rc is ExitCode.SIGPIPE else int(ExitCode.VALIDATION)
    err_stream: TextIO = sys.stderr
    _ = err_stream.write(f"ERROR [{reason_code}]: {detail}\n")
    err_stream.flush()
    return int(ExitCode.VALIDATION)


def main(argv: Sequence[str] | None = None) -> int:
    """Programmatic and python3 -I -S -B entrypoint returning an integer exit code."""
    parsed_args = _parse_cli_args(argv)
    if isinstance(parsed_args, int):
        return parsed_args
    descriptor_path, fmt = parsed_args
    try:
        raw_bytes = descriptor_path.read_bytes()
        descriptor = HotPathShimDescriptor.from_json_bytes(raw_bytes)
    except OSError:
        return _emit_shim_error(
            fmt, "missing_descriptor", f"Cannot read {descriptor_path}"
        )
    except (UnicodeDecodeError, ValueError) as exc:
        return _emit_shim_error(fmt, "invalid_descriptor", str(exc))

    if fmt is OutputFormat.TEXT:
        return int(write_pipe_safe_stdout(f"OK trial={descriptor.trial_id}\n"))
    ok_doc: dict[str, object] = {
        "command": "wire-shim",
        "data": {
            "trial_id": descriptor.trial_id,
            "workspace_dir": descriptor.workspace_dir,
        },
        "exit_code": int(ExitCode.OK),
        "ok": True,
    }
    return int(emit_machine_payload(ok_doc, fmt))
