"""Pure rule-gen/v2 workspace-rule ADTs, activation unions, and constants."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Annotated, Final, Literal

from pydantic import AfterValidator, BeforeValidator, Field, StrictStr, model_validator

from artagon_agent_gen.domain.base import FrozenBase
from artagon_agent_gen.domain.primitives import RawSafeRelPath, SafeRelPath, Sha256Hex
from artagon_agent_gen.domain.templates.codex_execpolicy import (
    CodexExecPolicyBundle,
    RuleSlug,
)
from artagon_agent_gen.shims.paths import (
    check_no_control_or_surrogate,
    check_no_machine_local_paths,
)

WORKSPACE_RULE_SCHEMA_VERSION: Final[Literal["rule-gen/v2"]] = "rule-gen/v2"
WORKSPACE_RULE_POLICY_SCHEMA_VERSION: Final[Literal["rule-policy/v1"]] = "rule-policy/v1"
CODEX_MAX_POLICY_BYTES: Final[int] = 200_000

#: Closed 3-directory allowlist owned exclusively by `--layout workspace`.
WORKSPACE_RULE_TARGET_DIRS: Final[tuple[str, ...]] = (
    ".claude/rules",
    ".agents/rules",
    ".codex/rules",
)
#: Root instruction files strictly out of bounds for workspace rule compilation.
OUT_OF_BOUNDS_DOC_NAMES: Final[frozenset[str]] = frozenset(
    {"AGENTS.md", "CLAUDE.md", "GEMINI.md", "AGENT.md"}
)

#: Rejects concrete machine-local paths/URIs while permitting bare prose `file://` tokens.
WORKSPACE_RULE_MACHINE_LOCAL_RE: Final[re.Pattern[str]] = re.compile(
    r"(?i)(?:(?<![A-Za-z0-9_.~/-])(?:/Users/|/home/|/opt/homebrew/)"
    r"|file:(?:/(?!/)|//(?:/|[A-Za-z0-9._-]+/)))"
)
_RULE_PREFIX_PATTERN: Final[str] = r"^[a-z][a-z0-9_]*_$"
_PROJECT_IDENT_PATTERN: Final[str] = r"^[A-Za-z0-9][A-Za-z0-9_.-]*\*?$"
_DISALLOWED_LINE_SEPARATORS: Final[tuple[str, ...]] = ("\x85", "\u2028", "\u2029")


def check_workspace_rule_machine_local_paths(value: str) -> None:
    """Reject concrete machine-local paths/URIs while allowing bare prose `file://` tokens."""
    if WORKSPACE_RULE_MACHINE_LOCAL_RE.search(value) is not None:
        raise ValueError("Machine-local filesystem paths or local file URIs are forbidden")


def reject_non_sequence(value: object) -> object:
    """Reject scalar or mapping inputs where a list or tuple sequence is required."""
    if type(value) in (list, tuple):
        return value
    raise ValueError("Expected a list or tuple sequence")


def validate_unique_strings(values: tuple[str, ...]) -> tuple[str, ...]:
    """Reject duplicate string entries inside a tuple."""
    if len(set(values)) != len(values):
        raise ValueError("Sequence must not contain duplicate entries")
    return values


def _validate_rule_description(value: str) -> str:
    check_no_control_or_surrogate(value, allow_lf_tab=False)
    if any(ch in value for ch in _DISALLOWED_LINE_SEPARATORS):
        raise ValueError("Unicode line/paragraph separators are forbidden")
    check_workspace_rule_machine_local_paths(value)
    if not value.strip():
        raise ValueError("Rule description must not be empty or whitespace-only")
    return value


def _validate_rule_glob(value: str) -> str:
    check_no_control_or_surrogate(value, allow_lf_tab=False)
    check_no_machine_local_paths(value)
    if not value.strip() or value != value.strip():
        raise ValueError("Rule glob must be non-empty without leading or trailing whitespace")
    if "," in value or "\\" in value or value.startswith("/"):
        raise ValueError("Rule glob must use clean relative POSIX patterns without commas")
    if any(seg in ("", "..") for seg in value.split("/")):
        raise ValueError("Rule glob must not contain empty or parent-traversal segments")
    return value


def _validate_body_rel_path(value: RawSafeRelPath) -> RawSafeRelPath:
    parts = str(value).split("/")
    if len(parts) != 2 or parts[0] != "bodies":
        raise ValueError("FileBody path must point strictly to bodies/<name>.md")
    filename = parts[1]
    if not filename.endswith(".md") or len(filename) <= 3 or filename.startswith("."):
        raise ValueError("FileBody filename must be a non-hidden Markdown file under bodies/")
    return value


type RuleDescription = Annotated[
    StrictStr,
    Field(min_length=1, max_length=1024),
    AfterValidator(_validate_rule_description),
]
type RuleGlob = Annotated[
    StrictStr,
    Field(min_length=1, max_length=256),
    AfterValidator(_validate_rule_glob),
]
type RuleGlobTuple = Annotated[
    tuple[RuleGlob, ...],
    BeforeValidator(reject_non_sequence),
    Field(min_length=1),
    AfterValidator(validate_unique_strings),
]
type BodyRelPath = Annotated[
    SafeRelPath,
    AfterValidator(_validate_body_rel_path),
]
type RulePrefixToken = Annotated[
    StrictStr,
    Field(min_length=2, max_length=32, pattern=_RULE_PREFIX_PATTERN),
]
type ProjectToken = Annotated[
    StrictStr,
    Field(min_length=2, max_length=128, pattern=_PROJECT_IDENT_PATTERN),
]
type WorkspaceRuleScope = Literal["generic", "project"]


class ClaudeAlways(FrozenBase):
    """Claude rule applied unconditionally (emits no YAML frontmatter)."""

    kind: Literal["always"]


class ClaudePaths(FrozenBase):
    """Claude rule scoped to explicit relative path globs."""

    kind: Literal["paths"]
    paths: RuleGlobTuple


type ClaudeActivation = Annotated[ClaudeAlways | ClaudePaths, Field(discriminator="kind")]


class AgyAlwaysOn(FrozenBase):
    """Antigravity rule with `trigger: always_on`."""

    kind: Literal["always_on"]


class AgyGlob(FrozenBase):
    """Antigravity rule with `trigger: glob` and comma-joined globs."""

    kind: Literal["glob"]
    globs: RuleGlobTuple


class AgyModelDecision(FrozenBase):
    """Antigravity rule with `trigger: model_decision`."""

    kind: Literal["model_decision"]


class AgyManual(FrozenBase):
    """Antigravity rule with `trigger: manual`."""

    kind: Literal["manual"]


type AgyActivation = Annotated[
    AgyAlwaysOn | AgyGlob | AgyModelDecision | AgyManual,
    Field(discriminator="kind"),
]


class FileBody(FrozenBase):
    """External Markdown rule body confined strictly under `bodies/*.md`."""

    kind: Literal["file"]
    path: BodyRelPath


class WorkspaceRule(FrozenBase):
    """Single canonical workspace instruction rule projecting to Claude and/or Antigravity."""

    slug: RuleSlug
    scope: WorkspaceRuleScope
    description: RuleDescription
    body: FileBody
    claude: ClaudeActivation | None = None
    antigravity: AgyActivation | None = None

    @model_validator(mode="after")
    def _require_target_activation(self) -> WorkspaceRule:
        if self.claude is None and self.antigravity is None:
            raise ValueError("WorkspaceRule must declare claude and/or antigravity activation")
        return self


class WorkspaceRuleBundle(FrozenBase):
    """Declarative `rule-gen/v2` workspace rules and Codex execpolicy authoring bundle."""

    schema_version: Literal["rule-gen/v2"]
    project_tokens: Annotated[
        tuple[ProjectToken, ...],
        BeforeValidator(reject_non_sequence),
        AfterValidator(validate_unique_strings),
    ] = ()
    rules: tuple[WorkspaceRule, ...] = Field(min_length=1)
    exec_policies: tuple[CodexExecPolicyBundle, ...] = ()

    @model_validator(mode="after")
    def _reject_duplicate_slugs(self) -> WorkspaceRuleBundle:
        rule_slugs = [rule.slug for rule in self.rules]
        if len(rule_slugs) != len(set(rule_slugs)):
            raise ValueError("WorkspaceRuleBundle must not contain duplicate rule slugs")
        policy_slugs = [policy.slug for policy in self.exec_policies]
        if len(policy_slugs) != len(set(policy_slugs)):
            raise ValueError("WorkspaceRuleBundle must not contain duplicate exec_policy slugs")
        return self


@dataclass(frozen=True, slots=True, kw_only=True)
class RenderedWorkspaceRuleFile:
    """In-memory validated artifact ready for confined transactional workspace emission."""

    rel_path: SafeRelPath
    content: str
    sha256: Sha256Hex
    byte_length: int
    target_dir: Literal[".claude/rules", ".agents/rules", ".codex/rules"]
