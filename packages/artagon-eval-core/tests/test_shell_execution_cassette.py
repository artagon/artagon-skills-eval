"""Cassette replay, OTLP sink, subprocess, workspace, materializer, and trial-executor contracts."""

from __future__ import annotations

import json
import os
import re
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time
import tomllib
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping
from ipaddress import IPv4Address
from pathlib import Path
from typing import Final, Literal

import pytest
from expression import Error, Ok, Some
from hypothesis import given, strategies as st
from rpds import HashTrieMap

from artagon_eval_core.domain.auth import SubscriptionAuth
from artagon_eval_core.domain.errors import EvalError, EvalResult, MultiplexerError
from artagon_eval_core.domain.planner_models import (
    PinnedBinaryIdentity,
    PlannedMcpServer,
    TrialPlan,
)
from artagon_eval_core.domain.primitives import (
    parse_arm_id,
    parse_campaign_id,
    parse_task_id,
    parse_trial_id,
)
from artagon_eval_core.domain.types import JsonValue
from artagon_eval_core.ports.effects import (
    KeyringProjectionLease,
    KeyringProjectionSpec,
    SubprocessRequest,
)
from artagon_eval_core.ports.fakes import FakeClockPort, FakeKeyringPort, FakeSecretScrubberPort
from artagon_eval_core.runtime.latch import CampaignAbortLatch
from artagon_eval_core.runtime.redact import SecretVault
from artagon_eval_core.shell.cassette import CassetteRecorder, CassetteSession
from artagon_eval_core.shell.cassette_io import (
    Cassette,
    CassetteResponse,
    MatchContext,
    dump_cassette,
    freeze_json,
    hash_request,
    load_cassette,
    parse_cassette,
    parse_json_text,
    save_cassette,
    thaw_json,
)
from artagon_eval_core.shell.custody_fs import PosixFilesystemPort, tamper
from artagon_eval_core.shell.materializer import MaterializerDeps
from artagon_eval_core.shell.materializer_auth import AuthProbe
from artagon_eval_core.shell.materializer_config import (
    render_mcp_config,
    write_confined,
)
from artagon_eval_core.shell.otlp_sink import OtlpSink, OtlpSinkLimits, start_otlp_sink
from artagon_eval_core.shell.signal_abort import ABORT_SIGNALS, abort_on_signal
from artagon_eval_core.shell.trial_executor import (
    TrialDeps,
    TrialIdentity,
    TrialSession,
    TrialSpec,
    execute_trial,
    open_trial,
)
from artagon_eval_core.shell.trial_subprocess import PosixSubprocessPort, SystemClockPort
from artagon_eval_core.shell.workspace import (
    create_trial_layout,
    diff_snapshots,
    eval_base_candidates,
    remove_trial_layout,
    resolve_eval_base_dir,
    snapshot_workspace,
    stage_fixture,
)

_TOKEN: Final[str] = "dummy-token-value-123456"  # noqa: S105 - obvious dummy, not a secret
_HEX64: Final[re.Pattern[str]] = re.compile(r"[0-9a-f]{64}")
_WS_A: Final[str] = "/tmp/ws-a"  # noqa: S108 - literal path string, never created
_WS_B: Final[str] = "/tmp/ws-b"  # noqa: S108 - literal path string, never created
_SPAN_PAYLOAD: Final[bytes] = json.dumps(
    {
        "resourceSpans": [
            {
                "resource": {"attributes": []},
                "scopeSpans": [
                    {
                        "scope": {"name": "s"},
                        "spans": [
                            {"traceId": "t", "spanId": "a", "name": "chat"},
                            {"traceId": "t", "spanId": "b", "name": "tool"},
                        ],
                    }
                ],
            }
        ]
    }
).encode("utf-8")
_OK_BODY: Final[bytes] = b'{"partialSuccess":{}}'

_SCALARS = st.none() | st.booleans() | st.integers(-(10**6), 10**6) | st.text(max_size=12)


def _json_tree() -> st.SearchStrategy[JsonValue]:
    return st.recursive(
        _SCALARS,
        lambda children: (
            st.lists(children, max_size=3).map(tuple)
            | st.dictionaries(st.text(min_size=1, max_size=6), children, max_size=3).map(
                HashTrieMap
            )
        ),
        max_leaves=8,
    )


_ARGS = st.dictionaries(st.text(min_size=1, max_size=6), _json_tree(), max_size=3).map(HashTrieMap)
_SUFFIX = st.from_regex(r"[a-z]{1,8}(/[a-z]{1,8}){0,2}", fullmatch=True)
_FILES = st.dictionaries(
    st.from_regex(r"[a-z]{1,6}\.txt", fullmatch=True), st.binary(max_size=16), max_size=4
)


def _ok[T](result: EvalResult[T]) -> T:
    assert result.is_ok(), result
    return result.ok


def _err[T](result: EvalResult[T]) -> EvalError:
    assert result.is_error(), result
    return result.error


def _real(path: Path) -> Path:
    return Path(os.path.realpath(path))


def _reversed_keys(node: JsonValue) -> JsonValue:
    """Rebuild every object with its keys inserted in reverse order."""
    if isinstance(node, HashTrieMap):
        pairs = [(key, _reversed_keys(node[key])) for key in node]
        return HashTrieMap(dict(reversed(pairs)))
    if isinstance(node, tuple):
        return tuple(_reversed_keys(item) for item in node)
    return node


def _call(name: str, args: HashTrieMap[str, JsonValue]) -> HashTrieMap[str, JsonValue]:
    return HashTrieMap({"name": name, "arguments": args})


def _recorded_cassette() -> Cassette:
    recorder = CassetteRecorder("srv")
    params = _call("read_file", HashTrieMap({"path": "/x"}))
    observed = recorder.observe(
        "tools/call", params, CassetteResponse(result=HashTrieMap({"v": 1}))
    )
    assert observed.is_ok()
    return _ok(recorder.build())


