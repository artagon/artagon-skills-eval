"""Execute the pinned harness from an ADR-0012 descriptor."""

from __future__ import annotations

import hashlib
import hmac
import os
import stat
import sys
import time

from artagon_eval_core.shims._hot_env import BillingFailure, prepare_env
from artagon_eval_core.shims._hot_io import (
    append,
    clean_text,
    cleaner_for,
    load_descriptor,
    primary_receipt,
)
from artagon_eval_core.shims.wire import HotPathShimDescriptor, encode_json_bytes

TYPE_CHECKING = False  # ADR-0012: keep `typing` off the cold-import path
if TYPE_CHECKING:
    from collections.abc import Sequence

_PROBES = frozenset(("--version", "-V", "-v", "--help", "-h", "version"))


def _args(argv: list[str]) -> tuple[str, list[str]]:
    if argv[:1] == ["--descriptor"]:
        argv = argv[1:]
    if argv and argv[0].startswith("--descriptor="):
        argv = [argv[0].partition("=")[2], *argv[1:]]
    if "--" in argv:
        index = argv.index("--")
        head, tail = argv[:index], argv[index + 1 :]
    else:
        head, tail = argv[:1], argv[1:]
    if len(head) > 1:
        raise ValueError
    return head[0] if head else os.environ["ARTHARNESS_DESCRIPTOR"], tail


def _extra_groups(extra: tuple[str, ...]) -> list[list[str]]:
    groups: list[list[str]] = []
    i = 0
    while i < len(extra):
        key = extra[i]
        i += 1
        group = [key]
        if (
            key.startswith("-")
            and "=" not in key
            and i < len(extra)
            and not extra[i].startswith("-")
        ):
            group.append(extra[i])
            i += 1
        groups.append(group)
    return groups


def _argv(desc: HotPathShimDescriptor, args: list[str], probe: bool) -> list[str]:
    if probe:
        return [desc.real_binary, *args]
    extra = [
        arg
        for group in _extra_groups(desc.extra_argv)
        if not any(args[i : i + len(group)] == group for i in range(len(args)))
        for arg in group
    ]
    offset = int(desc.harness == "codex" and args[:1] in (["exec"], ["resume"], ["review"]))
    return [desc.real_binary, *args[:offset], *extra, *args[offset:]]


def _launch(desc: HotPathShimDescriptor, path: str, args: list[str], fd: int, digest: str) -> None:
    probe = len(args) == 1 and args[0] in _PROBES
    nested = os.environ.get("ARTHARNESS_ACTIVE") == "1"
    primary = not (probe or nested)
    env, secrets = prepare_env(desc, primary=primary, nested=nested)
    argv = _argv(desc, args, probe)
    cleaner = cleaner_for(desc, os.environ, secrets)
    for value in cleaner_for(desc, env).exact_secrets:
        cleaner.register_secret(value)
    record: dict[str, object] = dict(
        # Descriptor identity is control-plane data; the secret scrubber never rewrites it.
        trial_id=clean_text(desc.trial_id),
        harness=desc.harness,
        pid=os.getpid(),
        ppid=os.getppid(),
        started_wall_ns=time.time_ns(),
        started_mono_ns=time.monotonic_ns(),
        final_argv=[cleaner.scrub_text(clean_text(a)) for a in argv],
        cwd=cleaner.scrub_text(clean_text(os.getcwd())),
    )
    if primary:
        record.update(
            schema_version="harness-eval-shim-exec/v1",
            auth_mode=desc.auth_mode,
            pin_mode=desc.pin_mode,
            real_binary=cleaner.scrub_text(clean_text(desc.real_binary)),
            observed_binary_sha256=digest,
            observed_binary_size=os.fstat(fd).st_size,
            billing_guard_verified=True,
            secret_file_consumed=bool(secrets),
        )
        # On Darwin (no fd-exec), verify path identity before publishing the primary receipt.
        if os.execve not in os.supports_fd and not os.path.samestat(
            os.fstat(fd), os.stat(desc.real_binary)
        ):
            raise OSError
        # The stdlib codec keeps `msgspec` and `tempfile` off the launch path.
        primary_receipt(desc.shim_receipt_path, encode_json_bytes(record, force_stdlib=True))
        env.update(
            ARTHARNESS_ACTIVE="1", ARTHARNESS_TRIAL_ID=desc.trial_id, ARTHARNESS_DESCRIPTOR=path
        )
    else:
        record["kind"] = "metadata_probe" if probe else "nested_exec"
        append(desc.child_execs_path, encode_json_bytes(record, force_stdlib=True))
    _exec(desc.real_binary, fd, argv, env)


def _exec(binary: str, fd: int, argv: list[str], env: dict[str, str]) -> None:
    # Use the verified fd where supported. Darwin requires a path and a final identity check.
    if os.execve in os.supports_fd:
        os.set_inheritable(fd, True)
        os.execve(fd, argv, env)  # noqa: S606 - verified executable and explicit argv
    if not os.path.samestat(os.fstat(fd), os.stat(binary)):
        raise OSError
    os.execve(binary, argv, env)  # noqa: S606 - verified executable and explicit argv


def _run(argv: list[str]) -> int:
    path, args = _args(argv)
    desc = load_descriptor(path)
    with open(desc.real_binary, "rb") as binary:
        if not stat.S_ISREG(os.fstat(binary.fileno()).st_mode):
            return 5
        digest = hashlib.file_digest(binary, "sha256").hexdigest()
        if not hmac.compare_digest(digest, desc.expected_binary_sha256):
            return 5
        _launch(desc, path, args, binary.fileno(), digest)
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    try:
        code = _run(list(sys.argv[1:] if argv is None else argv))
    except (BillingFailure, PermissionError):
        code = 4
    except (ValueError, TypeError, KeyError):
        code = 2
    except OSError:
        code = 5
    if code:
        _ = sys.stderr.write(f"Trampoline refused execution (exit {code})\n")
    return code


if __name__ == "__main__":
    raise SystemExit(main())
