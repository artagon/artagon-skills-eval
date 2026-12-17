"""Pure canonical SPDX license-policy unit tests shipped inside the artagon-agent-gen sdist.

Zero uv.lock, .github/ci, or network dependencies; executes identically in checkout,
extracted-sdist, and offline Nix agentGenTestEnv runs.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from types import MappingProxyType
from typing import Final

import pytest
from packaging.licenses import InvalidLicenseExpression, canonicalize_license_expression

STRICT_PERMISSIVE_SPDX_IDS: Final[frozenset[str]] = frozenset(
    {
        "0BSD",
        "Apache-2.0",
        "BSD-2-Clause",
        "BSD-3-Clause",
        "ISC",
        "MIT",
        "MIT-0",
        "PSF-2.0",
        "Python-2.0",
        "Unlicense",
        "Zlib",
    }
)

LEGACY_LICENSE_NORMALIZATION: Final[Mapping[str, str]] = MappingProxyType(
    {
        "0bsd": "0BSD",
        "2-clause bsd license": "BSD-2-Clause",
        "3-clause bsd license": "BSD-3-Clause",
        "apache 2.0": "Apache-2.0",
        "apache-2.0": "Apache-2.0",
        "apache license 2.0": "Apache-2.0",
        "apache license, version 2.0": "Apache-2.0",
        "apache software license": "Apache-2.0",
        "bsd": "BSD-3-Clause",
        "bsd 2-clause license": "BSD-2-Clause",
        "bsd 3-clause license": "BSD-3-Clause",
        "bsd license": "BSD-3-Clause",
        "bsd-2-clause": "BSD-2-Clause",
        "bsd-3-clause": "BSD-3-Clause",
        "isc": "ISC",
        "isc license": "ISC",
        "isc license (iscl)": "ISC",
        "mit": "MIT",
        "mit license": "MIT",
        "mit-0": "MIT-0",
        "psf-2.0": "PSF-2.0",
        "python software foundation license": "PSF-2.0",
        "the unlicense": "Unlicense",
        "unlicense": "Unlicense",
        "zlib": "Zlib",
        "zlib/libpng license": "Zlib",
    }
)

OSI_CLASSIFIER_MAP: Final[Mapping[str, str]] = MappingProxyType(
    {
        "License :: OSI Approved :: Apache Software License": "Apache-2.0",
        "License :: OSI Approved :: BSD License": "BSD-3-Clause",
        "License :: OSI Approved :: ISC License (ISCL)": "ISC",
        "License :: OSI Approved :: MIT License": "MIT",
        "License :: OSI Approved :: Mozilla Public License 2.0 (MPL 2.0)": "MPL-2.0",
        "License :: OSI Approved :: Python Software Foundation License": "PSF-2.0",
        "License :: OSI Approved :: The Unlicense (Unlicense)": "Unlicense",
        "License :: OSI Approved :: Zero-Clause BSD (0BSD)": "0BSD",
        "License :: OSI Approved :: Zlib/libpng License": "Zlib",
    }
)

_SPDX_TOK_RE: Final[re.Pattern[str]] = re.compile(r"\(|\)|[^\s()]+")
_DISALLOWED_TOKEN_RE: Final[re.Pattern[str]] = re.compile(
    r"(?:^|[^A-Za-z0-9])(?:ELv2|Elastic-2\.0|SSPL|(?:AGPL|LGPL|GPL)(?:v[0-9.]+)?|"
    r"General Public License|Proprietary|LicenseRef-[A-Za-z0-9.-]+)(?:$|[^A-Za-z0-9])",
    re.IGNORECASE,
)


class LicenseGuardError(ValueError):
    """Raised when SPDX metadata fails default-deny compliance checks."""


@dataclass(frozen=True, slots=True, kw_only=True)
class ResolvedLicense:
    """Resolved SPDX compliance verdict for one distribution metadata tuple."""

    name: str
    version: str
    step: int
    spdx_summary: str


def canonicalize_pkg_name(name: str) -> str:
    """Normalize a Python distribution name per PEP 503."""
    return re.sub(r"[-_.]+", "-", name.strip().lower())


@dataclass(slots=True)
class _SpdxCursor:
    tokens: tuple[str, ...]
    admitted: frozenset[str]
    exceptions: frozenset[str]
    pos: int = 0

    def peek(self) -> str | None:
        return self.tokens[self.pos] if self.pos < len(self.tokens) else None

    def take(self) -> str:
        if self.pos >= len(self.tokens):
            raise LicenseGuardError("Unexpected end of SPDX expression")
        tok = self.tokens[self.pos]
        self.pos += 1
        return tok


def _eval_atom(cur: _SpdxCursor) -> bool:
    if cur.peek() == "(":
        _ = cur.take()
        value = _eval_or(cur)
        if cur.peek() != ")":
            raise LicenseGuardError("Unbalanced '(' in SPDX expression")
        _ = cur.take()
        return value
    license_id = cur.take()
    if license_id in {"AND", "OR", "WITH", ")"}:
        raise LicenseGuardError(f"Unexpected SPDX operator token: {license_id!r}")
    base_ok = not license_id.lower().startswith("licenseref-") and license_id in cur.admitted
    if cur.peek() == "WITH":
        _ = cur.take()
        exc_id = cur.take()
        return base_ok and exc_id in cur.exceptions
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
    admitted_ids: frozenset[str] = STRICT_PERMISSIVE_SPDX_IDS,
    allowed_exceptions: frozenset[str] = frozenset(),
) -> bool:
    """Canonicalize and evaluate a PEP 639 SPDX boolean expression (OR/AND/()/WITH)."""
    stripped = raw_expr.strip()
    if not stripped:
        raise LicenseGuardError("Empty SPDX License-Expression")
    try:
        canonical = str(canonicalize_license_expression(stripped))
    except InvalidLicenseExpression as exc:
        raise LicenseGuardError(f"Invalid SPDX License-Expression {raw_expr!r}: {exc}") from exc
    tokens = tuple(_SPDX_TOK_RE.findall(canonical))
    if not tokens:
        raise LicenseGuardError(f"Empty tokenized SPDX expression: {raw_expr!r}")
    cursor = _SpdxCursor(tokens=tokens, admitted=admitted_ids, exceptions=allowed_exceptions)
    verdict = _eval_or(cursor)
    if cursor.peek() is not None:
        raise LicenseGuardError(f"Unexpected trailing SPDX token: {cursor.peek()!r}")
    return verdict


def _scan_classifiers_for_disallowed(classifiers: Sequence[str]) -> None:
    for raw in classifiers:
        cleaned = raw.strip()
        if cleaned.startswith("License ::") and _DISALLOWED_TOKEN_RE.search(cleaned):
            raise LicenseGuardError(f"Disallowed license classifier: {cleaned!r}")


def _resolve_legacy_license(
    raw_license: str | None,
    admitted_ids: frozenset[str],
) -> str | None:
    if raw_license is None:
        return None
    stripped = raw_license.strip()
    if not stripped or stripped.upper() in {"UNKNOWN", "NONE"}:
        return None
    if "\n" in stripped or "\r" in stripped or len(stripped) > 64:
        if _DISALLOWED_TOKEN_RE.search(stripped):
            raise LicenseGuardError("Disallowed license token in multiline License header")
        return None
    if _DISALLOWED_TOKEN_RE.search(stripped):
        raise LicenseGuardError(f"Disallowed legacy License header: {stripped!r}")
    mapped = LEGACY_LICENSE_NORMALIZATION.get(stripped.lower(), stripped)
    if evaluate_spdx_expression(mapped, admitted_ids=admitted_ids):
        return mapped
    raise LicenseGuardError(f"Unadmitted legacy License header: {stripped!r}")


def _resolve_classifiers(
    classifiers: Sequence[str],
    admitted_ids: frozenset[str],
) -> str | None:
    lic_cls = [c.strip() for c in classifiers if c.strip().startswith("License ::")]
    if not lic_cls:
        return None
    mapped: list[str] = []
    for cls in lic_cls:
        spdx = OSI_CLASSIFIER_MAP.get(cls)
        if spdx is None:
            raise LicenseGuardError(f"Unmapped or unadmitted license classifier: {cls!r}")
        mapped.append(spdx)
    expr = " AND ".join(dict.fromkeys(mapped))
    if not evaluate_spdx_expression(expr, admitted_ids=admitted_ids):
        raise LicenseGuardError(f"Classifier SPDX expression {expr!r} is not admitted")
    return expr


def resolve_distribution_license(
    *,
    name: str,
    version: str,
    license_expression: str | None,
    legacy_license: str | None,
    classifiers: Sequence[str],
    admitted_ids: frozenset[str] = STRICT_PERMISSIVE_SPDX_IDS,
    overrides: Mapping[str, str] | None = None,
) -> ResolvedLicense:
    """Resolve and enforce default-deny SPDX compliance for one distribution."""
    canonical = canonicalize_pkg_name(name)
    if overrides and canonical in {canonicalize_pkg_name(k) for k in overrides}:
        raise LicenseGuardError(
            f"Manual license overrides are forbidden for core/dev package {canonical!r}"
        )
    expr = (license_expression or "").strip()
    if expr:
        if not evaluate_spdx_expression(expr, admitted_ids=admitted_ids):
            raise LicenseGuardError(
                f"{canonical}=={version} failed License-Expression check: {expr!r}"
            )
        return ResolvedLicense(name=canonical, version=version, step=1, spdx_summary=expr)
    _scan_classifiers_for_disallowed(classifiers)
    legacy = _resolve_legacy_license(legacy_license, admitted_ids)
    if legacy is not None:
        return ResolvedLicense(name=canonical, version=version, step=2, spdx_summary=legacy)
    cls_expr = _resolve_classifiers(classifiers, admitted_ids)
    if cls_expr is not None:
        return ResolvedLicense(name=canonical, version=version, step=3, spdx_summary=cls_expr)
    raise LicenseGuardError(f"{canonical}=={version} has missing or unverified license metadata")


@pytest.mark.parametrize(
    ("expr", "expected"),
    [
        pytest.param("MIT", True, id="simple-mit"),
        pytest.param("Apache-2.0 OR BSD-2-Clause", True, id="permissive-or"),
        pytest.param("MIT AND Apache-2.0", True, id="permissive-and"),
        pytest.param("GPL-3.0-only OR MIT", True, id="dual-or-with-mit"),
        pytest.param("(MIT AND Apache-2.0) OR GPL-3.0-only", True, id="nested-and-or-admitted"),
        pytest.param("(MIT OR Apache-2.0) AND GPL-3.0-only", False, id="nested-or-and-copyleft"),
        pytest.param("MIT AND (GPL-3.0-only OR AGPL-3.0-only)", False, id="nested-and-copyleft-or"),
        pytest.param("GPL-3.0-only", False, id="gpl-3"),
        pytest.param("AGPL-3.0-only", False, id="agpl-3"),
        pytest.param("LGPL-3.0-only", False, id="lgpl-3"),
        pytest.param("MPL-2.0", False, id="mpl-2-denied-in-strict-set"),
        pytest.param("SSPL-1.0", False, id="sspl"),
        pytest.param("Apache-2.0 WITH LLVM-exception", False, id="with-exception-default-denied"),
        pytest.param("LicenseRef-Proprietary", False, id="licenseref-denied"),
    ],
)
def test_spdx_boolean_evaluator_precedence_and_denylist(expr: str, expected: bool) -> None:
    assert evaluate_spdx_expression(expr, admitted_ids=STRICT_PERMISSIVE_SPDX_IDS) is expected


@pytest.mark.parametrize(
    ("pkg_name", "lic_expr", "legacy_lic", "classifiers"),
    [
        pytest.param("gpl-pkg", "GPL-3.0-only", None, [], id="gpl-expr"),
        pytest.param("agpl-pkg", "AGPL-3.0-only", None, [], id="agpl-expr"),
        pytest.param("elv2-pkg", "ELv2", None, [], id="elv2-invalid-spdx"),
        pytest.param("unknown-spdx", "NotARealLicense-9.9", None, [], id="unknown-spdx-id"),
        pytest.param("malformed-expr", "MIT$", None, [], id="malformed-dollar"),
        pytest.param("empty-metadata", None, None, [], id="missing-all-metadata"),
        pytest.param("unknown-legacy", None, "UNKNOWN", [], id="unknown-legacy-no-classifier"),
        pytest.param(
            "prose-no-cls", None, "Line 1\nLine 2\n", [], id="multiline-prose-no-classifier"
        ),
        pytest.param(
            "masked-gpl-cls",
            None,
            "MIT",
            ["License :: OSI Approved :: GNU General Public License v3 (GPLv3)"],
            id="legacy-mit-masked-gpl-classifier",
        ),
        pytest.param(
            "mixed-bad-cls",
            None,
            None,
            [
                "License :: OSI Approved :: MIT License",
                "License :: OSI Approved :: GNU Affero General Public License v3",
            ],
            id="mixed-mit-and-agpl-classifiers",
        ),
        pytest.param(
            "unmapped-cls",
            None,
            None,
            ["License :: OSI Approved :: Eclipse Public License 2.0 (EPL-2.0)"],
            id="unmapped-epl-classifier",
        ),
        pytest.param(
            "mpl-runtime-disallowed",
            "MPL-2.0",
            None,
            [],
            id="mpl-2-rejected-under-strict-allowlist",
        ),
    ],
)
def test_resolve_distribution_license_fails_closed_on_disallowed_or_unknown(
    pkg_name: str,
    lic_expr: str | None,
    legacy_lic: str | None,
    classifiers: list[str],
) -> None:
    with pytest.raises(LicenseGuardError):
        resolve_distribution_license(
            name=pkg_name,
            version="1.0.0",
            license_expression=lic_expr,
            legacy_license=legacy_lic,
            classifiers=classifiers,
            admitted_ids=STRICT_PERMISSIVE_SPDX_IDS,
        )


def test_resolve_distribution_license_accepts_step1_step2_and_step3_permissive() -> None:
    step1 = resolve_distribution_license(
        name="pkg_a",
        version="1.0.0",
        license_expression="MIT OR Apache-2.0",
        legacy_license=None,
        classifiers=[],
    )
    assert step1.step == 1
    assert step1.name == "pkg-a"

    step2 = resolve_distribution_license(
        name="pkg_b",
        version="1.0.0",
        license_expression=None,
        legacy_license="Apache License, Version 2.0",
        classifiers=[],
    )
    assert step2.step == 2
    assert step2.spdx_summary == "Apache-2.0"

    step3 = resolve_distribution_license(
        name="pkg_c",
        version="1.0.0",
        license_expression=None,
        legacy_license="UNKNOWN",
        classifiers=["License :: OSI Approved :: MIT License"],
    )
    assert step3.step == 3
    assert step3.spdx_summary == "MIT"


def test_core_dev_manual_overrides_are_forbidden() -> None:
    with pytest.raises(LicenseGuardError, match="overrides are forbidden"):
        resolve_distribution_license(
            name="pydantic",
            version="2.14.4",
            license_expression="MIT",
            legacy_license=None,
            classifiers=[],
            overrides={"pydantic": "MIT"},
        )