def _doc(
    *,
    interactions: list[dict[str, object]] | None = None,
    protocol_version: str | None = None,
    extra: dict[str, object] | None = None,
) -> str:
    body: dict[str, object] = {
        "schema_version": "harness-eval-cassette/v1",
        "server_name": "srv",
        "tools": [
            {"name": "read_file", "description": "Read a file.", "inputSchema": {"type": "object"}}
        ],
        "interactions": interactions or [],
    }
    if protocol_version is not None:
        body["protocol_version"] = protocol_version
    if extra:
        body.update(extra)
    return json.dumps(body)


def _session(
    cassette: Cassette, policy: Literal["error", "jsonrpc_error"] = "error"
) -> CassetteSession:
    return CassetteSession(
        cassette,
        trial_id=parse_trial_id("t1"),
        scrubber=FakeSecretScrubberPort(),
        clock=FakeClockPort(5),
        miss_policy=policy,
    )


# ---------------------------------------------------------------------------
# Property tests: cassette hashing, replay, misses, and normalization
# ---------------------------------------------------------------------------


@pytest.mark.property
@given(args=_ARGS)
def test_request_hash_is_deterministic_and_key_order_independent(
    args: HashTrieMap[str, JsonValue],
) -> None:
    params = _call("read_file", args)
    first = hash_request("tools/call", params, MatchContext())
    second = hash_request("tools/call", params, MatchContext())
    reordered = hash_request("tools/call", _reversed_keys(params), MatchContext())
    assert first.is_ok()
    assert second.is_ok()
    assert reordered.is_ok()
    assert first.ok == second.ok == reordered.ok
    assert _HEX64.fullmatch(first.ok.exact) is not None
    assert _HEX64.fullmatch(first.ok.normalized) is not None
    assert first.ok.exact == first.ok.normalized


@pytest.mark.property
@given(args=_ARGS)
def test_recorded_exchange_round_trips_and_serves_exact_hit(
    args: HashTrieMap[str, JsonValue],
) -> None:
    params = _call("read_file", args)
    recorder = CassetteRecorder("srv")
    observed = recorder.observe(
        "tools/call", params, CassetteResponse(result=HashTrieMap({"v": 1}))
    )
    assert observed.is_ok()
    cassette = _ok(recorder.build())
    parsed = _ok(parse_cassette(dump_cassette(cassette)))
    assert parsed == cassette
    reply = _ok(_session(parsed).handle("tools/call", params))
    assert reply.tier == "exact"
    assert reply.result == HashTrieMap({"v": 1})
    assert reply.record.cassette_miss is False
    assert reply.record.match_tier == "exact"


@pytest.mark.property
@given(name=st.text(min_size=1, max_size=8).filter(lambda n: n != "read_file"), args=_ARGS)
def test_unrecorded_tool_call_is_fail_closed_miss(
    name: str, args: HashTrieMap[str, JsonValue]
) -> None:
    params = _call(name, args)
    strict = _session(_recorded_cassette())
    error = _err(strict.handle("tools/call", params))
    assert int(error.exit_code) == 6
    assert error.reason_code == "cassette_miss"
    assert strict.miss_count == 1
    assert strict.records[-1].cassette_miss is True
    lenient = _session(_recorded_cassette(), policy="jsonrpc_error")
    reply = _ok(lenient.handle("tools/call", params))
    assert reply.tier == "miss"
    assert reply.error is not None
    assert lenient.records[-1].cassette_miss is True


@pytest.mark.property
@given(suffix=_SUFFIX)
def test_workspace_prefix_is_normalized_away(suffix: str) -> None:
    params_a = _call("write_file", HashTrieMap({"path": f"{_WS_A}/{suffix}"}))
    params_b = _call("write_file", HashTrieMap({"path": f"{_WS_B}/{suffix}"}))
    hash_a = _ok(hash_request("tools/call", params_a, MatchContext(workspace_paths=(_WS_A,))))
    hash_b = _ok(hash_request("tools/call", params_b, MatchContext(workspace_paths=(_WS_B,))))
    assert hash_a.normalized == hash_b.normalized
    assert hash_a.exact != hash_b.exact


@pytest.mark.property
@given(args=_ARGS, first=st.text(max_size=8), second=st.text(max_size=8))
def test_volatile_argument_does_not_change_normalized_hash(
    args: HashTrieMap[str, JsonValue], first: str, second: str
) -> None:
    key = "ts_volatile"
    context = MatchContext(volatile_args=frozenset({key}))
    stripped = HashTrieMap({k: v for k, v in args.items() if k != key})
    base = _ok(hash_request("tools/call", _call("t", stripped), context))
    with_first = _ok(
        hash_request(
            "tools/call", _call("t", HashTrieMap({**dict(args.items()), key: first})), context
        )
    )
    with_second = _ok(
        hash_request(
            "tools/call", _call("t", HashTrieMap({**dict(args.items()), key: second})), context
        )
    )
    assert with_first.normalized == base.normalized
    assert with_second.normalized == base.normalized


# ---------------------------------------------------------------------------
# Property test: workspace snapshot diff
# ---------------------------------------------------------------------------


def _write_tree(root: Path, files: Mapping[str, bytes]) -> None:
    for name, data in files.items():
        _ = (root / name).write_bytes(data)


def _expected_kinds(before: Mapping[str, bytes], after: Mapping[str, bytes]) -> dict[str, str]:
    kinds: dict[str, str] = {}
    for name in set(before) | set(after):
        old, new = before.get(name), after.get(name)
        if old is None and new is not None:
            kinds[name] = "added"
        elif old is not None and new is None:
            kinds[name] = "deleted"
        elif old is not None and new is not None and old != new:
            kinds[name] = "modified"
    return kinds


