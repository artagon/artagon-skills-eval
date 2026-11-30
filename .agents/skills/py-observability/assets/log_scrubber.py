"""Zero-Any post-traceback log scrubber and bounded metric label normalizers."""

from __future__ import annotations

import re
from collections.abc import (
    Buffer,
    Callable,
    Iterable,
    Mapping,
    MutableMapping,
    Sequence,
)
from collections.abc import Set as AbstractSet
from dataclasses import dataclass, fields, is_dataclass
from typing import Final, Protocol, cast

type EventDict = MutableMapping[str, object]

REDACTED_LABEL: Final[str] = "[REDACTED]"
CYCLE_LABEL: Final[str] = "[CYCLE]"
TRUNCATED_SUFFIX: Final[str] = "...[TRUNCATED]"
MAX_SCRUB_TEXT_CHARS: Final[int] = 8_192
_REGEX_LOOKAHEAD_CHARS: Final[int] = 512
_MAX_DEPTH: Final[int] = 32
_MAX_NODES: Final[int] = 4_096
_MAX_EVENT_NODES: Final[int] = 32_768
ALLOWED_HTTP_METHODS: Final[frozenset[str]] = frozenset(
    {"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"}
)
_SENSITIVE_FIELD_RE: Final[re.Pattern[str]] = re.compile(
    r"(?:password|passwd|secret|token|api[_-]?key|authorization"
    + r"|cookie|private[_-]?key|access[_-]?key|signing[_-]?key"
    + r"|dsn|credential|signature|(?:^|[_.-])sig(?:$|[_.-]))",
    re.IGNORECASE,
)
_URL_USERINFO_RE: Final[re.Pattern[str]] = re.compile(
    r"(://[^/\s:@'\"\\]++:)([^/\s@'\"\\]++)(@)"
)
_URL_USERINFO_TAIL_RE: Final[re.Pattern[str]] = re.compile(
    r"(://[^/\s:@'\"\\]++:)[^/\s@'\"\\]*+\Z"
)
_URL_QUERY_KEY_SRC: Final[str] = (
    r"(?:password|passwd|secret|token|key|signature|credential"
    + r"|(?<![A-Za-z0-9])sig(?![A-Za-z0-9]))"
)
_URL_QUERY_SECRET_RE: Final[re.Pattern[str]] = re.compile(
    rf"([?&](?=[^?&#=\s'\"]*?{_URL_QUERY_KEY_SRC})[^?&#=\s'\"]++=)"
    + r"(?!\[REDACTED\](?:[&#\s'\")]|$))([^&#\s'\")]++)",
    re.IGNORECASE,
)
_KV_KEY_SRC: Final[str] = (
    r"(?:password|passwd|secret|token|api[_-]?key|authorization"
    + r"|cookie|private[_-]?key|access[_-]?key|signing[_-]?key"
    + r"|dsn|credential|signature|(?<![A-Za-z0-9])sig(?![A-Za-z0-9]))"
)
_KEY_VALUE_SECRET_RE: Final[re.Pattern[str]] = re.compile(
    rf"(?<![\w.-])(?=[\w.-]*?{_KV_KEY_SRC})"
    + r"(?P<prefix>[\w.-]++['\"]?+\s*+[=:]\s*+)"
    + r"(?:"
    + r"'(?!'|\[REDACTED\](?:'|$))(?P<sq>(?:[^'\\]++|\\[\s\S])*+\\?)'?"
    + r"|\"(?!\"|\[REDACTED\](?:\"|$))(?P<dq>(?:[^\"\\]++|\\[\s\S])*+\\?)\"?"
    + r"|\\'(?!\\'|\[REDACTED\](?:\\'|$))(?P<esq>(?:[^'\\]++|\\(?!')[\s\S])*+)"
    + r"(?:\\'|\\(?=$))?"
    + r'|\\"(?!\\"|\[REDACTED\](?:\\"|$))(?P<edq>(?:[^"\\]++|\\(?!")[\s\S])*+)'
    + r'(?:\\"|\\(?=$))?'
    + r"|(?!\\['\"]|\[REDACTED\](?:['\"\s,&)#;}\]]|$))(?P<uq>(?:\[REDACTED\]|[^'\"\s,&)#;}\[\]])++)"
    + r")",
    re.IGNORECASE,
)
_KV_QUOTES: Final[tuple[tuple[str, str], ...]] = (
    ("sq", "'"),
    ("dq", '"'),
    ("esq", "\\'"),
    ("edq", '\\"'),
)


