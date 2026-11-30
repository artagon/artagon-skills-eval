"""Shared stdlib helpers for py-review Stage 2 rule-pack discovery and JSON parsing."""

from __future__ import annotations

import json
import os
import re
from collections.abc import Mapping, Sequence
from pathlib import Path
from types import MappingProxyType
from typing import Final, NamedTuple, cast

type ObjMap = Mapping[object, object]
_P1: Final = ("py-cli", "py-concurrency", "py-config", "py-craft-refactor")
_P2: Final = ("py-durable-jobs", "py-errors", "py-fastapi", "py-functional-arch")
_P3: Final = ("py-observability", "py-packaging-uv", "py-performance", "py-persistence")
_P4: Final = ("py-pydantic-adts", "py-quality-gates", "py-review", "py-security")
CANONICAL_PACKS: Final[tuple[str, ...]] = (
    *_P1,
    *_P2,
    *_P3,
    *_P4,
    "py-testing",
    "py-type-design",
)
DOMAIN_LENS_FILES: Final[Mapping[str, tuple[str, ...]]] = MappingProxyType(
    {
        "py-concurrency": ("SKILL.md",),
        "py-fastapi": ("SKILL.md", "references/review-lens.md"),
        "py-persistence": ("SKILL.md", "references/alembic-migrations-and-review.md"),
        "py-security": ("SKILL.md",),
        "py-testing": ("SKILL.md", "references/test-review-lens.md"),
    }
)
DOMAIN_LENSES: Final[tuple[str, ...]] = tuple(DOMAIN_LENS_FILES)
PACK_DIR_RE: Final = re.compile(r"^(?:\./)?skills/(py-[a-z0-9-]+)/assets/ast-grep/rules/?$")
_YAML_CLEAN_RE: Final = re.compile(r"""^((?:'[^']*'|"[^"]*"|[^\s#]|\s(?!#))*)""")
_VALID_SEVS: Final = frozenset({"error", "warning", "info", "hint"})


class PackDiscovery(NamedTuple):
    install_shape: str
    configs: tuple[Path, ...]
    executed_packs: tuple[str, ...]
    missing_packs: tuple[str, ...]
    available_lenses: tuple[str, ...]
    missing_lenses: tuple[str, ...]
    config_packs: tuple[tuple[str, ...], ...] = ()


class RuleFinding(NamedTuple):
    file: str
    line: int
    start_col: int
    end_line: int
    end_col: int
    rule_id: str
    ast_grep_severity: str
    review_severity: str
    message: str
    note: str


def _as_map(v: object) -> dict[object, object] | None:
    return cast(dict[object, object], v) if isinstance(v, dict) else None


def _as_list(v: object) -> list[object] | None:
    return cast(list[object], v) if isinstance(v, list) else None


def map_review_severity(ast_grep_severity: str, rule_id: str) -> str:
    lvl = ast_grep_severity.lower()
    if lvl == "error":
        return "Critical" if rule_id.startswith("sec-") else "Major"
    return "Minor" if lvl == "warning" else "Informational"


def _top_rule_dirs(stripped: str, out: list[str]) -> bool:
    if not stripped.startswith("ruleDirs:"):
        return False
    rest = stripped.partition(":")[2].strip()
    if rest.startswith("[") and rest.endswith("]"):
        out.extend(v for p in rest[1:-1].split(",") if (v := p.strip().strip("'\"")))
        return False
    return True


def parse_rule_dirs(cfg_path: Path) -> tuple[str, ...]:
    try:
        lines = cfg_path.read_bytes().decode("utf-8", "replace").splitlines()
    except OSError:
        return ()
    entries, in_sec = list[str](), False
    for raw in lines:
        cleaned = m.group(1).rstrip() if (m := _YAML_CLEAN_RE.match(raw)) else ""
        if not (stripped := cleaned.strip()):
            continue
        if in_sec and stripped.startswith(("- ", "-\t")):
            if val := stripped[1:].strip().strip("'\""):
                entries.append(val)
        elif not cleaned[0].isspace():
            in_sec = _top_rule_dirs(stripped, entries)
    return tuple(entries)


def _has_rules(d: Path) -> bool:
    try:
        return d.is_dir() and any(
            p.is_file() and p.suffix in {".yml", ".yaml"} for p in d.iterdir()
        )
    except OSError:
        return False


def _valid_cfg(cfg: Path) -> bool:
    return cfg.is_file() and any(_has_rules(cfg.parent / d) for d in parse_rule_dirs(cfg))


def _discover_siblings(
    skill_dir: Path, root: Path
) -> tuple[tuple[Path, ...], tuple[tuple[str, ...], ...], tuple[str, ...]]:
    rel = Path("assets") / "ast-grep" / "sgconfig.yml"
    pairs = [(root / p / rel, p) for p in CANONICAL_PACKS if _valid_cfg(root / p / rel)]
    if _valid_cfg(own := skill_dir / rel) and all(cfg != own for cfg, _ in pairs):
        pairs.append((own, "py-review"))
    cfgs = tuple(c for c, _ in pairs)
    cpacks = tuple((n,) for _, n in pairs)
    return cfgs, cpacks, tuple(sorted({n for _, n in pairs}))