@pytest.mark.property
@given(before=_FILES, after=_FILES)
def test_diff_snapshots_reports_exact_changes_sorted(
    before: dict[str, bytes], after: dict[str, bytes]
) -> None:
    fs = PosixFilesystemPort()
    with tempfile.TemporaryDirectory() as tmp_before, tempfile.TemporaryDirectory() as tmp_after:
        dir_before, dir_after = _real(Path(tmp_before)), _real(Path(tmp_after))
        _write_tree(dir_before, before)
        _write_tree(dir_after, after)
        snap_before = _ok(snapshot_workspace(fs, dir_before))
        snap_after = _ok(snapshot_workspace(fs, dir_after))
    records = diff_snapshots(parse_trial_id("diff-1"), snap_before, snap_after)
    expected = _expected_kinds(before, after)
    got = {record.rel_path: record.change_kind for record in records}
    assert got == expected
    assert [record.rel_path for record in records] == sorted(expected)


# ---------------------------------------------------------------------------
# Example tests: cassette tiers, FIFO queues, and file I/O
# ---------------------------------------------------------------------------


def test_builtin_methods_answer_without_consuming_interactions() -> None:
    cassette = _ok(parse_cassette(_doc(protocol_version="2025-03-26")))
    session = _session(cassette)
    for method in ("ping", "tools/list", "resources/list", "prompts/list"):
        assert _ok(session.handle(method)).tier == "protocol"
    tools = _ok(session.handle("tools/list")).result
    assert tools["tools"][0]["name"] == "read_file"
    assert session.miss_count == 0


def test_initialize_echoes_supported_version_and_falls_back_otherwise() -> None:
    session = _session(_ok(parse_cassette(_doc(protocol_version="2025-03-26"))))
    echoed = _ok(session.handle("initialize", HashTrieMap({"protocolVersion": "2025-06-18"})))
    assert echoed.tier == "protocol"
    assert echoed.result["protocolVersion"] == "2025-06-18"
    fallback = _ok(session.handle("initialize", HashTrieMap({"protocolVersion": "1999-01-01"})))
    assert fallback.result["protocolVersion"] == "2025-03-26"


def test_fifo_queue_then_match_keys_then_default_then_miss() -> None:
    params = _call("read_file", HashTrieMap({"path": "/x"}))
    exact = _ok(hash_request("tools/call", params, MatchContext())).exact
    queued: dict[str, object] = {
        "method": "tools/call",
        "tool_name": "read_file",
        "exact_jcs_sha256": exact,
        "responses": [{"result": {"n": 1}}, {"result": {"n": 2}}],
    }
    keyed: dict[str, object] = {
        "method": "tools/call",
        "tool_name": "read_file",
        "match_keys": {"path": "/x"},
        "responses": [{"result": {"n": 3}}],
    }
    fallback: dict[str, object] = {
        "method": "tools/call",
        "tool_name": "read_file",
        "default_response": {"result": {"n": 4}},
    }
    session = _session(_ok(parse_cassette(_doc(interactions=[queued, keyed, fallback]))))
    first = _ok(session.handle("tools/call", params))
    second = _ok(session.handle("tools/call", params))
    third = _ok(session.handle("tools/call", params))
    fourth = _ok(session.handle("tools/call", params))
    assert (first.tier, first.result["n"]) == ("exact", 1)
    assert (second.tier, second.result["n"]) == ("exact", 2)
    assert (third.tier, third.result["n"]) == ("match_keys", 3)
    assert (fourth.tier, fourth.result["n"]) == ("default_response", 4)
    # A default response is not consumed: it serves every later matching call.
    assert _ok(session.handle("tools/call", params)).tier == "default_response"
    # Without a default, the same drained queues fail closed as a miss.
    bare = _session(_ok(parse_cassette(_doc(interactions=[queued, keyed]))))
    for _ in range(3):
        _ = bare.handle("tools/call", params)
    assert _err(bare.handle("tools/call", params)).reason_code == "cassette_miss"


def test_error_response_is_returned_as_rpc_error() -> None:
    params = _call("read_file", HashTrieMap({"path": "/x"}))
    exact = _ok(hash_request("tools/call", params, MatchContext())).exact
    doc = _doc(
        interactions=[
            {
                "method": "tools/call",
                "tool_name": "read_file",
                "exact_jcs_sha256": exact,
                "responses": [{"error": {"code": -32000, "message": "boom"}}],
            }
        ]
    )
    session = _session(_ok(parse_cassette(doc)))
    reply = _ok(session.handle("tools/call", params))
    assert reply.error is not None
    assert reply.error.code == -32000
    assert reply.result is None


def test_records_are_sequenced_and_marked_redacted() -> None:
    session = _session(_recorded_cassette())
    _ = session.handle("ping")
    _ = session.handle("tools/call", _call("read_file", HashTrieMap({"path": "/x"})))
    records = session.records
    assert [record.seq for record in records] == [0, 1]
    assert all(record.server_name == "srv" for record in records)
    assert all(record.redaction_applied is True for record in records)


@pytest.mark.parametrize(
    "text",
    ["{not json", _doc(extra={"bogus": 1})],
    ids=["malformed", "unknown_key"],
)
def test_invalid_cassette_text_is_fail_closed(text: str) -> None:
    error = _err(parse_cassette(text))
    assert int(error.exit_code) == 6
    assert error.reason_code == "invalid_cassette"


def test_save_then_load_round_trips_with_mode_0600(tmp_path: Path) -> None:
    root = _real(tmp_path)
    fs = PosixFilesystemPort()
    cassette = _ok(parse_cassette(_doc()))
    path = root / "cassette.json"
    _ = _ok(save_cassette(fs, path, cassette))
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
    assert _ok(load_cassette(fs, path)) == cassette


