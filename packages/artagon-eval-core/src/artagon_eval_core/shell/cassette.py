"""Stdio MCP cassette replay, mock, and record with pre-redacted `McpCallRecord` evidence.

Match order: `protocol`, `exact` (RFC 8785 hash), `normalized`, `match_keys`, `default_response`,
`miss`. A miss is `Error(VerifierCassetteError)` (exit 6) unless `miss_policy="jsonrpc_error"`.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Final, Literal

from expression import NOTHING, Error, Ok, Option, Some
from rpds import HashTrieMap

from artagon_eval_core.domain.errors import EvalResult
from artagon_eval_core.domain.primitives import TrialId
from artagon_eval_core.domain.trace_models import McpCallRecord, McpMatchTier
from artagon_eval_core.domain.types import JsonValue
from artagon_eval_core.ports.effects import ClockPort, SecretScrubberPort
from artagon_eval_core.shell.cassette_io import (
    SUPPORTED_MCP_VERSIONS,
    Cassette,
    CassetteInteraction,
    CassetteResponse,
    CassetteRpcError,
    CassetteTool,
    MatchContext,
    RequestHashes,
    cassette_error,
    hash_request,
)

__all__ = ["CassetteRecorder", "CassetteReply", "CassetteSession", "MissPolicy"]

MissPolicy = Literal["error", "jsonrpc_error"]
_METHOD_NOT_FOUND: Final[int] = -32601
_EMPTY_LISTS: Final[tuple[tuple[str, str], ...]] = (
    ("resources/templates/list", "resourceTemplates"),
    ("prompts/list", "prompts"),
)

type _Object = HashTrieMap[str, JsonValue]
type _Hit = tuple[McpMatchTier, CassetteResponse]


@dataclass(frozen=True, slots=True)
class CassetteReply:
    """One served response plus the trace row that documents how it was matched."""

    tier: McpMatchTier
    result: JsonValue
    error: CassetteRpcError | None
    record: McpCallRecord


def _obj(pairs: dict[str, JsonValue]) -> _Object:
    return HashTrieMap(pairs)


def _field(params: JsonValue, key: str) -> JsonValue:
    return params.get(key) if isinstance(params, HashTrieMap) else None


def _tool_name(method: str, params: JsonValue) -> Option[str]:
    name = _field(params, "name")
    cleaned = name.strip() if method == "tools/call" and isinstance(name, str) else ""
    return Some(cleaned) if cleaned else NOTHING


def _tool_json(tool: CassetteTool) -> JsonValue:
    return _obj(
        {"name": tool.name, "description": tool.description, "inputSchema": tool.input_schema}
    )


def _protocol_result(cassette: Cassette, method: str, params: JsonValue) -> Option[JsonValue]:
    """Built-in MCP replies that never consume a recorded interaction."""
    requested = _field(params, "protocolVersion")
    version = requested if requested in SUPPORTED_MCP_VERSIONS else cassette.protocol_version
    info = _obj({"name": cassette.server_name, "version": cassette.server_version})
    resources = tuple(
        _obj({"uri": item.uri, "name": item.name, "mimeType": item.mime_type.default_value(None)})
        for item in cassette.resources
    )
    table: dict[str, JsonValue] = {
        "initialize": _obj(
            {
                "protocolVersion": version,
                "capabilities": _obj({"tools": _obj({}), "resources": _obj({})}),
                "serverInfo": info,
            }
        ),
        "server/discover": _obj({"serverInfo": info, "protocolVersions": SUPPORTED_MCP_VERSIONS}),
        "ping": _obj({}),
        "tools/list": _obj({"tools": tuple(_tool_json(tool) for tool in cassette.tools)}),
        "resources/list": _obj({"resources": resources}),
        **{name: _obj({key: ()}) for name, key in _EMPTY_LISTS},
    }
    if method.startswith("notifications/"):
        return Some(_obj({}))
    return Some(table[method]) if method in table else NOTHING


def _keys_match(interaction: CassetteInteraction, params: JsonValue, method: str) -> bool:
    arguments = _field(params, "arguments") if method == "tools/call" else params
    if not interaction.match_keys or not isinstance(arguments, HashTrieMap):
        return False
    return all(
        key in arguments and arguments[key] == expected
        for key, expected in interaction.match_keys.items()
    )


def _same_slot(interaction: CassetteInteraction, method: str, tool: Option[str]) -> bool:
    named = interaction.tool_name.map(lambda name: tool == Some(name)).default_value(True)
    return interaction.method == method and named


class CassetteSession:
    """Replay engine for one trial and one cassette; holds the FIFO cursors and trace rows."""

    def __init__(
        self,
        cassette: Cassette,
        *,
        trial_id: TrialId,
        scrubber: SecretScrubberPort,
        clock: ClockPort,
        context: MatchContext | None = None,
        miss_policy: MissPolicy = "error",
    ) -> None:
        self._cassette = cassette
        self._trial_id = trial_id
        self._scrubber = scrubber
        self._clock = clock
        self._context = context or MatchContext()
        self._miss_policy: MissPolicy = miss_policy
        self._cursors: dict[int, int] = {}
        self._records: list[McpCallRecord] = []

    @property
    def records(self) -> tuple[McpCallRecord, ...]:
        return tuple(self._records)

    @property
    def miss_count(self) -> int:
        return sum(1 for record in self._records if record.cassette_miss)

    def _pop(self, index: int, interaction: CassetteInteraction) -> Option[CassetteResponse]:
        cursor = self._cursors.get(index, 0)
        if cursor >= len(interaction.responses):
            return NOTHING
        self._cursors[index] = cursor + 1
        return Some(interaction.responses[cursor])

    def _queued(
        self, tier: McpMatchTier, slots: tuple[tuple[int, CassetteInteraction], ...]
    ) -> Option[_Hit]:
        for index, interaction in slots:
            popped = self._pop(index, interaction)
            if popped.is_some():
                return popped.map(lambda response: (tier, response))
        return NOTHING

    def _match(self, method: str, params: JsonValue, hashes: RequestHashes) -> Option[_Hit]:
        tool = _tool_name(method, params)
        slots = tuple(
            (index, item)
            for index, item in enumerate(self._cassette.interactions)
            if _same_slot(item, method, tool)
        )
        tiers: tuple[tuple[McpMatchTier, Callable[[CassetteInteraction], bool]], ...] = (
            ("exact", lambda item: item.exact_jcs_sha256 == Some(hashes.exact)),
            ("normalized", lambda item: item.normalized_jcs_sha256 == Some(hashes.normalized)),
            ("match_keys", lambda item: _keys_match(item, params, method)),
        )
        for tier, accepts in tiers:
            hit = self._queued(tier, tuple(slot for slot in slots if accepts(slot[1])))
            if hit.is_some():
                return hit
        fallbacks = (slot[1].default_response for slot in slots)
        fallback = next((item for item in fallbacks if item.is_some()), NOTHING)
        return fallback.map(lambda response: ("default_response", response))

    def _record(
        self,
        request: tuple[str, JsonValue, str | None],
        hashes: Option[RequestHashes],
        tier: McpMatchTier,
        outcome: tuple[JsonValue, CassetteRpcError | None, int],
    ) -> McpCallRecord:
        method, params, jsonrpc_id = request
        result, error, latency_ms = outcome
        summary: JsonValue = result if error is None else _obj({"error_code": error.code})
        record = McpCallRecord(
            trial_id=self._trial_id,
            server_name=self._cassette.server_name,
            seq=len(self._records),
            jsonrpc_id=Some(jsonrpc_id) if jsonrpc_id else NOTHING,
            recv_wall_ns=self._clock.wall_ns(),
            recv_mono_ns=self._clock.mono_ns(),
            duration_ms=float(latency_ms),
            method=method,
            tool_name=_tool_name(method, params),
            exact_jcs_sha256=hashes.map(lambda h: h.exact),
            normalized_jcs_sha256=hashes.map(lambda h: h.normalized),
            match_tier=tier,
            cassette_miss=tier == "miss",
            is_error=error is not None,
            request_params=self._scrubber.scrub_json(params),
            response_summary=self._scrubber.scrub_json(summary),
        )
        self._records.append(record)
        return record

    def _reply(
        self,
        request: tuple[str, JsonValue, str | None],
        hashes: Option[RequestHashes],
        hit: _Hit,
    ) -> CassetteReply:
        tier, response = hit
        error = response.error.default_value(None)
        result: JsonValue = response.result.default_value(None) if error is None else None
        record = self._record(request, hashes, tier, (result, error, response.latency_ms))
        return CassetteReply(tier=tier, result=result, error=error, record=record)

    def _miss(
        self, request: tuple[str, JsonValue, str | None], hashes: RequestHashes
    ) -> EvalResult[CassetteReply]:
        error = CassetteRpcError(code=_METHOD_NOT_FOUND, message="cassette miss")
        record = self._record(request, Some(hashes), "miss", (None, error, 0))
        if self._miss_policy == "error":
            return Error(cassette_error("cassette_miss"))
        return Ok(CassetteReply(tier="miss", result=None, error=error, record=record))

    def handle(
        self, method: str, params: JsonValue = None, *, jsonrpc_id: str | None = None
    ) -> EvalResult[CassetteReply]:
        """Serve one JSON-RPC request and append its trace row; a miss is still recorded."""
        request = (method, params, jsonrpc_id)
        builtin = _protocol_result(self._cassette, method, params)
        if builtin.is_some():
            result = builtin.value
            record = self._record(request, NOTHING, "protocol", (result, None, 0))
            return Ok(CassetteReply(tier="protocol", result=result, error=None, record=record))

        def serve(hashes: RequestHashes) -> EvalResult[CassetteReply]:
            hit = self._match(method, params, hashes)
            if hit.is_some():
                return Ok(self._reply(request, Some(hashes), hit.value))
            return self._miss(request, hashes)

        return hash_request(method, params, self._context).bind(serve)


class CassetteRecorder:
    """Collect live exchanges into a cassette; equal exact hashes share one FIFO slot."""

    def __init__(
        self,
        server_name: str,
        *,
        tools: tuple[CassetteTool, ...] = (),
        context: MatchContext | None = None,
    ) -> None:
        self._server_name = server_name
        self._tools = tools
        self._context = context or MatchContext()
        self._slots: dict[str, CassetteInteraction] = {}

    def observe(
        self, method: str, params: JsonValue, response: CassetteResponse
    ) -> EvalResult[None]:
        """Record one non-protocol exchange in arrival order."""

        def add(hashes: RequestHashes) -> None:
            known = self._slots.get(hashes.exact)
            earlier = known.responses if known is not None else ()
            self._slots[hashes.exact] = CassetteInteraction(
                method=method,
                tool_name=_tool_name(method, params),
                exact_jcs_sha256=Some(hashes.exact),
                normalized_jcs_sha256=Some(hashes.normalized),
                responses=(*earlier, response),
            )

        return hash_request(method, params, self._context).map(add)

    def build(self) -> EvalResult[Cassette]:
        if not self._server_name:
            return Error(cassette_error("invalid_cassette"))
        return Ok(
            Cassette(
                server_name=self._server_name,
                tools=self._tools,
                interactions=tuple(self._slots.values()),
            )
        )