@dataclass(slots=True)
class _ScrubState:
    active_ids: set[int]
    remaining_nodes: int = _MAX_NODES


class ScrubberLike(Protocol):
    """Structural scrubber contract compatible with py-security SecretVault."""

    def scrub(self, raw: str) -> str: ...


def _safe_str(value: object, *, fallback: str = REDACTED_LABEL) -> str:
    try:
        return str(value)
    except Exception:
        return fallback


def _getattr_safe(
    value: object, attr: str, default: object = None
) -> tuple[bool, object]:
    try:
        return True, getattr(value, attr, default)
    except Exception:
        return False, default


def _has_attr_safe(value: object, attr: str) -> bool:
    try:
        getattr(value, attr)
    except AttributeError:
        return False
    except Exception:
        return True
    return True


def normalize_http_method(raw_method: str) -> str:
    """Bound HTTP method labels to the 7 standard verbs plus 'OTHER'."""
    upper = raw_method.upper()
    return upper if upper in ALLOWED_HTTP_METHODS else "OTHER"


def extract_route_template(scope: Mapping[str, object]) -> str:
    """Extract ASGI route template, bucketing unmatched 404 paths safely."""
    route = scope.get("route")
    ok, template = _getattr_safe(route, "path")
    if not ok or not isinstance(template, str) or not template:
        return "__unmatched__"
    return template


def _is_wrapped_credential(value: object) -> bool:
    return any(
        _has_attr_safe(value, attr)
        for attr in ("get_secret_value", "unseal", "reveal")
    )


def _redact_kv_match(match: re.Match[str]) -> str:
    prefix = match.group("prefix")
    for grp, quote in _KV_QUOTES:
        if match.group(grp) is not None:
            return f"{prefix}{quote}{REDACTED_LABEL}{quote}"
    return f"{prefix}{REDACTED_LABEL}"


def _bound_vault_scrub(
    raw: str,
    scrubber: ScrubberLike,
) -> tuple[str, bool, bool] | None:
    already_truncated = raw.endswith(TRUNCATED_SUFFIX)
    body = raw.removesuffix(TRUNCATED_SUFFIX) if already_truncated else raw
    try:
        scrubbed = str(scrubber.scrub(body))
    except Exception:
        return None
    limit = MAX_SCRUB_TEXT_CHARS + _REGEX_LOOKAHEAD_CHARS
    window_cut = len(scrubbed) > limit
    window = scrubbed[:limit] if window_cut else scrubbed
    truncated = already_truncated or len(body) > MAX_SCRUB_TEXT_CHARS
    return window, truncated, window_cut


def _scrub_text(raw: str, scrubber: ScrubberLike) -> str:
    bounded = _bound_vault_scrub(raw, scrubber)
    if bounded is None:
        return REDACTED_LABEL
    scrubbed, truncated, window_cut = bounded
    if scrubbed == REDACTED_LABEL:
        return REDACTED_LABEL
    scrubbed = _URL_USERINFO_RE.sub(rf"\1{REDACTED_LABEL}\3", scrubbed)
    if window_cut:
        scrubbed = _URL_USERINFO_TAIL_RE.sub(rf"\1{REDACTED_LABEL}", scrubbed)
    scrubbed = _URL_QUERY_SECRET_RE.sub(rf"\1{REDACTED_LABEL}", scrubbed)
    scrubbed = _KEY_VALUE_SECRET_RE.sub(_redact_kv_match, scrubbed)
    if truncated or len(scrubbed) > MAX_SCRUB_TEXT_CHARS:
        clipped = scrubbed[:MAX_SCRUB_TEXT_CHARS]
        if clipped.endswith(TRUNCATED_SUFFIX):
            return clipped
        return f"{clipped}{TRUNCATED_SUFFIX}"
    return scrubbed