def test_load_missing_cassette_is_not_found(tmp_path: Path) -> None:
    error = _err(load_cassette(PosixFilesystemPort(), _real(tmp_path) / "missing.json"))
    assert int(error.exit_code) == 6
    assert error.reason_code == "cassette_not_found"


def test_load_through_symlink_is_rejected(tmp_path: Path) -> None:
    root = _real(tmp_path)
    fs = PosixFilesystemPort()
    target = root / "cassette.json"
    _ = _ok(save_cassette(fs, target, _ok(parse_cassette(_doc()))))
    link = root / "link.json"
    os.symlink(target, link)
    _ = _err(load_cassette(fs, link))


# ---------------------------------------------------------------------------
# JSON helpers
# ---------------------------------------------------------------------------


def test_parse_json_text_builds_immutable_values() -> None:
    value = _ok(parse_json_text('{"a":[1,{"b":null}]}'))
    assert isinstance(value, HashTrieMap)
    assert isinstance(value["a"], tuple)
    assert value["a"][1] == HashTrieMap({"b": None})


def test_parse_json_text_rejects_malformed_text() -> None:
    error = _err(parse_json_text("{bad"))
    assert int(error.exit_code) == 2


@pytest.mark.property
@given(value=_json_tree())
def test_freeze_of_thaw_is_identity(value: JsonValue) -> None:
    assert _ok(freeze_json(thaw_json(value))) == value


# ---------------------------------------------------------------------------
# OTLP sink
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "host",
    ["0.0.0.0", "10.0.0.1", "192.168.1.5", "example.com", "::"],  # noqa: S104 - bind inputs only
)
def test_non_loopback_bind_is_refused(tmp_path: Path, host: str) -> None:
    error = _err(start_otlp_sink(trace_dir=_real(tmp_path), scrubber=SecretVault(), host=host))
    assert int(error.exit_code) == 5
    assert error.reason_code == "otlp_non_loopback_bind"


@pytest.mark.property
@given(ip=st.ip_addresses(v=4).filter(lambda addr: str(addr) != "127.0.0.1"))
def test_any_non_loopback_ipv4_bind_is_refused(ip: IPv4Address) -> None:
    with tempfile.TemporaryDirectory() as tmp:
        error = _err(
            start_otlp_sink(trace_dir=_real(Path(tmp)), scrubber=SecretVault(), host=str(ip))
        )
    assert error.reason_code == "otlp_non_loopback_bind"


def _start(trace: Path, limits: OtlpSinkLimits | None = None) -> OtlpSink:
    return _ok(
        start_otlp_sink(trace_dir=trace, scrubber=SecretVault(), host="127.0.0.1", limits=limits)
    )


def _post(url: str, body: bytes, headers: Mapping[str, str]) -> tuple[int, bytes]:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    request = urllib.request.Request(  # noqa: S310 - loopback sink under test only
        url, data=body, headers=dict(headers), method="POST"
    )
    try:
        with opener.open(request, timeout=5) as reply:
            return reply.status, reply.read()
    except urllib.error.HTTPError as error:
        return error.code, error.read()


def _auth(sink: OtlpSink) -> dict[str, str]:
    return {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {sink.bearer_token}",
    }


def test_authorized_traces_post_writes_two_private_rows(tmp_path: Path) -> None:
    trace = _real(tmp_path)
    sink = _start(trace)
    try:
        status, body = _post(sink.endpoint + "/v1/traces", _SPAN_PAYLOAD, _auth(sink))
        assert status == 200
        assert body == _OK_BODY
        spans = trace / "otel-spans.jsonl"
        lines = spans.read_text(encoding="utf-8").splitlines()
        assert len(lines) == 2
        assert all(json.loads(line)["scope_name"] == "s" for line in lines)
        assert stat.S_IMODE(os.stat(spans).st_mode) == 0o600
        assert sink.record_count == 2
    finally:
        sink.close()


def test_missing_authorization_is_rejected_and_writes_nothing(tmp_path: Path) -> None:
    trace = _real(tmp_path)
    sink = _start(trace)
    try:
        status, _ = _post(
            sink.endpoint + "/v1/traces", _SPAN_PAYLOAD, {"Content-Type": "application/json"}
        )
        assert status == 401
        assert not (trace / "otel-spans.jsonl").exists()
    finally:
        sink.close()


def test_wrong_bearer_token_is_rejected(tmp_path: Path) -> None:
    trace = _real(tmp_path)
    sink = _start(trace)
    try:
        status, _ = _post(
            sink.endpoint + "/v1/traces",
            _SPAN_PAYLOAD,
            {"Content-Type": "application/json", "Authorization": "Bearer wrong-token-000"},
        )
        assert status == 401
        assert not (trace / "otel-spans.jsonl").exists()
    finally:
        sink.close()


def test_unknown_path_is_not_found(tmp_path: Path) -> None:
    sink = _start(_real(tmp_path))
    try:
        status, _ = _post(sink.endpoint + "/v1/unknown", _SPAN_PAYLOAD, _auth(sink))
        assert status == 404
    finally:
        sink.close()


def test_invalid_json_body_is_bad_request(tmp_path: Path) -> None:
    sink = _start(_real(tmp_path))
    try:
        status, _ = _post(sink.endpoint + "/v1/traces", b"{bad", _auth(sink))
        assert status == 400
        assert sink.record_count == 0
    finally:
        sink.close()


