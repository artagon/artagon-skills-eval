"""Stage-1 composable persona compiler and atomic snapshot publisher (ntm-personas/v1).

Canonical source: scripts/lib/ntm_personas.py (mode 0644).
Bundled into plugins/artagon-ntm-swarm/scripts/lib/ntm_personas.py and
plugins/artagon-ntm-swarm/skills/ntm-swarm/scripts/lib/ntm_personas.py.
Requires Python 3.10+ standard library only.
"""

from __future__ import annotations

import argparse
import contextlib
import errno
import hashlib
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
from typing import Any

SCHEMA_MANIFEST = "ntm-personas/v1"
SCHEMA_COMPILED = "ntm-personas-compiled/v1"
SCHEMA_SNAPSHOT = "ntm-personas-snapshot/v1"
SCHEMA_BINDING = "ntm-personas-binding/v1"

DEFAULT_AGENTS_SPEC = "cc=1,cod=1,agy=1"
ALLOWED_KEYS = ("cc", "cod", "agy", "agyx", "cop")
LAUNCH_PERSONA_KEYS = frozenset(("cc", "cod"))

ROLE_RE = re.compile(r"\A[a-z][a-z0-9-]{0,31}\Z")
VAR_NAME_RE = re.compile(r"\A[a-z][a-z0-9_]{0,31}\Z")
MODEL_RE = re.compile(r"\A[A-Za-z0-9._@:-]{1,64}\Z")
COUNT_DIGITS_RE = re.compile(r"\A[0-9]+\Z")
HEX64_RE = re.compile(r"\A[0-9a-f]{64}\Z")
SPEC_TRIM_RE = re.compile(r"\A[\s\x1c-\x1f]+|[\s\x1c-\x1f]+\Z")

MAX_PART_BYTES = 4096
MAX_PARTS_PER_LANE = 8
MAX_LANE_BYTES = 16384
MAX_MANIFEST_BYTES = 65536
MAX_PERSONA_ENV_BYTES = 4096

PROTOCOL_LINT_RE = re.compile(
    r"fetch_inbox|macro_start_session|register_agent|send_message|acknowledge|"
    r"Agent Mail|\bACK\b|\binbox\b|ntm-swarm-event",
    re.IGNORECASE,
)

MACOS_SYSTEM_ROOT_LINKS = frozenset(("/var", "/tmp", "/etc"))


class PersonaError(Exception):
    """Deterministic user-facing validation, trust, or snapshot error."""

    def __init__(self, message: str, code: int = 1) -> None:
        super().__init__(message)
        self.message = message
        self.code = code


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256_str(text: str) -> str:
    return _sha256_bytes(text.encode("utf-8"))


def _strict_json_loads(raw: str, label: str) -> Any:
    def _no_dups(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        obj: dict[str, Any] = {}
        for key, val in pairs:
            if key in obj:
                raise PersonaError(f"{label}: duplicate JSON key '{key}'")
            obj[key] = val
        return obj

    try:
        return json.loads(raw, object_pairs_hook=_no_dups)
    except PersonaError:
        raise
    except json.JSONDecodeError as exc:
        raise PersonaError(f"{label}: invalid JSON ({exc.msg} at line {exc.lineno})") from None


def _check_text_encoding_and_controls(text: str, label: str, *, allow_empty: bool = False) -> None:
    if "\r" in text:
        raise PersonaError(f"{label}: carriage return (CR/CRLF) is forbidden; use LF newlines")
    for ch in text:
        code = ord(ch)
        if 0xD800 <= code <= 0xDFFF:
            raise PersonaError(f"{label}: invalid UTF-8 surrogate codepoint")
        if (code < 0x20 and ch not in ("\n", "\t")) or code == 0x7F:
            raise PersonaError(f"{label}: forbidden control character U+{code:04X}")
    if not allow_empty and not text.strip():
        raise PersonaError(f"{label}: persona part cannot be empty")


def _check_protocol_lint(text: str, label: str) -> None:
    match = PROTOCOL_LINT_RE.search(text)
    if match is not None:
        raise PersonaError(
            f"{label}: forbidden transport protocol token '{match.group(0)}' in persona text "
            f"(transport rules come from brief, never personas)"
        )


def _has_non_system_symlink(path: str) -> bool:
    norm = os.path.abspath(path)
    parts = [p for p in norm.split("/") if p]
    cur = ""
    for part in parts:
        cur = f"{cur}/{part}"
        if os.path.islink(cur) and cur not in MACOS_SYSTEM_ROOT_LINKS:
            return True
    return False


def _canonicalize_non_symlink_path(raw_path: str, label: str) -> str:
    if not raw_path or not os.path.isabs(raw_path):
        raise PersonaError(f"{label}: path must be absolute: {raw_path!r}")
    if _has_non_system_symlink(raw_path):
        raise PersonaError(f"{label}: symlink components are forbidden: {raw_path}")
    # Resolve system root links (/var -> /private/var on macOS) on existing prefix.
    norm = os.path.abspath(raw_path)
    missing: list[str] = []
    cur = norm
    while cur not in ("", "/") and not os.path.exists(cur):
        if os.path.islink(cur):
            raise PersonaError(f"{label}: symlink component forbidden: {cur}")
        missing.append(os.path.basename(cur))
        cur = os.path.dirname(cur)
    resolved = os.path.realpath(cur)
    for seg in reversed(missing):
        resolved = os.path.join(resolved, seg)
    return resolved


def _is_under_any(path: str, roots: set[str]) -> bool:
    clean = path.rstrip("/") or "/"
    for root in roots:
        rclean = root.rstrip("/") or "/"
        if clean == rclean or clean.startswith(rclean + "/"):
            return True
    return False


def gather_project_roots(repo_root: str) -> tuple[str, set[str]]:
    if not repo_root:
        raise PersonaError("repo_root is required")
    canon_repo = os.path.realpath(repo_root)
    roots: set[str] = {
        canon_repo,
        os.path.join(canon_repo, ".ntm", "worktrees"),
    }
    ws_env = os.environ.get("NTM_SWARM_WORKSPACE_ROOT", "").strip()
    if ws_env:
        roots.add(os.path.realpath(ws_env))
    try:
        proc = subprocess.run(
            ["git", "-C", canon_repo, "worktree", "list", "--porcelain"],
            capture_output=True,
            text=True,
            check=False,
            timeout=5,
        )
        if proc.returncode == 0:
            for line in proc.stdout.splitlines():
                if line.startswith("worktree "):
                    wt_path = line[len("worktree ") :].strip()
                    if wt_path:
                        roots.add(os.path.realpath(wt_path))
    except (OSError, subprocess.SubprocessError):
        pass
    return canon_repo, roots


def resolve_snapshot_root(
    snapshot_base: str, canon_repo: str, project_roots: set[str]
) -> tuple[str, str]:
    if not snapshot_base:
        raise PersonaError("snapshot base cannot be empty")
    for ch in snapshot_base:
        code = ord(ch)
        if code <= 0x20 or code == 0x7F or ch == "+":
            raise PersonaError(
                f"invalid snapshot base {snapshot_base!r}: whitespace, '+', and control characters are forbidden"
            )
    resolved_base = _canonicalize_non_symlink_path(snapshot_base, "snapshot base")
    if _is_under_any(resolved_base, project_roots) or any(
        _is_under_any(r, {resolved_base}) for r in project_roots
    ):
        raise PersonaError(
            f"snapshot base '{resolved_base}' must be outside the repository and git worktrees"
        )
    repo_hash = _sha256_str(canon_repo)
    return resolved_base, os.path.join(resolved_base, repo_hash)


def _open_confined_regular_file(
    base_dir: str,
    rel_segments: list[str],
    label: str,
    *,
    max_bytes: int = MAX_PART_BYTES,
    require_single_link: bool = True,
    missing_message: str | None = None,
) -> tuple[str, bytes]:
    if not rel_segments or any(
        seg in ("", ".", "..") or "/" in seg or "\x00" in seg for seg in rel_segments
    ):
        raise PersonaError(f"{label}: invalid relative path segments")
    dir_flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
    file_flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)

    fds: list[int] = []
    try:
        try:
            cur_fd = os.open(base_dir, dir_flags)
        except FileNotFoundError:
            raise PersonaError(
                missing_message or f"{label}: directory not found: {base_dir}"
            ) from None
        except OSError as exc:
            raise PersonaError(f"{label}: cannot open root '{base_dir}' ({exc.strerror})") from None
        fds.append(cur_fd)

        for seg in rel_segments[:-1]:
            try:
                nxt_fd = os.open(seg, dir_flags, dir_fd=cur_fd)
            except FileNotFoundError:
                raise PersonaError(
                    missing_message or f"{label}: missing directory '{seg}'"
                ) from None
            except OSError as exc:
                raise PersonaError(
                    f"{label}: refused directory component '{seg}' ({exc.strerror})"
                ) from None
            fds.append(nxt_fd)
            cur_fd = nxt_fd

        leaf = rel_segments[-1]
        try:
            leaf_fd = os.open(leaf, file_flags, dir_fd=cur_fd)
        except FileNotFoundError:
            raise PersonaError(
                missing_message or f"{label}: file not found: {'/'.join(rel_segments)}"
            ) from None
        except OSError as exc:
            raise PersonaError(
                missing_message or f"{label}: refused file '{leaf}' ({exc.strerror})"
            ) from None
        fds.append(leaf_fd)

        st = os.fstat(leaf_fd)
        if not stat.S_ISREG(st.st_mode):
            raise PersonaError(missing_message or f"{label}: not a regular file")
        if require_single_link and st.st_nlink != 1:
            raise PersonaError(
                f"{label}: hardlinked persona files (st_nlink={st.st_nlink}) are forbidden"
            )
        if st.st_size > max_bytes:
            raise PersonaError(
                missing_message or f"{label}: exceeds {max_bytes} bytes ({st.st_size} bytes)"
            )

        chunks: list[bytes] = []
        total = 0
        while True:
            chunk = os.read(leaf_fd, max_bytes + 1 - total)
            if not chunk:
                break
            chunks.append(chunk)
            total += len(chunk)
            if total > max_bytes:
                raise PersonaError(missing_message or f"{label}: exceeds {max_bytes} bytes")
        raw = b"".join(chunks)
        joined = os.path.join(base_dir, *rel_segments)
        canon_leaf = os.path.realpath(joined)
        canon_base = os.path.realpath(base_dir)
        if not _is_under_any(canon_leaf, {canon_base}):
            raise PersonaError(f"{label}: resolved path escaped root '{canon_base}'")
        return canon_leaf, raw
    finally:
        for fd in reversed(fds):
            with contextlib.suppress(OSError):
                os.close(fd)


