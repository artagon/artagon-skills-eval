"""Validate native Claude/Antigravity rules and production source LOC."""

from __future__ import annotations

import argparse
import json
import os
import re
import stat
import sys
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Final, Protocol, cast

import yaml

_MAX_FILE_BYTES: Final[int] = 24_000
_MAX_YAML_DEPTH: Final[int] = 32
_MAX_YAML_NODES: Final[int] = 4_096
_NOFOLLOW: Final[int] = getattr(os, "O_NOFOLLOW", 0)
_NONBLOCK: Final[int] = getattr(os, "O_NONBLOCK", 0)
_RULE_PREFIXES: Final[tuple[str, ...]] = ("py_rule_", "sh_rule_", "ase_rule_")
_ALLOWED_TRIGGERS: Final[frozenset[str]] = frozenset(
    {"always_on", "glob", "model_decision", "manual"}
)
_ALLOWED_AGY_KEYS: Final[frozenset[str]] = frozenset({"trigger", "description", "globs", "glob"})
_LOC_GLOBS: Final[tuple[str, ...]] = ("src/**/*.py", "packages/*/src/**/*.py", "scripts/*.py")
_YAML_ERR: Final[tuple[type[BaseException], ...]] = (
    TypeError,
    ValueError,
    LookupError,
    AttributeError,
    ArithmeticError,
    RecursionError,
    yaml.YAMLError,
)
_GENERIC_BAN_RE: Final[re.Pattern[str]] = re.compile(
    r"(?:^|[^A-Za-z0-9_])(artagon-skills-eval|artagon_eval_[A-Za-z0-9_]*|HarnessProfile|"
    r"TrialLayoutConfig|EvalError|NormativeExitCode|codex|copilot|grok)(?:[^A-Za-z0-9_]|$)"
)


class _StrictSafeLoader(yaml.SafeLoader):
    pass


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
    if not all(isinstance(k, str) for k in entries):
        return None
    return {str(k): v for k, v in entries.items()}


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


def _read_confined_text(
    root: Path, rel: Path, *, max_bytes: int = _MAX_FILE_BYTES
) -> tuple[str | None, str | None]:
    dfd = (
        None
        if rel.is_absolute() or not rel.parts or ".." in rel.parts
        else _open_dir_chain(root, rel.parts[:-1])
    )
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
        data = os.read(fd, max_bytes + 1)
    except OSError:
        return None, f"{rel}: read failed"
    finally:
        os.close(fd)
    if len(data) > max_bytes:
        return None, f"{rel}: exceeds {max_bytes} byte limit"
    try:
        return data.decode("utf-8"), None
    except UnicodeDecodeError:
        return None, f"{rel}: invalid UTF-8"


def _nonempty_str(v: object) -> bool:
    return isinstance(v, str) and bool(v.strip())


def _split_frontmatter(text: str) -> tuple[str | None, str, str | None]:
    if not text.startswith("---\n"):
        return None, text.lstrip("\n"), None
    end = text.find("\n---\n", 4)
    if end == -1:
        return None, "", "unterminated YAML frontmatter"
    return text[4:end], text[end + 5 :].lstrip("\n"), None


def _validate_claude_fm(rel: Path, fm_text: str | None, issues: list[str]) -> None:
    if fm_text is None:
        return
    fm = _parse_yaml_mapping(fm_text)
    if fm is None or set(fm.keys()) != {"paths"}:
        issues.append(f"{rel}: Claude frontmatter must contain only 'paths'")
        return
    items = cast(list[object], fm["paths"]) if isinstance(fm["paths"], list) else []
    if not items or not all(_nonempty_str(p) for p in items):
        issues.append(f"{rel}: Claude 'paths' must be a non-empty list of strings")


def _validate_agy_fm(rel: Path, fm_text: str | None, issues: list[str]) -> None:
    if fm_text is None:
        issues.append(f"{rel}: missing required Antigravity YAML frontmatter")
        return
    fm = _parse_yaml_mapping(fm_text)
    if fm is None or not (set(fm.keys()) <= _ALLOWED_AGY_KEYS):
        issues.append(f"{rel}: invalid or unknown Antigravity frontmatter keys")
        return
    trig = fm.get("trigger")
    if not isinstance(trig, str) or trig not in _ALLOWED_TRIGGERS:
        issues.append(f"{rel}: invalid Antigravity trigger")
    if not _nonempty_str(fm.get("description")):
        issues.append(f"{rel}: missing non-empty Antigravity description")
    if trig == "glob" and not _nonempty_str(fm.get("globs", fm.get("glob"))):
        issues.append(f"{rel}: glob trigger requires non-empty string 'globs'")


