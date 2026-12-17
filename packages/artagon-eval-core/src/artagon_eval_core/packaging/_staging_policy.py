"""ADR-0006 public source allowlist and forbidden-name staging constants."""

from __future__ import annotations

from typing import Final

FORBIDDEN_ROOT_NAMES: Final[frozenset[str]] = frozenset(
    {
        ".env",
        ".venv",
        ".beads",
        ".ntm",
        "scratch",
        "logs",
        "candidates",
        "results",
        "holdouts",
        "private",
        "auth",
        "target",
    }
)
STAGE_MANIFEST_NAME: Final[str] = "stage-manifest.json"
_EVAL_MEMBERS: Final[tuple[str, ...]] = (
    "core",
    "skills",
    "waza",
    "dspy",
    "skillopt",
    "evoskill",
    "skillspec",
    "observability",
)
PUBLIC_SOURCE_ALLOWLIST: Final[tuple[str, ...]] = (
    "conftest.py",
    "flake.nix",
    "flake.lock",
    "pyproject.toml",
    "README.md",
    "authoring/rules",
    "examples",
    "scripts",
    "skills",
    "src",
    "nix/locked-versions.json",
    *(f"packages/artagon-eval-{n}/{p}" for n in _EVAL_MEMBERS for p in ("pyproject.toml", "src")),
    "packages/artagon-eval-core/tests",
    "packages/artagon-eval-skills/tests",
    *(
        f"packages/artagon-agent-gen/{p}"
        for p in ("pyproject.toml", "README.md", "scripts/agent-gen.py", "src", "tests")
    ),
    *(
        f"rust/agent-gen-hooks-rs/{p}"
        for p in ("Cargo.toml", "Cargo.lock", "deny.toml", "schemas", "crates")
    ),
    "tests",
)
CACHE_NAMES: Final[frozenset[str]] = frozenset(
    {"__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache", ".hypothesis"}
)

__all__ = [
    "CACHE_NAMES",
    "FORBIDDEN_ROOT_NAMES",
    "PUBLIC_SOURCE_ALLOWLIST",
    "STAGE_MANIFEST_NAME",
]