def _parse_role_ref(raw_ref: str, context: str) -> tuple[str, str, str]:
    """Return (origin, role_slug, canonical_ref)."""
    if ":" in raw_ref:
        prefix, slug = raw_ref.split(":", 1)
        if prefix not in ("plugin", "user", "project"):
            raise PersonaError(
                f"{context}: invalid persona namespace '{prefix}:' in '{raw_ref}' (use plugin:, user:, or project:)"
            )
        origin = prefix
    else:
        origin = "plugin"
        slug = raw_ref
    if slug == "none":
        raise PersonaError(f"{context}: role name 'none' is reserved")
    if not ROLE_RE.match(slug):
        raise PersonaError(f"{context} must match ^[a-z][a-z0-9-]{{0,31}}$")
    return origin, slug, f"{origin}:{slug}"


def _substitute_template(
    text: str, builtins: dict[str, str], user_vars: dict[str, str], label: str
) -> str:
    out: list[str] = []
    i = 0
    n = len(text)
    while i < n:
        if text.startswith(r"\{{", i):
            out.append("{{")
            i += 3
            continue
        if text.startswith("{{", i):
            end = text.find("}}", i + 2)
            if end == -1:
                raise PersonaError(f"{label}: unclosed '{{{{' template expression")
            token = text[i + 2 : end]
            if "{{" in token or "\n" in token or "\t" in token:
                raise PersonaError(f"{label}: malformed template token '{{{{{token}}}}}'")
            if token in builtins:
                out.append(builtins[token])
            elif token.startswith("vars."):
                vname = token[len("vars.") :]
                if not VAR_NAME_RE.match(vname):
                    raise PersonaError(
                        f"{label}: invalid variable name '{vname}' in '{{{{{token}}}}}'"
                    )
                if vname not in user_vars:
                    raise PersonaError(f"{label}: undefined template variable '{{{{{token}}}}}'")
                out.append(user_vars[vname])
            else:
                raise PersonaError(f"{label}: unknown template variable '{{{{{token}}}}}'")
            i = end + 2
            continue
        out.append(text[i])
        i += 1
    return "".join(out)


def _strip_leading_h1(text: str) -> str:
    lines = text.split("\n")
    if lines and lines[0].startswith("# "):
        lines = lines[1:]
        if lines and lines[0] == "":
            lines = lines[1:]
    return "\n".join(lines).strip("\n")


def _validate_vars_dict(raw_vars: Any, label: str) -> dict[str, str]:
    if not isinstance(raw_vars, dict):
        raise PersonaError(f"{label}: vars must be a JSON object")
    out: dict[str, str] = {}
    for k, v in raw_vars.items():
        if not isinstance(k, str) or not VAR_NAME_RE.match(k):
            raise PersonaError(f"{label}: variable name '{k}' must match ^[a-z][a-z0-9_]{{0,31}}$")
        if not isinstance(v, str):
            raise PersonaError(f"{label}: variable '{k}' must have a string value")
        _check_text_encoding_and_controls(v, f"{label}.{k}", allow_empty=True)
        out[k] = v
    return out


def _validate_parts_list(raw_parts: Any, label: str) -> list[dict[str, str]]:
    if not isinstance(raw_parts, list):
        raise PersonaError(f"{label}: must be an array of part objects")
    out: list[dict[str, str]] = []
    for idx, item in enumerate(raw_parts):
        plabel = f"{label}[{idx}]"
        if not isinstance(item, dict) or len(item) != 1:
            raise PersonaError(
                f"{plabel}: part must be an object with exactly one key ('text' or 'file')"
            )
        if "text" in item:
            val = item["text"]
            if not isinstance(val, str):
                raise PersonaError(f"{plabel}.text: must be a string")
            _check_text_encoding_and_controls(val, f"{plabel}.text")
            if len(val.encode("utf-8")) > MAX_PART_BYTES:
                raise PersonaError(f"{plabel}.text: exceeds {MAX_PART_BYTES} bytes")
            out.append({"text": val})
        elif "file" in item:
            val = item["file"]
            if not isinstance(val, str) or not val:
                raise PersonaError(f"{plabel}.file: must be a non-empty relative path string")
            if val.startswith("/") or "\\" in val or "\x00" in val:
                raise PersonaError(
                    f"{plabel}.file: path must be relative to the manifest directory"
                )
            segs = val.split("/")
            if any(s in ("", ".", "..") for s in segs):
                raise PersonaError(f"{plabel}.file: non-canonical relative path '{val}'")
            out.append({"file": val})
        else:
            raise PersonaError(f"{plabel}: unknown part key (expected 'text' or 'file')")
    return out


