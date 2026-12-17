#!/usr/bin/env python3
"""Lint an Agent Skill, or a plugin and all of its skills, for portable distribution.

Checks a skill against the Agent Skills spec (the six frontmatter keys and their
limits), the description budgets of Claude Code and Codex, body size, reference
depth, hidden Unicode, and likely secrets. With --plugin-dir it also checks that
the plugin manifests agree on name and version, and reviews every MCP server
declaration (.mcp.json, mcp.json, gemini-extension.json, apm.yml).

Usage:
  lint_skill.py SKILL_DIR [SKILL_DIR ...]
  lint_skill.py --plugin-dir PLUGIN_DIR
  options: --json  machine-readable output
           --strict  treat warnings as errors in the exit status
           --upload  enforce the upload-surface rules (reserved names, one SKILL.md, size) as errors

Exit status: 0 no errors, 1 errors (or warnings with --strict), 2 usage error.
Stdlib only; PyYAML is used when present for frontmatter and apm.yml.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

try:  # PyYAML is optional.
    import yaml  # type: ignore
except ImportError:  # pragma: no cover - exercised only without PyYAML
    yaml = None

SPEC_KEYS = {"name", "description", "license", "compatibility", "metadata", "allowed-tools"}
CLAUDE_CODE_KEYS = {
    "when_to_use",
    "argument-hint",
    "arguments",
    "disable-model-invocation",
    "user-invocable",
    "context",
    "agent",
    "background",
    "paths",
    "model",
    "hooks",
}
NAME_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
XML_TAG_RE = re.compile(r"<\/?[A-Za-z][\w:-]*(?:\s[^<>]*)?>")
FIRST_SECOND_PERSON_RE = re.compile(r"(^|[.!?]\s+)(I|I'm|I'll|We|You|You'll|You can)\b")
EXCLUSION_RE = re.compile(r"\b(do not use|don't use|not for|never use for)\b", re.IGNORECASE)
MD_LINK_RE = re.compile(r"\[[^\]]*\]\(([^)\s]+)\)")

DESCRIPTION_MAX = 1024
CLAUDE_LISTING_MAX = 1536
TRIGGER_PAYLOAD = 200
COMPATIBILITY_MAX = 500
NAME_MAX = 64
BODY_LINES_MAX = 500
BODY_TOKENS_MAX = 5000
CLAUDE_API_BYTES_MAX = 30 * 1024 * 1024
OPENAI_FILES_MAX = 500
TEXT_SUFFIXES = {
    ".md",
    ".txt",
    ".json",
    ".yaml",
    ".yml",
    ".toml",
    ".py",
    ".sh",
    ".js",
    ".ts",
    ".html",
}
ALLOWED_EVAL_JSON = {
    "evals.json",
    "trigger-evals.json",
    "execution-evals.json",
    "tasks.skillopt.json",
}
EVAL_CASE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]*$")
TODO_PLACEHOLDER_RE = re.compile(r"\bTODO\b")
CONTRACT_V1 = "artagon/skill-evals/v1"
CONTRACT_V2 = "artagon/skill-evals/v2"
DEFAULT_EVAL_CONTRACT_VERSION = CONTRACT_V1
DEFAULT_ACCEPTED_CONTRACT_VERSIONS: tuple[str, ...] = (CONTRACT_V1, CONTRACT_V2)
DEFAULT_EVAL_TIER = "plan"
DEFAULT_EVAL_RUBRIC_VERSION = "plan-v1"
DEFAULT_EXECUTION_RUBRIC_VERSION = "execution-v1"
SPLIT_ALIASES: dict[str, str] = {
    "train": "train",
    "development": "train",
    "val": "val",
    "selection": "val",
    "test": "test",
    "holdout": "test",
}
_JSON_LOAD_FAILED = object()


def normalize_split(value: Any) -> str | None:
    return SPLIT_ALIASES.get(value) if isinstance(value, str) else None


def _build_non_activation_re(skill_name: str) -> re.Pattern[str]:
    esc = re.escape(skill_name)
    skill_token = rf"(?:`{esc}`|\b{esc}\b)"
    skill_np = (
        rf"(?:(?:\b(?:the|this|that)\s+)?(?:\b(?:target|current)\s+)?(?:{skill_token}\s+)?\bskill\b"
        rf"|(?:\b(?:the|this|that)\s+)?{skill_token})"
    )
    neg_aux = (
        r"(?:(?:should|must|would|could|can|may|might|will|does|do|did)\s+not"
        r"|(?:shouldn|mustn|wouldn|couldn|can|won|doesn|don|didn)'t|cannot|never)"
    )
    return re.compile(
        rf"{skill_np}\s+{neg_aux}\s+(?:(?:activate|trigger)s?\b|be\s+(?:activated|triggered|invoked|loaded)\b)"
        rf"|{skill_np}\s+(?:declines?|refuses?)\s+to\s+(?:activate|trigger|load|invoke)\b"
        rf"|\b(?:(?:declines?|refuses?)\s+to|{neg_aux})\s+(?:activate|trigger|invoke|load)s?\s+{skill_np}",
        re.IGNORECASE,
    )


NON_ACTIVATION_RE = _build_non_activation_re("skill")

HIDDEN_CHARS = (
    [chr(c) for c in range(0x202A, 0x202F)]  # bidi embedding / override
    + [chr(c) for c in range(0x2066, 0x206A)]  # bidi isolates
    + ["\u200b", "\u200c", "\u200d", "\u2060", "\u00ad"]  # zero width, soft hyphen
)
TAG_CHAR_RANGE = (0xE0000, 0xE007F)

SECRET_PATTERNS = [
    ("OpenAI-style key", re.compile(r"\bsk-(?:proj-|ant-)?[A-Za-z0-9_-]{20,}")),
    (
        "GitHub token",
        re.compile(r"\b(?:ghp|gho|ghs|ghu|ghr)_[A-Za-z0-9]{30,}|\bgithub_pat_[A-Za-z0-9_]{40,}"),
    ),
    ("AWS access key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("Slack token", re.compile(r"\bxox[abposr]-[A-Za-z0-9-]{10,}")),
    ("Google API key", re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b")),
    ("private key", re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH |PGP )?PRIVATE KEY-----")),
]
PLACEHOLDER_RE = re.compile(
    r"\$\{[^}]+\}|\$[A-Z_][A-Z0-9_]*|<[^>]+>|YOUR[_-]|EXAMPLE|xxxx", re.IGNORECASE
)
LOOPBACK_HOSTS = {"localhost", "127.0.0.1", "::1", "[::1]"}


@dataclass
class Finding:
    level: str  # ERROR, WARN, INFO
    path: str
    message: str


class Linter:
    def __init__(self, upload: bool = False) -> None:
        self.findings: list[Finding] = []
        # Rules that only the upload surfaces (Claude API, claude.ai, OpenAI hosted
        # skills) enforce are errors with --upload and warnings otherwise.
        self.upload_level = "ERROR" if upload else "WARN"
        self._json_cache: dict[Path, Any] = {}
        self._plugin_family_tracker: dict[str, tuple[str, str, Any]] | None = None
        self._plugin_prompt_digests: dict[str, tuple[str, str, Any]] | None = None
        self._plugin_task_ids: dict[str, tuple[str, str, Any]] | None = None

    def add(self, level: str, path: Path | str, message: str) -> None:
        self.findings.append(Finding(level, str(path), message))

    def _load_cached_json(self, path: Path) -> Any:
        resolved = path.resolve()
        if resolved not in self._json_cache:
            self._json_cache[resolved] = _load_json(path, self)
        return self._json_cache[resolved]

    def _resolve_skill_eval_context(
        self, skill_dir: Path, require_generated: bool | None
    ) -> tuple[bool, str, tuple[str, ...], str, str, str]:
        contract_version = DEFAULT_EVAL_CONTRACT_VERSION
        accepted_versions: tuple[str, ...] = DEFAULT_ACCEPTED_CONTRACT_VERSIONS
        evaluation_tier = DEFAULT_EVAL_TIER
        rubric_version = DEFAULT_EVAL_RUBRIC_VERSION
        execution_rubric_version = DEFAULT_EXECUTION_RUBRIC_VERSION
        resolved = skill_dir.resolve()
        for ancestor in resolved.parents:
            inventory_path = ancestor / "configs/skill_eval_inventory.json"
            if not inventory_path.is_file():
                continue
            inventory = self._load_cached_json(inventory_path)
            if isinstance(inventory, dict):
                if (
                    isinstance(inventory.get("contract_version"), str)
                    and inventory["contract_version"]
                ):
                    contract_version = inventory["contract_version"]
                raw_accepted = inventory.get("accepted_contract_versions")
                if isinstance(raw_accepted, list) and raw_accepted:
                    parsed_acc = tuple(v for v in raw_accepted if isinstance(v, str) and v)
                    if parsed_acc:
                        accepted_versions = parsed_acc
                elif (
                    isinstance(inventory.get("contract_version"), str)
                    and inventory["contract_version"]
                ):
                    accepted_versions = (inventory["contract_version"],)
                rubric_rel = inventory.get("rubric")
                if isinstance(rubric_rel, str) and rubric_rel:
                    rubric_path = ancestor / rubric_rel
                    if rubric_path.is_file():
                        rubric = self._load_cached_json(rubric_path)
                        if isinstance(rubric, dict):
                            if isinstance(rubric.get("tier"), str) and rubric["tier"]:
                                evaluation_tier = rubric["tier"]
                            if isinstance(rubric.get("version"), str) and rubric["version"]:
                                rubric_version = rubric["version"]
                formats = (
                    inventory.get("formats") if isinstance(inventory.get("formats"), dict) else {}
                )
                exec_fmt = (
                    formats.get("execution-evals.json")
                    if isinstance(formats.get("execution-evals.json"), dict)
                    else {}
                )
                exec_rubric_rel = exec_fmt.get("rubric")
                if isinstance(exec_rubric_rel, str) and exec_rubric_rel:
                    exec_rubric_path = ancestor / exec_rubric_rel
                    if exec_rubric_path.is_file():
                        exec_rubric = self._load_cached_json(exec_rubric_path)
                        if (
                            isinstance(exec_rubric, dict)
                            and isinstance(exec_rubric.get("version"), str)
                            and exec_rubric["version"]
                        ):
                            execution_rubric_version = exec_rubric["version"]
                if require_generated is None:
                    rel = resolved.relative_to(ancestor)
                    if len(rel.parts) >= 2 and rel.parts[0] == "plugins":
                        plugin_name = rel.parts[1]
                        adapters = (
                            inventory.get("adapters")
                            if isinstance(inventory.get("adapters"), dict)
                            else {}
                        )
                        waza_cfg = (
                            adapters.get("waza-skillopt")
                            if isinstance(adapters.get("waza-skillopt"), dict)
                            else {}
                        )
                        waza_plugins = (
                            waza_cfg.get("plugins")
                            if isinstance(waza_cfg.get("plugins"), list)
                            else []
                        )
                        require_generated = plugin_name in waza_plugins
            break
        return (
            bool(require_generated),
            contract_version,
            accepted_versions,
            evaluation_tier,
            rubric_version,
            execution_rubric_version,
        )

    # ------------------------------------------------------------------ skills
    def lint_skill(self, skill_dir: Path, *, require_generated: bool | None = None) -> None:
        skill_dir = Path(skill_dir)
        skill_md = skill_dir / "SKILL.md"
        if not skill_md.is_file():
            self.add("ERROR", skill_dir, "SKILL.md not found")
            return
        text = skill_md.read_text(encoding="utf-8", errors="replace")
        frontmatter, body = split_frontmatter(text)
        if frontmatter is None:
            self.add("ERROR", skill_md, "no YAML frontmatter delimited by '---' lines")
            return
        data, error = parse_yaml(frontmatter)
        if error or not isinstance(data, dict):
            self.add(
                "ERROR",
                skill_md,
                f"frontmatter does not parse as a YAML map: {error or type(data).__name__}",
            )
            return
        self._check_keys(skill_md, data)
        self._check_name(skill_md, skill_dir, data.get("name"))
        self._check_description(skill_md, data)
        self._check_optional_fields(skill_md, data)
        self._check_body(skill_md, skill_dir, body)
        self._check_tree(skill_dir)
        self._check_evals(skill_dir, require_generated=require_generated)

    def _check_keys(self, path: Path, data: dict[str, Any]) -> None:
        for key in data:
            if key in SPEC_KEYS:
                continue
            if key in CLAUDE_CODE_KEYS:
                self.add(
                    "WARN",
                    path,
                    f"'{key}' is a Claude Code key, not a spec key; strict hosts may reject it. Ship it only in a Claude-target build.",
                )
            else:
                self.add(
                    "WARN",
                    path,
                    f"'{key}' is not an Agent Skills spec key; strict hosts may reject it",
                )

    def _check_name(self, path: Path, skill_dir: Path, name: Any) -> None:
        if not isinstance(name, str) or not name:
            self.add("ERROR", path, "'name' is required and must be a non-empty string")
            return
        if len(name) > NAME_MAX:
            self.add("ERROR", path, f"'name' has {len(name)} chars; the limit is {NAME_MAX}")
        if not NAME_RE.match(name):
            self.add(
                "ERROR",
                path,
                "'name' must be lowercase letters, digits and single hyphens, with no hyphen at either end",
            )
        if name != skill_dir.name:
            self.add(
                "ERROR", path, f"'name' ({name}) must equal the directory name ({skill_dir.name})"
            )
        if "claude" in name or "anthropic" in name:
            self.add(
                self.upload_level,
                path,
                "'name' contains 'claude' or 'anthropic'; the Claude API and claude.ai reject it on upload",
            )
        if XML_TAG_RE.search(name):
            self.add("ERROR", path, "'name' contains an XML tag")

    def _check_description(self, path: Path, data: dict[str, Any]) -> None:
        desc = data.get("description")
        if not isinstance(desc, str) or not desc.strip():
            self.add("ERROR", path, "'description' is required and must be a non-empty string")
            return
        desc = " ".join(desc.split())
        n = len(desc)
        if n > DESCRIPTION_MAX:
            self.add(
                "ERROR", path, f"'description' has {n} chars; the spec limit is {DESCRIPTION_MAX}"
            )
        when = data.get("when_to_use")
        listing = n + (len(" ".join(str(when).split())) if when else 0)
        if listing > CLAUDE_LISTING_MAX:
            self.add(
                "WARN",
                path,
                f"description + when_to_use is {listing} chars; Claude Code truncates at {CLAUDE_LISTING_MAX}",
            )
        if XML_TAG_RE.search(desc):
            self.add("ERROR", path, "'description' contains an XML tag; Claude surfaces reject it")
        if FIRST_SECOND_PERSON_RE.search(desc):
            self.add(
                "WARN",
                path,
                "'description' reads as first or second person; write it in the third person",
            )
        if not EXCLUSION_RE.search(desc):
            self.add(
                "WARN",
                path,
                "'description' has no exclusion ('Do not use for ...'); near-miss requests may load it",
            )
        head = desc[:TRIGGER_PAYLOAD].lower()
        if "use when" not in desc.lower() and "use for" not in desc.lower():
            self.add(
                "WARN", path, "'description' does not say when to use the skill ('Use when ...')"
            )
        elif (
            n > TRIGGER_PAYLOAD
            and "use when" not in head
            and len(desc.split(".")[0]) > TRIGGER_PAYLOAD
        ):
            self.add(
                "WARN",
                path,
                f"the first sentence is longer than {TRIGGER_PAYLOAD} chars; front-load the capability and trigger terms",
            )
        self.add("INFO", path, f"description: {n} chars")

    def _check_optional_fields(self, path: Path, data: dict[str, Any]) -> None:
        comp = data.get("compatibility")
        if comp is not None:
            if not isinstance(comp, str) or not comp.strip():
                self.add("ERROR", path, "'compatibility' must be a non-empty string")
            elif len(comp) > COMPATIBILITY_MAX:
                self.add(
                    "ERROR",
                    path,
                    f"'compatibility' has {len(comp)} chars; the limit is {COMPATIBILITY_MAX}",
                )
        meta = data.get("metadata")
        if meta is not None:
            if not isinstance(meta, dict):
                self.add("ERROR", path, "'metadata' must be a map of strings to strings")
            else:
                for k, v in meta.items():
                    if not isinstance(k, str) or not isinstance(v, str):
                        self.add(
                            "ERROR",
                            path,
                            f"'metadata.{k}' must be a string (quote numbers and versions)",
                        )
        tools = data.get("allowed-tools")
        if tools is not None:
            if not isinstance(tools, str):
                self.add("ERROR", path, "'allowed-tools' must be a space-separated string")
            self.add(
                "INFO", path, "'allowed-tools' is Experimental in the spec; some hosts ignore it"
            )
        lic = data.get("license")
        if lic is not None and not isinstance(lic, str):
            self.add("ERROR", path, "'license' must be a string")
        if data.get("disable-model-invocation") is not True and _looks_side_effecting(data):
            self.add(
                "INFO",
                path,
                "the description suggests side effects; consider an explicit-only build (Claude disable-model-invocation, Codex agents/openai.yaml policy)",
            )

    def _check_body(self, path: Path, skill_dir: Path, body: str) -> None:
        lines = body.count("\n") + 1
        if lines > BODY_LINES_MAX:
            self.add(
                "WARN",
                path,
                f"body has {lines} lines; keep it under {BODY_LINES_MAX} and move detail into references/",
            )
        tokens = len(body) // 4
        if tokens > BODY_TOKENS_MAX:
            self.add(
                "WARN", path, f"body is about {tokens} tokens; keep it under {BODY_TOKENS_MAX}"
            )
        for target in iter_relative_links(body):
            resolved = (skill_dir / target).resolve()
            if not _is_within(resolved, skill_dir.resolve()):
                self.add(
                    "WARN",
                    path,
                    f"link '{target}' escapes the skill directory and will not be packaged",
                )
            elif not resolved.exists():
                self.add("ERROR", path, f"link '{target}' does not exist")
            elif resolved.suffix == ".md" and resolved != path.resolve():
                self._check_reference_depth(skill_dir, resolved)

    def _check_reference_depth(self, skill_dir: Path, ref: Path) -> None:
        text = ref.read_text(encoding="utf-8", errors="replace")
        for target in iter_relative_links(text):
            nested = (ref.parent / target).resolve()
            if (
                nested.suffix == ".md"
                and _is_within(nested, skill_dir.resolve())
                and nested.exists()
            ):
                self.add(
                    "WARN",
                    ref,
                    f"links to '{target}'; keep references one level deep from SKILL.md",
                )

    def _check_tree(self, skill_dir: Path) -> None:
        total_bytes = 0
        count = 0
        for file in sorted(p for p in skill_dir.rglob("*") if p.is_file()):
            rel = file.relative_to(skill_dir)
            if "__pycache__" in rel.parts:
                continue
            count += 1
            total_bytes += file.stat().st_size
            if file.name == "SKILL.md" and file.parent != skill_dir:
                self.add(
                    self.upload_level,
                    file,
                    "nested SKILL.md; upload surfaces accept exactly one per skill (rename it, e.g. UPSTREAM-SKILL.md)",
                )
            if file.suffix.lower() in TEXT_SUFFIXES or file.name == "SKILL.md":
                text = file.read_text(encoding="utf-8", errors="replace")
                self._check_hidden_unicode(file, text)
                self._check_secrets(file, text)
        if total_bytes > CLAUDE_API_BYTES_MAX:
            self.add(
                self.upload_level,
                skill_dir,
                f"skill is {total_bytes} bytes; the Claude API accepts 30 MB uncompressed",
            )
        if count > OPENAI_FILES_MAX:
            self.add(
                self.upload_level,
                skill_dir,
                f"skill has {count} files; the OpenAI hosted Skills API accepts {OPENAI_FILES_MAX}",
            )

    def _check_hidden_unicode(self, path: Path, text: str) -> None:
        for lineno, line in enumerate(text.splitlines(), 1):
            if lineno == 1:
                line = line.lstrip("\ufeff")
            bad = [
                c
                for c in line
                if c in HIDDEN_CHARS
                or TAG_CHAR_RANGE[0] <= ord(c) <= TAG_CHAR_RANGE[1]
                or c == "\ufeff"
            ]
            if bad:
                codes = ", ".join(sorted({f"U+{ord(c):04X}" for c in bad}))
                self.add("ERROR", f"{path}:{lineno}", f"hidden Unicode ({codes})")

    def _check_secrets(self, path: Path, text: str) -> None:
        for label, pattern in SECRET_PATTERNS:
            for match in pattern.finditer(text):
                if PLACEHOLDER_RE.search(match.group(0)):
                    continue
                lineno = text.count("\n", 0, match.start()) + 1
                self.add(
                    "ERROR", f"{path}:{lineno}", f"possible {label}; never commit a credential"
                )

    def _validate_eval_tier_metadata(
        self,
        path: Path,
        obj: dict[str, Any],
        label: str,
        *,
        contract_version: str,
        accepted_versions: tuple[str, ...] = DEFAULT_ACCEPTED_CONTRACT_VERSIONS,
        expected_contract: str | None = None,
        evaluation_tier: str,
        rubric_version: str,
    ) -> str:
        resolved_contract = expected_contract or contract_version
        if "contract_version" in obj:
            raw_cv = obj["contract_version"]
            if expected_contract is not None:
                if raw_cv != expected_contract:
                    self.add(
                        "ERROR",
                        path,
                        f"{label} unsupported 'contract_version' ({raw_cv!r}); expected {expected_contract!r}",
                    )
            elif not isinstance(raw_cv, str) or raw_cv not in accepted_versions:
                self.add(
                    "ERROR",
                    path,
                    f"{label} unsupported 'contract_version' ({raw_cv!r}); expected one of {list(accepted_versions)!r}",
                )
            else:
                resolved_contract = raw_cv
        if "schema" in obj:
            raw_schema = obj["schema"]
            valid_schemas = (
                (expected_contract,) if expected_contract is not None else accepted_versions
            )
            if (
                not isinstance(raw_schema, str)
                or raw_schema not in valid_schemas
                or ("contract_version" in obj and raw_schema != resolved_contract)
            ):
                self.add(
                    "ERROR",
                    path,
                    f"{label} unsupported 'schema' ({raw_schema!r}); expected {resolved_contract!r}",
                )
            elif "contract_version" not in obj:
                resolved_contract = raw_schema
        if "evaluation_tier" in obj and obj["evaluation_tier"] != evaluation_tier:
            self.add(
                "ERROR",
                path,
                f"{label} unsupported 'evaluation_tier' ({obj['evaluation_tier']!r}); expected {evaluation_tier!r}",
            )
        if "rubric_version" in obj and obj["rubric_version"] != rubric_version:
            self.add(
                "ERROR",
                path,
                f"{label} unsupported 'rubric_version' ({obj['rubric_version']!r}); expected {rubric_version!r}",
            )
        return resolved_contract

    def _record_v2_family_and_split(
        self,
        path: Path,
        skill_name: str,
        item_label: str,
        item_id: Any,
        obj: dict[str, Any],
        *,
        require_family: bool,
        local_tracker: dict[str, tuple[str, str, Any]],
    ) -> str | None:
        if "critical" in obj and type(obj["critical"]) is not bool:
            self.add("ERROR", path, f"{item_label} 'critical' must be a boolean")
        split = normalize_split(obj.get("split"))
        if split is None:
            self.add(
                "ERROR",
                path,
                f"{item_label} ({skill_name} {item_id!r}) requires valid v2 'split' (train|development, val|selection, or test|holdout)",
            )
            return None
        tf = obj.get("task_family")
        if require_family or "task_family" in obj:
            if not isinstance(tf, str) or not tf.strip():
                self.add(
                    "ERROR",
                    path,
                    f"{item_label} ({skill_name} {item_id!r}) requires non-empty string 'task_family'",
                )
                return split
            for tracker in (local_tracker, self._plugin_family_tracker):
                if tracker is None:
                    continue
                if tf in tracker and tracker[tf][0] != split:
                    prev_split, prev_skill, prev_id = tracker[tf]
                    self.add(
                        "ERROR",
                        path,
                        f"{item_label} ({skill_name} {item_id!r}) task_family {tf!r} in split {split!r} "
                        f"leaks across split {prev_split!r} ({prev_skill} {prev_id!r})",
                    )
                    break
                tracker.setdefault(tf, (split, skill_name, item_id))
        return split

    def _record_split_digest(
        self,
        path: Path,
        skill_name: str,
        case_id: Any,
        task_id_val: str | None,
        split: str,
        prompt: str,
        fixture_sha256: str,
        local_digests: dict[str, tuple[str, str, Any]],
        local_ids: dict[str, tuple[str, str, Any]],
    ) -> None:
        norm_prompt = " ".join(prompt.split())
        digest = hashlib.sha256(f"{norm_prompt}\0{fixture_sha256}".encode()).hexdigest()
        for id_map in (local_ids, self._plugin_task_ids):
            if id_map is None or task_id_val is None:
                continue
            if task_id_val in id_map and id_map[task_id_val][0] != split:
                prev_split, prev_skill, prev_id = id_map[task_id_val]
                self.add(
                    "ERROR",
                    path,
                    f"holdout_split_contaminated: {skill_name} {case_id!r} task_id {task_id_val!r} in split "
                    f"{split!r} overlaps split {prev_split!r} ({prev_skill} {prev_id!r})",
                )
                break
            id_map.setdefault(task_id_val, (split, skill_name, case_id))
        for d_map in (local_digests, self._plugin_prompt_digests):
            if d_map is None:
                continue
            if digest in d_map and d_map[digest][0] != split:
                prev_split, prev_skill, prev_id = d_map[digest]
                self.add(
                    "ERROR",
                    path,
                    f"holdout_split_contaminated: {skill_name} {case_id!r} in split {split!r} "
                    f"shares normalized prompt+fixture sha256 with {prev_skill} {prev_id!r} in split {prev_split!r}",
                )
                break
            d_map.setdefault(digest, (split, skill_name, case_id))

    def _check_confined_execution_files(
        self, evals_path: Path, evals_dir: Path, idx: int, raw_files: Any
    ) -> str:
        if raw_files is None:
            return ""
        if not isinstance(raw_files, list):
            self.add("ERROR", evals_path, f"case #{idx} 'files' must be a list")
            return ""
        seen: set[str] = set()
        hashed: list[tuple[str, str]] = []
        for item in raw_files:
            has_inline = isinstance(item, dict) and "content" in item
            rel = item.get("path") if isinstance(item, dict) else item
            if not isinstance(rel, str) or not rel:
                self.add(
                    "ERROR",
                    evals_path,
                    f"case #{idx} 'files' entry must be a non-empty relative path",
                )
                continue
            if has_inline and not isinstance(item["content"], str):
                self.add(
                    "ERROR",
                    evals_path,
                    f"case #{idx} inline 'content' for '{rel}' must be a string",
                )
                continue
            if (
                "\\" in rel
                or rel.startswith("/")
                or re.match(r"^[A-Za-z]:", rel)
                or rel.endswith("/")
                or "//" in rel
            ):
                self.add("ERROR", evals_path, f"case #{idx} unsafe 'files' path '{rel}'")
                continue
            parts = rel.split("/")
            if any(p in ("", ".", "..") for p in parts):
                self.add(
                    "ERROR",
                    evals_path,
                    f"case #{idx} traversal or dot segment in 'files' path '{rel}'",
                )
                continue
            if rel in seen:
                self.add("ERROR", evals_path, f"case #{idx} duplicate 'files' path '{rel}'")
                continue
            seen.add(rel)
            cur = evals_dir
            bad_link = False
            for p_idx, part in enumerate(parts):
                cur = cur / part
                if cur.is_symlink():
                    self.add("ERROR", evals_path, f"case #{idx} symlinked 'files' path '{rel}'")
                    bad_link = True
                    break
                if p_idx < len(parts) - 1 and cur.exists() and not cur.is_dir():
                    self.add(
                        "ERROR",
                        evals_path,
                        f"case #{idx} non-directory parent in 'files' path '{rel}'",
                    )
                    bad_link = True
                    break
            if bad_link:
                continue
            if has_inline:
                hashed.append((rel, hashlib.sha256(item["content"].encode("utf-8")).hexdigest()))
            elif not cur.is_file():
                self.add(
                    "ERROR", evals_path, f"case #{idx} missing regular file '{rel}' under evals/"
                )
            else:
                hashed.append((rel, hashlib.sha256(cur.read_bytes()).hexdigest()))
        if not hashed:
            return ""
        payload = "\n".join(f"{r}\0{d}" for r, d in sorted(hashed)).encode("utf-8")
        return hashlib.sha256(payload).hexdigest()

    def _check_evals(self, skill_dir: Path, *, require_generated: bool | None = None) -> None:
        (
            req_gen,
            contract_version,
            accepted_versions,
            evaluation_tier,
            rubric_version,
            execution_rubric_version,
        ) = self._resolve_skill_eval_context(skill_dir, require_generated)
        evals_dir = skill_dir / "evals"
        has_exec_evals = (evals_dir / "execution-evals.json").is_file()
        if evals_dir.is_dir():
            for json_file in sorted(evals_dir.rglob("*.json")):
                rel = json_file.relative_to(evals_dir).as_posix()
                if rel not in ALLOWED_EVAL_JSON and not (
                    has_exec_evals and rel.startswith("fixtures/")
                ):
                    self.add(
                        "ERROR",
                        json_file,
                        f"legacy or unsupported eval JSON '{rel}'; only evals.json, trigger-evals.json, execution-evals.json, and tasks.skillopt.json are permitted",
                    )
        missing_level = "ERROR" if req_gen else "WARN"
        evals = evals_dir / "evals.json"
        triggers = evals_dir / "trigger-evals.json"
        exec_evals = evals_dir / "execution-evals.json"
        suite_contract: str | None = None
        if not evals.is_file():
            self.add(missing_level, skill_dir, "no evals/evals.json behavior cases")
        else:
            data = _load_json(evals, self)
            if data is not _JSON_LOAD_FAILED:
                suite_contract = self._validate_behavior_evals(
                    evals,
                    skill_dir.name,
                    data,
                    contract_version=contract_version,
                    accepted_versions=accepted_versions,
                    evaluation_tier=evaluation_tier,
                    rubric_version=rubric_version,
                )
        if not triggers.is_file():
            self.add(missing_level, skill_dir, "no evals/trigger-evals.json trigger set")
        else:
            data = _load_json(triggers, self)
            if data is not _JSON_LOAD_FAILED:
                self._validate_trigger_evals(
                    triggers,
                    data,
                    skill_name=skill_dir.name,
                    contract_version=suite_contract or contract_version,
                    accepted_versions=accepted_versions,
                    suite_is_v2=(suite_contract == CONTRACT_V2),
                    evaluation_tier=evaluation_tier,
                    rubric_version=rubric_version,
                )
        if exec_evals.is_symlink():
            self.add("ERROR", exec_evals, "execution-evals.json must not be a symlink")
        elif exec_evals.is_file():
            exec_data = _load_json(exec_evals, self)
            if exec_data is not _JSON_LOAD_FAILED:
                self._validate_execution_evals(
                    exec_evals,
                    skill_dir.name,
                    exec_data,
                    contract_version=contract_version,
                    accepted_versions=accepted_versions,
                    rubric_version=execution_rubric_version,
                )
        if req_gen:
            for gen_name in ("eval.yaml", "trigger_tests.yaml", "tasks.skillopt.json"):
                gen_path = evals_dir / gen_name
                if not gen_path.is_file():
                    self.add(
                        "ERROR",
                        gen_path,
                        f"missing generated waza-skillopt file '{gen_name}' (run scripts/generate-skill-evals.py)",
                    )
            tasks_dir = evals_dir / "tasks"
            if not tasks_dir.is_dir() or not any(tasks_dir.glob("*.yaml")):
                self.add(
                    "ERROR",
                    tasks_dir,
                    "missing generated waza task files under evals/tasks/ (run scripts/generate-skill-evals.py)",
                )

    def _validate_behavior_evals(
        self,
        evals: Path,
        skill_name: str,
        data: Any,
        *,
        contract_version: str = DEFAULT_EVAL_CONTRACT_VERSION,
        accepted_versions: tuple[str, ...] = DEFAULT_ACCEPTED_CONTRACT_VERSIONS,
        evaluation_tier: str = DEFAULT_EVAL_TIER,
        rubric_version: str = DEFAULT_EVAL_RUBRIC_VERSION,
    ) -> str:
        if not isinstance(data, dict):
            self.add("ERROR", evals, "evals.json must be a JSON object")
            return contract_version
        suite_contract = self._validate_eval_tier_metadata(
            evals,
            data,
            "evals.json",
            contract_version=contract_version,
            accepted_versions=accepted_versions,
            evaluation_tier=evaluation_tier,
            rubric_version=rubric_version,
        )
        is_v2 = suite_contract == CONTRACT_V2
        declared_name = data.get("skill_name")
        if declared_name != skill_name:
            self.add(
                "ERROR",
                evals,
                f"'skill_name' ({declared_name!r}) must equal skill directory name ({skill_name!r})",
            )
        cases = data.get("evals")
        if not isinstance(cases, list) or not cases:
            self.add("ERROR", evals, "'evals' must be a non-empty list of behavior cases")
            return suite_contract
        if len(cases) < 3:
            self.add("WARN", evals, f"{len(cases)} behavior cases; write at least 3")
        non_activation_re = _build_non_activation_re(skill_name)
        seen_ids: set[str] = set()
        local_tracker: dict[str, tuple[str, str, Any]] = {}
        local_digests: dict[str, tuple[str, str, Any]] = {}
        local_ids: dict[str, tuple[str, str, Any]] = {}
        for idx, case in enumerate(cases, 1):
            if not isinstance(case, dict):
                self.add("ERROR", evals, f"case #{idx} must be a JSON object")
                continue
            self._validate_eval_tier_metadata(
                evals,
                case,
                f"case #{idx}",
                contract_version=suite_contract,
                accepted_versions=accepted_versions,
                expected_contract=suite_contract,
                evaluation_tier=evaluation_tier,
                rubric_version=rubric_version,
            )
            case_id = case.get("id")
            norm_id: str | None = None
            if type(case_id) is int and case_id > 0:
                norm_id = f"{skill_name}-{case_id:02d}"
            elif isinstance(case_id, str) and EVAL_CASE_ID_RE.fullmatch(case_id):
                norm_id = f"{skill_name}-{case_id}"
            else:
                self.add(
                    "ERROR",
                    evals,
                    f"case #{idx} 'id' ({case_id!r}) must be a positive integer or [A-Za-z0-9][A-Za-z0-9_-]*",
                )
            if norm_id is not None:
                if norm_id in seen_ids or str(case_id) in seen_ids:
                    self.add("ERROR", evals, f"duplicate case 'id' ({case_id!r})")
                seen_ids.update((norm_id, str(case_id)))
            prompt = case.get("prompt")
            if not isinstance(prompt, str) or not prompt.strip():
                self.add("ERROR", evals, f"case #{idx} 'prompt' must be a non-empty string")
            expected_output = case.get("expected_output")
            if not isinstance(expected_output, str) or not expected_output.strip():
                self.add(
                    "ERROR", evals, f"case #{idx} 'expected_output' must be a non-empty string"
                )
            else:
                if TODO_PLACEHOLDER_RE.search(expected_output):
                    self.add(
                        "ERROR", evals, f"case #{idx} 'expected_output' contains a TODO placeholder"
                    )
                if non_activation_re.search(expected_output):
                    self.add(
                        "ERROR",
                        evals,
                        f"case #{idx} 'expected_output' requires non-activation; put non-trigger prompts in trigger-evals.json",
                    )
            if "files" in case and case["files"] != []:
                self.add("ERROR", evals, f"case #{idx} 'files' must be [] or omitted")
            expectations = case.get("expectations")
            if not isinstance(expectations, list) or not expectations:
                self.add(
                    "ERROR",
                    evals,
                    f"case #{idx} 'expectations' must be a non-empty list of strings",
                )
            else:
                for eidx, exp in enumerate(expectations, 1):
                    if not isinstance(exp, str) or not exp.strip():
                        self.add(
                            "ERROR",
                            evals,
                            f"case #{idx} expectation #{eidx} must be a non-empty string (found {type(exp).__name__})",
                        )
                    else:
                        if TODO_PLACEHOLDER_RE.search(exp):
                            self.add(
                                "ERROR",
                                evals,
                                f"case #{idx} expectation #{eidx} contains a TODO placeholder",
                            )
                        if non_activation_re.search(exp):
                            self.add(
                                "ERROR",
                                evals,
                                f"case #{idx} expectation #{eidx} requires non-activation; put non-trigger prompts in trigger-evals.json",
                            )
            if is_v2:
                split = self._record_v2_family_and_split(
                    evals,
                    skill_name,
                    f"case #{idx}",
                    case_id,
                    case,
                    require_family=True,
                    local_tracker=local_tracker,
                )
                if split is not None and isinstance(prompt, str) and prompt.strip():
                    self._record_split_digest(
                        evals,
                        skill_name,
                        case_id,
                        norm_id,
                        split,
                        prompt,
                        "",
                        local_digests,
                        local_ids,
                    )
            elif "critical" in case and type(case["critical"]) is not bool:
                self.add("ERROR", evals, f"case #{idx} 'critical' must be a boolean")
        return suite_contract

    def _validate_execution_evals(
        self,
        exec_evals: Path,
        skill_name: str,
        data: Any,
        *,
        contract_version: str = DEFAULT_EVAL_CONTRACT_VERSION,
        accepted_versions: tuple[str, ...] = DEFAULT_ACCEPTED_CONTRACT_VERSIONS,
        rubric_version: str = DEFAULT_EXECUTION_RUBRIC_VERSION,
    ) -> None:
        if not isinstance(data, dict):
            self.add("ERROR", exec_evals, "execution-evals.json must be a JSON object")
            return
        suite_contract = self._validate_eval_tier_metadata(
            exec_evals,
            data,
            "execution-evals.json",
            contract_version=contract_version,
            accepted_versions=accepted_versions,
            evaluation_tier="execution",
            rubric_version=rubric_version,
        )
        is_v2 = suite_contract == CONTRACT_V2
        if data.get("skill_name") != skill_name:
            self.add(
                "ERROR",
                exec_evals,
                f"'skill_name' ({data.get('skill_name')!r}) must equal skill directory name ({skill_name!r})",
            )
        cases = data.get("evals")
        if not isinstance(cases, list) or not cases:
            self.add("ERROR", exec_evals, "'evals' must be a non-empty list of execution cases")
            return
        seen_ids: set[str] = set()
        local_tracker: dict[str, tuple[str, str, Any]] = {}
        local_digests: dict[str, tuple[str, str, Any]] = {}
        local_ids: dict[str, tuple[str, str, Any]] = {}
        evals_dir = exec_evals.parent
        for idx, case in enumerate(cases, 1):
            if not isinstance(case, dict):
                self.add("ERROR", exec_evals, f"case #{idx} must be a JSON object")
                continue
            self._validate_eval_tier_metadata(
                exec_evals,
                case,
                f"case #{idx}",
                contract_version=suite_contract,
                accepted_versions=accepted_versions,
                expected_contract=suite_contract,
                evaluation_tier="execution",
                rubric_version=rubric_version,
            )
            case_id = case.get("id")
            norm_id: str | None = None
            if type(case_id) is int and case_id > 0:
                norm_id = f"{skill_name}-{case_id:02d}"
            elif isinstance(case_id, str) and EVAL_CASE_ID_RE.fullmatch(case_id):
                norm_id = f"{skill_name}-{case_id}"
            else:
                self.add(
                    "ERROR",
                    exec_evals,
                    f"case #{idx} 'id' ({case_id!r}) must be a positive integer or [A-Za-z0-9][A-Za-z0-9_-]*",
                )
            if norm_id is not None:
                if norm_id in seen_ids or str(case_id) in seen_ids:
                    self.add("ERROR", exec_evals, f"duplicate case 'id' ({case_id!r})")
                seen_ids.update((norm_id, str(case_id)))
            prompt = case.get("prompt")
            if not isinstance(prompt, str) or not prompt.strip():
                self.add("ERROR", exec_evals, f"case #{idx} 'prompt' must be a non-empty string")
            expectations = case.get("expectations")
            if not isinstance(expectations, list) or not expectations:
                self.add(
                    "ERROR",
                    exec_evals,
                    f"case #{idx} 'expectations' must be a non-empty list of strings",
                )
            else:
                for eidx, exp in enumerate(expectations, 1):
                    if not isinstance(exp, str) or not exp.strip():
                        self.add(
                            "ERROR",
                            exec_evals,
                            f"case #{idx} expectation #{eidx} must be a non-empty string",
                        )
            fix_sha = self._check_confined_execution_files(
                exec_evals, evals_dir, idx, case.get("files", [])
            )
            if is_v2:
                split = self._record_v2_family_and_split(
                    exec_evals,
                    skill_name,
                    f"case #{idx}",
                    case_id,
                    case,
                    require_family=True,
                    local_tracker=local_tracker,
                )
                if split is not None and isinstance(prompt, str) and prompt.strip():
                    self._record_split_digest(
                        exec_evals,
                        skill_name,
                        case_id,
                        norm_id,
                        split,
                        prompt,
                        fix_sha,
                        local_digests,
                        local_ids,
                    )
            elif "critical" in case and type(case["critical"]) is not bool:
                self.add("ERROR", exec_evals, f"case #{idx} 'critical' must be a boolean")

    def _validate_trigger_evals(
        self,
        triggers: Path,
        data: Any,
        *,
        skill_name: str = "skill",
        contract_version: str = DEFAULT_EVAL_CONTRACT_VERSION,
        accepted_versions: tuple[str, ...] = DEFAULT_ACCEPTED_CONTRACT_VERSIONS,
        suite_is_v2: bool = False,
        evaluation_tier: str = DEFAULT_EVAL_TIER,
        rubric_version: str = DEFAULT_EVAL_RUBRIC_VERSION,
    ) -> None:
        trig_contract = contract_version
        if isinstance(data, dict) and (suite_is_v2 or data.get("contract_version") == CONTRACT_V2):
            trig_contract = self._validate_eval_tier_metadata(
                triggers,
                data,
                "trigger-evals.json",
                contract_version=CONTRACT_V2,
                accepted_versions=accepted_versions,
                expected_contract=CONTRACT_V2 if suite_is_v2 else None,
                evaluation_tier=evaluation_tier,
                rubric_version=rubric_version,
            )
            if "skill_name" in data and data["skill_name"] != skill_name:
                self.add(
                    "ERROR",
                    triggers,
                    f"'skill_name' ({data['skill_name']!r}) must equal skill directory name ({skill_name!r})",
                )
            rows = data.get("triggers") if "triggers" in data else data.get("queries")
        else:
            rows = data
        if not isinstance(rows, list) or not rows:
            self.add(
                "ERROR", triggers, "trigger-evals.json must be a non-empty list of query objects"
            )
            return
        is_v2 = suite_is_v2 or trig_contract == CONTRACT_V2
        seen_queries: set[str] = set()
        local_tracker: dict[str, tuple[str, str, Any]] = {}
        pos = 0
        neg = 0
        for idx, item in enumerate(rows, 1):
            if not isinstance(item, dict):
                self.add("ERROR", triggers, f"entry #{idx} must be a JSON object")
                continue
            self._validate_eval_tier_metadata(
                triggers,
                item,
                f"entry #{idx}",
                contract_version=trig_contract,
                accepted_versions=accepted_versions,
                expected_contract=trig_contract if is_v2 else None,
                evaluation_tier=evaluation_tier,
                rubric_version=rubric_version,
            )
            query = item.get("query")
            should_trigger = item.get("should_trigger")
            if not isinstance(query, str) or not query.strip():
                self.add("ERROR", triggers, f"entry #{idx} 'query' must be a non-empty string")
            elif query in seen_queries:
                self.add("ERROR", triggers, f"duplicate trigger query: {query!r}")
            else:
                seen_queries.add(query)
            if type(should_trigger) is not bool:
                self.add("ERROR", triggers, f"entry #{idx} 'should_trigger' must be a boolean")
            elif should_trigger:
                pos += 1
            else:
                neg += 1
            if is_v2:
                self._record_v2_family_and_split(
                    triggers,
                    skill_name,
                    f"entry #{idx}",
                    item.get("id", f"trigger-{idx:02d}"),
                    item,
                    require_family=False,
                    local_tracker=local_tracker,
                )
            elif "critical" in item and type(item["critical"]) is not bool:
                self.add("ERROR", triggers, f"entry #{idx} 'critical' must be a boolean")
        if pos < 8 or neg < 8:
            self.add(
                "WARN",
                triggers,
                f"{pos} should-trigger and {neg} should-not-trigger queries; aim for 8-10 of each",
            )

    # ----------------------------------------------------------------- plugins
    def lint_plugin(self, plugin_dir: Path) -> None:
        if not plugin_dir.is_dir():
            self.add("ERROR", plugin_dir, "plugin directory not found")
            return
        self._check_manifests(plugin_dir)
        if (plugin_dir / "bin").is_dir():
            self.add(
                "WARN",
                plugin_dir / "bin",
                "a top-level bin/ blocks install on claude.ai and Cowork",
            )
        if (plugin_dir / "CLAUDE.md").is_file():
            self.add(
                "WARN",
                plugin_dir / "CLAUDE.md",
                "a plugin-root CLAUDE.md is not loaded; put the context in a skill",
            )
        self._check_mcp_files(plugin_dir)
        require_generated = self._check_plugin_eval_contract(plugin_dir)
        skills_root = plugin_dir / "skills"
        skill_dirs = (
            sorted(p.parent for p in skills_root.glob("*/SKILL.md")) if skills_root.is_dir() else []
        )
        if not skill_dirs and (plugin_dir / "SKILL.md").is_file():
            skill_dirs = [plugin_dir]
        if not skill_dirs:
            self.add("WARN", plugin_dir, "no skills found under skills/")
        self._plugin_family_tracker = {}
        self._plugin_prompt_digests = {}
        self._plugin_task_ids = {}
        try:
            for skill_dir in skill_dirs:
                self.lint_skill(skill_dir, require_generated=require_generated)
        finally:
            self._plugin_family_tracker = None
            self._plugin_prompt_digests = None
            self._plugin_task_ids = None

    def _check_plugin_eval_contract(self, plugin_dir: Path) -> bool:
        resolved = plugin_dir.resolve()
        if len(resolved.parents) < 2:
            return False
        inventory_path = resolved.parents[1] / "configs/skill_eval_inventory.json"
        if not inventory_path.is_file():
            return False
        inventory = self._load_cached_json(inventory_path)
        if not isinstance(inventory, dict):
            if inventory is not _JSON_LOAD_FAILED:
                self.add("ERROR", inventory_path, "skill_eval_inventory.json must be a JSON object")
            return False
        adapters = inventory.get("adapters") if isinstance(inventory.get("adapters"), dict) else {}
        waza_cfg = (
            adapters.get("waza-skillopt") if isinstance(adapters.get("waza-skillopt"), dict) else {}
        )
        native_cfg = adapters.get("native") if isinstance(adapters.get("native"), dict) else {}
        waza_plugins = waza_cfg.get("plugins") if isinstance(waza_cfg.get("plugins"), list) else []
        native_plugins = (
            native_cfg.get("plugins") if isinstance(native_cfg.get("plugins"), list) else []
        )
        plugin_name = resolved.name
        require_generated = plugin_name in waza_plugins
        if not require_generated:
            self.add(
                "WARN",
                plugin_dir,
                f"plugin '{plugin_name}' is not registered in configs/skill_eval_inventory.json adapters.waza-skillopt.plugins",
            )
        plugin_evals = plugin_dir / "evals"
        if plugin_name not in native_plugins:
            if plugin_evals.exists():
                self.add(
                    "ERROR",
                    plugin_evals,
                    f"plugin-root evals/ requires '{plugin_name}' in configs/skill_eval_inventory.json adapters.native.plugins",
                )
        else:
            if not (plugin_evals / "behavior").is_dir():
                self.add(
                    "ERROR",
                    plugin_evals / "behavior",
                    "missing generated native eval directory evals/behavior/ (run scripts/plugin-eval-cases.sh)",
                )
            if not (plugin_evals / "trigger").is_dir():
                self.add(
                    "ERROR",
                    plugin_evals / "trigger",
                    "missing generated native eval directory evals/trigger/ (run scripts/plugin-eval-cases.sh)",
                )
            if not (plugin_evals / "_fixture" / "repo-snapshot.sh").is_file():
                self.add(
                    "ERROR",
                    plugin_evals / "_fixture" / "repo-snapshot.sh",
                    "missing generated native eval scaffold evals/_fixture/repo-snapshot.sh (run scripts/plugin-eval-cases.sh)",
                )
        return require_generated

    def _check_manifests(self, plugin_dir: Path) -> None:
        candidates = [
            "plugin.json",
            ".plugin/plugin.json",
            ".claude-plugin/plugin.json",
            ".codex-plugin/plugin.json",
            ".github/plugin/plugin.json",
            ".copilot-plugin/plugin.json",
            ".kimi-plugin/plugin.json",
            "kimi.plugin.json",
            "gemini-extension.json",
        ]
        identities: dict[str, tuple[Any, Any]] = {}
        for rel in candidates:
            path = plugin_dir / rel
            if path.is_file():
                data = _load_json(path, self)
                if isinstance(data, dict):
                    identities[rel] = (data.get("name"), data.get("version"))
                elif data is not _JSON_LOAD_FAILED:
                    self.add("ERROR", path, "manifest must be a JSON object")
        apm = plugin_dir / "apm.yml"
        apm_data: Any = None
        if apm.is_file():
            try:
                apm_text = apm.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError) as exc:
                self.add("ERROR", apm, f"apm.yml cannot be read as UTF-8: {exc}")
            else:
                apm_data, error = parse_yaml(apm_text)
                if error or not isinstance(apm_data, dict):
                    self.add(
                        "ERROR", apm, f"apm.yml does not parse: {error or type(apm_data).__name__}"
                    )
                    apm_data = None
                else:
                    identities["apm.yml"] = (apm_data.get("name"), apm_data.get("version"))
                    self._check_apm(apm, apm_data)
        if not identities:
            self.add("WARN", plugin_dir, "no plugin manifest or apm.yml found")
            return
        names = {str(v[0]) for v in identities.values() if v[0] is not None}
        versions = {str(v[1]) for v in identities.values() if v[1] is not None}
        if len(names) > 1:
            self.add("ERROR", plugin_dir, f"manifests disagree on name: {_fmt(identities, 0)}")
        if len(versions) > 1:
            self.add("ERROR", plugin_dir, f"manifests disagree on version: {_fmt(identities, 1)}")
        for rel, (name, _) in identities.items():
            if name is None and rel != "apm.yml":
                self.add("WARN", plugin_dir / rel, "manifest has no 'name'")
        claude_name = identities.get(".claude-plugin/plugin.json", (None, None))[0]
        if isinstance(claude_name, str) and re.match(
            r"^(claude|anthropic|anthropics|cc-plugin)-", claude_name
        ):
            self.add(
                "ERROR",
                plugin_dir / ".claude-plugin/plugin.json",
                "plugin name uses a prefix that Claude Code reserves",
            )

    def _check_apm(self, path: Path, data: dict[str, Any]) -> None:
        if "target" in data and "targets" in data:
            self.add("ERROR", path, "'target' and 'targets' are mutually exclusive")
        if "target" not in data and "targets" not in data:
            self.add("WARN", path, "no 'targets'; installs depend on harness auto-detection")
        if isinstance(data.get("version"), (int, float)):
            self.add("WARN", path, "quote 'version' so YAML keeps it a string")
        deps = data.get("dependencies", {})
        if not isinstance(deps, dict):
            self.add("ERROR", path, "'dependencies' must be a mapping")
            return
        mcp = deps.get("mcp", [])
        if not isinstance(mcp, list):
            self.add("ERROR", path, "'dependencies.mcp' must be a list")
            return
        for entry in mcp:
            if isinstance(entry, str):
                self.add(
                    "WARN",
                    path,
                    f"MCP '{entry}' has no tools allowlist or version pin; use the mapping form",
                )
                continue
            if not isinstance(entry, dict):
                self.add("ERROR", path, "each 'dependencies.mcp' entry must be a string or mapping")
                continue
            name = entry.get("name", "?")
            tools = entry.get("tools")
            if not tools or tools == ["*"]:
                self.add(
                    "WARN",
                    path,
                    f"MCP '{name}' allows every tool; list the tools that the skill needs",
                )
            if entry.get("registry") is not False and not entry.get("version"):
                self.add("WARN", path, f"MCP '{name}' registry entry has no 'version' pin")
            self._check_server(path, name, entry, kind="apm")

    def _check_mcp_files(self, plugin_dir: Path) -> None:
        for rel, kind in (
            (".mcp.json", "claude"),
            ("mcp.json", "agent-plugins"),
            ("gemini-extension.json", "gemini"),
        ):
            path = plugin_dir / rel
            if not path.is_file():
                continue
            data = _load_json(path, self)
            if not isinstance(data, dict):
                if data is not _JSON_LOAD_FAILED:
                    self.add("ERROR", path, "MCP configuration must be a JSON object")
                continue
            if kind == "agent-plugins" and "$schema" in data:
                extra = set(data) - {"$schema", "mcpServers"}
                if extra:
                    self.add(
                        "ERROR",
                        path,
                        f"Agent Plugins mcp.json may hold only $schema and mcpServers; found {sorted(extra)}",
                    )
            servers = data.get("mcpServers")
            if servers is None and kind != "gemini":
                servers = {k: v for k, v in data.items() if isinstance(v, dict) and k != "$schema"}
            if not isinstance(servers, dict):
                continue
            for name, server in servers.items():
                if isinstance(server, dict):
                    self._check_server(path, name, server, kind=kind)

    def _check_server(self, path: Path, name: str, server: dict[str, Any], kind: str) -> None:
        url = server.get("url") or server.get("httpUrl") or server.get("serverUrl")
        command = server.get("command")
        if isinstance(url, str):
            host = re.sub(r"^[a-z]+://", "", url).split("/")[0].split("@")[-1]
            host = host.rsplit(":", 1)[0] if not host.startswith("[") else host.split("]")[0] + "]"
            if url.startswith("http://") and host not in LOOPBACK_HOSTS:
                self.add(
                    "ERROR", path, f"MCP '{name}' uses http:// to a non-loopback host; use https://"
                )
            if "${user_config." in url:
                self.add(
                    "INFO",
                    path,
                    f"MCP '{name}' URL uses ${{user_config.*}}; claude.ai chat ignores it",
                )
            if kind == "gemini" and ("httpUrl" in server or "url" in server):
                self.add(
                    "INFO",
                    path,
                    f"MCP '{name}': Antigravity mcp_config.json requires 'serverUrl'; verify the 'agy plugin import gemini' conversion",
                )
        elif isinstance(command, str):
            if kind == "claude":
                self.add(
                    "INFO",
                    path,
                    f"MCP '{name}' is a local stdio server; claude.ai chat ignores it (only remote fixed-URL servers become connectors)",
                )
            args = [str(a) for a in server.get("args") or []]
            self._check_pin(path, name, command, args)
            if kind == "agent-plugins" and server.get("type") != "stdio":
                self.add(
                    "ERROR", path, f"MCP '{name}': Agent Plugins stdio servers need type 'stdio'"
                )
        for field in ("headers", "env"):
            values = server.get(field) or {}
            if isinstance(values, dict):
                for key, value in values.items():
                    if isinstance(value, str) and _looks_like_literal_secret(key, value):
                        self.add(
                            "ERROR",
                            path,
                            f"MCP '{name}' {field}.{key} looks like a literal credential; use a variable or the harness secret store",
                        )

    def _check_pin(self, path: Path, name: str, command: str, args: list[str]) -> None:
        base = Path(command).name
        if base in {"npx", "bunx", "pnpx"}:
            pkgs = [a for a in args if not a.startswith("-")]
            if pkgs and not re.search(r".+@\d", pkgs[0]):
                self.add("WARN", path, f"MCP '{name}' runs '{pkgs[0]}' without a version pin")
        if base in {"uvx", "pipx"}:
            pkgs = [a for a in args if not a.startswith("-") and a != "run"]
            if pkgs and "==" not in pkgs[0] and "@" not in pkgs[0]:
                self.add("WARN", path, f"MCP '{name}' runs '{pkgs[0]}' without a version pin")


# --------------------------------------------------------------------- helpers
def split_frontmatter(text: str) -> tuple[str | None, str]:
    text = text.lstrip("\ufeff")
    match = re.match(r"^---[ \t]*\r?\n(.*?)\r?\n---[ \t]*(?:\r?\n|$)", text, re.DOTALL)
    if not match:
        return None, text
    return match.group(1), text[match.end() :]


def parse_yaml(text: str) -> tuple[Any, str | None]:
    if yaml is not None:
        try:
            return yaml.safe_load(text), None
        except yaml.YAMLError as exc:  # type: ignore[attr-defined]
            return None, str(exc).splitlines()[0]
    return _parse_simple_yaml(text)


def _parse_simple_yaml(text: str) -> tuple[Any, str | None]:
    """Read maps, scalar lists, JSON flow values and plain folded ``>-`` blocks.

    This is a bounded fallback, not a full YAML parser. Unsupported constructs
    require PyYAML rather than being silently reinterpreted as different types.
    """
    lines = text.splitlines()

    def meaningful(index: int) -> int:
        while index < len(lines) and (
            not lines[index].strip() or lines[index].lstrip().startswith("#")
        ):
            index += 1
        return index

    def indentation(line: str) -> int:
        prefix = line[: len(line) - len(line.lstrip())]
        if "\t" in prefix:
            raise ValueError("tabs in indentation")
        return len(prefix)

    def folded(index: int, parent_indent: int) -> tuple[str, int]:
        content: list[str] = []
        block_indent: int | None = None
        while index < len(lines):
            raw = lines[index]
            if raw.strip():
                width = indentation(raw)
                if width <= parent_indent:
                    break
                if block_indent is None:
                    block_indent = width
                if width != block_indent:
                    raise ValueError("more-indented or inconsistent folded block")
                content.append(raw[width:])
            else:
                content.append("")
            index += 1
        # Fold adjacent text lines to spaces. Blank lines retain paragraph breaks.
        value = ""
        for offset, line in enumerate(content):
            value += line
            if offset + 1 < len(content):
                if line and content[offset + 1]:
                    value += " "
                elif not line:
                    value += "\n"
        return value.rstrip("\n"), index

    def block(index: int, width: int) -> tuple[Any, int]:
        sequence = lines[index].lstrip().startswith("- ")
        result: Any = [] if sequence else {}
        while (index := meaningful(index)) < len(lines):
            current_width = indentation(lines[index])
            if current_width < width:
                break
            if current_width != width:
                raise ValueError("inconsistent indentation")
            raw = lines[index][width:]
            if sequence:
                if not raw.startswith("- "):
                    raise ValueError("mixed sequence and mapping")
                result.append(_scalar(raw[2:].strip()))
                index += 1
                continue
            match = re.fullmatch(r"([A-Za-z_$][A-Za-z0-9_$-]*):(?:\s+(.*))?", raw)
            if not match:
                raise ValueError("unsupported mapping entry")
            key, value = match.group(1), (match.group(2) or "").strip()
            if not isinstance(_scalar(key), str):
                raise ValueError("unsupported non-string mapping key")
            if key in result:
                raise ValueError("duplicate mapping key")
            index += 1
            if value == ">-":
                result[key], index = folded(index, width)
            elif value and not value.startswith("#"):
                result[key] = _scalar(value)
            else:
                index = meaningful(index)
                if index < len(lines) and indentation(lines[index]) > width:
                    result[key], index = block(index, indentation(lines[index]))
                else:
                    result[key] = None
        return result, index

    try:
        start = meaningful(0)
        if start == len(lines):
            return None, None
        if indentation(lines[start]) != 0:
            raise ValueError("indented document root")
        result, _ = block(start, 0)
        return result, None
    except ValueError as exc:
        return None, f"fallback cannot validate this YAML ({exc}); install PyYAML"


def _scalar(value: str) -> Any:
    if value.startswith("'"):
        match = re.fullmatch(r"'((?:[^']|'')*)'(?:\s+#.*)?", value)
        if not match:
            raise ValueError("unsupported quoted scalar")
        return match.group(1).replace("''", "'")
    if value.startswith(('"', "[", "{")):

        def reject_constant(_: str) -> Any:
            raise ValueError("nonstandard JSON numeric constant")

        try:
            result, end = json.JSONDecoder(
                parse_constant=reject_constant,
                parse_int=_scalar,
                parse_float=_scalar,
            ).raw_decode(value)
        except ValueError:
            raise ValueError("unsupported quoted or flow value") from None
        rest = value[end:].strip()
        if rest and not rest.startswith("#"):
            raise ValueError("trailing content after scalar")
        return result
    value = re.split(r"\s+#", value, maxsplit=1)[0].rstrip()
    if (
        not value
        or value.startswith(("&", "*", "!", "|", ">", "@", "`"))
        or re.search(r":(?:\s|$)", value)
    ):
        raise ValueError("unsupported scalar syntax")
    if value in {"true", "True", "TRUE", "yes", "Yes", "YES", "on", "On", "ON"}:
        return True
    if value in {"false", "False", "FALSE", "no", "No", "NO", "off", "Off", "OFF"}:
        return False
    if value in {"null", "Null", "NULL", "~"}:
        return None
    if re.fullmatch(r"[-+]?\.(?:inf|nan)", value, flags=re.IGNORECASE):
        raise ValueError("unsupported special floating-point scalar")
    if re.match(r"\d{4}-\d{1,2}-\d{1,2}(?:$|[Tt\s])", value):
        raise ValueError("unsupported timestamp scalar")
    if re.fullmatch(r"-?(?:0|[1-9]\d*)", value):
        return int(value)
    if re.fullmatch(r"-?(?:0|[1-9]\d*)\.\d+", value):
        return float(value)
    if re.match(r"[-+]?\d", value) and re.fullmatch(r"[-+0-9a-fA-FxXoO_.:]+", value):
        if re.fullmatch(r"\d+\.\d+\.\d+", value):  # ordinary unquoted package version
            return value
        raise ValueError("ambiguous numeric scalar")
    return value


def iter_relative_links(markdown: str):
    stripped = re.sub(r"```.*?```", "", markdown, flags=re.DOTALL)
    for match in MD_LINK_RE.finditer(stripped):
        target = match.group(1).split("#", 1)[0]
        if (
            not target
            or re.match(r"^[a-z][a-z0-9+.-]*:", target, re.IGNORECASE)
            or target.startswith("/")
        ):
            continue
        yield target


def _is_within(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False


def _looks_side_effecting(data: dict[str, Any]) -> bool:
    desc = str(data.get("description", "")).lower()
    desc = re.sub(r"\b(install|release) (docs|notes|guides?)\b", "", desc)
    return bool(
        re.search(
            r"\b(deploy|delete|publish|push|commit|send|rotate|migrate|install|merge|release)\b",
            desc,
        )
    )


def _looks_like_literal_secret(key: str, value: str) -> bool:
    if PLACEHOLDER_RE.search(value):
        return False
    token = value.split()[-1] if value.split() else ""
    sensitive_key = re.search(r"(auth|token|secret|key|password|bearer|cookie)", key, re.IGNORECASE)
    if any(p.search(value) for _, p in SECRET_PATTERNS):
        return True
    return (
        bool(sensitive_key)
        and len(token) >= 16
        and re.fullmatch(r"[A-Za-z0-9._~+/=-]+", token) is not None
    )


def _load_json(path: Path, linter: Linter) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        linter.add("ERROR", path, f"invalid JSON: {exc}")
        return _JSON_LOAD_FAILED


def _fmt(identities: dict[str, tuple[Any, Any]], index: int) -> str:
    return ", ".join(
        f"{rel}={vals[index]}" for rel, vals in identities.items() if vals[index] is not None
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "skill_dirs", nargs="*", type=Path, help="skill directories that hold SKILL.md"
    )
    parser.add_argument(
        "--plugin-dir", type=Path, action="append", default=[], help="plugin directory (repeatable)"
    )
    parser.add_argument("--json", action="store_true", help="print findings as JSON")
    parser.add_argument("--strict", action="store_true", help="exit 1 on warnings too")
    parser.add_argument(
        "--upload",
        action="store_true",
        help="also enforce the rules of upload surfaces (Claude API, claude.ai, OpenAI hosted skills) as errors",
    )
    args = parser.parse_args(argv)
    if not args.skill_dirs and not args.plugin_dir:
        parser.print_usage(sys.stderr)
        return 2
    linter = Linter(upload=args.upload)
    for plugin in args.plugin_dir:
        linter.lint_plugin(plugin)
    for skill in args.skill_dirs:
        linter.lint_skill(skill)
    errors = sum(f.level == "ERROR" for f in linter.findings)
    warns = sum(f.level == "WARN" for f in linter.findings)
    if args.json:
        print(
            json.dumps(
                {
                    "errors": errors,
                    "warnings": warns,
                    "findings": [asdict(f) for f in linter.findings],
                },
                indent=2,
            )
        )
    else:
        for f in linter.findings:
            print(f"{f.level:5} {f.path}: {f.message}")
        print(f"summary: errors={errors} warnings={warns}")
    if errors or (args.strict and warns):
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