def _scrub_bytes(
    value: Buffer,
    scrubber: ScrubberLike,
) -> str:
    try:
        decoded = bytes(value).decode("utf-8", errors="replace")
    except Exception:
        return REDACTED_LABEL
    return _scrub_text(decoded, scrubber)


def _scrub_exception_leaf(exc: BaseException, scrubber: ScrubberLike) -> str:
    try:
        raw_msg = str(exc)
    except Exception:
        return f"{type(exc).__name__}({REDACTED_LABEL})"
    return f"{type(exc).__name__}({_scrub_text(raw_msg, scrubber)})"


def _scrub_leaf_repr(value: object, scrubber: ScrubberLike) -> str:
    if isinstance(value, BaseException):
        return _scrub_exception_leaf(value, scrubber)
    try:
        rendered = repr(value)
    except Exception:
        return REDACTED_LABEL
    scrubbed = _scrub_text(rendered, scrubber)
    unescaped = (
        scrubbed.replace("\\\\", "\\").replace("\\'", "'").replace('\\"', '"')
    )
    if unescaped != scrubbed:
        rescrubbed = _scrub_text(unescaped, scrubber)
        if rescrubbed != unescaped:
            return rescrubbed
    return scrubbed


def _is_sensitive_name(name: object) -> bool:
    return isinstance(name, str) and bool(_SENSITIVE_FIELD_RE.search(name))


def _read_attr_or_redact(obj: object, attr: str, *, sensitive: bool) -> object:
    if sensitive:
        return REDACTED_LABEL
    ok, val = _getattr_safe(obj, attr, REDACTED_LABEL)
    return val if ok else REDACTED_LABEL


def _is_hidden_field_info(finfo: object) -> bool:
    ok_r, field_repr = _getattr_safe(finfo, "repr", True)
    ok_e, field_exclude = _getattr_safe(finfo, "exclude", False)
    return not ok_r or not ok_e or field_repr is False or bool(field_exclude)


def _is_field_info_sensitive(fname: str, finfo: object) -> bool:
    if _is_hidden_field_info(finfo):
        return True
    _, alias = _getattr_safe(finfo, "alias")
    _, ser_alias = _getattr_safe(finfo, "serialization_alias")
    return (
        _is_sensitive_name(fname)
        or _is_sensitive_name(alias)
        or _is_sensitive_name(ser_alias)
    )


def _merge_field_map(
    value: object,
    field_map: Mapping[object, object],
    out: dict[object, object],
) -> None:
    for raw_name, finfo in field_map.items():
        fname = _safe_str(raw_name)
        sens = _is_field_info_sensitive(fname, finfo)
        out[fname] = _read_attr_or_redact(value, fname, sensitive=sens)


def _extract_declared_model_fields(
    value: object,
    cls_fields: Mapping[object, object],
) -> dict[object, object]:
    out: dict[object, object] = {}
    _merge_field_map(value, cls_fields, out)
    _, comp = _getattr_safe(type(value), "model_computed_fields")
    if isinstance(comp, Mapping):
        _merge_field_map(value, cast(Mapping[object, object], comp), out)
    _, extra = _getattr_safe(value, "__pydantic_extra__")
    if isinstance(extra, Mapping):
        out.update(cast(Mapping[object, object], extra))
    return out


def _project_pydantic_model(value: object) -> dict[object, object] | None:
    if isinstance(value, type):
        return None
    ok_dump, dump_fn = _getattr_safe(value, "model_dump")
    if not ok_dump or not callable(dump_fn):
        return None
    _, cls_fields = _getattr_safe(type(value), "model_fields")
    if isinstance(cls_fields, Mapping):
        return _extract_declared_model_fields(
            value, cast(Mapping[object, object], cls_fields)
        )
    try:
        dumped: object = dump_fn(mode="python")
    except Exception:
        return {REDACTED_LABEL: REDACTED_LABEL}
    if isinstance(dumped, Mapping):
        return dict(cast(Mapping[object, object], dumped))
    return None