def _validate_cli_append(raw_cli: Any, label: str) -> dict[str, list[dict[str, str]]]:
    if not isinstance(raw_cli, dict):
        raise PersonaError(f"{label}: cli_append must be an object")
    out: dict[str, list[dict[str, str]]] = {}
    for k, v in raw_cli.items():
        if k not in ALLOWED_KEYS:
            raise PersonaError(
                f"{label}: unknown CLI key '{k}' in cli_append (allowed: {', '.join(ALLOWED_KEYS)})"
            )
        out[k] = _validate_parts_list(v, f"{label}.{k}")
    return out


def _select_cli_parts(cli_map: dict[str, list[dict[str, str]]], key: str) -> list[dict[str, str]]:
    if key == "agyx":
        return list(cli_map.get("agy", [])) + list(cli_map.get("agyx", []))
    return list(cli_map.get(key, []))


def _validate_roles_array(raw_roles: Any, label: str) -> list[str]:
    if not isinstance(raw_roles, list):
        raise PersonaError(f"{label}: roles must be an array of role strings")
    seen: set[str] = set()
    out: list[str] = []
    for idx, r in enumerate(raw_roles):
        if not isinstance(r, str) or not r:
            raise PersonaError(f"{label}[{idx}]: role reference must be a non-empty string")
        _, _, cref = _parse_role_ref(r, f"{label}[{idx}]")
        if cref in seen:
            raise PersonaError(f"{label}: duplicate role reference '{cref}'")
        seen.add(cref)
        out.append(cref)
    return out


def _parse_spec_to_raw_lanes(spec: str) -> tuple[str, list[dict[str, Any]]]:
    eff_spec = spec if spec != "" else DEFAULT_AGENTS_SPEC
    items = [SPEC_TRIM_RE.sub("", s) for s in eff_spec.split(",")]
    seen_selectors: set[tuple[str, str]] = set()
    lanes: list[dict[str, Any]] = []
    canon_parts: list[str] = []

    for idx, whole in enumerate(items, start=1):
        if "#" in whole:
            item, role_expr = whole.split("#", 1)
            has_hash = True
        else:
            item, role_expr = whole, ""
            has_hash = False

        if "=" not in item:
            raise PersonaError(
                "agents spec entry must be KEY=COUNT[:MODEL] with KEY in cc, cod, agy, agyx, cop"
            )
        key, rest = item.split("=", 1)
        if key not in ALLOWED_KEYS:
            raise PersonaError(
                "agents spec entry must be KEY=COUNT[:MODEL] with KEY in cc, cod, agy, agyx, cop"
            )

        if ":" in rest:
            raw_count, model = rest.split(":", 1)
        else:
            raw_count, model = rest, ""

        base_model = model.split("@", 1)[0]
        if (key, base_model) in seen_selectors:
            if model:
                raise PersonaError(f"agents spec repeats {key} with model {model}")
            raise PersonaError(f"agents spec repeats {key}")

        if not COUNT_DIGITS_RE.match(raw_count):
            raise PersonaError(f"agents spec count for {key} must be 1-4")
        stripped_count = raw_count.lstrip("0")
        if stripped_count not in ("1", "2", "3", "4"):
            raise PersonaError(f"agents spec count for {key} must be 1-4")
        count = int(stripped_count)

        if model != "" and key == "agy":
            raise PersonaError("agy model is pinned by NTM; omit the model")
        if model != "" and not MODEL_RE.match(model):
            raise PersonaError(f"agents spec model for {key} has invalid characters")

        roles: list[str] | None = None
        canon_role_suffix = ""
        if has_hash:
            if (
                not role_expr
                or "#" in role_expr
                or role_expr.startswith("+")
                or role_expr.endswith("+")
                or "++" in role_expr
            ):
                raise PersonaError(
                    f"agents spec role for {key} must match ^[a-z][a-z0-9-]{{0,31}}$"
                )
            raw_refs = role_expr.split("+")
            parsed_refs: list[str] = []
            seen_refs: set[str] = set()
            display_refs: list[str] = []
            for rref in raw_refs:
                origin, slug, cref = _parse_role_ref(rref, f"agents spec role for {key}")
                if cref in seen_refs:
                    raise PersonaError(f"agents spec duplicate role reference '{cref}' for {key}")
                seen_refs.add(cref)
                parsed_refs.append(cref)
                display_refs.append(slug if origin == "plugin" and ":" not in rref else cref)
            roles = parsed_refs
            canon_role_suffix = "#" + "+".join(display_refs)

        seen_selectors.add((key, base_model))
        canon_parts.append(f"{key}={count}{(':' + model) if model else ''}{canon_role_suffix}")
        lanes.append(
            {
                "id": f"lane-{idx}",
                "key": key,
                "count": count,
                "model": model,
                "roles": roles,
                "append": [],
                "vars": {},
                "cli_append": {},
            }
        )

    return ",".join(canon_parts), lanes


def _parse_manifest_file(
    lanes_file: str,
    project_roots: set[str],
    canon_plugin_dir: str,
) -> tuple[str, str, bool, dict[str, Any], list[dict[str, Any]]]:
    if not lanes_file:
        raise PersonaError("--lanes-file requires a path")
    abs_file = os.path.abspath(lanes_file)
    if _has_non_system_symlink(os.path.dirname(abs_file)) or os.path.islink(abs_file):
        raise PersonaError(f"lanes file '{lanes_file}': symlinks are forbidden")
    parent_dir = os.path.realpath(os.path.dirname(abs_file))
    leaf = os.path.basename(abs_file)
    canon_path, raw_bytes = _open_confined_regular_file(
        parent_dir,
        [leaf],
        f"lanes file '{lanes_file}'",
        max_bytes=MAX_MANIFEST_BYTES,
        require_single_link=True,
    )
    try:
        raw_text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError:
        raise PersonaError(f"lanes file '{lanes_file}': invalid UTF-8") from None
    _check_text_encoding_and_controls(raw_text, f"lanes file '{lanes_file}'")
    doc = _strict_json_loads(raw_text, f"lanes file '{lanes_file}'")
    if not isinstance(doc, dict):
        raise PersonaError(f"lanes file '{lanes_file}': root must be a JSON object")

    allowed_root = {"schema", "defaults", "lanes"}
    unknown_root = set(doc.keys()) - allowed_root
    if unknown_root:
        raise PersonaError(
            f"lanes file '{lanes_file}': unknown root key(s): {', '.join(sorted(unknown_root))}"
        )
    if doc.get("schema") != SCHEMA_MANIFEST:
        raise PersonaError(f"lanes file '{lanes_file}': schema must be '{SCHEMA_MANIFEST}'")

    raw_defaults = doc.get("defaults")
    defaults: dict[str, Any] = {"roles": None, "append": [], "vars": {}, "cli_append": {}}
    if raw_defaults is not None:
        if not isinstance(raw_defaults, dict):
            raise PersonaError(f"lanes file '{lanes_file}': defaults must be an object")
        unknown_def = set(raw_defaults.keys()) - {"roles", "append", "vars", "cli_append"}
        if unknown_def:
            raise PersonaError(
                f"lanes file '{lanes_file}': unknown defaults key(s): {', '.join(sorted(unknown_def))}"
            )
        if "roles" in raw_defaults:
            defaults["roles"] = _validate_roles_array(raw_defaults["roles"], "defaults.roles")
        if "append" in raw_defaults:
            defaults["append"] = _validate_parts_list(raw_defaults["append"], "defaults.append")
        if "vars" in raw_defaults:
            defaults["vars"] = _validate_vars_dict(raw_defaults["vars"], "defaults.vars")
        if "cli_append" in raw_defaults:
            defaults["cli_append"] = _validate_cli_append(
                raw_defaults["cli_append"], "defaults.cli_append"
            )

    raw_lanes = doc.get("lanes")
    if not isinstance(raw_lanes, list) or len(raw_lanes) == 0:
        raise PersonaError(f"lanes file '{lanes_file}': lanes must be a non-empty array")

    seen_ids: set[str] = set()
    lanes: list[dict[str, Any]] = []
    for idx, item in enumerate(raw_lanes):
        llabel = f"lanes[{idx}]"
        if not isinstance(item, dict):
            raise PersonaError(f"{llabel}: must be an object")
        unknown_lane = set(item.keys()) - {
            "id",
            "key",
            "count",
            "model",
            "roles",
            "append",
            "vars",
            "cli_append",
        }
        if unknown_lane:
            raise PersonaError(f"{llabel}: unknown key(s): {', '.join(sorted(unknown_lane))}")
        lane_id = item.get("id")
        if not isinstance(lane_id, str) or lane_id == "none" or not ROLE_RE.match(lane_id):
            raise PersonaError(
                f"{llabel}.id: must match ^[a-z][a-z0-9-]{{0,31}}$ and not be 'none'"
            )
        if lane_id in seen_ids:
            raise PersonaError(f"{llabel}.id: duplicate lane id '{lane_id}'")
        seen_ids.add(lane_id)

        key = item.get("key")
        if key not in ALLOWED_KEYS:
            raise PersonaError(f"{llabel}.key: must be one of {', '.join(ALLOWED_KEYS)}")

        raw_count = item.get("count", 1)
        if (
            isinstance(raw_count, bool)
            or not isinstance(raw_count, int)
            or not (1 <= raw_count <= 4)
        ):
            raise PersonaError(f"{llabel}.count: must be an integer 1..4")

        model = item.get("model", "")
        if not isinstance(model, str):
            raise PersonaError(f"{llabel}.model: must be a string")
        if model != "" and key == "agy":
            raise PersonaError("agy model is pinned by NTM; omit the model")
        if model != "" and not MODEL_RE.match(model):
            raise PersonaError(f"{llabel}.model: invalid model characters")

        lane_roles: list[str] | None = None
        if "roles" in item:
            lane_roles = _validate_roles_array(item["roles"], f"{llabel}.roles")
        lane_append = (
            _validate_parts_list(item.get("append", []), f"{llabel}.append")
            if "append" in item
            else []
        )
        lane_vars = (
            _validate_vars_dict(item.get("vars", {}), f"{llabel}.vars") if "vars" in item else {}
        )
        lane_cli = (
            _validate_cli_append(item["cli_append"], f"{llabel}.cli_append")
            if "cli_append" in item
            else {}
        )

        lanes.append(
            {
                "id": lane_id,
                "key": key,
                "count": raw_count,
                "model": model,
                "roles": lane_roles,
                "append": lane_append,
                "vars": lane_vars,
                "cli_append": lane_cli,
            }
        )

    manifest_is_project = _is_under_any(canon_path, project_roots) and not _is_under_any(
        canon_path, {canon_plugin_dir}
    )
    return canon_path, _sha256_bytes(raw_bytes), manifest_is_project, defaults, lanes


