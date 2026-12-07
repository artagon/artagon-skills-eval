"""Validate unique case identities and disjoint split membership before serialization."""

from __future__ import annotations

from .models import Sources
from .sources import HoldoutContaminationSourceError, SourceError


class SplitIndex:
    """One index per plugin, matching the scope of canonical task families."""

    def __init__(self) -> None:
        self._families: dict[str, str] = {}
        self._prompts: dict[tuple[str, tuple[tuple[str, str], ...]], str] = {}
        self._queries: dict[str, str] = {}

    def check(self, sources: Sources) -> None:
        ids = tuple(row.task_id for row in sources.cases)
        if len(set(ids)) != len(ids):
            msg = "Duplicate generated task ID"
            raise SourceError(msg)
        for case in sources.cases:
            _record(self._families, case.task_family, case.split)
            files = tuple(sorted((f.path, f.content_sha256) for f in case.files))
            _record(self._prompts, (" ".join(case.prompt.split()), files), case.split)
        self._check_queries(sources)

    def _check_queries(self, sources: Sources) -> None:
        queries = tuple(row.query for row in sources.triggers)
        if len(set(queries)) != len(queries):
            msg = "Duplicate trigger query"
            raise SourceError(msg)
        for row in sources.triggers:
            _record(self._queries, " ".join(row.query.split()), row.split)
            if row.task_family is not None:
                _record(self._families, row.task_family, row.split)


def _record[K](index: dict[K, str], key: K, split: str) -> None:
    if index.setdefault(key, split) != split:
        msg = "Cross-split contamination"
        raise HoldoutContaminationSourceError(msg)
