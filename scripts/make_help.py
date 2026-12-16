"""Render externalized skill-like Make target help from make/targets.yaml."""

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
_MAX_YAML_DEPTH: Final[int] = 16
_MAX_YAML_NODES: Final[int] = 4_096
_NOFOLLOW: Final[int] = getattr(os, "O_NOFOLLOW", 0)
_NONBLOCK: Final[int] = getattr(os, "O_NONBLOCK", 0)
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


def _parse_yaml_root(text: str) -> tuple[dict[str, object] | None, str | None]:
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
    if not all(isinstance(k, str) for k in entries):
        return None, "make/targets.yaml: non-string root key"
    return {str(k): v for k, v in entries.items()}, None


def load_catalog(root: Path) -> tuple[dict[str, object] | None, str | None]:
    """Load and structurally verify make/targets.yaml under confined dirfd reads."""
    text, err = _read_confined(root, Path("make/targets.yaml"))
    if text is None:
        return None, err or "make/targets.yaml: unreadable"
    out, p_err = _parse_yaml_root(text)
    if out is None:
        return None, p_err
    if not isinstance(out.get("groups"), list) or not isinstance(out.get("targets"), dict):
        return None, "make/targets.yaml: requires 'groups' list and 'targets' mapping"
    return out, None


def _render_overview(catalog: dict[str, object]) -> str:
    groups = cast(list[dict[str, str]], catalog["groups"])
    targets = cast(dict[str, dict[str, object]], catalog["targets"])
    lines = [
        "artagon-skills-eval Makefile targets (catalog: make/targets.yaml)",
        "Inspect any target as a skill card: `make help-<target>` or `make help TARGET=<target> [FORMAT=json]`",
    ]
    for grp in groups:
        gid = grp["id"]
        entries = [(n, m) for n, m in targets.items() if m.get("group") == gid]
        if not entries:
            continue
        lines.append(f"\n[{grp['title']}]")
        for name, meta in entries:
            mut = f"[{meta['mutates']}]"
            lines.append(f"  {name:<18} {mut:<11} {meta['summary']}")
    return "\n".join(lines) + "\n"


def _render_card(name: str, meta: dict[str, object]) -> str:
    lines = [
        f"Target: make {name}",
        f"Summary: {meta['summary']}",
        f"Group: {meta['group']} | Mutates: {meta['mutates']}",
        f"When to use: {meta['when_to_use']}",
        f"Do not use when: {meta['do_not_use_when']}",
    ]
    raw_vars = cast(list[dict[str, str]], meta.get("variables", []))
    if raw_vars:
        lines.append("Variables:")
        for v in raw_vars:
            lines.append(f"  - {v['name']} (default={v['default']!r}): {v['description']}")
    for heading, key in (
        ("Steps", "steps"),
        ("Exit codes", "exit_codes"),
        ("Examples", "examples"),
    ):
        lines.append(f"{heading}:")
        for item in cast(list[str], meta[key]):
            lines.append(f"  - {item}")
    return "\n".join(lines) + "\n"


def _render_help_output(root: Path, raw_target: str, fmt: str) -> int:
    catalog, err = load_catalog(root)
    if catalog is None:
        _ = sys.stderr.write(f"FAIL make_help: {err}\n")
        return 2
    target = raw_target.removeprefix("help-").strip()
    targets = cast(dict[str, dict[str, object]], catalog["targets"])
    if target:
        if target not in targets:
            _ = sys.stderr.write(f"FAIL make_help: unknown target '{target}'\n")
            return 2
        out = (
            json.dumps({"target": target, **targets[target]}, indent=2, sort_keys=True) + "\n"
            if fmt == "json"
            else _render_card(target, targets[target])
        )
        _ = sys.stdout.write(out)
        return 0
    out = (
        json.dumps(catalog, indent=2, sort_keys=True) + "\n"
        if fmt == "json"
        else _render_overview(catalog)
    )
    _ = sys.stdout.write(out)
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Render externalized Make target help.")
    _ = parser.add_argument("--root", type=Path, default=Path("."))
    _ = parser.add_argument("--target", type=str, default=None)
    _ = parser.add_argument("--format", choices=("text", "json"), default=None)
    ns = parser.parse_args(argv)
    fmt = cast(str | None, ns.format) or os.environ.get("MAKE_FORMAT") or "text"
    if fmt not in {"text", "json"}:
        _ = sys.stderr.write("FAIL make_help: FORMAT must be 'text' or 'json'\n")
        return 2
    raw_target = cast(str | None, ns.target) or os.environ.get("MAKE_TARGET") or ""
    return _render_help_output(cast(Path, ns.root), raw_target, fmt)


if __name__ == "__main__":
    raise SystemExit(main())