def test_record_cap_keeps_first_row_and_counts_drop(tmp_path: Path) -> None:
    trace = _real(tmp_path)
    sink = _start(trace, OtlpSinkLimits(max_records=1))
    try:
        status, _ = _post(sink.endpoint + "/v1/traces", _SPAN_PAYLOAD, _auth(sink))
        assert status == 200
        assert len((trace / "otel-spans.jsonl").read_text(encoding="utf-8").splitlines()) == 1
        assert sink.record_count == 1
        assert sink.dropped_count == 1
    finally:
        sink.close()


def test_oversized_body_is_refused_with_413(tmp_path: Path) -> None:
    sink = _start(_real(tmp_path), OtlpSinkLimits(max_body_bytes=8))
    try:
        status, _ = _post(sink.endpoint + "/v1/traces", _SPAN_PAYLOAD, _auth(sink))
        assert status == 413
    finally:
        sink.close()


def test_repr_hides_bearer_token_and_close_is_idempotent(tmp_path: Path) -> None:
    sink = _start(_real(tmp_path))
    rendered = repr(sink)
    assert sink.bearer_token not in rendered
    sink.close()
    sink.close()


# ---------------------------------------------------------------------------
# Subprocess port and clock
# ---------------------------------------------------------------------------


def _request(argv: tuple[str, ...], timeout: float) -> SubprocessRequest:
    return SubprocessRequest(
        argv=argv,
        cwd=Path("/"),
        env=HashTrieMap({"PATH": "/usr/bin:/bin"}),
        timeout_seconds=timeout,
    )


def test_stdin_is_passed_and_stdout_captured() -> None:
    port = PosixSubprocessPort(grace_seconds=0.5)
    request = SubprocessRequest(
        argv=(sys.executable, "-c", "import sys; print(sys.stdin.read().upper())"),
        cwd=Path("/"),
        env=HashTrieMap({"PATH": "/usr/bin:/bin"}),
        timeout_seconds=20.0,
        stdin_text=Some("hello"),
    )
    result = _ok(port.run(request))
    assert result.returncode == 0
    assert result.stdout == "HELLO\n"
    assert result.timed_out is False


def test_nonzero_exit_code_and_stderr_are_preserved() -> None:
    port = PosixSubprocessPort(grace_seconds=0.5)
    code = "import sys; sys.stderr.write('boom'); sys.exit(3)"
    result = _ok(port.run(_request((sys.executable, "-c", code), 20.0)))
    assert result.returncode == 3
    assert "boom" in result.stderr


def test_timeout_kills_process_group_and_returns_124() -> None:
    port = PosixSubprocessPort(grace_seconds=0.5)
    started = time.monotonic()
    code = (
        "import subprocess, sys, time; "
        "subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)']); "
        "time.sleep(30)"
    )
    result = _ok(port.run(_request((sys.executable, "-c", code), 0.3)))
    elapsed = time.monotonic() - started
    assert result.returncode == 124
    assert result.timed_out is True
    assert elapsed < 5.0


def test_output_is_truncated_at_the_byte_cap() -> None:
    port = PosixSubprocessPort(max_output_bytes=16, grace_seconds=0.5)
    result = _ok(port.run(_request((sys.executable, "-c", "print('x' * 100)"), 20.0)))
    assert result.stdout == "x" * 16 + "\n[output truncated]\n"


def test_missing_binary_is_a_spawn_failure() -> None:
    port = PosixSubprocessPort(grace_seconds=0.5)
    error = _err(port.run(_request(("/nonexistent/definitely-missing-binary-xyz",), 5.0)))
    assert int(error.exit_code) == 8
    assert error.reason_code == "subprocess_spawn_failed"


def test_empty_argv_is_refused() -> None:
    error = _err(PosixSubprocessPort().run(_request((), 5.0)))
    assert int(error.exit_code) == 5


def test_which_resolves_present_and_reports_missing_executables() -> None:
    port = PosixSubprocessPort()
    assert _ok(port.which("sh", path_env="/bin")).name == "sh"
    error = _err(port.which("definitely-not-a-binary-xyz"))
    assert error.reason_code == "executable_missing"


def test_terminate_active_groups_is_zero_when_idle() -> None:
    assert PosixSubprocessPort().terminate_active_groups() == 0


# --- R2-F03 / R2-F04 / R2-F14: group reaping on every exit path and signal abort (exit 8) ---

_ORPHAN_PARENT: Final[str] = (
    "import subprocess, sys; "
    "child = subprocess.Popen([sys.executable, '-c', sys.argv[1]], stdout=subprocess.PIPE); "
    "child.stdout.readline(); print(child.pid)"
)
_ORPHAN: Final[str] = "import time; print('ready', flush=True); time.sleep(120)"
_STUBBORN_ORPHAN: Final[str] = "import signal; signal.signal(signal.SIGTERM, signal.SIG_IGN); "


def _gone(pid: int, seconds: float = 5.0) -> bool:
    """True when `pid` stops being a live process (a zombie awaiting its reaper counts)."""
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        try:
            probe = subprocess.run(
                ["/bin/ps", "-o", "stat=", "-p", str(pid)],
                capture_output=True,
                text=True,
                check=False,
            )
        except OSError:
            # Hermetic macOS Nix sandboxes forbid executing setuid `/bin/ps`;
            # wait for init/launchd to reap the dead child (`os.kill` -> ESRCH).
            pass
        else:
            if not probe.stdout.strip() or probe.stdout.strip().startswith("Z"):
                return True
        time.sleep(0.05)
    return False


@pytest.mark.parametrize("prefix", ["", _STUBBORN_ORPHAN], ids=["sigterm", "sigkill"])
def test_normal_exit_reaps_a_process_the_harness_left_in_its_group(prefix: str) -> None:
    """FABLE-04: a harness that exits 0 must not leave a background child running."""
    port = PosixSubprocessPort(grace_seconds=0.4)
    argv = (sys.executable, "-c", _ORPHAN_PARENT, prefix + _ORPHAN)
    started = time.monotonic()
    result = _ok(port.run(_request(argv, 20.0)))
    assert (result.returncode, result.timed_out) == (0, False)
    assert _gone(int(result.stdout)), result.stdout
    assert time.monotonic() - started < 10.0
    assert port.terminate_active_groups() == 0