def _as_str_if_text_or_bytes(value: object) -> str | None:
    if isinstance(value, str):
        return value
    if isinstance(value, (bytes, bytearray, memoryview)):
        try:
            return bytes(cast(Buffer, value)).decode("utf-8", errors="replace")
        except Exception:
            return REDACTED_LABEL
    return None


def _redact_netloc_password(value: object, out: dict[object, object]) -> None:
    ok_pw, raw_pw = _getattr_safe(value, "password")
    netloc_str = _as_str_if_text_or_bytes(out.get("netloc"))
    if not ok_pw and netloc_str is not None:
        out["netloc"] = REDACTED_LABEL
        return
    pw_str = _as_str_if_text_or_bytes(raw_pw)
    if pw_str and netloc_str is not None:
        out["netloc"] = netloc_str.replace(f":{pw_str}@", f":{REDACTED_LABEL}@")


def _scrub_url_query_field(
    out: dict[object, object],
    scrubber: ScrubberLike,
) -> None:
    if "scheme" not in out or "netloc" not in out:
        return
    query_str = _as_str_if_text_or_bytes(out.get("query"))
    if query_str:
        out["query"] = _scrub_text(f"?{query_str}", scrubber).removeprefix("?")


def _project_namedtuple(
    value: object,
    scrubber: ScrubberLike,
) -> dict[object, object] | None:
    if not isinstance(value, tuple):
        return None
    tup = cast(tuple[object, ...], value)
    if type(tup) is tuple:
        return None
    _, nt_fields = _getattr_safe(type(tup), "_fields")
    if not isinstance(nt_fields, tuple):
        return None
    out: dict[object, object] = {}
    for raw_name in cast(Sequence[object], nt_fields):
        if isinstance(raw_name, str):
            sens = _is_sensitive_name(raw_name)
            out[raw_name] = _read_attr_or_redact(tup, raw_name, sensitive=sens)
    _redact_netloc_password(tup, out)
    _scrub_url_query_field(out, scrubber)
    return out


def _project_structured_object(
    value: object,
    scrubber: ScrubberLike,
) -> dict[object, object] | None:
    if is_dataclass(value) and not isinstance(value, type):
        out: dict[object, object] = {}
        for fld in fields(value):
            sens = _is_sensitive_name(fld.name) or not fld.repr
            out[fld.name] = _read_attr_or_redact(value, fld.name, sensitive=sens)
        return out
    nt_proj = _project_namedtuple(value, scrubber)
    if nt_proj is not None:
        return nt_proj
    return _project_pydantic_model(value)


def _scrub_mapping_entry(
    raw_key: object,
    raw_val: object,
    scrubber: ScrubberLike,
    *,
    depth: int,
    state: _ScrubState,
) -> tuple[str, object]:
    try:
        key_str = str(raw_key)
    except Exception:
        return REDACTED_LABEL, REDACTED_LABEL
    safe_key = _scrub_text(key_str, scrubber)
    if _SENSITIVE_FIELD_RE.search(key_str):
        return safe_key, REDACTED_LABEL
    return safe_key, _scrub_nested_value(
        raw_val, scrubber, _depth=depth + 1, _state=state
    )


def _scrub_mapping(
    mapping: Mapping[object, object],
    scrubber: ScrubberLike,
    *,
    depth: int,
    state: _ScrubState,
) -> dict[str, object] | str:
    out: dict[str, object] = {}
    try:
        for raw_key, raw_val in mapping.items():
            if state.remaining_nodes <= 0:
                out[REDACTED_LABEL] = REDACTED_LABEL
                break
            k_out, v_out = _scrub_mapping_entry(
                raw_key, raw_val, scrubber, depth=depth, state=state
            )
            out[k_out] = v_out
    except Exception:
        return REDACTED_LABEL
    return out


