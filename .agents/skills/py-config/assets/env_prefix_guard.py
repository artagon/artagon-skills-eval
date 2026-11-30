"""Low-CC (Radon <= 6) nested, alias, and case-aware environment prefix validator."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from types import UnionType
from typing import Annotated, Final, TypeAliasType, cast, get_args, get_origin

from pydantic import AliasChoices, AliasPath, BaseModel

_EMPTY_STR_SET: Final[frozenset[str]] = frozenset()


def _norm_case(text: str, *, case_sensitive: bool) -> str:
    return text if case_sensitive else text.upper()


@dataclass(frozen=True, slots=True, kw_only=True)
class _EnvMatchRule:
    delimiter: str | None
    case_sensitive: bool
    alias_pfx: str = ""
    var_pfx: str = ""
    max_splits: int | None = None
    depth: int = 0
    seen: frozenset[tuple[object, str]] = frozenset()

    def norm(self, text: str) -> str:
        return _norm_case(text, case_sensitive=self.case_sensitive)

    def descend(
        self, state: tuple[object, str], *, splits: int | None
    ) -> _EnvMatchRule:
        return _EnvMatchRule(
            delimiter=self.delimiter,
            case_sensitive=self.case_sensitive,
            max_splits=splits,
            depth=self.depth + 1,
            seen=self.seen | {state},
        )

    def with_seen(self, state: tuple[object, str]) -> _EnvMatchRule:
        return _EnvMatchRule(
            delimiter=self.delimiter,
            case_sensitive=self.case_sensitive,
            alias_pfx=self.alias_pfx,
            var_pfx=self.var_pfx,
            max_splits=self.max_splits,
            depth=self.depth,
            seen=self.seen | {state},
        )


def _unwrap_annotation(tp: object) -> object:
    visited: set[int] = set()
    cur: object = tp
    while True:
        if isinstance(cur, TypeAliasType) and id(cur) not in visited:
            visited.add(id(cur))
            cur = cast(object, cur.__value__)
        elif get_origin(cur) is Annotated:
            cur = cast(tuple[object, ...], get_args(cur))[0]
        else:
            return cur


def _non_empty_strs(items: tuple[object, ...]) -> tuple[str, ...] | None:
    out: list[str] = []
    for item in items:
        if not isinstance(item, str) or not item:
            return None
        out.append(item)
    return tuple(out)


def _alias_path_entry(
    alias: AliasPath,
) -> tuple[tuple[str, tuple[str, ...] | None], ...]:
    head = alias.path[0] if alias.path else None
    if not isinstance(head, str) or not head:
        return ()
    return ((head, _non_empty_strs(tuple(alias.path[1:]))),)


def _alias_entries(val_alias: object) -> tuple[tuple[str, tuple[str, ...] | None], ...]:
    if isinstance(val_alias, str):
        return ((val_alias, ()),) if val_alias else ()
    if isinstance(val_alias, AliasPath):
        return _alias_path_entry(val_alias)
    if isinstance(val_alias, AliasChoices):
        flat = [entry for item in val_alias.choices for entry in _alias_entries(item)]
        return tuple(dict.fromkeys(flat))
    return ()


def _accepts_field_name(cfg: Mapping[str, object], has_aliases: bool) -> bool:
    if not has_aliases:
        return True
    return bool(cfg.get("validate_by_name")) or bool(cfg.get("populate_by_name", False))


def _field_env_stems(
    model_cls: type[BaseModel],
    field_name: str,
    rule: _EnvMatchRule,
) -> tuple[tuple[str, tuple[str, ...] | None], ...]:
    cfg = model_cls.model_config
    info = model_cls.model_fields[field_name]
    raw_alias = info.alias if info.validation_alias is None else info.validation_alias
    entries = (
        _alias_entries(raw_alias) if bool(cfg.get("validate_by_alias", True)) else ()
    )
    stems = [(f"{rule.alias_pfx}{head}", tail) for head, tail in entries]
    if _accepts_field_name(cfg, bool(entries)):
        stems.append((f"{rule.var_pfx}{field_name}", ()))
    return tuple(dict.fromkeys(stems))


def _can_split(rem: str, prefix_token: str, splits: int | None) -> bool:
    if splits is not None and splits <= 0:
        return False
    return rem.startswith(prefix_token)


def _step_alias_chain(
    chain: tuple[str, ...],
    rem: str,
    delim: str,
    splits: int | None,
) -> tuple[bool, str, int | None]:
    cur = rem
    left = splits
    last_idx = len(chain) - 1
    for idx, part in enumerate(chain):
        if cur == part:
            return idx in (0, last_idx), "", left
        token = f"{part}{delim}"
        if not _can_split(cur, token, left):
            return False, "", left
        cur = cur[len(token) :]
        left = None if left is None else left - 1
    return True, cur, left


def _match_field_entry(
    annotation: object,
    stem: str,
    tail: tuple[str, ...] | None,
    key: str,
    rule: _EnvMatchRule,
) -> bool:
    norm_stem = rule.norm(stem)
    if key == norm_stem:
        return True
    if tail is None or rule.delimiter is None:
        return False
    chain = (norm_stem, *(rule.norm(seg) for seg in tail))
    matched, rest, splits = _step_alias_chain(
        chain, key, rule.delimiter, rule.max_splits
    )
    if not rest:
        return matched
    return _match_schema_key(
        annotation, rest, rule.descend((annotation, key), splits=splits)
    )


def _is_mapping_type(candidate: object) -> bool:
    return isinstance(candidate, type) and issubclass(candidate, Mapping)


def _mapping_value_type(unwrapped: object) -> object:
    args = get_args(unwrapped)
    return args[1] if len(args) == 2 else object


def _split_mapping_key(key: str, rule: _EnvMatchRule) -> tuple[bool, str]:
    if rule.delimiter is None or rule.delimiter not in key or rule.max_splits == 0:
        return True, ""
    head, rest = key.split(rule.delimiter, 1)
    if not head or not rest:
        return False, ""
    return True, rest


def _match_mapping_key(
    unwrapped: object,
    origin: object,
    key: str,
    rule: _EnvMatchRule,
) -> bool:
    if not _is_mapping_type(unwrapped if origin is None else origin):
        return False
    ok, rest = _split_mapping_key(key, rule)
    if not ok or not rest:
        return ok
    val_tp = _mapping_value_type(unwrapped)
    if _unwrap_annotation(val_tp) is object:
        return True
    next_splits = None if rule.max_splits is None else rule.max_splits - 1
    return _match_schema_key(
        val_tp, rest, rule.descend((unwrapped, key), splits=next_splits)
    )


def _match_model_fields(
    model_cls: type[BaseModel], key: str, rule: _EnvMatchRule
) -> bool:
    for field_name, info in model_cls.model_fields.items():
        for stem, tail in _field_env_stems(model_cls, field_name, rule):
            if _match_field_entry(info.annotation, stem, tail, key, rule):
                return True
    return False


def _match_union_branches(unwrapped: object, key: str, rule: _EnvMatchRule) -> bool:
    for branch in cast(tuple[object, ...], get_args(unwrapped)):
        if branch is not type(None) and _match_schema_key(branch, key, rule):
            return True
    return False


def _as_model_cls(candidate: object) -> type[BaseModel] | None:
    if isinstance(candidate, type) and issubclass(candidate, BaseModel):
        return candidate
    return None


def _match_schema_key(annotation: object, key: str, rule: _EnvMatchRule) -> bool:
    unwrapped = _unwrap_annotation(annotation)
    state = (unwrapped, key)
    if not key or rule.depth > 32 or state in rule.seen:
        return False
    origin: object = get_origin(unwrapped)
    if origin is UnionType or str(origin) == "typing.Union":
        return _match_union_branches(
            unwrapped, key, rule.descend(state, splits=rule.max_splits)
        )
    model_cls = _as_model_cls(unwrapped)
    if model_cls is not None:
        return _match_model_fields(model_cls, key, rule.with_seen(state))
    return _match_mapping_key(unwrapped, origin, key, rule)


def _extract_delimiter(
    cfg: Mapping[str, object], *, case_sensitive: bool
) -> str | None:
    raw_delim = cfg.get("env_nested_delimiter")
    if not isinstance(raw_delim, str) or not raw_delim:
        return None
    return _norm_case(raw_delim, case_sensitive=case_sensitive)


def _extract_max_splits(cfg: Mapping[str, object]) -> int | None:
    raw_max = cfg.get("env_nested_max_split")
    if isinstance(raw_max, int) and not isinstance(raw_max, bool) and raw_max >= 1:
        return raw_max
    return None


def is_allowed_prefixed_env_key(settings_cls: type[BaseModel], env_key: str) -> bool:
    """Return True if env_key matches a declared BaseSettings field or nested path."""
    cfg = settings_cls.model_config
    prefix = str(cfg.get("env_prefix") or "")
    target = str(cfg.get("env_prefix_target") or "variable")
    cs = bool(cfg.get("case_sensitive", False))
    rule = _EnvMatchRule(
        delimiter=_extract_delimiter(cfg, case_sensitive=cs),
        case_sensitive=cs,
        alias_pfx=prefix if target in ("alias", "all") else "",
        var_pfx=prefix if target in ("variable", "all") else "",
        max_splits=_extract_max_splits(cfg),
    )
    return _match_schema_key(settings_cls, rule.norm(env_key), rule)


def _is_unknown_prefixed_key(
    settings_cls: type[BaseModel],
    key: str,
    *,
    norm_pfx: str,
    norm_ignored: frozenset[str],
    case_sensitive: bool,
) -> bool:
    norm_key = _norm_case(key, case_sensitive=case_sensitive)
    if not norm_key.startswith(norm_pfx) or norm_key in norm_ignored:
        return False
    return not is_allowed_prefixed_env_key(settings_cls, key)


def validate_prefixed_environ(
    settings_cls: type[BaseModel],
    environ: Mapping[str, str],
    *,
    ignored_keys: frozenset[str] = _EMPTY_STR_SET,
) -> None:
    """Fail fast on unknown prefixed OS env keys, reporting variable names only."""
    cfg = settings_cls.model_config
    prefix = str(cfg.get("env_prefix") or "")
    if not prefix:
        return
    cs = bool(cfg.get("case_sensitive", False))
    norm_pfx = _norm_case(prefix, case_sensitive=cs)
    norm_ignored = frozenset(_norm_case(k, case_sensitive=cs) for k in ignored_keys)
    unknown = sorted(
        key
        for key in environ
        if _is_unknown_prefixed_key(
            settings_cls,
            key,
            norm_pfx=norm_pfx,
            norm_ignored=norm_ignored,
            case_sensitive=cs,
        )
    )
    if unknown:
        msg = f"Unrecognized {prefix}* environment variable(s): {', '.join(unknown)}"
        raise ValueError(msg)
