"""Sole import site of official agentskills.io `skills-ref` producing frozen SkillFrontmatter."""

from __future__ import annotations

import re
import sys
import unicodedata
from collections.abc import Callable, Iterator, Mapping
from inspect import getattr_static
from pathlib import Path
from types import MemberDescriptorType
from typing import Annotated, Final, TypeGuard

import yaml
from expression import NOTHING, Error, Ok, Some, option
from pydantic import Field, ValidationError
from rpds import HashTrieMap
from skills_ref import parser as sr_parser
from skills_ref import validator as sr_validator

from artagon_eval_core import domain as _d
from artagon_eval_core.domain.primitives import SKILL_ID_PATTERN
from artagon_eval_core.ports.effects import SecretScrubberPort as _Scrub
from artagon_eval_core.runtime.redact import SecretVault

type _Pos = tuple[int | None, int | None]
type _RK = tuple[str, str]
type _Err = _d.SchemaUsageError
type _Flags = HashTrieMap[str, bool]
type _RawMap = dict[str, object]
type _ObjMap = Mapping[str, object]
type _Rel = _d.RelativeRepoPath | None

_SPEC_TUP: Final = ("name", "description", "license", "compatibility", "metadata", "allowed-tools")
STANDARD_SPEC_KEYS: Final[frozenset[str]] = frozenset(_SPEC_TUP)
HOST_BOOL_EXTENSION_KEYS: Final = frozenset(("disable-model-invocation", "user-invocable"))
_MISSING: Final[object] = object()
_BAD_SY: Final[str] = "Invalid StrictYAML structure"
_DELIM_RE: Final[re.Pattern[str]] = re.compile(r"^---[ \t]*\r?\n?$")
_XML_S: Final[str] = (
    ":A-Za-z_\u00c0-\u00d6\u00d8-\u00f6\u00f8-\u02ff\u0370-\u037d\u037f-\u1fff"
    "\u200c-\u200d\u2070-\u218f\u2c00-\u2fef\u3001-\ud7ff\uf900-\ufdcf\ufdf0-\ufffd\U00010000-\U000effff"
)
_XML_NAME: Final[str] = rf"[{_XML_S}][{_XML_S}\-.0-9\u00b7\u0300-\u036f\u203f-\u2040]*"
_XML_TAG_RE: Final[re.Pattern[str]] = re.compile(
    rf"""<(?:/{_XML_NAME}\s*|{_XML_NAME}(?:\s+{_XML_NAME}\s*=\s*(?:"[^"]*"|'[^']*'))*\s*/?)>"""
    rf"|<!--[\s\S]*?-->|<\?{_XML_NAME}(?:\s[\s\S]*?)?\?>|<!\[CDATA\[[\s\S]*?\]\]>"
)
_DEF_RK: Final[_RK] = ("agentskills_spec_invalid", "validation_code")
_PARSE_RK: Final[_RK] = ("skill_frontmatter_invalid", "parse_reason")
_ASCII_RK: Final[_RK] = ("skill_id_ascii_policy", "validation_code")
_C_PARSE: Final[_d.RedactedStr] = _d.static_redacted_literal("frontmatter_parse_error")
_C_META_VAL: Final[_d.RedactedStr] = _d.static_redacted_literal("metadata_non_scalar_value")
_C_BOOL: Final[_d.RedactedStr] = _d.static_redacted_literal("invalid_host_extension_bool")
_C_UNKNOWN: Final[_d.RedactedStr] = _d.static_redacted_literal("unexpected_frontmatter_fields")
_C_XML: Final[_d.RedactedStr] = _d.static_redacted_literal("description_contains_xml")
_C_ASCII: Final[_d.RedactedStr] = _d.static_redacted_literal("non_ascii_skill_id")
_C_SPEC: Final[_d.RedactedStr] = _d.static_redacted_literal("agentskills_spec_violation")


class SkillFrontmatter(_d.FrozenModel):
    """Frozen Tier-0 agentskills.io manifest produced exclusively by spec_adapter."""

    name: _d.SkillId
    description: Annotated[str, Field(min_length=1, max_length=1024)]
    license: _d.NullableOption[_d.NonEmptyStr] = NOTHING
    compatibility: _d.NullableOption[Annotated[str, Field(min_length=1, max_length=500)]] = NOTHING
    allowed_tools: tuple[_d.NonEmptyStr, ...] = ()
    metadata: _d.PersistentMap[str, str] = Field(default_factory=_d.empty_persistent_map)
    disable_model_invocation: _d.NullableOption[bool] = NOTHING
    user_invocable: _d.NullableOption[bool] = NOTHING
    body_markdown: str
    skill_dir: Path
    skill_rel_dir: _d.NullableOption[_d.RelativeRepoPath] = NOTHING