def _scrub_iterable(
    items_obj: Iterable[object],
    scrubber: ScrubberLike,
    *,
    depth: int,
    state: _ScrubState,
) -> list[object] | str:
    out: list[object] = []
    try:
        for item in items_obj:
            if state.remaining_nodes <= 0:
                out.append(REDACTED_LABEL)
                break
            out.append(
                _scrub_nested_value(
                    item, scrubber, _depth=depth + 1, _state=state
                )
            )
    except Exception:
        return REDACTED_LABEL
    return out


def _scrub_with_cycle_guard(
    owner: object,
    state: _ScrubState,
    fn: Callable[[], object],
) -> object:
    obj_id = id(owner)
    if obj_id in state.active_ids:
        return CYCLE_LABEL
    state.active_ids.add(obj_id)
    try:
        return fn()
    finally:
        state.active_ids.discard(obj_id)


def _is_passthrough_primitive(value: object) -> bool:
    return value is None or type(value) in (bool, int, float)


def _scrub_container_or_leaf(
    value: object,
    scrubber: ScrubberLike,
    *,
    depth: int,
    state: _ScrubState,
) -> object:
    if isinstance(value, Mapping):
        mapped = cast(Mapping[object, object], value)
        return _scrub_with_cycle_guard(
            mapped,
            state,
            lambda: _scrub_mapping(mapped, scrubber, depth=depth, state=state),
        )
    obj_id = id(value)
    if obj_id in state.active_ids:
        return CYCLE_LABEL
    projected = _project_structured_object(value, scrubber)
    if projected is not None:
        return _scrub_with_cycle_guard(
            value,
            state,
            lambda: _scrub_mapping(
                projected, scrubber, depth=depth, state=state
            ),
        )
    if isinstance(value, (list, tuple, AbstractSet)):
        items = cast(Iterable[object], value)
        return _scrub_with_cycle_guard(
            items,
            state,
            lambda: _scrub_iterable(items, scrubber, depth=depth, state=state),
        )
    return _scrub_leaf_repr(value, scrubber)


def _scrub_nested_value(
    value: object,
    scrubber: ScrubberLike,
    *,
    _depth: int = 0,
    _state: _ScrubState | None = None,
) -> object:
    state = _ScrubState(active_ids=set()) if _state is None else _state
    state.remaining_nodes -= 1
    if state.remaining_nodes < 0 or _depth > _MAX_DEPTH:
        return REDACTED_LABEL
    if _is_wrapped_credential(value):
        return REDACTED_LABEL
    if _is_passthrough_primitive(value):
        return value
    if isinstance(value, str):
        return _scrub_text(value, scrubber)
    if isinstance(value, (bytes, bytearray, memoryview)):
        return _scrub_bytes(cast(Buffer, value), scrubber)
    return _scrub_container_or_leaf(value, scrubber, depth=_depth, state=state)


def _sanitize_frame(frame: Mapping[object, object]) -> dict[str, object]:
    raw_line = frame.get("lineno", 0)
    lineno = (
        raw_line if isinstance(raw_line, int) and not isinstance(raw_line, bool) else 0
    )
    return {
        "filename": _safe_str(frame.get("filename", ""), fallback=""),
        "lineno": lineno,
        "name": _safe_str(frame.get("name", ""), fallback=""),
    }


def _sanitize_stack_list(
    items: Sequence[object],
    scrubber: ScrubberLike,
    *,
    depth: int,
    state: _ScrubState,
) -> list[object]:
    return [
        _sanitize_traceback_entry(
            cast(Mapping[object, object], sub),
            scrubber,
            depth=depth,
            _state=state,
        )
        for sub in items
        if isinstance(sub, Mapping) and state.remaining_nodes > 0
    ]


def _sanitize_child_item(
    item: object,
    scrubber: ScrubberLike,
    *,
    depth: int,
    state: _ScrubState,
) -> object | None:
    if isinstance(item, Mapping):
        return _sanitize_traceback_entry(
            cast(Mapping[object, object], item),
            scrubber,
            depth=depth + 1,
            _state=state,
        )
    if isinstance(item, (list, tuple)):
        stack = _sanitize_stack_list(
            cast(Sequence[object], item),
            scrubber,
            depth=depth + 1,
            state=state,
        )
        return stack if stack else None
    return None


