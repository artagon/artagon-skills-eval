"""Validate ast-grep rule, test, and snapshot inventories with bounded safe YAML."""

from __future__ import annotations

import argparse
import json
import os
import stat
import sys
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Final, Protocol, cast

import yaml

_MAX_BYTES: Final[int] = 200_000
_MAX_YAML_DEPTH: Final[int] = 32
_MAX_YAML_NODES: Final[int] = 4_096
_NOFOLLOW: Final[int] = getattr(os, "O_NOFOLLOW", 0)
_NONBLOCK: Final[int] = getattr(os, "O_NONBLOCK", 0)
_POLICY_PREFIXES: Final[tuple[str, ...]] = ("py_rule_", "ase_rule_")
_BASELINE_AST_IDS: Final[frozenset[str]] = frozenset(
    (
        "no-dict-str-any-in-domain",
        "no-mutable-module-globals",
        "no-silent-except",
        "no-sys-path-mutation",
        "static-redacted-literal-const-only",
    )
)
_YAML_ERR: Final[tuple[type[BaseException], ...]] = (
    TypeError,
    ValueError,
    LookupError,
    AttributeError,
    ArithmeticError,
    RecursionError,
    yaml.YAMLError,
)


class _StrictSafeLoader(yaml.SafeLoader):
    """SafeLoader rejecting non-scalar and semantically duplicate mapping keys."""


class _YamlCtor(Protocol):
    def construct_object(self, node: object, deep: bool = False) -> object: ...


def _construct_unique_mapping(
    loader: _YamlCtor, node: yaml.MappingNode, deep: bool = False
) -> dict[object, object]:
    out: dict[object, object] = {}
    for k_node, v_node in cast(list[tuple[yaml.Node, yaml.Node]], node.value):
        if not isinstance(k_node, yaml.ScalarNode):
            raise yaml.constructor.ConstructorError(None, None, "non-scalar key", k_node.start_mark)
        key = loader.construct_object(k_node, deep=deep)
        if key in out:
            raise yaml.constructor.ConstructorError(None, None, "duplicate key", k_node.start_mark)
        out[key] = loader.construct_object(v_node, deep=deep)
    return out


cast(
    Callable[[str, Callable[[_YamlCtor, yaml.MappingNode], dict[object, object]]], None],
    _StrictSafeLoader.add_constructor,
)(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _construct_unique_mapping)


def _yaml_ok(node: yaml.Node, active: set[int], depth: int, budget: list[int]) -> bool:
    nid = id(node)
    if nid in active or depth > _MAX_YAML_DEPTH or budget[0] <= 0:
        return False
    budget[0] -= 1
    active.add(nid)
    ok = _yaml_kids_ok(node, active, depth + 1, budget)
    active.remove(nid)
    return ok


def _yaml_kids_ok(node: yaml.Node, active: set[int], depth: int, budget: list[int]) -> bool:
    if isinstance(node, yaml.MappingNode):
        for kn, vn in cast(list[tuple[yaml.Node, yaml.Node]], node.value):
            if not isinstance(kn, yaml.ScalarNode) or not _yaml_ok(vn, active, depth, budget):
                return False
    elif isinstance(node, yaml.SequenceNode):
        return all(_yaml_ok(c, active, depth, budget) for c in cast(list[yaml.Node], node.value))
    return True


def _parse_yaml_mapping(text: str) -> dict[str, object] | None:
    try:
        node = yaml.compose(text, Loader=yaml.SafeLoader)
        if not isinstance(node, yaml.MappingNode) or not _yaml_ok(
            node, set(), 0, [_MAX_YAML_NODES]
        ):
            return None
        loader = _StrictSafeLoader(text)
        try:
            raw = cast(object, loader.get_single_data())
        finally:
            loader.dispose()
    except _YAML_ERR:
        return None
    if not isinstance(raw, dict):
        return None
    entries = cast(dict[object, object], raw)
    return (
        {str(k): v for k, v in entries.items()}
        if all(isinstance(k, str) for k in entries)
        else None
    )


def _open_dir_chain(root: Path, parts: Sequence[str]) -> int | None:
    try:
        dfd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
    except OSError:
        return None
    try:
        for part in parts:
            nxt = os.open(part, os.O_RDONLY | os.O_DIRECTORY | _NOFOLLOW, dir_fd=dfd)
            os.close(dfd)
            dfd = nxt
    except OSError:
        os.close(dfd)
        return None
    return dfd


def _read_confined(root: Path, rel: Path) -> tuple[str | None, str | None]:
    if rel.is_absolute() or not rel.parts or ".." in rel.parts:
        return None, f"{rel}: unreadable or symlink rejected"
    dfd = _open_dir_chain(root, rel.parts[:-1])
    if dfd is None:
        return None, f"{rel}: unreadable or symlink rejected"
    try:
        fd = os.open(rel.parts[-1], os.O_RDONLY | _NOFOLLOW | _NONBLOCK, dir_fd=dfd)
    except OSError:
        return None, f"{rel}: unreadable or symlink rejected"
    finally:
        os.close(dfd)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return None, f"{rel}: not a regular file"
        data = os.read(fd, _MAX_BYTES + 1)
    except OSError:
        return None, f"{rel}: read failed"
    finally:
        os.close(fd)
    if len(data) > _MAX_BYTES:
        return None, f"{rel}: exceeds {_MAX_BYTES} byte limit"
    try:
        return data.decode("utf-8"), None
    except UnicodeDecodeError:
        return None, f"{rel}: invalid UTF-8"


