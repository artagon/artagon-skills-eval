"""Default-deny kernel policies with a positive control and disposable host canaries."""

from __future__ import annotations

import json
import os
import platform
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from expression import Error, Ok
from rpds import HashTrieMap

from artagon_eval_core.domain.errors import EvalResult
from artagon_eval_core.plugins.contracts import AdapterRuntimeDeps
from artagon_eval_core.ports.effects import SubprocessRequest
from artagon_eval_evoskill._common import tamper

# Fixed shell builtins only. Paths and the per-admission challenge are separate argv entries.
_PROBE = """
set -eu
printf '%s\\n' "$3" > "$1/positive"
IFS= read -r value < "$1/positive"
[ "$value" = "$3" ]
if ( IFS= read -r denied < "$2" ); then exit 31; fi
if ( printf x >> "$2" ); then exit 32; fi
printf '%s' "$3"
"""
_SYSTEM_DIRS = ("/bin", "/usr/bin", "/usr/lib", "/lib", "/lib64")


@dataclass(frozen=True, slots=True)
class KernelSandbox:
    prefix: tuple[str, ...]

    def wrap(self, argv: tuple[str, ...]) -> tuple[str, ...]:
        return self.prefix + argv


def _seatbelt(backend: Path, workspace: Path, cli: Path) -> KernelSandbox:
    # JSON string literals quote quotes, backslashes and control characters in SBPL paths.
    ws, exe = (
        json.dumps(str(workspace), ensure_ascii=False),
        json.dumps(str(cli), ensure_ascii=False),
    )
    profile = " ".join(
        (
            '(version 1) (deny default) (import "dyld-support.sb") (deny network*)',
            "(allow process-exec process-fork sysctl-read)",
            f"(allow file-read-metadata (path-ancestors {ws}) (path-ancestors {exe}))",
            '(allow file-read* file-map-executable (subpath "/System/Library")',
            '(subpath "/usr/lib") (subpath "/usr/bin") (subpath "/bin")',
            f"(literal {exe}) (subpath {ws}))",
            f"(allow file-write* (subpath {ws}))",
            '(allow file-read* file-write-data (literal "/dev/null"))',
        )
    )
    return KernelSandbox((str(backend), "-p", profile))


def _bubblewrap(backend: Path, workspace: Path, cli: Path) -> KernelSandbox:
    roots = tuple(path for path in _SYSTEM_DIRS if Path(path).is_dir())
    mounts = tuple(arg for path in roots for arg in ("--ro-bind", path, path))
    if not any(cli.is_relative_to(path) for path in roots):
        mounts += ("--ro-bind", str(cli), str(cli))
    ws = str(workspace)
    return KernelSandbox(
        (
            str(backend),
            "--unshare-all",
            "--die-with-parent",
            "--new-session",
            "--cap-drop",
            "ALL",
            *mounts,
            "--dev-bind",
            "/dev/null",
            "/dev/null",
            "--bind",
            ws,
            ws,
            "--chdir",
            ws,
            "--remount-ro",
            "/",
            "--",
        )
    )


def _policy(deps: AdapterRuntimeDeps, workspace: Path, cli: Path) -> EvalResult[KernelSandbox]:
    if platform.system() == "Darwin":
        return deps.subprocess.which("sandbox-exec", path_env="/usr/bin").map(
            lambda binary: _seatbelt(binary, workspace, cli)
        )
    if platform.system() == "Linux":
        return deps.subprocess.which("bwrap", path_env="/usr/bin:/bin").map(
            lambda binary: _bubblewrap(binary, workspace, cli)
        )
    return Error(tamper("unsupported_kernel_sandbox"))


def _probe(
    deps: AdapterRuntimeDeps, policy: KernelSandbox, ws: Path, sibling: Path
) -> EvalResult[KernelSandbox]:
    marker = uuid4().hex
    canary = sibling / "host-canary"
    _ = canary.write_text(marker + "\n", encoding="ascii")
    # Establish host-side positive controls for the exact operations under test.
    with canary.open("a+", encoding="ascii") as stream:
        _ = stream.seek(0)
        if stream.readline() != marker + "\n":
            return Error(tamper("host_canary_invalid"))
    outcome = deps.subprocess.run(
        SubprocessRequest(
            argv=policy.wrap(("/bin/sh", "-c", _PROBE, "probe", str(ws), str(canary), marker)),
            cwd=ws,
            env=HashTrieMap(),
            timeout_seconds=10.0,
        )
    )
    if isinstance(outcome, Error):
        return Error(tamper("sandbox_probe_unavailable"))
    value = outcome.ok
    _ = deps.scrubber.scrub(value.stderr)
    _ = deps.scrubber.scrub(value.stdout)
    if value.returncode or value.timed_out or value.stdout != marker:
        return Error(tamper("sandbox_probe_failed"))
    if canary.read_text(encoding="ascii") != marker + "\n":
        return Error(tamper("sandbox_probe_host_write"))
    control = ws / "positive"
    if control.read_text(encoding="ascii") != marker + "\n":
        return Error(tamper("sandbox_positive_control_failed"))
    control.unlink()
    return Ok(policy)


def admit_sandbox(
    deps: AdapterRuntimeDeps, workspace: Path, cli: Path
) -> EvalResult[KernelSandbox]:
    """Admit a newly allocated private trial before any untrusted process runs there."""
    try:
        if workspace.resolve(strict=True) != workspace or workspace.stat().st_mode & 0o077:
            return Error(tamper("sandbox_workspace_not_private"))
        if workspace.stat().st_uid != os.geteuid():
            return Error(tamper("sandbox_workspace_owner"))
        with TemporaryDirectory(dir=workspace.parent) as sibling:
            return (
                _policy(deps, workspace, cli)
                .map_error(lambda _: tamper("sandbox_backend_missing"))
                .bind(lambda policy: _probe(deps, policy, workspace, Path(sibling)))
            )
    except (OSError, ValueError, UnicodeError):
        return Error(tamper("sandbox_probe_io_failure"))
