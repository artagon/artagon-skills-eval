"""Uniform `--diff`/`--stat` change reports and ledger-owned MCP server pruning for plans."""

from __future__ import annotations

import json
import tomllib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from typing import cast

from artagon_agent_gen.domain.collections import pmap_from
from artagon_agent_gen.domain.config.drift import DriftEntry, DriftKind, DriftReport
from artagon_agent_gen.domain.config.plan import ConfigPlan, PlannedFile
from artagon_agent_gen.domain.config.strategy import AdditiveJsonObject, OwnedTomlTables
from artagon_agent_gen.domain.errors import DomainError
from artagon_agent_gen.domain.harnesses.capabilities import JsonMcpCaps
from artagon_agent_gen.domain.harnesses.ids import HarnessId
from artagon_agent_gen.domain.harnesses.registry import get_harness_profile
from artagon_agent_gen.domain.primitives import RawMcpServerKey
from artagon_agent_gen.shell.config.toml_merge import apply_owned_toml_tables
from artagon_agent_gen.shell.mcp._outcomes import McpCheckOutcome, McpPlanOutcome
from artagon_agent_gen.shell.mcp._state_ledger import PruneReport, StateLedger


@dataclass(frozen=True, slots=True, kw_only=True)
class ChangeStat:
    """Per-file change summary derived from a (redacted) drift entry."""

    rel_path: str
    kind: str
    insertions: int
    deletions: int

    def to_dict(self) -> dict[str, object]:
        """Serialize stat row to a JSON-safe dictionary."""
        return {
            "rel_path": self.rel_path,
            "kind": self.kind,
            "insertions": self.insertions,
            "deletions": self.deletions,
        }


def _count_diff_lines(diff: str) -> tuple[int, int]:
    lines = diff.splitlines()
    added = sum(1 for line in lines if line.startswith("+") and not line.startswith("+++"))
    removed = sum(1 for line in lines if line.startswith("-") and not line.startswith("---"))
    return added, removed


def _entry_stat(entry: DriftEntry, expected_text: Mapping[str, str]) -> ChangeStat:
    rel = str(entry.rel_path)
    added, removed = _count_diff_lines(entry.diff) if entry.diff else (0, 0)
    if entry.kind is DriftKind.MISSING:
        added = len(expected_text.get(rel, "").splitlines())
    return ChangeStat(rel_path=rel, kind=entry.kind.value, insertions=added, deletions=removed)


def build_change_stats(
    drift: DriftReport, expected_text: Mapping[str, str]
) -> tuple[ChangeStat, ...]:
    """Build deterministic per-file stats; MISSING files count every expected line as added."""
    return tuple(_entry_stat(entry, expected_text) for entry in drift.entries)


def stats_to_dict(stats: Sequence[ChangeStat]) -> dict[str, object]:
    """Serialize stats plus totals for `--stat --format json`."""
    return {
        "files": [row.to_dict() for row in stats],
        "files_changed": len(stats),
        "insertions": sum(row.insertions for row in stats),
        "deletions": sum(row.deletions for row in stats),
    }


def render_stat_text(stats: Sequence[ChangeStat]) -> str:
    """Render a git-style `--stat` block (markup-free, LF-only)."""
    rows = [f" {row.rel_path} | {row.kind} +{row.insertions} -{row.deletions}\n" for row in stats]
    total_add = sum(row.insertions for row in stats)
    total_del = sum(row.deletions for row in stats)
    footer = (
        f" {len(stats)} file(s) changed, {total_add} insertion(s)(+), {total_del} deletion(s)(-)\n"
    )
    return "".join(rows) + footer


def render_diff_text(drift: DriftReport) -> str:
    """Render redacted unified diffs; entries without a diff body print a one-line header."""
    blocks: list[str] = []
    for entry in drift.entries:
        body = entry.diff or f"# {entry.rel_path} ({entry.kind.value})\n"
        blocks.append(body if body.endswith("\n") else body + "\n")
    return "".join(blocks)


def strip_diffs(drift: DriftReport) -> DriftReport:
    """Return the report with diff bodies removed (`--no-diff`)."""
    return DriftReport(entries=tuple(replace(entry, diff=None) for entry in drift.entries))


def missing_drift_for_plan(plan: ConfigPlan) -> DriftReport:
    """Classify every planned file as MISSING for dry-runs against a nonexistent root."""
    return DriftReport(
        entries=tuple(
            DriftEntry(
                rel_path=item.destination.rel_path,
                kind=DriftKind.MISSING,
                is_secret_bearing=item.is_secret_bearing,
            )
            for item in plan.files
        )
    )


def plan_expected_text(plan: ConfigPlan) -> dict[str, str]:
    """Map planned relative paths to their expected text for stat line counts."""
    return {str(item.destination.rel_path): item.content for item in plan.files}


def change_payload(
    drift: DriftReport | None, expected: Mapping[str, str], *, diff: bool, stat: bool
) -> dict[str, object]:
    """Build the optional `diffs`/`stat` JSON keys for compile-style commands."""
    out: dict[str, object] = {}
    if drift is not None and diff:
        out["diffs"] = [entry.to_dict() for entry in drift.entries]
    if drift is not None and stat:
        out["stat"] = stats_to_dict(build_change_stats(drift, expected))
    return out


def change_text(
    drift: DriftReport | None, expected: Mapping[str, str], *, diff: bool, stat: bool
) -> str:
    """Render the optional `--diff` and `--stat` text blocks for compile-style commands."""
    if drift is None:
        return ""
    body = render_diff_text(drift) if diff else ""
    return body + (render_stat_text(build_change_stats(drift, expected)) if stat else "")


