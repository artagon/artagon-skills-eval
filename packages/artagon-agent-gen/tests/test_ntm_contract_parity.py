"""NTM persona contract parity tests against pinned upstream behavioral vectors [FABLE-9]."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, cast

import pytest

from artagon_agent_gen.shims.constants import NTM_MAX_PART_BYTES, NTM_PROTOCOL_LINT_RE

TESTS_DIR = Path(__file__).resolve().parent
NTM_VECTORS_PATH = TESTS_DIR / "fixtures" / "upstream" / "ntm_personas_vectors.json"


def _load_ntm_vectors() -> dict[str, Any]:
    assert NTM_VECTORS_PATH.is_file(), f"Missing pinned NTM vectors: {NTM_VECTORS_PATH}"
    return cast("dict[str, Any]", json.loads(NTM_VECTORS_PATH.read_text(encoding="utf-8")))


def test_ntm_contract_constants_match_pinned_upstream_vectors() -> None:
    vectors = _load_ntm_vectors()
    assert vectors["schema_version"] == "ntm-personas-vectors/v1"
    assert NTM_MAX_PART_BYTES == 4096
    assert int(vectors["max_part_bytes"]) == NTM_MAX_PART_BYTES
    upstream_lint_re = re.compile(
        str(vectors["protocol_lint_pattern"]),
        int(vectors["protocol_lint_flags"]),
    )
    assert upstream_lint_re.pattern == NTM_PROTOCOL_LINT_RE.pattern
    assert upstream_lint_re.flags == NTM_PROTOCOL_LINT_RE.flags


@pytest.mark.parametrize(
    ("sample", "should_match"),
    [
        pytest.param("Review Python code for correctness.", False, id="clean-persona"),
        pytest.param("Call fetch_inbox after starting.", True, id="fetch-inbox"),
        pytest.param("Use macro_start_session first.", True, id="macro-start"),
        pytest.param("Always reply with ACK immediately.", True, id="ack-word"),
        pytest.param("Check your inbox frequently.", True, id="inbox-word"),
        pytest.param("Emit ntm-swarm-event when ready.", True, id="swarm-event"),
        pytest.param("Use Agent Mail for coordination.", True, id="agent-mail"),
        pytest.param("Track package lockfiles cleanly.", False, id="substring-ack-not-word"),
    ],
)
def test_ntm_protocol_lint_behavior_parity(sample: str, should_match: bool) -> None:
    vectors = _load_ntm_vectors()
    upstream_lint_re = re.compile(
        str(vectors["protocol_lint_pattern"]),
        int(vectors["protocol_lint_flags"]),
    )
    local_hit = NTM_PROTOCOL_LINT_RE.search(sample) is not None
    upstream_hit = upstream_lint_re.search(sample) is not None
    assert local_hit is should_match
    assert local_hit is upstream_hit
    for item in cast("list[dict[str, Any]]", vectors["protocol_lint_vectors"]):
        text = str(item["text"])
        expected = bool(item["matches"])
        assert (NTM_PROTOCOL_LINT_RE.search(text) is not None) is expected