def _err(sc: _Scrub, c: _d.RedactedStr, m: str, p: _Pos = (None, None), rk: _RK = _DEF_RK) -> _Err:
    d: dict[str, _d.RedactedJsonValue] = {rk[1]: c}
    d.update((k, v) for k, v in (("line", p[0]), ("column", p[1])) if v is not None)
    return _d.SchemaUsageError(reason_code=rk[0], message=sc.scrub(m), details=HashTrieMap(d))


def _read_skill_markdown(skill_dir: Path) -> _d.EvalResult[str]:
    if not (skill_md := skill_dir / "SKILL.md").is_file():
        msg = _d.static_redacted_literal("SKILL.md not found in target skill directory")
        return Error(_d.SchemaUsageError(reason_code="skill_md_missing", message=msg))
    try:
        return Ok(skill_md.read_text(encoding="utf-8").lstrip("\ufeff"))
    except (OSError, UnicodeDecodeError):
        msg = _d.static_redacted_literal("Failed to read SKILL.md as UTF-8")
        return Error(_d.SchemaUsageError(reason_code="skill_md_unreadable", message=msg))


def _split_frontmatter_lines(raw: str, sc: _Scrub) -> _d.EvalResult[tuple[str, str]]:
    lines = raw.splitlines(keepends=True)
    if not lines or not lines[0].endswith(("\n", "\r")) or not _DELIM_RE.match(lines[0]):
        return Error(_err(sc, _C_PARSE, "Missing standalone opening '---'", (1, 1), _PARSE_RK))
    for idx in range(1, len(lines)):
        if _DELIM_RE.match(lines[idx]) is not None:
            return Ok(("".join(lines[1:idx]), "".join(lines[idx + 1 :]).strip()))
    return Error(_err(sc, _C_PARSE, "Missing standalone closing '---'", (len(lines), 1), _PARSE_RK))


def _ev_pos(ev: yaml.Event) -> tuple[int, int]:
    return (2, 1) if ev.start_mark is None else (ev.start_mark.line + 2, ev.start_mark.column + 1)


def _is_plain_bool(ev: yaml.Event) -> TypeGuard[yaml.ScalarEvent]:
    return isinstance(ev, yaml.ScalarEvent) and ev.style is None and ev.value in ("true", "false")


def _skip_val(first: yaml.Event, events: Iterator[yaml.Event]) -> None:
    st, en = (yaml.MappingStartEvent, yaml.SequenceStartEvent), yaml.MappingEndEvent
    if d := int(isinstance(first, st)):
        for ev in events:
            if (d := d + isinstance(ev, st) - isinstance(ev, (en, yaml.SequenceEndEvent))) == 0:
                return


def _check_meta(f: yaml.Event, evs: Iterator[yaml.Event], sc: _Scrub) -> _Err | None:
    if not isinstance(f, yaml.MappingStartEvent):
        return _err(sc, _C_SPEC, "Metadata must be a mapping", _ev_pos(f))
    for ev in evs:
        if isinstance(ev, yaml.MappingEndEvent):
            return None
        if not (isinstance(v := next(evs), yaml.ScalarEvent) and isinstance(ev, yaml.ScalarEvent)):
            return _err(sc, _C_META_VAL, "Metadata values must be scalar", _ev_pos(v))
    return None


def _scan_root_map(events: Iterator[yaml.Event], sc: _Scrub) -> _d.EvalResult[_Flags]:
    flags: dict[str, bool] = {}
    for key_ev in events:
        if isinstance(key_ev, yaml.MappingEndEvent):
            return _d.Ok(HashTrieMap(flags))
        val_ev, key = next(events), key_ev.value if isinstance(key_ev, yaml.ScalarEvent) else None
        if key in HOST_BOOL_EXTENSION_KEYS:
            if not _is_plain_bool(val_ev):
                return _d.Error(_err(sc, _C_BOOL, "Host flag must be boolean", _ev_pos(val_ev)))
            flags[key] = val_ev.value == "true"
        elif key == "metadata":
            if (meta_err := _check_meta(val_ev, events, sc)) is not None:
                return _d.Error(meta_err)
        else:
            _skip_val(val_ev, events)
    return _d.Ok(HashTrieMap(flags))