def test_clean_exit_without_orphans_pays_no_grace_delay() -> None:
    port = PosixSubprocessPort(grace_seconds=30.0)
    started = time.monotonic()
    assert _ok(port.run(_request((sys.executable, "-c", "print('ok')"), 20.0))).returncode == 0
    assert time.monotonic() - started < 10.0


@pytest.mark.parametrize(
    ("code", "timeout", "expected"), [("print(1)", 20.0, 0), (_ORPHAN, 0.3, 124)]
)
def test_eperm_from_a_zombie_only_group_is_not_an_error(
    monkeypatch: pytest.MonkeyPatch, code: str, timeout: float, expected: int
) -> None:
    """R2-F04: Darwin answers `EPERM` for a group that holds only zombies."""
    denied: list[int] = []

    def killpg(_pgid: int, signum: int) -> None:
        denied.append(signum)
        raise PermissionError(1, "Operation not permitted")

    monkeypatch.setattr(os, "killpg", killpg)
    port = PosixSubprocessPort(grace_seconds=0.3)
    started = time.monotonic()
    result = _ok(port.run(_request((sys.executable, "-c", code), timeout)))
    assert result.returncode == expected
    assert signal.SIGTERM in denied
    assert time.monotonic() - started < 10.0
    assert port.terminate_active_groups() == 0


def _eventually(check: Callable[[], bool], seconds: float = 5.0) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if check():
            return True
        time.sleep(0.01)
    return check()


def _wakeup_fd() -> int:
    current = signal.set_wakeup_fd(-1)
    _ = signal.set_wakeup_fd(current)
    return current


@pytest.mark.parametrize("signum", ABORT_SIGNALS)
def test_signal_handler_only_hands_off_and_a_watcher_trips_the_latch_with_exit_8(
    signum: signal.Signals,
) -> None:
    """R2-F03: the main thread holds the non-reentrant latch lock when the signal arrives."""
    latch = CampaignAbortLatch()
    hooks: list[str] = []

    def hook() -> int:
        hooks.append(threading.current_thread().name)
        return 0

    latch.register_termination_hook(hook)
    before = ({s: signal.getsignal(s) for s in ABORT_SIGNALS}, _wakeup_fd())
    with abort_on_signal(latch):
        assert all(callable(signal.getsignal(s)) for s in ABORT_SIGNALS)
        with latch._lock:  # a handler that called `trip` would deadlock here
            os.kill(os.getpid(), signum)
            time.sleep(0.2)
            # The second signal takes the default action, so an operator can always stop.
            assert [signal.getsignal(s) for s in ABORT_SIGNALS] == [signal.SIG_DFL] * 2
        assert _eventually(lambda: latch.is_tripped)
    assert ({s: signal.getsignal(s) for s in ABORT_SIGNALS}, _wakeup_fd()) == before
    error = _err(latch.check())
    assert isinstance(error, MultiplexerError)
    assert (error.reason_code, int(error.exit_code)) == ("signal_interrupted", 8)
    assert hooks == ["campaign-signal-abort"]


def test_abort_on_signal_restores_handlers_when_no_signal_arrives() -> None:
    latch = CampaignAbortLatch()
    before = (
        {s: signal.getsignal(s) for s in ABORT_SIGNALS},
        _wakeup_fd(),
        threading.active_count(),
    )
    with abort_on_signal(latch):
        assert threading.active_count() == before[2] + 1
    after = (
        {s: signal.getsignal(s) for s in ABORT_SIGNALS},
        _wakeup_fd(),
        threading.active_count(),
    )
    assert after == before
    assert not latch.is_tripped


def test_abort_on_signal_is_a_no_op_off_the_main_thread() -> None:
    latch = CampaignAbortLatch()
    seen: list[object] = []

    def body() -> None:
        with abort_on_signal(latch):
            seen.append(signal.getsignal(signal.SIGTERM))

    before = signal.getsignal(signal.SIGTERM)
    worker = threading.Thread(target=body)
    worker.start()
    worker.join(5.0)
    assert seen == [before]
    assert not latch.is_tripped


def test_sigint_during_a_trial_stops_the_harness_group_and_ends_with_exit_8() -> None:
    port = PosixSubprocessPort(grace_seconds=0.5)
    latch = CampaignAbortLatch()
    latch.register_termination_hook(port.terminate_active_groups)
    timer = threading.Timer(0.5, os.kill, (os.getpid(), signal.SIGINT))
    started = time.monotonic()
    with abort_on_signal(latch):
        timer.start()
        try:
            result = _ok(port.run(_request((sys.executable, "-c", _ORPHAN), 60.0)))
        finally:
            timer.cancel()
    assert result.returncode == -signal.SIGTERM
    assert result.timed_out is False
    assert time.monotonic() - started < 15.0
    assert int(_err(latch.check()).exit_code) == 8
    assert port.terminate_active_groups() == 0


def test_system_clock_is_positive_and_timezone_aware() -> None:
    clock = SystemClockPort()
    assert clock.wall_ns() > 0
    assert clock.mono_ns() > 0
    assert clock.utc_now().tzinfo is not None


# ---------------------------------------------------------------------------
# Workspace layout, fixtures, snapshots
# ---------------------------------------------------------------------------


def test_eval_base_candidates_use_uid_suffix() -> None:
    assert eval_base_candidates(501)[0] == Path("/var/tmp/art-eval-501")  # noqa: S108