def compile_personas(
    *,
    spec: str,
    lanes_file: str,
    plugin_personas_dir: str,
    user_personas_dir: str,
    repo_root: str,
    session: str,
    project_name: str,
    allow_project_personas: bool,
    snapshot_base: str,
) -> dict[str, Any]:
    if spec and lanes_file:
        raise PersonaError("--agents and --lanes-file are mutually exclusive")

    canon_repo, project_roots = gather_project_roots(repo_root)
    if not plugin_personas_dir or os.path.islink(plugin_personas_dir.rstrip("/")):
        raise PersonaError(
            f"plugin personas directory is missing or a symlink: {plugin_personas_dir}"
        )
    canon_plugin_dir = os.path.realpath(plugin_personas_dir)
    _, snapshot_root = resolve_snapshot_root(snapshot_base, canon_repo, project_roots)

    eff_project = project_name or os.path.basename(canon_repo)
    if "--" in session:
        eff_swarm = session.split("--", 1)[1]
    elif session:
        eff_swarm = session
    else:
        eff_swarm = eff_project

    requires_project_opt_in = False
    manifest_canon = ""
    manifest_sha = ""

    if lanes_file:
        manifest_canon, manifest_sha, manifest_is_project, defaults, raw_lanes = (
            _parse_manifest_file(lanes_file, project_roots, canon_plugin_dir)
        )
        if manifest_is_project:
            requires_project_opt_in = True
            if not allow_project_personas:
                raise PersonaError(
                    f"lanes file '{lanes_file}' resolves inside the project and requires --allow-project-personas"
                )
        source_mode = "manifest"
        canon_spec_prefix = ""
    else:
        defaults = {"roles": None, "append": [], "vars": {}, "cli_append": {}}
        canon_spec_prefix, raw_lanes = _parse_spec_to_raw_lanes(spec)
        source_mode = "spec"

    manifest_dir = os.path.dirname(manifest_canon) if manifest_canon else ""
    compiled_lanes: list[dict[str, Any]] = []

    for lane in raw_lanes:
        lane_id = lane["id"]
        key = lane["key"]
        count = lane["count"]
        model = lane["model"]
        def_roles = defaults["roles"]
        lane_roles = lane["roles"]
        def_extra = list(defaults["append"]) + _select_cli_parts(defaults["cli_append"], key)
        lane_extra = list(lane["append"]) + _select_cli_parts(lane["cli_append"], key)

        # 8-row inheritance & roles: [] table (Plan §2.3.2)
        if lane_roles is None and def_roles is None:
            if def_extra or lane_extra:
                raise PersonaError(
                    f"lane '{lane_id}': append/cli_append requires at least one role (or omit append)"
                )
            eff_roles: list[str] = []
            eff_extras: list[dict[str, str]] = []
        elif lane_roles is None and def_roles == []:
            if lane_extra:
                raise PersonaError(
                    f"lane '{lane_id}': lane append/cli_append cannot be set when defaults.roles is [] and lane.roles is omitted"
                )
            eff_roles = []
            eff_extras = []
        elif lane_roles is None and def_roles is not None:
            eff_roles = list(def_roles)
            eff_extras = def_extra + lane_extra
        elif lane_roles == []:
            if lane_extra:
                raise PersonaError(
                    f"lane '{lane_id}': lane append/cli_append cannot be set when lane.roles is []"
                )
            eff_roles = []
            eff_extras = []
        else:
            assert lane_roles is not None
            eff_roles = list(lane_roles)
            eff_extras = def_extra + lane_extra

        total_parts = len(eff_roles) + len(eff_extras)
        if total_parts > MAX_PARTS_PER_LANE:
            raise PersonaError(
                f"lane '{lane_id}': {total_parts} persona parts exceeds the {MAX_PARTS_PER_LANE}-part limit"
            )

        merged_vars = {**defaults["vars"], **lane["vars"]}

        if not eff_roles:
            compiled_lanes.append(
                {
                    "id": lane_id,
                    "key": key,
                    "count": count,
                    "model": model,
                    "role": "",
                    "roles": [],
                    "sources": [],
                    "vars": merged_vars if merged_vars else {},
                    "rendered_text": "",
                    "rendered_sha256": "",
                    "bytes": 0,
                    "preview_delivery": "none",
                    "record_delivery": "brief",
                    "is_planner": False,
                }
            )
            continue

        primary_role = eff_roles[0].split(":", 1)[1]
        base_model = model.split("@", 1)[0] if model else "default"
        effort = model.split("@", 1)[1] if "@" in model else "default"
        builtins = {
            "lane": lane_id,
            "model": base_model,
            "effort": effort,
            "swarm": eff_swarm,
            "project": eff_project,
            "role": primary_role,
        }

        sources: list[dict[str, str]] = []
        rendered_blocks: list[str] = []
        multi_roles = len(eff_roles) > 1

        # 1. Resolve and render role parts left-to-right
        for cref in eff_roles:
            origin, slug = cref.split(":", 1)
            if origin == "project":
                # SOL-14: Tag project origin BEFORE path resolution!
                requires_project_opt_in = True
                if not allow_project_personas:
                    raise PersonaError(
                        f"project persona reference '{cref}' requires --allow-project-personas"
                    )
                canon_path, raw_bytes = _open_confined_regular_file(
                    canon_repo,
                    [".ntm", "personas", f"{slug}.md"],
                    f"persona '{cref}'",
                    max_bytes=MAX_PART_BYTES,
                    require_single_link=True,
                )
            elif origin == "plugin":
                canon_path, raw_bytes = _open_confined_regular_file(
                    canon_plugin_dir,
                    [f"{slug}.md"],
                    f"persona '{cref}'",
                    max_bytes=MAX_PART_BYTES,
                    require_single_link=False,
                    missing_message=(
                        f"agents spec role {slug} has no persona file "
                        f"(assets/personas/{slug}.md, a regular file of at most 4096 bytes)"
                    ),
                )
            elif origin == "user":
                if not user_personas_dir or _has_non_system_symlink(user_personas_dir):
                    raise PersonaError(
                        f"user personas directory is missing or contains symlinks: {user_personas_dir}"
                    )
                canon_user_dir = os.path.realpath(user_personas_dir)
                if _is_under_any(canon_user_dir, project_roots) and not _is_under_any(
                    canon_user_dir, {canon_plugin_dir}
                ):
                    requires_project_opt_in = True
                    if not allow_project_personas:
                        raise PersonaError(
                            f"user persona root '{canon_user_dir}' resolves inside the project and requires --allow-project-personas"
                        )
                canon_path, raw_bytes = _open_confined_regular_file(
                    canon_user_dir,
                    [f"{slug}.md"],
                    f"persona '{cref}'",
                    max_bytes=MAX_PART_BYTES,
                    require_single_link=True,
                )
            else:
                raise PersonaError(f"unsupported origin '{origin}'")

            if origin != "plugin" and _is_under_any(canon_path, project_roots):
                requires_project_opt_in = True
                if not allow_project_personas:
                    raise PersonaError(
                        f"persona '{cref}' resolves inside the project and requires --allow-project-personas"
                    )

            try:
                raw_text = raw_bytes.decode("utf-8")
            except UnicodeDecodeError:
                raise PersonaError(f"persona '{cref}': invalid UTF-8") from None
            _check_text_encoding_and_controls(raw_text, f"persona '{cref}'")
            _check_protocol_lint(raw_text, f"persona '{cref}'")

            rendered_part = _substitute_template(
                raw_text, builtins, merged_vars, f"persona '{cref}'"
            )
            _check_text_encoding_and_controls(rendered_part, f"rendered persona '{cref}'")
            _check_protocol_lint(rendered_part, f"rendered persona '{cref}'")
            if len(rendered_part.encode("utf-8")) > MAX_PART_BYTES:
                raise PersonaError(f"rendered persona '{cref}' exceeds {MAX_PART_BYTES} bytes")

            body = _strip_leading_h1(rendered_part)
            if not body.strip():
                raise PersonaError(f"persona '{cref}': body is empty after stripping heading")
            if multi_roles:
                rendered_blocks.append(f"## Role: {slug}\n\n{body}")
            else:
                rendered_blocks.append(body)

            sources.append(
                {
                    "ref": cref,
                    "origin": "project"
                    if (
                        origin == "project"
                        or (origin != "plugin" and _is_under_any(canon_path, project_roots))
                    )
                    else origin,
                    "path": canon_path,
                    "sha256": _sha256_bytes(raw_bytes),
                }
            )

        # 2. Resolve and render append / cli_append parts
        for pidx, part in enumerate(eff_extras):
            plabel = f"lane '{lane_id}' extra[{pidx}]"
            if "text" in part:
                raw_text = part["text"]
                _check_protocol_lint(raw_text, plabel)
                rendered_part = _substitute_template(raw_text, builtins, merged_vars, plabel)
                _check_text_encoding_and_controls(rendered_part, plabel)
                _check_protocol_lint(rendered_part, plabel)
                part_bytes = rendered_part.encode("utf-8")
                if len(part_bytes) > MAX_PART_BYTES:
                    raise PersonaError(f"{plabel}: rendered part exceeds {MAX_PART_BYTES} bytes")
                rendered_blocks.append(rendered_part.strip("\n"))
                sources.append(
                    {
                        "ref": f"inline:{pidx}",
                        "origin": "project" if requires_project_opt_in else "manifest",
                        "path": manifest_canon or "<inline>",
                        "sha256": _sha256_str(raw_text),
                    }
                )
            else:
                rel_file = part["file"]
                segs = rel_file.split("/")
                canon_part_path, raw_bytes = _open_confined_regular_file(
                    manifest_dir,
                    segs,
                    f"{plabel} ('{rel_file}')",
                    max_bytes=MAX_PART_BYTES,
                    require_single_link=True,
                )
                part_in_proj = _is_under_any(canon_part_path, project_roots) and not _is_under_any(
                    canon_part_path, {canon_plugin_dir}
                )
                if part_in_proj:
                    requires_project_opt_in = True
                    if not allow_project_personas:
                        raise PersonaError(
                            f"{plabel} ('{rel_file}') resolves inside the project and requires --allow-project-personas"
                        )
                try:
                    raw_text = raw_bytes.decode("utf-8")
                except UnicodeDecodeError:
                    raise PersonaError(f"{plabel} ('{rel_file}'): invalid UTF-8") from None
                _check_text_encoding_and_controls(raw_text, f"{plabel} ('{rel_file}')")
                _check_protocol_lint(raw_text, f"{plabel} ('{rel_file}')")
                rendered_part = _substitute_template(
                    raw_text, builtins, merged_vars, f"{plabel} ('{rel_file}')"
                )
                _check_text_encoding_and_controls(rendered_part, f"{plabel} ('{rel_file}')")
                _check_protocol_lint(rendered_part, f"{plabel} ('{rel_file}')")
                if len(rendered_part.encode("utf-8")) > MAX_PART_BYTES:
                    raise PersonaError(
                        f"{plabel} ('{rel_file}'): rendered part exceeds {MAX_PART_BYTES} bytes"
                    )
                rendered_blocks.append(rendered_part.strip("\n"))
                sources.append(
                    {
                        "ref": f"file:{rel_file}",
                        "origin": "project" if part_in_proj else "manifest",
                        "path": canon_part_path,
                        "sha256": _sha256_bytes(raw_bytes),
                    }
                )

        final_text = "\n\n".join(rendered_blocks) + "\n"
        final_bytes = final_text.encode("utf-8")
        if len(final_bytes) > MAX_LANE_BYTES:
            raise PersonaError(
                f"lane '{lane_id}': rendered persona is {len(final_bytes)} bytes; the limit is {MAX_LANE_BYTES}"
            )
        delivery = "launch+brief" if key in LAUNCH_PERSONA_KEYS else "brief"
        compiled_lanes.append(
            {
                "id": lane_id,
                "key": key,
                "count": count,
                "model": model,
                "role": primary_role,
                "roles": eff_roles,
                "sources": sources,
                "vars": merged_vars,
                "rendered_text": final_text,
                "rendered_sha256": _sha256_bytes(final_bytes),
                "bytes": len(final_bytes),
                "preview_delivery": delivery,
                "record_delivery": delivery,
                "is_planner": primary_role == "planner",
            }
        )

    # 3. Coalesce identical (key, base_model) entries in manifest mode & enforce 6-tuple selector equivalence
    coalesced: list[dict[str, Any]] = []
    by_selector: dict[tuple[str, str], int] = {}
    for clane in compiled_lanes:
        sel = (clane["key"], clane["model"].split("@", 1)[0] if clane["model"] else "")
        sig6 = (
            clane["model"],
            clane["role"],
            tuple(clane["roles"]),
            clane["rendered_sha256"],
            clane["preview_delivery"],
            clane["is_planner"],
        )
        if sel not in by_selector:
            entry_copy = dict(clane)
            entry_copy["_sig6"] = sig6
            by_selector[sel] = len(coalesced)
            coalesced.append(entry_copy)
        else:
            existing = coalesced[by_selector[sel]]
            if existing["_sig6"] != sig6:
                raise PersonaError(
                    f"conflicting personas or models on indistinguishable selector '{sel[0]}' "
                    f"(base model '{sel[1] or 'default'}'): 6-tuple must match byte-for-byte"
                )
            new_count = existing["count"] + clane["count"]
            if new_count > 4:
                raise PersonaError(
                    f"coalesced count for {sel[0]}{(':' + sel[1]) if sel[1] else ''} is {new_count} (max 4)"
                )
            existing["count"] = new_count

    # 4. Enforce key-level empty-vs-explicit model equivalence (ASTRA-12)
    keys_in_order: list[str] = []
    by_key: dict[str, list[dict[str, Any]]] = {}
    for c in coalesced:
        k = c["key"]
        if k not in by_key:
            keys_in_order.append(k)
            by_key[k] = []
        by_key[k].append(c)

    for k in keys_in_order:
        grp = by_key[k]
        has_empty_model = any(c["model"] == "" for c in grp)
        has_explicit_model = any(c["model"] != "" for c in grp)
        if has_empty_model and has_explicit_model:
            ref5 = (
                grp[0]["role"],
                tuple(grp[0]["roles"]),
                grp[0]["rendered_sha256"],
                grp[0]["preview_delivery"],
                grp[0]["is_planner"],
            )
            for other in grp[1:]:
                other5 = (
                    other["role"],
                    tuple(other["roles"]),
                    other["rendered_sha256"],
                    other["preview_delivery"],
                    other["is_planner"],
                )
                if other5 != ref5:
                    raise PersonaError(
                        f"cannot mix default-model and explicit-model entries on '{k}' with different personas; "
                        f"name an explicit model on every '{k}' entry or give them identical personas"
                    )

    any_persona = any(c["rendered_sha256"] != "" for c in coalesced)
    generation = ""
    if any_persona:
        gen_Basis = {
            "schema": SCHEMA_SNAPSHOT,
            "project_root": canon_repo,
            "manifest_sha256": manifest_sha,
            "entries": [
                {
                    "key": c["key"],
                    "count": c["count"],
                    "model": c["model"],
                    "role": c["role"],
                    "roles": c["roles"],
                    "sources": c["sources"],
                    "vars": c["vars"],
                    "rendered_sha256": c["rendered_sha256"],
                    "delivery": c["preview_delivery"],
                }
                for c in coalesced
            ],
        }
        generation = _sha256_str(json.dumps(gen_Basis, sort_keys=True, separators=(",", ":")))

    # 5. Build NTM_AGENT_PERSONA launch map (with :none sentinels and key-level coalescing)
    persona_env_parts: list[str] = []
    agy_has_persona = any(c["rendered_sha256"] != "" for c in by_key.get("agy", []))
    if any_persona:
        for k in keys_in_order:
            grp = by_key[k]
            grp_has_persona = any(c["rendered_sha256"] != "" for c in grp)
            has_empty_model = any(c["model"] == "" for c in grp)
            has_explicit_model = any(c["model"] != "" for c in grp)

            if not grp_has_persona:
                if k == "agyx" and agy_has_persona:
                    persona_env_parts.append("agyx:none")
                continue

            if has_empty_model and has_explicit_model:
                # Verified identical 5-tuple above -> single key-level entry
                c0 = grp[0]
                persona_env_parts.append(f"{k}:{c0['role']}@{c0['rendered_sha256']}")
            elif len(grp) == 1 and grp[0]["model"] == "":
                c0 = grp[0]
                persona_env_parts.append(f"{k}:{c0['role']}@{c0['rendered_sha256']}")
            else:
                for c in grp:
                    bm = c["model"].split("@", 1)[0]
                    if c["rendered_sha256"] != "":
                        persona_env_parts.append(f"{k}/{bm}:{c['role']}@{c['rendered_sha256']}")
                    else:
                        persona_env_parts.append(f"{k}/{bm}:none")

    persona_env = "+".join(persona_env_parts)
    if len(persona_env.encode("utf-8")) > MAX_PERSONA_ENV_BYTES:
        raise PersonaError(
            f"encoded NTM_AGENT_PERSONA is {len(persona_env.encode('utf-8'))} bytes; the limit is {MAX_PERSONA_ENV_BYTES}"
        )

    # 6. Build canonical spec string, agent flags, planner keys, and entries
    if source_mode == "manifest":
        spec_parts: list[str] = []
        for c in coalesced:
            role_part = ("#" + "+".join(c["roles"])) if c["roles"] else ""
            spec_parts.append(
                f"{c['key']}={c['count']}{(':' + c['model']) if c['model'] else ''}{role_part}"
            )
        canonical_spec = ",".join(spec_parts)
    else:
        canonical_spec = canon_spec_prefix

    expected_panes = sum(c["count"] for c in coalesced)
    agent_flags = [
        f"--{c['key']}={c['count']}{(':' + c['model']) if c['model'] else ''}" for c in coalesced
    ]
    planner_keys = [k for k in keys_in_order if all(c["is_planner"] for c in by_key[k])]

    entries_out: list[dict[str, Any]] = []
    personas_preview: list[dict[str, Any]] = []
    lane_blobs: dict[str, str] = {}

    for c in coalesced:
        has_p = c["rendered_sha256"] != ""
        entries_out.append(
            {
                "key": c["key"],
                "count": c["count"],
                "model": c["model"],
                "role": c["role"],
                "persona_sha256": c["rendered_sha256"],
                "persona_generation": generation if has_p else "",
                "persona_refs": c["roles"],
                "persona_delivery": c["record_delivery"],
            }
        )
        if has_p:
            lane_blobs[c["rendered_sha256"]] = c["rendered_text"]
            personas_preview.append(
                {
                    "key": c["key"],
                    "model": c["model"],
                    "role": c["role"],
                    "persona_sha256": c["rendered_sha256"],
                    "persona_generation": generation,
                    "persona_refs": c["roles"],
                    "sources": c["sources"],
                }
            )

    show_lanes = [
        {
            "id": c["id"],
            "key": c["key"],
            "count": c["count"],
            "model": c["model"],
            "role": c["role"],
            "roles": c["roles"],
            "sources": c["sources"],
            "vars": c["vars"],
            "rendered_sha256": c["rendered_sha256"],
            "bytes": c["bytes"],
            "delivery": c["preview_delivery"],
            "text": c["rendered_text"],
        }
        for c in compiled_lanes
    ]

    return {
        "schema": SCHEMA_COMPILED,
        "canonical_spec": canonical_spec,
        "lanes_file": manifest_canon,
        "requires_project_opt_in": requires_project_opt_in,
        "project_root": canon_repo,
        "snapshot_root": snapshot_root if any_persona else "",
        "generation": generation,
        "expected_panes": expected_panes,
        "agent_flags": agent_flags,
        "persona_env": persona_env,
        "planner_keys": planner_keys,
        "personas_preview": personas_preview,
        "entries": entries_out,
        "lane_blobs": lane_blobs,
        "show_personas": {
            "mutations": "none",
            "generation": generation,
            "snapshot_root": snapshot_root if any_persona else "",
            "lanes": show_lanes,
        },
    }


