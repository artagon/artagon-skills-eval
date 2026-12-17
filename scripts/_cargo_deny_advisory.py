"""Policy-bound cargo-deny advisory database freshness inspection."""

from __future__ import annotations

import configparser
import os
import tomllib
from datetime import UTC, datetime
from pathlib import Path
from typing import Final, cast

DEFAULT_ADVISORY_DB_URL: Final[str] = "https://github.com/rustsec/advisory-db"


def _norm_url(url: str) -> str:
    cleaned = url.strip().rstrip("/")
    return (cleaned[:-4] if cleaned.lower().endswith(".git") else cleaned).lower()


def _default_db_dir() -> Path:
    cargo_home = os.environ.get("CARGO_HOME")
    if cargo_home:
        return Path(cargo_home) / "advisory-dbs"
    return Path.home() / ".cargo" / "advisory-dbs"


def resolve_advisory_policy(policy_path: Path) -> tuple[Path, tuple[str, ...]]:
    """Parse `[advisories]` `db-path` and `db-urls` from `deny.toml` with cargo-deny defaults."""
    base = _default_db_dir()
    try:
        doc = cast(object, tomllib.loads(policy_path.read_text(encoding="utf-8")))
    except (OSError, tomllib.TOMLDecodeError):
        return base, (DEFAULT_ADVISORY_DB_URL,)
    adv = cast(dict[str, object], doc).get("advisories") if isinstance(doc, dict) else None
    if not isinstance(adv, dict):
        return base, (DEFAULT_ADVISORY_DB_URL,)
    adv_map = cast(dict[str, object], adv)
    raw_path = adv_map.get("db-path")
    if isinstance(raw_path, str) and raw_path.strip():
        cand = Path(raw_path.strip()).expanduser()
        base = cand if cand.is_absolute() else (policy_path.parent / cand)
    raw_urls = adv_map.get("db-urls")
    urls = (
        tuple(s.strip() for s in cast(list[object], raw_urls) if isinstance(s, str) and s.strip())
        if isinstance(raw_urls, list)
        else ()
    )
    return base, (urls or (DEFAULT_ADVISORY_DB_URL,))


def _read_git_origin(git_dir: Path) -> str | None:
    cfg = git_dir / "config"
    if not cfg.is_file():
        return None
    parser = configparser.RawConfigParser()
    try:
        _ = parser.read(cfg, encoding="utf-8")
    except (OSError, configparser.Error):
        return None
    if not parser.has_option('remote "origin"', "url"):
        return None
    return _norm_url(parser.get('remote "origin"', "url"))


def _git_freshness_mtime(git_dir: Path) -> float | None:
    fetch_head = git_dir / "FETCH_HEAD"
    if fetch_head.is_file():
        return fetch_head.stat().st_mtime
    head_file = git_dir / "HEAD"
    if not head_file.is_file():
        return None
    head_txt = head_file.read_text(encoding="utf-8").strip()
    if head_txt.startswith("ref:"):
        ref_file = git_dir / head_txt.removeprefix("ref:").strip()
        if ref_file.is_file():
            return ref_file.stat().st_mtime
    return head_file.stat().st_mtime


def detect_advisory_db_freshness(policy_path: Path, db_dir: Path | None = None) -> str | None:
    """Return oldest freshness UTC ISO timestamp across ALL configured advisory DBs, or None."""
    policy_base, db_urls = resolve_advisory_policy(policy_path)
    base = db_dir if db_dir is not None else policy_base
    if not base.is_dir():
        return None
    by_url: dict[str, list[float]] = {}
    for entry in base.iterdir():
        git_dir = entry / ".git"
        if not entry.is_dir():
            continue
        origin = _read_git_origin(git_dir)
        mtime = _git_freshness_mtime(git_dir)
        if origin is not None and mtime is not None:
            by_url.setdefault(origin, []).append(mtime)
    mtimes: list[float] = []
    for url in db_urls:
        matches = by_url.get(_norm_url(url))
        if not matches:
            return None
        mtimes.append(max(matches))
    return None if not mtimes else datetime.fromtimestamp(min(mtimes), tz=UTC).isoformat()
