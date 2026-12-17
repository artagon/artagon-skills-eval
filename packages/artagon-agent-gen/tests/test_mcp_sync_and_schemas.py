"""Comprehensive unit, provider-schema, CLI, security, and Hypothesis tests for v2 MCP sync."""

from __future__ import annotations

import importlib.resources
import json
import shutil
import subprocess
import tempfile
import tomllib
from collections.abc import Mapping
from pathlib import Path
from typing import Any, cast

import jsonschema
import pytest
from hypothesis import given, strategies as st
from pydantic import SecretStr, ValidationError

from artagon_agent_gen import (
    ACTIVE_MCP_TARGETS,
    DomainError,
    ExitCode,
    HarnessId,
    LiteralSecretValue,
    McpAccessMode,
    McpBundleSpec,
    McpPolicyPreset,
    McpPolicySpec,
    McpServerSpec,
    McpTimeouts,
    McpToolGroupsCatalog,
    OwnedTomlTables,
    ProjectScope,
    ReasonCode,
    SseMcpServer,
    StdioMcpServer,
    StreamableHttpMcpServer,
    UserScope,
    pmap_from,
    resolve_mcp_permissions,
)
from artagon_agent_gen.cli import main as cli_main
from artagon_agent_gen.domain.config.scope import PinnedRootId
from artagon_agent_gen.domain.mcp.policy import (
    McpPermissionsSpec,
    McpProviderPolicyOverride,
    McpServerPolicy,
)
from artagon_agent_gen.domain.primitives import RawEnvVarName, RawKebabSlug
from artagon_agent_gen.domain.security.redaction import REDACTED_PLACEHOLDER, redact_mcp_payload
from artagon_agent_gen.shell.bootstrap import build_app_context
from artagon_agent_gen.shell.config.toml_merge import (
    apply_owned_toml_tables,
    validate_existing_toml_ownership,
)
from artagon_agent_gen.shell.loaders.mcp import (
    load_mcp_bundle,
    load_tool_groups_catalog,
    strict_yaml_loads,
)
from artagon_agent_gen.shell.mcp import (
    SNIPPET_MCP_PROVIDERS,
    check_mcp,
    export_mcp_schema_dict,
    merge_claude_settings_doc,
    plan_mcp_sync,
    print_mcp_permissions,
    render_agy_permission_snippet_data,
    render_kimi_permission_snippet,
    sync_mcp,
)

from ._support.schema_helper import validate_instance as _validate_instance

TESTS_DIR = Path(__file__).resolve().parent
PACKAGE_ROOT = TESTS_DIR.parent
CANONICAL_TOOL_GROUPS = TESTS_DIR / "fixtures" / "upstream" / "mcp-tool-groups.json"
MCP_VALID_DIR = TESTS_DIR / "fixtures" / "mcp" / "valid"
MCP_INVALID_DIR = TESTS_DIR / "fixtures" / "mcp" / "invalid"


# ---------------------------------------------------------------------------
# Helpers: Real Vendored Provider JSON Schema Validators for MCP Outputs
# ---------------------------------------------------------------------------


def _validate_emitted_toml_file(rel_path: str, text: str) -> None:
    parsed_toml = tomllib.loads(text)
    assert "request_timeout_ms" not in text
    if "mcp_servers" not in parsed_toml:
        return
    _validate_instance(
        {"mcp_servers": parsed_toml["mcp_servers"]},
        "codex/mcp-config-toml.derived.schema.json",
        rel_path,
    )
    for srv_cfg in cast("dict[str, dict[str, Any]]", parsed_toml["mcp_servers"]).values():
        for tool_cfg in cast("dict[str, dict[str, Any]]", srv_cfg.get("tools", {})).values():
            assert tool_cfg["approval_mode"] in ("approve", "prompt")


def _validate_emitted_agy_json(parsed_json: dict[str, Any]) -> None:
    mcp_map = cast("dict[str, dict[str, Any]]", parsed_json["mcpServers"])
    for entry in mcp_map.values():
        if "command" in entry:
            assert "type" not in entry
            assert "serverUrl" not in entry
            assert "url" not in entry
        else:
            assert "serverUrl" in entry
            assert "type" not in entry
            assert "command" not in entry


def _validate_emitted_mcp_file(
    rel_path: str,
    content: str | bytes,
    providers: tuple[HarnessId, ...],
) -> None:
    text = content.decode("utf-8") if isinstance(content, bytes) else content
    assert "\r" not in text
    if text:
        assert text.endswith("\n")

    if rel_path.endswith(".toml"):
        _validate_emitted_toml_file(rel_path, text)
        return

    parsed_json = cast("dict[str, Any]", json.loads(text))
    if rel_path in (".claude.json", ".mcp.json") and HarnessId.CLAUDE in providers:
        _validate_instance(
            {"mcpServers": parsed_json["mcpServers"]},
            "claude/mcp-config.derived.schema.json",
            rel_path,
        )
    if rel_path in (".copilot/mcp-config.json", ".mcp.json") and HarnessId.COPILOT in providers:
        _validate_instance(
            {"mcpServers": parsed_json["mcpServers"]},
            "copilot/mcp-config.derived.schema.json",
            rel_path,
        )
    if rel_path == ".kimi-code/mcp.json":
        _validate_instance(parsed_json, "kimi/mcp-config.derived.schema.json", rel_path)
    if rel_path in (".gemini/config/mcp_config.json", ".agents/mcp_config.json"):
        _validate_emitted_agy_json(parsed_json)


