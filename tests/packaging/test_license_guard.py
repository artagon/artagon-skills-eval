"""Default-deny SPDX policy for installed workspace distributions (ADR-0016)."""

from __future__ import annotations

import re
import tomllib
from collections import deque
from collections.abc import Iterator, Mapping, Sequence
from importlib import metadata
from pathlib import Path

import pytest
from packaging.licenses import InvalidLicenseExpression, canonicalize_license_expression
from packaging.markers import Marker, default_environment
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
        "CC0-1.0",
        "Python-2.0",
        "CNRI-Python",
        "BSD-2-Clause-Views",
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
    ("BSD-3-Clause and Public-Domain", "BSD-3-Clause"),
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
_ROOT = Path(__file__).resolve().parents[2]
_OPTIONAL_EXTRA_MARKERS = frozenset(
    {
        "arize-phoenix-client",
        "dspy",
        "evoskill",
        "gepa",
        "mlflow-skinny",
        "mlflow-tracing",
        "skillopt",
    }
)
# Reviewed optional-extra transitive distributions verified against upstream LICENSE files
# and pinned by exact uv.lock sdist SHA-256 (ADR-0016 D6 Step 4). Core/dev distributions
# MUST continue to pass Steps 1..3 with zero Step-4 overrides.
_REVIEWED_OPTIONAL_OVERRIDES: tuple[_Override, ...] = (
    (
        "dspy",
        "3.5.0",
        "1ffb057e45ea5e0e16217680fd48794164c7eac6119bb9b1bc9a122c1d658036",
        "MIT",
    ),
    (
        "regex",
        "2026.12.2",
        "1d7cb427e5d86beb77bfa298a648f6079a31b261baec467b15b134b33c31fed1",
        "Apache-2.0",
    ),
)


def _load_lockfile_sdist_shas() -> dict[tuple[str, str], str]:
    lock_path = _ROOT / "uv.lock"
    if not lock_path.is_file():
        return {}
    doc = tomllib.loads(lock_path.read_text(encoding="utf-8"))
    shas: dict[tuple[str, str], str] = {}
    for pkg in doc.get("package", ()):
        name = canonicalize_name(str(pkg.get("name", "")))
        version = str(pkg.get("version", ""))
        sdist = pkg.get("sdist")
        if isinstance(sdist, dict):
            raw_hash = str(sdist.get("hash", ""))
            if raw_hash.startswith("sha256:"):
                shas[(name, version)] = raw_hash.removeprefix("sha256:")
    return shas


def _evaluate_expression(tokens: Iterator[str], admitted: frozenset[str] = _ADMITTED) -> bool:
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
                terms.append(_evaluate_expression(tokens, admitted))
            case _:
                terms.append(token in admitted)
    return any((*alternatives, all(terms)))


def _admitted_expression(expression: str, admitted: frozenset[str] = _ADMITTED) -> bool:
    try:
        canonical = canonicalize_license_expression(expression)
    except InvalidLicenseExpression:
        return False
    if " WITH " in canonical:
        return False
    return _evaluate_expression(iter(re.findall(r"[()]|[^()\s]+", canonical)), admitted)


def _legacy_id(label: str, admitted: frozenset[str] = _ADMITTED) -> str | None:
    normalized = " ".join(label.split()).casefold()
    aliases = {name.casefold(): spdx for name, spdx in _LEGACY_NAMES if spdx in admitted}
    return {spdx.casefold(): spdx for spdx in admitted}.get(normalized, aliases.get(normalized))


def _resolve_legacy(
    license_text: str,
    classifiers: Sequence[str],
    admitted: frozenset[str] = _ADMITTED,
) -> int | None:
    license_classifiers = tuple(label for label in classifiers if label.startswith("License ::"))
    if any(_RESTRICTED_LEGACY.search(label) for label in (license_text, *license_classifiers)):
        return None
    if _legacy_id(license_text, admitted) is not None or (
        license_text.strip() and _admitted_expression(license_text, admitted)
    ):
        return 2
    if license_classifiers and all(
        label.startswith(_OSI_PREFIX) and _legacy_id(label.removeprefix(_OSI_PREFIX), admitted)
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
    admitted: frozenset[str] = _ADMITTED,
) -> int | None:
    name = canonicalize_name(name)
    if name in _BANNED or any(
        _ELASTIC.search(label) for label in (expression, license_text, *classifiers)
    ):
        return None
    if expression.strip():
        step = 1 if _admitted_expression(expression, admitted) else None
    else:
        step = _resolve_legacy(license_text, classifiers, admitted)
    if step is not None:
        return step
    if re.fullmatch("[0-9a-f]{64}", sha256) and any(
        (name, version, sha256) == (override_name, override_version, digest) and spdx in admitted
        for override_name, override_version, digest, spdx in reviewed_overrides
    ):
        return 4
    return None


