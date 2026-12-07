from __future__ import annotations

import json
from collections.abc import Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread

import pytest
from expression import Some
from google.protobuf.json_format import MessageToJson
from hypothesis import given, strategies as st
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest
from rpds import HashTrieMap

from artagon_eval_core.domain.primitives import CampaignId, HmacKeyId, static_redacted_literal
from artagon_eval_core.domain.trace_models import FourLayerTrialTrace, HookEventRecord, TrialRecord
from artagon_eval_core.ports.custody import FakeHmacCustodyPort
from artagon_eval_core.runtime.redact import SecretVault
from artagon_eval_core.store.holdout_hash import ExportRefused, ExportText
from artagon_eval_core.store.otlp_export import encode_otlp, export_otlp
from artagon_eval_core.store.otlp_transport import send_otlp


def _trace(split: str, payload_text: str = "holdout-payload-canary") -> FourLayerTrialTrace:
    """Construct a trace directly to isolate exporter behavior from model parsing."""
    trial = TrialRecord(
        trial_id="trial-1",
        campaign_id="campaign-1",
        arm_id="arm-1",
        task_id="task-1",
        harness="claude",
        split=Some(split),
        auth_mode="subscription",
        execution_mode="headless",
        status="completed",
        started_wall_ns=100,
        ended_wall_ns=200,
        duration_ms=0.0001,
    )
    hook = HookEventRecord(
        trial_id="trial-1",
        campaign_id="campaign-1",
        arm_id="arm-1",
        task_id="task-1",
        harness="claude",
        event_index=0,
        event_name="holdout-event-canary",
        recv_wall_ns=150,
        recv_mono_ns=50,
        payload=HashTrieMap(
            {
                "outer": HashTrieMap(
                    {
                        "nested": SecretVault().scrub(payload_text),
                    }
                )
            }
        ),
    )
    return FourLayerTrialTrace(
        trial=trial,
        hook_events=(hook,),
        final_output_text=Some(static_redacted_literal("holdout-output-canary")),
    )


def _bytes_result(result: object) -> bytes:
    assert result.is_ok(), f"expected Ok, received {result!r}"
    assert isinstance(result.ok, bytes)
    return result.ok


def _protobuf_hook_payloads(body: bytes) -> list[str]:
    request = ExportTraceServiceRequest()
    request.ParseFromString(body)
    return [
        attribute.value.string_value
        for resource in request.resource_spans
        for scope in resource.scope_spans
        for span in scope.spans
        if not span.parent_span_id
        for event in span.events
        for attribute in event.attributes
        if attribute.key == "hook.payload"
    ]


def _json_hook_payloads(body: bytes) -> list[str]:
    document = json.loads(body)
    return [
        attribute["value"]["stringValue"]
        for resource in document["resourceSpans"]
        for scope in resource["scopeSpans"]
        for span in scope["spans"]
        if not span.get("parentSpanId")
        for event in span.get("events", [])
        for attribute in event.get("attributes", [])
        if attribute["key"] == "hook.payload"
    ]


@pytest.mark.parametrize("content_type", ["application/json", "application/x-protobuf"])
def test_test_split_requires_holdout_hashing(content_type: str) -> None:
    result = encode_otlp((_trace("test"),), content_type=content_type)

    assert result.is_error()
    assert result.error.reason_code == "holdout_split_contaminated"


@pytest.mark.parametrize("content_type", ["application/json", "application/x-protobuf"])
def test_train_hook_event_is_attached_to_root_span(content_type: str) -> None:
    body = _bytes_result(encode_otlp((_trace("train"),), content_type=content_type))

    if content_type == "application/json":
        payloads = _json_hook_payloads(body)
    else:
        payloads = _protobuf_hook_payloads(body)

    assert len(payloads) == 1
    assert "holdout-payload-canary" in payloads[0]


def test_json_uses_hex_trace_and_span_ids() -> None:
    body = _bytes_result(encode_otlp((_trace("train"),)))
    document = json.loads(body)
    spans = [
        span
        for resource in document["resourceSpans"]
        for scope in resource["scopeSpans"]
        for span in scope["spans"]
    ]

    assert spans
    for span in spans:
        assert len(bytes.fromhex(span["traceId"])) == 16
        assert len(bytes.fromhex(span["spanId"])) == 8
        if span.get("parentSpanId"):
            assert len(bytes.fromhex(span["parentSpanId"])) == 8


def test_protobuf_is_an_export_trace_service_request() -> None:
    body = _bytes_result(encode_otlp((_trace("train"),), content_type="application/x-protobuf"))
    request = ExportTraceServiceRequest()
    request.ParseFromString(body)
    spans = [
        span
        for resource in request.resource_spans
        for scope in resource.scope_spans
        for span in scope.spans
    ]

    assert spans
    assert all(len(span.trace_id) == 16 for span in spans)
    assert all(len(span.span_id) == 8 for span in spans)
    assert len(_protobuf_hook_payloads(body)) == 1


