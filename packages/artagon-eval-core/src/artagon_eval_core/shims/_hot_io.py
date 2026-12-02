"""Bounded files and authenticated-shim wire helpers."""

from __future__ import annotations

import fcntl
import json
import os
import stat
from collections.abc import Callable, Mapping
from typing import TypeGuard

from artagon_eval_core.shims.scrub import (
    StdlibSecretScrubber,
    field_placeholder,
    is_sensitive_field_name,
)
from artagon_eval_core.shims.wire import HotPathShimDescriptor, decode_descriptor_bytes


def load_descriptor(path: str) -> HotPathShimDescriptor:
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise ValueError
        data = stream.read(1048577)
    if len(data) > 1048576:
        raise ValueError
    desc = decode_descriptor_bytes(data, force_stdlib=True)
    if desc.schema_version != "harness-eval-descriptor/v1" or desc.auth_mode not in (
        "api_key",
        "subscription",
    ):
        raise ValueError
    return desc


def consume(path: str) -> str:
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    with os.fdopen(fd, "rb") as stream:
        fcntl.flock(fd, fcntl.LOCK_EX)
        info = os.fstat(fd)
        if (
            not stat.S_ISREG(info.st_mode)
            or stat.S_IMODE(info.st_mode) != 0o600
            or info.st_uid != os.getuid()
            or info.st_nlink != 1
        ):
            raise PermissionError
        data = stream.read(1048577)
        if not data or len(data) > 1048576 or not os.path.samestat(info, os.lstat(path)):
            raise PermissionError
        text = data.decode()
        os.unlink(path)
        return text


def append(path: str, data: bytes) -> None:
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW | os.O_NONBLOCK
    with os.fdopen(os.open(path, flags, 0o600), "ab") as stream:
        info = os.fstat(stream.fileno())
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_nlink != 1
            or stat.S_IMODE(info.st_mode) != 0o600
        ):
            raise PermissionError
        fcntl.flock(stream.fileno(), fcntl.LOCK_EX)
        _ = stream.write(data)
        stream.flush()


def primary_receipt(path: str, data: bytes) -> None:
    from tempfile import NamedTemporaryFile

    directory = os.path.dirname(path)
    os.makedirs(directory, mode=0o700, exist_ok=True)
    with NamedTemporaryFile(dir=directory) as tmp:
        _ = tmp.write(data)
        tmp.flush()
        os.link(tmp.name, path)


def parse(raw: str | bytes, decoder: Callable[[str | bytes], object] = json.loads) -> object:
    return decoder(raw)


def is_object(value: object) -> TypeGuard[dict[str, object]]:
    # Input is produced by the JSON decoder, whose object keys are strings.
    return isinstance(value, dict)


def _is_array(value: object) -> TypeGuard[list[object]]:
    return isinstance(value, list)


def scrub_node(value: object, cleaner: StdlibSecretScrubber) -> object:
    if isinstance(value, str):
        return cleaner.scrub_text(value)
    if is_object(value):
        return {
            clean: field_placeholder(k) or scrub_node(value[k], cleaner)
            for k, clean in cleaner.scrubbed_keys(value)
        }
    if _is_array(value):
        return [scrub_node(v, cleaner) for v in value]
    return value


def cleaner_for(
    desc: HotPathShimDescriptor, env: Mapping[str, str], extra: tuple[str, ...] = ()
) -> StdlibSecretScrubber:
    secrets = [
        value
        for key, value in env.items()
        if is_sensitive_field_name(key)
        or key.endswith(("_TOKEN", "_API_KEY"))
        or key == desc.api_key_env_name
    ]
    return StdlibSecretScrubber(
        (*secrets, *extra, desc.hook_hmac_key_hex, desc.otlp_bearer_token or ""), min_exact_len=1
    )