def _validate_provider_snippets_against_schemas(
    snippets: Mapping[HarnessId, str],
    servers: Mapping[RawKebabSlug, McpServerSpec],
    resolved_agy_data: Mapping[str, Any],
) -> None:
    if HarnessId.KIMI in snippets:
        kimi_toml = tomllib.loads(snippets[HarnessId.KIMI])
        if kimi_toml:
            _validate_instance(
                kimi_toml,
                "kimi/permission-rules.derived.schema.json",
                "kimi-permission-snippet",
            )
    by_str = {str(k): v for k, v in servers.items()}
    agy_filters = cast("dict[str, dict[str, Any]]", resolved_agy_data["mcpServers"])
    for srv_name, flt in agy_filters.items():
        assert not ("enabled_tools" in flt and "disabled_tools" in flt)
        transport = by_str.get(srv_name)
        if transport is None:
            continue
        if isinstance(transport, StdioMcpServer):
            sdk_obj: dict[str, Any] = {
                "name": srv_name,
                "type": "stdio",
                "command": transport.command,
                "args": list(transport.args),
                **flt,
            }
            _validate_instance(
                sdk_obj,
                "antigravity/mcp-stdio-server.source-derived.schema.json",
                f"agy-sdk:{srv_name}",
            )
        elif isinstance(transport, StreamableHttpMcpServer):
            sdk_obj = {
                "name": srv_name,
                "type": "http",
                "url": transport.url,
                **flt,
            }
            _validate_instance(
                sdk_obj,
                "antigravity/mcp-http-server.source-derived.schema.json",
                f"agy-sdk:{srv_name}",
            )


# ---------------------------------------------------------------------------
# 1. Domain Models, Tool-Groups Catalog, Immutability & Draft 2020-12 Schemas
# ---------------------------------------------------------------------------


def test_tool_groups_catalog_parity_and_override(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert CANONICAL_TOOL_GROUPS.is_file()
    bundled = importlib.resources.files("artagon_agent_gen.shell.mcp.data").joinpath(
        "mcp-tool-groups.json"
    )
    assert bundled.read_bytes() == CANONICAL_TOOL_GROUPS.read_bytes()

    catalog = load_tool_groups_catalog(CANONICAL_TOOL_GROUPS)
    assert catalog.schema_version == 1
    assert set(catalog.presets.keys()) == set(McpPolicyPreset)
    assert isinstance(catalog.servers, Mapping)

    # deep-research-* alias resolves to deep-research-mcp
    found, entry = catalog.lookup_server("deep-research-o3")
    assert found is True
    assert "deep_research" in entry.write

    # Malformed env override fails closed
    bad_path = tmp_path / "bad-groups.json"
    bad_path.write_text('{"schema_version": 99, "presets": {}, "servers": {}}\n', encoding="utf-8")
    monkeypatch.setenv("MCP_TOOL_GROUPS_PATH", str(bad_path))
    with pytest.raises(DomainError) as exc_info:
        load_tool_groups_catalog()
    assert exc_info.value.exit_code is ExitCode.VALIDATION


def test_frozen_mcp_models_and_strict_validation() -> None:
    http_t = StreamableHttpMcpServer(
        transport="http",
        url="http://127.0.0.1:8090/servers/context7/mcp",
        headers=pmap_from(
            {"X-Custom": LiteralSecretValue(kind="literal_secret", value=SecretStr("ok"))}
        ),
        timeouts=McpTimeouts(startup_timeout_sec=120),
    )
    assert isinstance(http_t.headers, Mapping)
    with pytest.raises(TypeError):
        http_t.headers["X-Custom"] = "mutated"  # type: ignore[index]
    with pytest.raises(ValidationError):
        http_t.timeouts = McpTimeouts(startup_timeout_sec=5)  # type: ignore[misc]

    # StrictBool rejects string/int coercion on portable & enabled
    with pytest.raises(ValidationError):
        McpPolicySpec.model_validate({"portable": "yes"})
    with pytest.raises(ValidationError):
        StdioMcpServer.model_validate({"transport": "stdio", "command": "bin", "enabled": 1})
    # StrictInt rejects bool on timeouts and schema_version
    with pytest.raises(ValidationError):
        McpToolGroupsCatalog.model_validate({"schema_version": True, "presets": {}, "servers": {}})
    # Legacy alias agy normalizes to HarnessId.ANTIGRAVITY
    pol = McpPolicySpec.model_validate(
        {
            "agents": ["agy", "claude"],
            "permissions": {"providers": {"agy": {"default": "ask"}}},
        }
    )
    assert pol.agents == (HarnessId.ANTIGRAVITY, HarnessId.CLAUDE)
    assert pol.permissions is not None
    assert HarnessId.ANTIGRAVITY in pol.permissions.providers

    # Hop-by-hop header rejected
    with pytest.raises(ValidationError, match="Hop-by-hop"):
        StreamableHttpMcpServer(
            transport="http",
            url="https://example.invalid/mcp",
            headers=pmap_from(
                {"Host": LiteralSecretValue(kind="literal_secret", value=SecretStr("evil.invalid"))}
            ),
        )


def test_exported_mcp_json_schemas_are_valid_draft_2020_12() -> None:
    for scope in ("bundle", "policy", "tool-groups"):
        schema_doc = export_mcp_schema_dict(scope=scope)
        assert schema_doc["$schema"] == "https://json-schema.org/draft/2020-12/schema"
        jsonschema.Draft202012Validator.check_schema(schema_doc)

    # Canonical configs/mcp-tool-groups.json validates against exported tool-groups schema
    tool_groups_doc = json.loads(CANONICAL_TOOL_GROUPS.read_text(encoding="utf-8"))
    jsonschema.Draft202012Validator(export_mcp_schema_dict(scope="tool-groups")).validate(
        tool_groups_doc
    )


# ---------------------------------------------------------------------------
# 2. Data-Driven Valid & Invalid MCP Fixtures Against Real Provider Schemas
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "case_path",
    sorted(MCP_VALID_DIR.glob("*.yaml")),
    ids=lambda p: p.stem,
)
def test_data_driven_valid_mcp_fixtures_pass_all_provider_schemas(
    case_path: Path,
    tmp_path: Path,
) -> None:
    catalog = load_tool_groups_catalog(CANONICAL_TOOL_GROUPS)
    loaded = load_mcp_bundle(case_path)
    ctx = build_app_context(trust_project_stdio_mcp=True)
    sync_outcome = sync_mcp(
        target_root=tmp_path,
        scope=loaded.scope,
        servers=loaded.servers,
        policy=loaded.policy,
        catalog=catalog,
        ctx=ctx,
        providers=loaded.effective_providers(),
    )
    planned = sync_outcome.planned
    assert planned.plan.files

    for rendered in planned.plan.files:
        _validate_emitted_mcp_file(
            str(rendered.destination.rel_path),
            rendered.content,
            planned.providers,
        )

    # Verify untrusted fixture suppresses ALL allow rules
    if isinstance(loaded.scope, ProjectScope) and not loaded.scope.trust_policy:
        for resolved in planned.resolved_permissions.values():
            for srv_perm in resolved.servers.values():
                assert srv_perm.allow == ()

    # Verify permission snippets validate against real provider schemas
    trusted = isinstance(loaded.scope, UserScope) or loaded.scope.trust_policy
    pp_out = print_mcp_permissions(
        policy=loaded.policy,
        servers=planned.effective_servers,
        catalog=catalog,
        trusted=trusted,
        providers=SNIPPET_MCP_PROVIDERS,
    )
    resolved_agy = resolve_mcp_permissions(
        loaded.policy,
        planned.effective_servers,
        catalog,
        trusted=trusted,
        provider=HarnessId.ANTIGRAVITY,
    )
    _validate_provider_snippets_against_schemas(
        pp_out.snippets,
        loaded.servers,
        render_agy_permission_snippet_data(resolved_agy),
    )

    # Atomic sync + idempotency + zero drift
    assert sync_outcome.report.written
    check_out = check_mcp(
        target_root=tmp_path,
        scope=loaded.scope,
        servers=loaded.servers,
        policy=loaded.policy,
        catalog=catalog,
        ctx=ctx,
        providers=loaded.effective_providers(),
    )
    assert check_out.clean

    second = sync_mcp(
        target_root=tmp_path,
        scope=loaded.scope,
        servers=loaded.servers,
        policy=loaded.policy,
        catalog=catalog,
        ctx=ctx,
        providers=loaded.effective_providers(),
    )
    assert second.report.written == ()
    assert set(second.report.unchanged) == {
        f.destination.rel_path for f in second.planned.plan.files
    }


