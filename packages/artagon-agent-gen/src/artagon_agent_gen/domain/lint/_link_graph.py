"""Immutable Markdown LinkGraph evaluator for targets, anchors, escapes, refs, and 1-hop depth."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Final

from pydantic import StrictStr

from artagon_agent_gen.domain.base import FrozenModel
from artagon_agent_gen.domain.lint.markdown_ast import (
    DocIndex,
    MarkdownLink,
    resolve_confined_rel_link,
)
from artagon_agent_gen.domain.lint.models import (
    LintFinding,
    LintSeverity,
    LintTargetFamily,
)

_MAX_HOPS: Final[int] = 1


class LinkGraph(FrozenModel):
    """Pure immutable graph of indexed Markdown documents and known confined resource paths."""

    documents: tuple[DocIndex, ...] = ()
    known_files: frozenset[StrictStr] = frozenset()

    @classmethod
    def from_docs(
        cls,
        docs: Iterable[DocIndex],
        known_files: Iterable[str] = (),
    ) -> LinkGraph:
        """Build a deterministic LinkGraph from indexed docs and sibling resource paths."""
        doc_tuple = tuple(sorted(docs, key=lambda d: d.rel_path))
        all_known = frozenset(known_files) | frozenset(d.rel_path for d in doc_tuple)
        return cls(documents=doc_tuple, known_files=all_known)

    def doc_map(self) -> Mapping[str, DocIndex]:
        """Return a mapping of relative POSIX path to DocIndex."""
        return {doc.rel_path: doc for doc in self.documents}

    def evaluate(
        self,
        *,
        entry_path: str | None = None,
        family: LintTargetFamily = LintTargetFamily.MARKDOWN,
        check_all_docs: bool = True,
    ) -> tuple[int, tuple[LintFinding, ...]]:
        """Evaluate missing targets, missing anchors, escapes, broken refs, and 1-hop depth."""
        by_path = self.doc_map()
        findings: list[LintFinding] = []
        max_depth = 0
        for doc in self.documents:
            if not check_all_docs and entry_path is not None and doc.rel_path != entry_path:
                continue
            _check_broken_refs_in_doc(doc, family, findings)
            depth = _check_doc_links(doc, by_path, self.known_files, entry_path, family, findings)
            max_depth = max(max_depth, depth)
        return max_depth, tuple(findings)


def _check_broken_refs_in_doc(
    doc: DocIndex,
    family: LintTargetFamily,
    out: list[LintFinding],
) -> None:
    for ref in doc.broken_refs:
        out.append(
            LintFinding(
                rule_id="AG-LINK-005",
                code="broken_reference_link",
                severity=LintSeverity.WARNING,
                path=doc.rel_path,
                message=f"Unresolved Markdown reference link '{ref.raw_text}'",
                span=ref.span,
                family=family,
            )
        )


def _check_anchor(
    doc_path: str,
    link: MarkdownLink,
    target_doc: DocIndex | None,
    family: LintTargetFamily,
    out: list[LintFinding],
) -> None:
    if link.anchor is None or target_doc is None:
        return
    if link.anchor not in target_doc.headings:
        out.append(
            LintFinding(
                rule_id="AG-LINK-002",
                code="anchor_missing",
                severity=LintSeverity.WARNING,
                path=doc_path,
                message=f"Heading anchor '#{link.anchor}' not found in '{target_doc.rel_path}'",
                span=link.span,
                family=family,
            )
        )


def _check_nested_hop(
    ref_doc: DocIndex,
    entry_path: str,
    by_path: Mapping[str, DocIndex],
    family: LintTargetFamily,
    out: list[LintFinding],
) -> int:
    depth = 1
    for link in ref_doc.links:
        if link.is_external or not link.target_path:
            continue
        nested = resolve_confined_rel_link(ref_doc.rel_path, link.target_path)
        if nested is None or nested in (entry_path, ref_doc.rel_path):
            continue
        if nested.endswith(".md") and nested in by_path:
            depth = _MAX_HOPS + 1
            out.append(
                LintFinding(
                    rule_id="AG-LINK-004",
                    code="reference_depth_exceeded",
                    severity=LintSeverity.WARNING,
                    path=ref_doc.rel_path,
                    message=(
                        f"Nested reference link '{link.target_path}' exceeds "
                        f"one-level depth from {entry_path}"
                    ),
                    span=link.span,
                    family=family,
                )
            )
    return depth


def _evaluate_single_link(
    doc: DocIndex,
    link: MarkdownLink,
    by_path: Mapping[str, DocIndex],
    known_files: frozenset[str],
    entry_path: str | None,
    family: LintTargetFamily,
    out: list[LintFinding],
) -> int:
    if not link.target_path:
        _check_anchor(doc.rel_path, link, doc, family, out)
        return 0
    resolved = resolve_confined_rel_link(doc.rel_path, link.target_path)
    if resolved is None:
        out.append(
            LintFinding(
                rule_id="AG-LINK-003",
                code="link_escapes_skill_dir",
                severity=LintSeverity.WARNING,
                path=doc.rel_path,
                message=f"Relative link '{link.target_path}' escapes the confined directory",
                span=link.span,
                family=family,
            )
        )
        return 0
    if resolved not in known_files:
        out.append(
            LintFinding(
                rule_id="AG-LINK-001",
                code="link_missing",
                severity=LintSeverity.ERROR,
                path=doc.rel_path,
                message=f"Relative link '{link.target_path}' does not match any bundled file",
                span=link.span,
                family=family,
            )
        )
        return 0
    target_doc = by_path.get(resolved)
    _check_anchor(doc.rel_path, link, target_doc, family, out)
    if (
        entry_path is not None
        and doc.rel_path == entry_path
        and target_doc is not None
        and resolved != entry_path
    ):
        return _check_nested_hop(target_doc, entry_path, by_path, family, out)
    return 0


def _check_doc_links(
    doc: DocIndex,
    by_path: Mapping[str, DocIndex],
    known_files: frozenset[str],
    entry_path: str | None,
    family: LintTargetFamily,
    out: list[LintFinding],
) -> int:
    max_depth = 0
    for link in doc.links:
        if link.is_external or (not link.target_path and link.anchor is None):
            continue
        hop = _evaluate_single_link(doc, link, by_path, known_files, entry_path, family, out)
        max_depth = max(max_depth, hop)
    return max_depth


__all__ = ["LinkGraph"]