def _inspect_yaml_events(fm: str, sc: _Scrub) -> _d.EvalResult[_Flags]:
    try:
        evs = iter(yaml.parse(fm, Loader=yaml.BaseLoader))
        _, doc_ev = next(evs), next(evs)
        root = next(evs) if isinstance(doc_ev, yaml.DocumentStartEvent) else doc_ev
        if not isinstance(root, yaml.MappingStartEvent):
            return _d.Error(_err(sc, _C_PARSE, "Expected YAML mapping", _ev_pos(root), _PARSE_RK))
        return _scan_root_map(evs, sc)
    except yaml.YAMLError as exc:
        return _d.Error(_err(sc, _C_PARSE, "Invalid YAML syntax", _sy_pos(exc, 2), _PARSE_RK))


def _attr(o: object, k: str, default: object = None) -> object:
    prev = sys.exception()
    try:
        return getattr(o, k)
    except AttributeError as e:
        st = getattr_static(o, k, _MISSING)
        if type(e) is AttributeError and (st is _MISSING or isinstance(st, MemberDescriptorType)):
            c = (type(e.name) is str and e.name == k, not e.__dict__, e.__cause__ is None)
            if all((*c, e.__context__ is prev, e.obj is o)):
                return default
        raise


def _resolve_sy() -> Callable[..., object] | None:
    sy = _attr(sr_parser, "strictyaml")
    fn, err = (None, None) if sy is None else (_attr(sy, "load"), _attr(sy, "YAMLError"))
    return fn if callable(fn) and isinstance(err, type) and issubclass(err, Exception) else None


def _mark_pos(mk: object, off: int) -> _Pos:
    ln, col = _attr(mk, "line"), _attr(mk, "column")
    row = ln + off if type(ln) is int and ln >= 0 else None
    return (row, col + 1 if type(col) is int and col >= 0 else None)


def _sy_pos(exc: BaseException, off: int = 1) -> _Pos:
    seen: set[int] = set()
    cur: object = exc
    try:
        while cur is not None and id(cur) not in seen:
            seen.add(id(cur))
            for attr in ("problem_mark", "context_mark"):
                mk = _attr(cur, attr)
                if mk is not None and (p := _mark_pos(mk, off)) != (None, None):
                    return p
            cur = _attr(cur, "__context__")
    except Exception:  # noqa: BLE001
        return (None, None)
    return (None, None)


def _raw_map(v: object) -> TypeGuard[_RawMap]:
    return isinstance(v, dict) and all(isinstance(k, str) for k in v)


def _run_sr(src: str, off: int, sc: _Scrub) -> _d.EvalResult[_RawMap]:
    try:
        if (load_fn := _resolve_sy()) is None:
            return Error(_err(sc, _C_PARSE, "StrictYAML parser unavailable", rk=_PARSE_RK))
        if not _raw_map(raw := _attr(load_fn(src), "data", _MISSING)):
            return Error(_err(sc, _C_PARSE, _BAD_SY, rk=_PARSE_RK))
        out = dict(raw)
        if isinstance(meta := out.get("metadata"), Mapping):
            out["metadata"] = {str(k): str(v) for k, v in meta.items()}
        res: _d.EvalResult[_RawMap] = Ok(out)
    except Exception as exc:  # noqa: BLE001
        return Error(_err(sc, _C_PARSE, _BAD_SY, _sy_pos(exc, off), _PARSE_RK))
    return res


def _sr_parse_embedded(fm: str, sc: _Scrub) -> _d.EvalResult[_RawMap]:
    return _run_sr(fm, 2, sc)


def _sr_parse(fm: str, sc: _Scrub) -> _d.EvalResult[_RawMap]:
    sep = "" if not fm or fm.endswith(("\n", "\r")) else "\n"
    return _sr_parse_embedded(fm, sc) if "---" in fm else _run_sr(f"\n{fm}{sep}", 1, sc)


def _host_flag(v: object, ast_val: bool | None) -> bool | None:
    ok = isinstance(v, str) and ast_val is not None and v == ("true" if ast_val else "false")
    return v if isinstance(v, bool) else (ast_val if ok else None)