@pytest.mark.parametrize("content_type", ["application/json", "application/x-protobuf"])
def test_holdout_hashing_covers_output_hook_payload_and_event_metadata(
    content_type: str,
) -> None:
    custody = FakeHmacCustodyPort()
    minted = custody.mint_campaign_key(CampaignId("campaign-1"))
    assert minted.is_ok()
    body = _bytes_result(
        encode_otlp(
            (_trace("test"),),
            content_type=content_type,
            hash_holdout_payloads=True,
            custody=custody,
            key_id=minted.ok,
        )
    )

    if content_type == "application/json":
        inspected = body.decode("utf-8")
        payloads = _json_hook_payloads(body)
    else:
        request = ExportTraceServiceRequest()
        request.ParseFromString(body)
        inspected = MessageToJson(request)
        payloads = _protobuf_hook_payloads(body)

    assert len(payloads) == 1
    assert payloads[0].startswith("hmac-sha256:")
    assert "holdout-payload-canary" not in inspected
    assert "holdout-output-canary" not in inspected
    assert "holdout-event-canary" not in inspected


@pytest.mark.property
@given(
    suffix=st.text(
        alphabet=st.characters(
            whitelist_categories=("Ll", "Lu", "Nd"),
            min_codepoint=48,
            max_codepoint=122,
        ),
        min_size=1,
        max_size=30,
    )
)
def test_arbitrary_nested_holdout_text_does_not_escape(suffix: str) -> None:
    custody = FakeHmacCustodyPort()
    minted = custody.mint_campaign_key(CampaignId("campaign-1"))
    assert minted.is_ok()
    canary = "nested-secret-canary-" + suffix
    body = _bytes_result(
        encode_otlp(
            (_trace("test", canary),),
            hash_holdout_payloads=True,
            custody=custody,
            key_id=minted.ok,
        )
    )

    assert canary not in body.decode("utf-8")
    payloads = _json_hook_payloads(body)
    assert len(payloads) == 1
    assert payloads[0].startswith("hmac-sha256:")


def test_holdout_hashing_uses_custody_port() -> None:
    custody = FakeHmacCustodyPort()
    minted = custody.mint_campaign_key(CampaignId("campaign-1"))
    assert minted.is_ok()

    body = _bytes_result(
        encode_otlp(
            (_trace("test"),),
            hash_holdout_payloads=True,
            custody=custody,
            key_id=minted.ok,
        )
    )
    payloads = _json_hook_payloads(body)

    assert len(payloads) == 1
    assert payloads[0].startswith("hmac-sha256:")
    assert "holdout-payload-canary" not in body.decode("utf-8")


def test_custody_failure_is_propagated() -> None:
    custody = FakeHmacCustodyPort()

    result = encode_otlp(
        (_trace("test"),),
        hash_holdout_payloads=True,
        custody=custody,
        key_id=HmacKeyId("unknown-key"),
    )

    assert result.is_error()
    assert result.error.reason_code == "unknown_key"


@pytest.mark.parametrize(
    ("custody", "key_id"),
    [
        (None, None),
        (FakeHmacCustodyPort(), None),
        (None, HmacKeyId("campaign-1")),
    ],
)
def test_partial_custody_configuration_fails_closed(
    custody: FakeHmacCustodyPort | None,
    key_id: HmacKeyId | None,
) -> None:
    result = encode_otlp(
        (_trace("test"),),
        hash_holdout_payloads=True,
        custody=custody,
        key_id=key_id,
    )

    assert result.is_error()
    assert result.error.reason_code == "unsafe_trace_export"


def test_export_text_refuses_unkeyed_holdout_digest_directly() -> None:
    with pytest.raises(ExportRefused) as exc_info:
        _ = ExportText(SecretVault(), True, None, None).render("yes")

    assert exc_info.value.error.reason_code == "unsafe_trace_export"


@contextmanager
def _http_server(
    *,
    redirect: bool = False,
    headers: list[dict[str, str]] | None = None,
) -> Iterator[tuple[str, list[tuple[str, str | None, bytes]]]]:
    received: list[tuple[str, str | None, bytes]] = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", "0"))
            body = self.rfile.read(length)
            received.append((self.path, self.headers.get("Authorization"), body))
            if headers is not None:
                headers.append({name.lower(): value for name, value in self.headers.items()})
            if redirect and self.path == "/source":
                self.send_response(307)
                self.send_header("Location", "/target")
            else:
                self.send_response(200)
            self.end_headers()

        def log_message(self, format: str, *args: object) -> None:
            return None

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        host, port = server.server_address
        yield f"http://{host}:{port}", received
    finally:
        server.shutdown()
        thread.join(timeout=5)
        server.server_close()
        assert not thread.is_alive()