def _check_rule_bodies(name: str, c_body: str, a_body: str, issues: list[str]) -> None:
    if not c_body.strip() or c_body != a_body:
        issues.append(f"{name}: Claude and Antigravity rule bodies differ or are empty")
    if name.startswith(("py_rule_", "sh_rule_")) and (hit := _GENERIC_BAN_RE.search(c_body)):
        issues.append(f"{name}: generic rule leaks project token '{hit.group(1)}'")


def _check_rule_pair(root: Path, name: str, issues: list[str]) -> None:
    if not name.startswith(_RULE_PREFIXES):
        issues.append(f".agents/rules/{name}: filename must start with {_RULE_PREFIXES}")
    c_rel, a_rel = Path(".claude/rules") / name, Path(".agents/rules") / name
    c_text, c_err = _read_confined_text(root, c_rel)
    a_text, a_err = _read_confined_text(root, a_rel)
    if c_text is None or a_text is None:
        issues.extend(e for e in (c_err, a_err) if e)
        return
    c_fm, c_body, c_fe = _split_frontmatter(c_text)
    a_fm, a_body, a_fe = _split_frontmatter(a_text)
    if c_fe or a_fe:
        issues.extend(f"{r}: {e}" for r, e in ((c_rel, c_fe), (a_rel, a_fe)) if e)
        return
    _validate_claude_fm(c_rel, c_fm, issues)
    _validate_agy_fm(a_rel, a_fm, issues)
    _check_rule_bodies(name, c_body, a_body, issues)


def _list_rule_md(root: Path, rel_dir: Path, issues: list[str]) -> list[str] | None:
    dfd = _open_dir_chain(root, rel_dir.parts)
    if dfd is None:
        issues.append(f"{rel_dir}: required non-symlink directory missing")
        return None
    os.close(dfd)
    entries = list((root / rel_dir).iterdir())
    if any(p.is_dir() for p in entries):
        issues.append(f"{rel_dir}: nested subdirectories are disallowed for parity")
    return sorted(p.name for p in entries if p.suffix == ".md")


def _check_native_rules(root: Path, issues: list[str]) -> None:
    c_names = _list_rule_md(root, Path(".claude/rules"), issues)
    a_names = _list_rule_md(root, Path(".agents/rules"), issues)
    if c_names is None or a_names is None:
        return
    if not c_names or c_names != a_names:
        issues.append(".claude/rules and .agents/rules must be non-empty with identical *.md sets")
        return
    for name in c_names:
        _check_rule_pair(root, name, issues)


def _check_loc(root: Path, max_loc: int, issues: list[str]) -> None:
    files = sorted({p for g in _LOC_GLOBS for p in root.glob(g)})
    if not files:
        issues.append("loc: no production source files found")
    for path in files:
        rel = path.relative_to(root)
        text, err = _read_confined_text(root, rel, max_bytes=500_000)
        if err or text is None:
            issues.append(err or f"{rel}: unreadable")
        elif (count := len(text.splitlines())) > max_loc:
            issues.append(f"{rel}: {count} lines (limit {max_loc})")


def run_checks(root: Path, mode: str, max_loc: int = 300) -> tuple[str, ...]:
    """Run selected native-rule and source-LOC checks and return deterministic issue strings."""
    issues: list[str] = []
    if mode in {"rules", "all"}:
        _check_native_rules(root, issues)
    if mode in {"loc", "all"}:
        _check_loc(root, max_loc, issues)
    return tuple(issues)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Validate native agent rules and source LOC.")
    _ = parser.add_argument("--check", choices=("rules", "loc", "all"), default="all")
    _ = parser.add_argument("--root", type=Path, default=Path("."))
    _ = parser.add_argument("--format", choices=("text", "json"), default="text")
    _ = parser.add_argument("--max-loc", type=int, default=300)
    ns = parser.parse_args(argv)
    mode = cast(str, ns.check)
    issues = run_checks(cast(Path, ns.root), mode, cast(int, ns.max_loc))
    if cast(str, ns.format) == "json":
        out = json.dumps(
            {"ok": not issues, "check": mode, "issues": list(issues)}, indent=2, sort_keys=True
        )
        _ = sys.stdout.write(out + "\n")
    elif issues:
        _ = sys.stderr.write("\n".join(f"FAIL {item}" for item in issues) + "\n")
    else:
        _ = sys.stdout.write(f"OK check_repo_rules ({mode}): 0 issues\n")
    return 1 if issues else 0


if __name__ == "__main__":
    raise SystemExit(main())
