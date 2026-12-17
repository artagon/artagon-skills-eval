"""WP6: NaN/inf/-0.0-safe unmanaged TOML verification and byte-identical idempotent syncs."""

from __future__ import annotations

import math
import tomllib

import pytest

from artagon_agent_gen.domain.config.strategy import OwnedTomlTables
from artagon_agent_gen.domain.errors import DomainError, ExitCode
from artagon_agent_gen.domain.primitives import RawMcpServerKey
from artagon_agent_gen.shell.config.toml_merge import _toml_values_equal, apply_owned_toml_tables

_STRATEGY = OwnedTomlTables(
    kind="owned_toml_tables",
    managed_tables=(RawMcpServerKey("github"),),
    max_mode=0o600,
)
_PAYLOAD: dict[str, dict[str, object]] = {
    "github": {"command": "github-mcp-server", "args": ["stdio"]},
}
_UNMANAGED = (
    b"# user header\n"
    b"ratio = nan\n"
    b"neg_ratio = -nan\n"
    b"ceiling = inf\n"
    b"floor = -inf\n"
    b"signed_zero = -0.0\n"
    b"samples = [nan, 1.5, inf, -0.0]\n"
    b"\n"
    b"[metrics]\n"
    b"threshold = nan # keep comment\n"
    b"nested = { a = nan, b = [nan, -inf] }\n"
    b"\n"
    b"[[runs]]\n"
    b"score = nan\n"
    b"\n"
    b"[mcp_servers.custom]\n"
    b'command = "keep-me"\n'
    b"weight = nan\n"
)


def test_unmanaged_nan_inf_signed_zero_survive_merge() -> None:
    merged = apply_owned_toml_tables(_UNMANAGED, _PAYLOAD, _STRATEGY)
    parsed = tomllib.loads(merged.decode("utf-8"))
    assert math.isnan(parsed["ratio"])
    assert parsed["ceiling"] == math.inf
    assert math.copysign(1.0, parsed["signed_zero"]) == -1.0
    assert math.isnan(parsed["metrics"]["nested"]["b"][0])
    assert parsed["mcp_servers"]["github"]["command"] == "github-mcp-server"
    assert math.isnan(parsed["mcp_servers"]["custom"]["weight"])


def test_two_idempotent_syncs_keep_untouched_ranges_byte_identical() -> None:
    first = apply_owned_toml_tables(_UNMANAGED, _PAYLOAD, _STRATEGY)
    second = apply_owned_toml_tables(first, _PAYLOAD, _STRATEGY)
    assert second == first
    head_end = _UNMANAGED.index(b"[mcp_servers.custom]")
    assert first[:head_end] == _UNMANAGED[:head_end]
    assert second[:head_end] == _UNMANAGED[:head_end]
    custom = b'[mcp_servers.custom]\ncommand = "keep-me"\nweight = nan\n'
    assert custom in first
    assert custom in second


@pytest.mark.parametrize(
    ("left", "right", "expected"),
    [
        (math.nan, math.nan, True),
        (math.nan, 1.0, False),
        (math.inf, math.inf, True),
        (0.0, -0.0, False),
        (-0.0, -0.0, True),
        (True, 1, False),
        (1, 1.0, False),
        (1, 1, True),
        ({"a": [math.nan]}, {"a": [math.nan]}, True),
        ({"a": 1}, {"b": 1}, False),
        ([math.nan, 1], [math.nan], False),
        ([math.nan, {"x": math.nan}], [math.nan, {"x": math.nan}], True),
        ("nan", "nan", True),
    ],
)
def test_toml_values_equal_semantics(left: object, right: object, *, expected: bool) -> None:
    assert _toml_values_equal(left, right) is expected


def test_divergent_unmanaged_still_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    import artagon_agent_gen.shell.config.toml_merge as toml_merge_mod

    real = toml_merge_mod._normalize_toml_output

    def _tamper(raw_text: str) -> str:
        return real(raw_text).replace("ceiling = inf", "ceiling = 1.0")

    monkeypatch.setattr(toml_merge_mod, "_normalize_toml_output", _tamper)
    with pytest.raises(DomainError) as exc_info:
        _ = apply_owned_toml_tables(_UNMANAGED, _PAYLOAD, _STRATEGY)
    assert exc_info.value.exit_code is ExitCode.IO_CONFIG
