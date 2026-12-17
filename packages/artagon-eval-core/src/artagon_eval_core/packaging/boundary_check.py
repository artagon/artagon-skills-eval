"""Check workspace import boundaries without importing the checked modules."""

from __future__ import annotations

import ast
import sys
from pathlib import Path

_CORE = "artagon_eval_core"
_SKILLS = "artagon_eval_skills"
_AGENT_GEN = "artagon_agent_gen"
_SPEC_ADAPTER = f"{_SKILLS}.spec_adapter"
_AG_SHIMS_PATHS = f"{_AGENT_GEN}.shims.paths"
_LAYERS = tuple(
    f"{_CORE}.{layer}"
    for layer in ("cli", "shell", "store", "runtime", "plugins", "ports", "domain")
)
_AG_LAYERS = tuple(
    f"{_AGENT_GEN}.{layer}" for layer in ("cli", "shell", "ports", "domain", "shims")
)
_ADAPTERS = tuple(
    f"artagon_eval_{name}"
    for name in ("waza", "dspy", "skillopt", "evoskill", "skillspec", "observability")
)
_EVAL_PACKAGES = (_CORE, _SKILLS, *_ADAPTERS)
_DOMAIN_FORBIDDEN = (
    "subprocess",
    "shutil",
    "socket",
    "urllib",
    "fcntl",
    "typer",
    "click",
    "duckdb",
    "pyarrow",
    "pluggy",
)
_SHIM_FORBIDDEN = (
    "pydantic",
    "expression",
    "structlog",
    "detect_secrets",
    "yaml",
    "typer",
    "click",
    "pluggy",
    "duckdb",
    "pyarrow",
    "google",
    "opentelemetry",
    "tomlkit",
    "jinja2",
    "jmespath",
)
_AG_DOMAIN_FORBIDDEN = (
    "typer",
    "rich",
    "click",
    "jinja2",
    "yaml",
    "tomlkit",
    "structlog",
    "subprocess",
    "urllib",
    "http",
    "socket",
    "httpx",
    "fcntl",
)
_AG_PORTS_FORBIDDEN = (
    f"{_AGENT_GEN}.shell",
    f"{_AGENT_GEN}.cli",
    "typer",
    "rich",
    "jinja2",
    "yaml",
    "tomlkit",
)
_AG_SHIMS_FORBIDDEN = (
    "pydantic",
    "rpds",
    "typer",
    "rich",
    "jinja2",
    "yaml",
    "tomlkit",
    "structlog",
    "subprocess",
    "http",
    "socket",
    "httpx",
    "fcntl",
)
_AG_CLI_APP_FORBIDDEN = (
    "pydantic",
    "rpds",
    "jinja2",
    "yaml",
    "tomlkit",
    "structlog",
    "expression",
    "jsonschema",
    "referencing",
    "markdown_it",
)

type _Import = tuple[str, int]
type _Graph = dict[str, tuple[_Import, ...]]


def _within(module: str, prefix: str) -> bool:
    return module == prefix or module.startswith(f"{prefix}.")


def _matches(module: str, prefixes: tuple[str, ...]) -> bool:
    return any(_within(module, prefix) for prefix in prefixes)


def _from_imports(
    node: ast.ImportFrom, package: tuple[str, ...], modules: frozenset[str]
) -> tuple[_Import, ...]:
    if node.level > len(package):
        msg = "relative import beyond package"
        raise ValueError(msg)
    parts = package[: len(package) - node.level + 1] if node.level else ()
    base = ".".join((*parts, node.module)) if node.module else ".".join(parts)
    targets = tuple(
        candidate if (candidate := f"{base}.{alias.name}") in modules else base
        for alias in node.names
    )
    return tuple((target, node.lineno) for target in targets)


