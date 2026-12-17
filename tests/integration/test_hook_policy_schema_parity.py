"""Cross-language parity tests between packages/artagon-agent-gen and rust/agent-gen-hooks-rs."""

from __future__ import annotations

import re
from pathlib import Path

from artagon_agent_gen.shell.hooks.policy_ir import MAX_POLICY_IR_BYTES

REPO_ROOT = Path(__file__).resolve().parents[2]
_RUST_IR_RS = REPO_ROOT / "rust/agent-gen-hooks-rs/crates/hook-policy/src/ir.rs"
_PYTHON_SCHEMA = (
    REPO_ROOT
    / "packages/artagon-agent-gen/src/artagon_agent_gen/data/schemas/hook-policy.v1.schema.json"
)
_RUST_SCHEMA = REPO_ROOT / "rust/agent-gen-hooks-rs/schemas/hook-policy.v1.schema.json"


def test_hook_policy_schema_is_byte_identical_in_python_and_rust_trees() -> None:
    assert _PYTHON_SCHEMA.is_file()
    assert _RUST_SCHEMA.is_file()
    assert _PYTHON_SCHEMA.read_bytes() == _RUST_SCHEMA.read_bytes()


def test_max_policy_ir_bytes_matches_rust_constant() -> None:
    assert _RUST_IR_RS.is_file()
    text = _RUST_IR_RS.read_text(encoding="utf-8")
    match = re.search(r"pub const MAX_POLICY_IR_BYTES:\s*usize\s*=\s*1\s*<<\s*(\d+)\s*;", text)
    assert match is not None
    rust_limit = 1 << int(match.group(1))
    assert rust_limit == MAX_POLICY_IR_BYTES
    assert MAX_POLICY_IR_BYTES == 1 << 20
