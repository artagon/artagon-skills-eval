"""Version-aware 4-graph cargo-deny runner for rust/agent-gen-hooks-rs."""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Final, Literal

Mode = Literal["offline", "online"]
Runner = Callable[[Sequence[str]], subprocess.CompletedProcess[str]]

_VERSION_RE: Final[re.Pattern[str]] = re.compile(
    r"\bcargo-deny\s+(\d+)\.(\d+)\.(\d+)(?:[-+]\S+)?\b"
)
_MIN_SUPPORTED: Final[tuple[int, int]] = (0, 19)
_V20_BOUNDARY: Final[tuple[int, int]] = (0, 20)
_OFFLINE_CHECKS: Final[tuple[str, ...]] = ("bans", "licenses", "sources")
_ONLINE_CHECKS: Final[tuple[str, ...]] = ("advisories", "bans", "licenses", "sources")
_FEATURE_GRAPHS: Final[tuple[tuple[str, tuple[str, ...]], ...]] = (
    ("default", ()),
    ("hook-ipc/client-http", ("--features", "hook-ipc/client-http")),
    ("hook-server/otlp", ("--features", "hook-server/otlp")),
    ("all-features", ("--all-features",)),
)


@dataclass(frozen=True, slots=True)
class CargoDenyRunConfig:
    """Frozen invocation config for version-aware 4-graph cargo-deny checks."""

    manifest_path: Path
    policy_path: Path
    mode: Mode
    cargo_deny_bin: str = "cargo-deny"


@dataclass(frozen=True, slots=True)
class GraphResult:
    """Observed result for one workspace-qualified feature graph."""

    graph: str
    argv: tuple[str, ...]
    returncode: int
    stdout: str
    stderr: str


@dataclass(frozen=True, slots=True)
class CargoDenyReceipt:
    """Structured execution receipt across all 4 feature graphs."""

    ok: bool
    mode: Mode
    cargo_deny_version: str
    manifest_path: str
    policy_path: str
    checked_at_utc: str
    advisory_db_freshness_utc: str | None
    results: tuple[GraphResult, ...]
    error: str | None = None


class _CliNamespace(argparse.Namespace):
    manifest: Path
    policy: Path
    mode: str
    cargo_deny_bin: str
    json: bool


def parse_cargo_deny_version(output: str) -> tuple[int, int, int] | None:
    """Parse `cargo-deny X.Y.Z` output strictly, refusing unsupported versions."""
    match = _VERSION_RE.search(output)
    if match is None:
        return None
    parsed = (int(match.group(1)), int(match.group(2)), int(match.group(3)))
    return None if (parsed[0], parsed[1]) < _MIN_SUPPORTED else parsed


def build_graph_argv(
    config: CargoDenyRunConfig,
    version: tuple[int, int, int],
    feature_args: Sequence[str],
) -> tuple[str, ...]:
    """Build version-accurate argv for one graph without `-p` package flags."""
    if config.mode == "offline":
        global_flags = ["--manifest-path", str(config.manifest_path), "--offline", "--locked"]
        checks = _OFFLINE_CHECKS
    else:
        global_flags = ["--manifest-path", str(config.manifest_path), "--locked"]
        checks = _ONLINE_CHECKS
    global_flags.extend(feature_args)
    tail = (
        ("--config", str(config.policy_path), "check", *checks)
        if (version[0], version[1]) >= _V20_BOUNDARY
        else ("check", "--config", str(config.policy_path), *checks)
    )
    return (config.cargo_deny_bin, *global_flags, *tail)


def _default_runner(argv: Sequence[str]) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(list(argv), capture_output=True, text=True, check=False)  # noqa: S603
    except OSError as exc:
        return subprocess.CompletedProcess(list(argv), returncode=127, stdout="", stderr=str(exc))


def _detect_advisory_db_freshness(advisory_db_dir: Path | None = None) -> str | None:
    if advisory_db_dir is not None:
        base = advisory_db_dir
    else:
        cargo_home = os.environ.get("CARGO_HOME")
        base = (
            Path(cargo_home) / "advisory-dbs"
            if cargo_home
            else Path.home() / ".cargo" / "advisory-dbs"
        )
    if not base.is_dir():
        return None
    mtimes = [head.stat().st_mtime for head in base.glob("*/.git/FETCH_HEAD") if head.is_file()]
    return None if not mtimes else datetime.fromtimestamp(max(mtimes), tz=UTC).isoformat()


def _fail_receipt(config: CargoDenyRunConfig, version_str: str, message: str) -> CargoDenyReceipt:
    return CargoDenyReceipt(
        ok=False,
        mode=config.mode,
        cargo_deny_version=version_str,
        manifest_path=str(config.manifest_path),
        policy_path=str(config.policy_path),
        checked_at_utc=datetime.now(tz=UTC).isoformat(),
        advisory_db_freshness_utc=None,
        results=(),
        error=message,
    )