def mcp_check_view(outcome: McpCheckOutcome, *, stat: bool, no_diff: bool) -> McpCheckOutcome:
    """Apply `mcp check --stat/--no-diff` presentation options to a check outcome."""
    summary = (
        stats_to_dict(build_change_stats(outcome.drift, plan_expected_text(outcome.planned.plan)))
        if stat
        else None
    )
    drift = strip_diffs(outcome.drift) if no_diff else outcome.drift
    return replace(outcome, drift=drift, stat=summary)


def _as_obj_dict(value: object) -> dict[str, object] | None:
    return cast("dict[str, object]", value) if isinstance(value, dict) else None


def _drop_json_entries(content: str, op: AdditiveJsonObject, stale: frozenset[str]) -> str:
    doc = _as_obj_dict(cast("object", json.loads(content)))
    node = doc
    for key in op.managed_key_path:
        node = None if node is None else _as_obj_dict(node.get(key))
    if doc is None or node is None:
        return content
    hits = [name for name in node if name in stale]
    for name in hits:
        del node[name]
    return json.dumps(doc, indent=2, sort_keys=op.sort_keys) + "\n" if hits else content


def _drop_toml_tables(content: str, op: OwnedTomlTables, stale: frozenset[str]) -> str:
    present = _as_obj_dict(cast("object", tomllib.loads(content).get(op.table_prefix)))
    hits = sorted(name for name in present if name in stale) if present is not None else []
    if not hits:
        return content
    strategy = OwnedTomlTables(
        kind="owned_toml_tables",
        managed_tables=tuple(RawMcpServerKey(name) for name in hits),
        max_mode=op.max_mode,
    )
    return apply_owned_toml_tables(content.encode("utf-8"), {}, strategy).decode("utf-8")


def _is_server_map(harness: HarnessId, op: AdditiveJsonObject) -> bool:
    caps = get_harness_profile(harness).mcp
    return isinstance(caps, JsonMcpCaps) and op.managed_key_path == (caps.top_key,)


def _prune_text(text: str, planned: PlannedFile, stale: frozenset[str]) -> str:
    for op in planned.operations:
        if isinstance(op, AdditiveJsonObject) and _is_server_map(planned.destination.harness, op):
            text = _drop_json_entries(text, op, stale)
        elif isinstance(op, OwnedTomlTables):
            text = _drop_toml_tables(text, op, stale)
    return text


def _prune_preview(planned: PlannedFile, stale: frozenset[str]) -> str:
    try:
        return _prune_text(planned.preview_content, planned, stale)
    except (ValueError, DomainError):
        return planned.preview_content


def prune_planned_file(planned: PlannedFile, stale: frozenset[str]) -> PlannedFile:
    """Remove ledger-owned stale server entries from one planned MCP server-map file."""
    content = _prune_text(planned.content, planned, stale)
    if content == planned.content:
        return planned
    return replace(planned, content=content, preview_content=_prune_preview(planned, stale))


def stale_mcp_servers(
    ledger: StateLedger, planned: McpPlanOutcome
) -> dict[HarnessId, frozenset[str]]:
    """Per provider: ledger-recorded servers that the current effective set no longer includes."""
    effective = set(planned.effective_servers)
    return {
        provider: frozenset(str(name) for name in ledger.mcp.get(provider, ())) - effective
        for provider in planned.providers
    }


def prune_mcp_plan(
    planned: McpPlanOutcome, ledger: StateLedger, *, dry_run: bool
) -> tuple[McpPlanOutcome, PruneReport]:
    """Rewrite the plan so excluded ledger-owned servers are removed from provider files."""
    stale = stale_mcp_servers(ledger, planned)
    files: list[PlannedFile] = []
    pruned: list[str] = []
    for item in planned.plan.files:
        updated = prune_planned_file(item, stale.get(item.destination.harness, frozenset()))
        files.append(updated)
        if updated is not item:
            pruned.append(str(item.destination.rel_path))
    plan = ConfigPlan.from_files(files, warnings=planned.plan.warnings)
    return replace(planned, plan=plan), PruneReport(pruned=tuple(pruned), dry_run=dry_run)


def record_mcp_servers(ledger: StateLedger, planned: McpPlanOutcome) -> StateLedger:
    """Record the effective server set for every provider synced in this run."""
    merged = dict(ledger.mcp.items())
    for provider in planned.providers:
        merged[provider] = tuple(RawMcpServerKey(name) for name in planned.effective_servers)
    return ledger.evolve(mcp=pmap_from(merged))


def mcp_orphan_entries(planned: McpPlanOutcome, ledger: StateLedger) -> tuple[DriftEntry, ...]:
    """Report DriftKind.ORPHAN for planned files that still hold excluded ledger-owned servers."""
    pruned_plan, report = prune_mcp_plan(planned, ledger, dry_run=True)
    hit = set(report.pruned)
    return tuple(
        DriftEntry(
            rel_path=item.destination.rel_path, kind=DriftKind.ORPHAN, is_secret_bearing=True
        )
        for item in pruned_plan.plan.files
        if str(item.destination.rel_path) in hit
    )


__all__ = [
    "ChangeStat",
    "build_change_stats",
    "change_payload",
    "change_text",
    "mcp_check_view",
    "mcp_orphan_entries",
    "missing_drift_for_plan",
    "plan_expected_text",
    "prune_mcp_plan",
    "prune_planned_file",
    "record_mcp_servers",
    "render_diff_text",
    "render_stat_text",
    "stale_mcp_servers",
    "stats_to_dict",
    "strip_diffs",
]