def test_installed_dependencies_have_admitted_licenses_without_overrides() -> None:
    lock_shas = _load_lockfile_sdist_shas()
    dists = list(metadata.distributions())
    seen = {canonicalize_name(dist.metadata["Name"]) for dist in dists}
    has_optional_extras = bool(seen & _OPTIONAL_EXTRA_MARKERS)
    overrides = _REVIEWED_OPTIONAL_OVERRIDES if has_optional_extras else ()
    rejected: list[str] = []
    step4_used: list[str] = []
    for dist in dists:
        info = dist.metadata
        name = info["Name"]
        cname = canonicalize_name(name)
        step = _license_step(
            name,
            dist.version,
            info.get("License-Expression", ""),
            info.get("License", ""),
            info.get_all("Classifier", ()),
            sha256=lock_shas.get((cname, dist.version), ""),
            reviewed_overrides=overrides,
        )
        if step == 4:
            step4_used.append(f"{cname}=={dist.version}")
        elif step not in (1, 2, 3):
            rejected.append(f"{name}=={dist.version}")
    assert "pytest" in seen
    assert ({"artagon-eval-core", "artagon-eval-skills"} <= seen) or ("artagon-agent-gen" in seen)
    assert not (seen & _BANNED), sorted(seen & _BANNED)
    if not has_optional_extras:
        assert not step4_used, sorted(step4_used)
    assert not rejected, sorted(rejected)
    if lock_shas:
        locked_names = {name for name, _ in lock_shas}
        assert not (locked_names & _BANNED), sorted(locked_names & _BANNED)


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
        ("safe", "MIT AND Python-2.0", "", (), 1),
        ("safe", "Apache-2.0 OR CNRI-Python", "", (), 1),
        ("safe", "BSD-2-Clause-Views AND MIT", "", (), 1),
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