def _execute_graphs(
    config: CargoDenyRunConfig,
    parsed: tuple[int, int, int],
    runner: Runner,
) -> tuple[bool, tuple[GraphResult, ...]]:
    results: list[GraphResult] = []
    all_ok = True
    for graph_name, feature_args in _FEATURE_GRAPHS:
        argv = build_graph_argv(config, parsed, feature_args)
        proc = runner(argv)
        results.append(GraphResult(graph_name, argv, proc.returncode, proc.stdout, proc.stderr))
        if proc.returncode != 0:
            all_ok = False
    return all_ok, tuple(results)


def _evaluate_run_outcome(
    mode: Mode,
    all_ok: bool,
    freshness: str | None,
) -> tuple[bool, str | None]:
    if not all_ok:
        return False, "one or more cargo-deny feature graphs failed"
    if mode == "online" and freshness is None:
        return False, "online cargo-deny advisory DB freshness unavailable in active CARGO_HOME"
    return True, None


def run_cargo_deny(
    config: CargoDenyRunConfig,
    *,
    runner: Runner = _default_runner,
) -> CargoDenyReceipt:
    """Run cargo-deny across all 4 workspace-qualified feature graphs."""
    if not config.manifest_path.is_file():
        return _fail_receipt(config, "unknown", f"manifest not found: {config.manifest_path}")
    if not config.policy_path.is_file():
        return _fail_receipt(config, "unknown", f"policy not found: {config.policy_path}")
    ver_proc = runner((config.cargo_deny_bin, "--version"))
    raw_ver = (ver_proc.stdout or ver_proc.stderr).strip()
    parsed = parse_cargo_deny_version(raw_ver) if ver_proc.returncode == 0 else None
    if parsed is None:
        return _fail_receipt(
            config, raw_ver or "unknown", f"unsupported or unavailable cargo-deny: {raw_ver!r}"
        )
    graphs_ok, results = _execute_graphs(config, parsed, runner)
    freshness = _detect_advisory_db_freshness() if config.mode == "online" else None
    ok, error = _evaluate_run_outcome(config.mode, graphs_ok, freshness)
    return CargoDenyReceipt(
        ok=ok,
        mode=config.mode,
        cargo_deny_version=f"{parsed[0]}.{parsed[1]}.{parsed[2]}",
        manifest_path=str(config.manifest_path),
        policy_path=str(config.policy_path),
        checked_at_utc=datetime.now(tz=UTC).isoformat(),
        advisory_db_freshness_utc=freshness,
        results=results,
        error=error,
    )


def _format_text_receipt(receipt: CargoDenyReceipt) -> str:
    freshness_part = (
        f" advisory_db_freshness_utc={receipt.advisory_db_freshness_utc or 'unavailable'}"
        if receipt.mode == "online"
        else ""
    )
    lines = [
        f"cargo-deny {receipt.cargo_deny_version} ({receipt.mode}) "
        f"policy={receipt.policy_path}{freshness_part}"
    ]
    for item in receipt.results:
        status = "OK" if item.returncode == 0 else f"FAIL(rc={item.returncode})"
        lines.append(f"  {status:12s} {item.graph}")
        detail = (item.stderr or item.stdout).strip()
        if item.returncode != 0 and detail:
            lines.append(detail)
    if receipt.error:
        lines.append(f"FAIL run_cargo_deny: {receipt.error}")
    return "\n".join(lines)


def _format_receipt(receipt: CargoDenyReceipt, *, as_json: bool) -> str:
    if not as_json:
        return _format_text_receipt(receipt)
    payload = {
        "ok": receipt.ok,
        "mode": receipt.mode,
        "cargo_deny_version": receipt.cargo_deny_version,
        "manifest_path": receipt.manifest_path,
        "policy_path": receipt.policy_path,
        "checked_at_utc": receipt.checked_at_utc,
        "advisory_db_freshness_utc": receipt.advisory_db_freshness_utc,
        "error": receipt.error,
        "results": [
            {"graph": r.graph, "argv": list(r.argv), "returncode": r.returncode}
            for r in receipt.results
        ],
    }
    return json.dumps(payload, indent=2, sort_keys=True)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Version-aware 4-graph cargo-deny runner.")
    _ = parser.add_argument(
        "--manifest", type=Path, default=Path("rust/agent-gen-hooks-rs/Cargo.toml")
    )
    _ = parser.add_argument(
        "--policy", type=Path, default=Path("rust/agent-gen-hooks-rs/deny.toml")
    )
    _ = parser.add_argument("--mode", choices=("offline", "online"), default="offline")
    _ = parser.add_argument("--cargo-deny-bin", default="cargo-deny")
    _ = parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv, namespace=_CliNamespace())
    mode: Mode = "online" if args.mode == "online" else "offline"
    config = CargoDenyRunConfig(args.manifest, args.policy, mode, args.cargo_deny_bin)
    receipt = run_cargo_deny(config)
    stream = sys.stdout if receipt.ok or args.json else sys.stderr
    _ = stream.write(_format_receipt(receipt, as_json=args.json) + "\n")
    return 0 if receipt.ok else 2


if __name__ == "__main__":
    raise SystemExit(main())