def test_trial_layout_is_private_and_rejects_reuse_or_traversal(tmp_path: Path) -> None:
    fs = PosixFilesystemPort()
    root = _real(tmp_path)
    base = _ok(resolve_eval_base_dir(fs, preferred=root / "base", verify_ancestors=False))
    assert stat.S_IMODE(os.stat(base).st_mode) == 0o700
    layout = _ok(create_trial_layout(fs, base, "trial-1"))
    for path in (
        layout.workspace,
        layout.home,
        layout.harness_home,
        layout.tmp,
        layout.shim_bin,
        layout.trace,
        layout.quarantine,
    ):
        assert path.is_dir()
        assert stat.S_IMODE(os.stat(path).st_mode) == 0o700
    assert int(_err(create_trial_layout(fs, base, "trial-1")).exit_code) == 5
    assert int(_err(create_trial_layout(fs, base, "../x")).exit_code) == 5


def test_stage_fixture_copies_skips_git_and_quarantines_instructions(tmp_path: Path) -> None:
    fs = PosixFilesystemPort()
    root = _real(tmp_path)
    base = _ok(resolve_eval_base_dir(fs, preferred=root / "base", verify_ancestors=False))
    layout = _ok(create_trial_layout(fs, base, "trial-1"))
    fixture = root / "fixture"
    (fixture / "src").mkdir(parents=True)
    _ = (fixture / "src" / "main.py").write_text("print(1)", encoding="utf-8")
    _ = (fixture / "CLAUDE.md").write_text("rules", encoding="utf-8")
    _ = (fixture / "AGENTS.md").write_text("rules-two", encoding="utf-8")
    (fixture / ".git").mkdir()
    _ = (fixture / ".git" / "HEAD").write_text("ref", encoding="utf-8")
    moved = _ok(stage_fixture(fixture, layout))
    assert moved == ("AGENTS.md", "CLAUDE.md")
    assert (layout.workspace / "src" / "main.py").read_text(encoding="utf-8") == "print(1)"
    assert not (layout.workspace / ".git").exists()
    assert not (layout.workspace / "CLAUDE.md").exists()
    assert (layout.quarantine / "CLAUDE.md").read_text(encoding="utf-8") == "rules"


def test_fixture_symlink_escaping_the_root_is_refused(tmp_path: Path) -> None:
    fs = PosixFilesystemPort()
    root = _real(tmp_path)
    base = _ok(resolve_eval_base_dir(fs, preferred=root / "base", verify_ancestors=False))
    layout = _ok(create_trial_layout(fs, base, "trial-2"))
    fixture = root / "fixture"
    fixture.mkdir()
    os.symlink("/etc", fixture / "escape")  # symlink target must be outside the fixture root
    error = _err(stage_fixture(fixture, layout))
    assert int(error.exit_code) == 5
    assert error.reason_code == "escaping_fixture_symlink"


def test_symlink_in_workspace_is_recorded_not_followed(tmp_path: Path) -> None:
    fs = PosixFilesystemPort()
    root = _real(tmp_path)
    base = _ok(resolve_eval_base_dir(fs, preferred=root / "base", verify_ancestors=False))
    layout = _ok(create_trial_layout(fs, base, "trial-3"))
    target = "/nonexistent/symlink-target"  # dangling target, never opened
    os.symlink(target, layout.workspace / "dangling")
    snapshot = _ok(snapshot_workspace(fs, layout.workspace))
    assert "dangling" in snapshot
    assert snapshot["dangling"][1] == len(target)


def test_remove_trial_layout_deletes_the_tree(tmp_path: Path) -> None:
    fs = PosixFilesystemPort()
    root = _real(tmp_path)
    base = _ok(resolve_eval_base_dir(fs, preferred=root / "base", verify_ancestors=False))
    layout = _ok(create_trial_layout(fs, base, "trial-4"))
    _ = _ok(remove_trial_layout(fs, layout, base))
    assert not layout.root.exists()


# ---------------------------------------------------------------------------
# Materializer configuration
# ---------------------------------------------------------------------------

_FS_SERVER = PlannedMcpServer(name="fs", transport="stdio", command=("/bin/echo", "hi"))


def test_stdio_server_renders_as_json() -> None:
    text = _ok(render_mcp_config((_FS_SERVER,)))
    assert json.loads(text) == {
        "mcpServers": {"fs": {"command": "/bin/echo", "args": ["hi"], "env": {}}}
    }


def test_stdio_server_renders_as_toml() -> None:
    text = _ok(render_mcp_config((_FS_SERVER,), as_toml=True))
    assert tomllib.loads(text) == {
        "mcp_servers": {"fs": {"command": "/bin/echo", "args": ["hi"], "env": {}}}
    }


def test_cassette_server_without_proxy_is_unplannable() -> None:
    server = PlannedMcpServer(name="cas", transport="cassette_replay")
    error = _err(render_mcp_config((server,)))
    assert int(error.exit_code) == 2
    assert error.reason_code == "mcp_server_unplannable"


def test_config_is_written_0600_inside_root_only(tmp_path: Path) -> None:
    fs = PosixFilesystemPort()
    root = _real(tmp_path) / "trial"
    root.mkdir()
    staged = _ok(write_confined(fs, root, root / "cfg" / "x.json", "{}"))
    assert stat.S_IMODE(os.stat(staged).st_mode) == 0o600
    outside = _real(tmp_path) / "elsewhere" / "x.json"
    error = _err(write_confined(fs, root, outside, "{}"))
    assert int(error.exit_code) == 5
    assert error.reason_code == "staging_outside_trial_root"


# ---------------------------------------------------------------------------
# Trial executor, end to end with a real subprocess
# ---------------------------------------------------------------------------

_COPY_ARGV: Final[tuple[str, ...]] = (
    sys.executable,
    "-c",
    "import os; open('new.txt','w').write('n'); print('token', os.environ.get('COPILOT_GITHUB_TOKEN'))",
)