def _sanitize_child_stacks(
    raw_nested: object,
    scrubber: ScrubberLike,
    *,
    depth: int,
    state: _ScrubState,
) -> list[object]:
    if depth > 16 or state.remaining_nodes <= 0:
        return []
    if not isinstance(raw_nested, (list, tuple)):
        return []
    sanitized: list[object] = []
    for item in cast(Sequence[object], raw_nested):
        if state.remaining_nodes <= 0:
            break
        cleaned = _sanitize_child_item(
            item, scrubber, depth=depth, state=state
        )
        if cleaned is not None:
            sanitized.append(cleaned)
    return sanitized


def _build_traceback_dict(
    entry: Mapping[object, object],
    scrubber: ScrubberLike,
    *,
    depth: int,
    state: _ScrubState,
) -> dict[str, object]:
    raw_frames = entry.get("frames", ())
    frames_seq: Sequence[object] = (
        cast(Sequence[object], raw_frames)
        if isinstance(raw_frames, (list, tuple))
        else ()
    )
    safe_frames = [
        _sanitize_frame(cast(Mapping[object, object], f))
        for f in frames_seq
        if isinstance(f, Mapping)
    ]
    raw_exc_val = _safe_str(entry.get("exc_value", ""))
    scrubbed_val = (
        _scrub_text(raw_exc_val, scrubber) if raw_exc_val else REDACTED_LABEL
    )
    return {
        "exc_type": _safe_str(entry.get("exc_type", "Exception")),
        "exc_value": scrubbed_val,
        "exceptions": _sanitize_child_stacks(
            entry.get("exceptions", ()), scrubber, depth=depth, state=state
        ),
        "frames": safe_frames,
        "is_cause": bool(entry.get("is_cause", False)),
    }


def _sanitize_traceback_entry(
    entry: Mapping[object, object],
    scrubber: ScrubberLike,
    *,
    depth: int = 0,
    _state: _ScrubState | None = None,
) -> object:
    state = _ScrubState(active_ids=set()) if _state is None else _state
    state.remaining_nodes -= 1
    if state.remaining_nodes < 0:
        return REDACTED_LABEL
    return _scrub_with_cycle_guard(
        entry,
        state,
        lambda: _build_traceback_dict(
            entry, scrubber, depth=depth, state=state
        ),
    )


def _scrub_event_value(
    key_str: str,
    current: object,
    scrubber: ScrubberLike,
    *,
    state: _ScrubState,
) -> object:
    if state.remaining_nodes <= 0:
        return REDACTED_LABEL
    if key_str == "exception" and isinstance(current, list):
        return [
            _sanitize_traceback_entry(
                cast(Mapping[object, object], item),
                scrubber,
                _state=state,
            )
            for item in cast(Sequence[object], current)
            if isinstance(item, Mapping)
        ]
    if _SENSITIVE_FIELD_RE.search(key_str):
        return REDACTED_LABEL
    return _scrub_nested_value(current, scrubber, _state=state)


def make_scrub_processor(
    scrubber: ScrubberLike,
) -> Callable[[object, str, EventDict], EventDict]:
    """Build a zero-Any post-dict_tracebacks structlog processor via SecretVault."""

    def _processor(
        logger: object, method_name: str, event_dict: EventDict
    ) -> EventDict:
        del logger, method_name
        event_budget = _MAX_EVENT_NODES
        root_id = id(event_dict)
        for raw_key in list(event_dict):
            key_str = _safe_str(raw_key)
            allotted = min(_MAX_NODES, event_budget)
            state = _ScrubState(active_ids={root_id}, remaining_nodes=allotted)
            event_dict[raw_key] = _scrub_event_value(
                key_str, event_dict[raw_key], scrubber, state=state
            )
            spent = max(1, allotted - max(state.remaining_nodes, 0))
            event_budget = max(0, event_budget - spent)
        return event_dict

    return _processor
