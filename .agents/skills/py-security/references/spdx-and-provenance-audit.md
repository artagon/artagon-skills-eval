# SPDX Expressions, Lockfile Hashes & Provenance

## Table of Contents

- [1. `packaging.licenses` Boolean Evaluator & Four-Step Metadata Audit (`SYN-M-06`, `CC <= 6`)](#1-packaginglicenses-boolean-evaluator--four-step-metadata-audit-syn-m-06-cc--6)
- [2. `uv.lock` SHA-256 (`sdist` + `wheels`) & `PROVENANCE.json` Verifiers](#2-uvlock-sha-256-sdist--wheels--provenancejson-verifiers)

## 1. `packaging.licenses` Boolean Evaluator & Four-Step Metadata Audit (`SYN-M-06`, `CC <= 6`)

Never split SPDX expressions with `re.split(r"AND|OR", expr)`: `"MIT AND GPL-3.0-only"` requires **every** branch to be admitted, `"MPL-2.0 OR Apache-2.0"` admits **any** allowed branch, and `"Apache-2.0 WITH LLVM-exception"` requires an allowed exception. Normalize via `packaging.licenses.canonicalize_license_expression` (`packaging>=24.2`, supporting PEP 639 and `LicenseRef-*`), evaluate boolean `OR`/`AND`/`()`/`WITH` via `_SpdxCursor`, and run the 4-step metadata audit at **`Radon CC <= 6`**:

```python recipe tier=2 requires=3.12
from __future__ import annotations

import fcntl
import hashlib
import hmac
import importlib.metadata as importlib_metadata
import os
import re
import stat
import tomllib
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Annotated, Final, Literal, cast

from packaging.licenses import InvalidLicenseExpression, canonicalize_license_expression
from packaging.utils import canonicalize_name
from pydantic import BaseModel, ConfigDict, Field

ADMITTED_SPDX_IDS: Final[frozenset[str]] = frozenset(
    {"0BSD", "Apache-2.0", "BSD-2-Clause", "BSD-3-Clause", "ISC",
     "MIT", "MIT-0", "PSF-2.0", "Python-2.0", "Unlicense", "Zlib"}
)
ALLOWED_SPDX_EXCEPTIONS: Final[frozenset[str]] = frozenset({"LLVM-exception"})
_SPDX_TOK_RE: Final[re.Pattern[str]] = re.compile(r"\(|\)|[^\s()]+")
CLASSIFIER_TO_SPDX: Final[Mapping[str, str]] = MappingProxyType({
    "License :: OSI Approved :: Apache Software License": "Apache-2.0",
    "License :: OSI Approved :: BSD License": "BSD-3-Clause",
    "License :: OSI Approved :: ISC License (ISCL)": "ISC",
    "License :: OSI Approved :: MIT License": "MIT",
    "License :: OSI Approved :: Python Software Foundation License": "PSF-2.0",
})
LEGACY_SHORT_MAP: Final[Mapping[str, str]] = MappingProxyType({
    "apache 2.0": "Apache-2.0", "apache-2.0": "Apache-2.0",
    "bsd": "BSD-3-Clause", "bsd-3-clause": "BSD-3-Clause",
    "isc": "ISC", "mit": "MIT", "psf-2.0": "PSF-2.0",
})


def normalize_spdx_expression(
    raw_expr: str, *, admitted_license_refs: frozenset[str] = frozenset()
) -> str | None:
    stripped = raw_expr.strip()
    if not stripped:
        return None
    try:
        return str(canonicalize_license_expression(stripped))
    except InvalidLicenseExpression:
        return stripped if stripped in admitted_license_refs else None


@dataclass(slots=True)
class _SpdxCursor:
    tokens: tuple[str, ...]
    admitted: frozenset[str]
    exceptions: frozenset[str]
    pos: int = 0

    def peek(self) -> str | None:
        return self.tokens[self.pos] if self.pos < len(self.tokens) else None

    def take(self) -> str:
        self.pos += 1
        return self.tokens[self.pos - 1]


def _eval_atom(cur: _SpdxCursor) -> bool:
    if cur.peek() == "(":
        _ = cur.take()
        val = _eval_or(cur)
        if cur.peek() != ")":
            raise ValueError("Unbalanced '(' in SPDX expression")
        _ = cur.take()
        return val
    base_ok = cur.take() in cur.admitted
    if cur.peek() == "WITH":
        _ = cur.take()
        exc_ok = cur.take() in cur.exceptions
        return base_ok and exc_ok
    return base_ok


def _eval_and(cur: _SpdxCursor) -> bool:
    left = _eval_atom(cur)
    while cur.peek() == "AND":
        _ = cur.take()
        right = _eval_atom(cur)
        left = left and right
    return left


def _eval_or(cur: _SpdxCursor) -> bool:
    left = _eval_and(cur)
    while cur.peek() == "OR":
        _ = cur.take()
        right = _eval_and(cur)
        left = left or right
    return left


def evaluate_spdx_expression(
    raw_expr: str,
    *,
    admitted_ids: frozenset[str] = ADMITTED_SPDX_IDS,
    allowed_exceptions: frozenset[str] = ALLOWED_SPDX_EXCEPTIONS,
    admitted_refs: frozenset[str] = frozenset(),
) -> bool:
    norm = normalize_spdx_expression(raw_expr, admitted_license_refs=admitted_refs)
    tokens = tuple(_SPDX_TOK_RE.findall(norm)) if norm is not None else ()
    if not tokens:
        return False
    cur = _SpdxCursor(tokens, admitted_ids | admitted_refs, allowed_exceptions)
    try:
        return _eval_or(cur) and cur.pos == len(tokens)
    except (IndexError, ValueError):
        return False


type VerdictSrc = Literal[
    "denied_package", "pep639", "classifier", "legacy_header", "unresolved"
]


@dataclass(frozen=True, slots=True, kw_only=True)
class PackageLicenseVerdict:
    package: str
    resolved_spdx: str
    source: VerdictSrc
    admitted: bool


def _is_leaf_license_classifier(raw: str) -> bool:
    cls = raw.strip()
    return cls.startswith("License ::") and cls != "License :: OSI Approved"


def _classifier_spdx_expr(items: Iterable[str]) -> str | None:
    hits: set[str] = set()
    for raw in items:
        if not _is_leaf_license_classifier(raw):
            continue
        mapped = CLASSIFIER_TO_SPDX.get(raw.strip())
        if mapped is None:
            return None
        hits.add(mapped)
    return " AND ".join(sorted(hits)) if hits else None


def _legacy_license_spdx(raw_header: str | None) -> str | None:
    if raw_header is None or "\n" in raw_header or len(raw_header.strip()) > 64:
        return None
    cleaned = raw_header.strip()
    return LEGACY_SHORT_MAP.get(cleaned.lower(), cleaned)


def _verdict(p: str, spdx: str, src: VerdictSrc, ok: bool) -> PackageLicenseVerdict:
    return PackageLicenseVerdict(package=p, resolved_spdx=spdx, source=src, admitted=ok)


def _resolve_fallback_spdx(
    pkg: str, legacy_raw: str | None, cls_tuple: tuple[str, ...], admitted: frozenset[str]
) -> PackageLicenseVerdict:
    cls_expr = _classifier_spdx_expr(cls_tuple)
    if cls_expr is not None:
        ok = evaluate_spdx_expression(cls_expr, admitted_ids=admitted)
        return _verdict(pkg, cls_expr, "classifier", ok)
    if any(_is_leaf_license_classifier(c) for c in cls_tuple):
        return _verdict(pkg, "UNRESOLVED", "unresolved", False)
    legacy = _legacy_license_spdx(legacy_raw)
    if legacy is not None and evaluate_spdx_expression(legacy, admitted_ids=admitted):
        return _verdict(pkg, legacy, "legacy_header", True)
    return _verdict(pkg, "UNRESOLVED", "unresolved", False)


def resolve_spdx_four_step(
    package_name: str,
    meta: Mapping[str, str],
    classifiers: Iterable[str],
    *,
    denied_packages: frozenset[str] = frozenset(),
    admitted_ids: frozenset[str] = ADMITTED_SPDX_IDS,
) -> PackageLicenseVerdict:
    pkg = str(canonicalize_name(package_name))
    if pkg in {str(canonicalize_name(item)) for item in denied_packages}:
        return _verdict(pkg, "DENIED", "denied_package", False)
    pep639 = (meta.get("License-Expression") or "").strip()
    if pep639:
        ok = evaluate_spdx_expression(pep639, admitted_ids=admitted_ids)
        return _verdict(pkg, pep639, "pep639", ok)
    return _resolve_fallback_spdx(pkg, meta.get("License"), tuple(classifiers), admitted_ids)


def audit_installed_distributions(
    *, denied: frozenset[str] = frozenset()
) -> tuple[PackageLicenseVerdict, ...]:
    verdicts: list[PackageLicenseVerdict] = []
    for d in importlib_metadata.distributions():
        hdrs = {
            "License-Expression": d.metadata.get("License-Expression") or "",
            "License": d.metadata.get("License") or "",
        }
        cls_list = d.metadata.get_all("Classifier") or []
        name = d.metadata.get("Name") or "unknown"
        verdicts.append(resolve_spdx_four_step(name, hdrs, cls_list, denied_packages=denied))
    return tuple(sorted(verdicts, key=lambda v: v.package))


# --- 2. uv.lock SHA-256 (sdist + wheels) & PROVENANCE.json Verifiers ---

_SHA256_TAG_RE: Final[re.Pattern[str]] = re.compile(r"^sha256:([0-9a-f]{64})$")
_CLOEXEC: Final[int] = getattr(os, "O_CLOEXEC", 0)
_NOFOLLOW_RD: Final[int] = os.O_RDONLY | _CLOEXEC | getattr(os, "O_NOFOLLOW", 0)
_LEAF_RD: Final[int] = _NOFOLLOW_RD | getattr(os, "O_NONBLOCK", 0)
_DIR_RD: Final[int] = _NOFOLLOW_RD | getattr(os, "O_DIRECTORY", 0)
HexSha256 = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
CommitSha = Annotated[str, Field(pattern=r"^[0-9a-f]{40}$")]


@dataclass(frozen=True, slots=True, kw_only=True)
class LockedArtifactDigest:
    package: str
    version: str
    kind: Literal["sdist", "wheel"]
    filename: str
    sha256_hex: str


def _extract_sha256_hex(entry: Mapping[str, object], pkg: str) -> str:
    raw_hash = entry.get("hash")
    match = _SHA256_TAG_RE.match(raw_hash) if isinstance(raw_hash, str) else None
    if match is None:
        raise ValueError(f"Package {pkg!r} missing valid sha256:<64hex> in uv.lock")
    return match.group(1)


def _artifact_filename(entry: Mapping[str, object], pkg: str) -> str:
    for field in ("filename", "url", "path"):
        raw = entry.get(field)
        if isinstance(raw, str) and raw:
            return raw.rsplit("/", maxsplit=1)[-1]
    raise ValueError(f"Package {pkg!r} artifact missing filename/url/path in uv.lock")


def _to_digest(
    name: str, ver: str, kind: Literal["sdist", "wheel"], item: Mapping[str, object]
) -> LockedArtifactDigest:
    fn, sha = _artifact_filename(item, name), _extract_sha256_hex(item, name)
    return LockedArtifactDigest(package=name, version=ver, kind=kind, filename=fn, sha256_hex=sha)


def _collect_wheels(name: str, ver: str, raw_wheels: object) -> list[LockedArtifactDigest]:
    if raw_wheels is None:
        return []
    if not isinstance(raw_wheels, Sequence) or isinstance(raw_wheels, (str, bytes)):
        raise ValueError(f"Package {name!r} has malformed wheels entry in uv.lock")
    out: list[LockedArtifactDigest] = []
    for wheel in cast(Sequence[object], raw_wheels):
        if not isinstance(wheel, Mapping):
            raise ValueError(f"Package {name!r} has non-table wheel in uv.lock")
        out.append(_to_digest(name, ver, "wheel", cast(Mapping[str, object], wheel)))
    return out


def _collect_pkg_artifacts(
    pkg_table: Mapping[str, object], *, allowed_local: frozenset[str] = frozenset()
) -> list[LockedArtifactDigest]:
    raw_name = str(pkg_table.get("name", "")).strip()
    if not raw_name:
        raise ValueError("Package entry in uv.lock is missing name")
    name, ver = str(canonicalize_name(raw_name)), str(pkg_table.get("version", ""))
    out: list[LockedArtifactDigest] = []
    sdist = pkg_table.get("sdist")
    if sdist is not None:
        if not isinstance(sdist, Mapping):
            raise ValueError(f"Package {name!r} has malformed sdist in uv.lock")
        out.append(_to_digest(name, ver, "sdist", cast(Mapping[str, object], sdist)))
    out.extend(_collect_wheels(name, ver, pkg_table.get("wheels")))
    if not out and name not in allowed_local:
        raise ValueError(f"Package {name!r} has no hashed sdist or wheel artifacts in uv.lock")
    return out


def load_uv_lock_artifact_digests(
    lock_path: Path, *, allowed_local_packages: frozenset[str] = frozenset()
) -> tuple[LockedArtifactDigest, ...]:
    doc = tomllib.loads(lock_path.read_text(encoding="utf-8"))
    raw_pkgs = doc.get("package", [])
    if not isinstance(raw_pkgs, list):
        raise ValueError("Malformed uv.lock: expected [[package]] array")
    local_norm = frozenset(str(canonicalize_name(p)) for p in allowed_local_packages)
    digests: list[LockedArtifactDigest] = []
    for raw_pkg in cast(Sequence[object], raw_pkgs):
        if not isinstance(raw_pkg, Mapping):
            raise ValueError("Malformed uv.lock: non-table entry in [[package]]")
        pkg_map = cast(Mapping[str, object], raw_pkg)
        digests.extend(_collect_pkg_artifacts(pkg_map, allowed_local=local_norm))
    return tuple(digests)


def verify_artifact_file_sha256(artifact_path: Path, expected_sha256_hex: str) -> bool:
    with artifact_path.open("rb") as fh:
        actual_hex = hashlib.file_digest(fh, "sha256").hexdigest()
    return hmac.compare_digest(actual_hex, expected_sha256_hex.lower())


class VendoredFileEntry(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    rel_path: str = Field(min_length=1, max_length=512, pattern=r"^[^/\\][^\\]*$")
    sha256: HexSha256


class ProvenanceManifest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    upstream_repo: str = Field(pattern=r"^https://[A-Za-z0-9._/-]+$")
    upstream_commit: CommitSha
    spdx_expression: str = Field(min_length=1, max_length=128)
    license_file: str = Field(min_length=1, max_length=256)
    files: tuple[VendoredFileEntry, ...] = Field(min_length=1)


def _read_bounded_regular_fd(fd: int, max_bytes: int) -> bytes:
    st = os.fstat(fd)
    if not stat.S_ISREG(st.st_mode) or st.st_size > max_bytes:
        raise PermissionError("Confined provenance target must be a bounded regular file")
    flags = fcntl.fcntl(fd, fcntl.F_GETFL)
    _ = fcntl.fcntl(fd, fcntl.F_SETFL, flags & ~getattr(os, "O_NONBLOCK", 0))
    chunks: list[bytes] = []
    total = 0
    while chunk := os.read(fd, 65536):
        total += len(chunk)
        if total > max_bytes:
            raise PermissionError(f"Provenance file grew past max_bytes ({max_bytes})")
        chunks.append(chunk)
    return b"".join(chunks)


def _read_confined_bytes(root_fd: int, rel_path: str, *, max_bytes: int = 16_777_216) -> bytes:
    parts = rel_path.split("/")
    if any(seg in ("", ".", "..") for seg in parts):
        raise PermissionError(f"Unsafe relative path in PROVENANCE.json: {rel_path}")
    cur_fd = os.dup(root_fd)
    try:
        for seg in parts[:-1]:
            nxt = os.open(seg, _DIR_RD, dir_fd=cur_fd)
            os.close(cur_fd)
            cur_fd = nxt
        leaf_fd = os.open(parts[-1], _LEAF_RD, dir_fd=cur_fd)
        try:
            return _read_bounded_regular_fd(leaf_fd, max_bytes)
        finally:
            os.close(leaf_fd)
    finally:
        os.close(cur_fd)


def _read_confined_sha256(root_fd: int, rel_path: str, *, max_bytes: int = 16_777_216) -> str:
    return hashlib.sha256(_read_confined_bytes(root_fd, rel_path, max_bytes=max_bytes)).hexdigest()


DEFAULT_VENDOR_SPDX: Final[frozenset[str]] = frozenset({"Apache-2.0", "BSD-3-Clause", "ISC", "MIT"})


def verify_vendored_provenance(
    vendor_dir: Path, *, admitted_spdx: frozenset[str] = DEFAULT_VENDOR_SPDX
) -> ProvenanceManifest:
    root_fd = os.open(vendor_dir, _DIR_RD)
    try:
        raw_manifest = _read_confined_bytes(root_fd, "PROVENANCE.json", max_bytes=1_048_576)
        manifest = ProvenanceManifest.model_validate_json(raw_manifest)
        if manifest.spdx_expression not in admitted_spdx:
            raise PermissionError(f"Unadmitted SPDX: {manifest.spdx_expression}")
        _ = _read_confined_sha256(root_fd, manifest.license_file)
        for entry in manifest.files:
            actual = _read_confined_sha256(root_fd, entry.rel_path)
            if not hmac.compare_digest(actual, entry.sha256):
                raise PermissionError(f"Digest mismatch: {entry.rel_path}")
        return manifest
    finally:
        os.close(root_fd)
```

## 2. `uv.lock` SHA-256 (`sdist` + `wheels`) & `PROVENANCE.json` Verifiers

`py-security` is the sole canonical owner of `uv.lock` artifact hash auditing (**both** `sdist` and `wheels` tables must carry `sha256:<64hex>`) and vendored `PROVENANCE.json` verification (`py-packaging-uv` cites this contract). Always compare digests with `hmac.compare_digest` inside an `O_NOFOLLOW` descriptor-confined directory (`verify_vendored_provenance` above).
