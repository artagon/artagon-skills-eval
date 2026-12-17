"""Directory-tree scanning helper for non-skill artifacts inside unified `agent-gen lint`."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

from artagon_agent_gen.domain.lint._link_graph import LinkGraph
from artagon_agent_gen.domain.lint.markdown_ast import DocIndex
from artagon_agent_gen.domain.lint.models import LintFinding, LintTargetFamily
from artagon_agent_gen.domain.primitives import SafeRelPath
from artagon_agent_gen.domain.result import AgentResult, Error, Ok, ok
from artagon_agent_gen.ports.filesystem import ReadRoot, WriteFilesystemPort
from artagon_agent_gen.shell.lint._dir_scan import (
    classify_file_family,
    is_text_candidate,
    read_utf8_status,
    scan_text_artifact,
)
from artagon_agent_gen.shell.lint._walk_helpers import invalid_utf8_finding
from artagon_agent_gen.shell.lint.provider_schemas import ProviderSchemaCatalog


def _scan_one_tree_file(
    read_root: ReadRoot,
    rel: SafeRelPath,
    catalog: ProviderSchemaCatalog | None,
    fs: WriteFilesystemPort,
    findings: list[LintFinding],
    md_docs: list[DocIndex],
    families: set[LintTargetFamily],
) -> AgentResult[int]:
    rel_str = str(rel)
    if not is_text_candidate(rel_str):
        return ok(0)
    status_res = read_utf8_status(read_root, rel, fs)
    match status_res:
        case Error(error=err):
            return Error(err)
        case Ok(ok=status):
            pass
    fam = classify_file_family(rel_str)
    if status.invalid_utf8:
        families.add(fam)
        findings.append(invalid_utf8_finding(rel_str, fam))
        return ok(0)
    if status.text is None:
        return ok(0)
    families.add(fam)
    scan_text_artifact(
        rel_str, status.text, family=fam, catalog=catalog, findings=findings, md_docs=md_docs
    )
    return ok(1)


def scan_non_skill_tree(
    root_dir: Path,
    non_skill_files: Sequence[SafeRelPath],
    all_known: frozenset[str],
    catalog: ProviderSchemaCatalog | None,
    fs: WriteFilesystemPort,
) -> AgentResult[tuple[tuple[LintFinding, ...], frozenset[LintTargetFamily], int]]:
    """Scan all non-skill files under a directory root and evaluate their Markdown LinkGraph."""
    opened = fs.open_read_root(root_dir)
    match opened:
        case Error(error=err):
            return Error(err)
        case Ok(ok=read_root):
            pass
    findings: list[LintFinding] = []
    md_docs: list[DocIndex] = []
    families: set[LintTargetFamily] = set()
    examined = 0
    try:
        for rel in non_skill_files:
            res = _scan_one_tree_file(read_root, rel, catalog, fs, findings, md_docs, families)
            if isinstance(res, Error):
                return res
            examined += res.ok
    finally:
        fs.close_root(read_root)
    if md_docs:
        _, link_findings = LinkGraph.from_docs(md_docs, all_known).evaluate()
        findings.extend(lf.evolve(family=classify_file_family(lf.path)) for lf in link_findings)
    return ok((tuple(findings), frozenset(families), examined))


__all__ = ["scan_non_skill_tree"]
