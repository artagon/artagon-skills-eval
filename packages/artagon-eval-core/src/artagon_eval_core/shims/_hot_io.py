"""Bounded files and authenticated-shim wire helpers."""

from __future__ import annotations

import fcntl
import json
import math
import os
import stat

from artagon_eval_core.shims.scrub import (
    StdlibSecretScrubber,
    field_placeholder,
    is_sensitive_field_name,
)
from artagon_eval_core.shims.wire import HotPathShimDescriptor, decode_descriptor_bytes

TYPE_CHECKING = False  # ADR-0012: keep `typing` off the cold-import path
if TYPE_CHECKING:
    from collections.abc import Callable, Mapping
    from typing import Final, TypeGuard

# An ambient environment value is a secret only by the name of its variable. A short one
# (for example `1`) would redact that substring out of every frame, so it needs this length.
AMBIENT_SECRET_MIN_LEN: Final = 8
# A secret that the descriptor declares is always redacted, even when it is short.
DECLARED_SECRET_MIN_LEN: Final = 1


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
    """Publish the receipt once: stage a private 0600 file, then hard-link it into place."""
    directory = os.path.dirname(path)
    os.makedirs(directory, mode=0o700, exist_ok=True)
    staged = os.path.join(directory, f".receipt-{os.getpid()}-{os.urandom(8).hex()}.tmp")
    fd = os.open(staged, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(fd, "wb") as stream:
            _ = stream.write(data)
            stream.flush()
        os.link(staged, path)
    finally:
        os.unlink(staged)


def parse(raw: str | bytes, decoder: Callable[[str | bytes], object] = json.loads) -> object:
    return decoder(raw)


def is_object(value: object) -> TypeGuard[dict[str, object]]:
    # Input is produced by the JSON decoder, whose object keys are strings.
    return isinstance(value, dict)


def _is_array(value: object) -> TypeGuard[list[object]]:
    return isinstance(value, list)


def clean_text(text: str) -> str:
    """Escape lone surrogates so that every frame field encodes as UTF-8."""
    return text if text.isascii() else text.encode("utf-8", "backslashreplace").decode("utf-8")


def _safe_keys(value: dict[str, object], cleaner: StdlibSecretScrubber) -> list[tuple[str, str]]:
    """Pair each raw key with its scrubbed, encodable, collision-free output key."""
    pairs = list(cleaner.scrubbed_keys(value))
    taken = set(value).union(clean for _, clean in pairs)
    out: list[tuple[str, str]] = []
    for raw, clean in pairs:
        safe = clean_text(clean)
        while safe != clean and safe in taken:
            safe += "_"
        taken.add(safe)
        out.append((raw, safe))
    return out


def scrub_node(value: object, cleaner: StdlibSecretScrubber) -> object:
    """Scrub one decoded JSON node; non-finite floats become `None` (strict-JSON safe)."""
    if isinstance(value, str):
        return cleaner.scrub_text(clean_text(value))
    if is_object(value):
        return {
            safe: field_placeholder(k) or scrub_node(value[k], cleaner)
            for k, safe in _safe_keys(value, cleaner)
        }
    if _is_array(value):
        return [scrub_node(v, cleaner) for v in value]
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value


def cleaner_for(
    desc: HotPathShimDescriptor, env: Mapping[str, str], extra: tuple[str, ...] = ()
) -> StdlibSecretScrubber:
    """Build the exact-match scrubber from declared secrets plus long-enough ambient ones."""
    declared = (
        *extra,
        desc.hook_hmac_key_hex,
        desc.otlp_bearer_token or "",
        env.get(desc.api_key_env_name or "", ""),
    )
    ambient = [
        value
        for key, value in env.items()
        if (is_sensitive_field_name(key) or key.endswith(("_TOKEN", "_API_KEY")))
        and len(value.strip()) >= AMBIENT_SECRET_MIN_LEN
    ]
    return StdlibSecretScrubber((*declared, *ambient), min_exact_len=DECLARED_SECRET_MIN_LEN)