def test_loopback_export_posts_encoded_body() -> None:
    with _http_server() as (base, received):
        result = export_otlp((_trace("train"),), base + "/v1/traces")

    assert result.is_ok()
    assert len(received) == 1
    assert received[0][0] == "/v1/traces"
    assert json.loads(received[0][2])["resourceSpans"]


def test_remote_export_is_rejected_by_default() -> None:
    result = export_otlp((_trace("train"),), "http://203.0.113.1:4318/v1/traces")

    assert result.is_error()


def test_redirect_is_not_followed_and_bearer_is_not_forwarded() -> None:
    with _http_server(redirect=True) as (base, received):
        result = export_otlp(
            (_trace("train"),),
            base + "/source",
            bearer_token="test-bearer-canary",  # noqa: S106 - public test fixture
        )

    assert result.is_error()
    assert [(path, authorization) for path, authorization, _ in received] == [
        ("/source", "Bearer test-bearer-canary")
    ]
    assert "test-bearer-canary" not in str(result.error)


# --- R2-F08: `send_otlp(extra_headers=...)` cross-lane signature ---

_HEADER_CANARY = "hdr-value-canary-7731"


def test_send_otlp_forwards_validated_extra_headers_beside_its_own() -> None:
    seen: list[dict[str, str]] = []
    with _http_server(headers=seen) as (base, received):
        result = send_otlp(
            base + "/v1/traces",
            b"{}",
            "application/json",
            allow_remote_export=False,
            bearer_token="test-bearer-canary",  # noqa: S106 - public test fixture
            extra_headers={"X-Scope-OrgID": _HEADER_CANARY, "x-trace-lane": "fable"},
        )

    assert result.is_ok()
    assert len(received) == 1
    assert seen[0]["x-scope-orgid"] == _HEADER_CANARY
    assert seen[0]["x-trace-lane"] == "fable"
    assert seen[0]["content-type"] == "application/json"
    assert seen[0]["authorization"] == "Bearer test-bearer-canary"


@pytest.mark.parametrize("extra_headers", [None, {}])
def test_send_otlp_without_extra_headers_keeps_the_old_behavior(
    extra_headers: dict[str, str] | None,
) -> None:
    with _http_server() as (base, received):
        result = send_otlp(
            base + "/v1/traces",
            b"{}",
            "application/json",
            allow_remote_export=False,
            bearer_token=None,
            extra_headers=extra_headers,
        )

    assert result.is_ok()
    assert [(path, authorization) for path, authorization, _ in received] == [("/v1/traces", None)]


@pytest.mark.parametrize(
    "extra_headers",
    [
        {"Authorization": _HEADER_CANARY},
        {"authorization": _HEADER_CANARY},
        {"Proxy-Authorization": _HEADER_CANARY},
        {"Content-Type": _HEADER_CANARY},
        {"content-length": _HEADER_CANARY},
        {"Host": _HEADER_CANARY},
        {"Transfer-Encoding": _HEADER_CANARY},
        {"X-Dup": _HEADER_CANARY, "x-dup": _HEADER_CANARY},
        {"": _HEADER_CANARY},
        {"Bad Name": _HEADER_CANARY},
        {"X-Colon:": _HEADER_CANARY},
        {"X-Inject": _HEADER_CANARY + "\r\nX-Evil: 1"},
        {"X-Nul": _HEADER_CANARY + "\x00"},
        {"X-Wide": _HEADER_CANARY + chr(0xE9)},
    ],
    ids=[
        "authorization",
        "authorization-lower",
        "proxy-authorization",
        "content-type",
        "content-length",
        "host",
        "transfer-encoding",
        "duplicate-by-case",
        "empty-name",
        "space-in-name",
        "colon-in-name",
        "crlf-in-value",
        "nul-in-value",
        "non-ascii-value",
    ],
)
def test_send_otlp_rejects_a_reserved_duplicate_or_malformed_header_before_any_io(
    extra_headers: dict[str, str],
) -> None:
    with _http_server() as (base, received):
        result = send_otlp(
            base + "/v1/traces",
            b"{}",
            "application/json",
            allow_remote_export=False,
            bearer_token=None,
            extra_headers=extra_headers,
        )

    assert result.is_error()
    assert result.error.reason_code == "otlp_header_rejected"
    assert int(result.error.exit_code) == 5
    assert received == []
    assert _HEADER_CANARY not in str(result.error) + repr(result.error)