def _fsync_dir(path: str) -> None:
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def _ensure_private_dir(path: str, label: str) -> None:
    if _has_non_system_symlink(path):
        raise PersonaError(f"{label}: symlink component forbidden: {path}")
    uid = os.getuid()
    os.makedirs(path, mode=0o700, exist_ok=True)
    st = os.lstat(path)
    if not stat.S_ISDIR(st.st_mode) or stat.S_ISLNK(st.st_mode):
        raise PersonaError(f"{label}: not a regular directory: {path}")
    if st.st_uid != uid:
        raise PersonaError(f"{label}: owned by uid {st.st_uid}, expected {uid}: {path}")
    if (st.st_mode & 0o777) != 0o700:
        os.chmod(path, 0o700)
        st = os.lstat(path)
        if (st.st_mode & 0o777) != 0o700:
            raise PersonaError(f"{label}: directory permissions must be 0700: {path}")


def verify_published_generation(
    snapshot_root: str,
    generation: str,
    expected_project_root: str,
    expected_blobs: dict[str, bytes] | None = None,
) -> None:
    if not HEX64_RE.match(generation):
        raise PersonaError(f"invalid persona generation digest '{generation}'")
    if _has_non_system_symlink(snapshot_root):
        raise PersonaError(f"snapshot root contains symlink: {snapshot_root}")
    uid = os.getuid()
    gen_dir = os.path.join(snapshot_root, generation)

    for dpath, dlabel in (
        (snapshot_root, "snapshot root"),
        (gen_dir, "snapshot generation directory"),
        (os.path.join(gen_dir, "lanes"), "snapshot lanes directory"),
    ):
        try:
            st = os.lstat(dpath)
        except OSError as exc:
            raise PersonaError(
                f"{dlabel} missing or unreadable: {dpath} ({exc.strerror})"
            ) from None
        if not stat.S_ISDIR(st.st_mode) or stat.S_ISLNK(st.st_mode):
            raise PersonaError(f"{dlabel} is not a regular directory: {dpath}")
        if st.st_uid != uid:
            raise PersonaError(f"{dlabel} owned by unexpected uid {st.st_uid}: {dpath}")
        if (st.st_mode & 0o777) != 0o700:
            raise PersonaError(
                f"{dlabel} must have mode 0700 (found {oct(st.st_mode & 0o777)}): {dpath}"
            )

    if set(os.listdir(gen_dir)) != {"manifest.json", "lanes"}:
        raise PersonaError(f"snapshot generation directory has unexpected entries: {gen_dir}")

    manifest_path = os.path.join(gen_dir, "manifest.json")
    mst = os.lstat(manifest_path)
    if not stat.S_ISREG(mst.st_mode) or stat.S_ISLNK(mst.st_mode) or mst.st_uid != uid:
        raise PersonaError(f"snapshot manifest is invalid: {manifest_path}")
    if (mst.st_mode & 0o777) != 0o400:
        raise PersonaError(f"snapshot manifest must have mode 0400: {manifest_path}")
    _, mbytes = _open_confined_regular_file(
        gen_dir,
        ["manifest.json"],
        "snapshot manifest",
        max_bytes=MAX_MANIFEST_BYTES,
        require_single_link=True,
    )
    mdoc = _strict_json_loads(mbytes.decode("utf-8"), "snapshot manifest")
    if (
        not isinstance(mdoc, dict)
        or mdoc.get("schema") != SCHEMA_SNAPSHOT
        or mdoc.get("generation") != generation
        or mdoc.get("project_root") != expected_project_root
    ):
        raise PersonaError(f"snapshot manifest metadata mismatch in {manifest_path}")

    lane_hashes = mdoc.get("lane_hashes")
    if (
        not isinstance(lane_hashes, list)
        or not lane_hashes
        or not all(isinstance(h, str) and HEX64_RE.match(h) for h in lane_hashes)
    ):
        raise PersonaError(f"snapshot manifest lane_hashes invalid in {manifest_path}")
    if expected_blobs is not None and set(lane_hashes) != set(expected_blobs.keys()):
        raise PersonaError(
            "existing snapshot generation has different lane_hashes than compiled output"
        )

    lanes_dir = os.path.join(gen_dir, "lanes")
    expected_files = {f"{h}.md" for h in lane_hashes}
    if set(os.listdir(lanes_dir)) != expected_files:
        raise PersonaError(f"snapshot lanes directory file set mismatch in {lanes_dir}")

    for h in lane_hashes:
        fpath = os.path.join(lanes_dir, f"{h}.md")
        fst = os.lstat(fpath)
        if not stat.S_ISREG(fst.st_mode) or stat.S_ISLNK(fst.st_mode) or fst.st_uid != uid:
            raise PersonaError(f"snapshot lane file invalid: {fpath}")
        if (fst.st_mode & 0o777) != 0o400:
            raise PersonaError(f"snapshot lane file must have mode 0400: {fpath}")
        _, lbytes = _open_confined_regular_file(
            lanes_dir,
            [f"{h}.md"],
            f"snapshot lane {h}",
            max_bytes=MAX_LANE_BYTES,
            require_single_link=True,
        )
        if _sha256_bytes(lbytes) != h:
            raise PersonaError(f"snapshot lane SHA-256 mismatch in {fpath}")
        if expected_blobs is not None and lbytes != expected_blobs[h]:
            raise PersonaError(f"snapshot lane byte mismatch in {fpath}")