def _native_packs(cfg: Path) -> tuple[str, ...]:
    found: set[str] = set()
    for entry in parse_rule_dirs(cfg):
        m = PACK_DIR_RE.match(entry)
        if m and m.group(1) in CANONICAL_PACKS and _has_rules(cfg.parent / entry):
            found.add(m.group(1))
    return tuple(sorted(found))


def _lenses(root: Path) -> tuple[tuple[str, ...], tuple[str, ...]]:
    avail = tuple(
        ln for ln, req in DOMAIN_LENS_FILES.items() if all((root / ln / r).is_file() for r in req)
    )
    return avail, tuple(ln for ln in DOMAIN_LENSES if ln not in avail)


def discover_packs(script_path: Path) -> PackDiscovery:
    skill_dir = script_path.resolve().parent.parent
    root = skill_dir.parent
    avail_l, miss_l = _lenses(root)
    pcfg = root.parent / "sgconfig.yml"
    if root.name == "skills" and pcfg.is_file() and (found := _native_packs(pcfg)):
        miss = tuple(p for p in CANONICAL_PACKS if p not in found)
        return PackDiscovery("native_plugin", (pcfg,), found, miss, avail_l, miss_l, (found,))
    cfgs, cpacks, disc = _discover_siblings(skill_dir, root)
    shape = "apm_or_mirror" if len(cfgs) > 1 else "standalone"
    miss = tuple(p for p in CANONICAL_PACKS if p not in disc)
    return PackDiscovery(shape, cfgs, disc, miss, avail_l, miss_l, cpacks)


def _parse_line_entry(key: object, val: object) -> tuple[str, frozenset[int]]:
    items = _as_list(val) if isinstance(key, str) and key else None
    if items is None or any(type(n) is not int or n <= 0 for n in items):
        raise ValueError(f"diff-lines entry {key!r} must map to positive integers")
    return cast(str, key), frozenset(cast(list[int], items))


def load_diff_lines(path: Path, cwd: Path) -> dict[Path, frozenset[int]]:
    if (raw := _as_map(cast(object, json.loads(path.read_text(encoding="utf-8"))))) is None:
        raise ValueError("diff-lines JSON root must be an object")
    rr = raw.get("repo_root")
    if "repo_root" in raw and (not isinstance(rr, str) or not rr.strip()):
        raise ValueError("diff-lines 'repo_root' must be a non-empty string")
    base = Path(rr).resolve() if isinstance(rr, str) else cwd
    mp = _as_map(raw["changed_lines"]) if "changed_lines" in raw else raw
    if mp is None:
        raise ValueError("diff-lines 'changed_lines' must be a JSON object")
    return {(base / k).resolve(): ls for k, ls in (_parse_line_entry(k, v) for k, v in mp.items())}


def _parse_pos(obj: ObjMap | None) -> tuple[int, int] | None:
    ln, col = (obj.get("line"), obj.get("column")) if obj is not None else (None, None)
    ok = type(ln) is int and type(col) is int and ln >= 0 and col >= 0
    return (cast(int, ln) + 1, cast(int, col) + 1) if ok else None


def _parse_meta(it: ObjMap) -> tuple[str, str, str] | None:
    fv, rid, sev = it.get("file"), it.get("ruleId"), it.get("severity")
    if not (isinstance(fv, str) and fv and isinstance(rid, str) and rid):
        return None
    if not (isinstance(sev, str) and sev.lower() in _VALID_SEVS):
        return None
    return fv, rid, sev


def _parse_one(entry: object) -> RuleFinding | None:
    if (it := _as_map(entry)) is None:
        return None
    rng = _as_map(it.get("range"))
    st = _parse_pos(_as_map(rng.get("start")) if rng else None)
    en = _parse_pos(_as_map(rng.get("end")) if rng else None)
    meta = _parse_meta(it)
    if st is None or en is None or en < st or meta is None:
        return None
    fv, rid, sev = meta
    msg, note = str(it.get("message", "")), str(it.get("note", ""))
    return RuleFinding(
        fv,
        st[0],
        st[1],
        en[0],
        en[1],
        rid,
        sev,
        map_review_severity(sev, rid),
        msg,
        note,
    )


def parse_stdout(raw: str) -> list[RuleFinding] | None:
    try:
        parsed = _as_list(cast(object, json.loads(raw))) if raw.strip() else None
    except json.JSONDecodeError:
        return None
    if parsed is None:
        return None
    items = [_parse_one(e) for e in parsed]
    return None if any(x is None for x in items) else [x for x in items if x is not None]


def validate_targets(targets: Sequence[str], cwd: Path) -> str | None:
    for tgt in targets:
        cand = Path(tgt) if Path(tgt).is_absolute() else (cwd / tgt)
        if not cand.exists():
            return f"ERROR: target missing or unreadable: {tgt}"
        try:
            if cand.is_dir():
                _ = os.listdir(cand)
            elif cand.is_file():
                cand.open("rb").close()
            else:
                return f"ERROR: target is not a regular file or directory: {tgt}"
        except OSError as exc:
            return f"ERROR: target unreadable ({tgt}): {exc}"
    return None
