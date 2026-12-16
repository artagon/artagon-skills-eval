"""Validate 1-to-1 parity and skill metadata schema between Makefile and make/targets.yaml."""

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

_MAX_BYTES: Final[int] = 200_000
_MAX_YAML_DEPTH: Final[int] = 16
_MAX_YAML_NODES: Final[int] = 4_096
_NOFOLLOW: Final[int] = getattr(os, "O_NOFOLLOW", 0)
_NONBLOCK: Final[int] = getattr(os, "O_NONBLOCK", 0)
_ALLOWED_MUTATES: Final[frozenset[str]] = frozenset({"none", "workspace", "venv"})
_REQUIRED_FIELDS: Final[frozenset[str]] = frozenset(
    {"group", "summary", "mutates", "when_to_use"}
    | {"do_not_use_when", "steps", "exit_codes", "examples"}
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
_TARGET_NAME_RE: Final[re.Pattern[str]] = re.compile(r"^[a-z0-9][a-z0-9-]*$")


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


def _load_catalog(root: Path) -> tuple[dict[str, object] | None, str | None]:
    text, err = _read_confined(root, Path("make/targets.yaml"))
    if text is None:
        return None, err or "make/targets.yaml: unreadable"
    try:
        node = yaml.compose(text, Loader=yaml.SafeLoader)
        if not isinstance(node, yaml.MappingNode) or not _yaml_ok(
            node, set(), 0, [_MAX_YAML_NODES]
        ):
            return None, "make/targets.yaml: invalid or unsafe YAML structure"
        loader = _StrictSafeLoader(text)
        try:
            raw = cast(object, loader.get_single_data())
        finally:
            loader.dispose()
    except _YAML_ERR:
        return None, "make/targets.yaml: YAML parse error"
    if not isinstance(raw, dict):
        return None, "make/targets.yaml: root must be a mapping"
    entries = cast(dict[object, object], raw)
    return (
        ({str(k): v for k, v in entries.items()}, None)
        if all(isinstance(k, str) for k in entries)
        else (None, "make/targets.yaml: non-string root key")
    )


def _parse_makefile_targets(root: Path) -> tuple[tuple[str, ...], frozenset[str], str | None]:
    text, err = _read_confined(root, Path("Makefile"))
    if text is None:
        return (), frozenset(), err or "Makefile: unreadable"
    m = re.search(r"^ALL_TARGETS\s*:=\s*(.+)$", re.sub(r"\\\n[ \t]*", " ", text), flags=re.M)
    if m is None:
        return (), frozenset(), "Makefile: missing ALL_TARGETS definition"
    defined = frozenset(re.findall(r"^([a-z0-9][a-z0-9-]*):", text, flags=re.M))
    return tuple(m.group(1).split()), defined, None


def _nonempty_str(v: object) -> bool:
    return isinstance(v, str) and bool(v.strip())


def _nonempty_str_list(v: object) -> bool:
    return (
        isinstance(v, list)
        and bool(xs := cast(list[object], v))
        and all(_nonempty_str(x) for x in xs)
    )


def _is_valid_var_item(item: object) -> bool:
    m = cast(dict[object, object], item) if isinstance(item, dict) else None
    return (
        m is not None
        and _nonempty_str(m.get("name"))
        and isinstance(m.get("default"), str)
        and _nonempty_str(m.get("description"))
    )


def _valid_vars(val: object) -> bool:
    return val is None or (
        isinstance(val, list) and all(_is_valid_var_item(x) for x in cast(list[object], val))
    )


def _check_skill_fields(name: str, meta: dict[str, object], issues: list[str]) -> None:
    if not all(_nonempty_str(meta.get(k)) for k in ("summary", "when_to_use", "do_not_use_when")):
        issues.append(f"make/targets.yaml:{name}: summary/when_to_use/do_not_use_when empty")
    if not all(_nonempty_str_list(meta.get(k)) for k in ("steps", "exit_codes", "examples")):
        issues.append(f"make/targets.yaml:{name}: steps/exit_codes/examples must be str lists")
    if not _valid_vars(meta.get("variables")):
        issues.append(f"make/targets.yaml:{name}: invalid variables specification")


def _validate_target_entry(
    name: object, entry: object, valid_groups: frozenset[str], issues: list[str]
) -> None:
    if not isinstance(name, str) or not _TARGET_NAME_RE.match(name) or not isinstance(entry, dict):
        issues.append(f"make/targets.yaml:{name}: invalid target name or non-mapping entry")
        return
    meta = cast(dict[str, object], entry)
    if not set(meta.keys()) >= _REQUIRED_FIELDS:
        issues.append(f"make/targets.yaml:{name}: missing required skill fields")
        return
    grp, mut = meta.get("group"), meta.get("mutates")
    if not (
        isinstance(grp, str)
        and grp in valid_groups
        and isinstance(mut, str)
        and mut in _ALLOWED_MUTATES
    ):
        issues.append(f"make/targets.yaml:{name}: invalid group or mutates value")
    _check_skill_fields(name, meta, issues)


def _extract_group_ids(raw_groups: list[object], issues: list[str]) -> frozenset[str]:
    out: set[str] = set()
    for item in raw_groups:
        m = cast(dict[object, object], item) if isinstance(item, dict) else {}
        if _nonempty_str(gid := m.get("id")) and _nonempty_str(m.get("title")):
            out.add(str(gid))
        else:
            issues.append("make/targets.yaml: group requires non-empty string 'id' and 'title'")
    return frozenset(out)


def _check_parity(
    mk_targets: tuple[str, ...],
    defined_rules: frozenset[str],
    targets: dict[object, object],
    issues: list[str],
) -> None:
    str_keys = {k for k in targets if isinstance(k, str)}
    if set(mk_targets) != str_keys:
        issues.append(
            f"make/targets.yaml parity mismatch (missing={sorted(set(mk_targets) - str_keys)}, extra={sorted(str_keys - set(mk_targets))})"
        )
    if missing_rules := sorted(set(mk_targets) - defined_rules):
        issues.append(f"Makefile: ALL_TARGETS without concrete rules: {missing_rules}")


def validate_catalog(root: Path) -> tuple[str, ...]:
    """Validate 1-to-1 parity between Makefile ALL_TARGETS and make/targets.yaml skill metadata."""
    catalog, c_err = _load_catalog(root)
    if catalog is None:
        return (c_err or "make/targets.yaml: invalid",)
    mk_targets, defined_rules, m_err = _parse_makefile_targets(root)
    if m_err is not None:
        return (m_err,)
    raw_groups, raw_targets = catalog.get("groups"), catalog.get("targets")
    if not isinstance(raw_groups, list) or not isinstance(raw_targets, dict):
        return ("make/targets.yaml: requires 'groups' list and 'targets' mapping",)
    issues: list[str] = (
        []
        if catalog.get("schema_version") == "make-targets/v1"
        else ["make/targets.yaml: schema_version must equal 'make-targets/v1'"]
    )
    valid_groups = _extract_group_ids(cast(list[object], raw_groups), issues)
    targets = cast(dict[object, object], raw_targets)
    _check_parity(mk_targets, defined_rules, targets, issues)
    for name, entry in targets.items():
        _validate_target_entry(name, entry, valid_groups, issues)
    return tuple(issues)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Validate Makefile <-> make/targets.yaml parity.")
    _ = parser.add_argument("--root", type=Path, default=Path("."))
    _ = parser.add_argument("--format", choices=("text", "json"), default="text")
    ns = parser.parse_args(argv)
    issues = validate_catalog(cast(Path, ns.root))
    if cast(str, ns.format) == "json":
        body = json.dumps({"ok": not issues, "issues": list(issues)}, indent=2, sort_keys=True)
        _ = sys.stdout.write(body + "\n")
    elif issues:
        _ = sys.stderr.write("\n".join(f"FAIL {i}" for i in issues) + "\n")
    else:
        _ = sys.stdout.write("OK check_make_catalog: 0 issues\n")
    return 1 if issues else 0


if __name__ == "__main__":
    raise SystemExit(main())
