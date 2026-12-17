"""Unit, determinism, schema-parity, and safety tests for domain/harnesses and domain/config."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import cast

import jsonschema
import pytest
from pydantic import TypeAdapter, ValidationError

from artagon_agent_gen.domain.config import (
    AdditiveJsonObject,
    AdminScope,
    CliJsonScope,
    ConfigPlan,
    ConfigScope,
    DriftEntry,
    DriftKind,
    DriftReport,
    MergeStrategy,
    OwnedReplace,
    OwnedTomlTables,
    PinnedRootId,
    PlannedFile,
    PluginStagedScope,
    ProjectScope,
    ReadDestination,
    RefuseOverwrite,
    UserScope,
    WritableScope,
    WriteDestination,
    build_modified_drift_entry,
)
from artagon_agent_gen.domain.errors import DomainError, ExitCode, ReasonCode
from artagon_agent_gen.domain.harnesses import (
    ACTIVE_AGENT_TARGETS,
    ACTIVE_HOOK_TARGETS,
    ACTIVE_MCP_TARGETS,
    ALL_HARNESS_IDS,
    EXTENDED_MCP_TARGETS,
    HARNESS_REGISTRY,
    ArtifactSurface,
    HarnessId,
    HarnessProfile,
    HookCapabilities,
    JsonGroupedHookCaps,
    JsonMcpCaps,
    JsonNamedGroupsHookCaps,
    JsonVersionedHookCaps,
    McpCapabilities,
    PluginCapabilities,
    SkillCapabilities,
    TomlArrayHookCaps,
    VersionPin,
    YamlInlineMcpCaps,
    get_harness_profile,
    list_all_harnesses,
    list_harnesses_by_surface,
    parse_harness_id,
    parse_mcp_target_id,
)
from artagon_agent_gen.domain.primitives import (
    RawKebabSlug,
    RawMcpServerKey,
    RawSafeRelPath,
    RawSha256Hex,
)
from artagon_agent_gen.ports.filesystem import PinnedRootId as PortPinnedRootId

PACKAGE_ROOT = Path(__file__).resolve().parents[1]
SCHEMAS_DIR = PACKAGE_ROOT / "src" / "artagon_agent_gen" / "data" / "schemas" / "providers"


def _schema_hook_events(rel_path: str) -> set[str]:
    raw = json.loads((SCHEMAS_DIR / rel_path).read_text(encoding="utf-8"))
    return set(raw["properties"]["hooks"]["properties"].keys())


def test_all_15_harnesses_registered_roundtrip_and_vendored_schemas_exist() -> None:
    assert len(ALL_HARNESS_IDS) == 15
    assert len(HARNESS_REGISTRY) == 15
    assert set(HARNESS_REGISTRY) == set(HarnessId)
    assert len(ACTIVE_AGENT_TARGETS) == 11
    assert len(ACTIVE_MCP_TARGETS) == 6
    assert len(EXTENDED_MCP_TARGETS) == 13
    assert len(ACTIVE_HOOK_TARGETS) == 6

    all_profiles = list_all_harnesses()
    assert tuple(p.harness_id for p in all_profiles) == tuple(
        sorted(HarnessId, key=lambda h: h.value)
    )

    for profile in all_profiles:
        dumped = profile.model_dump_json()
        reloaded = HarnessProfile.model_validate_json(dumped)
        assert reloaded == profile
        assert hash(reloaded) == hash(profile)
        for schema_id in profile.version_pin.vendored_schema_ids:
            assert (SCHEMAS_DIR / schema_id).is_file(), f"Missing vendored schema: {schema_id}"


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        pytest.param("claude", HarnessId.CLAUDE, id="canonical-claude"),
        pytest.param("  AGY  ", HarnessId.ANTIGRAVITY, id="alias-agy"),
        pytest.param("agy-ide", HarnessId.ANTIGRAVITY_IDE, id="alias-agy-ide"),
        pytest.param("antigravity-ide", HarnessId.ANTIGRAVITY_IDE, id="alias-antigravity-ide"),
        pytest.param("grok-build", HarnessId.GROK, id="alias-grok-build"),
        pytest.param("agent-skills", HarnessId.AGENT_SKILLS, id="alias-agent-skills"),
        pytest.param(HarnessId.CODEX, HarnessId.CODEX, id="enum-passthrough"),
    ],
)
def test_parse_harness_id_and_get_profile(raw: str | HarnessId, expected: HarnessId) -> None:
    assert parse_harness_id(raw) is expected
    profile = get_harness_profile(raw)
    assert profile.harness_id is expected


def test_unknown_harness_and_non_active_mcp_target_fail_closed() -> None:
    with pytest.raises(ValueError, match="Unknown harness identifier"):
        parse_harness_id("nonexistent-cli")
    with pytest.raises(DomainError) as exc_info:
        get_harness_profile("nonexistent-cli")
    assert exc_info.value.exit_code is ExitCode.VALIDATION
    assert exc_info.value.reason_code is ReasonCode.UNKNOWN_TARGET

    assert parse_mcp_target_id("agy") is HarnessId.ANTIGRAVITY
    assert parse_mcp_target_id("grok-build") is HarnessId.GROK
    with pytest.raises(ValueError, match="not an active MCP target"):
        parse_mcp_target_id("cao")


@pytest.mark.parametrize(
    ("surface", "expected_excluded"),
    [
        pytest.param("skills", {HarnessId.NTM}, id="skills"),
        pytest.param("mcp", {HarnessId.NTM, HarnessId.AGENT_SKILLS}, id="mcp"),
        pytest.param(
            "hooks",
            {HarnessId.NTM, HarnessId.CAO, HarnessId.QWEN, HarnessId.AGENT_SKILLS},
            id="hooks",
        ),
        pytest.param(
            "agents",
            {HarnessId.GROK, HarnessId.WINDSURF, HarnessId.QWEN, HarnessId.AGENT_SKILLS},
            id="agents",
        ),
    ],
)
def test_list_harnesses_by_surface(
    surface: ArtifactSurface,
    expected_excluded: set[HarnessId],
) -> None:
    supported_ids = {p.harness_id for p in list_harnesses_by_surface(surface)}
    assert supported_ids == set(HarnessId) - expected_excluded


def test_pythonhashseed_determinism_all_15_profiles() -> None:
    """Two-process PYTHONHASHSEED=1 vs 2 proves byte-identical JSON export [SOL-10]."""
    script = (
        "import json\n"
        "from artagon_agent_gen.domain.harnesses import list_all_harnesses\n"
        "payload = [json.loads(p.model_dump_json()) for p in list_all_harnesses()]\n"
        "print(json.dumps(payload, separators=(',', ':')))\n"
    )
    outputs: list[bytes] = []
    for seed in ("1", "2"):
        env = dict(os.environ)
        env["PYTHONHASHSEED"] = seed
        env["PYTHONPATH"] = str(PACKAGE_ROOT / "src")
        proc = subprocess.run(
            [sys.executable, "-c", script],
            env=env,
            capture_output=True,
            check=True,
        )
        outputs.append(proc.stdout)
    assert outputs[0] == outputs[1]
    exported = json.loads(outputs[0].decode("utf-8"))
    assert len(exported) == 15


def test_hook_event_set_exact_parity_with_vendored_schemas() -> None:
    """Assert exact event parity for Claude (30), Codex (10), and Copilot (13+13) [SOL-3]."""
    claude_hooks = HARNESS_REGISTRY[HarnessId.CLAUDE].hooks
    assert isinstance(claude_hooks, JsonGroupedHookCaps)
    claude_schema_events = _schema_hook_events("claude/hooks.derived.schema.json")
    assert len(claude_schema_events) == 30
    assert set(claude_hooks.events) == claude_schema_events
    assert claude_hooks.fail_policy == "fail_open_unless_exit_2"

    codex_hooks = HARNESS_REGISTRY[HarnessId.CODEX].hooks
    assert isinstance(codex_hooks, JsonGroupedHookCaps)
    codex_schema_events = _schema_hook_events("codex/hooks.derived.schema.json")
    assert len(codex_schema_events) == 10
    assert set(codex_hooks.events) == codex_schema_events
    assert codex_hooks.fail_policy == "unverified_fail_open_risk"

    copilot_hooks = HARNESS_REGISTRY[HarnessId.COPILOT].hooks
    assert isinstance(copilot_hooks, JsonVersionedHookCaps)
    copilot_schema_events = _schema_hook_events("copilot/hooks.derived.schema.json")
    assert len(copilot_hooks.events) == 13
    assert len(copilot_hooks.compat_pascal_events) == 13
    assert set(copilot_hooks.events) | set(copilot_hooks.compat_pascal_events) == (
        copilot_schema_events
    )

    kimi_hooks = HARNESS_REGISTRY[HarnessId.KIMI].hooks
    assert isinstance(kimi_hooks, TomlArrayHookCaps)
    assert kimi_hooks.fail_policy == "fail_open"


def test_version_pin_wire_compat_and_capability_invariants() -> None:
    agy = HARNESS_REGISTRY[HarnessId.ANTIGRAVITY]
    assert agy.version_pin.mcp_wire_compat == "serverUrl"
    assert isinstance(agy.mcp, JsonMcpCaps)
    assert agy.mcp.remote_url_key == "serverUrl"
    assert agy.mcp.extension_remote_url_key == "httpUrl"
    assert agy.mcp.mutually_exclusive_tool_filters is True
    assert agy.paths["mcp"].is_secret_bearing is True

    # Antigravity CLI vs IDE dual skill user roots
    agy_ide = HARNESS_REGISTRY[HarnessId.ANTIGRAVITY_IDE]
    assert str(agy.paths["skills"].user[0]) == "~/.gemini/antigravity-cli/skills"
    assert str(agy_ide.paths["skills"].user[0]) == "~/.gemini/config/skills"

    # Cross-field wire compat mismatch rejected [OPUS-16]
    with pytest.raises(ValidationError):
        agy.evolve(
            version_pin=VersionPin(provenance="docs_snapshot", mcp_wire_compat="url"),
        )

    # Numeric Literal & StrictInt bool guards [SOL-14]
    with pytest.raises(ValidationError):
        JsonVersionedHookCaps.model_validate(
            {
                "kind": "json_v1",
                "schema_version": True,
                "events": ("preToolUse",),
                "handler_types": ("command",),
                "fail_policy": "unverified_fail_open_risk",
            }
        )
    with pytest.raises(ValidationError):
        YamlInlineMcpCaps.model_validate({"kind": "yaml_inline", "max_headers": True})
    with pytest.raises(ValidationError):
        TomlArrayHookCaps.model_validate(
            {
                "kind": "toml_array",
                "events": ("PreToolUse",),
                "blockable_events": ("PreToolUse",),
                "max_timeout_sec": True,
            }
        )
    with pytest.raises(ValidationError):
        SkillCapabilities.model_validate(
            {
                "frontmatter_profile": "open_min",
                "closed_frontmatter": False,
                "listing_ctx_percent": True,
            }
        )

    # HookCapabilities algebraic invariants
    with pytest.raises(ValidationError):
        JsonGroupedHookCaps(
            kind="json_grouped",
            events=("PreToolUse",),
            matcher_required_events=("PreToolUse",),
            matcher_forbidden_events=("PreToolUse",),
            handler_types=("command",),
            stable_handler_types=("command",),
            fail_policy="fail_open",
        )
    with pytest.raises(ValidationError):
        JsonGroupedHookCaps(
            kind="json_grouped",
            events=("PreToolUse",),
            matcher_required_events=("UnknownEvent",),
            handler_types=("command",),
            stable_handler_types=("command",),
            fail_policy="fail_open",
        )
    with pytest.raises(ValidationError):
        JsonGroupedHookCaps(
            kind="json_grouped",
            events=("PreToolUse",),
            handler_types=("command",),
            stable_handler_types=("http",),
            fail_policy="fail_open",
        )
    with pytest.raises(ValidationError):
        JsonNamedGroupsHookCaps(
            kind="json_named_groups",
            events=("PreToolUse", "SessionStart"),
            flat_array_events=("SessionStart",),
            grouped_matcher_events=("SessionStart",),
            fail_policy="unverified_fail_open_risk",
        )
    with pytest.raises(ValidationError):
        JsonNamedGroupsHookCaps(
            kind="json_named_groups",
            events=("PreToolUse", "SessionStart"),
            flat_array_events=("SessionStart",),
            grouped_matcher_events=(),
            fail_policy="unverified_fail_open_risk",
        )
    with pytest.raises(ValidationError):
        TomlArrayHookCaps(
            kind="toml_array",
            events=("PreToolUse",),
            blockable_events=("Stop",),
        )

    # PluginCapabilities supported_components deduplicated and sorted
    plug = PluginCapabilities(
        supported=True,
        supported_components=("skills", "hooks", "skills", "agents"),
    )
    assert plug.supported_components == ("agents", "hooks", "skills")


def test_admin_scope_allowed_for_read_and_rejected_by_write_destination() -> None:
    """AdminScope is read-only and excluded from WriteDestination [SOL-13]."""
    admin = AdminScope(kind="admin", platform="darwin")
    read_dest = ReadDestination(
        harness=HarnessId.CLAUDE,
        surface="settings",
        scope=admin,
        rel_path=RawSafeRelPath("managed-settings.json"),
    )
    assert read_dest.scope == admin

    port_root = PortPinnedRootId(dev=42, ino=9001, canonical_root="/private/tmp/proj")
    domain_root = PinnedRootId.from_identity(port_root)
    assert domain_root.dev == 42
    assert domain_root.ino == 9001

    # Also accepts structural PortPinnedRootId via model_validate
    write_dest = WriteDestination.model_validate(
        {
            "harness": HarnessId.CLAUDE,
            "surface": "mcp",
            "scope": ProjectScope(kind="project"),
            "rel_path": ".mcp.json",
            "root_id": port_root,
        }
    )
    assert write_dest.root_id == domain_root

    # WriteDestination rejects AdminScope at runtime AND in Draft 2020-12 JSON Schema
    with pytest.raises(ValidationError):
        WriteDestination.model_validate(
            {
                "harness": HarnessId.CLAUDE,
                "surface": "settings",
                "scope": {"kind": "admin", "platform": "darwin"},
                "rel_path": "managed-settings.json",
                "root_id": {"dev": 42, "ino": 9001, "canonical_root": "/etc/claude-code"},
            }
        )
    write_schema = TypeAdapter(WriteDestination).json_schema(mode="validation")
    jsonschema.Draft202012Validator.check_schema(write_schema)
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.Draft202012Validator(write_schema).validate(
            {
                "harness": "claude",
                "surface": "settings",
                "scope": {"kind": "admin", "platform": "darwin"},
                "rel_path": "managed-settings.json",
                "root_id": {"dev": 42, "ino": 9001, "canonical_root": "/etc/claude-code"},
            }
        )

    # All 4 writable scopes succeed
    for scope in (
        ProjectScope(kind="project"),
        UserScope(kind="user"),
        PluginStagedScope(kind="plugin", plugin_name=RawKebabSlug("my-plugin")),
        CliJsonScope(kind="cli_json"),
    ):
        dest = WriteDestination(
            harness=HarnessId.CLAUDE,
            surface="agents",
            scope=scope,
            rel_path=RawSafeRelPath(".claude/agents/reviewer.md"),
            root_id=domain_root,
        )
        assert dest.scope == scope

    # Bool rejected on PinnedRootId dev/ino [SOL-14]
    with pytest.raises(ValidationError):
        PinnedRootId.model_validate({"dev": True, "ino": 1, "canonical_root": "/tmp"})


@pytest.mark.parametrize(
    ("union_type", "untagged_payload"),
    [
        pytest.param(
            HookCapabilities,
            {
                "events": ["PreToolUse"],
                "handler_types": ["command"],
                "stable_handler_types": ["command"],
                "fail_policy": "fail_open",
            },
            id="hook-caps-untagged",
        ),
        pytest.param(
            McpCapabilities,
            {"transports": ["stdio"], "permission_surface": "native_file"},
            id="mcp-caps-untagged",
        ),
        pytest.param(ConfigScope, {"shared_permissions": False}, id="config-scope-untagged"),
        pytest.param(WritableScope, {"honor_env_overrides": True}, id="writable-scope-untagged"),
        pytest.param(MergeStrategy, {"mode": 0o644}, id="merge-strategy-untagged"),
        pytest.param(
            MergeStrategy,
            {"managed_key_path": ["mcpServers"]},
            id="additive-json-untagged",
        ),
    ],
)
def test_untagged_unions_rejected_by_pydantic_and_json_schema(
    union_type: object,
    untagged_payload: dict[str, object],
) -> None:
    """Missing discriminator tags MUST fail both Pydantic and Draft 2020-12 Schema [SOL-7]."""
    adapter: TypeAdapter[object] = TypeAdapter(union_type)
    with pytest.raises(ValidationError):
        adapter.validate_python(untagged_payload)
    schema = adapter.json_schema(mode="validation")
    jsonschema.Draft202012Validator.check_schema(schema)
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.Draft202012Validator(schema).validate(untagged_payload)


def test_config_plan_apfs_nfc_collision_rejection_and_co_targeted_operations() -> None:
    """Verify APFS casefold, NFC/NFD, aliased-root collisions and co-targeted operations [OPUS-10]."""
    root_a = PinnedRootId(dev=10, ino=100, canonical_root="/private/tmp/repo")
    root_a_alias = PinnedRootId(dev=10, ino=100, canonical_root="/tmp/repo-link")
    root_b = PinnedRootId(dev=10, ino=200, canonical_root="/private/tmp/other")

    def _make_file(rel: str, root: PinnedRootId, ops: tuple[MergeStrategy, ...]) -> PlannedFile:
        return PlannedFile(
            destination=WriteDestination(
                harness=HarnessId.CODEX,
                surface="mcp",
                scope=ProjectScope(kind="project"),
                rel_path=RawSafeRelPath(rel),
                root_id=root,
            ),
            operations=ops,
            content="[mcp_servers.qmd]\n",
            preview_content="[mcp_servers.qmd]\n",
            is_secret_bearing=True,
        )

    toml_op = OwnedTomlTables(
        kind="owned_toml_tables",
        managed_tables=(RawMcpServerKey("serena"), RawMcpServerKey("qmd"), RawMcpServerKey("qmd")),
    )
    assert toml_op.managed_tables == (RawMcpServerKey("qmd"), RawMcpServerKey("serena"))
    assert toml_op.max_mode == 0o600

    json_op = AdditiveJsonObject(kind="additive_json_object", managed_key_path=("mcpServers",))
    assert json_op.max_mode == 0o600
    with pytest.raises(ValidationError):
        AdditiveJsonObject(kind="additive_json_object", managed_key_path=("",))

    # Co-targeted Codex config.toml carries multiple ordered merge operations on ONE PlannedFile
    co_targeted = _make_file(
        ".codex/config.toml",
        root_a,
        (toml_op, RefuseOverwrite(kind="refuse_overwrite")),
    )
    assert len(co_targeted.operations) == 2

    # Same rel_path under different (dev, ino) roots is valid
    plan_ok = ConfigPlan.from_files(
        [
            co_targeted,
            _make_file(".codex/config.toml", root_b, (OwnedReplace(kind="owned_replace"),)),
        ]
    )
    assert len(plan_ok.files) == 2
    assert plan_ok.has_secret_bearing_files is True

    # APFS casefold collision -> PATH_SAFETY / PATH_COLLISION
    with pytest.raises(DomainError) as case_err:
        ConfigPlan(
            files=(
                _make_file(".codex/config.toml", root_a, (toml_op,)),
                _make_file(".codex/Config.TOML", root_a, (toml_op,)),
            )
        )
    assert case_err.value.exit_code is ExitCode.PATH_SAFETY
    assert case_err.value.reason_code is ReasonCode.PATH_COLLISION

    # NFC vs NFD collision -> PATH_SAFETY / PATH_COLLISION
    with pytest.raises(DomainError) as nfc_err:
        ConfigPlan(
            files=(
                _make_file("agents/caf\u00e9.md", root_a, (OwnedReplace(kind="owned_replace"),)),
                _make_file("agents/cafe\u0301.md", root_a, (OwnedReplace(kind="owned_replace"),)),
            )
        )
    assert nfc_err.value.exit_code is ExitCode.PATH_SAFETY
    assert nfc_err.value.reason_code is ReasonCode.PATH_COLLISION

    # Aliased root (same dev, ino; different canonical_root string) -> PATH_SAFETY
    with pytest.raises(DomainError) as alias_err:
        ConfigPlan(
            files=(
                _make_file(".mcp.json", root_a, (json_op,)),
                _make_file(".mcp.json", root_a_alias, (json_op,)),
            )
        )
    assert alias_err.value.exit_code is ExitCode.PATH_SAFETY
    assert alias_err.value.reason_code is ReasonCode.PATH_COLLISION

    # Empty operations and CRLF content rejected
    with pytest.raises(DomainError) as empty_err:
        _make_file(".mcp.json", root_a, ())
    assert empty_err.value.exit_code is ExitCode.VALIDATION

    with pytest.raises(DomainError) as crlf_err:
        PlannedFile(
            destination=co_targeted.destination,
            operations=(json_op,),
            content="a\r\nb\n",
            preview_content="a\nb\n",
        )
    assert crlf_err.value.exit_code is ExitCode.VALIDATION


def test_drift_entries_redaction_and_report_exit_codes() -> None:
    """Verify all 6 DriftKinds, ExitCode.DRIFT=10, and secret diff redaction [OPUS-5,12]."""
    assert {k.value for k in DriftKind} == {
        "missing",
        "modified",
        "mode_changed",
        "symlink_rejected",
        "malformed_existing",
        "orphan",
    }

    clean = DriftReport()
    assert clean.has_drift is False
    assert clean.exit_code is ExitCode.OK

    canary = "sk-proj-SUPERSECRETCANARY999999"
    sha_a = RawSha256Hex("a" * 64)
    sha_b = RawSha256Hex("b" * 64)
    modified = build_modified_drift_entry(
        rel_path=RawSafeRelPath(".codex/config.toml"),
        existing_text=f'timeout = 30\napi_key = "{canary}"\n',
        expected_text="timeout = 60\n",
        actual_sha256=sha_a,
        expected_sha256=sha_b,
        is_secret_bearing=True,
    )
    assert modified.diff is None
    assert canary not in json.dumps(modified.to_dict())

    # Malformed secret-bearing file MUST NOT carry raw diff [OPUS-5]
    with pytest.raises(DomainError) as mal_err:
        DriftEntry(
            rel_path=RawSafeRelPath(".mcp.json"),
            kind=DriftKind.MALFORMED_EXISTING,
            is_secret_bearing=True,
            actual_sha256=sha_a,
            expected_sha256=sha_b,
            diff="raw unredacted broken json",
        )
    assert mal_err.value.exit_code is ExitCode.POLICY

    malformed_ok = DriftEntry(
        rel_path=RawSafeRelPath(".mcp.json"),
        kind=DriftKind.MALFORMED_EXISTING,
        is_secret_bearing=True,
        actual_sha256=sha_a,
        expected_sha256=sha_b,
        diff=None,
    )
    report = DriftReport(entries=(modified, malformed_ok))
    assert report.has_drift is True
    assert report.exit_code is ExitCode.DRIFT
    as_dict = report.to_dict()
    assert as_dict["exit_code"] == 10
    entries = cast("list[dict[str, object]]", as_dict["entries"])
    assert len(entries) == 2
    assert entries[1]["diff"] is None