def _load_mcp_invalid_cases() -> list[dict[str, Any]]:
    raw = (MCP_INVALID_DIR / "expectations.yaml").read_text(encoding="utf-8")
    parsed = cast("dict[str, Any]", strict_yaml_loads(raw))
    return cast("list[dict[str, Any]]", parsed["cases"])


@pytest.mark.parametrize(
    "case",
    _load_mcp_invalid_cases(),
    ids=lambda c: str(c["file"]),
)
def test_data_driven_invalid_mcp_fixtures_fail_with_structured_json(
    case: dict[str, Any],
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    case_path = MCP_INVALID_DIR / str(case["file"])
    assert case_path.is_file()
    if case["kind"] == "bundle":
        argv = [
            "mcp",
            "sync",
            "--spec",
            str(case_path),
            "--output-root",
            str(tmp_path),
            "--dry-run",
            "--format",
            "json",
        ]
    else:
        argv = [
            "mcp",
            "check",
            "--project",
            str(tmp_path),
            "--policy",
            str(case_path),
            "--format",
            "json",
        ]
    rc = cli_main(argv)
    payload = cast("dict[str, Any]", json.loads(capsys.readouterr().out))
    assert rc == int(case["expected_exit_code"])
    assert payload["ok"] is False
    assert payload["reason_code"] == str(case["expected_reason_code"])
    assert str(case["error_substring"]) in str(payload["error"])
    # Verify Pydantic ValidationError serialization omits URLs
    details = cast("dict[str, Any]", payload.get("details", {}))
    for err in cast("list[dict[str, Any]]", details.get("errors", [])):
        assert "url" not in err


# ---------------------------------------------------------------------------
# 3. Claude Additive Merge, Codex Structural AST Ownership & Dry-Run Redaction
# ---------------------------------------------------------------------------


def test_claude_settings_additive_merge_preserves_manual_denies_and_disabled() -> None:
    catalog = load_tool_groups_catalog(CANONICAL_TOOL_GROUPS)
    resolved = resolve_mcp_permissions(
        McpPolicySpec(preset=McpPolicyPreset.READ_ONLY),
        ["github", "context7", "agent-mail"],
        catalog,
        trusted=True,
        provider=HarnessId.CLAUDE,
    )
    existing: dict[str, Any] = {
        "enabledPlugins": {"custom@demo": True},
        "disabledMcpjsonServers": ["github"],
        "permissions": {
            "defaultMode": "auto",
            "allow": ["Bash(git status *)", "mcp__unmanaged__ping", "mcp__github__stale_old"],
            "deny": ["mcp__github__issue_read", "Read(.env)"],
        },
    }
    merged_local, warnings = merge_claude_settings_doc(
        existing,
        resolved,
        shared=False,
        enabled_servers=("github", "context7", "agent-mail"),
    )
    assert merged_local["enabledPlugins"] == {"custom@demo": True}
    perms = cast("dict[str, Any]", merged_local["permissions"])
    assert perms["defaultMode"] == "auto"
    assert "Bash(git status *)" in perms["allow"]
    assert "mcp__unmanaged__ping" in perms["allow"]
    assert "mcp__github__stale_old" not in perms["allow"]
    assert "mcp__context7__query-docs" in perms["allow"]
    assert "mcp__github__issue_read" not in perms["allow"]
    assert "mcp__github__issue_read" in perms["deny"]
    assert "mcp__github__delete_repository" in perms["deny"]
    assert "Read(.env)" in perms["deny"]
    # agent-mail excluded from auto-enable, github excluded due to disabledMcpjsonServers
    assert merged_local["enabledMcpjsonServers"] == ["context7"]
    assert merged_local["disabledMcpjsonServers"] == ["github"]
    assert any("disabledMcpjsonServers" in w for w in warnings)

    # Shared mode writes permissions.* ONLY (never enabledMcpjsonServers)
    merged_shared, _ = merge_claude_settings_doc(
        {},
        resolved,
        shared=True,
        enabled_servers=("github", "context7"),
    )
    assert "enabledMcpjsonServers" not in merged_shared
    assert (
        "mcp__context7__query-docs" in cast("dict[str, Any]", merged_shared["permissions"])["allow"]
    )


def test_codex_toml_structural_ast_preserves_unmanaged_and_rejects_smuggled_markers() -> None:
    existing = (
        b'model = "gpt-5"\n\n'
        b"[mcp_servers.custom]\n"
        b'command = "my-custom"\n\n'
        b"[mcp_servers.context7]\n"
        b'url = "http://127.0.0.1:8090/servers/context7/mcp"\n'
    )
    strategy = OwnedTomlTables(
        kind="owned_toml_tables",
        table_prefix="mcp_servers",
        managed_tables=(RawKebabSlug("context7"), RawKebabSlug("github")),
    )
    managed_payload: dict[str, dict[str, object]] = {
        "context7": {
            "url": "http://127.0.0.1:8090/servers/context7/mcp",
            "tools": {
                "query-docs": {"approval_mode": "approve"},
                "resolve-library-id": {"approval_mode": "approve"},
            },
        },
        "github": {
            "command": "github-mcp-server",
            "args": ["stdio"],
            "tools": {"delete_repository": {"approval_mode": "prompt"}},
        },
    }
    merged_bytes = apply_owned_toml_tables(existing, managed_payload, strategy)
    merged = merged_bytes.decode("utf-8")
    assert "[mcp_servers.custom]" in merged
    parsed = tomllib.loads(merged)
    assert parsed["model"] == "gpt-5"
    assert parsed["mcp_servers"]["custom"]["command"] == "my-custom"
    assert (
        parsed["mcp_servers"]["context7"]["tools"]["resolve-library-id"]["approval_mode"]
        == "approve"
    )
    assert (
        parsed["mcp_servers"]["github"]["tools"]["delete_repository"]["approval_mode"] == "prompt"
    )
    _validate_instance(
        {"mcp_servers": parsed["mcp_servers"]},
        "codex/mcp-config-toml.derived.schema.json",
        "codex-merged",
    )

    # Fail closed on smuggled legacy markers inside strings
    smuggled = (
        b'model = "x"\n'
        b'note = """\n# BEGIN ARTAGON MCP PERMISSIONS\n# END ARTAGON MCP PERMISSIONS\n"""\n'
    )
    with pytest.raises(DomainError) as exc_info:
        validate_existing_toml_ownership(smuggled, strategy)
    assert exc_info.value.reason_code is ReasonCode.TOML_OWNERSHIP_ERROR


def test_dry_run_redaction_for_json_and_toml(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    secret_tok = "ghp_SUPER_SECRET_TOKEN_987654321"
    secret_hdr = "Bearer sk-LIVE-SECRET-KEY-123456"
    bundle_obj = McpBundleSpec(
        scope=UserScope(kind="user"),
        providers=ACTIVE_MCP_TARGETS,
        servers=pmap_from(
            {
                RawKebabSlug("github"): StdioMcpServer(
                    transport="stdio",
                    command="github-mcp-server",
                    args=("stdio",),
                    env=pmap_from(
                        {
                            RawEnvVarName("GITHUB_TOKEN"): LiteralSecretValue(
                                kind="literal_secret", value=SecretStr(secret_tok)
                            )
                        }
                    ),
                ),
                RawKebabSlug("context7"): StreamableHttpMcpServer(
                    transport="http",
                    url="https://api.example.invalid/mcp",
                    headers=pmap_from(
                        {
                            "Authorization": LiteralSecretValue(
                                kind="literal_secret", value=SecretStr(secret_hdr)
                            ),
                            "X-Trace": LiteralSecretValue(
                                kind="literal_secret", value=SecretStr("trace-secret")
                            ),
                        }
                    ),
                ),
                RawKebabSlug("agent-mail"): StreamableHttpMcpServer(
                    transport="http",
                    url="http://127.0.0.1:8765/mcp/",
                    bearer_token_env_var=RawEnvVarName("AGENT_MAIL_TOKEN"),
                ),
            }
        ),
        policy=McpPolicySpec(preset=McpPolicyPreset.READ_ONLY),
        allow_literal_secrets=True,
    )
    # Build raw JSON payload explicitly (model_dump redacts SecretStr by design)
    raw_doc: dict[str, Any] = {
        "schema_version": "mcp-sync/v1",
        "scope": {"kind": "user"},
        "allow_literal_secrets": True,
        "providers": [p.value for p in ACTIVE_MCP_TARGETS],
        "servers": {
            "github": {
                "transport": "stdio",
                "command": "github-mcp-server",
                "args": ["stdio"],
                "env": {"GITHUB_TOKEN": {"kind": "literal_secret", "value": secret_tok}},
            },
            "context7": {
                "transport": "http",
                "url": "https://api.example.invalid/mcp",
                "headers": {
                    "Authorization": {"kind": "literal_secret", "value": secret_hdr},
                    "X-Trace": {"kind": "literal_secret", "value": "trace-secret"},
                },
            },
            "agent-mail": {
                "transport": "http",
                "url": "http://127.0.0.1:8765/mcp/",
                "bearer_token_env_var": "AGENT_MAIL_TOKEN",
            },
        },
        "policy": {"preset": "read-only"},
    }
    assert len(bundle_obj.servers) == 3
    spec_path = tmp_path / "mcp-bundle.json"
    spec_path.write_text(json.dumps(raw_doc, indent=2) + "\n", encoding="utf-8")

    out_root = tmp_path / "staging"
    rc = cli_main(
        [
            "mcp",
            "sync",
            "--spec",
            str(spec_path),
            "--output-root",
            str(out_root),
            "--dry-run",
            "--format",
            "json",
        ]
    )
    assert rc == int(ExitCode.OK)
    raw_out = capsys.readouterr().out
    assert secret_tok not in raw_out
    assert secret_hdr not in raw_out
    assert "trace-secret" not in raw_out
    assert REDACTED_PLACEHOLDER in raw_out
    # Zero writes during dry-run
    assert not out_root.exists()

    # Named array {name, value} preservation in redact_mcp_payload
    redacted = redact_mcp_payload(
        {"env": [{"name": "API_KEY", "value": "secret-val"}], "bearerToken": "tok"}
    )
    assert redacted == {
        "env": [{"name": "API_KEY", "value": REDACTED_PLACEHOLDER}],
        "bearerToken": REDACTED_PLACEHOLDER,
    }


# ---------------------------------------------------------------------------
# 4. Full Isolated CLI Flows, Symlink Confinement, Leak Detection & Drift
# ---------------------------------------------------------------------------


def test_cli_init_sync_check_print_permissions_and_schema_end_to_end(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    proj = tmp_path / "demo-project"
    (proj / ".serena").mkdir(parents=True)
    (proj / ".serena" / "project.yml").write_text("project_name: demo\n", encoding="utf-8")
    (proj / "sgconfig.yml").write_text("ruleDirs:\n  - rules\n", encoding="utf-8")
    (proj / "pom.xml").write_text("<project/>\n", encoding="utf-8")

    # 1. mcp init --project --detect scaffolds .mcp-policy.json
    assert cli_main(
        [
            "mcp",
            "init",
            "--project",
            str(proj),
            "--detect",
            "--preset",
            "developer",
            "--format",
            "json",
        ]
    ) == int(ExitCode.OK)
    init_payload = cast("dict[str, Any]", json.loads(capsys.readouterr().out))
    assert set(init_payload["policy"]["include"]) >= {
        "serena",
        "ast-grep",
        "idea",
        "context7",
        "duckduckgo",
    }

    # Refuses overwrite without --force (ExitCode.IO_CONFIG = 5)
    assert cli_main(["mcp", "init", "--project", str(proj), "--format", "json"]) == int(
        ExitCode.IO_CONFIG
    )
    assert json.loads(capsys.readouterr().out)["reason_code"] == ReasonCode.OVERWRITE_REFUSED.value

    # Overwrites cleanly with --force
    assert cli_main(
        ["mcp", "init", "--project", str(proj), "--preset", "read-only", "--force"]
    ) == int(ExitCode.OK)
    _ = capsys.readouterr()

    # 2. mcp sync using fixture bundle into isolated project root
    fixture = MCP_VALID_DIR / "02_project_trusted_dev_bundle.yaml"
    assert cli_main(
        [
            "--allow-project-stdio-mcp",
            "mcp",
            "sync",
            "--spec",
            str(fixture),
            "--project",
            str(proj),
            "--trust-policy",
            "--format",
            "json",
        ]
    ) == int(ExitCode.OK)
    sync_out = cast("dict[str, Any]", json.loads(capsys.readouterr().out))
    assert ".mcp.json" in sync_out["written"]
    assert ".codex/config.toml" in sync_out["written"]
    assert ".claude/settings.local.json" in sync_out["written"]

    # 3. mcp check -> exit 0 (clean)
    assert cli_main(
        [
            "--allow-project-stdio-mcp",
            "mcp",
            "check",
            "--spec",
            str(fixture),
            "--project",
            str(proj),
            "--trust-policy",
            "--format",
            "json",
        ]
    ) == int(ExitCode.OK)
    assert json.loads(capsys.readouterr().out)["clean"] is True

    # 4. Introduce config drift -> mcp check exits 10 with unified diff and zero mutation
    mcp_json_path = proj / ".mcp.json"
    drifted_content = '{"mcpServers": {}}\n'
    mcp_json_path.write_text(drifted_content, encoding="utf-8")
    assert cli_main(
        [
            "--allow-project-stdio-mcp",
            "mcp",
            "check",
            "--spec",
            str(fixture),
            "--project",
            str(proj),
            "--trust-policy",
            "--format",
            "json",
        ]
    ) == int(ExitCode.DRIFT)
    drift_payload = cast("dict[str, Any]", json.loads(capsys.readouterr().out))
    assert drift_payload["reason_code"] == ReasonCode.DRIFT_DETECTED.value
    assert mcp_json_path.read_text(encoding="utf-8") == drifted_content

    # 5. Home-path leak in --ci mode -> mcp check exits 3 (ExitCode.POLICY)
    mcp_json_path.write_text(
        '{"mcpServers":{"bad":{"command":"/Users/bob/bin/srv"}}}\n', encoding="utf-8"
    )
    assert cli_main(
        [
            "--allow-project-stdio-mcp",
            "mcp",
            "check",
            "--spec",
            str(fixture),
            "--project",
            str(proj),
            "--trust-policy",
            "--ci",
            "--format",
            "json",
        ]
    ) == int(ExitCode.POLICY)
    leak_payload = cast("dict[str, Any]", json.loads(capsys.readouterr().out))
    assert leak_payload["reason_code"] == ReasonCode.HOME_PATH_LEAK.value
    assert ".mcp.json" in leak_payload["details"]["home_path_leaks"]

    # 6. mcp print-permissions -> emits valid snippets for kimi, antigravity, copilot, grok
    assert cli_main(
        ["mcp", "print-permissions", "--spec", str(fixture), "--trust-policy", "--format", "json"]
    ) == int(ExitCode.OK)
    snip_payload = cast("dict[str, Any]", json.loads(capsys.readouterr().out))
    assert set(snip_payload["snippets"].keys()) == {"kimi", "antigravity", "copilot", "grok"}
    kimi_parsed = tomllib.loads(snip_payload["snippets"]["kimi"])
    _validate_instance(kimi_parsed, "kimi/permission-rules.derived.schema.json", "cli-kimi-snippet")

    # 7. mcp schema -> writes valid Draft 2020-12 schemas for all 3 scopes
    for scope_name in ("bundle", "policy", "tool-groups"):
        schema_file = tmp_path / f"mcp-{scope_name}.schema.json"
        assert cli_main(["mcp", "schema", "--scope", scope_name, "-o", str(schema_file)]) == int(
            ExitCode.OK
        )
        doc = json.loads(schema_file.read_text(encoding="utf-8"))
        jsonschema.Draft202012Validator.check_schema(doc)


def test_mcp_sync_refuses_symlink_escape_with_exit_4(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    proj = tmp_path / "proj"
    proj.mkdir()
    (proj / ".codex").symlink_to(outside)

    fixture = MCP_VALID_DIR / "03_project_shared_permissions_bundle.yaml"
    rc = cli_main(
        [
            "mcp",
            "sync",
            "--spec",
            str(fixture),
            "--project",
            str(proj),
            "--trust-policy",
            "--format",
            "json",
        ]
    )
    assert rc == int(ExitCode.PATH_SAFETY)
    payload = cast("dict[str, Any]", json.loads(capsys.readouterr().out))
    assert payload["reason_code"] in (
        ReasonCode.SYMLINK_REJECTED.value,
        ReasonCode.PATH_SAFETY_VIOLATION.value,
    )
    assert list(outside.iterdir()) == []


def test_mcp_check_detects_git_tracked_home_path_leak(tmp_path: Path) -> None:
    repo = tmp_path / "git-repo"
    repo.mkdir()
    git_bin = shutil.which("git")
    assert git_bin is not None
    subprocess.run([git_bin, "init", "-q"], cwd=repo, check=True)
    subprocess.run([git_bin, "config", "user.email", "test@example.invalid"], cwd=repo, check=True)
    subprocess.run([git_bin, "config", "user.name", "Test"], cwd=repo, check=True)
    (repo / ".mcp.json").write_text(
        '{"mcpServers":{"leak":{"command":"/Users/alice/mcp"}}}\n', encoding="utf-8"
    )
    subprocess.run([git_bin, "add", ".mcp.json"], cwd=repo, check=True)

    catalog = load_tool_groups_catalog(CANONICAL_TOOL_GROUPS)
    ctx = build_app_context()
    outcome = check_mcp(
        target_root=repo,
        scope=ProjectScope(kind="project"),
        servers=pmap_from({}),
        policy=McpPolicySpec(),
        catalog=catalog,
        ctx=ctx,
        ci_mode=False,
    )
    assert ".mcp.json" in outcome.home_path_leaks


def test_verifier_regressions_cli_scope_global_permissions_resolved_and_request_timeout_ms(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    catalog = load_tool_groups_catalog(CANONICAL_TOOL_GROUPS)
    ctx = build_app_context()

    # 1. --spec without explicit scope + --project honors ProjectScope & untrusted default
    no_scope_bundle = tmp_path / "bundle-no-scope.yaml"
    no_scope_bundle.write_text(
        "schema_version: mcp-sync/v1\n"
        "servers:\n"
        "  context7:\n"
        "    transport: http\n"
        "    url: http://127.0.0.1:8090/servers/context7/mcp\n"
        "    timeouts:\n"
        "      request_timeout_ms: 42000\n"
        "policy:\n"
        "  include: [context7]\n"
        "  preset: read-only\n",
        encoding="utf-8",
    )
    proj = tmp_path / "proj-scope"
    proj.mkdir()
    assert cli_main(
        [
            "mcp",
            "sync",
            "--spec",
            str(no_scope_bundle),
            "--project",
            str(proj),
            "--format",
            "json",
        ]
    ) == int(ExitCode.OK)
    sync_payload = cast("dict[str, Any]", json.loads(capsys.readouterr().out))
    assert sync_payload["plan"]["scope"]["kind"] == "project"
    assert sync_payload["plan"]["scope"]["trust_policy"] is False
    # Project files written; NO global dotfiles leaked into project dir
    assert (proj / ".mcp.json").is_file()
    assert (proj / ".codex" / "config.toml").is_file()
    assert (proj / ".agents" / "mcp_config.json").is_file()
    assert (proj / ".claude" / "settings.local.json").is_file()
    assert not (proj / ".claude.json").exists()
    assert not (proj / ".config").exists()
    assert not (proj / ".gemini").exists()
    # Untrusted project suppressed auto-allow into ask[]
    local_settings = cast(
        "dict[str, Any]",
        json.loads((proj / ".claude" / "settings.local.json").read_text(encoding="utf-8")),
    )
    perms = cast("dict[str, Any]", local_settings["permissions"])
    assert perms.get("allow", []) == []
    assert "mcp__context7__query-docs" in perms["ask"]

    # 3b. request_ms omitted in Codex TOML and mapped to Kimi toolTimeoutMs
    codex_text = (proj / ".codex" / "config.toml").read_text(encoding="utf-8")
    assert "request_timeout_ms" not in codex_text
    kimi_doc = cast(
        "dict[str, Any]",
        json.loads((proj / ".kimi-code" / "mcp.json").read_text(encoding="utf-8")),
    )
    assert kimi_doc["mcpServers"]["context7"]["toolTimeoutMs"] == 42000
    # Explicit tool_timeout_ms takes precedence over request_timeout_ms
    override_http = StreamableHttpMcpServer(
        transport="http",
        url="http://127.0.0.1:8090/servers/context7/mcp",
        timeouts=McpTimeouts(request_timeout_ms=42000, tool_timeout_ms=15000),
    )
    plan_override = plan_mcp_sync(
        scope=ProjectScope(kind="project"),
        servers=pmap_from({RawKebabSlug("context7"): override_http}),
        policy=McpPolicySpec(include=(RawKebabSlug("context7"),)),
        catalog=catalog,
        ctx=ctx,
        root=None,
        root_id=PinnedRootId(dev=0, ino=0, canonical_root=str(proj)),
        providers=(HarnessId.KIMI, HarnessId.CODEX),
    )
    kimi_file = next(
        f for f in plan_override.plan.files if str(f.destination.rel_path) == ".kimi-code/mcp.json"
    )
    assert json.loads(kimi_file.content)["mcpServers"]["context7"]["toolTimeoutMs"] == 15000

    # --spec + --policy rejected fail-closed (ExitCode.VALIDATION = 2)
    extra_pol = tmp_path / "extra-policy.json"
    extra_pol.write_text('{"preset": "strict"}\n', encoding="utf-8")
    assert cli_main(
        [
            "mcp",
            "sync",
            "--spec",
            str(no_scope_bundle),
            "--policy",
            str(extra_pol),
            "--project",
            str(proj),
            "--format",
            "json",
        ]
    ) == int(ExitCode.VALIDATION)
    assert json.loads(capsys.readouterr().out)["reason_code"] == ReasonCode.VALIDATION_FAILED.value

    # 2. User-scope ban covers policy.permissions.servers and policy.permissions.providers[*].servers
    with pytest.raises(ValidationError, match="Project-only MCP server"):
        McpBundleSpec(
            scope=UserScope(kind="user"),
            policy=McpPolicySpec(
                permissions=McpPermissionsSpec(
                    servers=pmap_from({RawKebabSlug("serena"): McpAccessMode.READ_ONLY})
                )
            ),
        )
    with pytest.raises(ValidationError, match="Project-only MCP server"):
        McpBundleSpec(
            scope=UserScope(kind="user"),
            policy=McpPolicySpec(
                permissions=McpPermissionsSpec(
                    providers=pmap_from(
                        {
                            HarnessId.CODEX: McpProviderPolicyOverride(
                                servers=pmap_from(
                                    {RawKebabSlug("ast-grep"): McpAccessMode.READ_ONLY}
                                )
                            )
                        }
                    )
                )
            ),
        )
    with pytest.raises(DomainError, match="Project-only MCP server") as plan_exc:
        plan_mcp_sync(
            scope=UserScope(kind="user"),
            servers=pmap_from({}),
            policy=McpPolicySpec(
                permissions=McpPermissionsSpec(
                    providers=pmap_from(
                        {
                            HarnessId.CLAUDE: McpProviderPolicyOverride(
                                servers=pmap_from({RawKebabSlug("idea"): McpAccessMode.ASK})
                            )
                        }
                    )
                )
            ),
            catalog=catalog,
            ctx=ctx,
            root=None,
            root_id=PinnedRootId(dev=0, ino=0, canonical_root=str(proj)),
        )
    assert plan_exc.value.exit_code is ExitCode.POLICY

    # 3a. mcp print-permissions --format json includes structured `resolved` for every provider
    assert cli_main(
        [
            "mcp",
            "print-permissions",
            "--spec",
            str(no_scope_bundle),
            "--project",
            str(proj),
            "--provider",
            "claude",
            "--provider",
            "codex",
            "--format",
            "json",
        ]
    ) == int(ExitCode.OK)
    pp_untrusted = cast("dict[str, Any]", json.loads(capsys.readouterr().out))
    assert set(pp_untrusted["resolved"].keys()) == {"claude", "codex"}
    assert pp_untrusted["resolved"]["claude"]["servers"]["context7"]["allow"] == []
    assert "query-docs" in pp_untrusted["resolved"]["claude"]["servers"]["context7"]["ask"]

    assert cli_main(
        [
            "mcp",
            "print-permissions",
            "--spec",
            str(no_scope_bundle),
            "--project",
            str(proj),
            "--trust-policy",
            "--provider",
            "claude",
            "--provider",
            "codex",
            "--format",
            "json",
        ]
    ) == int(ExitCode.OK)
    pp_trusted = cast("dict[str, Any]", json.loads(capsys.readouterr().out))
    assert "query-docs" in pp_trusted["resolved"]["claude"]["servers"]["context7"]["allow"]
    assert "query-docs" in pp_trusted["resolved"]["codex"]["servers"]["context7"]["allow"]


# ---------------------------------------------------------------------------
# 5. Hypothesis Property-Based Verification Suite
# ---------------------------------------------------------------------------

_CATALOG_SAMPLE_SERVERS = (
    "github",
    "context7",
    "agent-mail",
    "serena",
    "idea",
    "playwright",
    "qmd",
)
_ALL_SAMPLE_SERVERS = (*_CATALOG_SAMPLE_SERVERS, "custom-unlisted")


@st.composite
def _policy_and_servers_st(
    draw: st.DrawFn,
) -> tuple[McpPolicySpec, tuple[str, ...], bool]:
    preset = draw(st.one_of(st.none(), st.sampled_from(list(McpPolicyPreset))))
    default_mode = draw(st.one_of(st.none(), st.sampled_from(list(McpAccessMode))))
    selected_srvs = tuple(
        sorted(
            draw(
                st.lists(st.sampled_from(_ALL_SAMPLE_SERVERS), min_size=1, max_size=5, unique=True)
            )
        )
    )
    server_overrides: dict[RawKebabSlug, McpAccessMode | McpServerPolicy] = {}
    for srv in selected_srvs:
        choice = draw(st.sampled_from(("none", "mode", "rule")))
        if choice == "mode":
            server_overrides[RawKebabSlug(srv)] = draw(st.sampled_from(list(McpAccessMode)))
        elif choice == "rule":
            server_overrides[RawKebabSlug(srv)] = McpServerPolicy(
                mode=draw(st.one_of(st.none(), st.sampled_from(list(McpAccessMode)))),
                allow=tuple(
                    draw(
                        st.lists(
                            st.sampled_from(
                                (
                                    "query-docs",
                                    "issue_read",
                                    "delete_repository",
                                    "execute_shell_command",
                                    "custom_tool",
                                )
                            ),
                            max_size=3,
                            unique=True,
                        )
                    )
                ),
                ask=tuple(
                    draw(
                        st.lists(
                            st.sampled_from(("issue_read", "create_issue", "custom_tool")),
                            max_size=2,
                            unique=True,
                        )
                    )
                ),
                deny=tuple(
                    draw(
                        st.lists(
                            st.sampled_from(("create_issue", "custom_deny")),
                            max_size=2,
                            unique=True,
                        )
                    )
                ),
            )
    provider_override = McpProviderPolicyOverride(
        default=draw(st.one_of(st.none(), st.sampled_from(list(McpAccessMode)))),
    )
    policy = McpPolicySpec(
        preset=preset,
        permissions=McpPermissionsSpec(
            default=default_mode,
            servers=pmap_from(server_overrides),
            providers=pmap_from({HarnessId.CODEX: provider_override}),
        ),
    )
    trusted = draw(st.booleans())
    return policy, selected_srvs, trusted


def _assert_server_perm_invariants(
    srv: str,
    entry: Any,
    catalog: McpToolGroupsCatalog,
    *,
    trusted: bool,
) -> None:
    allow_s, ask_s, deny_s = set(entry.allow), set(entry.ask), set(entry.deny)
    assert not (allow_s & ask_s)
    assert not (allow_s & deny_s)
    assert not (ask_s & deny_s)
    assert entry.allow == tuple(sorted(allow_s))
    assert entry.ask == tuple(sorted(ask_s))
    assert entry.deny == tuple(sorted(deny_s))
    if not trusted:
        assert entry.allow == ()
    found, cat = catalog.lookup_server(srv)
    if found:
        for never_tool in cat.never:
            assert never_tool in deny_s
            assert never_tool not in allow_s
            assert never_tool not in ask_s


@given(data=_policy_and_servers_st())
def test_property_permissions_disjoint_trust_and_never_allow_invariants(
    data: tuple[McpPolicySpec, tuple[str, ...], bool],
) -> None:
    policy, servers, trusted = data
    catalog = load_tool_groups_catalog(CANONICAL_TOOL_GROUPS)

    for provider in ACTIVE_MCP_TARGETS:
        resolved = resolve_mcp_permissions(
            policy,
            servers,
            catalog,
            trusted=trusted,
            provider=provider,
        )
        for srv, entry in resolved.servers.items():
            _assert_server_perm_invariants(srv, entry, catalog, trusted=trusted)

        if provider is HarnessId.KIMI:
            parsed = tomllib.loads(render_kimi_permission_snippet(resolved))
            if parsed:
                _validate_instance(parsed, "kimi/permission-rules.derived.schema.json", "prop-kimi")

        if provider is HarnessId.ANTIGRAVITY:
            agy_data = render_agy_permission_snippet_data(resolved)
            for flt in cast("dict[str, dict[str, Any]]", agy_data["mcpServers"]).values():
                assert not ("enabled_tools" in flt and "disabled_tools" in flt)


@st.composite
def _mcp_transport_st(draw: st.DrawFn) -> McpServerSpec:
    kind = draw(st.sampled_from(("stdio", "http", "sse")))
    timeout_sec = draw(st.one_of(st.none(), st.integers(min_value=1, max_value=300)))
    timeouts = (
        McpTimeouts(startup_timeout_sec=timeout_sec) if timeout_sec is not None else McpTimeouts()
    )
    if kind == "stdio":
        return StdioMcpServer(
            transport="stdio",
            command=draw(st.sampled_from(("mcp-server", "github-mcp-server", "qmd-mcp"))),
            args=tuple(draw(st.lists(st.sampled_from(("--ro", "--stdio", "serve")), max_size=2))),
            env=(
                pmap_from(
                    {
                        RawEnvVarName("SECRET_ENV"): LiteralSecretValue(
                            kind="literal_secret", value=SecretStr("super-secret-value-xyz")
                        )
                    }
                )
                if draw(st.booleans())
                else pmap_from({})
            ),
            timeouts=timeouts,
        )
    url = draw(
        st.sampled_from(
            (
                "http://127.0.0.1:8090/servers/demo/mcp",
                "http://localhost:8181/mcp",
                "https://docs.example.invalid/mcp",
            )
        )
    )
    use_bearer = draw(st.booleans())
    headers = (
        pmap_from(
            {
                "X-Custom": LiteralSecretValue(
                    kind="literal_secret", value=SecretStr("secret-header-xyz")
                )
            }
        )
        if not use_bearer and draw(st.booleans())
        else pmap_from({})
    )
    if kind == "http":
        return StreamableHttpMcpServer(
            transport="http",
            url=url,
            bearer_token_env_var=RawEnvVarName("DEMO_API_TOKEN") if use_bearer else None,
            headers=headers,
            timeouts=timeouts,
        )
    return SseMcpServer(
        transport="sse",
        url=url,
        bearer_token_env_var=RawEnvVarName("DEMO_API_TOKEN") if use_bearer else None,
        headers=headers,
        timeouts=timeouts,
    )


@given(
    is_global=st.booleans(),
    shared_permissions=st.booleans(),
    trust_policy=st.booleans(),
    preset=st.sampled_from(list(McpPolicyPreset)),
    t1=_mcp_transport_st(),
    t2=_mcp_transport_st(),
)
def test_property_end_to_end_sync_validates_all_provider_schemas_redacts_and_is_idempotent(
    is_global: bool,
    shared_permissions: bool,
    trust_policy: bool,
    preset: McpPolicyPreset,
    t1: McpServerSpec,
    t2: McpServerSpec,
) -> None:
    catalog = load_tool_groups_catalog(CANONICAL_TOOL_GROUPS)
    scope: UserScope | ProjectScope = (
        UserScope(kind="user")
        if is_global
        else ProjectScope(
            kind="project", shared_permissions=shared_permissions, trust_policy=trust_policy
        )
    )
    servers = pmap_from({RawKebabSlug("context7"): t1, RawKebabSlug("github"): t2})
    policy = McpPolicySpec(
        include=(RawKebabSlug("context7"), RawKebabSlug("github")),
        preset=preset,
    )
    ctx = build_app_context(trust_project_stdio_mcp=True)

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        res1 = sync_mcp(
            target_root=root,
            scope=scope,
            servers=servers,
            policy=policy,
            catalog=catalog,
            ctx=ctx,
            providers=ACTIVE_MCP_TARGETS,
        )
        for item in res1.planned.plan.files:
            _validate_emitted_mcp_file(
                str(item.destination.rel_path),
                item.content,
                ACTIVE_MCP_TARGETS,
            )
            # Dry-run preview never leaks secret values
            assert "super-secret-value-xyz" not in item.preview_content
            assert "secret-header-xyz" not in item.preview_content

        assert res1.report.written
        assert check_mcp(
            target_root=root,
            scope=scope,
            servers=servers,
            policy=policy,
            catalog=catalog,
            ctx=ctx,
            providers=ACTIVE_MCP_TARGETS,
        ).clean

        # Strict idempotency: second sync writes nothing
        res2 = sync_mcp(
            target_root=root,
            scope=scope,
            servers=servers,
            policy=policy,
            catalog=catalog,
            ctx=ctx,
            providers=ACTIVE_MCP_TARGETS,
        )
        assert res2.report.written == ()
        assert check_mcp(
            target_root=root,
            scope=scope,
            servers=servers,
            policy=policy,
            catalog=catalog,
            ctx=ctx,
            providers=ACTIVE_MCP_TARGETS,
        ).clean