def _read_imports(path: Path, module: str, modules: frozenset[str]) -> tuple[_Import, ...]:
    if path.is_symlink():
        msg = "symlinked source"
        raise ValueError(msg)
    syntax = ast.parse(path.read_bytes())
    parts = tuple(module.split("."))
    package = parts if path.name == "__init__.py" else parts[:-1]
    imports: list[_Import] = []
    for node in ast.walk(syntax):
        if isinstance(node, ast.Import):
            imports.extend((alias.name, node.lineno) for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            imports.extend(_from_imports(node, package, modules))
    return tuple(imports)


def _module_name(path: Path, source: Path) -> str:
    parts = path.relative_to(source).with_suffix("").parts
    return ".".join(parts[:-1] if parts[-1] == "__init__" else parts)


def _source_files(root: Path) -> dict[str, Path]:
    return {
        _module_name(path, source): path
        for package in (*_EVAL_PACKAGES, _AGENT_GEN)
        for source in (root / "packages" / package.replace("_", "-") / "src",)
        for path in sorted((source / package).rglob("*.py"))
    }


def _rules() -> tuple[tuple[str, tuple[str, ...], tuple[str, ...]], ...]:
    return (
        *(
            ("FCIS layers", (layer,), _LAYERS[:index])
            for index, layer in enumerate(_LAYERS)
            if index
        ),
        ("pure domain", (f"{_CORE}.domain",), _DOMAIN_FORBIDDEN),
        ("ADR-0012 shims", (f"{_CORE}.shims",), _SHIM_FORBIDDEN),
        ("core and skills adapter isolation", (_CORE, _SKILLS), _ADAPTERS),
        *(
            ("adapter independence", (adapter,), tuple(a for a in _ADAPTERS if a != adapter))
            for adapter in _ADAPTERS
        ),
        ("skills-ref isolation", (_CORE, _SKILLS), ("skills_ref",)),
        *(
            ("agent-gen FCIS layers", (layer,), _AG_LAYERS[:index])
            for index, layer in enumerate(_AG_LAYERS)
            if index
        ),
        ("agent-gen pure domain", (f"{_AGENT_GEN}.domain",), _AG_DOMAIN_FORBIDDEN),
        ("agent-gen ports isolation", (f"{_AGENT_GEN}.ports",), _AG_PORTS_FORBIDDEN),
        ("agent-gen pure shims", (f"{_AGENT_GEN}.shims",), _AG_SHIMS_FORBIDDEN),
        ("agent-gen CLI cold-start", (f"{_AGENT_GEN}.cli.app",), _AG_CLI_APP_FORBIDDEN),
        ("agent-gen eval sibling isolation", (_AGENT_GEN,), _EVAL_PACKAGES),
        ("eval agent-gen sibling isolation", _EVAL_PACKAGES, (_AGENT_GEN,)),
    )


def _scan_imports(sources: dict[str, Path], repo_root: Path, findings: list[str]) -> _Graph:
    modules = frozenset(sources)
    graph: _Graph = {}
    for module, path in sources.items():
        try:
            imports = _read_imports(path, module, modules)
        except (OSError, SyntaxError, ValueError) as exc:
            findings.append(
                f"{path.relative_to(repo_root)}: cannot inspect source ({type(exc).__name__})"
            )
        else:
            graph[module] = imports
    if _SPEC_ADAPTER in graph:
        graph[_SPEC_ADAPTER] = tuple(
            (target, line)
            for target, line in graph[_SPEC_ADAPTER]
            if not _within(target, "skills_ref")
        )
    if _AG_SHIMS_PATHS in graph:
        graph[_AG_SHIMS_PATHS] = tuple(
            (target, line)
            for target, line in graph[_AG_SHIMS_PATHS]
            if not _within(target, "urllib")
        )
    return graph


def _forbidden_paths(
    graph: _Graph, origin: str, forbidden: tuple[str, ...]
) -> tuple[tuple[int, tuple[str, ...]], ...]:
    visited = {origin}
    pending: list[tuple[str, int, tuple[str, ...]]] = [(origin, 0, (origin,))]
    hits: list[tuple[int, tuple[str, ...]]] = []
    for source, first_line, chain in pending:
        for target, line in graph.get(source, ()):
            if target in visited:
                continue
            visited.add(target)
            step = (*chain, target)
            if _matches(target, forbidden):
                hits.append((first_line or line, step))
            elif target in graph:
                pending.append((target, first_line or line, step))
    return tuple(hits)


def _missing_roots(sources: dict[str, Path]) -> tuple[str, ...]:
    return tuple(
        f"workspace: missing Python package root ({pkg})"
        for pkg in (*_EVAL_PACKAGES, _AGENT_GEN)
        if not any(_within(m, pkg) for m in sources)
    )


def _check_rule_hits(
    sources: dict[str, Path],
    graph: _Graph,
    repo_root: Path,
    rule: str,
    origins: tuple[str, ...],
    forbidden: tuple[str, ...],
) -> list[str]:
    out: list[str] = []
    for module, path in sources.items():
        if _matches(module, origins):
            out.extend(
                f"{path.relative_to(repo_root)}:{line}: {rule}: {' -> '.join(chain)}"
                for line, chain in _forbidden_paths(graph, module, forbidden)
            )
    return out


def check_workspace_boundaries(repo_root: Path) -> tuple[str, ...]:
    """Return source-relative findings for all thirteen offline import contracts."""
    sources = _source_files(repo_root)
    if not sources:
        return ("workspace: no Python package sources found",)
    findings: list[str] = list(_missing_roots(sources))
    graph = _scan_imports(sources, repo_root, findings)
    for rule, origins, forbidden in _rules():
        findings.extend(_check_rule_hits(sources, graph, repo_root, rule, origins, forbidden))
    return tuple(findings)


def _main(argv: list[str]) -> int:
    if len(argv) != 2:
        _ = sys.stderr.write(
            "usage: python -m artagon_eval_core.packaging.boundary_check <repo_root>\n"
        )
        return 1
    findings = check_workspace_boundaries(Path(argv[1]))
    for finding in findings:
        _ = sys.stderr.write(f"{finding}\n")
    return int(bool(findings))


if __name__ == "__main__":
    sys.exit(_main(sys.argv))