def _cleanup_staging_dir(tmp_dir: str) -> None:
    if not os.path.lexists(tmp_dir):
        return
    for root, dirs, files in os.walk(tmp_dir, topdown=False, followlinks=False):
        for fname in files:
            p = os.path.join(root, fname)
            try:
                if not os.path.islink(p):
                    os.chmod(p, 0o600)
                os.unlink(p)
            except OSError:
                pass
        for dname in dirs:
            dp = os.path.join(root, dname)
            try:
                if not os.path.islink(dp):
                    os.chmod(dp, 0o700)
                os.rmdir(dp)
            except OSError:
                pass
    try:
        os.chmod(tmp_dir, 0o700)
        os.rmdir(tmp_dir)
    except OSError:
        pass


def publish_compiled(
    compiled: dict[str, Any], *, run_id: str = "", session: str = "", binding_dir: str = ""
) -> dict[str, str]:
    generation = compiled.get("generation", "")
    snapshot_root = compiled.get("snapshot_root", "")
    project_root = compiled.get("project_root", "")
    lane_blobs_str: dict[str, str] = compiled.get("lane_blobs", {})

    if not generation:
        return {"published": "none", "generation": "", "snapshot_root": "", "binding_file": ""}

    canon_repo, project_roots = gather_project_roots(project_root)
    if _is_under_any(snapshot_root, project_roots):
        raise PersonaError(f"snapshot root '{snapshot_root}' cannot lie inside project roots")

    base_dir = os.path.dirname(snapshot_root)
    _ensure_private_dir(base_dir, "snapshot base")
    _ensure_private_dir(snapshot_root, "project snapshot root")

    expected_blobs = {h: txt.encode("utf-8") for h, txt in lane_blobs_str.items()}
    manifest_payload = {
        "schema": SCHEMA_SNAPSHOT,
        "generation": generation,
        "project_root": canon_repo,
        "lane_hashes": sorted(expected_blobs.keys()),
        "entries": compiled.get("entries", []),
    }
    manifest_bytes = (json.dumps(manifest_payload, indent=2, sort_keys=True) + "\n").encode("utf-8")

    gen_dir = os.path.join(snapshot_root, generation)
    tmp_dir = tempfile.mkdtemp(prefix=f".tmp.{os.getpid()}.", dir=snapshot_root)
    try:
        os.chmod(tmp_dir, 0o700)
        lanes_dir = os.path.join(tmp_dir, "lanes")
        os.mkdir(lanes_dir, 0o700)
        os.chmod(lanes_dir, 0o700)

        for sha, data in sorted(expected_blobs.items()):
            lpath = os.path.join(lanes_dir, f"{sha}.md")
            fd = os.open(lpath, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            try:
                os.write(fd, data)
                os.fsync(fd)
                os.fchmod(fd, 0o400)
            finally:
                os.close(fd)
        _fsync_dir(lanes_dir)

        mpath = os.path.join(tmp_dir, "manifest.json")
        mfd = os.open(mpath, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            os.write(mfd, manifest_bytes)
            os.fsync(mfd)
            os.fchmod(mfd, 0o400)
        finally:
            os.close(mfd)
        _fsync_dir(tmp_dir)

        try:
            os.rename(tmp_dir, gen_dir)
            _fsync_dir(snapshot_root)
        except OSError as exc:
            if exc.errno in (errno.EEXIST, errno.ENOTEMPTY, errno.EACCES) and os.path.lexists(
                gen_dir
            ):
                _cleanup_staging_dir(tmp_dir)
                verify_published_generation(snapshot_root, generation, canon_repo, expected_blobs)
            else:
                raise PersonaError(
                    f"failed to publish persona snapshot '{gen_dir}' ({exc.strerror})"
                ) from None
        else:
            verify_published_generation(snapshot_root, generation, canon_repo, expected_blobs)
    finally:
        if os.path.lexists(tmp_dir):
            _cleanup_staging_dir(tmp_dir)

    binding_file = ""
    if run_id:
        if not re.match(r"\Arun-[0-9]+-[0-9a-f]+\Z", run_id):
            raise PersonaError(f"invalid run_id '{run_id}' for binding receipt")
        eff_binding_dir = binding_dir or os.path.join(
            os.environ.get("XDG_STATE_HOME") or os.path.expanduser("~/.local/state"),
            "artagon",
            "ntm-swarm",
            "bindings",
        )
        resolved_bdir = _canonicalize_non_symlink_path(eff_binding_dir, "binding receipt directory")
        if _is_under_any(resolved_bdir, project_roots):
            raise PersonaError(
                f"binding receipt directory '{resolved_bdir}' must be outside project roots"
            )
        _ensure_private_dir(resolved_bdir, "binding receipt directory")
        binding_file = os.path.join(resolved_bdir, f"{run_id}.json")
        receipt = {
            "schema": SCHEMA_BINDING,
            "run_id": run_id,
            "session": session,
            "project_root": canon_repo,
            "persona_snapshot_root": snapshot_root,
            "persona_generation": generation,
        }
        rbytes = (json.dumps(receipt, indent=2, sort_keys=True) + "\n").encode("utf-8")
        fd, rtmp = tempfile.mkstemp(prefix=f".{run_id}.", dir=resolved_bdir)
        try:
            os.write(fd, rbytes)
            os.fsync(fd)
            os.fchmod(fd, 0o400)
            os.close(fd)
            fd = -1
            if os.path.lexists(binding_file):
                os.chmod(binding_file, 0o600)
            os.replace(rtmp, binding_file)
            _fsync_dir(resolved_bdir)
        finally:
            if fd != -1:
                with contextlib.suppress(OSError):
                    os.close(fd)
            if os.path.lexists(rtmp):
                try:
                    os.chmod(rtmp, 0o600)
                    os.unlink(rtmp)
                except OSError:
                    pass

    return {
        "published": "ok",
        "generation": generation,
        "snapshot_root": snapshot_root,
        "binding_file": binding_file,
    }


def _default_user_personas_dir() -> str:
    explicit = os.environ.get("NTM_PERSONAS_USER_DIR", "").strip()
    if explicit:
        return explicit
    xdg = os.environ.get("XDG_CONFIG_HOME", "").strip() or os.path.expanduser("~/.config")
    return os.path.join(xdg, "agents", "personas")


def _default_snapshot_base() -> str:
    explicit = os.environ.get("NTM_SWARM_SNAPSHOT_BASE", "").strip()
    if explicit:
        return explicit
    xdg = os.environ.get("XDG_STATE_HOME", "").strip() or os.path.expanduser("~/.local/state")
    return os.path.join(xdg, "artagon", "ntm-swarm", "personas")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="ntm_personas.py", add_help=True)
    sub = parser.add_subparsers(dest="subcommand", required=True)

    p_compile = sub.add_parser("compile")
    p_compile.add_argument("--spec", default="")
    p_compile.add_argument("--lanes-file", default="")
    p_compile.add_argument("--plugin-personas-dir", required=True)
    p_compile.add_argument("--user-personas-dir", default="")
    p_compile.add_argument("--repo-root", required=True)
    p_compile.add_argument("--session", default="")
    p_compile.add_argument("--project-name", default="")
    p_compile.add_argument("--allow-project-personas", action="store_true")
    p_compile.add_argument("--snapshot-base", default="")
    p_compile.add_argument(
        "--output-mode", choices=("full", "entries", "flags", "canonical-spec"), default="full"
    )

    p_publish = sub.add_parser("publish")
    p_publish.add_argument("--compiled-file", required=True)
    p_publish.add_argument("--run-id", default="")
    p_publish.add_argument("--session", default="")
    p_publish.add_argument("--binding-dir", default="")

    p_verify = sub.add_parser("verify")
    p_verify.add_argument("--snapshot-root", required=True)
    p_verify.add_argument("--generation", required=True)
    p_verify.add_argument("--repo-root", required=True)

    p_norm_base = sub.add_parser("resolve-snapshot-root")
    p_norm_base.add_argument("--snapshot-base", default="")
    p_norm_base.add_argument("--repo-root", required=True)

    try:
        args = parser.parse_args(argv)
        if args.subcommand == "compile":
            compiled = compile_personas(
                spec=args.spec,
                lanes_file=args.lanes_file,
                plugin_personas_dir=args.plugin_personas_dir,
                user_personas_dir=args.user_personas_dir or _default_user_personas_dir(),
                repo_root=args.repo_root,
                session=args.session,
                project_name=args.project_name,
                allow_project_personas=args.allow_project_personas,
                snapshot_base=args.snapshot_base or _default_snapshot_base(),
            )
            if args.output_mode == "entries":
                sys.stdout.write(json.dumps(compiled["entries"], separators=(",", ":")) + "\n")
            elif args.output_mode == "flags":
                lines = [str(compiled["expected_panes"]), *compiled["agent_flags"]]
                sys.stdout.write("\n".join(lines) + "\n")
            elif args.output_mode == "canonical-spec":
                sys.stdout.write(compiled["canonical_spec"] + "\n")
            else:
                sys.stdout.write(json.dumps(compiled, separators=(",", ":")) + "\n")
            return 0

        if args.subcommand == "publish":
            if args.compiled_file == "-":
                raw = sys.stdin.read()
            else:
                with open(args.compiled_file, encoding="utf-8") as fh:
                    raw = fh.read()
            compiled_doc = _strict_json_loads(raw, "compiled personas")
            res = publish_compiled(
                compiled_doc,
                run_id=args.run_id,
                session=args.session,
                binding_dir=args.binding_dir,
            )
            sys.stdout.write(json.dumps(res, separators=(",", ":")) + "\n")
            return 0

        if args.subcommand == "verify":
            canon_repo, project_roots = gather_project_roots(args.repo_root)
            if _is_under_any(args.snapshot_root, project_roots):
                raise PersonaError(
                    f"snapshot root '{args.snapshot_root}' lies inside project roots"
                )
            verify_published_generation(args.snapshot_root, args.generation, canon_repo)
            sys.stdout.write('{"verified":true}\n')
            return 0

        if args.subcommand == "resolve-snapshot-root":
            canon_repo, project_roots = gather_project_roots(args.repo_root)
            _, sroot = resolve_snapshot_root(
                args.snapshot_base or _default_snapshot_base(), canon_repo, project_roots
            )
            sys.stdout.write(sroot + "\n")
            return 0

        return 2
    except PersonaError as exc:
        sys.stderr.write(f"ntm_swarm: error: {exc.message}\n")
        return exc.code
    except Exception as exc:
        sys.stderr.write(f"ntm_swarm: error: unexpected persona compiler failure: {exc}\n")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