def _require_real_dir(root: Path, rel: Path, issues: list[str]) -> bool:
    dfd = _open_dir_chain(root, rel.parts)
    if dfd is None:
        issues.append(f"{rel}: required non-symlink directory missing")
        return False
    os.close(dfd)
    return True


def _check_triplet_docs(
    paths: tuple[Path, Path, Path],
    docs: Sequence[dict[str, object] | None],
    stem: str,
    issues: list[str],
) -> None:
    r_doc, t_doc, s_doc = docs[0], docs[1], docs[2]
    if r_doc is None or r_doc.get("id") != stem:
        issues.append(f"{paths[0]}: YAML 'id' must equal '{stem}'")
    if t_doc is None or t_doc.get("id") != stem:
        issues.append(f"{paths[1]}: YAML 'id' must equal '{stem}'")
    elif not (t_doc.get("valid") and t_doc.get("invalid")):
        issues.append(f"{paths[1]}: must declare non-empty 'valid' and 'invalid'")
    if s_doc is None or s_doc.get("id") != stem or not s_doc.get("snapshots"):
        issues.append(f"{paths[2]}: must declare matching 'id' and non-empty 'snapshots'")


def _check_ast_triplet(root: Path, stem: str, issues: list[str]) -> None:
    paths = (
        Path(f"rules/python/{stem}.yml"),
        Path(f"rule-tests/{stem}-test.yml"),
        Path(f"rule-tests/__snapshots__/{stem}-snapshot.yml"),
    )
    docs: list[dict[str, object] | None] = []
    for rel in paths:
        text, err = _read_confined(root, rel)
        if text is None:
            issues.append(err or f"{rel}: missing")
            return
        docs.append(_parse_yaml_mapping(text))
    _check_triplet_docs(paths, docs, stem, issues)


def _stems(
    directory: Path, suffix: str, *, allow_dirs: frozenset[str], issues: list[str]
) -> list[str]:
    stems: list[str] = []
    for entry in sorted(directory.iterdir(), key=lambda p: p.name):
        if entry.is_dir():
            if entry.name not in allow_dirs:
                issues.append(f"{directory.name}/{entry.name}: unexpected nested directory")
        elif entry.name.endswith(".yaml"):
            issues.append(f"{directory.name}/{entry.name}: use '.yml' extension for ast-grep files")
        elif entry.name.endswith(suffix):
            stems.append(entry.name.removesuffix(suffix))
    return stems


def run_ast_checks(root: Path) -> tuple[str, ...]:
    """Verify non-empty ast-grep rule/test/snapshot stem parity and prefix conventions."""
    issues: list[str] = []
    dirs = (Path("rules/python"), Path("rule-tests"), Path("rule-tests/__snapshots__"))
    if not all(_require_real_dir(root, d, issues) for d in dirs):
        return tuple(issues)
    r_stems = _stems(root / dirs[0], ".yml", allow_dirs=frozenset(), issues=issues)
    t_stems = _stems(
        root / dirs[1], "-test.yml", allow_dirs=frozenset({"__snapshots__"}), issues=issues
    )
    s_stems = _stems(root / dirs[2], "-snapshot.yml", allow_dirs=frozenset(), issues=issues)
    if not r_stems:
        return (*issues, "rules/python: empty rule inventory")
    if r_stems != t_stems or r_stems != s_stems:
        issues.append("rules/python, rule-tests, and __snapshots__ stem sets differ")
    for stem in r_stems:
        if stem not in _BASELINE_AST_IDS and not stem.startswith(_POLICY_PREFIXES):
            issues.append(f"rules/python/{stem}.yml: ID must be baseline or {_POLICY_PREFIXES}")
        _check_ast_triplet(root, stem, issues)
    return tuple(issues)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Validate ast-grep rule/test/snapshot inventory.")
    _ = parser.add_argument("--root", type=Path, default=Path("."))
    _ = parser.add_argument("--format", choices=("text", "json"), default="text")
    ns = parser.parse_args(argv)
    issues = run_ast_checks(cast(Path, ns.root))
    if cast(str, ns.format) == "json":
        payload = {"ok": not issues, "issues": list(issues)}
        _ = sys.stdout.write(json.dumps(payload, indent=2, sort_keys=True) + "\n")
    elif issues:
        _ = sys.stderr.write("\n".join(f"FAIL {item}" for item in issues) + "\n")
    else:
        _ = sys.stdout.write("OK check_ast_rules: 0 issues\n")
    return 1 if issues else 0


if __name__ == "__main__":
    raise SystemExit(main())
