"""Default-deny SPDX policy for installed workspace distributions (ADR-0016)."""

from __future__ import annotations

import re
from collections.abc import Iterator, Sequence
from importlib import metadata

import pytest
from packaging.licenses import InvalidLicenseExpression, canonicalize_license_expression
from packaging.utils import canonicalize_name

_ADMITTED = frozenset(
    {
        "MIT",
        "MIT-0",
        "Apache-2.0",
        "BSD-2-Clause",
        "BSD-3-Clause",
        "0BSD",
        "ISC",
        "PSF-2.0",
        "MPL-2.0",
        "Zlib",
        "Unlicense",
    }
)
_BANNED = frozenset({"arize-phoenix", "arize-phoenix-evals"})
_ELASTIC = re.compile(r"\b(?:Elastic-2\.0|ELv2|Elastic License(?: 2\.0)?)\b", re.IGNORECASE)
_RESTRICTED_LEGACY = re.compile(
    r"\b(?:[AL]?GPL(?:v?\d+)?|General Public License|SSPL|LicenseRef-|proprietary)\b",
    re.IGNORECASE,
)
_LEGACY_NAMES = (
    ("MIT License", "MIT"),
    ("Apache Software License", "Apache-2.0"),
    ("Apache 2.0", "Apache-2.0"),
    ("Apache License, Version 2.0", "Apache-2.0"),
    ("BSD License", "BSD-3-Clause"),
    ("BSD", "BSD-3-Clause"),
    ("3-Clause BSD License", "BSD-3-Clause"),
    ("Simplified BSD License", "BSD-2-Clause"),
    ("Zero-Clause BSD (0BSD)", "0BSD"),
    ("ISC License", "ISC"),
    ("ISC License (ISCL)", "ISC"),
    ("Python Software Foundation License", "PSF-2.0"),
    ("Mozilla Public License 2.0 (MPL 2.0)", "MPL-2.0"),
    ("Zlib/libpng License", "Zlib"),
    ("The Unlicense (Unlicense)", "Unlicense"),
)
_OSI_PREFIX = "License :: OSI Approved :: "
type _Override = tuple[str, str, str, str]


def _evaluate_expression(tokens: Iterator[str]) -> bool:
    """Evaluate a canonical SPDX expression up to its next closing parenthesis."""
    alternatives: list[bool] = []
    terms: list[bool] = []
    for token in tokens:
        match token:
            case ")":
                break
            case "OR":
                alternatives.append(all(terms))
                terms.clear()
            case "AND":
                continue
            case "(":
                terms.append(_evaluate_expression(tokens))
            case _:
                terms.append(token in _ADMITTED)
    return any((*alternatives, all(terms)))


def _admitted_expression(expression: str) -> bool:
    try:
        canonical = canonicalize_license_expression(expression)
    except InvalidLicenseExpression:
        return False
    if " WITH " in canonical:
        return False
    return _evaluate_expression(iter(re.findall(r"[()]|[^()\s]+", canonical)))


def _legacy_id(label: str) -> str | None:
    normalized = " ".join(label.split()).casefold()
    aliases = {name.casefold(): spdx for name, spdx in _LEGACY_NAMES}
    return {spdx.casefold(): spdx for spdx in _ADMITTED}.get(normalized, aliases.get(normalized))


def _resolve_legacy(license_text: str, classifiers: Sequence[str]) -> int | None:
    license_classifiers = tuple(label for label in classifiers if label.startswith("License ::"))
    if any(_RESTRICTED_LEGACY.search(label) for label in (license_text, *license_classifiers)):
        return None
    if _legacy_id(license_text) is not None or (
        license_text.strip() and _admitted_expression(license_text)
    ):
        return 2
    if license_classifiers and all(
        label.startswith(_OSI_PREFIX) and _legacy_id(label.removeprefix(_OSI_PREFIX))
        for label in license_classifiers
    ):
        return 3
    return None


def _license_step(
    name: str,
    version: str,
    expression: str,
    license_text: str,
    classifiers: Sequence[str],
    *,
    sha256: str = "",
    reviewed_overrides: tuple[_Override, ...] = (),
) -> int | None:
    name = canonicalize_name(name)
    if name in _BANNED or any(
        _ELASTIC.search(label) for label in (expression, license_text, *classifiers)
    ):
        return None
    if expression.strip():
        step = 1 if _admitted_expression(expression) else None
    else:
        step = _resolve_legacy(license_text, classifiers)
    if step is not None:
        return step
    if re.fullmatch("[0-9a-f]{64}", sha256) and any(
        (name, version, sha256) == (override_name, override_version, digest) and spdx in _ADMITTED
        for override_name, override_version, digest, spdx in reviewed_overrides
    ):
        return 4
    return None


def test_installed_dependencies_have_admitted_licenses_without_overrides() -> None:
    seen: set[str] = set()
    rejected: list[str] = []
    for dist in metadata.distributions():
        info = dist.metadata
        name = info["Name"]
        seen.add(canonicalize_name(name))
        step = _license_step(
            name,
            dist.version,
            info.get("License-Expression", ""),
            info.get("License", ""),
            info.get_all("Classifier", ()),
        )
        if step not in (1, 2, 3):
            rejected.append(f"{name}=={dist.version}")
    assert {"artagon-eval-core", "artagon-eval-skills", "pytest"} <= seen
    assert not rejected, sorted(rejected)


@pytest.mark.parametrize(
    ("name", "expression", "legacy", "classifiers", "step"),
    [
        ("safe", "MIT OR (Apache-2.0 AND GPL-3.0-only)", "", (), 1),
        ("safe", "MIT AND (Apache-2.0 OR BSD-3-Clause)", "", (), 1),
        ("safe", "MIT AND GPL-3.0-only", "MIT", (), None),
        ("safe", "MIT OR Elastic-2.0", "MIT", (), None),
        ("safe", "MIT WITH LLVM-exception", "MIT", (), None),
        ("safe", "MIT OR (", "MIT", (), None),
        ("safe", "MIT-0", "", (), 1),
        ("safe", "", "Apache License, Version 2.0", (), 2),
        ("safe", "", "MPL-2.0 AND MIT", (), 2),
        ("safe", "", "UNKNOWN", (f"{_OSI_PREFIX}MIT License",), 3),
        ("safe", "", "GPL-3.0-only", (f"{_OSI_PREFIX}MIT License",), None),
        ("safe", "", "UNKNOWN", ("License :: Other/Proprietary License",), None),
        ("arize_phoenix", "MIT", "", (), None),
        ("arize-phoenix-evals", "Apache-2.0", "", (), None),
    ],
)
def test_license_metadata_precedence(
    name: str,
    expression: str,
    legacy: str,
    classifiers: tuple[str, ...],
    step: int | None,
) -> None:
    assert _license_step(name, "1.0", expression, legacy, classifiers) == step


def test_reviewed_override_requires_exact_name_version_and_digest() -> None:
    digest = "a" * 64
    overrides = (("safe", "1.0", digest, "MIT"),)
    assert (
        _license_step("safe", "1.0", "", "", (), sha256=digest, reviewed_overrides=overrides) == 4
    )
    assert (
        _license_step("safe", "1.1", "", "", (), sha256=digest, reviewed_overrides=overrides)
        is None
    )
    assert (
        _license_step("safe", "1.0", "", "", (), sha256="b" * 64, reviewed_overrides=overrides)
        is None
    )
