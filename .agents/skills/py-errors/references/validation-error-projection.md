# Canonical `public_validation_errors` Projection & `BatchResult` Latches

Sole canonical owner of schema-walking Pydantic `ValidationError` `loc` redaction
(`AliasPath`, `AliasChoices`, union discriminator tags, sequence-only `int` indices),
rejected-secret canary verification, normative HTTP status mapping, and frozen
`BatchResult` collectors preserving `BaseException` latches.

## Contents

- [1. Normative HTTP Status Mapping Table](#1-normative-http-status-mapping-table)
- [2. Canonical `public_validation_errors` Schema-Walker (`C90 <= 8`, Zero `Any`)](#2-canonical-public_validation_errors-schema-walker-c90--8-zero-any)
- [3. Value, String-Key, Integer-Key & `AliasPath` Canary Test](#3-value-string-key-integer-key--aliaspath-canary-test)
- [4. `BaseException` Golden Rule & Frozen `BatchResult`](#4-baseexception-golden-rule--frozen-batchresult)

## 1. Normative HTTP Status Mapping Table

Keep `domain/` and `ports/` free of `fastapi.HTTPException`. Register exception handlers
once in the HTTP shell (`py-fastapi`) using this normative mapping:

| Domain Condition | `ReasonCode` | HTTP Status | Boundary Payload Notes |
| --- | --- | ---: | --- |
| Malformed domain syntax / precondition | `invalid_input` | `400` | Allowlisted `details` only |
| Unauthenticated caller | `unauthenticated` | `401` | Include `WWW-Authenticate` header |
| Authenticated caller lacks permission | `policy_violation` | `403` | Never confirm existence of hidden tenant resources |
| Required entity absent | `resource_not_found` | `404` | Entity kind + public identifier only |
| Optimistic lock / idempotency conflict | `conflict` | `409` | Current version or idempotency key (`py-durable-jobs`) |
| Request schema / field constraint failure | `validation_failed` | `422` | `public_validation_errors(...)` (`HTTP_422_UNPROCESSABLE_CONTENT` on Starlette `>= 0.48`) |
| Rate limit exceeded | `rate_limited` | `429` | Integer `Retry-After` seconds header |
| Downstream timeout / outage | `upstream_unavailable` | `503` | Safe dependency slug; log `__cause__` to `stderr` (`py-observability`) |

## 2. Canonical `public_validation_errors` Schema-Walker (`C90 <= 8`, Zero `Any`)

Flat `loc` allowlists fail in three ways:
1. Copying arbitrary strings leaks rejected `extra="forbid"` root names and dynamic `Mapping[str, V]` keys.
2. Blindly keeping every `int` segment leaks **integer `Mapping[int, V]` keys** (such as PINs or numeric account IDs in Python-mode validation).
3. Omitting `AliasPath` or union discriminator tags drops legitimate nested paths.

Walk `raw_loc` step-by-step against the declared Pydantic schema graph — emitting static
field/alias segments and `int` indices **only** at non-mapping sequence (`list`, `tuple`,
`Sequence`) or `AliasPath` nodes while omitting all dynamic `str`/`int` mapping keys and
unknown extra keys (`assets/error_algebra_core.py` holds the complete dual-checker-verified
implementation; call `public_validation_errors(exc, *schemas)` from `py-fastapi`,
`py-config`, and `py-cli` instead of redefining walkers):

```python recipe tier=2 requires=3.12
from __future__ import annotations

import types
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import (
    Annotated,
    Final,
    Literal,
    TypeAliasType,
    Union,
    cast,
    get_args,
    get_origin,
)

from pydantic import AliasChoices, AliasPath, BaseModel, ValidationError
from pydantic.fields import FieldInfo

_HTTP_LOC_ROOTS: Final[frozenset[str]] = frozenset(
    {"body", "query", "path", "header", "cookie"}
)


@dataclass(frozen=True, slots=True)
class _AliasTail:
    rest: tuple[str | int, ...]
    target: object


def _typed_args(annotation: object) -> tuple[object, ...]:
    return cast(tuple[object, ...], get_args(annotation))


def _expand_schema_nodes(
    annotation: object,
    seen: set[int] | None = None,
) -> tuple[object, ...]:
    visited: set[int] = set() if seen is None else seen
    ann_id = id(annotation)
    if ann_id in visited or annotation is None or annotation is type(None):
        return ()
    visited.add(ann_id)
    if isinstance(annotation, TypeAliasType):
        return _expand_schema_nodes(cast(object, annotation.__value__), visited)
    origin = get_origin(annotation)
    if origin is Annotated:
        args = _typed_args(annotation)
        return _expand_schema_nodes(args[0], visited) if args else ()
    if origin in (Union, types.UnionType):
        out: list[object] = []
        for arg in _typed_args(annotation):
            out.extend(_expand_schema_nodes(arg, visited))
        return tuple(out)
    return (annotation,)


def _is_sequence_node(node: object) -> bool:
    target = get_origin(node) or node
    return (
        isinstance(target, type)
        and issubclass(target, Sequence)
        and not issubclass(target, (str, bytes, bytearray))
    )


def _is_mapping_node(node: object) -> bool:
    target = get_origin(node) or node
    return isinstance(target, type) and issubclass(target, Mapping)


def _choice_paths(val_alias: AliasChoices) -> list[tuple[str | int, ...]]:
    out: list[tuple[str | int, ...]] = []
    for choice in val_alias.choices:
        if isinstance(choice, str):
            out.append((choice,))
        elif choice.path:
            out.append(tuple(choice.path))
    return out


def _alias_paths(field_name: str, info: FieldInfo) -> tuple[tuple[str | int, ...], ...]:
    paths: list[tuple[str | int, ...]] = [(field_name,)]
    if isinstance(info.alias, str):
        paths.append((info.alias,))
    val_alias = info.validation_alias
    if isinstance(val_alias, str):
        paths.append((val_alias,))
    elif isinstance(val_alias, AliasPath) and val_alias.path:
        paths.append(tuple(val_alias.path))
    elif isinstance(val_alias, AliasChoices):
        paths.extend(_choice_paths(val_alias))
    return tuple(paths)


def _is_union_tag(model: type[BaseModel], seg: str) -> bool:
    if seg == model.__name__:
        return True
    for finfo in model.model_fields.values():
        for node in _expand_schema_nodes(finfo.annotation):
            if get_origin(node) is Literal and seg in _typed_args(node):
                return True
    return False


def _advance_tail(tail: _AliasTail, seg: str | int) -> tuple[object, ...] | None:
    head = tail.rest[0]
    if type(head) is not type(seg) or head != seg:
        return None
    if len(tail.rest) == 1:
        return _expand_schema_nodes(tail.target)
    return (_AliasTail(tail.rest[1:], tail.target),)


def _match_model_str(
    model: type[BaseModel], seg: str
) -> tuple[bool, bool, list[object]]:
    next_nodes: list[object] = []
    matched = False
    for fname, finfo in model.model_fields.items():
        for path in _alias_paths(fname, finfo):
            if isinstance(path[0], str) and path[0] == seg:
                matched = True
                if len(path) == 1:
                    next_nodes.extend(_expand_schema_nodes(finfo.annotation))
                else:
                    next_nodes.append(_AliasTail(path[1:], finfo.annotation))
    if matched:
        return True, False, next_nodes
    if _is_union_tag(model, seg):
        return False, True, [model]
    return False, False, []


def _map_values(nodes: Sequence[object]) -> list[object]:
    out: list[object] = []
    for node in nodes:
        if _is_mapping_node(node):
            args = _typed_args(node)
            if len(args) == 2:
                out.extend(_expand_schema_nodes(args[1]))
    return out


def _step_str(
    nodes: tuple[object, ...], seg: str
) -> tuple[str | None, tuple[object, ...], bool]:
    matched_field = False
    matched_tag = False
    next_nodes: list[object] = []
    for node in nodes:
        if isinstance(node, _AliasTail):
            adv = _advance_tail(node, seg)
            if adv is not None:
                matched_field = True
                next_nodes.extend(adv)
        elif isinstance(node, type) and issubclass(node, BaseModel):
            hit, tag, extra = _match_model_str(node, seg)
            matched_field = matched_field or hit
            matched_tag = matched_tag or tag
            next_nodes.extend(extra)
    if matched_field:
        return seg, tuple(next_nodes), True
    combined = tuple([*next_nodes, *_map_values(nodes)])
    return None, combined, bool(combined or matched_tag)


def _seq_elem(node: object, idx: int) -> tuple[object, ...]:
    origin = get_origin(node) or node
    args = _typed_args(node)
    if not args:
        return ()
    if origin is tuple and not (len(args) == 2 and args[1] is Ellipsis):
        return _expand_schema_nodes(args[idx]) if 0 <= idx < len(args) else ()
    return _expand_schema_nodes(args[0])


def _step_int(
    nodes: tuple[object, ...], seg: int
) -> tuple[int | None, tuple[object, ...], bool]:
    has_map = any(_is_mapping_node(node) for node in nodes)
    seq_next: list[object] = []
    has_seq = False
    for node in nodes:
        if isinstance(node, _AliasTail):
            adv = _advance_tail(node, seg)
            if adv is not None:
                has_seq = True
                seq_next.extend(adv)
        elif _is_sequence_node(node):
            has_seq = True
            seq_next.extend(_seq_elem(node, seg))
    if has_seq and not has_map:
        return seg, tuple(seq_next), True
    if has_map:
        return None, tuple([*seq_next, *_map_values(nodes)]), True
    return None, (), False


def _step_seg(
    nodes: tuple[object, ...], seg: object
) -> tuple[str | int | None, tuple[object, ...], bool]:
    if isinstance(seg, str):
        return _step_str(nodes, seg)
    if isinstance(seg, int) and not isinstance(seg, bool):
        return _step_int(nodes, seg)
    return None, (), False


def _split_http_root(
    raw_loc: Sequence[object], *, allow_http_roots: bool
) -> tuple[list[str | int], int]:
    if not allow_http_roots or not raw_loc:
        return [], 0
    first = raw_loc[0]
    if isinstance(first, str) and first in _HTTP_LOC_ROOTS:
        return [first], 1
    return [], 0


def project_loc_against_schemas(
    raw_loc: Sequence[object],
    schemas: Sequence[object],
    *,
    allow_http_roots: bool = False,
) -> list[str | int]:
    safe_loc, idx = _split_http_root(raw_loc, allow_http_roots=allow_http_roots)
    candidates = tuple(n for s in schemas for n in _expand_schema_nodes(s))
    for seg in raw_loc[idx:]:
        if not candidates:
            break
        emitted, candidates, keep_going = _step_seg(candidates, seg)
        if emitted is not None:
            safe_loc.append(emitted)
        if not keep_going:
            break
    return safe_loc


def public_validation_errors(
    exc: ValidationError,
    *schemas: object,
    allow_http_roots: bool = False,
) -> list[dict[str, object]]:
    raw = exc.errors(include_url=False, include_input=False, include_context=False)
    items: list[dict[str, object]] = []
    for err in raw:
        raw_loc = err.get("loc", ())
        loc_seq: Sequence[object] = (
            cast(Sequence[object], raw_loc) if isinstance(raw_loc, Sequence) else ()
        )
        safe_loc = project_loc_against_schemas(
            loc_seq, schemas, allow_http_roots=allow_http_roots
        )
        err_type = str(err.get("type", "validation_error"))
        reason = (
            "unknown_field"
            if err_type == "extra_forbidden"
            else "field_validation_failed"
        )
        items.append({"loc": safe_loc, "type": err_type, "reason_code": reason})
    return items
```

## 3. Value, String-Key, Integer-Key & `AliasPath` Canary Test

Always test rejected canary secrets in **four** positions (value, string mapping key,
integer mapping key, and `extra="forbid"` root key) while proving sequence (`tuple`)
indices and declared `AliasPath` segments stay intact. Keep frozen models immutable
(`tuple` and `Mapping`, never mutable `list`/`dict` fields):

```python fragment requires=3.12
# Canary assertions against public_validation_errors(exc, WebhookRegistration):
assert value_canary not in public_json          # Rejected SecretStr value omitted
assert str_key_canary not in public_json        # Dynamic str mapping key & extra key omitted
assert str(int_key_canary) not in public_json   # Dynamic int mapping key omitted
assert ["targets", 0, "url"] in locs            # Sequence index 0 preserved
assert ["meta", "code"] in locs                 # Declared AliasPath preserved
assert ["tags"] in locs and ["pins"] in locs    # Mapping paths stop before dynamic keys
assert [] in locs                               # Unknown extra root field omitted
```

## 4. `BaseException` Golden Rule & Frozen `BatchResult`

- **`CancelledError` / `BaseException` golden rule:** `asyncio.CancelledError`, `KeyboardInterrupt`, `SystemExit`, and custom `FatalInvariantError(BaseException)` latches inherit from `BaseException`, **not** `Exception`. Never swallow them in batch loops or retry helpers; catch `Exception` for per-item collection and only intercept `BaseException` for deterministic cleanup followed immediately by bare `raise`.
- **Immutable `BatchResult[OutT]`:** Return frozen tuples of `(index, value)` successes and `ItemFailure` records (`assets/error_algebra_core.py`) so partial batch outcomes stay hashable, thread-safe, and free of `BaseException` leaks.