def _rig(root: Path, latch: CampaignAbortLatch) -> tuple[TrialDeps, Path]:
    fs = PosixFilesystemPort()
    home = _real(root / "operator-home")
    home.mkdir()
    probe = AuthProbe(
        env={"COPILOT_GITHUB_TOKEN": _TOKEN},
        system_name="Darwin",
        operator_home=home,
        read_eval_token=lambda name: Error(tamper("no_token")),
    )
    keyring = FakeKeyringPort()
    keyring.leases[
        KeyringProjectionSpec(auth_mode="subscription", harness="copilot", require_dbus_proxy=False)
    ] = KeyringProjectionLease(projected_env=HashTrieMap())
    deps = TrialDeps(
        fs=fs,
        runner=PosixSubprocessPort(),
        clock=SystemClockPort(),
        scrubber=SecretVault(),
        keyring=keyring,
        materializer=MaterializerDeps(
            fs=fs,
            probe=probe,
            resolve_api_key=lambda ref: Error(tamper("no_key")),
        ),
        latch=latch,
    )
    base = _ok(resolve_eval_base_dir(fs, preferred=root / "base", verify_ancestors=False))
    return deps, base


def _builder(
    argv: tuple[str, ...], timeout: float, extra_env: Mapping[str, str]
) -> Callable[[TrialSession], EvalResult[TrialSpec]]:
    def build(session: TrialSession) -> EvalResult[TrialSpec]:
        layout = session.layout
        env = {"HOME": str(layout.home), "PATH": "/usr/bin:/bin", **extra_env}
        plan = TrialPlan(
            trial_id=layout.trial_id,
            harness="copilot",
            binary=PinnedBinaryIdentity(
                real_binary=sys.executable,
                sha256="a" * 64,
                size=1,
                mtime_ns=1,
                effective_pin_mode="none",
            ),
            argv=argv,
            cwd=str(layout.workspace),
            env=HashTrieMap(env),
            secret_env_keys=("COPILOT_GITHUB_TOKEN",),
            scrubbed_env_keys=(),
        )
        identity = TrialIdentity(
            parse_campaign_id("camp-1"),
            parse_arm_id("arm-a"),
            parse_task_id("task-1"),
            "copilot",
        )
        return Ok(
            TrialSpec(
                identity=identity,
                plan=plan,
                auth=SubscriptionAuth(),
                timeout_seconds=timeout,
            )
        )

    return build


def _fixture(root: Path) -> Path:
    fixture = root / "fixture"
    fixture.mkdir()
    _ = (fixture / "a.txt").write_text("alpha", encoding="utf-8")
    return fixture


def test_completed_trial_redacts_token_and_reports_new_file(tmp_path: Path) -> None:
    root = _real(tmp_path)
    latch = CampaignAbortLatch()
    deps, base = _rig(root, latch)
    session = _ok(open_trial(deps, base, "trial-1", fixture_src=_fixture(root)))
    outcome = _ok(execute_trial(deps, session, _builder(_COPY_ARGV, 30.0, {})))
    assert outcome.decision.status == "completed"
    assert any(
        record.rel_path == "new.txt" and record.change_kind == "added"
        for record in outcome.trace.file_diffs
    )
    assert _TOKEN not in outcome.trace.final_output_text.default_value("")
    log = (session.layout.trace / "subject.stdout.log").read_text(encoding="utf-8")
    assert "token" in log
    assert _TOKEN not in log
    assert "supervisor" in outcome.trace.trial.layers_present


def test_metered_billing_env_is_blocked_and_trips_latch(tmp_path: Path) -> None:
    root = _real(tmp_path)
    latch = CampaignAbortLatch()
    deps, base = _rig(root, latch)
    session = _ok(open_trial(deps, base, "trial-2", fixture_src=_fixture(root)))
    result = execute_trial(deps, session, _builder(_COPY_ARGV, 30.0, {"ANTHROPIC_API_KEY": "x"}))
    error = _err(result)
    assert int(error.exit_code) == 4
    assert latch.is_tripped is True
    assert open_trial(deps, base, "trial-9").is_error()


def test_failed_open_removes_the_layout_so_the_trial_id_can_be_retried(tmp_path: Path) -> None:
    root = _real(tmp_path)
    deps, base = _rig(root, CampaignAbortLatch())
    bad = root / "bad-fixture"
    bad.mkdir()
    os.symlink("/etc", bad / "escape")
    error = _err(open_trial(deps, base, "trial-5", fixture_src=bad))
    assert error.reason_code == "escaping_fixture_symlink"
    assert not (base / "trial-5").exists()
    retried = _ok(open_trial(deps, base, "trial-5", fixture_src=_fixture(root)))
    retried.close()
    assert (retried.layout.workspace / "a.txt").is_file()


def test_nonzero_subject_exit_is_failed(tmp_path: Path) -> None:
    root = _real(tmp_path)
    deps, base = _rig(root, CampaignAbortLatch())
    session = _ok(open_trial(deps, base, "trial-3", fixture_src=_fixture(root)))
    argv = (sys.executable, "-c", "import sys; sys.exit(3)")
    outcome = _ok(execute_trial(deps, session, _builder(argv, 30.0, {})))
    assert outcome.decision.status == "failed"


def test_subject_past_timeout_is_timeout(tmp_path: Path) -> None:
    root = _real(tmp_path)
    deps, base = _rig(root, CampaignAbortLatch())
    session = _ok(open_trial(deps, base, "trial-4", fixture_src=_fixture(root)))
    argv = (sys.executable, "-c", "import time; time.sleep(30)")
    outcome = _ok(execute_trial(deps, session, _builder(argv, 0.5, {})))
    assert outcome.decision.status == "timeout"