_STRICT_AGENT_GEN_RUNTIME_SPDX = frozenset(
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


def _select_dep_target(
    by_name: Mapping[str, list[dict[str, object]]],
    dep: Mapping[str, object],
    marker_env: Mapping[str, str],
) -> tuple[str, dict[str, object]] | None:
    marker = dep.get("marker")
    if isinstance(marker, str) and not Marker(marker).evaluate(dict(marker_env)):
        return None
    dep_name = canonicalize_name(str(dep["name"]))
    candidates = by_name.get(dep_name, [])
    assert candidates, f"Locked dep {dep_name} missing"
    ver = dep.get("version")
    target = next((c for c in candidates if str(c["version"]) == str(ver)), candidates[0])
    return dep_name, target


def _compute_member_runtime_closure(
    lock_doc: Mapping[str, object],
    root_name: str,
    *,
    marker_env: Mapping[str, str],
) -> dict[str, str]:
    raw_pkgs = lock_doc.get("package", ())
    assert isinstance(raw_pkgs, list)
    by_name: dict[str, list[dict[str, object]]] = {}
    for pkg in raw_pkgs:
        if isinstance(pkg, dict):
            by_name.setdefault(canonicalize_name(str(pkg["name"])), []).append(pkg)
    roots = by_name.get(canonicalize_name(root_name), [])
    assert roots, f"{root_name} missing from uv.lock"
    closure: dict[str, str] = {canonicalize_name(root_name): str(roots[0]["version"])}
    queue: deque[dict[str, object]] = deque([roots[0]])
    while queue:
        cur = queue.popleft()
        deps = cur.get("dependencies", ())
        for dep in deps if isinstance(deps, list) else ():
            if not isinstance(dep, dict):
                continue
            selected = _select_dep_target(by_name, dep, marker_env)
            if selected is not None and selected[0] not in closure:
                closure[selected[0]] = str(selected[1]["version"])
                queue.append(selected[1])
    return closure


def test_agent_gen_lock_closure_platform_markers_and_strict_runtime_spdx(tmp_path: Path) -> None:
    """Verify marker-aware uv.lock projection and strict permissive SPDX on artagon-agent-gen."""
    synth_lock = {
        "package": [
            {
                "name": "artagon-agent-gen",
                "version": "2.1.0",
                "dependencies": [
                    {"name": "pydantic"},
                    {"name": "win-only", "marker": "sys_platform == 'win32'"},
                ],
            },
            {"name": "pydantic", "version": "2.10.0"},
            {"name": "win-only", "version": "1.0.0"},
        ]
    }
    linux_env = {
        **{str(k): str(v) for k, v in default_environment().items()},
        "sys_platform": "linux",
    }
    win_env = {**linux_env, "sys_platform": "win32"}
    assert set(
        _compute_member_runtime_closure(synth_lock, "artagon-agent-gen", marker_env=linux_env)
    ) == {
        "artagon-agent-gen",
        "pydantic",
    }
    assert set(
        _compute_member_runtime_closure(synth_lock, "artagon-agent-gen", marker_env=win_env)
    ) == {
        "artagon-agent-gen",
        "pydantic",
        "win-only",
    }

    # In checkout runs (uv.lock present), verify actual artagon-agent-gen runtime closure & hashes.
    lock_path = _ROOT / "uv.lock"
    if not lock_path.is_file():
        return
    doc = tomllib.loads(lock_path.read_text(encoding="utf-8"))
    env = {str(k): str(v) for k, v in default_environment().items()}
    closure = _compute_member_runtime_closure(doc, "artagon-agent-gen", marker_env=env)
    assert "artagon-agent-gen" in closure
    assert "duckdb" not in closure
    assert "pyarrow" not in closure
    installed = {canonicalize_name(d.metadata["Name"]): d for d in metadata.distributions()}
    if "artagon-agent-gen" in installed:
        for pkg_name, locked_ver in closure.items():
            assert pkg_name in installed, f"Missing locked runtime dep {pkg_name}"
            dist = installed[pkg_name]
            assert dist.version == locked_ver
            expr = dist.metadata.get("License-Expression", "")
            legacy = dist.metadata.get("License", "")
            classifiers = tuple(dist.metadata.get_all("Classifier") or ())
            step = _license_step(
                pkg_name,
                dist.version,
                expr,
                legacy,
                classifiers,
                admitted=_STRICT_AGENT_GEN_RUNTIME_SPDX,
            )
            assert step in {1, 2, 3}, (
                f"agent-gen runtime dep {pkg_name}=={dist.version} failed strict SPDX policy "
                f"(expr={expr!r}, legacy={legacy!r}, classifiers={classifiers!r})"
            )


def test_strict_agent_gen_spdx_rejects_non_member_licenses_across_all_metadata_channels() -> None:
    """Strict member SPDX policy must reject CC0-1.0, MPL-2.0, and MPL-only OSI classifiers."""
    assert (
        _license_step("demo", "1.0.0", "CC0-1.0", "", (), admitted=_STRICT_AGENT_GEN_RUNTIME_SPDX)
        is None
    )
    assert (
        _license_step("demo", "1.0.0", "MPL-2.0", "", (), admitted=_STRICT_AGENT_GEN_RUNTIME_SPDX)
        is None
    )
    assert (
        _license_step(
            "demo",
            "1.0.0",
            "",
            "Mozilla Public License 2.0 (MPL 2.0)",
            (),
            admitted=_STRICT_AGENT_GEN_RUNTIME_SPDX,
        )
        is None
    )
    assert (
        _license_step(
            "demo",
            "1.0.0",
            "",
            "",
            ("License :: OSI Approved :: Mozilla Public License 2.0 (MPL 2.0)",),
            admitted=_STRICT_AGENT_GEN_RUNTIME_SPDX,
        )
        is None
    )
    assert (
        _license_step(
            "demo",
            "1.0.0",
            "",
            "",
            ("License :: OSI Approved :: MIT License",),
            admitted=_STRICT_AGENT_GEN_RUNTIME_SPDX,
        )
        == 3
    )
