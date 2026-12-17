"""Uniform `compile` run orchestration: dry-run, change reports, and opt-in ledger prune."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from artagon_agent_gen.domain.config.drift import DriftKind, DriftReport
from artagon_agent_gen.domain.harnesses.ids import HarnessId
from artagon_agent_gen.ports.filesystem import WriteReport
from artagon_agent_gen.shell.bootstrap import AppContext, open_confined_root
from artagon_agent_gen.shell.mcp._change_report import change_payload, change_text, strip_diffs
from artagon_agent_gen.shell.mcp._state_ledger import PruneReport, prune_agent_orphans
from artagon_agent_gen.shell.targets._shared import CompiledArtifact


@dataclass(frozen=True, slots=True, kw_only=True)
class AgentCompileRun:
    """Outcome of one `compile` run including optional change report and prune result."""

    report: WriteReport
    drift: DriftReport | None = None
    prune: PruneReport | None = None
    dry_run: bool = False

    def extra_payload(
        self, expected: Mapping[str, str], *, diff: bool, stat: bool
    ) -> dict[str, object]:
        """Return only the opt-in JSON keys (`dry_run`, `diffs`, `stat`, `prune`)."""
        out = change_payload(self.drift, expected, diff=diff, stat=stat)
        if self.dry_run:
            out["dry_run"] = True
        if self.prune is not None:
            out["prune"] = self.prune.to_dict()
        return out

    def extra_text(self, expected: Mapping[str, str], *, diff: bool, stat: bool) -> str:
        """Return the opt-in text blocks for dry-run, diff, stat, and prune."""
        text = "dry-run: no files written\n" if self.dry_run else ""
        text += change_text(self.drift, expected, diff=diff, stat=stat)
        if self.prune is not None:
            text += f"pruned={len(self.prune.pruned)} skipped={len(self.prune.skipped)}\n"
        return text


def dry_run_write_report(
    artifacts: Sequence[CompiledArtifact], drift: DriftReport | None
) -> WriteReport:
    """Derive the would-write/unchanged split for `compile --dry-run` without touching disk."""
    entries = () if drift is None else drift.entries
    changed = {entry.rel_path for entry in entries if entry.kind is not DriftKind.ORPHAN}
    return WriteReport(
        written=tuple(art.rel_path for art in artifacts if art.rel_path in changed),
        unchanged=tuple(art.rel_path for art in artifacts if art.rel_path not in changed),
    )


def agent_scope(selected: Iterable[HarnessId] | None) -> frozenset[HarnessId] | None:
    """Return the prune/orphan scope for a `--targets` selection (None means all targets)."""
    return None if selected is None else frozenset(selected)


def view_drift(drift: DriftReport, *, no_diff: bool) -> DriftReport:
    """Apply `check --no-diff` by dropping diff bodies while keeping every drift entry."""
    return strip_diffs(drift) if no_diff else drift


def prune_agents_in_dir(
    artifacts: Sequence[CompiledArtifact],
    output_dir: Path,
    ctx: AppContext,
    scope: frozenset[HarnessId] | None,
    *,
    dry_run: bool,
) -> PruneReport:
    """Run (or preview) the ledger prune beneath the confined output directory."""
    if dry_run and not output_dir.exists() and not output_dir.is_symlink():
        return PruneReport(dry_run=True)
    with open_confined_root(ctx, output_dir, writable=not dry_run) as root:
        return prune_agent_orphans(root, ctx.fs, artifacts, scope, dry_run=dry_run)


def run_agent_compile(
    artifacts: Sequence[CompiledArtifact],
    output_dir: Path,
    ctx: AppContext,
    scope: frozenset[HarnessId] | None,
    *,
    check: Callable[[], DriftReport],
    write: Callable[[], WriteReport],
    dry_run: bool,
    changes: bool,
    prune: bool,
) -> AgentCompileRun:
    """Execute compile with uniform flags; `--dry-run` never calls `write` or mutates disk."""
    drift = check() if dry_run or changes else None
    report = dry_run_write_report(artifacts, drift) if dry_run else write()
    pruned = (
        prune_agents_in_dir(artifacts, output_dir, ctx, scope, dry_run=dry_run) if prune else None
    )
    return AgentCompileRun(report=report, drift=drift, prune=pruned, dry_run=dry_run)


__all__ = [
    "AgentCompileRun",
    "agent_scope",
    "dry_run_write_report",
    "prune_agents_in_dir",
    "run_agent_compile",
    "view_drift",
]