def _reconcile(m: _ObjMap, af: _Flags, sc: _Scrub) -> _d.EvalResult[tuple[_RawMap, _Flags]]:
    if m.keys() - (STANDARD_SPEC_KEYS | HOST_BOOL_EXTENSION_KEYS):
        return Error(_err(sc, _C_UNKNOWN, "Unexpected fields in frontmatter"))
    fl = {k: _host_flag(m[k], af.get(k)) for k in HOST_BOOL_EXTENSION_KEYS & m.keys()}
    if None in fl.values():
        return Error(_err(sc, _C_BOOL, "Host flag must be unquoted boolean"))
    hm = HashTrieMap({k: v for k, v in fl.items() if v is not None})
    return Ok(({k: v for k, v in m.items() if k in STANDARD_SPEC_KEYS}, hm))


def _str_map(v: object) -> TypeGuard[Mapping[str, str]]:
    return isinstance(v, Mapping) and all(isinstance(x, str) for kv in v.items() for x in kv)


def _check_spec(proj: _ObjMap, skill_dir: Path, sc: _Scrub) -> _Err | None:
    if sr_validator.validate_metadata(proj, skill_dir=skill_dir):
        return _err(sc, _C_SPEC, "Failed agentskills.io specification check")
    if isinstance(desc := proj.get("description"), str) and _XML_TAG_RE.search(desc) is not None:
        return _err(sc, _C_XML, "Description must not contain XML tags")
    if not all(isinstance(proj.get(k, ""), str) for k in ("license", "allowed-tools")):
        return _err(sc, _C_SPEC, "Optional field must be a string")
    if "metadata" in proj and not _str_map(proj["metadata"]):
        return _err(sc, _C_SPEC, "Metadata must be a string-to-string mapping")
    return None


def _to_fm(m: _ObjMap, fl: _Flags, body: str, d: Path, rel: _Rel) -> SkillFrontmatter:
    raw_m = m.get("metadata")
    lic = Some(s) if isinstance(v := m.get("license"), str) and (s := v.strip()) else NOTHING
    cp = Some(s) if isinstance(v := m.get("compatibility"), str) and (s := v.strip()) else NOTHING
    return SkillFrontmatter(
        name=str(m.get("name", "")).strip(),
        description=str(m.get("description", "")).strip(),
        license=lic,
        compatibility=cp,
        allowed_tools=tuple(str(m.get("allowed-tools", "")).split()),
        metadata=HashTrieMap(dict(raw_m)) if _str_map(raw_m) else HashTrieMap(),
        disable_model_invocation=option.of_optional(fl.get("disable-model-invocation")),
        user_invocable=option.of_optional(fl.get("user-invocable")),
        body_markdown=body,
        skill_dir=d,
        skill_rel_dir=option.of_optional(rel),
    )


def load_and_validate_spec_tier0(
    skill_dir: Path, *, skill_rel_dir: _Rel = None, scrubber: _Scrub | None = None
) -> _d.EvalResult[SkillFrontmatter]:
    """Tier-0 validation delegating canonical agentskills.io rules to official `skills-ref`."""
    sc = SecretVault() if scrubber is None else scrubber
    s1 = _read_skill_markdown(skill_dir).bind(lambda raw: _split_frontmatter_lines(raw, sc))
    s2 = s1.bind(lambda fb: _inspect_yaml_events(fb[0], sc).map(lambda af: (fb[0], fb[1], af)))
    s3 = s2.bind(lambda t: _sr_parse(t[0], sc).map(lambda rm: (rm, t[1], t[2])))
    match s3.bind(lambda u: _reconcile(u[0], u[2], sc).map(lambda r: (r[0], r[1], u[1]))):
        case Error(err):
            return Error(err)
        case Ok((proj, host_flags, body)):
            if (spec_err := _check_spec(proj, skill_dir, sc)) is not None:
                return Error(spec_err)
    norm_name = unicodedata.normalize("NFKC", str(proj.get("name", "")).strip())
    if not (1 <= len(norm_name) <= 64) or re.fullmatch(SKILL_ID_PATTERN, norm_name) is None:
        return Error(_err(sc, _C_ASCII, "Skill name violates local ASCII policy", rk=_ASCII_RK))
    try:
        return Ok(_to_fm(proj, host_flags, body, skill_dir, skill_rel_dir))
    except ValidationError:
        return Error(_err(sc, _C_SPEC, "Frontmatter model validation failed"))
